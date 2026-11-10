package engine

// Adversarial review of v0.0.1 (reviews/adversarial-v0.0.1/B-core-correctness.md),
// copied from B-evidence/tests/engine and flipped where 0.0.2 fixed the finding: each
// such test now asserts the fix. A test still named ...Bug documents behaviour kept.

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"sync"
	"testing"
	"time"

	"pgregory.net/rapid"

	"github.com/rutts29/fleet/internal/eventlog"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
)

type reviewClock struct {
	mu sync.Mutex
	t  time.Time
}

func (c *reviewClock) now() time.Time { c.mu.Lock(); defer c.mu.Unlock(); return c.t }
func (c *reviewClock) add(d time.Duration) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.t = c.t.Add(d)
}

func reviewOpen(t interface {
	Helper()
	Fatal(...any)
}, path string, p lease.Policy, clock func() time.Time) (*eventlog.Log, *Engine) {
	t.Helper()
	log, err := eventlog.Open(context.Background(), path)
	if err != nil {
		t.Fatal(err)
	}
	e, err := Open(context.Background(), log, p, clock)
	if err != nil {
		t.Fatal(err)
	}
	return log, e
}

func reviewPolicy() lease.Policy {
	p := lease.DefaultPolicy()
	p.RenewStep = time.Hour // a sleeping waiter never wakes on its own during the test
	return p
}

func waitingIn(e *Engine, agent string) bool {
	var ok bool
	e.View(func(s *State, _ time.Time, _ int64) { _, ok = s.Lease.Waits[agent] })
	return ok
}

// F1 (B3), fixed: a blocked lease_acquire cut by a crash keeps its ticket across the
// restart, and a retry under its key answers with that ticket, then with the grant
// once the blocker is gone. Never ErrInProgress.
func TestReviewCrashCutWaitIsRetriedUnderItsKey(t *testing.T) {
	path := filepath.Join(t.TempDir(), "events.db")
	clk := &reviewClock{t: time.Date(2026, 11, 9, 12, 0, 0, 0, time.UTC)}
	_, e1 := reviewOpen(t, path, reviewPolicy(), clk.now)
	ctx := context.Background()
	for _, a := range []string{"a1", "a2"} {
		if _, err := e1.Do(ctx, NewKey(), lease.Register{Agent: a, TokenSHA256: "h-" + a}, 0); err != nil {
			t.Fatal(err)
		}
	}
	held, err := e1.Do(ctx, NewKey(), lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{"rich/table.py"}}, 0)
	if err != nil || held.Lease == nil {
		t.Fatal(held, err)
	}
	const key = "agent-retry-key"
	go func() {
		_, _ = e1.Do(context.Background(), key, lease.Acquire{Agent: "a2", Goal: "g", Paths: []string{"rich/table.py"}}, time.Hour)
	}()
	for !waitingIn(e1, "a2") {
		time.Sleep(time.Millisecond)
	}
	// kill -9: a second engine on the same file is what a restarted fleetd is.
	_, e2 := reviewOpen(t, path, reviewPolicy(), clk.now)
	if !waitingIn(e2, "a2") {
		t.Fatal("the ticket must survive the restart")
	}
	res, err := e2.Do(ctx, key, lease.Acquire{Agent: "a2", Goal: "g", Paths: []string{"rich/table.py"}}, 0)
	if err != nil || !res.Replayed || res.Denial == nil || res.Denial.Reason != lease.Queued {
		t.Fatalf("want the ticket, still queued, on retry after restart, got %+v %v", res, err)
	}
	if res, err := e2.Do(ctx, NewKey(), lease.Release{Agent: "a1", LeaseID: held.Lease.ID}, 0); err != nil || res.Denial != nil {
		t.Fatal(res, err)
	}
	res, err = e2.Do(ctx, key, lease.Acquire{Agent: "a2", Goal: "g", Paths: []string{"rich/table.py"}}, time.Minute)
	if err != nil || res.Lease == nil || res.Lease.Agent != "a2" {
		t.Fatalf("want the grant under the same key, got %+v %v", res, err)
	}
}

