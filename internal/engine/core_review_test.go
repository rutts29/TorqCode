package engine

// Core review for 0.1.0 (reviews/adversarial-0.1.0/core/findings.md), ported from its
// evidence and flipped to assert the fix: each test failed on the tree the review read.

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"pgregory.net/rapid"

	"github.com/rutts29/fleet/internal/eventlog"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
)

func crMust(t testing.TB, e *Engine, cmd lease.Command) Result {
	t.Helper()
	res, err := e.Do(context.Background(), NewKey(), cmd, 0)
	if err != nil {
		t.Fatalf("%#v: %v", cmd, err)
	}
	return res
}

// crQueued takes a ticket for agent on paths (the call's wait is cut at 1 ms).
func crQueued(t testing.TB, e *Engine, agent string, paths ...string) uint64 {
	t.Helper()
	res, err := e.Do(context.Background(), NewKey(), lease.Acquire{Agent: agent, Goal: "g", Paths: paths}, time.Millisecond)
	if err != nil || res.Denial == nil || res.Denial.Reason != lease.Queued {
		t.Fatalf("expected a ticket: %+v %v", res, err)
	}
	return res.Denial.Ticket
}

func crTicket(e *Engine, n uint64) (l *lease.Lease, d *lease.Denial) {
	e.View(func(s *State, now time.Time, _ int64) { l, d = s.Lease.TicketStatus(n, now) })
	return l, d
}

// crInStep fails unless the log's last id is the engine's: no row is in the log that memory
// has not applied, which is the whole of F1.
// crT is what the checks need from *testing.T and *rapid.T alike.
type crT interface {
	Helper()
	Fatal(...any)
	Fatalf(string, ...any)
}

func crInStep(t crT, e *Engine, log *eventlog.Log, when string) {
	t.Helper()
	var last int64
	e.View(func(_ *State, _ time.Time, id int64) { last = id })
	rows, err := log.Since(context.Background(), last, 10)
	if err != nil {
		t.Fatal(err)
	}
	if len(rows) > 0 {
		t.Fatalf("%s: the log holds event %d (%s) beyond the engine's last id %d", when, rows[0].ID, rows[0].Type, last)
	}
}

func crReplayEqualsLive(t crT, e *Engine, log *eventlog.Log, p lease.Policy, when string) {
	t.Helper()
	replayed, _, _, err := Replay(context.Background(), log, p)
	if err != nil {
		t.Fatalf("%s: replay: %v", when, err)
	}
	e.View(func(live *State, _ time.Time, _ int64) {
		if !reflect.DeepEqual(live, replayed) {
			t.Fatalf("%s: live state differs from Replay(log)", when)
		}
	})
}

