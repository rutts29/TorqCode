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
	"slices"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/rutts29/fleet/internal/eventlog"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
)

// schemaVersion is what this binary writes on every event. It reads every version from oldestSchemaVersion up
// to it and refuses anything newer, so a log written by a newer fleetd stops an older one at start with the
// version named, instead of being replayed with events it does not know.
//
//	1  v0.0.1 to 0.0.3
//	2  0.1.0: job_verify_invalidated and speculative_on (batched verification); job_step_failing and
//	   job_step_recovered (a retried landing step, once per run of failures); agent_revoked, lease_evicted,
//	   queue_drain_started, queue_drain_ended, and the optional fields agent_registered.expires_at,
//	   wait_started.at, lease.evicted (operations, review E1/E4); baseline_accepted (fleet baseline accept);
//	   lease.shared (shared leases); overlap_warned (the early overlap warning);
//	   version 1 payloads are unchanged
//
// A version that changes the meaning of an old payload adds its upgrade step in decode.
const (
	SchemaVersion       = schemaVersion // for callers that check what a row was written as
	schemaVersion       = 2
	oldestSchemaVersion = 1
)

// Result is the outcome of one request, rebuilt from its events, so a
// retried request gets the same answer from the log. A queued request's answer
// is its ticket's: queued with its place, granted, or ended, as it stands now.
type Result struct {
	Agent    string          `json:"agent,omitempty"`
	Lease    *lease.Lease    `json:"lease,omitempty"`
	Denial   *lease.Denial   `json:"denial,omitempty"`
	Dropped  []string        `json:"dropped,omitempty"`
	Edit     *lease.Edit     `json:"edit,omitempty"`
	Others   []lease.Blocker `json:"others,omitempty"` // a grant: other agents' live leases on its files (filled by the API)
	Job      *queue.Job      `json:"job,omitempty"`
	EventIDs []int64         `json:"event_ids,omitempty"`
	Replayed bool            `json:"replayed,omitempty"` // the key was seen before; nothing was appended
}

var (
	ErrBroken        = errors.New("in-memory state diverged from the log; restart fleetd to replay")
	ErrKeyReused     = errors.New("this idempotency key was used by another agent or for another kind of request")
	ErrUnknownTicket = errors.New("unknown ticket")
)

// Engine owns the state and the log it is projected from.
type Engine struct {
	log   *eventlog.Log
	clock func() time.Time // the wall clock: what the log records
	mono  func() time.Time // a reading with Go's monotonic clock: how much time really passed

	mu       sync.Mutex
	state    *State
	lastID   int64
	lastNow  time.Time
	lastMono time.Time // mono() when lastNow was taken; zero until the first reading in this process
	broken   error
	watch    map[string]chan struct{} // closed when what the key names changes: "queue", "job:J1", "ticket:7", "" (anything)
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
			s.Digests.record(row.ID, ev)
			lastID, lastAt = row.ID, row.CreatedAt
		}
	}
}

// Open replays the log before accepting anything, records that the daemon
// started, and reaps, which serves any ticket whose turn came while it was down
// (a Serve batch lost to a crash included).
func Open(ctx context.Context, log *eventlog.Log, p lease.Policy, clock func() time.Time) (*Engine, error) {
	s, lastID, lastAt, err := Replay(ctx, log, p)
	if err != nil {
		return nil, err
	}
	e := &Engine{log: log, clock: clock, mono: time.Now, state: s, lastID: lastID, lastNow: lastAt, watch: map[string]chan struct{}{}}
	cmds := []lease.Command{lease.Start{}, lease.Reap{}}
	if s.Queue.Draining { // a drain is for one restart: the new daemon takes landings again
		cmds = append(cmds, queue.Drain{By: "fleetd"})
	}
	for _, cmd := range cmds {
		if _, err := e.Do(ctx, NewKey(), cmd, 0); err != nil {
			return nil, fmt.Errorf("record daemon start: %w", err)
		}
	}
	return e, nil
}

// Do runs a command under an idempotency key. With wait > 0, an acquire or
// extend that cannot be granted takes a ticket, and Do waits up to wait for the
// ticket's turn. Either way it answers with the ticket as it then stands: granted,
// ended, or still queued with its place. The ticket outlives the call:
// WaitTicket picks it up again, and the grant is the same whoever is waiting.
func (e *Engine) Do(ctx context.Context, key string, cmd lease.Command, wait time.Duration) (Result, error) {
	mode := lease.NoWait
	if wait > 0 {
		mode = lease.StartWait
	}
	res, err := e.exec(ctx, key, withWait(cmd, mode))
	if err != nil || wait <= 0 || res.Denial == nil || res.Denial.Reason != lease.Queued {
		return res, err
	}
	out, err := e.WaitTicket(ctx, cmd.Actor(), res.Denial.Ticket, wait)
	out.EventIDs, out.Replayed = res.EventIDs, res.Replayed
	return out, err
}

