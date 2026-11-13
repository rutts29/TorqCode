package lander

import (
	"context"
	"errors"
	"slices"
	"sync"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/queue"
	"github.com/rutts29/fleet/internal/verify"
)

// warmFake is the fake verifier with a baseline store and a background baseline that
// can be held open (hold) until released or cancelled.
type warmFake struct {
	*fakeVerifier
	mu      sync.Mutex
	stored  map[string]bool
	warms   []string      // WarmBaseline calls, by trunk SHA, in order
	results []error       // what each returned
	hold    chan struct{} // when set, WarmBaseline waits for it to close (or its ctx)
	started chan string
	keep    func() bool // the last call's
}

func newWarmFake(e *env) *warmFake {
	w := &warmFake{fakeVerifier: e.fake, stored: map[string]bool{}, started: make(chan string, 16)}
	e.v = w
	return w
}

func (w *warmFake) HasBaseline(sha string) bool {
	w.mu.Lock()
	defer w.mu.Unlock()
	return w.stored[sha]
}

func (w *warmFake) WarmBaseline(ctx context.Context, sha string, keep func() bool) (err error) {
	w.mu.Lock()
	w.warms, w.keep = append(w.warms, sha), keep
	hold := w.hold
	w.mu.Unlock()
	defer func() {
		w.mu.Lock()
		w.results = append(w.results, err)
		w.mu.Unlock()
	}()
	w.started <- sha
	if hold != nil {
		select {
		case <-hold:
		case <-ctx.Done():
			return ctx.Err()
		}
	}
	if !keep() {
		return errors.New("no longer trunk")
	}
	w.mu.Lock()
	w.stored[sha] = true
	w.mu.Unlock()
	return nil
}

func (w *warmFake) calls() ([]string, []error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	return slices.Clone(w.warms), slices.Clone(w.results)
}

func (w *warmFake) waitStarted(t *testing.T, sha string) {
	t.Helper()
	select {
	case got := <-w.started:
		if got != sha {
			t.Fatalf("background baseline of %s, want %s", got, sha)
		}
	case <-time.After(30 * time.Second):
		t.Fatalf("no background baseline of %s started", sha)
	}
}

// waitDone waits until n calls have returned.
func (w *warmFake) waitDone(t *testing.T, n int) []error {
	t.Helper()
	for deadline := time.Now().Add(30 * time.Second); time.Now().Before(deadline); time.Sleep(5 * time.Millisecond) {
		if _, res := w.calls(); len(res) >= n {
			return res
		}
	}
	t.Fatalf("fewer than %d background baselines ended", n)
	return nil
}

// quiet asserts no further background baseline starts for a while.
func (w *warmFake) quiet(t *testing.T) {
	t.Helper()
	select {
	case sha := <-w.started:
		t.Fatalf("an unexpected background baseline of %s", sha)
	case <-time.After(300 * time.Millisecond):
	}
}

// At start, with nothing submitted, the lane is idle and trunk has no baseline: it is
// computed now, once, and nothing about it goes in the log.
func TestWarmBaselineStartsWhenTheLaneIsIdle(t *testing.T) {
	e := newEnv(t)
	w := newWarmFake(e)
	before := e.eventTypes()
	e.startDaemon()
	tip := e.tip()
	w.waitStarted(t, tip)
	if res := w.waitDone(t, 1); res[0] != nil {
		t.Fatal(res[0])
	}
	w.quiet(t)
	if !w.keep() { // still trunk: the result is kept
		t.Fatal("keep refused the trunk tip")
	}
	if after := e.eventTypes(); !slices.Equal(after, before) { // replay equals live: env's cleanup checks it too
		t.Fatalf("the background run wrote events: %v", after[len(before):])
	}
	e.stopDaemon()
	e.startDaemon() // stored: a restart computes nothing
	w.quiet(t)
}

// A submission while the background baseline runs goes through the lane as always:
// the verifier (verify.Runner) has it wait for the run, which this fake stands for.
// Here: the lane does not start a second background run for the same commit, and the
// job lands on the trunk the baseline was computed for.
func TestSubmissionDuringWarmBaselineLands(t *testing.T) {
	e := newEnv(t)
	w := newWarmFake(e)
	w.hold = make(chan struct{})
	e.fake.answer = func(context.Context, verify.Request, int) (queue.Verdict, error) {
		w.waitDone(t, 1) // as verify.Runner does: the check waits for the run in progress
		return queue.Verdict{Verdict: queue.VerdictPass}, nil
	}
	e.startDaemon()
	tip := e.tip()
	w.waitStarted(t, tip)
	id := e.acquire("a1", "rich/a.py")
	ws := e.workspace("ws")
	writeFile(t, ws, "rich/a.py", "class A:\n    pass\n")
	jid := e.submit("a1", id, ws, commitAll(t, ws, "a change"))
	e.await(jid, func(j queue.Job) bool { return j.State == queue.Verifying || j.Settled() })
	close(w.hold)
	if j := e.settled(jid); j.State != queue.Landed || j.Base != tip {
		t.Fatalf("job: %+v", j)
	}
	if res := w.waitDone(t, 1); res[0] != nil {
		t.Fatal(res[0])
	}
	if reqs := e.fake.requests(); len(reqs) != 1 || reqs[0].Trunk != tip {
		t.Fatalf("verifications: %+v", reqs)
	}
	// The landing moved trunk; the fake's landing left no stored baseline, so the idle
	// lane computes the new trunk's: one background run per trunk commit.
	w.waitStarted(t, e.tip())
	w.waitDone(t, 2)
	if warms, _ := w.calls(); len(warms) != 2 || warms[0] != tip || warms[1] != e.tip() {
		t.Fatalf("background runs: %v", warms)
	}
}

