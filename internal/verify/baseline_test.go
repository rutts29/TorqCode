package verify

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/gitx"
)

func newRunner(t *testing.T) *Runner {
	t.Helper()
	return New(Config{}, t.TempDir(), gitx.Hermetic(filepath.Join(t.TempDir(), "absent.git")), slog.New(slog.NewTextHandler(io.Discard, nil)))
}

// trees makes a trunk and a candidate export with the given pyproject.toml each.
func trees(t *testing.T, trunkPyproject, candPyproject string) (string, string) {
	t.Helper()
	root := t.TempDir()
	for name, body := range map[string]string{"trunk": trunkPyproject, "cand": candPyproject} {
		if err := os.MkdirAll(filepath.Join(root, name), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(root, name, "pyproject.toml"), []byte(body), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	return filepath.Join(root, "trunk"), filepath.Join(root, "cand")
}

const nextDoc = `{"outcomes":{"tests/test_a.py::test_x":"passed","tests/test_b.py::test_y":"failed"},"collect_errors":{},"seconds":12.5,"python":"3.12","pytest":"7.4.4","finished":true,"source":"landed_candidate"}`

func checkOutput(verdict, next, skipped string) []byte {
	out := fmt.Sprintf(`{"schema_version":1,"mode":"check","verdict":%q,"next_baseline":%s`, verdict, next)
	if skipped != "" {
		out += fmt.Sprintf(`,"next_baseline_skipped":%q`, skipped)
	}
	return []byte(out + "}")
}

// The whole path: a passing verification leaves its result aside under the
// candidate's SHA; nothing is a baseline until it lands; promoting the landed SHA
// makes it trunk's baseline, and the next verification's ensureBaseline finds it
// without running a container.
func TestLandedCandidatesResultBecomesTheNextBaseline(t *testing.T) {
	r := newRunner(t)
	trunkTree, candTree := trees(t, "[project]\n", "[project]\n")
	q := Request{Job: "J1", Attempt: 2, Trunk: "aaaa", Candidate: "cccc"}
	if got := r.offerNext(q, checkOutput("pass", nextDoc, ""), trunkTree, candTree); got != "pending" {
		t.Fatalf("offerNext: %s", got)
	}
	if _, err := os.Stat(filepath.Join(r.baselineDir(), "cccc.json")); !os.IsNotExist(err) {
		t.Fatalf("a candidate that has not landed must not be in the baseline cache: %v", err)
	}
	if err := r.PromoteBaseline("bbbb"); err != nil { // some other commit landing promotes nothing
		t.Fatal(err)
	}
	if err := r.PromoteBaseline("cccc"); err != nil {
		t.Fatal(err)
	}
	if err := r.PromoteBaseline("cccc"); err != nil { // a recovered landing calls it again
		t.Fatal(err)
	}
	entries, err := os.ReadDir(r.baselineDir())
	if err != nil || len(entries) != 1 || entries[0].Name() != "cccc.json" {
		t.Fatalf("baseline cache: %v %v", entries, err)
	}
	run := slotRun{}
	got, err := r.ensureBaseline(context.Background(), Request{Job: "J2", Attempt: 1, Trunk: "cccc"}, "", "", t.TempDir(), &run)
	if err != nil || run.Baseline != "cached" || run.Containers != 0 {
		t.Fatalf("the next verification must find its baseline: %v %+v", err, run)
	}
	var doc struct {
		Outcomes map[string]string `json:"outcomes"`
		Finished bool              `json:"finished"`
	}
	if err := json.Unmarshal(got, &doc); err != nil || !doc.Finished || doc.Outcomes["tests/test_b.py::test_y"] != "failed" {
		t.Fatalf("baseline is not the checker's document: %s %v", got, err)
	}
}

func TestNothingIsKeptThatCouldNotLandOrDoesNotTransfer(t *testing.T) {
	same, _ := trees(t, "[project]\n", "[project]\n")
	cases := []struct {
		name, out, cand, want string
	}{
		{"fail cannot land", string(checkOutput("fail", nextDoc, "")), "[project]\n", "verdict fail"},
		{"error cannot land", string(checkOutput("error", "null", "")), "[project]\n", "verdict error"},
		{"checker declined", string(checkOutput("pass", "null", "test files differ")), "[project]\n", "test files differ"},
		{"unfinished", string(checkOutput("pass", `{"outcomes":{"a":"passed"},"finished":false}`, "")), "[project]\n", "no complete result"},
		{"empty", string(checkOutput("pass", `{"outcomes":{},"finished":true}`, "")), "[project]\n", "no complete result"},
		{"dependencies change", string(checkOutput("pass", nextDoc, "")), "[project]\ndependencies = [\"x\"]\n", "dependency build"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			r := newRunner(t)
			_, candTree := trees(t, "[project]\n", c.cand)
			got := r.offerNext(Request{Job: "J1", Attempt: 1, Candidate: "cccc"}, []byte(c.out), same, candTree)
			if !strings.HasPrefix(got, "skipped: ") || !strings.Contains(got, c.want) {
				t.Fatalf("got %q, want a skip naming %q", got, c.want)
			}
			if err := r.PromoteBaseline("cccc"); err != nil {
				t.Fatal(err)
			}
			if _, err := os.Stat(r.baselineDir()); !os.IsNotExist(err) {
				t.Fatalf("nothing may reach the cache: %v", err)
			}
		})
	}
	t.Run("needs_human can land once approved", func(t *testing.T) {
		r := newRunner(t)
		_, candTree := trees(t, "[project]\n", "[project]\n")
		if got := r.offerNext(Request{Candidate: "cccc"}, checkOutput("needs_human", nextDoc, ""), same, candTree); got != "pending" {
			t.Fatalf("got %q", got)
		}
	})
}

// A flaky job runs several attempts on the same SHA. Each attempt starts by
// clearing what is pending, so only the attempt whose pass is on record can be
// promoted: a pass that crashed before its verdict was logged leaves nothing.
func TestEachVerificationStartsWithNothingPending(t *testing.T) {
	r := newRunner(t)
	trunkTree, candTree := trees(t, "", "")
	if got := r.offerNext(Request{Candidate: "cccc"}, checkOutput("pass", nextDoc, ""), trunkTree, candTree); got != "pending" {
		t.Fatal(got)
	}
	// The trunk repo does not exist, so this attempt fails at its first export, after the clear.
	if _, err := r.Verify(context.Background(), Request{Job: "J1", Attempt: 3, Trunk: "aaaa", Candidate: "cccc"}); err == nil {
		t.Fatal("expected the export to fail")
	}
	if err := r.PromoteBaseline("cccc"); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(r.baselineDir(), "cccc.json")); !os.IsNotExist(err) {
		t.Fatalf("a result from an earlier attempt was promoted: %v", err)
	}
}