// WaitTicket blocks until an agent's ticket is granted or ends, or timeout
// passes, and answers with the ticket as it then stands. A grant is confirmed by
// renewing the agent's leases, which takes the new lease from its grace to a full TTL.
func (e *Engine) WaitTicket(ctx context.Context, agent string, ticket uint64, timeout time.Duration) (Result, error) {
	status := func() (*lease.Lease, *lease.Denial) {
		var l *lease.Lease
		var d *lease.Denial
		e.View(func(s *State, now time.Time, _ int64) { l, d = s.Lease.TicketStatus(ticket, now) })
		return l, d
	}
	if l, d := status(); (l == nil && d == nil) || (l != nil && l.Agent != agent) || (d != nil && d.Agent != agent) {
		return Result{}, fmt.Errorf("%w: %d", ErrUnknownTicket, ticket)
	}
	var step time.Duration
	e.View(func(s *State, _ time.Time, _ int64) { step = s.Lease.Policy.RenewStep })
	deadline := time.Now().Add(timeout)
	for { // renew each step: an agent blocked on its ticket is not silent, so neither its place nor its leases lapse
		until := time.Now().Add(step)
		if deadline.Before(until) {
			until = deadline
		}
		wctx, cancel := context.WithDeadline(ctx, until)
		err := e.Await(wctx, fmt.Sprintf("ticket:%d", ticket), func(s *State, now time.Time) bool {
			_, d := s.Lease.TicketStatus(ticket, now)
			return d == nil || d.Reason != lease.Queued
		})
		cancel()
		switch {
		case ctx.Err() != nil:
			return Result{}, ctx.Err() // the caller left; the ticket keeps its place
		case err != nil && !errors.Is(err, context.DeadlineExceeded):
			return Result{}, err
		}
		if err == nil || !time.Now().Before(deadline) {
			break
		}
		if _, err := e.Do(ctx, NewKey(), lease.Touch{Agent: agent}, 0); err != nil {
			return Result{}, err
		}
	}
	if l, _ := status(); l != nil {
		if _, err := e.Do(ctx, NewKey(), lease.Touch{Agent: agent}, 0); err != nil {
			return Result{}, err
		}
	}
	l, d := status()
	return Result{Lease: l, Denial: d}, nil
}

// exec is the ordered write path for one request: check the key, decide, append
// in one transaction, apply. A batch that frees paths, and every Reap, is followed,
// under the same lock, by a Serve batch that grants the tickets whose turn it is.
func (e *Engine) exec(ctx context.Context, key string, cmd lease.Command) (Result, error) {
	e.mu.Lock()
	defer e.mu.Unlock()
	if e.broken != nil {
		return Result{}, e.broken
	}
	kind := fmt.Sprintf("%T", cmd)
	prior, err := e.log.ByIdempotencyKey(ctx, key)
	if err != nil {
		return Result{}, err
	}
	if len(prior) > 0 {
		for _, row := range prior { // the key is bound to who sent it and what it asked for (review B5)
			if k := strings.TrimPrefix(row.IdempotencyKey, key+"#"); row.Actor != cmd.Actor() || (strings.Contains(k, "#") && k[:strings.LastIndex(k, "#")] != kind) {
				return Result{}, ErrKeyReused
			}
		}
		return e.replayed(prior)
	}
	now := e.now()
	evs, err := e.state.Decide(cmd, now)
	if err != nil {
		return Result{}, err
	}
	var res Result
	if len(evs) > 0 {
		stored, err := e.commit(ctx, key+"#"+kind, cmd.Actor(), evs, now)
		if err != nil {
			return Result{}, err
		}
		res = e.outcome(evs, stored, false)
	}
	_, reap := cmd.(lease.Reap)
	if reap || slices.ContainsFunc(evs, func(ev Event) bool { return ev.Lease != nil && lease.Frees(*ev.Lease) }) {
		if sevs, err := e.state.Decide(lease.Serve{}, now); err == nil && len(sevs) > 0 {
			// The request's own batch is written, so its caller can no longer cut this one. If it
			// still fails (or fleetd dies first), every Reap serves again: the reaper's next pass,
			// or Open's at the next start.
			if _, err := e.commit(context.WithoutCancel(ctx), NewKey()+"#"+fmt.Sprintf("%T", lease.Serve{}), "fleetd", sevs, now); err != nil && e.broken != nil {
				return res, e.broken
			}
		}
	}
	return res, nil
}