// F2 (B4), fixed: a wait cancelled by the client keeps its ticket, and a retry under
// the same key answers with it: never a 200 that says nothing.
func TestReviewCancelledWaitReplaysItsTicket(t *testing.T) {
	path := filepath.Join(t.TempDir(), "events.db")
	clk := &reviewClock{t: time.Date(2026, 11, 9, 12, 0, 0, 0, time.UTC)}
	_, e := reviewOpen(t, path, reviewPolicy(), clk.now)
	ctx := context.Background()
	for _, a := range []string{"a1", "a2"} {
		if _, err := e.Do(ctx, NewKey(), lease.Register{Agent: a, TokenSHA256: "h-" + a}, 0); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{"x.py"}}, 0); err != nil {
		t.Fatal(err)
	}
	cctx, cancel := context.WithCancel(ctx)
	done := make(chan error, 1)
	go func() {
		_, err := e.Do(cctx, "k", lease.Acquire{Agent: "a2", Goal: "g", Paths: []string{"x.py"}}, time.Hour)
		done <- err
	}()
	for !waitingIn(e, "a2") {
		time.Sleep(time.Millisecond)
	}
	cancel()
	if err := <-done; err == nil {
		t.Fatal("the cancelled wait should return an error")
	}
	res, err := e.Do(ctx, "k", lease.Acquire{Agent: "a2", Goal: "g", Paths: []string{"x.py"}}, 0)
	if err != nil {
		t.Fatal(err)
	}
	if !res.Replayed || res.Denial == nil || res.Denial.Reason != lease.Queued || res.Denial.Ticket == 0 || len(res.Denial.Blockers) != 1 {
		t.Fatalf("want the queued ticket with its holder, got %+v", res)
	}
}

// F3 (B5), fixed: the idempotency key is bound to the agent and the kind of request.
// Another agent's key, or an acquire's key on a release, is refused and changes nothing.
func TestReviewKeyIsBoundToAgentAndCommand(t *testing.T) {
	path := filepath.Join(t.TempDir(), "events.db")
	clk := &reviewClock{t: time.Date(2026, 11, 9, 12, 0, 0, 0, time.UTC)}
	_, e := reviewOpen(t, path, reviewPolicy(), clk.now)
	ctx := context.Background()
	for _, a := range []string{"a1", "a2"} {
		if _, err := e.Do(ctx, NewKey(), lease.Register{Agent: a, TokenSHA256: "h-" + a}, 0); err != nil {
			t.Fatal(err)
		}
	}
	got, err := e.Do(ctx, "K", lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{"x.py"}}, 0)
	if err != nil || got.Lease == nil {
		t.Fatal(got, err)
	}
	if other, err := e.Do(ctx, "K", lease.Acquire{Agent: "a2", Goal: "mine", Paths: []string{"y.py"}}, 0); !errors.Is(err, ErrKeyReused) || other.Lease != nil {
		t.Fatalf("a2 must be refused a1's key, got %+v %v", other, err)
	}
	if rel, err := e.Do(ctx, "K", lease.Release{Agent: "a1", LeaseID: got.Lease.ID}, 0); !errors.Is(err, ErrKeyReused) || rel.Lease != nil {
		t.Fatalf("a release under an acquire's key must be refused, got %+v %v", rel, err)
	}
	var st lease.Status
	e.View(func(s *State, _ time.Time, _ int64) { st = s.Lease.Leases[got.Lease.ID].Status })
	if st != lease.Active {
		t.Fatalf("lease should still be active (nothing was released), got %s", st)
	}
}

