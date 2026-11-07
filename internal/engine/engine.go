// Package engine is fleetd's single ordered write path. One mutex guards
// one sequence: check the idempotency key, Decide, append the events in one
// transaction, Apply them, wake waiters. Nothing changes state any other way.
package engine

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"sync"
	"time"

	"github.com/rutts29/fleet/internal/eventlog"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
)

const schemaVersion = 1

// Result is the outcome of one request, rebuilt from its events, so a
// retried request gets the same answer from the log.
type Result struct {
	Agent    string        `json:"agent,omitempty"`
	Lease    *lease.Lease  `json:"lease,omitempty"`
	Denial   *lease.Denial `json:"denial,omitempty"`
	Dropped  []string      `json:"dropped,omitempty"`
	Edit     *lease.Edit   `json:"edit,omitempty"`
	Job      *queue.Job    `json:"job,omitempty"`
	EventIDs []int64       `json:"event_ids,omitempty"`
	Replayed bool          `json:"replayed,omitempty"` // the key was seen before; nothing was appended
}

var (
	ErrInProgress = errors.New("a request with this idempotency key is still waiting")
	ErrBroken     = errors.New("in-memory state diverged from the log; restart fleetd to replay")
)

// Engine owns the state and the log it is projected from.
type Engine struct {
	log   *eventlog.Log
	clock func() time.Time

	mu      sync.Mutex
	state   *State
	lastID  int64
	lastNow time.Time
	broken  error
	changed chan struct{} // closed and replaced on every append
}

// Replay rebuilds state from the whole log. It also returns the last event
// id and time, so a clock that is behind the log cannot step time back.
func Replay(ctx context.Context, log *eventlog.Log, p lease.Policy) (*State, int64, time.Time, error) {
	s := NewState(p)
	var lastID int64
	var lastAt time.Time
	for {
		rows, err := log.Since(ctx, lastID, 1000)
		if err != nil || len(rows) == 0 {
			return s, lastID, lastAt, err
		}
		for _, row := range rows {
			ev, err := decode(row)
			if err == nil {
				err = s.Apply(ev)
			}
			if err != nil {
				return nil, 0, time.Time{}, fmt.Errorf("replay event %d: %w", row.ID, err)
			}
			lastID, lastAt = row.ID, row.CreatedAt
		}
	}
}

// Open replays the log before accepting anything, then records that the
// daemon started (which clears waits: blocked connections died with it).
func Open(ctx context.Context, log *eventlog.Log, p lease.Policy, clock func() time.Time) (*Engine, error) {
	s, lastID, lastAt, err := Replay(ctx, log, p)
	if err != nil {
		return nil, err
	}
	e := &Engine{log: log, clock: clock, state: s, lastID: lastID, lastNow: lastAt, changed: make(chan struct{})}
	if _, err := e.Do(ctx, NewKey(), lease.Start{}, 0); err != nil {
		return nil, fmt.Errorf("record daemon start: %w", err)
	}
	return e, nil
}

// Do runs a command under an idempotency key. With wait > 0, a conflicting
// acquire or extend blocks until granted, denied as a deadlock victim, or the
// wait runs out; the wait itself is recorded so deadlock detection stays pure.
func (e *Engine) Do(ctx context.Context, key string, cmd lease.Command, wait time.Duration) (Result, error) {
	seq := 0
	mode := lease.NoWait
	if wait > 0 {
		mode = lease.StartWait
	}
	res, err := e.exec(ctx, key, &seq, withWait(cmd, mode))
	if err != nil || res.Replayed || wait <= 0 || res.Lease != nil || res.Denial != nil {
		return res, err
	}
	deadline := time.NewTimer(wait)
	defer deadline.Stop()
	bg := context.WithoutCancel(ctx) // a dropped client must still end its wait in the log
	for {
		// Take the channel, then decide, then sleep. In the other order a change
		// landing between the attempt and the sleep is missed, and the waiter
		// sleeps a whole renew step on a path that is already free.
		changed, wake := e.wakeup(cmd.Actor())
		res, err = e.exec(bg, key, &seq, withWait(cmd, lease.KeepWaiting))
		if err != nil || res.Lease != nil || res.Denial != nil {
			return res, err
		}
		timer := time.NewTimer(wake)
		select {
		case <-changed:
		case <-timer.C: // a blocker's TTL ran out, or our own leases need renewing
		case <-deadline.C:
			timer.Stop()
			return e.exec(bg, key, &seq, withWait(cmd, lease.FinalAttempt))
		case <-ctx.Done():
			timer.Stop()
			_, err := e.exec(bg, key, &seq, lease.EndWait{Agent: cmd.Actor(), Reason: "cancelled"})
			return Result{}, errors.Join(ctx.Err(), err)
		}
		timer.Stop()
	}
}