// F1: an acquire whose caller hangs up at any moment is either in the log and in memory
// (and answered as granted), or in neither (and answered with an error). Before the fix the
// driver reported a committed batch as cancelled: the grant was in the log, not in memory,
// and the next agent got the same lease id.
func TestCancelledDoIsAllOrNothing(t *testing.T) {
	ctx := context.Background()
	p := lease.DefaultPolicy()
	path := filepath.Join(t.TempDir(), "events.db")
	log, e := reviewOpen(t, path, p, time.Now)
	defer func() { _ = log.Close() }()
	for _, a := range []string{"a1", "a2"} {
		crMust(t, e, lease.Register{Agent: a, TokenSHA256: "h-" + a})
	}
	var cut, done int
	for i := range 600 {
		file := fmt.Sprintf("src/f%d.py", i)
		key := NewKey()
		cctx, cancel := context.WithCancel(ctx)
		if i%7 == 0 { // ended before the call
			cancel()
		}
		go func(d time.Duration) { time.Sleep(d); cancel() }(time.Duration(i%400) * 10 * time.Microsecond)
		res, err := e.Do(cctx, key, lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{file}}, 0)
		cancel()
		crInStep(t, e, log, fmt.Sprintf("iteration %d (err=%v)", i, err))
		rows, qerr := log.ByIdempotencyKey(ctx, key)
		if qerr != nil {
			t.Fatal(qerr)
		}
		if (err == nil) != (len(rows) > 0) {
			t.Fatalf("iteration %d: Do returned %v and the log holds %d row(s) for its key", i, err, len(rows))
		}
		// Whatever the first call was told, the next agent is told the truth about the path,
		// and the first agent's retry under its key answers what the log holds.
		r2 := crMust(t, e, lease.Acquire{Agent: "a2", Goal: "g", Paths: []string{file}})
		retry, rerr := e.Do(ctx, key, lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{file}}, 0)
		if rerr != nil {
			t.Fatalf("iteration %d: retry: %v", i, rerr)
		}
		if err == nil {
			done++
			if r2.Lease != nil || retry.Lease == nil || retry.Lease.ID != res.Lease.ID || !retry.Replayed {
				t.Fatalf("iteration %d: a1 holds %s; a2 got %+v; a1's retry got %+v", i, res.Lease.ID, r2.Lease, retry)
			}
		} else {
			cut++
			if r2.Lease == nil || retry.Replayed || retry.Lease != nil {
				t.Fatalf("iteration %d: nothing was written, so a2 gets the path and a1's retry runs anew: a2 %+v, a1 %+v", i, r2, retry)
			}
			res.Lease = r2.Lease
		}
		for _, l := range []*lease.Lease{res.Lease, retry.Lease} {
			if l != nil && l.Status == lease.Active {
				var live bool
				e.View(func(s *State, now time.Time, _ int64) { live = s.Lease.Leases[l.ID].Live(now) })
				if live {
					crMust(t, e, lease.Release{Agent: l.Agent, LeaseID: l.ID})
				}
			}
		}
		if i%150 == 0 {
			crReplayEqualsLive(t, e, log, p, fmt.Sprintf("iteration %d", i))
		}
	}
	crReplayEqualsLive(t, e, log, p, "the end")
	t.Logf("600 acquires cut at 0 to 4 ms: %d refused before the write, %d written and answered", cut, done)
	if cut == 0 || done == 0 {
		t.Fatalf("the cut delays should produce both outcomes: %d cut, %d done", cut, done)
	}
	if _, err := Open(ctx, log, p, time.Now); err != nil {
		t.Fatalf("the log no longer replays: %v", err)
	}
}

// F1, detection: a row in the log that memory never applied (here written behind the
// engine's back, which is what a commit reported as failed used to leave) stops the engine
// at its next write, by name; a fresh Open on the same log replays it and works.
func TestGapInTheLogStopsTheEngine(t *testing.T) {
	ctx := context.Background()
	p := lease.DefaultPolicy()
	path := filepath.Join(t.TempDir(), "events.db")
	log, e := reviewOpen(t, path, p, time.Now)
	defer func() { _ = log.Close() }()
	crMust(t, e, lease.Register{Agent: "a1", TokenSHA256: "h"})
	payload, _ := json.Marshal(lease.Event{})
	if _, err := log.Append(ctx, []eventlog.Event{{Type: string(lease.DaemonStarted), SchemaVersion: SchemaVersion,
		IdempotencyKey: eventlog.Key(NewKey(), 0), Actor: "fleetd", Payload: payload, CreatedAt: time.Now()}}); err != nil {
		t.Fatal(err)
	}
	_, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{"a.py"}}, 0)
	if !errors.Is(err, ErrBroken) || !strings.Contains(err.Error(), "never applied") {
		t.Fatalf("want ErrBroken naming the gap, got %v", err)
	}
	if _, err := e.Do(ctx, NewKey(), lease.Touch{Agent: "a1"}, 0); !errors.Is(err, ErrBroken) {
		t.Fatalf("a broken engine stays stopped, got %v", err)
	}
	e2, err := Open(ctx, log, p, time.Now)
	if err != nil {
		t.Fatalf("a restart replays the log: %v", err)
	}
	res := crMust(t, e2, lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{"b.py"}})
	if res.Lease == nil {
		t.Fatalf("after the restart: %+v", res)
	}
	crInStep(t, e2, log, "after the restart")
}

