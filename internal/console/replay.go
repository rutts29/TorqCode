package console

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"reflect"
	"sort"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/rutts29/fleet/internal/api"
	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/eventlog"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
)

// Replay serves the console from a recorded fleet: the daemon's own event log, folded
// with the daemon's own Apply, to any event in it. Every view is what fleetd's read
// routes would have answered at that event, with "now" the event's time.
type Replay struct {
	dir    string
	policy lease.Policy
	mode   string
	rows   []eventlog.Event
	evs    []engine.Event

	mu     sync.Mutex
	state  *engine.State
	cursor int // events applied to state
}

// FindLog finds events.db under dir: dir itself, dir/.fleet, or dir/fleet-repo/.fleet
// (a benchmark run's directory). It returns the .fleet directory and the log's path.
func FindLog(dir string) (fleetDir, db string, err error) {
	if st, err := os.Stat(dir); err == nil && !st.IsDir() {
		return filepath.Dir(dir), dir, nil
	}
	for _, d := range []string{dir, filepath.Join(dir, ".fleet"), filepath.Join(dir, "fleet-repo", ".fleet")} {
		if _, err := os.Stat(filepath.Join(d, "events.db")); err == nil {
			return d, filepath.Join(d, "events.db"), nil
		}
	}
	return "", "", fmt.Errorf("no events.db in %s, %s/.fleet or %s/fleet-repo/.fleet", dir, dir, dir)
}

// OpenReplay reads the log under dir into memory. The recorded directory is only read:
// the log is copied to scratch first (opening SQLite in WAL mode writes beside it).
// The copy is checked by replaying it with engine.Replay, exactly as fleetd starts,
// and the console's own stepping must reach the same state, or it refuses to serve.
func OpenReplay(ctx context.Context, dir, scratch string) (*Replay, error) {
	fleetDir, db, err := FindLog(dir)
	if err != nil {
		return nil, err
	}
	cfg, err := api.LoadConfig(fleetDir)
	if err != nil {
		return nil, err
	}
	p, err := cfg.Policy(0)
	if err != nil {
		p = lease.DefaultPolicy()
	}
	mode, err := cfg.Mode()
	if err != nil {
		mode = api.LeaseExclusive
	}
	tmp, err := os.MkdirTemp(scratch, "fleet-console-replay-")
	if err != nil {
		return nil, err
	}
	defer func() { _ = os.RemoveAll(tmp) }()
	unlock, err := notRunning(fleetDir)
	if err != nil {
		return nil, err
	}
	for _, suffix := range []string{"", "-wal"} {
		if err := copyFile(db+suffix, filepath.Join(tmp, "events.db"+suffix)); err != nil && !(suffix != "" && errors.Is(err, os.ErrNotExist)) {
			unlock()
			return nil, fmt.Errorf("copy the log: %w", err)
		}
	}
	unlock() // the copy is made: a fleetd may start now
	log, err := eventlog.Open(ctx, filepath.Join(tmp, "events.db"))
	if err != nil {
		return nil, err
	}
	defer func() { _ = log.Close() }()
	want, _, _, err := engine.Replay(ctx, log, p)
	if err != nil {
		return nil, fmt.Errorf("the recorded log does not replay: %w", err)
	}
	r := &Replay{dir: dir, policy: p, mode: mode}
	var last int64
	for {
		rows, err := log.Since(ctx, last, 1000)
		if err != nil {
			return nil, err
		}
		if len(rows) == 0 {
			break
		}
		for _, row := range rows {
			ev, err := decode(row)
			if err != nil {
				return nil, err
			}
			r.rows, r.evs = append(r.rows, row), append(r.evs, ev)
			last = row.ID
		}
	}
	if len(r.rows) == 0 {
		return nil, errors.New("the recorded log is empty")
	}
	if err := r.seek(len(r.rows)); err != nil {
		return nil, err
	}
	if !sameProjection(r.state, want) {
		return nil, errors.New("the console's replay differs from fleetd's: refusing to show it")
	}
	return r, nil
}

