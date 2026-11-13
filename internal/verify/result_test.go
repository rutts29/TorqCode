package verify

import (
	"encoding/json"
	"slices"
	"strings"
	"testing"

	"github.com/rutts29/fleet/internal/queue"
)

func TestSummaryKeepsFailuresNotFlags(t *testing.T) {
	raw := `{"verdict":"fail",
	 "reasons":[
	  {"code":"pass_to_pass_failed","message":"1 test broke","tests":["tests/b.py::y","tests/a.py::x"]},
	  {"code":"assertion_removed","message":"an assert went","tests":["tests/c.py::z"]}],
	 "evidence":{"pass_to_pass":{"failed":[{"id":"tests/a.py::x","message":"assert 1 == 2"}]},
	  "fail_to_pass":[{"messages":{"tests/b.py::y":"boom\nline2"}}]}}`
	var r result
	if err := json.Unmarshal([]byte(raw), &r); err != nil {
		t.Fatal(err)
	}
	v := r.summary()
	if len(v.Failing) != 2 || v.Failing[0].ID != "tests/a.py::x" || v.Failing[0].Message != "assert 1 == 2" || v.Failing[1].Message != "boom\nline2" {
		t.Fatalf("failing: %+v", v.Failing)
	}
	if !strings.Contains(v.Summary, "assertion_removed") {
		t.Fatalf("the summary must still name the flag: %s", v.Summary)
	}
}

func TestFirstLinesBounds(t *testing.T) {
	got := firstLines(strings.Repeat("line\n", 100))
	if n := strings.Count(got, "\n"); n != maxMessageLines-1 {
		t.Fatalf("%d lines kept", n+1)
	}
	got = firstLines(strings.Repeat("é", maxMessageBytes))
	if len(got) > maxMessageBytes+3 || !strings.HasSuffix(got, "...") {
		t.Fatalf("length %d", len(got))
	}
}

func TestSummaryNamesTheTestsRunningAtATimeout(t *testing.T) {
	raw := `{"verdict":"error","reasons":[{"code":"timeout","message":"tests/x.py::test_y still running at 900 s","tests":["tests/x.py::test_y"]}]}`
	var r result
	if err := json.Unmarshal([]byte(raw), &r); err != nil {
		t.Fatal(err)
	}
	v := r.summary()
	if len(v.Failing) != 1 || v.Failing[0].ID != "tests/x.py::test_y" || v.Summary != "timeout: tests/x.py::test_y still running at 900 s" {
		t.Fatalf("failing %+v summary %q", v.Failing, v.Summary)
	}
}

// A check whose suite stopped at the first certain failure (verifier/fleet_verifier runner.FailFast) gives the agent
// the failing test and says the suite did not finish, and stays one the lane retries: a flaky failure that stopped
// the first attempt is cleared by the second, full one (queue.MayBeFlaky, TestFlakyRetryThenPass).
func TestSummaryOfAStoppedCheckNamesTheTestAndIsRetried(t *testing.T) {
	note := " (the check stopped 61.2 s into the suite, once the verdict could only be fail: 1890 of trunk's 3833 passing tests " +
		"did not run, so at least these fail and others may too)"
	raw := `{"verdict":"fail","reasons":[{"code":"pass_to_pass_failed","message":"1 test(s) that passed on trunk do not pass on the candidate` +
		note + `","tests":["tests/harness/test_docs_parity.py::test_capability_doc_pages_discovered"]}],
	 "evidence":{"pass_to_pass":{"failed":[{"id":"tests/harness/test_docs_parity.py::test_capability_doc_pages_discovered","message":"AssertionError: page missing"}]},
	  "fail_to_pass":[],"stopped_early":{"after_seconds":61.2}},
	 "next_baseline":null,"next_baseline_skipped":"the check stopped early: a stopped run is never a full result"}`
	var r result
	if err := json.Unmarshal([]byte(raw), &r); err != nil {
		t.Fatal(err)
	}
	v := r.summary()
	if len(v.Failing) != 1 || v.Failing[0].Message != "AssertionError: page missing" {
		t.Fatalf("failing %+v", v.Failing)
	}
	if !strings.Contains(v.Summary, "others may too") {
		t.Fatalf("the agent must read that the suite did not finish: %q", v.Summary)
	}
	if !queue.MayBeFlaky(v) {
		t.Fatalf("a stopped check must keep the lane's retry: codes %v", v.Codes)
	}
}