// The gap check never fires on a healthy log: an empty one, one reopened many times, and
// one with a refused (rolled back) batch in its history.
func TestNoGapOnAHealthyLog(t *testing.T) {
	ctx := context.Background()
	p := lease.DefaultPolicy()
	path := filepath.Join(t.TempDir(), "events.db")
	for i := range 5 {
		log, e := reviewOpen(t, path, p, time.Now)
		crMust(t, e, lease.Register{Agent: fmt.Sprintf("a%d", i), TokenSHA256: fmt.Sprintf("h%d", i)})
		if _, err := e.Do(ctx, NewKey(), lease.Register{Agent: fmt.Sprintf("a%d", i), TokenSHA256: "x"}, 0); !errors.Is(err, lease.ErrAgentExists) {
			t.Fatal(err)
		}
		// A batch the log refuses (a key already there) rolls back whole and leaves no gap.
		if _, err := log.Append(ctx, []eventlog.Event{{Type: string(lease.DaemonStarted), SchemaVersion: SchemaVersion,
			IdempotencyKey: eventlog.Key("fleet-init", 0), Actor: "fleetd", Payload: []byte(`{}`), CreatedAt: time.Now()}}); err != nil && !errors.Is(err, eventlog.ErrDuplicateKey) {
			t.Fatal(err)
		}
		if err := log.Close(); err != nil {
			t.Fatal(err)
		}
	}
	log, e := reviewOpen(t, path, p, time.Now)
	defer func() { _ = log.Close() }()
	crMust(t, e, lease.Acquire{Agent: "a0", Goal: "g", Paths: []string{"a.py"}})
	crInStep(t, e, log, "after five restarts")
}

// The engine property test with callers that hang up: the same random commands, reused
// keys, a clock that jumps, restarts, and every call made on a context that is live,
// already ended, or ended a random few microseconds in. After every step the log holds
// nothing memory has not applied, Replay(log) equals the live state, and the engine never
// reports itself broken.
func TestReviewEngineReplayEqualsLiveWhileCallersHangUp(t *testing.T) {
	pats := []string{"rich/table.py", "rich", "rich/*.py", "rich/**", "tests/test_*.py", "CHANGELOG.md", "rich/{table,box}.py"}
	agents := []string{"a1", "a2", "a3"}
	base := t.TempDir()
	rapid.Check(t, func(rt *rapid.T) {
		dir, err := os.MkdirTemp(base, "r")
		if err != nil {
			rt.Fatal(err)
		}
		path := filepath.Join(dir, "events.db")
		p := lease.Policy{TTL: 10 * time.Minute, RenewStep: time.Minute, MaxPatterns: 4, HotFiles: []string{"CHANGELOG.md"}}
		clk := &reviewClock{t: time.Date(2026, 11, 10, 12, 0, 0, 0, time.UTC)}
		ctx := context.Background()
		log, e := reviewOpen(rt, path, p, clk.now)
		defer func() { _ = log.Close() }()
		for _, a := range agents {
			if _, err := e.Do(ctx, NewKey(), lease.Register{Agent: a, TokenSHA256: "h-" + a}, 0); err != nil {
				rt.Fatal(err)
			}
		}
		if _, err := e.Do(ctx, NewKey(), queue.ObserveTrunk{Tip: "t0"}, 0); err != nil {
			rt.Fatal(err)
		}
		sent := map[string]lease.Command{}
		var keys []string
		for i := range rapid.IntRange(1, 25).Draw(rt, "steps") {
			clk.add(time.Duration(rapid.IntRange(0, 400).Draw(rt, "dt")) * time.Second)
			if rapid.IntRange(0, 14).Draw(rt, "restart") == 0 {
				if err := log.Close(); err != nil {
					rt.Fatal(err)
				}
				log, e = reviewOpen(rt, path, p, clk.now)
			}
			var st *State
			e.View(func(s *State, _ time.Time, _ int64) { st = s })
			cmd, key := reviewCommand(rt, st, agents, pats), NewKey()
			if len(keys) > 0 && rapid.IntRange(0, 4).Draw(rt, "reuse") == 0 {
				key = rapid.SampledFrom(keys).Draw(rt, "key")
				cmd = sent[key]
			}
			cctx, cancel := context.WithCancel(ctx)
			switch rapid.IntRange(0, 2).Draw(rt, "hangup") {
			case 0: // a caller that stays
			case 1:
				cancel()
			default:
				go func(d time.Duration) { time.Sleep(d); cancel() }(time.Duration(rapid.IntRange(0, 3000).Draw(rt, "cut_us")) * time.Microsecond)
			}
			_, err := e.Do(cctx, key, cmd, 0)
			cancel()
			if errors.Is(err, ErrBroken) || errors.Is(err, eventlog.ErrDuplicateKey) {
				rt.Fatalf("step %d: %#v: %v", i, cmd, err)
			}
			if _, ok := sent[key]; !ok {
				sent[key], keys = cmd, append(keys, key)
			}
			crInStep(rt, e, log, fmt.Sprintf("step %d after %#v (err=%v)", i, cmd, err))
			crReplayEqualsLive(rt, e, log, p, fmt.Sprintf("step %d after %#v", i, cmd))
		}
	})
}