// decode is engine's decode (unexported there): a row's type picks the half its
// payload belongs to. engine.Replay above has already checked every schema version.
func decode(row eventlog.Event) (engine.Event, error) {
	if queue.IsEvent(row.Type) {
		var ev queue.Event
		if err := json.Unmarshal(row.Payload, &ev); err != nil {
			return engine.Event{}, fmt.Errorf("event %d: %w", row.ID, err)
		}
		ev.Type = queue.EventType(row.Type)
		return engine.Event{Queue: &ev}, nil
	}
	var ev lease.Event
	if err := json.Unmarshal(row.Payload, &ev); err != nil {
		return engine.Event{}, fmt.Errorf("event %d: %w", row.ID, err)
	}
	ev.Type = lease.EventType(row.Type)
	return engine.Event{Lease: &ev}, nil
}

// sameProjection compares what the views read: every lease, wait, agent, job and the lane.
func sameProjection(a, b *engine.State) bool {
	return reflect.DeepEqual(a.Lease.Leases, b.Lease.Leases) && reflect.DeepEqual(a.Lease.Waits, b.Lease.Waits) &&
		reflect.DeepEqual(a.Lease.Agents, b.Lease.Agents) && a.Lease.Epoch == b.Lease.Epoch &&
		reflect.DeepEqual(a.Queue.Jobs, b.Queue.Jobs) && reflect.DeepEqual(a.Queue.Lane, b.Queue.Lane) &&
		a.Queue.Trunk == b.Queue.Trunk && a.Queue.Paused == b.Queue.Paused
}

// seek leaves state after the first n events: forward from where it stands, or from the start.
func (r *Replay) seek(n int) error {
	if r.state == nil || n < r.cursor {
		r.state, r.cursor = engine.NewState(r.policy), 0
	}
	for ; r.cursor < n; r.cursor++ {
		if err := r.state.Apply(r.evs[r.cursor]); err != nil {
			return fmt.Errorf("replay event %d: %w", r.rows[r.cursor].ID, err)
		}
	}
	return nil
}

// index is how many events are applied at event id at (0: all of them).
func (r *Replay) index(at int64) int {
	if at == 0 {
		return len(r.rows)
	}
	return sort.Search(len(r.rows), func(i int) bool { return r.rows[i].ID > at })
}

// Snapshot is the fleet as it stood just after event at.
func (r *Replay) Snapshot(_ context.Context, at int64) (Snapshot, error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	n := max(r.index(at), 1)
	if err := r.seek(n); err != nil {
		return Snapshot{}, err
	}
	row := r.rows[n-1]
	now, lastID := row.CreatedAt, row.ID
	st := r.state
	s := Snapshot{Mode: "replay", Repo: r.dir, Up: true, Replay: &Position{At: lastID, First: r.rows[0].ID, Last: r.rows[len(r.rows)-1].ID,
		Count: len(r.rows), AtTime: now, FirstTime: r.rows[0].CreatedAt, LastTime: r.rows[len(r.rows)-1].CreatedAt, Source: r.dir,
		ModeFrom: ModeFromConfigNow}}
	var err error
	put := func(dst *json.RawMessage, v any) {
		if err == nil {
			*dst, err = json.Marshal(v)
		}
	}
	put(&s.Health, r.health(st, now, lastID))
	put(&s.Status, r.status(st, now, lastID))
	put(&s.Board, board(st, now))
	put(&s.Queue, queueView(st))
	put(&s.Land, landList(st))
	return s, err
}

// The views below are the API's read handlers (internal/api: board, status,
// queueView, landList, healthView) over a replayed state instead of the live one.

func board(es *engine.State, now time.Time) api.Board {
	b := api.Board{Leases: []lease.Lease{}, Waits: []api.WaitView{}}
	st := es.Lease
	b.Leases = append(b.Leases, st.LiveLeases(now)...)
	for agent, wt := range st.Waits {
		if wt.Live(now) {
			b.Waits = append(b.Waits, api.WaitView{Agent: agent, Patterns: wt.Patterns, Victim: wt.Victim, Ticket: wt.Ticket,
				Blockers: st.Blockers(agent, now), Ahead: st.Ahead(agent, now), Since: wt.Since})
		}
	}
	sort.Slice(b.Leases, func(i, j int) bool { return b.Leases[i].Epoch < b.Leases[j].Epoch })
	sort.Slice(b.Waits, func(i, j int) bool { return b.Waits[i].Agent < b.Waits[j].Agent })
	return b
}

