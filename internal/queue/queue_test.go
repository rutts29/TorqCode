package queue

import (
	"errors"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/lease"
)

var t0 = time.Date(2026, 11, 6, 12, 0, 0, 0, time.UTC)

func TestTransitionTable(t *testing.T) {
	all := []JobState{Submitted, Checked, Rebased, Verifying, NeedsHuman, Landing, Landed, Rejected}
	want := map[[2]JobState]bool{
		{Submitted, Checked}: true, {Submitted, Rejected}: true,
		{Checked, Rebased}: true, {Checked, Submitted}: true, {Checked, Rejected}: true,
		{Rebased, Verifying}: true, {Rebased, Submitted}: true, {Rebased, Rejected}: true,
		{Verifying, Verifying}: true, {Verifying, Landing}: true, {Verifying, NeedsHuman}: true, {Verifying, Rebased}: true, {Verifying, Rejected}: true,
		{NeedsHuman, Landing}: true, {NeedsHuman, Rejected}: true,
		{Landing, Landed}: true, {Landing, Rebased}: true, {Landing, Rejected}: true,
		// job_verify_invalidated (0.1.0 batched verification): a built job goes back to checked
		{Rebased, Checked}: true, {Verifying, Checked}: true, {NeedsHuman, Checked}: true, {Landing, Checked}: true,
	}
	for _, from := range all {
		for _, to := range all {
			if got := canMove(from, to); got != want[[2]JobState{from, to}] {
				t.Errorf("canMove(%s, %s) = %v", from, to, got)
			}
		}
	}
	for _, s := range all {
		if s.Terminal() != (s == Landed || s == Rejected) {
			t.Errorf("Terminal(%s) wrong", s)
		}
	}
}

// fixture is a queue with a held, frozen lease for a1 and one way to fold commands into it.
type fixture struct {
	t      *testing.T
	s      *State
	leases *lease.State
}

func newFixture(t *testing.T) *fixture {
	t.Helper()
	f := &fixture{t: t, s: NewState(), leases: lease.NewState(lease.DefaultPolicy())}
	f.leases.Agents["a1"] = "h"
	f.leases.Leases["L1"] = lease.Lease{ID: "L1", Agent: "a1", Goal: "g", Paths: []string{"rich/a.py"}, Epoch: 1, Status: lease.Frozen}
	f.s.Trunk = "t0" // fleet init recorded it
	return f
}

func (f *fixture) do(cmd Command) []Event {
	f.t.Helper()
	evs, err := f.s.Decide(cmd, f.leases, t0)
	if err != nil {
		f.t.Fatalf("Decide(%#v): %v", cmd, err)
	}
	for _, ev := range evs {
		if err := f.s.Apply(ev); err != nil {
			f.t.Fatalf("Apply(%s): %v", ev.Type, err)
		}
	}
	return evs
}

// toVerifying walks J1 to attempt 1 of verification.
func (f *fixture) toVerifying() {
	f.t.Helper()
	f.do(Submit{Agent: "a1", LeaseID: "L1", Workspace: "/w", Candidate: "c1"})
	f.do(CheckDone{Job: "J1", MergeBase: "b0", Paths: []string{"rich/a.py"}})
	f.do(RebaseDone{Job: "J1", Base: "t0", Rebased: "r1"})
	f.do(StartVerify{Job: "J1"})
}

func types(evs []Event) []EventType {
	out := make([]EventType, len(evs))
	for i, e := range evs {
		out[i] = e.Type
	}
	return out
}