// F3, the crash: fleetd dies after the release's COMMIT and before the Serve batch's.
// The restart serves the ticket (Open runs Reap, and Serve after every Reap).
func TestTicketServedAtStartWhenServeBatchWasLost(t *testing.T) {
	ctx := context.Background()
	path := filepath.Join(t.TempDir(), "events.db")
	clk := &reviewClock{t: time.Date(2026, 11, 10, 12, 0, 0, 0, time.UTC)}
	p := lease.DefaultPolicy()
	log, e := reviewOpen(t, path, p, clk.now)
	defer func() { _ = log.Close() }()
	for _, a := range []string{"a1", "a2", "a3"} {
		crMust(t, e, lease.Register{Agent: a, TokenSHA256: "h-" + a})
	}
	l1 := crMust(t, e, lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{"hub.py"}}).Lease
	tk := crQueued(t, e, "a2", "hub.py")
	crMust(t, e, lease.Acquire{Agent: "a3", Goal: "g", Paths: []string{"unrelated.py"}})
	// kill -9 after the release's COMMIT, before the Serve batch's.
	payload, _ := json.Marshal(lease.Event{Agent: "a1", LeaseID: l1.ID})
	clk.add(time.Second)
	if _, err := log.Append(ctx, []eventlog.Event{{Type: string(lease.LeaseReleased), SchemaVersion: SchemaVersion,
		IdempotencyKey: eventlog.Key(NewKey()+"#lease.Release", 0), Actor: "a1", Payload: payload, CreatedAt: clk.now()}}); err != nil {
		t.Fatal(err)
	}
	e, err := Open(ctx, log, p, clk.now) // fleetd starts again
	if err != nil {
		t.Fatal(err)
	}
	if l, d := crTicket(e, tk); l == nil || l.Agent != "a2" || l.Status != lease.Active {
		t.Fatalf("after the restart ticket %d should be granted to a2, got lease=%+v denial=%+v", tk, l, d)
	}
	crInStep(t, e, log, "after the restart")
}

// F3, no crash: the release is applied and the Serve batch is not (here by committing the
// release alone, inside the engine, which is what a lost Serve append leaves). The next
// reaper pass serves the ticket, although it expires nothing.
func TestReapServesATicketWhoseTurnCame(t *testing.T) {
	ctx := context.Background()
	clk := &reviewClock{t: time.Date(2026, 11, 10, 12, 0, 0, 0, time.UTC)}
	p := lease.DefaultPolicy()
	log, e := reviewOpen(t, filepath.Join(t.TempDir(), "events.db"), p, clk.now)
	defer func() { _ = log.Close() }()
	for _, a := range []string{"a1", "a2"} {
		crMust(t, e, lease.Register{Agent: a, TokenSHA256: "h-" + a})
	}
	l1 := crMust(t, e, lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{"hub.py"}}).Lease
	tk := crQueued(t, e, "a2", "hub.py")
	e.mu.Lock()
	now := e.now()
	evs, err := e.state.Decide(lease.Release{Agent: "a1", LeaseID: l1.ID}, now)
	if err == nil {
		_, err = e.commit(ctx, NewKey()+"#lease.Release", "a1", evs, now)
	}
	e.mu.Unlock()
	if err != nil {
		t.Fatal(err)
	}
	if l, d := crTicket(e, tk); l != nil || d == nil || d.Reason != lease.Queued || len(d.Blockers) != 0 {
		t.Fatalf("set-up: the ticket should be queued behind nothing, got %+v %+v", l, d)
	}
	var before int64
	e.View(func(_ *State, _ time.Time, id int64) { before = id })
	crMust(t, e, lease.Reap{})
	if l, d := crTicket(e, tk); l == nil || l.Agent != "a2" {
		t.Fatalf("a reaper pass should serve ticket %d, got %+v %+v", tk, l, d)
	}
	// Serve with nothing to grant writes nothing.
	var mid, after int64
	e.View(func(_ *State, _ time.Time, id int64) { mid = id })
	crMust(t, e, lease.Reap{})
	e.View(func(_ *State, _ time.Time, id int64) { after = id })
	if mid == before || after != mid {
		t.Fatalf("one Serve batch, then nothing: ids %d -> %d -> %d", before, mid, after)
	}
	crReplayEqualsLive(t, e, log, p, "the end")
}