// commit appends one batch and applies it, then wakes whoever watches what it changed.
func (e *Engine) commit(ctx context.Context, key, actor string, evs []Event, now time.Time) ([]eventlog.Event, error) {
	rows := make([]eventlog.Event, len(evs))
	for i, ev := range evs {
		payload, err := json.Marshal(ev.payload())
		if err != nil {
			return nil, fmt.Errorf("encode %s: %w", ev.Type(), err)
		}
		rows[i] = eventlog.Event{Type: ev.Type(), SchemaVersion: schemaVersion, IdempotencyKey: eventlog.Key(key, i),
			Actor: actor, Payload: payload, CreatedAt: now}
	}
	stored, err := e.log.Append(ctx, rows)
	if err != nil {
		return nil, err
	}
	if stored[0].ID != e.lastID+1 { // ids have no gaps (a refused batch rolls back its ids too)
		e.broken = fmt.Errorf("%w: the log holds events %d to %d that memory never applied", ErrBroken, e.lastID+1, stored[0].ID-1)
		return nil, e.broken
	}
	touched := []string{""}
	for i, ev := range evs {
		touched = append(touched, e.touches(ev)...)
		if err := e.state.Apply(ev); err != nil {
			e.broken = fmt.Errorf("%w: %w", ErrBroken, err)
			return nil, e.broken
		}
		e.state.Digests.record(stored[i].ID, ev)
	}
	e.lastID = stored[len(stored)-1].ID
	for _, k := range touched {
		if ch, ok := e.watch[k]; ok {
			close(ch)
			delete(e.watch, k)
		}
	}
	return stored, nil
}

// touches names what an event changes, for keyed wake-ups: a lane step wakes the
// lander and that job's land_wait; a ticket's end wakes that ticket's waiter. A
// renewal, an edit check or another agent's lease wakes nobody.
func (e *Engine) touches(ev Event) []string {
	if ev.Queue != nil {
		return []string{"queue", "job:" + ev.Queue.Job}
	}
	switch ev.Lease.Type {
	case lease.WaitEnded:
		if w, ok := e.state.Lease.Waits[ev.Lease.Agent]; ok {
			return []string{fmt.Sprintf("ticket:%d", w.Ticket)}
		}
	case lease.LeaseGranted, lease.LeaseExtended:
		if ev.Lease.Ticket != 0 {
			return []string{fmt.Sprintf("ticket:%d", ev.Lease.Ticket)}
		}
	case lease.AgentRegistered, lease.DaemonStarted, lease.LeaseRenewed, lease.LeaseReleased, lease.LeaseFrozen, lease.LeaseUnfrozen,
		lease.LeaseExpired, lease.LeaseDenied, lease.WaitStarted, lease.DeadlockVictim, lease.EditChecked, lease.EditWarned,
		lease.EditWarnCleared, lease.WorkspaceCreated, lease.WorkspaceDestroyed, lease.Exported, lease.AgentRevoked, lease.LeaseEvicted,
		lease.BaselineAccepted, lease.OverlapWarned:
	}
	return nil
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
	res := e.outcome(evs, rows, true)
	res.Replayed = true
	return res, nil
}

func (e *Engine) outcome(evs []Event, rows []eventlog.Event, replay bool) Result {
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
		case lease.AgentRegistered, lease.AgentRevoked:
			res.Agent = ev.Lease.Agent
		case lease.LeaseGranted, lease.LeaseExtended:
			res.Lease, res.Dropped = ev.Lease.Lease, ev.Lease.Dropped
			// A retry after the grant died: say so, never "held" (decisions row 25, as TicketStatus does for F5).
			if l := ev.Lease.Lease; replay && l != nil && !e.state.Lease.Leases[l.ID].Live(e.now()) {
				res.Lease, res.Denial = nil, &lease.Denial{Reason: lease.NotActive, Agent: l.Agent, LeaseID: l.ID, Paths: l.Patterns()}
			}
		case lease.LeaseReleased, lease.LeaseFrozen, lease.LeaseUnfrozen, lease.LeaseEvicted:
			l := e.state.Lease.Leases[ev.Lease.LeaseID]
			res.Lease = &l
		case lease.LeaseDenied:
			res.Denial = ev.Lease.Denial
		case lease.WaitStarted: // queued: answer with the ticket as it stands now
			if ev.Lease.Agent == rows[0].Actor {
				res.Lease, res.Denial = e.state.Lease.TicketStatus(ev.Lease.Ticket, e.now())
				res.Dropped = ev.Lease.Dropped
			}
		case lease.EditChecked:
			res.Edit = ev.Lease.Edit
		case lease.DaemonStarted, lease.LeaseRenewed, lease.LeaseExpired, lease.WaitEnded, lease.DeadlockVictim,
			lease.WorkspaceCreated, lease.WorkspaceDestroyed, lease.EditWarned, lease.EditWarnCleared, lease.Exported, lease.BaselineAccepted, lease.OverlapWarned:
		}
	}
	return res
}

