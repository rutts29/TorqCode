package engine

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"path/filepath"
	"reflect"
	"sync"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/eventlog"
	"github.com/rutts29/fleet/internal/lease"
	"pgregory.net/rapid"
)

type fakeClock struct {
	mu sync.Mutex
	t  time.Time
}

func (c *fakeClock) Now() time.Time { c.mu.Lock(); defer c.mu.Unlock(); return c.t }
func (c *fakeClock) Add(d time.Duration) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.t = c.t.Add(d)
}

func openEngine(t testing.TB, path string, clock func() time.Time) (*Engine, *eventlog.Log) {
	t.Helper()
	log, err := eventlog.Open(context.Background(), path)
	if err != nil {
		t.Fatal(err)
	}
	e, err := Open(context.Background(), log, lease.DefaultPolicy(), clock)
	if err != nil {
		t.Fatal(err)
	}
	return e, log
}

func register(t testing.TB, e *Engine, names ...string) {
	t.Helper()
	for _, n := range names {
		if _, err := e.Do(context.Background(), NewKey(), lease.Register{Agent: n, TokenSHA256: "sha-" + n}, 0); err != nil {
			t.Fatal(err)
		}
	}
}

func eventCount(t testing.TB, e *Engine) int64 {
	var id int64
	e.View(func(_ *State, _ time.Time, lastID int64) { id = lastID })
	return id
}

// TestReplayRebuildsIdenticalState: after any random command sequence
// through the real engine and a real SQLite file, a fresh replay of that
// file is deeply equal to the live state.
func TestReplayRebuildsIdenticalState(t *testing.T) {
	pats := []string{"rich/table.py", "rich", "rich/exp*.py", "tests/**", "CHANGELOG.md", "rich/console.py", "**"}
	agents := []string{"a1", "a2", "a3"}
	dir := t.TempDir()
	n := 0
	rapid.Check(t, func(rt *rapid.T) {
		n++
		path := filepath.Join(dir, fmt.Sprintf("events-%d.db", n))
		clock := &fakeClock{t: time.Date(2026, 11, 6, 12, 0, 0, 987654321, time.UTC)}
		e, log := openEngine(t, path, clock.Now)
		defer func() { _ = log.Close() }()
		register(t, e, agents...)
		ctx := context.Background()
		for range rapid.IntRange(1, 40).Draw(rt, "steps") {
			clock.Add(time.Duration(rapid.IntRange(0, 600).Draw(rt, "dt")) * time.Second)
			agent := rapid.SampledFrom(agents).Draw(rt, "agent")
			id := fmt.Sprintf("L%d", rapid.IntRange(1, 8).Draw(rt, "lease"))
			paths := rapid.SliceOfN(rapid.SampledFrom(pats), 1, 3).Draw(rt, "paths")
			var cmd lease.Command
			switch rapid.IntRange(0, 7).Draw(rt, "kind") {
			case 0, 1:
				cmd = lease.Acquire{Agent: agent, Goal: "g", Paths: paths, Wait: lease.WaitMode(rapid.IntRange(0, 1).Draw(rt, "wait"))}
			case 2:
				cmd = lease.Extend{Agent: agent, LeaseID: id, Paths: paths}
			case 3:
				cmd = lease.Release{Agent: agent, LeaseID: id}
			case 4:
				cmd = lease.Freeze{Agent: agent, LeaseID: id}
			case 5:
				cmd = lease.Settle{LeaseID: id, To: rapid.SampledFrom([]lease.Status{lease.Active, lease.Released}).Draw(rt, "to")}
			case 6:
				cmd = lease.Touch{Agent: agent}
			default:
				cmd = lease.Reap{}
			}
			seq := 0 // exec directly so recorded waits are exercised too
			if _, err := e.exec(ctx, NewKey(), &seq, cmd); err != nil && !errors.Is(err, lease.ErrUnknownLease) &&
				!errors.Is(err, lease.ErrNoPaths) && !errors.Is(err, lease.ErrAlreadyWaiting) {
				rt.Fatal(err)
			}
		}
		replayed, _, _, err := Replay(ctx, log, lease.DefaultPolicy())
		if err != nil {
			rt.Fatal(err)
		}
		e.View(func(live *State, _ time.Time, _ int64) {
			if !reflect.DeepEqual(live, replayed) {
				rt.Fatalf("replayed state differs:\nlive   %+v\nreplay %+v", live, replayed)
			}
		})
	})
}

