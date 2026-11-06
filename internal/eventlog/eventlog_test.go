package eventlog

import (
	"context"
	"encoding/json"
	"errors"
	"path/filepath"
	"testing"
	"time"
)

func open(t *testing.T) (*Log, string) {
	t.Helper()
	path := filepath.Join(t.TempDir(), "events.db")
	l, err := Open(context.Background(), path)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = l.Close() })
	return l, path
}

func ev(typ, key string) Event {
	return Event{Type: typ, SchemaVersion: 1, IdempotencyKey: key, Actor: "a1", Payload: json.RawMessage(`{"x":1}`), CreatedAt: time.Date(2026, 11, 6, 12, 0, 0, 123456789, time.UTC)}
}

func TestAppendSinceAndReopen(t *testing.T) {
	ctx := context.Background()
	l, path := open(t)
	out, err := l.Append(ctx, []Event{ev("a", Key("r1", 0)), ev("b", Key("r1", 1))})
	if err != nil || out[0].ID != 1 || out[1].ID != 2 {
		t.Fatalf("append: %v %+v", err, out)
	}
	if _, err := l.Append(ctx, []Event{ev("c", Key("r2", 0))}); err != nil {
		t.Fatal(err)
	}
	if err := l.Close(); err != nil {
		t.Fatal(err)
	}
	l2, err := Open(ctx, path)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = l2.Close() }()
	got, err := l2.Since(ctx, 1, 10)
	if err != nil || len(got) != 2 || got[0].Type != "b" || got[1].Type != "c" {
		t.Fatalf("since: %v %+v", err, got)
	}
	if !got[0].CreatedAt.Equal(ev("b", "").CreatedAt) || string(got[0].Payload) != `{"x":1}` {
		t.Fatalf("round trip lost data: %+v", got[0])
	}
}

func TestDuplicateKeyIsDistinguishableAndAtomic(t *testing.T) {
	ctx := context.Background()
	l, _ := open(t)
	if _, err := l.Append(ctx, []Event{ev("a", Key("r1", 0))}); err != nil {
		t.Fatal(err)
	}
	// A batch whose second row collides must leave nothing behind.
	_, err := l.Append(ctx, []Event{ev("b", Key("r2", 0)), ev("c", Key("r1", 0))})
	if !errors.Is(err, ErrDuplicateKey) {
		t.Fatalf("err = %v, want ErrDuplicateKey", err)
	}
	all, err := l.Since(ctx, 0, 10)
	if err != nil || len(all) != 1 {
		t.Fatalf("batch was not atomic: %v %+v", err, all)
	}
}

func TestByIdempotencyKeyMatchesOnlyThatRequest(t *testing.T) {
	ctx := context.Background()
	l, _ := open(t)
	for _, k := range []string{Key("r1", 0), Key("r1", 1), Key("r10", 0), Key("r", 0), Key("r1", 2)} {
		if _, err := l.Append(ctx, []Event{ev("x", k)}); err != nil {
			t.Fatal(err)
		}
	}
	got, err := l.ByIdempotencyKey(ctx, "r1")
	if err != nil || len(got) != 3 || got[2].IdempotencyKey != "r1#2" {
		t.Fatalf("got %v %+v", err, got)
	}
}

func TestAppendOnly(t *testing.T) {
	ctx := context.Background()
	l, _ := open(t)
	if _, err := l.Append(ctx, []Event{ev("a", Key("r1", 0))}); err != nil {
		t.Fatal(err)
	}
	if _, err := l.db.ExecContext(ctx, `UPDATE events SET type = 'z'`); err == nil {
		t.Fatal("UPDATE succeeded on an append-only table")
	}
	if _, err := l.db.ExecContext(ctx, `DELETE FROM events`); err == nil {
		t.Fatal("DELETE succeeded on an append-only table")
	}
}
