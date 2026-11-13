package verify

import (
	"encoding/json"
	"sort"
	"strings"

	"github.com/rutts29/fleet/internal/queue"
)

// Limits on what enters the event log and an agent's context.
const (
	maxTests        = 50
	maxMessageLines = 8
	maxMessageBytes = 800
)

// result is the part of the checker's JSON (schema_version 1) fleetd reads.
type result struct {
	Verdict  string          `json:"verdict"`
	Baseline json.RawMessage `json:"baseline"` // check echoes one it computed itself
	Reasons  []struct {
		Code    string   `json:"code"`
		Message string   `json:"message"`
		Tests   []string `json:"tests"`
	} `json:"reasons"`
	Evidence struct {
		PassToPass struct {
			Failed []struct {
				ID      string `json:"id"`
				Message string `json:"message"`
			} `json:"failed"`
		} `json:"pass_to_pass"`
		FailToPass []struct {
			Messages map[string]string `json:"messages"`
		} `json:"fail_to_pass"`
		BaselineLost []struct {
			ID      string `json:"id"`
			Message string `json:"message"`
		} `json:"baseline_lost"`
		FailureNotOnTrunk []struct {
			ID      string `json:"id"`
			Message string `json:"message"`
		} `json:"failure_not_on_trunk"`
	} `json:"evidence"`
	// Rerun is the checker's own second look at a failing verdict a flaky test can explain
	// (verifier/README.md): final when it ran the failing tests again, and the whole suite
	// unless one failed twice; Flaky, the tests that failed and then passed.
	Rerun struct {
		Final bool     `json:"final"`
		Flaky []string `json:"flaky"`
	} `json:"rerun"`
}

// summary keeps the verdict, the reasons, and each named failing test with
// the first lines of its failure: what an agent needs to act, and no more.
func (r result) summary() queue.Verdict {
	msgs := map[string]string{}
	for _, f := range r.Evidence.PassToPass.Failed {
		msgs[f.ID] = f.Message
	}
	for _, f := range r.Evidence.BaselineLost {
		msgs[f.ID] = f.Message
	}
	for _, f := range r.Evidence.FailureNotOnTrunk {
		msgs[f.ID] = f.Message
	}
	for _, f := range r.Evidence.FailToPass {
		for id, m := range f.Messages {
			if _, ok := msgs[id]; !ok {
				msgs[id] = m
			}
		}
	}
	v := queue.Verdict{Verdict: r.Verdict, Rerun: r.Rerun.Final, Flaky: r.Rerun.Flaky}
	if len(v.Flaky) > maxTests {
		v.Flaky = v.Flaky[:maxTests]
	}
	var notes []string
	seen := map[string]bool{}
	for _, reason := range r.Reasons {
		notes = append(notes, reason.Code+": "+firstLines(reason.Message))
		v.Codes = append(v.Codes, reason.Code)
		if !failLevel(reason.Code) { // a tamper flag names tests too, but they did not fail
			continue
		}
		sort.Strings(reason.Tests)
		for _, id := range reason.Tests {
			if !seen[id] && len(v.Failing) < maxTests {
				seen[id] = true
				v.Failing = append(v.Failing, queue.FailingTest{ID: id, Message: firstLines(msgs[id])})
			}
		}
	}
	v.Summary = strings.Join(notes, "; ")
	return v
}

// failLevel is the checker's fail-level reason codes (verifier/README.md).
func failLevel(code string) bool {
	switch code {
	case "pass_to_pass_failed", "new_test_passes_on_trunk", "new_test_fails_on_candidate", "vacuous_test",
		"declared_check_unsatisfied", "candidate_run_crashed",
		"passing_test_lost", "trunk_regression", // review A, F6: a test leaving the baseline, a test trunk itself fails
		"failure_not_on_trunk", // a failure in the candidate's full run that trunk did not have and no rule above named (cs-pyd J4)
		"runner_died",          // an error too (the runner died, or wrote what the plugin never writes): it names the test it was in
		"timeout":              // an error, not a failure, but its tests are the ones that were running: what the agent must look at
		return true
	}
	return false
}

func firstLines(s string) string {
	lines := strings.Split(strings.TrimSpace(s), "\n")
	if len(lines) > maxMessageLines {
		lines = lines[:maxMessageLines]
	}
	out := strings.Join(lines, "\n")
	if len(out) > maxMessageBytes {
		out = strings.ToValidUTF8(out[:maxMessageBytes], "") + "..."
	}
	return out
}
