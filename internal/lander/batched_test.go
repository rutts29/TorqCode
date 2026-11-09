package lander

// Batched (speculative) verification, docs/design/0.1.0-batched-verification.md, on a
// real trunk.git and event log with a scripted verifier.

import (
	"context"
	"slices"
	"testing"

	"github.com/rutts29/fleet/internal/queue"
	"github.com/rutts29/fleet/internal/verify"
)

// twoJobs submits a change to rich/a.py and then one to rich/b.py, and returns their ids.
func twoJobs(t *testing.T, e *env) (string, string) {
	t.Helper()
	var ids []string
	for i, path := range []string{"rich/a.py", "rich/b.py"} {
		agent := []string{"a1", "a2"}[i]
		l := e.acquire(agent, path)
		ws := e.workspace("ws-" + agent)
		writeFile(t, ws, path, "def changed():\n    return '"+agent+"'\n")
		ids = append(ids, e.submit(agent, l, ws, commitAll(t, ws, "change by "+agent)))
	}
	return ids[0], ids[1]
}

// requestFor is the verification of a job's given attempt.
func requestFor(t *testing.T, e *env, job string, attempt int) verify.Request {
	t.Helper()
	for _, q := range e.fake.requests() {
		if q.Job == job && q.Attempt == attempt {
			return q
		}
	}
	t.Fatalf("no verification of %s attempt %d in %+v", job, attempt, e.fake.requests())
	return verify.Request{}
}

// assertBaselineIsTheLandedOnTrunk is invariant 5 at the lander: the trunk a landed
// job's passing attempt was verified against (whose baseline it used) is the one it landed on.
func assertBaselineIsTheLandedOnTrunk(t *testing.T, e *env, jobs ...string) {
	t.Helper()
	for _, id := range jobs {
		j := e.job(id)
		if q := requestFor(t, e, id, j.Attempt); j.State != queue.Landed || q.Trunk != j.Old || q.Candidate != j.New {
			t.Fatalf("%s %s: verified %s on %s, landed %s on %s", id, j.State, q.Candidate, q.Trunk, j.New, j.Old)
		}
	}
}

func TestSpeculativeVerificationOverlapsAndLandsInOrder(t *testing.T) {
	e := newEnv(t)
	e.width = 2
	start := e.tip()
	j1, j2 := twoJobs(t, e)
	second := make(chan struct{})
	var handedOff queue.JobState
	e.fake.answer = func(ctx context.Context, q verify.Request, call int) (queue.Verdict, error) {
		switch q.Job {
		case j1: // still verifying when J2's verification starts: they overlap
			<-second
		case j2:
			close(second)
			if !q.Speculative || q.HandOff == nil {
				t.Errorf("J2 behind the head must be verified speculatively: %+v", q)
				break
			}
			if err := q.HandOff(ctx); err != nil { // its baseline is J1's result, once J1's pass is on record
				return queue.Verdict{}, err
			}
			handedOff = e.job(j1).State
		}
		return queue.Verdict{Verdict: queue.VerdictPass}, nil
	}
	e.startDaemon()
	a, b := e.settled(j1), e.settled(j2)
	if a.State != queue.Landed || b.State != queue.Landed {
		t.Fatalf("%+v\n%+v", a, b)
	}
	if handedOff != queue.Landing && handedOff != queue.Landed {
		t.Fatalf("the hand-off returned with J1 %s, before its pass was on record", handedOff)
	}
	if a.Old != start || b.Old != a.New || parent(t, e, b.New) != a.New || e.tip() != b.New || !slices.Equal(b.SpeculativeOn, []string{j1}) {
		t.Fatalf("landed chain: start %s, J1 %s->%s, J2 %s->%s (on %v), tip %s", start, a.Old, a.New, b.Old, b.New, b.SpeculativeOn, e.tip())
	}
	if q := requestFor(t, e, j1, 1); q.Speculative || q.HandOff != nil {
		t.Fatalf("the head is verified against trunk: %+v", q)
	}
	assertBaselineIsTheLandedOnTrunk(t, e, j1, j2)
	if got := e.fake.promoted(); !slices.Equal(got, []string{a.New, b.New}) {
		t.Fatalf("baselines promoted %v", got)
	}
}