func TestHappyPathCarriesWhatRecoveryNeeds(t *testing.T) {
	f := newFixture(t)
	f.toVerifying()
	evs := f.do(VerifyDone{Job: "J1", Attempt: 1, Verdict: Verdict{Verdict: VerdictPass}})
	if !reflect.DeepEqual(types(evs), []EventType{JobVerifyResult, JobLanding}) {
		t.Fatalf("pass must record the result and the landing in one batch, got %v", types(evs))
	}
	l := evs[1]
	if l.Old != "t0" || l.New != "r1" || l.Job != "J1" || l.Agent != "a1" || l.LeaseID != "L1" || l.Epoch != 1 || l.Workspace != "/w" || l.Candidate != "c1" {
		t.Fatalf("landing event lacks what recovery needs: %+v", l)
	}
	f.leases.Leases["L1"] = lease.Lease{ID: "L1", Agent: "a1", Goal: "g", Status: lease.Frozen, Checks: []lease.Check{{Node: "t::x", Mode: lease.Keep}}}
	evs = f.do(LandDone{Job: "J1", Files: []FileChange{{Path: "rich/a.py", Status: "modify", Symbols: []string{"A"}}}})
	d := evs[0].Digest
	if d == nil || d.SHA != "r1" || !d.Goal.AgentWritten || d.Goal.Text != "g" || len(d.Checks) != 1 {
		t.Fatalf("digest: %+v", d)
	}
	if f.s.Trunk != "r1" || f.s.Jobs["J1"].State != Landed || len(f.s.Lane) != 0 {
		t.Fatalf("after landing: trunk %s, job %+v, lane %v", f.s.Trunk, f.s.Jobs["J1"], f.s.Lane)
	}
}

func TestGoalIsTruncatedOnARuneBoundary(t *testing.T) {
	long := ""
	for range MaxGoalRunes + 10 {
		long += "é"
	}
	got := truncate(long, MaxGoalRunes)
	if want := MaxGoalRunes + 3; len([]rune(got)) != want {
		t.Fatalf("got %d runes, want %d", len([]rune(got)), want)
	}
}

func TestFlakyRetryThenPass(t *testing.T) {
	f := newFixture(t)
	f.toVerifying()
	fail := Verdict{Verdict: VerdictFail, Failing: []FailingTest{{ID: "tests/t.py::x"}}}
	evs := f.do(VerifyDone{Job: "J1", Attempt: 1, Verdict: fail})
	if !reflect.DeepEqual(types(evs), []EventType{JobVerifyResult, JobVerifyStarted}) || evs[1].Attempt != 2 {
		t.Fatalf("first failure must start attempt 2, got %v", types(evs))
	}
	f.do(VerifyDone{Job: "J1", Attempt: 2, Verdict: Verdict{Verdict: VerdictPass}})
	j := f.s.Jobs["J1"]
	if j.State != Landing || !reflect.DeepEqual(j.Flaky, []string{"tests/t.py::x"}) {
		t.Fatalf("want landing with the flaky id on record, got %+v", j)
	}
}

// The checker ran its failing tests again itself (Verdict.Rerun): a fail is final, rejected at once without the lane's
// retry, saying so, with the tests it saw fail and then pass beside the one that failed twice on record.
func TestCheckerRerunFailIsFinal(t *testing.T) {
	for _, codes := range [][]string{{"failure_not_on_trunk"}, {"pass_to_pass_failed"}, {"pass_to_pass_failed", "new_test_fails_on_candidate"}} {
		f := newFixture(t)
		f.toVerifying()
		v := Verdict{Verdict: VerdictFail, Summary: "why", Codes: codes, Rerun: true, Flaky: []string{"tests/t.py::y"},
			Failing: []FailingTest{{ID: "tests/t.py::x", Message: "assert 1 == 2"}}}
		if MayBeFlaky(v) {
			t.Fatalf("%v: a verdict the checker already reran must not be retried", codes)
		}
		evs := f.do(VerifyDone{Job: "J1", Attempt: 1, Verdict: v})
		if !reflect.DeepEqual(types(evs), []EventType{JobVerifyResult, JobRejected}) {
			t.Fatalf("%v: want an immediate rejection, got %v", codes, types(evs))
		}
		j := f.s.Jobs["J1"]
		if j.State != Rejected || j.Attempt != 1 || j.Rejection.Retry != RerunInCheck || j.Rejection.Reason != VerificationFailed ||
			!strings.Contains(j.Rejection.Message, "ran the failing tests again") || !reflect.DeepEqual(j.Rejection.Tests, v.Failing) ||
			!reflect.DeepEqual(j.Flaky, []string{"tests/t.py::y"}) || !reflect.DeepEqual(evs[0].Flaky, []string{"tests/t.py::y"}) {
			t.Fatalf("%v: got %+v, rejection %+v", codes, j, j.Rejection)
		}
	}
}