func TestIdempotentRequestAppendsNothing(t *testing.T) {
	ctx := context.Background()
	e, log := openEngine(t, filepath.Join(t.TempDir(), "e.db"), time.Now)
	defer func() { _ = log.Close() }()
	register(t, e, "a1")
	cmd := lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{"rich/table.py"}}
	first, err := e.Do(ctx, "k1", cmd, 0)
	if err != nil || first.Lease == nil {
		t.Fatalf("first: %+v %v", first, err)
	}
	before := eventCount(t, e)
	again, err := e.Do(ctx, "k1", cmd, 0)
	if err != nil || !again.Replayed || again.Lease.ID != first.Lease.ID || again.Lease.Epoch != first.Lease.Epoch {
		t.Fatalf("again: %+v %v", again, err)
	}
	if after := eventCount(t, e); after != before {
		t.Fatalf("replayed request appended %d events", after-before)
	}
	reg := lease.Register{Agent: "a2", TokenSHA256: "sha-a2"}
	res, err := e.Do(ctx, "reg", reg, 0)
	if err != nil || res.Agent != "a2" {
		t.Fatal(res, err)
	}
	// Retrying a register must not fail as "agent exists": it is the same request.
	res2, err := e.Do(ctx, "reg", reg, 0)
	if err != nil || !res2.Replayed || res2.Agent != "a2" {
		t.Fatalf("register replay: %+v %v", res2, err)
	}
}

func waitingCond(agent string) func(*State, time.Time) bool {
	return func(s *State, _ time.Time) bool { _, ok := s.Lease.Waits[agent]; return ok }
}

type outcome struct {
	res Result
	err error
}

func goDo(e *Engine, ctx context.Context, cmd lease.Command, wait time.Duration) <-chan outcome {
	ch := make(chan outcome, 1)
	go func() {
		res, err := e.Do(ctx, NewKey(), cmd, wait)
		ch <- outcome{res, err}
	}()
	return ch
}

func TestBlockingAcquireGrantedOnRelease(t *testing.T) {
	ctx := context.Background()
	e, log := openEngine(t, filepath.Join(t.TempDir(), "e.db"), time.Now)
	defer func() { _ = log.Close() }()
	register(t, e, "a1", "a2")
	held, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "a1", Paths: []string{"rich/table.py"}}, 0)
	if err != nil {
		t.Fatal(err)
	}
	done := goDo(e, ctx, lease.Acquire{Agent: "a2", Paths: []string{"rich/table.py"}}, time.Minute)
	if err := e.Await(ctx, waitingCond("a2")); err != nil {
		t.Fatal(err)
	}
	if _, err := e.Do(ctx, NewKey(), lease.Release{Agent: "a1", LeaseID: held.Lease.ID}, 0); err != nil {
		t.Fatal(err)
	}
	got := <-done
	if got.err != nil || got.res.Lease == nil || got.res.Lease.Epoch <= held.Lease.Epoch {
		t.Fatalf("want grant with a higher epoch, got %+v %v", got.res, got.err)
	}
}

func TestBlockedVictimIsWokenWithDeadlock(t *testing.T) {
	ctx := context.Background()
	e, log := openEngine(t, filepath.Join(t.TempDir(), "e.db"), time.Now)
	defer func() { _ = log.Close() }()
	register(t, e, "a1", "a2")
	for _, c := range []lease.Acquire{{Agent: "a2", Paths: []string{"y"}}, {Agent: "a1", Paths: []string{"x"}}} {
		if _, err := e.Do(ctx, NewKey(), c, 0); err != nil {
			t.Fatal(err)
		}
	}
	a1 := goDo(e, ctx, lease.Acquire{Agent: "a1", Paths: []string{"y"}}, time.Minute)
	if err := e.Await(ctx, waitingCond("a1")); err != nil {
		t.Fatal(err)
	}
	a2 := goDo(e, ctx, lease.Acquire{Agent: "a2", Paths: []string{"x"}}, time.Minute)
	got := <-a1 // a1 holds the younger lease, so it is the victim
	if got.err != nil || got.res.Denial == nil || got.res.Denial.Reason != lease.Deadlock {
		t.Fatalf("a1: want deadlock, got %+v %v", got.res, got.err)
	}
	if _, err := e.Do(ctx, NewKey(), lease.Release{Agent: "a1", LeaseID: "L2"}, 0); err != nil {
		t.Fatal(err)
	}
	if got := <-a2; got.err != nil || got.res.Lease == nil {
		t.Fatalf("a2: want grant after a1 released, got %+v, denial %+v, %v", got.res, got.res.Denial, got.err)
	}
}

func TestWaitTimeoutAndCancel(t *testing.T) {
	ctx := context.Background()
	e, log := openEngine(t, filepath.Join(t.TempDir(), "e.db"), time.Now)
	defer func() { _ = log.Close() }()
	register(t, e, "a1", "a2")
	if _, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "a1", Goal: "hold", Paths: []string{"x"}}, 0); err != nil {
		t.Fatal(err)
	}
	res, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "a2", Paths: []string{"x"}}, 30*time.Millisecond)
	if err != nil || res.Denial == nil || res.Denial.Reason != lease.Timeout || res.Denial.Blockers[0].Goal != "hold" {
		t.Fatalf("want timeout naming the holder, got %+v %v", res, err)
	}
	cctx, cancel := context.WithCancel(ctx)
	done := goDo(e, cctx, lease.Acquire{Agent: "a2", Paths: []string{"x"}}, time.Minute)
	if err := e.Await(ctx, waitingCond("a2")); err != nil {
		t.Fatal(err)
	}
	cancel()
	if got := <-done; !errors.Is(got.err, context.Canceled) {
		t.Fatalf("want cancelled, got %+v %v", got.res, got.err)
	}
	e.View(func(s *State, _ time.Time, _ int64) {
		if len(s.Lease.Waits) != 0 {
			t.Fatalf("cancelled wait left in state: %+v", s.Lease.Waits)
		}
	})
}

