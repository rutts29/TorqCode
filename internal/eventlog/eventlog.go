// Package eventlog is fleet's append-only event log: one SQLite file in WAL
// mode, one table, one writer connection. Every state change in fleetd is an
// event appended here first; in-memory state is rebuilt from it on start.
package eventlog

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"strconv"
	"time"

	"modernc.org/sqlite"
	sqlite3 "modernc.org/sqlite/lib"
)

// Event is one row of the log.
type Event struct {
	ID             int64           `json:"id"`
	Type           string          `json:"type"`
	SchemaVersion  int             `json:"schema_version"`
	IdempotencyKey string          `json:"idempotency_key"`
	Actor          string          `json:"actor"`
	Payload        json.RawMessage `json:"payload"`
	CreatedAt      time.Time       `json:"created_at"`
}

// ErrDuplicateKey means an idempotency key is already in the log: the
// request was applied before, and the caller should return that outcome.
var ErrDuplicateKey = errors.New("idempotency key already in the log")

// Key is the idempotency key of the n-th event appended for one request.
// The UNIQUE column holds one key per row, so a request's batch (and a
// blocking request's later batches) share the request key as a prefix.
func Key(request string, n int) string { return request + "#" + strconv.Itoa(n) }

// Log is the event log. It holds exactly one SQLite connection, so every
// write is serialised by construction.
type Log struct{ db *sql.DB }

const schema = `
CREATE TABLE IF NOT EXISTS events (
	id              INTEGER PRIMARY KEY AUTOINCREMENT,
	type            TEXT    NOT NULL,
	schema_version  INTEGER NOT NULL,
	idempotency_key TEXT    NOT NULL UNIQUE,
	actor           TEXT    NOT NULL,
	payload         TEXT    NOT NULL,
	created_at      TEXT    NOT NULL
);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
	BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
	BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;`

// Open opens (or creates) the log at path.
func Open(ctx context.Context, path string) (*Log, error) {
	dsn := "file:" + path + "?_pragma=journal_mode(WAL)&_pragma=synchronous(FULL)&_pragma=busy_timeout(5000)"
	db, err := sql.Open("sqlite", dsn)
	if err != nil {
		return nil, fmt.Errorf("open event log: %w", err)
	}
	db.SetMaxOpenConns(1) // the single writer
	var mode string
	if err := db.QueryRowContext(ctx, "PRAGMA journal_mode").Scan(&mode); err != nil || mode != "wal" {
		return nil, errors.Join(fmt.Errorf("event log not in WAL mode (%q): %w", mode, err), db.Close())
	}
	if _, err := db.ExecContext(ctx, schema); err != nil {
		return nil, errors.Join(fmt.Errorf("create schema: %w", err), db.Close())
	}
	return &Log{db: db}, nil
}

// Close closes the database.
func (l *Log) Close() error { return l.db.Close() }