// A pass after the checker's own second look lands at once with its flaky tests on record, in the event and the job.
func TestCheckerRerunPassRecordsFlaky(t *testing.T) {
	f := newFixture(t)
	f.toVerifying()
	evs := f.do(VerifyDone{Job: "J1", Attempt: 1, Verdict: Verdict{Verdict: VerdictPass, Rerun: true, Flaky: []string{"tests/t.py::x"}}})
	if !reflect.DeepEqual(types(evs), []EventType{JobVerifyResult, JobLanding}) || !reflect.DeepEqual(evs[0].Flaky, []string{"tests/t.py::x"}) {
		t.Fatalf("want landing with the flaky id in the result event, got %v %+v", types(evs), evs[0])
	}
	if j := f.s.Jobs["J1"]; j.State != Landing || !reflect.DeepEqual(j.Flaky, []string{"tests/t.py::x"}) {
		t.Fatalf("want the flaky id on the job, got %+v", j)
	}
}

func TestFailTwiceRejectsWithTests(t *testing.T) {
	f := newFixture(t)
	f.toVerifying()
	fail := Verdict{Verdict: VerdictFail, Summary: "pass_to_pass_failed", Failing: []FailingTest{{ID: "tests/t.py::x", Message: "assert 1 == 2"}}}
	f.do(VerifyDone{Job: "J1", Attempt: 1, Verdict: fail})
	f.do(VerifyDone{Job: "J1", Attempt: 2, Verdict: fail})
	j := f.s.Jobs["J1"]
	if j.State != Rejected || j.Rejection.Reason != VerificationFailed || j.Rejection.Tests[0].Message != "assert 1 == 2" {
		t.Fatalf("got %+v", j)
	}
}

func TestCrashAttemptDoesNotSpendTheRetry(t *testing.T) {
	f := newFixture(t)
	f.toVerifying()
	f.do(StartVerify{Job: "J1"}) // the restart after a crash during attempt 1
	fail := Verdict{Verdict: VerdictFail}
	f.do(VerifyDone{Job: "J1", Attempt: 2, Verdict: fail})
	if j := f.s.Jobs["J1"]; j.State != Verifying || j.Attempt != 3 {
		t.Fatalf("the crash must not have used the retry: %+v", j)
	}
}

func TestStaleResultIsVoid(t *testing.T) {
	f := newFixture(t)
	f.toVerifying()
	f.do(StartVerify{Job: "J1"})
	before := f.s.Jobs["J1"]
	if evs := f.do(VerifyDone{Job: "J1", Attempt: 1, Verdict: Verdict{Verdict: VerdictPass}}); len(evs) != 0 {
		t.Fatalf("a result from attempt 1 produced %v", types(evs))
	}
	if !reflect.DeepEqual(before, f.s.Jobs["J1"]) {
		t.Fatal("a stale result changed the job")
	}
}

func TestNeedsHumanParksAndApprovalIsSticky(t *testing.T) {
	f := newFixture(t)
	f.toVerifying()
	flagged := Verdict{Verdict: VerdictNeedsHuman, Summary: "assertion_removed"}
	f.do(VerifyDone{Job: "J1", Attempt: 1, Verdict: flagged})
	if j := f.s.Jobs["J1"]; j.State != NeedsHuman || !j.Settled() {
		t.Fatalf("got %+v", j)
	}
	if _, ok := f.s.Next(); ok {
		t.Fatal("a parked job needs nothing from the lander")
	}
	f.do(Approve{Job: "J1"})
	f.do(RebaseDone{Job: "J1", Base: "t1", Rebased: "r2", Moved: true}) // trunk moved after the approval
	f.do(StartVerify{Job: "J1"})
	evs := f.do(VerifyDone{Job: "J1", Attempt: 2, Verdict: flagged})
	if evs[len(evs)-1].Type != JobLanding {
		t.Fatalf("the human already accepted these flags, got %v", types(evs))
	}
}