func TestBaselineCacheIsBounded(t *testing.T) {
	r := newRunner(t)
	old := time.Now().Add(-time.Hour)
	for i := range maxBaselines + 4 {
		p := filepath.Join(r.baselineDir(), fmt.Sprintf("old%02d.json", i))
		if err := writeAtomic(p, []byte(nextDoc)); err != nil {
			t.Fatal(err)
		}
		if err := os.Chtimes(p, old.Add(time.Duration(i)*time.Second), old.Add(time.Duration(i)*time.Second)); err != nil {
			t.Fatal(err)
		}
	}
	trunkTree, candTree := trees(t, "", "")
	r.offerNext(Request{Candidate: "cccc"}, checkOutput("pass", nextDoc, ""), trunkTree, candTree)
	if err := r.PromoteBaseline("cccc"); err != nil {
		t.Fatal(err)
	}
	entries, err := os.ReadDir(r.baselineDir())
	if err != nil || len(entries) != maxBaselines {
		t.Fatalf("want %d entries, got %d (%v)", maxBaselines, len(entries), err)
	}
	for _, gone := range []string{"old00.json", "old04.json"} {
		if _, err := os.Stat(filepath.Join(r.baselineDir(), gone)); !os.IsNotExist(err) {
			t.Errorf("%s should have been pruned as one of the oldest", gone)
		}
	}
	if _, err := os.Stat(filepath.Join(r.baselineDir(), "cccc.json")); err != nil {
		t.Errorf("the newest baseline was pruned: %v", err)
	}
}