// Off by config: today's lane, no background run, until it is turned on live; then
// only once the lane is idle, never while a job is verifying.
func TestWarmBaselineOffAndLiveReload(t *testing.T) {
	e := newEnv(t)
	w := newWarmFake(e)
	off := false
	e.warm = &off
	release := make(chan struct{})
	e.fake.answer = func(ctx context.Context, _ verify.Request, _ int) (queue.Verdict, error) {
		select {
		case <-release:
		case <-ctx.Done():
			return queue.Verdict{}, ctx.Err()
		}
		return queue.Verdict{Verdict: queue.VerdictPass}, nil
	}
	e.startDaemon()
	w.quiet(t)
	tip := e.tip()
	id := e.acquire("a1", "rich/a.py")
	ws := e.workspace("ws")
	writeFile(t, ws, "rich/a.py", "class A:\n    pass\n")
	jid := e.submit("a1", id, ws, commitAll(t, ws, "a change"))
	e.await(jid, func(j queue.Job) bool { return j.State == queue.Verifying })
	e.l.SetWarm(true) // a reload turns it on while a job is verifying on a trunk with no baseline
	w.quiet(t)
	close(release)
	if j := e.settled(jid); j.State != queue.Landed {
		t.Fatalf("job: %+v", j)
	}
	landed := e.tip()
	w.waitStarted(t, landed) // idle now: the new trunk's, not the old one's
	w.waitDone(t, 1)
	if warms, _ := w.calls(); len(warms) != 1 || warms[0] == tip {
		t.Fatalf("background runs: %v", warms)
	}
	e.l.SetWarm(false)
	e.l.SetWarm(true) // on again, the same trunk, now stored: nothing runs
	w.quiet(t)
}

// Trunk moved under the background run (a push, accepted by a human): the run is
// cancelled and its result dropped; the accepted tip gets its own.
func TestWarmBaselineDroppedWhenTrunkMoves(t *testing.T) {
	e := newEnv(t)
	w := newWarmFake(e)
	w.hold = make(chan struct{})
	e.startDaemon()
	tip := e.tip()
	w.waitStarted(t, tip)
	external := e.moveTrunkExternally("rich/b.py", "def b():\n    return 'human'\n")
	if w.keep() {
		t.Fatal("keep holds after trunk.git moved: a baseline of a commit that is no longer trunk would be stored")
	}
	ctx := context.Background()
	if _, err := e.eng.Do(ctx, engine.NewKey(), queue.ObserveTrunk{Tip: external}, 0); err != nil { // as the next check does
		t.Fatal(err)
	}
	if res := w.waitDone(t, 1); !errors.Is(res[0], context.Canceled) {
		t.Fatalf("the run on the old trunk: %v", res[0])
	}
	if w.HasBaseline(tip) {
		t.Fatal("the dropped run stored a baseline")
	}
	w.quiet(t) // paused on the move: nothing runs until a human decides
	w.mu.Lock()
	w.hold = nil
	w.mu.Unlock()
	if _, err := e.eng.Do(ctx, engine.NewKey(), queue.Resume{Accept: true, Tip: external}, 0); err != nil {
		t.Fatal(err)
	}
	w.waitStarted(t, external)
	if res := w.waitDone(t, 2); res[1] != nil || !w.HasBaseline(external) {
		t.Fatalf("the accepted tip's run: %v", res[1])
	}
}

// fleetd killed mid-run: the restart starts it again from the beginning.
func TestWarmBaselineRestartsAfterACrash(t *testing.T) {
	e := newEnv(t)
	w := newWarmFake(e)
	w.hold = make(chan struct{})
	e.startDaemon()
	tip := e.tip()
	w.waitStarted(t, tip)
	e.crashAndRestart()
	w.waitStarted(t, tip)
	close(w.hold)
	res := w.waitDone(t, 2)
	if !errors.Is(res[0], context.Canceled) || res[1] != nil || !w.HasBaseline(tip) {
		t.Fatalf("results: %v", res)
	}
	if e.fake.orphanChecks() != 2 { // each start's recovery removed what the last one left
		t.Fatalf("orphan checks: %d", e.fake.orphanChecks())
	}
}