// F4: a replay answers from the current state for frozen/released/unfrozen and for
// jobs, not from what the request did. A retried land_submit of a job that has
// since been rejected reads "rejected", and its freeze reads "active".
func TestReviewReplayAnswersFromNowNotThenBug(t *testing.T) {
	path := filepath.Join(t.TempDir(), "events.db")
	clk := &reviewClock{t: time.Date(2026, 11, 9, 12, 0, 0, 0, time.UTC)}
	_, e := reviewOpen(t, path, reviewPolicy(), clk.now)
	ctx := context.Background()
	if _, err := e.Do(ctx, NewKey(), lease.Register{Agent: "a1", TokenSHA256: "h"}, 0); err != nil {
		t.Fatal(err)
	}
	if _, err := e.Do(ctx, NewKey(), queue.ObserveTrunk{Tip: "t0"}, 0); err != nil {
		t.Fatal(err)
	}
	l, _ := e.Do(ctx, NewKey(), lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{"x.py"}}, 0)
	first, err := e.Do(ctx, "S", queue.Submit{Agent: "a1", LeaseID: l.Lease.ID, Workspace: "/w", Candidate: "c"}, 0)
	if err != nil || first.Job == nil || first.Job.State != queue.Submitted || first.Lease.Status != lease.Frozen {
		t.Fatal(first, err)
	}
	if _, err := e.Do(ctx, NewKey(), queue.Reject{Job: first.Job.ID, Rejection: queue.Rejection{Reason: queue.VerifierError}}, 0); err != nil {
		t.Fatal(err)
	}
	again, err := e.Do(ctx, "S", queue.Submit{Agent: "a1", LeaseID: l.Lease.ID, Workspace: "/w", Candidate: "c"}, 0)
	if err != nil || !again.Replayed {
		t.Fatal(again, err)
	}
	if again.Job.State != queue.Rejected || again.Lease.Status != lease.Active {
		t.Fatalf("expected the replay to show today's state, got job %s lease %s", again.Job.State, again.Lease.Status)
	}
}

// ---- property: the real engine over the real SQLite log, with restarts ----------