// exec is the ordered write path for one attempt.
func (e *Engine) exec(ctx context.Context, key string, seq *int, cmd lease.Command) (Result, error) {
	e.mu.Lock()
	defer e.mu.Unlock()
	if e.broken != nil {
		return Result{}, e.broken
	}
	if *seq == 0 {
		prior, err := e.log.ByIdempotencyKey(ctx, key)
		if err != nil {
			return Result{}, err
		}
		if len(prior) > 0 {
			return e.replayed(prior)
		}
	}
	now := e.now()
	evs, err := e.state.Decide(cmd, now)
	if err != nil || len(evs) == 0 {
		return Result{}, err
	}
	rows := make([]eventlog.Event, len(evs))
	for i, ev := range evs {
		payload, err := json.Marshal(ev.payload())
		if err != nil {
			return Result{}, fmt.Errorf("encode %s: %w", ev.Type(), err)
		}
		rows[i] = eventlog.Event{Type: ev.Type(), SchemaVersion: schemaVersion, IdempotencyKey: eventlog.Key(key, *seq+i),
			Actor: cmd.Actor(), Payload: payload, CreatedAt: now}
	}
	stored, err := e.log.Append(ctx, rows)
	if err != nil {
		return Result{}, err
	}
	*seq += len(rows)
	for _, ev := range evs {
		if err := e.state.Apply(ev); err != nil {
			e.broken = fmt.Errorf("%w: %w", ErrBroken, err)
			return Result{}, e.broken
		}
	}
	e.lastID = stored[len(stored)-1].ID
	close(e.changed)
	e.changed = make(chan struct{})
	return e.outcome(evs, stored), nil
}

// replayed answers a repeated key from the log instead of deciding again.
func (e *Engine) replayed(rows []eventlog.Event) (Result, error) {
	evs := make([]Event, len(rows))
	for i, row := range rows {
		ev, err := decode(row)
		if err != nil {
			return Result{}, err
		}
		evs[i] = ev
	}
	res := e.outcome(evs, rows)
	if last := evs[len(evs)-1].Type(); res.Lease == nil && res.Denial == nil && (last == string(lease.WaitStarted) || last == string(lease.DeadlockVictim)) {
		return Result{}, ErrInProgress
	}
	res.Replayed = true
	return res, nil
}

func (e *Engine) outcome(evs []Event, rows []eventlog.Event) Result {
	var res Result
	for _, row := range rows {
		res.EventIDs = append(res.EventIDs, row.ID)
	}
	for _, ev := range evs {
		if ev.Queue != nil {
			if j, ok := e.state.Queue.Jobs[ev.Queue.Job]; ok {
				res.Job = &j
			}
			continue
		}
		switch ev.Lease.Type {
		case lease.AgentRegistered:
			res.Agent = ev.Lease.Agent
		case lease.LeaseGranted, lease.LeaseExtended:
			res.Lease, res.Dropped = ev.Lease.Lease, ev.Lease.Dropped
		case lease.LeaseReleased, lease.LeaseFrozen, lease.LeaseUnfrozen:
			l := e.state.Lease.Leases[ev.Lease.LeaseID]
			res.Lease = &l
		case lease.LeaseDenied:
			res.Denial = ev.Lease.Denial
		case lease.EditChecked:
			res.Edit = ev.Lease.Edit
		case lease.DaemonStarted, lease.LeaseRenewed, lease.LeaseExpired, lease.WaitStarted, lease.WaitEnded, lease.DeadlockVictim,
			lease.WorkspaceCreated, lease.WorkspaceDestroyed, lease.EditWarned, lease.EditWarnCleared:
		}
	}
	return res
}

// wakeup returns the channel closed on the next change and how long a
// waiter may sleep: until its earliest blocker lapses, and never past the
// renew step, so a blocked agent's own leases stay renewed (review A4).
func (e *Engine) wakeup(agent string) (<-chan struct{}, time.Duration) {
	e.mu.Lock()
	defer e.mu.Unlock()
	now := e.now()
	d := e.state.Lease.Policy.RenewStep
	for _, b := range e.state.Lease.Blockers(agent, now) {
		if !b.FreeAt.IsZero() && b.FreeAt.Sub(now) < d {
			d = b.FreeAt.Sub(now) + time.Millisecond
		}
	}
	return e.changed, max(d, 10*time.Millisecond)
}

// now never goes backwards, even across restarts or wall-clock steps (seen
// on the build host: ~0.5 s jumps back). Round(0) drops Go's monotonic
// reading so the comparison is on the wall time we actually store.
func (e *Engine) now() time.Time {
	n := e.clock().UTC().Round(0)
	if n.Before(e.lastNow) {
		n = e.lastNow
	}
	e.lastNow = n
	return n
}