func TestRedHeadInvalidatesItsDependant(t *testing.T) {
	e := newEnv(t)
	e.width = 2
	start := e.tip()
	j1, j2 := twoJobs(t, e)
	second := make(chan struct{})
	e.fake.answer = func(ctx context.Context, q verify.Request, call int) (queue.Verdict, error) {
		switch {
		case q.Job == j1:
			<-second
			return queue.Verdict{Verdict: queue.VerdictFail, Codes: []string{"vacuous_test"}}, nil
		case q.Speculative:
			close(second)
			if err := q.HandOff(ctx); err != nil {
				return queue.Verdict{}, err // J1 failed: J2 is invalidated and its run cancelled
			}
			t.Error("the hand-off must not complete for a job ahead that failed")
		}
		return queue.Verdict{Verdict: queue.VerdictPass}, nil
	}
	e.startDaemon()
	a, b := e.settled(j1), e.settled(j2)
	if a.State != queue.Rejected || b.State != queue.Landed {
		t.Fatalf("%+v\n%+v", a, b)
	}
	if b.Old != start || parent(t, e, b.New) != start || b.Attempt != 2 {
		t.Fatalf("J2 must land on trunk after a fresh verification there: %+v", b)
	}
	if q := requestFor(t, e, j2, 2); q.Speculative || q.Trunk != start {
		t.Fatalf("J2's second verification: %+v", q)
	}
	assertBaselineIsTheLandedOnTrunk(t, e, j2)
	rows, err := e.eng.Events(context.Background(), 0, 10000)
	if err != nil {
		t.Fatal(err)
	}
	var inv int
	for _, r := range rows {
		if r.Type == string(queue.JobVerifyInvalidated) {
			inv++
		}
	}
	if inv != 1 {
		t.Fatalf("want one job_verify_invalidated, got %d", inv)
	}
}

// kill -9 while the head and the job behind it both verify: on restart both attempts
// are lost and redone, and each job lands exactly once, in order.
func TestCrashMidSpeculationLandsEachOnceInOrder(t *testing.T) {
	e := newEnv(t)
	e.width = 2
	j1, j2 := twoJobs(t, e)
	running := make(chan string, 2)
	crashed := false
	e.fake.answer = func(ctx context.Context, q verify.Request, call int) (queue.Verdict, error) {
		if !crashed {
			running <- q.Job
			<-ctx.Done()
			return queue.Verdict{}, ctx.Err()
		}
		if q.Speculative {
			if err := q.HandOff(ctx); err != nil {
				return queue.Verdict{}, err
			}
		}
		return queue.Verdict{Verdict: queue.VerdictPass}, nil
	}
	e.startDaemon()
	<-running
	<-running
	e.stopDaemon()
	crashed = true
	e.openEngine()
	e.startDaemon()
	a, b := e.settled(j1), e.settled(j2)
	if a.State != queue.Landed || b.State != queue.Landed || a.Attempt != 2 || b.Attempt != 2 || b.Old != a.New {
		t.Fatalf("%+v\n%+v", a, b)
	}
	landed := 0
	for _, ty := range e.eventTypes() {
		if ty == string(queue.JobLanded) {
			landed++
		}
	}
	if landed != 2 || e.tip() != b.New || parent(t, e, b.New) != a.New {
		t.Fatalf("%d landings, tip %s", landed, e.tip())
	}
	assertBaselineIsTheLandedOnTrunk(t, e, j1, j2)
}

// Width 1 is the serial lane: the second job is verified only after the first landed, on it.
func TestWidthOneVerifiesAfterTheLanding(t *testing.T) {
	e := newEnv(t)
	e.width = 1
	j1, j2 := twoJobs(t, e)
	e.fake.answer = func(ctx context.Context, q verify.Request, call int) (queue.Verdict, error) {
		if q.Speculative || q.HandOff != nil || (q.Job == j2 && e.job(j1).State != queue.Landed) {
			t.Errorf("width 1 verified %s speculatively or before %s landed", q.Job, j1)
		}
		return queue.Verdict{Verdict: queue.VerdictPass}, nil
	}
	e.startDaemon()
	if a, b := e.settled(j1), e.settled(j2); b.Old != a.New {
		t.Fatalf("%+v\n%+v", a, b)
	}
	assertBaselineIsTheLandedOnTrunk(t, e, j1, j2)
}
