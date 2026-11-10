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
	if err := r.PromoteBaseline(context.Background(), "bbbb"); err != nil { // some other commit landing promotes nothing
		t.Fatal(err)
	}
	if err := r.PromoteBaseline(context.Background(), "cccc"); err != nil {
		t.Fatal(err)
	}
	if err := r.PromoteBaseline(context.Background(), "cccc"); err != nil { // a recovered landing calls it again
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
			if err := r.PromoteBaseline(context.Background(), "cccc"); err != nil {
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
	if err := r.PromoteBaseline(context.Background(), "cccc"); err != nil {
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
	if err := r.PromoteBaseline(context.Background(), "cccc"); err != nil {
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

// shrinkRepo is a trunk whose second commit deletes test_y, keeps test_z's def,
// changes test_p's cases, deletes TestA (TestB keeps a method of the same name) and
// skips test_d.py at module level; the guard reads these files to tell removed from lost.
func shrinkRepo(t *testing.T) (gitx.Repo, []string) {
	t.Helper()
	dir := t.TempDir()
	repo := gitx.Repo{Dir: dir, Env: []string{"GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_NOSYSTEM=1", "GIT_AUTHOR_NAME=t",
		"GIT_AUTHOR_EMAIL=t@x", "GIT_COMMITTER_NAME=t", "GIT_COMMITTER_EMAIL=t@x"}}
	var shas []string
	classes := "class TestA:\n    def test_init(self):\n        pass\n\nclass TestB:\n    def test_init(self):\n        pass\n"
	skipped := "import pytest\npytest.skip('module', allow_module_level=True)\n\ndef test_m():\n    pass\n"
	for i, files := range []map[string]string{
		{"test_a.py": "def test_x():\n    pass\n\ndef test_y():\n    pass\n\ndef test_z():\n    pass\n\ndef test_p(a):\n    pass\n",
			"test_c.py": classes, "test_d.py": "def test_m():\n    pass\n"},
		{"test_a.py": "def test_x():\n    pass\n\ndef test_z():\n    pass\n\ndef test_p(a):\n    pass\n",
			"test_c.py": classes[strings.Index(classes, "class TestB"):], "test_d.py": skipped},
		{"test_a.py": "def test_x():\n    pass\n\ndef test_z():\n    pass\n\ndef test_p(a):\n    pass\n\n# again\n"},
	} {
		if err := os.MkdirAll(filepath.Join(dir, "tests"), 0o755); err != nil {
			t.Fatal(err)
		}
		for name, body := range files {
			if err := os.WriteFile(filepath.Join(dir, "tests", name), []byte(body), 0o644); err != nil {
				t.Fatal(err)
			}
		}
		args := [][]string{{"add", "-A"}, {"commit", "-qm", fmt.Sprint(i)}}
		if i == 0 {
			args = append([][]string{{"init", "-q", "-b", "main"}}, args...)
		}
		for _, a := range args {
			if _, err := repo.Run(context.Background(), a...); err != nil {
				t.Fatal(err)
			}
		}
		sha, err := repo.Run(context.Background(), "rev-parse", "HEAD")
		if err != nil {
			t.Fatal(err)
		}
		shas = append(shas, sha)
	}
	return repo, shas
}

// Review A, F6: a stored baseline never loses a passing test silently. A test the
// tree deleted, or a parametrised case that is gone, drops (logged); a test that
// fails, or does not report while its def is still there, or sits under a collection
// error, stays required with what really happened under "carried" and the first
// commit it failed on; once it passes again it is an ordinary passing test.
func TestStoredBaselineKeepsLostTestsAsRequired(t *testing.T) {
	repo, shas := shrinkRepo(t)
	var logs strings.Builder
	r := New(Config{}, t.TempDir(), repo, slog.New(slog.NewTextHandler(&logs, nil)))
	ctx := context.Background()
	first := `{"outcomes":{"tests/test_a.py::test_x":"passed","tests/test_a.py::test_y":"passed","tests/test_a.py::test_z":"passed",` +
		`"tests/test_a.py::test_p[1]":"passed","tests/test_a.py::test_p[2]":"passed","tests/test_b.py::test_w":"passed",` +
		`"tests/test_c.py::TestA::test_init":"passed","tests/test_c.py::TestB::test_init":"passed","tests/test_d.py::test_m":"passed"},"collect_errors":{},"finished":true}`
	if got, err := r.storeBaseline(ctx, shas[0], []byte(first)); err != nil || string(got) != first {
		t.Fatalf("the first baseline is stored as it came: %s %v", got, err)
	}
	second := `{"outcomes":{"tests/test_a.py::test_x":"failed","tests/test_a.py::test_p[2]":"passed","tests/test_c.py::TestB::test_init":"passed"},` +
		`"collect_errors":{"tests/test_b.py":"ImportError"},"finished":true,"source":"landed_candidate"}`
	if err := os.MkdirAll(r.pendingDir(), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(r.pendingDir(), shas[1]+".json"), []byte(second), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := r.PromoteBaseline(ctx, shas[1]); err != nil {
		t.Fatal(err)
	}
	var doc baselineDoc
	var raw map[string]any
	b, err := os.ReadFile(filepath.Join(r.baselineDir(), shas[1]+".json"))
	if err != nil || json.Unmarshal(b, &doc) != nil || json.Unmarshal(b, &raw) != nil {
		t.Fatalf("promoted baseline: %v %s", err, b)
	}
	want := map[string]string{"tests/test_a.py::test_x": "passed", "tests/test_b.py::test_w": "passed",
		"tests/test_a.py::test_p[2]": "passed", "tests/test_c.py::TestB::test_init": "passed", "tests/test_d.py::test_m": "passed"}
	if fmt.Sprint(doc.Outcomes) != fmt.Sprint(want) {
		t.Fatalf("outcomes %v, want %v (test_y, test_z, test_p[1] and TestA's test_init are not in their collected files, the rest stay required)", doc.Outcomes, want)
	}
	wantCarried := map[string]carriedRun{"tests/test_a.py::test_x": {"failed", shas[1]}, "tests/test_b.py::test_w": {"missing", shas[1]},
		"tests/test_d.py::test_m": {"missing", shas[1]}}
	if fmt.Sprint(doc.Carried) != fmt.Sprint(wantCarried) || raw["source"] != "landed_candidate" {
		t.Fatalf("carried %v, want %v; other fields kept: %v", doc.Carried, wantCarried, raw["source"])
	}
	for _, line := range []string{"tests/test_a.py::test_p[1] tests/test_a.py::test_y tests/test_a.py::test_z tests/test_c.py::TestA::test_init",
		"tests/test_a.py::test_x tests/test_b.py::test_w tests/test_d.py::test_m"} {
		if !strings.Contains(logs.String(), line) {
			t.Fatalf("the log names %q: %s", line, logs.String())
		}
	}
	// third: test_x passes again; test_m still does not report (its since stays the commit it first failed on);
	// TestB's test_init stops reporting while its file reports nothing and its def is there: lost from here
	third := `{"outcomes":{"tests/test_a.py::test_x":"passed","tests/test_a.py::test_p[2]":"passed","tests/test_b.py::test_w":"passed"},"collect_errors":{},"finished":true}`
	got, err := r.storeBaseline(ctx, shas[2], []byte(third))
	doc = baselineDoc{}
	if err != nil || json.Unmarshal(got, &doc) != nil {
		t.Fatal(err)
	}
	if fmt.Sprint(doc.Carried) != fmt.Sprint(map[string]carriedRun{"tests/test_c.py::TestB::test_init": {"missing", shas[2]}, "tests/test_d.py::test_m": {"missing", shas[1]}}) ||
		doc.Outcomes["tests/test_d.py::test_m"] != "passed" || doc.Outcomes["tests/test_a.py::test_x"] != "passed" {
		t.Fatalf("third: %s (shas %v)", got, shas)
	}
}

// A landing whose parent left no baseline (its result was skipped, or a speculative
// check computed one inline after the hand-off was unavailable, which is never
// stored) is compared with the newest stored baseline further up the chain.
func TestStoredBaselineSkipsAncestorsWithoutOne(t *testing.T) {
	repo, shas := shrinkRepo(t)
	r := New(Config{}, t.TempDir(), repo, slog.New(slog.NewTextHandler(io.Discard, nil)))
	ctx := context.Background()
	if _, err := r.storeBaseline(ctx, shas[0], []byte(`{"outcomes":{"tests/test_a.py::test_x":"passed"},"collect_errors":{},"finished":true}`)); err != nil {
		t.Fatal(err)
	}
	got, err := r.storeBaseline(ctx, shas[2], []byte(`{"outcomes":{"tests/test_a.py::test_x":"failed"},"collect_errors":{},"finished":true}`))
	var doc baselineDoc
	if err != nil || json.Unmarshal(got, &doc) != nil || doc.Outcomes["tests/test_a.py::test_x"] != "passed" ||
		doc.Carried["tests/test_a.py::test_x"] != (carriedRun{"failed", shas[2]}) {
		t.Fatalf("compared with the grandparent's baseline: %s %v", got, err)
	}
}