// now is daemon time. The rule: records carry wall-clock time, and durations run on
// the monotonic clock. Daemon time follows the wall clock forward, but when the wall
// clock steps back (seen on the build host: ~0.5 s; a corrected NTP or VM clock: hours)
// it keeps running from where it was at the real rate, so time never repeats and
// never stands still. A lease granted then expires one real TTL later. Across a
// restart there is no monotonic reading to carry over, so the log's last time is the
// floor: a forward step that reached the log stays in the records until the wall
// clock catches up, while durations stay right. Round(0) drops Go's monotonic
// reading so comparisons are on the wall time we store.
func (e *Engine) now() time.Time {
	n, m := e.clock().UTC().Round(0), e.mono()
	floor := e.lastNow
	if !e.lastMono.IsZero() {
		floor = floor.Add(m.Sub(e.lastMono))
	}
	if n.Before(floor) {
		n = floor
	}
	e.lastNow, e.lastMono = n, m
	return n
}

// SetPolicy applies a reloaded lease policy to every decision from now on. Safe live
// because Apply never reads the policy: events carry absolute times, so the log
// replays to the same state whatever policy was in force when it was written.
func (e *Engine) SetPolicy(p lease.Policy) {
	e.mu.Lock()
	defer e.mu.Unlock()
	e.state.Lease.Policy = p
}

// View runs fn on the current state under the lock; fn must not keep it.
func (e *Engine) View(fn func(s *State, now time.Time, lastID int64)) {
	e.mu.Lock()
	defer e.mu.Unlock()
	fn(e.state, e.now(), e.lastID)
}

// Await blocks until cond holds or ctx ends. cond is checked again only when what
// key names changes ("queue", "job:<id>", "ticket:<n>"); "" means any change.
func (e *Engine) Await(ctx context.Context, key string, cond func(s *State, now time.Time) bool) error {
	for {
		e.mu.Lock()
		ok := cond(e.state, e.now())
		ch, has := e.watch[key]
		if !has {
			ch = make(chan struct{})
			e.watch[key] = ch
		}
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

// KeyUsedWithOtherBody finds an earlier use of the client's request key with a request body other than the one
// tagged tag (the API appends "~"+tag to the client's key before Do). It returns the key that earlier use ran
// under (the client's key and its tag) and who sent it.
func (e *Engine) KeyUsedWithOtherBody(ctx context.Context, key, tag string) (usedKey, actor string, ok bool, err error) {
	ev, ok, err := e.log.FirstKeyOutside(ctx, key+"~", key+"~"+tag+"#")
	if err != nil || !ok {
		return "", "", false, err
	}
	used, _, _ := strings.Cut(ev.IdempotencyKey, "#")
	return used, ev.Actor, true, nil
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
	if row.SchemaVersion < oldestSchemaVersion || row.SchemaVersion > schemaVersion {
		return Event{}, fmt.Errorf("event %d: schema version %d, this fleetd reads %d to %d: the log was written by a newer fleetd",
			row.ID, row.SchemaVersion, oldestSchemaVersion, schemaVersion)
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
// the cursor to pass next time. An entry is a landing. The newest landings are
// served from memory; the log is read only for a cursor older than that window.
func (e *Engine) Digest(ctx context.Context, since int64) ([]DigestEntry, int64, error) {
	out := []DigestEntry{}
	cursor := since
	e.mu.Lock()
	d, inWindow := &e.state.Digests, since >= e.state.Digests.floor
	if inWindow {
		i := sort.Search(len(d.entries), func(i int) bool { return d.entries[i].EventID > since })
		out, cursor = append(out, d.entries[i:]...), max(since, e.lastID)
	}
	e.mu.Unlock()
	if inWindow {
		return out, cursor, nil
	}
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