// TestReviewEngineReplayEqualsLive drives random lease and queue commands through
// Engine.Do (the production write path: idempotency lookup, Decide, BEGIN IMMEDIATE
// append, Apply), with reused keys, a clock that jumps and steps back, and
// restarts (a fresh Engine replaying the same file). After every step:
//   - Replay(log) is deeply equal to the live state;
//   - no concrete path is covered by live leases of two agents;
//   - the global epoch never goes back and no lease ID is reused with a different agent;
//   - a key replayed for the same lease command returns the same lease/denial, except
//     that a grant whose lease is no longer live at now replays as a not_active denial
//     naming it: a replay never claims a dead lease is held (decisions row 25).
func TestReviewEngineReplayEqualsLive(t *testing.T) {
	pats := []string{"rich/table.py", "rich", "rich/", "rich/*.py", "rich/**", "rich/t*", "tests/test_*.py", "tests", "Rich/table.py",
		"CHANGELOG.md", "docs/CHANGELOG.md", "rich/{table,box}.py", "./rich/box.py", "rich//box.py", "rich/sub/../box.py"}
	probes := []string{"rich/table.py", "rich/box.py", "rich/sub/x.py", "tests/test_a.py", "tests/a.py", "Rich/table.py", "docs/CHANGELOG.md", "rich/t"}
	agents := []string{"a1", "a2", "a3"}
	base := t.TempDir()
	rapid.Check(t, func(rt *rapid.T) {
		dir, err := os.MkdirTemp(base, "r")
		if err != nil {
			rt.Fatal(err)
		}
		path := filepath.Join(dir, "events.db")
		p := lease.Policy{TTL: 10 * time.Minute, RenewStep: time.Minute, MaxPatterns: 4, HotFiles: []string{"CHANGELOG.md"}}
		clk := &reviewClock{t: time.Date(2026, 11, 9, 12, 0, 0, 0, time.UTC)}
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
		type answer struct {
			l *lease.Lease
			d *lease.Denial
		}
		answers := map[string]answer{}
		sent := map[string]lease.Command{}
		owner := map[string]string{}
		var lastEpoch uint64
		for i := range rapid.IntRange(1, 50).Draw(rt, "steps") {
			switch rapid.IntRange(0, 9).Draw(rt, "clock") {
			case 0:
				clk.add(11 * time.Minute)
			case 1:
				clk.add(-2 * time.Minute)
			default:
				clk.add(time.Duration(rapid.IntRange(0, 120).Draw(rt, "dt")) * time.Second)
			}
			if rapid.IntRange(0, 14).Draw(rt, "restart") == 0 {
				if err := log.Close(); err != nil {
					rt.Fatal(err)
				}
				log, e = reviewOpen(rt, path, p, clk.now)
			}
			var st *State
			e.View(func(s *State, _ time.Time, _ int64) { st = s })
			cmd := reviewCommand(rt, st, agents, pats)
			key := NewKey()
			if len(sent) > 0 && rapid.IntRange(0, 4).Draw(rt, "reuse") == 0 {
				keys := make([]string, 0, len(sent))
				for k := range sent {
					keys = append(keys, k)
				}
				sortStrings(keys)
				key = rapid.SampledFrom(keys).Draw(rt, "key")
				cmd = sent[key] // a retry: the same request again
			}
			res, err := e.Do(ctx, key, cmd, 0)
			if errors.Is(err, ErrBroken) || errors.Is(err, eventlog.ErrDuplicateKey) {
				rt.Fatalf("step %d: %#v: %v", i, cmd, err)
			}
			if err == nil && !res.Replayed {
				sent[key] = cmd
				if _, isLease := cmd.(queue.Command); !isLease {
					answers[key] = answer{res.Lease, res.Denial}
				}
			}
			if err == nil && res.Replayed {
				if a, ok := answers[key]; ok {
					switch cmd.(type) {
					case lease.Acquire, lease.Extend:
						// "Do I hold this?" is a function of now: a grant whose lease has died since
						// replays as a not_active denial naming it (decisions row 25), and only then.
						var dead bool
						if a.l != nil {
							e.View(func(s *State, now time.Time, _ int64) { dead = !s.Lease.Leases[a.l.ID].Live(now) })
						}
						switch {
						case dead && (res.Lease != nil || res.Denial == nil || res.Denial.Reason != lease.NotActive || res.Denial.LeaseID != a.l.ID):
							rt.Fatalf("step %d: replay of %#v claims a dead lease or names another: %+v %+v", i, cmd, res.Lease, res.Denial)
						case !dead && (!reflect.DeepEqual(a.l, res.Lease) || !reflect.DeepEqual(a.d, res.Denial)):
							rt.Fatalf("step %d: replay of %#v differs:\nfirst  %+v %+v\nreplay %+v %+v", i, cmd, a.l, a.d, res.Lease, res.Denial)
						}
					}
				}
			}
			// replay(log) == live
			replayed, _, _, rerr := Replay(ctx, log, p)
			if rerr != nil {
				rt.Fatalf("step %d: replay: %v", i, rerr)
			}
			e.View(func(live *State, now time.Time, _ int64) {
				if !reflect.DeepEqual(live, replayed) {
					rt.Fatalf("step %d after %#v: replayed state differs from live", i, cmd)
				}
				if live.Lease.Epoch < lastEpoch {
					rt.Fatalf("epoch went back %d -> %d", lastEpoch, live.Lease.Epoch)
				}
				lastEpoch = live.Lease.Epoch
				for id, l := range live.Lease.Leases {
					if o, ok := owner[id]; ok && o != l.Agent {
						rt.Fatalf("lease id %s reused: %s then %s", id, o, l.Agent)
					}
					owner[id] = l.Agent
					if l.Epoch > live.Lease.Epoch {
						rt.Fatalf("lease %s epoch %d above global %d", id, l.Epoch, live.Lease.Epoch)
					}
				}
				for _, x := range probes {
					holder := ""
					for _, l := range live.Lease.Leases {
						if !l.Live(now) || !l.Covers(x) {
							continue
						}
						if holder != "" && holder != l.Agent {
							rt.Fatalf("step %d: %s covered by live leases of %s and %s", i, x, holder, l.Agent)
						}
						holder = l.Agent
					}
				}
			})
		}
	})
}