// View runs fn on the current state under the lock; fn must not keep it.
func (e *Engine) View(fn func(s *State, now time.Time, lastID int64)) {
	e.mu.Lock()
	defer e.mu.Unlock()
	fn(e.state, e.now(), e.lastID)
}

// Await blocks until cond holds (checked after every change) or ctx ends.
func (e *Engine) Await(ctx context.Context, cond func(s *State, now time.Time) bool) error {
	for {
		e.mu.Lock()
		ok, ch := cond(e.state, e.now()), e.changed
		e.mu.Unlock()
		if ok {
			return nil
		}
		select {
		case <-ch:
		case <-ctx.Done():
			return ctx.Err()
		}
	}
}

// Events pages through the log.
func (e *Engine) Events(ctx context.Context, afterID int64, limit int) ([]eventlog.Event, error) {
	return e.log.Since(ctx, afterID, limit)
}

// RunReaper records lease_expired for lapsed leases every interval. It is
// for the audit trail and to wake waiters; grants never depend on it.
func (e *Engine) RunReaper(ctx context.Context, every time.Duration) error {
	t := time.NewTicker(every)
	defer t.Stop()
	for {
		select {
		case <-ctx.Done():
			return nil
		case <-t.C:
			if _, err := e.Do(ctx, NewKey(), lease.Reap{}, 0); err != nil && ctx.Err() == nil {
				return fmt.Errorf("reap: %w", err)
			}
		}
	}
}

// NewKey returns a random 128-bit key (26 base32 characters).
func NewKey() string { return rand.Text() }

func decode(row eventlog.Event) (Event, error) {
	if row.SchemaVersion != schemaVersion {
		return Event{}, fmt.Errorf("event %d: unknown schema version %d", row.ID, row.SchemaVersion)
	}
	if queue.IsEvent(row.Type) {
		var ev queue.Event
		if err := json.Unmarshal(row.Payload, &ev); err != nil {
			return Event{}, fmt.Errorf("event %d: %w", row.ID, err)
		}
		ev.Type = queue.EventType(row.Type)
		return Event{Queue: &ev}, nil
	}
	var ev lease.Event
	if err := json.Unmarshal(row.Payload, &ev); err != nil {
		return Event{}, fmt.Errorf("event %d: %w", row.ID, err)
	}
	ev.Type = lease.EventType(row.Type)
	return Event{Lease: &ev}, nil
}

// initKey makes `fleet init` record trunk's first tip once, however often it runs.
const initKey = "fleet-init"

// RecordTrunkInit appends trunk_initialized directly to the log. `fleet init`
// runs with no daemon (and so no engine); a key that is already there means an
// earlier init recorded the start point, which must not move.
func RecordTrunkInit(ctx context.Context, log *eventlog.Log, tip string, now time.Time) error {
	evs, err := queue.NewState().Decide(queue.ObserveTrunk{Tip: tip}, nil, now)
	if err != nil {
		return err
	}
	payload, err := json.Marshal(evs[0])
	if err != nil {
		return fmt.Errorf("encode %s: %w", evs[0].Type, err)
	}
	_, err = log.Append(ctx, []eventlog.Event{{Type: string(evs[0].Type), SchemaVersion: schemaVersion,
		IdempotencyKey: eventlog.Key(initKey, 0), Actor: queue.ObserveTrunk{}.Actor(), Payload: payload, CreatedAt: now}})
	if errors.Is(err, eventlog.ErrDuplicateKey) {
		return nil
	}
	return err
}

// DigestEntry is one landing's digest and the event id that is its cursor.
type DigestEntry struct {
	EventID int64 `json:"event_id"`
	queue.Digest
}

// Digest returns the digest entries after event id since, oldest first, and
// the cursor to pass next time. The log is the store: an entry is a landing.
func (e *Engine) Digest(ctx context.Context, since int64) ([]DigestEntry, int64, error) {
	out := []DigestEntry{}
	cursor := since
	for {
		rows, err := e.log.Since(ctx, cursor, 1000)
		if err != nil {
			return nil, 0, err
		}
		if len(rows) == 0 {
			return out, cursor, nil
		}
		for _, row := range rows {
			cursor = row.ID
			if row.Type != string(queue.JobLanded) {
				continue
			}
			ev, err := decode(row)
			if err != nil {
				return nil, 0, err
			}
			out = append(out, DigestEntry{EventID: row.ID, Digest: *ev.Queue.Digest})
		}
	}
}

func withWait(cmd lease.Command, m lease.WaitMode) lease.Command {
	switch c := cmd.(type) {
	case lease.Acquire:
		c.Wait = m
		return c
	case lease.Extend:
		c.Wait = m
		return c
	}
	return cmd
}