func TestOnlyTheHeadMoves(t *testing.T) {
	f := newFixture(t)
	f.leases.Leases["L2"] = lease.Lease{ID: "L2", Agent: "a1", Paths: []string{"rich/b.py"}, Epoch: 2, Status: lease.Frozen}
	f.do(Submit{Agent: "a1", LeaseID: "L1", Workspace: "/w", Candidate: "c1"})
	f.do(Submit{Agent: "a1", LeaseID: "L2", Workspace: "/w", Candidate: "c2"})
	if _, err := f.s.Decide(CheckDone{Job: "J2"}, f.leases, t0); !errors.Is(err, ErrNotHead) {
		t.Fatalf("J2 is not at the head: %v", err)
	}
	if _, err := f.s.Decide(LandDone{Job: "J1"}, f.leases, t0); !errors.Is(err, ErrWrongState) {
		t.Fatalf("J1 cannot land from submitted: %v", err)
	}
	if _, err := f.s.Decide(CheckDone{Job: "J9"}, f.leases, t0); !errors.Is(err, ErrUnknownJob) {
		t.Fatalf("J9: %v", err)
	}
}

func TestCheckFence(t *testing.T) {
	for _, tc := range []struct {
		name  string
		lease lease.Lease
		paths []string
		want  RejectReason
	}{
		{"inside", lease.Lease{ID: "L1", Agent: "a1", Epoch: 1, Status: lease.Frozen, Paths: []string{"rich"}}, []string{"rich/a.py"}, ""},
		{"hot file", lease.Lease{ID: "L1", Agent: "a1", Epoch: 1, Status: lease.Frozen, Paths: []string{"rich"}}, []string{"CHANGELOG.md"}, ""},
		{"outside", lease.Lease{ID: "L1", Agent: "a1", Epoch: 1, Status: lease.Frozen, Paths: []string{"rich"}}, []string{"docs/x.md"}, OutOfLease},
		{"not frozen", lease.Lease{ID: "L1", Agent: "a1", Epoch: 1, Status: lease.Active, Paths: []string{"rich"}}, []string{"rich/a.py"}, LeaseLost},
		{"other epoch", lease.Lease{ID: "L1", Agent: "a1", Epoch: 2, Status: lease.Frozen, Paths: []string{"rich"}}, []string{"rich/a.py"}, LeaseLost},
		{"other agent", lease.Lease{ID: "L1", Agent: "a2", Epoch: 1, Status: lease.Frozen, Paths: []string{"rich"}}, []string{"rich/a.py"}, LeaseLost},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := newFixture(t)
			f.do(Submit{Agent: "a1", LeaseID: "L1", Workspace: "/w", Candidate: "c1"})
			f.leases.Leases["L1"] = tc.lease
			f.do(CheckDone{Job: "J1", MergeBase: "b", Paths: tc.paths})
			j := f.s.Jobs["J1"]
			if tc.want == "" {
				if j.State != Checked {
					t.Fatalf("got %+v", j)
				}
				return
			}
			if j.State != Rejected || j.Rejection.Reason != tc.want {
				t.Fatalf("got %+v, want rejected(%s)", j, tc.want)
			}
		})
	}
}

func TestSubmitDedupes(t *testing.T) {
	f := newFixture(t)
	sub := Submit{Agent: "a1", LeaseID: "L1", Workspace: "/w", Candidate: "c1"}
	f.do(sub)
	if evs := f.do(sub); evs[0].Type != JobResubmitted || evs[0].Job != "J1" {
		t.Fatalf("same commit, in flight: got %v", types(evs))
	}
	f.do(Reject{Job: "J1", Rejection: Rejection{Reason: OutOfLease}})
	if evs := f.do(sub); evs[0].Type != JobSubmitted || evs[0].Job != "J2" {
		t.Fatalf("after a rejection the same commit is a new attempt: got %+v", evs)
	}
}

func TestPauseAndExternalMove(t *testing.T) {
	f := newFixture(t)
	f.do(ObserveTrunk{Tip: "t0"})
	if evs := f.do(ObserveTrunk{Tip: "t0"}); len(evs) != 0 {
		t.Fatalf("an explained tip must append nothing, got %v", types(evs))
	}
	f.do(Submit{Agent: "a1", LeaseID: "L1", Workspace: "/w", Candidate: "c1"})
	f.do(Pause{})
	if _, ok := f.s.Next(); ok {
		t.Fatal("paused: nothing to work on")
	}
	f.do(Resume{})
	f.do(ObserveTrunk{Tip: "x1"})
	if evs := f.do(ObserveTrunk{Tip: "x1"}); len(evs) != 0 {
		t.Fatal("the same move must be recorded once")
	}
	if _, ok := f.s.Next(); ok {
		t.Fatal("trunk moved: the lane must wait")
	}
	if _, err := f.s.Decide(Resume{}, f.leases, t0); !errors.Is(err, ErrTrunkMoved) {
		t.Fatalf("plain resume over a moved trunk: %v", err)
	}
	f.do(Resume{Accept: true, Tip: "x1"})
	if j, ok := f.s.Next(); !ok || j.ID != "J1" || f.s.Trunk != "x1" {
		t.Fatalf("accepted: next %+v, trunk %s", j, f.s.Trunk)
	}
}