func sortStrings(s []string) {
	for i := 1; i < len(s); i++ {
		for j := i; j > 0 && s[j] < s[j-1]; j-- {
			s[j], s[j-1] = s[j-1], s[j]
		}
	}
}

func reviewCommand(t *rapid.T, s *State, agents, pats []string) lease.Command {
	agent := rapid.SampledFrom(agents).Draw(t, "agent")
	leaseID := "L0"
	if s.Lease.Epoch > 0 {
		leaseID = fmt.Sprintf("L%d", rapid.Uint64Range(1, s.Lease.Epoch).Draw(t, "lease"))
	}
	jobID := "J0"
	if n := s.Queue.NextJob - 1; n > 0 {
		jobID = fmt.Sprintf("J%d", rapid.IntRange(1, n).Draw(t, "job"))
	}
	if rapid.IntRange(0, 19).Draw(t, "ops") == 0 { // the human's operations (review E1, E4) mixed in
		switch rapid.IntRange(0, 3).Draw(t, "op") {
		case 0:
			return lease.Evict{LeaseID: leaseID, Reason: "operator"}
		case 1:
			return lease.Revoke{Agent: agent}
		case 2:
			return queue.Drain{On: true, By: "human"}
		default:
			return queue.Drain{By: "human"}
		}
	}
	some := func(label string) []string { return rapid.SliceOfN(rapid.SampledFrom(pats), 0, 2).Draw(t, label) }
	sha := func(label string) string { return fmt.Sprintf("s%d", rapid.IntRange(0, 4).Draw(t, label)) }
	switch rapid.IntRange(0, 13).Draw(t, "kind") {
	case 0, 1, 2:
		return lease.Acquire{Agent: agent, Goal: "g", Paths: some("paths"), NewPaths: some("new")}
	case 3:
		return lease.Extend{Agent: agent, LeaseID: leaseID, Paths: some("xpaths"), NewPaths: some("xnew")}
	case 4:
		return lease.Release{Agent: agent, LeaseID: leaseID}
	case 5:
		return lease.Touch{Agent: agent}
	case 6:
		return lease.Reap{}
	case 7:
		return lease.EditCheck{Agent: agent, Path: strings.TrimSuffix(rapid.SampledFrom(pats).Draw(t, "edit"), "/")}
	case 8:
		return queue.Submit{Agent: agent, LeaseID: leaseID, Workspace: "/w", Candidate: sha("cand")}
	case 9:
		var j queue.Job
		if h, ok := s.Queue.Head(); ok {
			j = h
		}
		switch j.State {
		case queue.Submitted:
			return queue.CheckDone{Job: j.ID, MergeBase: "b", Paths: []string{rapid.SampledFrom(pats).Draw(t, "touched")}}
		case queue.Checked:
			return queue.RebaseDone{Job: j.ID, Base: s.Queue.Trunk, Rebased: sha("rb")}
		case queue.Rebased:
			return queue.StartVerify{Job: j.ID}
		case queue.Verifying:
			v := rapid.SampledFrom([]string{queue.VerdictPass, queue.VerdictFail, queue.VerdictNeedsHuman, queue.VerdictError}).Draw(t, "v")
			return queue.VerifyDone{Job: j.ID, Attempt: j.Attempt, Verdict: queue.Verdict{Verdict: v}}
		case queue.Landing:
			return queue.LandDone{Job: j.ID}
		case queue.NeedsHuman:
			return queue.Approve{Job: j.ID}
		case queue.Landed, queue.Rejected:
		}
		return lease.Reap{}
	case 10:
		return queue.Reject{Job: jobID, Rejection: queue.Rejection{Reason: queue.VerifierError}}
	case 11:
		return queue.Restart{Job: jobID}
	default:
		return lease.EndWait{Agent: agent, Reason: "x"}
	}
}
