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
	"github.com/rutts29/fleet/internal/queue"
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
func TestReplayRebuildsIdenticalState(t *testing.T) { replayIdentical(t, false) }

// TestReplayRebuildsIdenticalStateMixed: the same with shared and exclusive requests
// mixed (acquire and extend, waits, serves): replay equals live, Shared included.
func TestReplayRebuildsIdenticalStateMixed(t *testing.T) { replayIdentical(t, true) }

func replayIdentical(t *testing.T, mixed bool) {
	sharedSeen := 0
	defer func() {
		if mixed && sharedSeen == 0 {
			t.Error("no shared lease in any mixed run: the test proved nothing about them")
		}
	}()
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
			shared := mixed && rapid.Bool().Draw(rt, "shared")
			var cmd lease.Command
			switch rapid.IntRange(0, 7).Draw(rt, "kind") {
			case 0, 1:
				cmd = lease.Acquire{Agent: agent, Goal: "g", Paths: paths, Wait: lease.WaitMode(rapid.IntRange(0, 1).Draw(rt, "wait")), Shared: shared}
			case 2:
				ext := lease.Extend{Agent: agent, LeaseID: id, Paths: paths, Shared: shared}
				if mixed { // extends that queue, too: an upgrade to exclusive waits on its sharers
					ext.Wait = lease.WaitMode(rapid.IntRange(0, 1).Draw(rt, "ewait"))
				}
				cmd = ext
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
			if _, err := e.exec(ctx, NewKey(), cmd); err != nil && !errors.Is(err, lease.ErrUnknownLease) &&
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
			for _, l := range live.Lease.Leases {
				if l.Shared {
					sharedSeen++
				}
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
	if err := e.Await(ctx, "", waitingCond("a2")); err != nil {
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
	if err := e.Await(ctx, "", waitingCond("a1")); err != nil {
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

// A wait that runs out leaves the ticket in place: the answer is queued, with the
// holder and the ticket to wait on, and the client leaving does not drop it either.
func TestWaitTimeoutKeepsTheTicket(t *testing.T) {
	ctx := context.Background()
	e, log := openEngine(t, filepath.Join(t.TempDir(), "e.db"), time.Now)
	defer func() { _ = log.Close() }()
	register(t, e, "a1", "a2")
	held, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "a1", Goal: "hold", Paths: []string{"x"}}, 0)
	if err != nil {
		t.Fatal(err)
	}
	res, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "a2", Paths: []string{"x"}}, 30*time.Millisecond)
	if err != nil || res.Denial == nil || res.Denial.Reason != lease.Queued || res.Denial.Ticket != 1 || res.Denial.Position != 1 || res.Denial.Blockers[0].Goal != "hold" {
		t.Fatalf("want queued naming the holder, got %+v %v", res.Denial, err)
	}
	cctx, cancel := context.WithCancel(ctx)
	cancel()
	if _, err := e.WaitTicket(cctx, "a2", 1, time.Minute); !errors.Is(err, context.Canceled) {
		t.Fatalf("a client that left: %v", err)
	}
	if _, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "a2", Paths: []string{"x", "y"}}, time.Minute); !errors.Is(err, lease.ErrAlreadyWaiting) {
		t.Fatalf("one ticket per agent: %v", err)
	}
	if _, err := e.Do(ctx, NewKey(), lease.Release{Agent: "a1", LeaseID: held.Lease.ID}, 0); err != nil {
		t.Fatal(err)
	}
	got, err := e.WaitTicket(ctx, "a2", 1, time.Minute)
	if err != nil || got.Lease == nil || got.Lease.Agent != "a2" {
		t.Fatalf("granted while nobody was waiting on it: %+v %v", got, err)
	}
	if !got.Lease.ExpiresAt.After(time.Now().Add(lease.DefaultPolicy().TTL - time.Minute)) {
		t.Fatalf("waiting on the ticket confirms the grant: a full TTL, got %v", got.Lease.ExpiresAt)
	}
}