// TestClockSteppingBackDoesNotMoveTime: the host's wall clock was seen
// stepping back ~0.5 s; event times and expiries must not follow it.
func TestClockSteppingBackDoesNotMoveTime(t *testing.T) {
	clock := &fakeClock{t: time.Date(2026, 11, 6, 12, 0, 0, 0, time.UTC)}
	e, log := openEngine(t, filepath.Join(t.TempDir(), "e.db"), clock.Now)
	defer func() { _ = log.Close() }()
	register(t, e, "a1")
	first, err := e.Do(context.Background(), NewKey(), lease.Acquire{Agent: "a1", Paths: []string{"a"}}, 0)
	if err != nil {
		t.Fatal(err)
	}
	clock.Add(-time.Hour)
	second, err := e.Do(context.Background(), NewKey(), lease.Acquire{Agent: "a1", Paths: []string{"b"}}, 0)
	if err != nil {
		t.Fatal(err)
	}
	if second.Lease.ExpiresAt.Before(first.Lease.ExpiresAt) {
		t.Fatalf("expiry went back with the clock: %v then %v", first.Lease.ExpiresAt, second.Lease.ExpiresAt)
	}
}

// TestParallelCallLeavesTheWaitAlone is the rule for parallel tool calls: while
// an agent's request is blocked, another acquire is refused and leaves no trace,
// and reads, edit checks and releases go through. The blocked call still gets its
// lease when the path frees, with exactly one wait on record.
func TestParallelCallLeavesTheWaitAlone(t *testing.T) {
	ctx := context.Background()
	clock := &fakeClock{t: time.Date(2026, 11, 6, 12, 0, 0, 0, time.UTC)}
	e, log := openEngine(t, filepath.Join(t.TempDir(), "e.db"), clock.Now)
	defer func() { _ = log.Close() }()
	register(t, e, "a1", "a2")
	held, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "a2", Paths: []string{"held.py"}}, 0)
	if err != nil {
		t.Fatal(err)
	}
	waiting := func(st *State, _ time.Time) bool { _, ok := st.Lease.Waits["a1"]; return ok }
	res := make(chan Result, 1)
	go func() {
		r, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "a1", Paths: []string{"held.py"}}, time.Minute)
		if err != nil {
			t.Error(err)
		}
		res <- r
	}()
	if err := e.Await(ctx, waiting); err != nil {
		t.Fatal(err)
	}
	before := eventCount(t, e)
	if _, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "a1", Paths: []string{"free.py"}}, 0); !errors.Is(err, lease.ErrAlreadyWaiting) {
		t.Fatalf("parallel acquire: err = %v", err)
	}
	if _, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "a1", Paths: []string{"free.py"}}, time.Minute); !errors.Is(err, lease.ErrAlreadyWaiting) {
		t.Fatalf("parallel waiting acquire: err = %v", err)
	}
	if got := eventCount(t, e); got != before {
		t.Fatalf("a refused call wrote %d events", got-before)
	}
	check, err := e.Do(ctx, NewKey(), lease.EditCheck{Agent: "a1", Path: "held.py"}, 0)
	if err != nil || check.Edit == nil || check.Edit.Why != lease.EditHeld {
		t.Fatalf("the hook during a wait: %+v, %v", check, err)
	}
	if _, err := e.Do(ctx, NewKey(), lease.Release{Agent: "a2", LeaseID: held.Lease.ID}, 0); err != nil {
		t.Fatal(err)
	}
	if r := <-res; r.Lease == nil || r.Lease.Agent != "a1" {
		t.Fatalf("the blocked call: %+v", r)
	}
	evs, err := e.Events(ctx, 0, 1000)
	if err != nil {
		t.Fatal(err)
	}
	counts := map[string]int{}
	var reason string
	for _, ev := range evs {
		counts[ev.Type]++
		if ev.Type == string(lease.WaitEnded) {
			var p lease.Event
			if err := json.Unmarshal(ev.Payload, &p); err != nil {
				t.Fatal(err)
			}
			reason = p.Reason
		}
	}
	if counts[string(lease.WaitStarted)] != 1 || counts[string(lease.WaitEnded)] != 1 || reason != "granted" {
		t.Fatalf("wait events: %v, ended as %q", counts, reason)
	}
}