// F3 through the real write path: the releasing caller hangs up a few hundred microseconds
// in. Whatever it was told, the log and memory agree, and once the release is applied the
// ticket is granted, at the latest by the next reaper pass.
func TestReleaseCutBeforeServeStillServes(t *testing.T) {
	ctx := context.Background()
	clk := &reviewClock{t: time.Date(2026, 11, 10, 12, 0, 0, 0, time.UTC)}
	p := lease.DefaultPolicy()
	log, e := reviewOpen(t, filepath.Join(t.TempDir(), "events.db"), p, clk.now)
	defer func() { _ = log.Close() }()
	for _, a := range []string{"a1", "a2"} {
		crMust(t, e, lease.Register{Agent: a, TokenSHA256: "h-" + a})
	}
	var reaped int
	for i := range 200 {
		file := fmt.Sprintf("hub%d.py", i)
		l1 := crMust(t, e, lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{file}}).Lease
		tk := crQueued(t, e, "a2", file)
		cctx, cancel := context.WithCancel(ctx)
		go func(d time.Duration) { time.Sleep(d); cancel() }(time.Duration(50+i%300) * 2 * time.Microsecond)
		_, err := e.Do(cctx, NewKey(), lease.Release{Agent: "a1", LeaseID: l1.ID}, 0)
		cancel()
		crInStep(t, e, log, fmt.Sprintf("iteration %d", i))
		if err != nil { // refused before the write: nothing happened, do it again
			crMust(t, e, lease.Release{Agent: "a1", LeaseID: l1.ID})
		}
		l2, _ := crTicket(e, tk)
		if l2 == nil {
			reaped++
			crMust(t, e, lease.Reap{})
			if l2, _ = crTicket(e, tk); l2 == nil {
				t.Fatalf("iteration %d: the release is applied and a reaper pass did not serve ticket %d", i, tk)
			}
		}
		crMust(t, e, lease.Release{Agent: "a2", LeaseID: l2.ID})
	}
	crReplayEqualsLive(t, e, log, p, "the end")
	t.Logf("200 cut releases: %d needed a reaper pass to serve", reaped)
}

// F5: a ticket is granted while its agent is away, the grace passes, the lease lapses and
// another agent takes the path. The first agent's wait on its ticket says the lease is not
// active and names it; before the fix it answered with the dead lease and no denial.
func TestWaitOnATicketWhoseLeaseDiedIsDenied(t *testing.T) {
	clk := &reviewClock{t: time.Date(2026, 11, 10, 12, 0, 0, 0, time.UTC)}
	log, e := reviewOpen(t, filepath.Join(t.TempDir(), "events.db"), lease.DefaultPolicy(), clk.now)
	defer func() { _ = log.Close() }()
	for _, a := range []string{"a1", "a2", "a3"} {
		crMust(t, e, lease.Register{Agent: a, TokenSHA256: "h-" + a})
	}
	l1 := crMust(t, e, lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{"hub.py"}}).Lease
	tk := crQueued(t, e, "a2", "hub.py")
	crMust(t, e, lease.Release{Agent: "a1", LeaseID: l1.ID}) // serves a2's ticket with a 2 minute grace
	granted, _ := crTicket(e, tk)
	if granted == nil {
		t.Fatal("set-up: the release should serve the ticket")
	}
	clk.add(3 * time.Minute)
	if l, d := crTicket(e, tk); l != nil || d == nil || d.Reason != lease.NotActive || d.LeaseID != granted.ID || d.Agent != "a2" {
		t.Fatalf("lapsed, not yet reaped: want not_active naming %s, got %+v %+v", granted.ID, l, d)
	}
	crMust(t, e, lease.Reap{})
	l3 := crMust(t, e, lease.Acquire{Agent: "a3", Goal: "g", Paths: []string{"hub.py"}}).Lease
	if l3 == nil {
		t.Fatal("a3 should get the path")
	}
	res, err := e.WaitTicket(context.Background(), "a2", tk, time.Second)
	if err != nil {
		t.Fatal(err)
	}
	if res.Lease != nil || res.Denial == nil || res.Denial.Reason != lease.NotActive || res.Denial.LeaseID != granted.ID {
		t.Fatalf("want a not_active denial naming %s, got lease=%+v denial=%+v", granted.ID, res.Lease, res.Denial)
	}
	// While the lease lives, the wait answers with it, as before.
	l4 := crMust(t, e, lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{"x.py"}}).Lease
	tk2 := crQueued(t, e, "a2", "x.py")
	crMust(t, e, lease.Release{Agent: "a1", LeaseID: l4.ID})
	if res, err := e.WaitTicket(context.Background(), "a2", tk2, time.Second); err != nil || res.Lease == nil || res.Denial != nil {
		t.Fatalf("a live grant: %+v %v", res, err)
	}
}