// The ticket call returns within one tick of the release, and a dropped ticket
// answers dropped (review F: blocking is free, polling is not).
func TestTicketWaitReturnsOnGrantAndOnDrop(t *testing.T) {
	ctx := context.Background()
	e, log := openEngine(t, filepath.Join(t.TempDir(), "e.db"), time.Now)
	defer func() { _ = log.Close() }()
	register(t, e, "h", "w")
	held, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "h", Paths: []string{"hub.py"}}, 0)
	if err != nil {
		t.Fatal(err)
	}
	q, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "w", Paths: []string{"hub.py"}}, time.Millisecond)
	if err != nil || q.Denial == nil || q.Denial.Reason != lease.Queued {
		t.Fatalf("queued: %+v %v", q, err)
	}
	type answer struct {
		res Result
		err error
		at  time.Time
	}
	done := make(chan answer, 1)
	go func() {
		r, err := e.WaitTicket(ctx, "w", q.Denial.Ticket, time.Minute)
		done <- answer{r, err, time.Now()}
	}()
	time.Sleep(50 * time.Millisecond) // the call is blocked server-side
	released := time.Now()
	if _, err := e.Do(ctx, NewKey(), lease.Release{Agent: "h", LeaseID: held.Lease.ID}, 0); err != nil {
		t.Fatal(err)
	}
	a := <-done
	if a.err != nil || a.res.Lease == nil || a.res.Lease.Agent != "w" {
		t.Fatalf("want the grant, got %+v %v", a.res, a.err)
	}
	if took := a.at.Sub(released); took > 100*time.Millisecond {
		t.Fatalf("the blocked call answered %v after the release", took)
	}
	if _, err := e.WaitTicket(ctx, "h", q.Denial.Ticket, 0); !errors.Is(err, ErrUnknownTicket) {
		t.Fatalf("another agent's ticket: %v", err)
	}
	// A second ticket, dropped by its agent while a call waits on it.
	q2, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "h", Paths: []string{"hub.py"}}, time.Millisecond)
	if err != nil || q2.Denial == nil || q2.Denial.Reason != lease.Queued {
		t.Fatalf("queued behind w: %+v %v", q2, err)
	}
	go func() {
		r, err := e.WaitTicket(ctx, "h", q2.Denial.Ticket, time.Minute)
		done <- answer{r, err, time.Now()}
	}()
	time.Sleep(50 * time.Millisecond)
	if _, err := e.Do(ctx, NewKey(), lease.EndWait{Agent: "h", Reason: string(lease.Dropped)}, 0); err != nil {
		t.Fatal(err)
	}
	if a := <-done; a.err != nil || a.res.Denial == nil || a.res.Denial.Reason != lease.Dropped {
		t.Fatalf("want dropped, got %+v %v", a.res, a.err)
	}
}