func TestLandingFinishesEvenWhilePaused(t *testing.T) {
	f := newFixture(t)
	f.toVerifying()
	f.do(VerifyDone{Job: "J1", Attempt: 1, Verdict: Verdict{Verdict: VerdictPass}})
	f.do(Pause{})
	if j, ok := f.s.Next(); !ok || j.State != Landing {
		t.Fatalf("a job in landing has its outcome decided; only the ref is left: %+v %v", j, ok)
	}
}

func TestApplyRefusesImpossibleMoves(t *testing.T) {
	f := newFixture(t)
	f.toVerifying()
	if err := f.s.Apply(Event{Type: JobLanded, Job: "J1"}); !errors.Is(err, ErrCorrupt) {
		t.Fatalf("verifying to landed: %v", err)
	}
	if err := f.s.Apply(Event{Type: JobChecked, Job: "J9"}); !errors.Is(err, ErrCorrupt) {
		t.Fatalf("unknown job: %v", err)
	}
	if err := f.s.Apply(Event{Type: "nope"}); !errors.Is(err, ErrCorrupt) {
		t.Fatalf("unknown type: %v", err)
	}
	if err := f.s.Apply(Event{Type: JobVerifyResult, Job: "J1", Attempt: 7, Verdict: &Verdict{}}); !errors.Is(err, ErrCorrupt) {
		t.Fatalf("stale result in the log: %v", err)
	}
}

// The retry rule: a rerun is paid for only when a rerun could change the answer.
func TestRetryRule(t *testing.T) {
	const twice = 2
	for _, tc := range []struct {
		name     string
		codes    []string
		attempts int
		path     RetryPath
	}{
		{"new test already passes on trunk", []string{"new_test_passes_on_trunk"}, 1, NoRetryStatic},
		{"vacuous test", []string{"vacuous_test"}, 1, NoRetryStatic},
		{"declared check", []string{"declared_check_unsatisfied"}, 1, NoRetryStatic},
		{"static fail with tamper flags", []string{"vacuous_test", "harness_modified", "assertion_removed", "test_removed", "test_file_removed", "skip_added", "existing_test_modified", "test_support_modified", "test_data_modified"}, 1, NoRetryStatic},
		{"a broken test", []string{"pass_to_pass_failed"}, twice, Retried},
		{"a new test failing on the candidate", []string{"new_test_fails_on_candidate"}, twice, Retried},
		{"a crash", []string{"candidate_run_crashed"}, twice, Retried},
		{"a static reason with a test failure: the static one fails the rerun (review B7)", []string{"vacuous_test", "pass_to_pass_failed"}, 1, NoRetryStatic},
		{"a code this build does not know", []string{"something_new"}, twice, Retried},
		{"a verdict with no codes: logs from before the rule", nil, twice, Retried},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := newFixture(t)
			f.do(Submit{Agent: "a1", LeaseID: "L1", Workspace: "/w", Candidate: "c"})
			f.do(CheckDone{Job: "J1", MergeBase: "b", Paths: []string{"rich/a.py"}})
			f.do(RebaseDone{Job: "J1", Base: "t0", Rebased: "r", Commits: 2})
			f.do(StartVerify{Job: "J1"})
			v := Verdict{Verdict: VerdictFail, Summary: "why", Codes: tc.codes}
			f.do(VerifyDone{Job: "J1", Attempt: 1, Verdict: v})
			if tc.attempts == twice {
				if j := f.s.Jobs["J1"]; j.State != Verifying || j.Attempt != 2 {
					t.Fatalf("want a second attempt, got %+v", j)
				}
				f.do(VerifyDone{Job: "J1", Attempt: 2, Verdict: v})
			}
			j := f.s.Jobs["J1"]
			if j.State != Rejected || j.Rejection.Reason != VerificationFailed || j.Rejection.Retry != tc.path || j.Attempt != tc.attempts {
				t.Fatalf("got %+v, rejection %+v", j, j.Rejection)
			}
		})
	}
}