// F7: a job of a revoked agent is rejected. Its lease is freed, not handed back for a fresh
// TTL to an agent that can no longer call, and a ticket waiting on it is served in the
// same call.
func TestRejectedJobOfRevokedAgentFreesItsLease(t *testing.T) {
	clk := &reviewClock{t: time.Date(2026, 11, 10, 12, 0, 0, 0, time.UTC)}
	p := lease.DefaultPolicy()
	log, e := reviewOpen(t, filepath.Join(t.TempDir(), "events.db"), p, clk.now)
	defer func() { _ = log.Close() }()
	for _, a := range []string{"a1", "a2"} {
		crMust(t, e, lease.Register{Agent: a, TokenSHA256: "h-" + a})
	}
	crMust(t, e, lease.Register{Agent: "a3", TokenSHA256: "h-a3", TTL: 10 * time.Minute}) // its token expires at 12:10
	crMust(t, e, queue.ObserveTrunk{Tip: "t0"})
	l1 := crMust(t, e, lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{"hub.py"}}).Lease
	job := crMust(t, e, queue.Submit{Agent: "a1", LeaseID: l1.ID, Workspace: "/w", Candidate: "c"}).Job
	l3 := crMust(t, e, lease.Acquire{Agent: "a3", Goal: "g", Paths: []string{"exp.py"}}).Lease
	job3 := crMust(t, e, queue.Submit{Agent: "a3", LeaseID: l3.ID, Workspace: "/w3", Candidate: "c3"}).Job
	tk := crQueued(t, e, "a2", "hub.py")
	crMust(t, e, lease.Revoke{Agent: "a1"})
	clk.add(29 * time.Minute)
	crMust(t, e, lease.Touch{Agent: "a2"})
	res := crMust(t, e, queue.Reject{Job: job.ID, Width: 1, Rejection: queue.Rejection{Reason: queue.VerifierError}})
	if res.Lease == nil || res.Lease.Status != lease.Released {
		t.Fatalf("the rejected job's lease should be released, got %+v", res.Lease)
	}
	if l, d := crTicket(e, tk); l == nil || l.Agent != "a2" {
		t.Fatalf("a2's ticket should be served in the same call, got %+v %+v", l, d)
	}
	// The same for a token that expired rather than being revoked.
	if res := crMust(t, e, queue.Reject{Job: job3.ID, Width: 1, Rejection: queue.Rejection{Reason: queue.VerifierError}}); res.Lease == nil || res.Lease.Status != lease.Released {
		t.Fatalf("the rejected job of an expired agent: its lease should be released, got %+v", res.Lease)
	}
	// An agent whose token still works gets its lease back, as before.
	l2 := crMust(t, e, lease.Acquire{Agent: "a2", Goal: "g", Paths: []string{"own.py"}}).Lease
	job2 := crMust(t, e, queue.Submit{Agent: "a2", LeaseID: l2.ID, Workspace: "/w", Candidate: "c2"}).Job
	crMust(t, e, queue.Reject{Job: job2.ID, Width: 1, Rejection: queue.Rejection{Reason: queue.VerifierError}})
	var st lease.Status
	e.View(func(s *State, _ time.Time, _ int64) { st = s.Lease.Leases[l2.ID].Status })
	if st != lease.Active {
		t.Fatalf("a live agent's rejected lease should be active again, got %s", st)
	}
	crReplayEqualsLive(t, e, log, p, "the end")
}