// Tickets are served in the order they were taken, whatever order their agents
// call in: W2 asking first after the release does not get the path past W1.
func TestTicketsAreServedFirstComeFirstServed(t *testing.T) {
	ctx := context.Background()
	e, log := openEngine(t, filepath.Join(t.TempDir(), "e.db"), time.Now)
	defer func() { _ = log.Close() }()
	register(t, e, "h", "w1", "w2")
	held, _ := e.Do(ctx, NewKey(), lease.Acquire{Agent: "h", Paths: []string{"hub.py"}}, 0)
	for _, a := range []string{"w1", "w2"} {
		if _, err := e.exec(ctx, NewKey(), lease.Acquire{Agent: a, Paths: []string{"hub.py"}, Wait: lease.StartWait}); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := e.exec(ctx, NewKey(), lease.Release{Agent: "h", LeaseID: held.Lease.ID}); err != nil {
		t.Fatal(err)
	}
	w2, err := e.exec(ctx, NewKey(), lease.Acquire{Agent: "w2", Paths: []string{"hub.py"}})
	if err != nil || w2.Lease != nil || w2.Denial == nil || w2.Denial.Blockers[0].Agent != "w1" {
		t.Fatalf("w2 asks first and is still behind w1: %+v %v", w2, err)
	}
	w1, err := e.WaitTicket(ctx, "w1", 1, 0)
	if err != nil || w1.Lease == nil {
		t.Fatalf("w1 was served at the release: %+v %v", w1, err)
	}
}

// TestCutWaitIsRetriedUnderItsKey: a blocked acquire whose call is cut (fleetd
// restarted, or its client left) keeps its ticket; a retry under the same key
// answers with the ticket as it stands, never 409 "still waiting" (scale finding 4,
// review B3) and never an empty 200 (finding 5, review B4), and with a wait it waits again.
func TestCutWaitIsRetriedUnderItsKey(t *testing.T) {
	for _, restart := range []bool{true, false} {
		t.Run(fmt.Sprintf("restart=%v", restart), func(t *testing.T) {
			ctx := context.Background()
			path := filepath.Join(t.TempDir(), "e.db")
			e, log := openEngine(t, path, time.Now)
			register(t, e, "a1", "a2")
			held, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "a1", Goal: "hold", Paths: []string{"x"}}, 0)
			if err != nil {
				t.Fatal(err)
			}
			key := NewKey()
			cctx, cancel := context.WithCancel(ctx)
			done := make(chan error, 1)
			go func() {
				_, err := e.Do(cctx, key, lease.Acquire{Agent: "a2", Paths: []string{"x"}}, time.Minute)
				done <- err
			}()
			if err := e.Await(ctx, "", waitingCond("a2")); err != nil {
				t.Fatal(err)
			}
			cancel()
			if err := <-done; !errors.Is(err, context.Canceled) {
				t.Fatalf("cut: %v", err)
			}
			if restart {
				if err := log.Close(); err != nil {
					t.Fatal(err)
				}
				e, log = openEngine(t, path, time.Now)
			}
			defer func() { _ = log.Close() }()
			again, err := e.Do(ctx, key, lease.Acquire{Agent: "a2", Paths: []string{"x"}}, 0)
			if err != nil || !again.Replayed || again.Denial == nil || again.Denial.Reason != lease.Queued || again.Denial.Blockers[0].Goal != "hold" {
				t.Fatalf("replay of the cut key: %+v %v", again, err)
			}
			go func() {
				time.Sleep(20 * time.Millisecond)
				_, _ = e.Do(ctx, NewKey(), lease.Release{Agent: "a1", LeaseID: held.Lease.ID}, 0)
			}()
			got, err := e.Do(ctx, key, lease.Acquire{Agent: "a2", Paths: []string{"x"}}, time.Minute)
			if err != nil || got.Lease == nil || got.Lease.Agent != "a2" {
				t.Fatalf("retry with a wait gets the grant: %+v %v", got, err)
			}
		})
	}
}

// TestKeyIsBoundToAgentAndKind: a key replayed by another agent or for another
// kind of request is refused, not answered with someone else's result (review B5).
func TestKeyIsBoundToAgentAndKind(t *testing.T) {
	ctx := context.Background()
	e, log := openEngine(t, filepath.Join(t.TempDir(), "e.db"), time.Now)
	defer func() { _ = log.Close() }()
	register(t, e, "a1", "a2")
	key := NewKey()
	got, err := e.Do(ctx, key, lease.Acquire{Agent: "a1", Paths: []string{"x"}}, 0)
	if err != nil || got.Lease == nil {
		t.Fatal(got, err)
	}
	if again, err := e.Do(ctx, key, lease.Acquire{Agent: "a1", Paths: []string{"x"}}, 0); err != nil || !again.Replayed || again.Lease.ID != got.Lease.ID {
		t.Fatalf("the same request replays: %+v %v", again, err)
	}
	if _, err := e.Do(ctx, key, lease.Acquire{Agent: "a2", Paths: []string{"x"}}, 0); !errors.Is(err, ErrKeyReused) {
		t.Fatalf("another agent: %v", err)
	}
	if _, err := e.Do(ctx, key, lease.Release{Agent: "a1", LeaseID: got.Lease.ID}, 0); !errors.Is(err, ErrKeyReused) {
		t.Fatalf("another command: %v", err)
	}
}