// The checker's own second look (verifier/README.md): a final rerun reaches the verdict, so the lane does not retry a
// fail the checker already ran again, and the tests that failed and then passed are carried; a look that gave up
// (final false) keeps the lane's retry, as does a result from a checker without it.
func TestCheckerRerunReachesTheVerdict(t *testing.T) {
	for _, tc := range []struct {
		rerun string
		final bool
		flaky []string
	}{
		{`,"rerun":{"final":true,"full_rerun":false,"flaky":["tests/a.py::y"],"tests":{}}`, true, []string{"tests/a.py::y"}},
		{`,"rerun":{"final":false,"full_rerun":false,"flaky":[],"tests":{},"why":"no time left"}`, false, nil},
		{``, false, nil},
	} {
		raw := `{"verdict":"fail","reasons":[{"code":"failure_not_on_trunk","message":"1 test(s) did not exist on trunk","tests":["tests/a.py::x[p]"]}],
		 "evidence":{"failure_not_on_trunk":[{"id":"tests/a.py::x[p]","message":"AssertionError"}]}` + tc.rerun + `}`
		var r result
		if err := json.Unmarshal([]byte(raw), &r); err != nil {
			t.Fatal(err)
		}
		v := r.summary()
		if v.Rerun != tc.final || !slices.Equal(v.Flaky, tc.flaky) || queue.MayBeFlaky(v) == tc.final {
			t.Fatalf("rerun %q: got rerun=%v flaky=%v retry=%v", tc.rerun, v.Rerun, v.Flaky, queue.MayBeFlaky(v))
		}
	}
}

// A stop for a vacuous new test is deterministic: the lane must not retry it, alone or beside a broken existing test
// (one static reason fails the rerun whatever the others do). Only a stop on a failed existing test alone is retried.
func TestAStoppedCheckForAVacuousTestIsNotRetried(t *testing.T) {
	for _, tc := range []struct {
		reasons string
		retry   bool
	}{
		{`[{"code":"vacuous_test","message":"new test only checks existence or asserts nothing (the check stopped 0.4 s into the suite)","tests":["tests/t.py:3 tests/t.py::test_x (no_assertion)"]}]`, false},
		{`[{"code":"pass_to_pass_failed","message":"1 test(s) (the check stopped)","tests":["tests/a.py::x"]},` +
			`{"code":"vacuous_test","message":"new test asserts nothing","tests":["tests/t.py:3 tests/t.py::test_x (no_assertion)"]}]`, false},
		{`[{"code":"pass_to_pass_failed","message":"1 test(s) (the check stopped)","tests":["tests/a.py::x"]}]`, true},
	} {
		var r result
		if err := json.Unmarshal([]byte(`{"verdict":"fail","reasons":`+tc.reasons+`,"evidence":{"stopped_early":{"after_seconds":0.4}}}`), &r); err != nil {
			t.Fatal(err)
		}
		v := r.summary()
		if got := queue.MayBeFlaky(v); got != tc.retry {
			t.Fatalf("codes %v: retried %v, want %v", v.Codes, got, tc.retry)
		}
		if len(v.Failing) == 0 {
			t.Fatalf("codes %v: a rejection naming nothing", v.Codes)
		}
	}
}

// A failure the checker found outside pass-to-pass and fail-to-pass (failure_not_on_trunk: a new parameter case of an
// unchanged test, generated from a file the candidate added; cs-pyd J4, 2026-11-12) names its test with its message,
// and the lane retries it once like any failed test: a test failure is what the retry is for, so the code is not static.
func TestFailureNotOnTrunkNamesTheTestAndIsRetried(t *testing.T) {
	id := "tests/harness/test_docs_parity.py::test_capability_readme_links_source[pydantic_ai_harness/approval_reviewer]"
	raw := `{"verdict":"fail","reasons":[{"code":"failure_not_on_trunk","message":"1 test(s) did not exist on trunk and fail with your change",` +
		`"tests":["` + id + `"]}],"evidence":{"pass_to_pass":{"failed":[]},"fail_to_pass":[],` +
		`"failure_not_on_trunk":[{"id":"` + id + `","baseline":"absent","candidate":"failed","message":"AssertionError: README does not link its source"}]}}`
	var r result
	if err := json.Unmarshal([]byte(raw), &r); err != nil {
		t.Fatal(err)
	}
	v := r.summary()
	if len(v.Failing) != 1 || v.Failing[0].ID != id || v.Failing[0].Message != "AssertionError: README does not link its source" {
		t.Fatalf("failing %+v", v.Failing)
	}
	if !queue.MayBeFlaky(v) {
		t.Fatalf("a failed test keeps the lane's one retry: codes %v", v.Codes)
	}
	// beside a static reason it is not retried (one static reason fails the rerun whatever the others do)
	if queue.MayBeFlaky(queue.Verdict{Verdict: queue.VerdictFail, Codes: []string{"failure_not_on_trunk", "vacuous_test"}}) {
		t.Fatal("a static reason beside it must stop the retry")
	}
}