// F8: a lapsed ticket the reaper has not ended yet is ended with "expired" in the batch that
// gives its agent a new one, so a wait on the old ticket says "expired", not "unknown".
func TestLapsedTicketOverwrittenReadsExpired(t *testing.T) {
	clk := &reviewClock{t: time.Date(2026, 11, 10, 12, 0, 0, 0, time.UTC)}
	p := lease.DefaultPolicy()
	log, e := reviewOpen(t, filepath.Join(t.TempDir(), "events.db"), p, clk.now)
	defer func() { _ = log.Close() }()
	for _, a := range []string{"a1", "a2"} {
		crMust(t, e, lease.Register{Agent: a, TokenSHA256: "h-" + a})
	}
	crMust(t, e, lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{"hub.py"}})
	t1 := crQueued(t, e, "a2", "hub.py")
	for range 31 { // a1 keeps its lease alive; a2 is silent for 31 minutes
		clk.add(time.Minute)
		crMust(t, e, lease.Touch{Agent: "a1"})
	}
	t2 := crQueued(t, e, "a2", "hub.py") // before the reaper's next pass
	if t2 == t1 {
		t.Fatal("expected a new ticket")
	}
	if l, d := crTicket(e, t1); l != nil || d == nil || d.Reason != lease.Lapsed {
		t.Fatalf("ticket %d should read expired, got %+v %+v", t1, l, d)
	}
	res, err := e.WaitTicket(context.Background(), "a2", t1, time.Millisecond)
	if err != nil || res.Denial == nil || res.Denial.Reason != lease.Lapsed {
		t.Fatalf("a wait on the old ticket: %+v %v", res, err)
	}
	crReplayEqualsLive(t, e, log, p, "the end")
}

// F8 on the deadlock branch: an agent whose ticket lapsed asks again and would close a
// cycle. The batch ends the lapsed ticket and denies the request; it replays.
func TestLapsedTicketEndedOnADeadlockDenial(t *testing.T) {
	clk := &reviewClock{t: time.Date(2026, 11, 10, 12, 0, 0, 0, time.UTC)}
	p := lease.DefaultPolicy()
	log, e := reviewOpen(t, filepath.Join(t.TempDir(), "events.db"), p, clk.now)
	defer func() { _ = log.Close() }()
	for _, a := range []string{"a1", "a2", "a3"} {
		crMust(t, e, lease.Register{Agent: a, TokenSHA256: "h-" + a})
	}
	crMust(t, e, queue.ObserveTrunk{Tip: "t0"})
	crMust(t, e, lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{"x.py"}})
	ly := crMust(t, e, lease.Acquire{Agent: "a2", Goal: "g", Paths: []string{"y.py"}}).Lease
	crMust(t, e, queue.Submit{Agent: "a2", LeaseID: ly.ID, Workspace: "/w", Candidate: "c"}) // frozen: live while a2 is silent
	crMust(t, e, lease.Acquire{Agent: "a3", Goal: "g", Paths: []string{"z.py"}})
	t1 := crQueued(t, e, "a2", "z.py")
	crQueued(t, e, "a1", "y.py") // a1 waits for a2
	for range 31 {
		clk.add(time.Minute)
		crMust(t, e, lease.Touch{Agent: "a1"})
		crMust(t, e, lease.Touch{Agent: "a3"})
	}
	res, err := e.Do(context.Background(), NewKey(), lease.Acquire{Agent: "a2", Goal: "g", Paths: []string{"x.py"}}, time.Millisecond)
	if err != nil || res.Denial == nil || res.Denial.Reason != lease.Deadlock {
		t.Fatalf("want a deadlock denial, got %+v %v", res, err)
	}
	if l, d := crTicket(e, t1); l != nil || d == nil || d.Reason != lease.Lapsed {
		t.Fatalf("ticket %d should read expired, got %+v %+v", t1, l, d)
	}
	crReplayEqualsLive(t, e, log, p, "the end")
}