// TestClockCorrectionDoesNotFreezeTime (review E, B6): the wall clock jumps 2 h
// ahead and is corrected. Daemon time does not stand still at the +2 h reading:
// it keeps running at the real rate, so a lease granted after the correction
// lapses one real TTL later, not TTL plus the step.
func TestClockCorrectionDoesNotFreezeTime(t *testing.T) {
	ctx := context.Background()
	wall := &fakeClock{t: time.Date(2026, 11, 6, 12, 0, 0, 0, time.UTC)}
	mono := &fakeClock{t: time.Date(2000, 1, 1, 0, 0, 0, 0, time.UTC)} // real elapsed time
	e, log := openEngine(t, filepath.Join(t.TempDir(), "e.db"), wall.Now)
	defer func() { _ = log.Close() }()
	e.mu.Lock()
	e.mono, e.lastMono = mono.Now, time.Time{}
	e.mu.Unlock()
	register(t, e, "a1", "a2")
	step := 2 * time.Hour
	wall.Add(step) // the step forward
	if _, err := e.Do(ctx, NewKey(), lease.Touch{Agent: "a1"}, 0); err != nil {
		t.Fatal(err)
	}
	wall.Add(-step) // and its correction
	mono.Add(time.Second)
	wall.Add(time.Second)
	l, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "a1", Paths: []string{"x"}}, 0)
	if err != nil || l.Lease == nil {
		t.Fatal(l, err)
	}
	ttl := lease.DefaultPolicy().TTL
	mono.Add(ttl) // one real TTL later, with the wall clock still behind the records
	wall.Add(ttl)
	got, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "a2", Paths: []string{"x"}}, 0)
	if err != nil || got.Lease == nil {
		t.Fatalf("a1's lease must have lapsed one real TTL after its grant: %+v %v", got.Denial, err)
	}
	var now time.Time
	e.View(func(_ *State, n time.Time, _ int64) { now = n })
	if want := wall.Now().Add(step); !now.Equal(want) {
		t.Fatalf("daemon time %v: want the wall clock plus the step, still running (%v)", now, want)
	}
}

// TestDigestWindowMatchesTheLog: the in-memory digest answers exactly what a scan of
// the log answers, for every cursor, inside the window and beyond it.
func TestDigestWindowMatchesTheLog(t *testing.T) {
	ctx := context.Background()
	e, log := openEngine(t, filepath.Join(t.TempDir(), "e.db"), time.Now)
	defer func() { _ = log.Close() }()
	// Landings straight into the log, each between two other events. A real
	// job_landed needs a whole lane behind it; the window only reads its id and digest.
	n := digestWindow + 5
	rows := make([]eventlog.Event, 0, 2*n)
	for i := range n {
		for _, typ := range []string{string(lease.DaemonStarted), string(queue.JobLanded)} {
			payload := `{}`
			if typ == string(queue.JobLanded) {
				payload = fmt.Sprintf(`{"job":"J%d","digest":{"job":"J%d","agent":"a"}}`, i, i)
			}
			rows = append(rows, eventlog.Event{Type: typ, SchemaVersion: schemaVersion, IdempotencyKey: eventlog.Key(NewKey(), 0),
				Actor: "fleetd", Payload: json.RawMessage(payload), CreatedAt: time.Now().UTC()})
		}
	}
	stored, err := log.Append(ctx, rows)
	if err != nil {
		t.Fatal(err)
	}
	e.mu.Lock()
	for _, row := range stored {
		ev, err := decode(row)
		if err != nil {
			t.Fatal(err)
		}
		e.state.Digests.record(row.ID, ev) // what Replay and exec do after Apply
	}
	e.lastID = stored[len(stored)-1].ID
	e.mu.Unlock()
	if got := len(e.state.Digests.entries); got != digestWindow || e.state.Digests.floor == 0 {
		t.Fatalf("window: %d entries, floor %d", got, e.state.Digests.floor)
	}
	scan := func(since int64) ([]DigestEntry, int64) { // the log-only answer
		e.mu.Lock()
		saved := e.state.Digests.floor
		e.state.Digests.floor = 1 << 62
		e.mu.Unlock()
		defer func() { e.mu.Lock(); e.state.Digests.floor = saved; e.mu.Unlock() }()
		out, cursor, err := e.Digest(ctx, since)
		if err != nil {
			t.Fatal(err)
		}
		return out, cursor
	}
	last := eventCount(t, e)
	for _, since := range []int64{0, 1, 2, e.state.Digests.floor - 1, e.state.Digests.floor, e.state.Digests.floor + 1, last - 3, last, last + 7} {
		got, gc, err := e.Digest(ctx, since)
		if err != nil {
			t.Fatal(err)
		}
		want, wc := scan(since)
		if !reflect.DeepEqual(got, want) || gc != wc {
			t.Fatalf("since %d: memory %d entries cursor %d, log %d entries cursor %d", since, len(got), gc, len(want), wc)
		}
	}
	if got, _, _ := e.Digest(ctx, 0); len(got) != n {
		t.Fatalf("from 0: %d entries, want %d", len(got), n)
	}
}