func (r *Replay) status(es *engine.State, now time.Time, lastID int64) api.Status {
	ls := es.Lease
	p := ls.Policy
	st := api.Status{Epoch: ls.Epoch, LastEventID: lastID, Agents: []string{}, Waiting: len(ls.Waits), Now: now,
		LeaseTTL: p.TTL.String(), LeaseWait: p.DefaultWait.String(), TicketWait: p.TicketCap().String(), RenewStep: p.RenewStep.String(),
		MaxPatterns: p.MaxPatterns, HotFiles: p.HotFiles, LeaseMode: r.mode}
	for a := range ls.Agents {
		st.Agents = append(st.Agents, a)
	}
	sort.Strings(st.Agents)
	st.LiveLeases = len(ls.LiveLeases(now))
	return st
}

func queueView(es *engine.State) api.QueueStatus {
	q := es.Queue
	st := api.QueueStatus{Lane: []queue.Job{}, Paused: q.Paused, TrunkMoved: q.TrunkMoved, Trunk: q.Trunk, Draining: q.Draining}
	for _, id := range q.Lane {
		st.Lane = append(st.Lane, q.Jobs[id])
	}
	return st
}

func landList(es *engine.State) api.JobList {
	l := api.JobList{Jobs: []queue.Job{}}
	for _, j := range es.Queue.Jobs {
		l.Jobs = append(l.Jobs, j)
	}
	num := func(j queue.Job) int {
		n, _ := strconv.Atoi(strings.TrimPrefix(j.ID, "J"))
		return n
	}
	sort.Slice(l.Jobs, func(a, b int) bool { return num(l.Jobs[a]) < num(l.Jobs[b]) })
	return l
}

func (r *Replay) health(es *engine.State, now time.Time, lastID int64) api.Health {
	q := es.Queue
	h := api.Health{OK: true, LastEventID: lastID, Draining: q.Draining, Paused: q.Paused, TrunkMoved: q.TrunkMoved != nil, Lane: len(q.Lane), Now: now}
	if j, ok := q.Head(); ok {
		h.Head, h.HeadState = j.ID, string(j.State)
	}
	return h
}

// Events is the recorded log after since, up to event at (0: the end).
func (r *Replay) Events(_ context.Context, since int64, limit int, at int64) (json.RawMessage, error) {
	end := r.index(at)
	out := []eventlog.Event{}
	for _, row := range r.rows[:end] {
		if row.ID > since && len(out) < limit {
			out = append(out, row)
		}
	}
	return json.Marshal(out)
}

// notRunning refuses a .fleet whose fleetd is running: its log and WAL are still being
// written, and two plain file copies could mix two moments. fleetd holds an exclusive
// flock on fleetd.lock while it runs; a shared lock taken here, held until the copy is
// made, proves it is not, and keeps one from starting meanwhile (a fleetd started in
// that instant refuses to start, as with any second fleetd). The lock file is opened
// read-only and never created: a recorded run's directory is only read.
func notRunning(fleetDir string) (unlock func(), err error) {
	f, err := os.Open(filepath.Join(fleetDir, "fleetd.lock"))
	if errors.Is(err, os.ErrNotExist) {
		return func() {}, nil
	}
	if err != nil {
		return nil, fmt.Errorf("check whether fleetd is running: %w", err)
	}
	if err := syscall.Flock(int(f.Fd()), syscall.LOCK_SH|syscall.LOCK_NB); err != nil {
		_ = f.Close()
		if errors.Is(err, syscall.EWOULDBLOCK) {
			return nil, fmt.Errorf("fleetd is running on %s (it holds fleetd.lock), so its log is still being written and a copy now could be torn; "+
				"watch it live with `fleet console`, or replay it once fleetd has stopped", fleetDir)
		}
		return nil, fmt.Errorf("check whether fleetd is running: %w", err)
	}
	return func() { _ = f.Close() }, nil // closing drops the lock
}

func copyFile(src, dst string) error {
	in, err := os.Open(src)
	if err != nil {
		return err
	}
	defer func() { _ = in.Close() }()
	out, err := os.OpenFile(dst, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	if _, err := io.Copy(out, in); err != nil {
		return errors.Join(err, out.Close())
	}
	return out.Close()
}