// Append writes a batch in one BEGIN IMMEDIATE transaction: all or nothing.
// It fills in each event's ID. A key already present returns ErrDuplicateKey.
//
// A caller may give up before the write starts, never during it: once the
// connection is taken, every statement runs on a context that cannot end. The
// driver reports ctx.Err() for a statement whose context ended while it ran,
// even one that succeeded (modernc.org/sqlite stmt.go, only when ctx.Done() is
// non-nil), which would report a committed batch as failed (review 0.1.0 F1)
// or leave BEGIN open on the log's one connection (F2). So an error means
// nothing was written, and success means the batch is durable.
func (l *Log) Append(ctx context.Context, evs []Event) (out []Event, err error) {
	if err := ctx.Err(); err != nil {
		return nil, fmt.Errorf("append: %w", err)
	}
	conn, err := l.db.Conn(ctx)
	if err != nil {
		return nil, fmt.Errorf("append: %w", err)
	}
	defer func() {
		if cerr := conn.Close(); err != nil { // a batch that committed is reported as written
			err = errors.Join(err, cerr)
		}
	}()
	ctx = context.WithoutCancel(ctx)
	if _, err := conn.ExecContext(ctx, "BEGIN IMMEDIATE"); err != nil {
		return nil, fmt.Errorf("append: begin: %w", err)
	}
	out = make([]Event, len(evs))
	for i, ev := range evs {
		res, err := conn.ExecContext(ctx,
			`INSERT INTO events (type, schema_version, idempotency_key, actor, payload, created_at) VALUES (?, ?, ?, ?, ?, ?)`,
			ev.Type, ev.SchemaVersion, ev.IdempotencyKey, ev.Actor, string(ev.Payload), ev.CreatedAt.UTC().Format(time.RFC3339Nano))
		if err == nil {
			ev.ID, err = res.LastInsertId()
		}
		if err != nil {
			_, rbErr := conn.ExecContext(ctx, "ROLLBACK")
			var se *sqlite.Error
			if errors.As(err, &se) && se.Code() == sqlite3.SQLITE_CONSTRAINT_UNIQUE {
				err = fmt.Errorf("%w: %s", ErrDuplicateKey, ev.IdempotencyKey)
			}
			return nil, errors.Join(fmt.Errorf("append %s: %w", ev.Type, err), rbErr)
		}
		out[i] = ev
	}
	if _, err := conn.ExecContext(ctx, "COMMIT"); err != nil {
		_, rbErr := conn.ExecContext(ctx, "ROLLBACK")
		return nil, errors.Join(fmt.Errorf("append: commit: %w", err), rbErr)
	}
	return out, nil
}

// Since returns up to limit events with id > afterID, in order.
func (l *Log) Since(ctx context.Context, afterID int64, limit int) ([]Event, error) {
	return l.query(ctx, `WHERE id > ? ORDER BY id LIMIT ?`, afterID, limit)
}

// ByIdempotencyKey returns every event appended for the request key
// (keys Key(request, 0), Key(request, 1), ...), in order.
func (l *Log) ByIdempotencyKey(ctx context.Context, request string) ([]Event, error) {
	// '#'+1 is '$', so this range is exactly the keys starting "request#".
	return l.query(ctx, `WHERE idempotency_key >= ? AND idempotency_key < ? ORDER BY id`, request+"#", request+"$")
}

// FirstKeyOutside returns the first event whose key starts with prefix but not with keep: a request key that was
// already used with a different tag after it. ok is false when there is none.
func (l *Log) FirstKeyOutside(ctx context.Context, prefix, keep string) (ev Event, ok bool, err error) {
	// prefix ends in an ASCII byte below 0x7f, so [prefix, prefix+0x7f) is the keys that start with it.
	evs, err := l.query(ctx, `WHERE idempotency_key >= ? AND idempotency_key < ? AND substr(idempotency_key, 1, ?) <> ? ORDER BY id LIMIT 1`,
		prefix, prefix+"\x7f", len(keep), keep)
	if err != nil || len(evs) == 0 {
		return Event{}, false, err
	}
	return evs[0], true, nil
}

func (l *Log) query(ctx context.Context, where string, args ...any) (evs []Event, err error) {
	rows, err := l.db.QueryContext(ctx,
		`SELECT id, type, schema_version, idempotency_key, actor, payload, created_at FROM events `+where, args...)
	if err != nil {
		return nil, fmt.Errorf("query events: %w", err)
	}
	defer func() { err = errors.Join(err, rows.Close()) }()
	for rows.Next() {
		var ev Event
		var payload, created string
		if err := rows.Scan(&ev.ID, &ev.Type, &ev.SchemaVersion, &ev.IdempotencyKey, &ev.Actor, &payload, &created); err != nil {
			return nil, fmt.Errorf("scan event: %w", err)
		}
		if ev.CreatedAt, err = time.Parse(time.RFC3339Nano, created); err != nil {
			return nil, fmt.Errorf("event %d created_at: %w", ev.ID, err)
		}
		ev.Payload = json.RawMessage(payload)
		evs = append(evs, ev)
	}
	return evs, rows.Err()
}