// An extend that absorbs another lease of the agent's answers with the lease that
// survives, live, the first time and on a retry under the same key; the absorbed
// lease is released and the other agent's ticket keeps its place, then is served
// when the surviving lease goes (the smoke of 2026-11-11: an agent with two leases
// was told "deadlock" and could not land across both).
func TestExtendThatAbsorbsALeaseAnswersWithTheSurvivor(t *testing.T) {
	ctx := context.Background()
	e, log := openEngine(t, filepath.Join(t.TempDir(), "e.db"), time.Now)
	defer func() { _ = log.Close() }()
	register(t, e, "a1", "a2")
	do := func(key string, cmd lease.Command) Result {
		t.Helper()
		res, err := e.Do(ctx, key, cmd, 0)
		if err != nil {
			t.Fatal(err)
		}
		return res
	}
	models := do(NewKey(), lease.Acquire{Agent: "a1", Paths: []string{"models/base.py"}}).Lease
	wiring := do(NewKey(), lease.Acquire{Agent: "a1", Paths: []string{"agent/agent.py"}}).Lease
	done := goDo(e, ctx, lease.Acquire{Agent: "a2", Paths: []string{"models/base.py", "agent/agent.py"}}, time.Minute)
	if err := e.Await(ctx, "", waitingCond("a2")); err != nil {
		t.Fatal(err)
	}
	ext := lease.Extend{Agent: "a1", LeaseID: wiring.ID, Paths: []string{"models/base.py"}}
	for _, try := range []string{"first", "retry"} {
		res := do("merge", ext)
		if res.Denial != nil || res.Lease == nil || res.Lease.ID != wiring.ID || res.Lease.Status != lease.Active || !res.Lease.Covers("models/base.py") || !res.Lease.Covers("agent/agent.py") {
			t.Fatalf("%s: want %s live over both paths, got lease %+v denial %+v", try, wiring.ID, res.Lease, res.Denial)
		}
	}
	e.View(func(s *State, now time.Time, _ int64) {
		if got := s.Lease.Leases[models.ID].Status; got != lease.Released {
			t.Errorf("absorbed lease %s is %s, want released", models.ID, got)
		}
		if w, ok := s.Lease.Waits["a2"]; !ok || !w.Live(now) {
			t.Errorf("a2's ticket is gone: %+v", w)
		}
	})
	do(NewKey(), lease.Release{Agent: "a1", LeaseID: wiring.ID})
	if got := <-done; got.err != nil || got.res.Lease == nil || !got.res.Lease.Covers("models/base.py") {
		t.Fatalf("a2 is served once the surviving lease goes: %+v %v", got.res, got.err)
	}
}