// A retried failure may come back static; the rejection still says it was retried.
func TestSecondAttemptStaticIsStillRetried(t *testing.T) {
	f := newFixture(t)
	f.do(Submit{Agent: "a1", LeaseID: "L1", Workspace: "/w", Candidate: "c"})
	f.do(CheckDone{Job: "J1", MergeBase: "b", Paths: []string{"rich/a.py"}})
	f.do(RebaseDone{Job: "J1", Base: "t0", Rebased: "r"})
	f.do(StartVerify{Job: "J1"})
	f.do(VerifyDone{Job: "J1", Attempt: 1, Verdict: Verdict{Verdict: VerdictFail, Codes: []string{"pass_to_pass_failed"}}})
	f.do(VerifyDone{Job: "J1", Attempt: 2, Verdict: Verdict{Verdict: VerdictFail, Codes: []string{"vacuous_test"}}})
	if j := f.s.Jobs["J1"]; j.State != Rejected || j.Rejection.Retry != Retried {
		t.Fatalf("got %+v", j)
	}
}

func TestGoalLineCannotStartATrailer(t *testing.T) {
	if got := GoalLine("fix it\n\nFleet-Candidate: 0000"); got != "fix it Fleet-Candidate: 0000" {
		t.Fatalf("got %q", got)
	}
}

// A step the lander retries is on record once when it first fails and once when it works:
// the retries between, and a recovery with nothing failing, write nothing.
func TestRetriedStepIsRecordedOncePerRunOfFailures(t *testing.T) {
	f := newFixture(t)
	f.toVerifying()
	if evs := f.do(StepRecovered{Job: "J1", Step: "landing"}); len(evs) != 0 {
		t.Fatalf("recovery with nothing failing wrote %v", types(evs))
	}
	long := make([]byte, 2*MaxStepErrorRunes)
	for i := range long {
		long[i] = 'x'
	}
	evs := f.do(StepFailed{Job: "J1", Step: "landing", Error: string(long)})
	if !reflect.DeepEqual(types(evs), []EventType{JobStepFailing}) || evs[0].Step != "landing" || len(evs[0].Error) >= len(long) {
		t.Fatalf("first failure: %+v", evs)
	}
	if got := f.s.Jobs["J1"].Failing; got == nil || got.Step != "landing" || f.s.Jobs["J1"].State != Verifying {
		t.Fatalf("job after the failure: %+v", f.s.Jobs["J1"])
	}
	for range 3 {
		if evs := f.do(StepFailed{Job: "J1", Step: "landing", Error: "again"}); len(evs) != 0 {
			t.Fatalf("a retry wrote %v", types(evs))
		}
	}
	if evs := f.do(StepRecovered{Job: "J1", Step: "verifying"}); len(evs) != 0 {
		t.Fatalf("another step's success recovered the failure: %v", types(evs))
	}
	if evs := f.do(StepRecovered{Job: "J1", Step: "landing"}); !reflect.DeepEqual(types(evs), []EventType{JobStepRecovered}) || f.s.Jobs["J1"].Failing != nil {
		t.Fatalf("recovery: %v, %+v", types(evs), f.s.Jobs["J1"].Failing)
	}
	// A second run of failures is news again; a job that ends while failing keeps no failure on it.
	f.do(StepFailed{Job: "J1", Step: "verifying", Error: "e"})
	f.do(Reject{Job: "J1", Rejection: Rejection{Reason: VerifierError}})
	if j := f.s.Jobs["J1"]; j.State != Rejected || j.Failing != nil {
		t.Fatalf("rejected while failing: %+v", j)
	}
	if _, err := f.s.Decide(StepFailed{Job: "nope"}, f.leases, t0); !errors.Is(err, ErrUnknownJob) {
		t.Fatalf("unknown job: %v", err)
	}
}
