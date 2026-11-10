package lander

// Review adversarial-0.1.0 of the landing lane: L3, L4, L6, L7 and L8, ported from the
// review's evidence (reviews/adversarial-0.1.0/lane/evidence/lander_review_test.go.txt).
// Each test failed on 7a53bd2 and asserts the fixed behaviour.

import (
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/queue"
	"github.com/rutts29/fleet/internal/verify"
)

// L3: a verification behind the head that ends in an error is not a verdict on the job:
// the error may be the commit ahead's. It is on record as a failing step, the job waits
// (no rerun while it is behind), and when the job ahead is rejected it is verified
// again on trunk and lands.
func TestJobBehindIsNotRejectedForAnErrorOnTheCommitAhead(t *testing.T) {
	e := newEnv(t)
	e.width = 2
	j1, j2 := twoJobs(t, e)
	release := make(chan struct{})
	e.fake.answer = func(ctx context.Context, q verify.Request, _ int) (queue.Verdict, error) {
		switch {
		case q.Job == j1:
			select {
			case <-release:
			case <-ctx.Done():
				return queue.Verdict{}, ctx.Err()
			}
			return queue.Verdict{Verdict: queue.VerdictFail, Codes: []string{"vacuous_test"}}, nil // J1 is bad
		case q.Speculative: // J2 on J1's commit: whatever J1 broke breaks this run
			return queue.Verdict{}, errors.New("build-deps: exit status 1: tomllib.TOMLDecodeError (the pyproject.toml of " + q.Trunk + ")")
		}
		return queue.Verdict{Verdict: queue.VerdictPass}, nil
	}
	e.startDaemon()
	b := e.await(j2, func(j queue.Job) bool { return j.Failing != nil || j.State.Terminal() })
	if b.State != queue.Verifying || !strings.Contains(b.Failing.Error, "held until it is the head") || !strings.Contains(b.Failing.Error, "TOMLDecodeError") {
		t.Fatalf("J2: %s %+v %+v", b.State, b.Failing, b.Rejection)
	}
	calls := func() int {
		return len(slices.DeleteFunc(e.fake.requests(), func(q verify.Request) bool { return q.Job != j2 }))
	}
	time.Sleep(time.Second) // a hot loop would show here
	if n, a := calls(), e.job(j1); n != 1 || a.State != queue.Verifying || a.Verdict != nil {
		t.Fatalf("while J1 verifies: %d verifications of J2; J1 %s", n, a.State)
	}
	close(release)
	if a := e.settled(j1); a.State != queue.Rejected {
		t.Fatalf("J1: %+v", a)
	}
	if b = e.settled(j2); b.State != queue.Landed || b.Old != e.job(j1).Base {
		t.Fatalf("J2 after J1's rejection: %s %+v (landed on %s)", b.State, b.Rejection, b.Old)
	}
	e.await(j2, func(j queue.Job) bool { return j.Failing == nil }) // the hold's record is closed (recovered)
}

// L3, the job ahead lands: the held job runs again as a new attempt at the head, on trunk.
func TestHeldJobRunsAgainAsTheHead(t *testing.T) {
	e := newEnv(t)
	e.width = 2
	j1, j2 := twoJobs(t, e)
	release := make(chan struct{})
	e.fake.answer = func(ctx context.Context, q verify.Request, _ int) (queue.Verdict, error) {
		switch {
		case q.Job == j1:
			<-release
		case q.Speculative:
			return queue.Verdict{Verdict: queue.VerdictError, Summary: "checker_error: on the commit ahead"}, nil
		}
		return queue.Verdict{Verdict: queue.VerdictPass}, nil
	}
	e.startDaemon()
	e.await(j2, func(j queue.Job) bool { return j.Failing != nil })
	close(release)
	a, b := e.settled(j1), e.settled(j2)
	if a.State != queue.Landed || b.State != queue.Landed || b.Attempt != 2 {
		t.Fatalf("J1 %s, J2 %s at attempt %d", a.State, b.State, b.Attempt)
	}
	if q := requestFor(t, e, j2, 2); q.Speculative || q.Trunk != a.New {
		t.Fatalf("J2's second attempt: %+v", q)
	}
	types := strings.Join(e.eventTypes(), " ")
	if !strings.Contains(types, "job_step_failing") || !strings.Contains(types, "job_step_recovered") {
		t.Fatalf("events: %s", types)
	}
}

// L6 after approval, scripted: at the head, a failed dependency build is trunk's, not
// the job's. The lane retries with the failure on record (once), rejects nothing, and
// the job lands once the build works.
func TestHeadDependencyBuildFailureIsRetriedNotRejected(t *testing.T) {
	e := newEnv(t)
	e.retry = 50 * time.Millisecond
	l := e.acquire("a1", "rich/a.py")
	ws := e.workspace("ws-a1")
	writeFile(t, ws, "rich/a.py", "def changed():\n    return 1\n")
	id := e.submit("a1", l, ws, commitAll(t, ws, "small fix"))
	fixed := make(chan struct{})
	e.fake.answer = func(ctx context.Context, q verify.Request, _ int) (queue.Verdict, error) {
		select {
		case <-fixed:
			return queue.Verdict{Verdict: queue.VerdictPass}, nil
		default:
			return queue.Verdict{}, fmt.Errorf("%w: build-deps: exit status 1: AttributeError: 'str' object has no attribute 'items'", verify.ErrDepsBuild)
		}
	}
	e.startDaemon()
	j := e.await(id, func(j queue.Job) bool { return j.Failing != nil || j.State.Terminal() })
	if j.State != queue.Verifying || !strings.HasPrefix(j.Failing.Error, "trunk ") || !strings.Contains(j.Failing.Error, "no job can be verified until its dependency build works") {
		t.Fatalf("%s %+v %+v", j.State, j.Failing, j.Rejection)
	}
	time.Sleep(300 * time.Millisecond) // several retries
	if n := len(e.fake.requests()); n < 2 || n > 10 {
		t.Fatalf("%d builds in 300 ms with a 50 ms retry", n)
	}
	close(fixed)
	if j = e.settled(id); j.State != queue.Landed {
		t.Fatalf("%s %+v", j.State, j.Rejection)
	}
	failing := slices.DeleteFunc(e.eventTypes(), func(s string) bool { return s != "job_step_failing" })
	if len(failing) != 1 {
		t.Fatalf("job_step_failing %d times", len(failing))
	}
}

// fakeDockerOnPath puts a docker on PATH that runs nothing: `run` prints this
// attempt's passing result for its mode, with the nonce, as the checker would.
func fakeDockerOnPath(t *testing.T) {
	t.Helper()
	bin := t.TempDir()
	script := `#!/bin/sh
[ "$1" = run ] || exit 0
for a; do mode=$a; done
if [ "$mode" = baseline ]; then
  printf '{"nonce":"%s","mode":"baseline","job":"%s","attempt":%s,"verdict":"pass","baseline":{"outcomes":{"tests/test_a.py::test_x":"passed"},"collect_errors":{},"finished":true}}\n' "$FLEET_VERDICT_NONCE" "$FLEET_JOB" "$FLEET_ATTEMPT"
else
  printf '{"nonce":"%s","mode":"check","job":"%s","attempt":%s,"verdict":"pass","reasons":[],"next_baseline":{"outcomes":{"tests/test_a.py::test_x":"passed"},"collect_errors":{},"finished":true}}\n' "$FLEET_VERDICT_NONCE" "$FLEET_JOB" "$FLEET_ATTEMPT"
fi
`
	if err := os.WriteFile(filepath.Join(bin, "docker"), []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
}

// L6 and L3 on the real verify.Runner (a docker on PATH that prints a pass, and a
// build-deps.sh that runs the real dependency build's first step, reqs._roots, on the
// tree's pyproject.toml). Width 2. J1 writes a pyproject.toml that is valid TOML, leaves
// [tool.pytest] alone, and breaks the dependency build; J2, an honest change, is behind it.
//   - J2's verification builds /deps from J1's commit, which fails: J2 is held, not rejected.
//   - J1's gate passes on trunk's dependencies; the dependency change parks it as
//     needs_human (dependency_build_changed). Nothing lands.
//   - A human approves J1; it lands. J2, now the head, fails to build trunk's
//     dependencies: the lane retries with that on record and rejects nothing.
//   - A human repairs trunk outside the lane and accepts the move: J2 lands.
func TestDependencyChangeParksAndABrokenBuildRejectsNothing(t *testing.T) {
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	verifierDir, err := filepath.Abs(filepath.Join("..", "..", "verifier"))
	if err != nil {
		t.Fatal(err)
	}
	fakeDockerOnPath(t)
	e := newEnv(t)
	stub := t.TempDir()
	script := "#!/bin/sh\npython3 -I -c 'import sys, tomllib; sys.path.insert(0, sys.argv[2]); from fleet_verifier import reqs; " +
		"reqs._roots(tomllib.load(open(sys.argv[1] + \"/pyproject.toml\", \"rb\")))' \"$1\" '" + verifierDir + "' || exit 1\nmkdir -p \"$2\"\n"
	if err := os.WriteFile(filepath.Join(stub, "build-deps.sh"), []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	good := "[tool.poetry]\nname = \"demo\"\n\n[tool.poetry.dependencies]\npython = \"^3.12\"\n"
	e.moveTrunkExternally("pyproject.toml", good)
	if _, err := e.eng.Do(ctx, "seed-observe", queue.ObserveTrunk{Tip: e.tip()}, 0); err != nil {
		t.Fatal(err)
	}
	if _, err := e.eng.Do(ctx, "seed-accept", queue.Resume{Accept: true, Tip: e.tip()}, 0); err != nil {
		t.Fatal(err)
	}

	l1 := e.acquire("a1", "pyproject.toml")
	ws1 := e.workspace("ws-a1")
	writeFile(t, ws1, "pyproject.toml", "[tool.poetry]\nname = \"demo\"\ndependencies = \"requests\"\n")
	j1 := e.submit("a1", l1, ws1, commitAll(t, ws1, "tidy pyproject"))
	l2 := e.acquire("a2", "rich/b.py")
	ws2 := e.workspace("ws-a2")
	writeFile(t, ws2, "rich/b.py", "def b():\n    return 3\n")
	j2 := e.submit("a2", l2, ws2, commitAll(t, ws2, "honest change"))

	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	runner := verify.New(verify.Config{VerifierDir: stub, Timeout: time.Minute, TestPaths: []string{"tests"}, Tag: "fake"}, e.dir, e.trunk, logger)
	ln := New(e.eng, runner, e.dir, nil, logger)
	ln.SetWidth(2)
	ln.retry = 100 * time.Millisecond
	rctx, cancel := context.WithCancel(ctx)
	done := make(chan error, 1)
	go func() { done <- ln.Run(rctx) }()
	e.stop = func() {
		cancel()
		if err := <-done; err != nil {
			t.Error(err)
		}
	}

	trunk0 := e.tip()
	a := e.settled(j1)
	b := e.await(j2, func(j queue.Job) bool { return j.Failing != nil || j.State.Terminal() })
	if a.State != queue.NeedsHuman || a.Verdict == nil || !slices.Contains(a.Verdict.Codes, verify.DependencyBuildChanged) ||
		!strings.Contains(a.Verdict.Summary, "pyproject.toml") {
		t.Fatalf("J1: %s %+v", a.State, a.Verdict)
	}
	if b.State != queue.Verifying || !strings.Contains(b.Failing.Error, "held until it is the head") || !strings.Contains(b.Failing.Error, "AttributeError") {
		t.Fatalf("J2: %s %+v %+v", b.State, b.Failing, b.Rejection)
	}
	if e.tip() != trunk0 {
		t.Fatal("something landed without a human")
	}
	if _, err := e.eng.Do(ctx, engine.NewKey(), queue.Approve{Job: j1}, 0); err != nil {
		t.Fatal(err)
	}
	if a = e.settled(j1); a.State != queue.Landed {
		t.Fatalf("J1 after approval: %+v", a)
	}
	b = e.await(j2, func(j queue.Job) bool {
		return j.State.Terminal() || (j.Failing != nil && strings.Contains(j.Failing.Error, "no job can be verified"))
	})
	if b.State != queue.Verifying || b.Attempt < 2 {
		t.Fatalf("J2 as the head on a trunk whose dependencies do not build: %s attempt %d %+v", b.State, b.Attempt, b.Rejection)
	}
	// The human repairs trunk outside the lane and accepts the move.
	fix := e.moveTrunkExternally("pyproject.toml", good)
	actx, acancel := context.WithTimeout(ctx, 60*time.Second)
	defer acancel()
	if err := e.eng.Await(actx, "", func(s *engine.State, _ time.Time) bool { return s.Queue.TrunkMoved != nil }); err != nil {
		t.Fatalf("the repair was not seen: %v", err)
	}
	if _, err := e.eng.Do(ctx, engine.NewKey(), queue.Resume{Accept: true, Tip: fix}, 0); err != nil {
		t.Fatal(err)
	}
	if b = e.settled(j2); b.State != queue.Landed || b.Old != fix {
		t.Fatalf("J2 after the repair: %s %+v (on %s, fix %s)", b.State, b.Rejection, b.Old, fix)
	}
}

// L4: verify_width is lowered from 2 to 1 while J1 (the head) and J2 behind it are
// verifying, and J1's attempt fails in a way that gets the one automatic retry. The
// narrowing cancels J2's verification (outside the window now), and J1's retry starts
// at once; J2 runs again as a new attempt at the head, and both land.
func TestNarrowedLaneStartsTheHeadsRetryAtOnce(t *testing.T) {
	e := newEnv(t)
	e.width = 2
	j1, j2 := twoJobs(t, e)
	j2Running, failNow, retried, j2Cut := make(chan struct{}), make(chan struct{}), make(chan struct{}, 1), make(chan struct{}, 1)
	e.fake.answer = func(ctx context.Context, q verify.Request, _ int) (queue.Verdict, error) {
		switch {
		case q.Job == j1 && q.Attempt == 1:
			<-failNow
			return queue.Verdict{Verdict: queue.VerdictFail, Codes: []string{"pass_to_pass_failed"},
				Failing: []queue.FailingTest{{ID: "tests/test_a.py::test_flaky"}}}, nil
		case q.Job == j1:
			retried <- struct{}{}
		case q.Speculative: // J2, as the real verifier: its verdict waits for J1's pass
			close(j2Running)
			if err := q.HandOff(ctx); err != nil {
				j2Cut <- struct{}{}
				return queue.Verdict{}, err
			}
		}
		return queue.Verdict{Verdict: queue.VerdictPass}, nil
	}
	l := e.lander()
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- l.Run(ctx) }()
	e.stop = func() {
		cancel()
		if err := <-done; err != nil {
			t.Error(err)
		}
	}
	<-j2Running
	l.SetWidth(1)
	select {
	case <-j2Cut:
	case <-time.After(10 * time.Second):
		t.Fatal("narrowing did not cancel the verification outside the window")
	}
	close(failNow)
	start := time.Now()
	select {
	case <-retried:
	case <-time.After(10 * time.Second):
		t.Fatal("the head's retry did not start")
	}
	t.Logf("the head's retry started %s after its first attempt failed", time.Since(start).Round(time.Millisecond))
	a, b := e.settled(j1), e.settled(j2)
	if a.State != queue.Landed || b.State != queue.Landed || b.Attempt != 2 {
		t.Fatalf("J1 %s, J2 %s at attempt %d", a.State, b.State, b.Attempt)
	}
	if q := requestFor(t, e, j2, 2); q.Speculative || q.Trunk != a.New {
		t.Fatalf("J2's second attempt: %+v", q)
	}
}

// L7: a candidate that replaces the hot file CHANGELOG.md with a directory of that
// name is out of lease for every file in it; a real edit of CHANGELOG.md still lands.
func TestDirectoryNamedLikeAHotFileIsOutOfLease(t *testing.T) {
	e := newEnv(t)
	l := e.acquire("a1", "rich/a.py")
	ws := e.workspace("ws-a1")
	writeFile(t, ws, "rich/a.py", "def changed():\n    return 1\n")
	git(t, ws, "rm", "--quiet", "CHANGELOG.md")
	writeFile(t, ws, "CHANGELOG.md/payload.py", "print('no lease names this file')\n")
	writeFile(t, ws, "CHANGELOG.md/deep/conftest.py", "import os\n")
	id := e.submit("a1", l, ws, commitAll(t, ws, "small fix"))
	e.startDaemon()
	j := e.settled(id)
	if j.State != queue.Rejected || j.Rejection.Reason != queue.OutOfLease ||
		!slices.Equal(j.Rejection.Paths, []string{"CHANGELOG.md/deep/conftest.py", "CHANGELOG.md/payload.py"}) {
		t.Fatalf("%s %+v", j.State, j.Rejection)
	}
	l2 := e.acquire("a2", "rich/b.py")
	ws2 := e.workspace("ws-a2")
	writeFile(t, ws2, "rich/b.py", "def b():\n    return 3\n")
	writeFile(t, ws2, "CHANGELOG.md", changelog+"- a2's entry\n")
	id2 := e.submit("a2", l2, ws2, commitAll(t, ws2, "with a changelog entry"))
	if j2 := e.settled(id2); j2.State != queue.Landed {
		t.Fatalf("a CHANGELOG.md edit: %s %+v", j2.State, j2.Rejection)
	}
	if got := git(t, e.dir+"/trunk.git", "show", "main:CHANGELOG.md"); !strings.Contains(got, "a2's entry") {
		t.Fatalf("trunk's CHANGELOG.md: %s", got)
	}
}

// L8: one landing of 1,500 generated files with 40 functions each gives a digest entry
// of MaxDigestFiles files of at most MaxDigestSymbols symbols, with counts of the rest.
func TestOneLandingsDigestIsCapped(t *testing.T) {
	e := newEnv(t)
	l := e.acquire("a1", "gen/**")
	ws := e.workspace("ws-a1")
	var body strings.Builder
	for i := range 40 {
		fmt.Fprintf(&body, "def generated_function_%02d():\n    return 1\n\n", i)
	}
	for i := range 1500 {
		writeFile(t, ws, fmt.Sprintf("gen/module_%04d.py", i), body.String())
	}
	id := e.submit("a1", l, ws, commitAll(t, ws, "generated client"))
	e.startDaemon()
	if j := e.settled(id); j.State != queue.Landed {
		t.Fatalf("%s %+v", j.State, j.Rejection)
	}
	entries, _, err := e.eng.Digest(context.Background(), 0)
	if err != nil || len(entries) != 1 {
		t.Fatalf("%v %d", err, len(entries))
	}
	d := entries[0]
	if len(d.Files) != queue.MaxDigestFiles || d.FilesOmitted != 1500-queue.MaxDigestFiles {
		t.Fatalf("%d files listed, %d omitted", len(d.Files), d.FilesOmitted)
	}
	for _, f := range d.Files {
		if len(f.Symbols) != queue.MaxDigestSymbols || f.SymbolsOmitted != 40-queue.MaxDigestSymbols {
			t.Fatalf("%s: %d symbols, %d omitted", f.Path, len(f.Symbols), f.SymbolsOmitted)
		}
	}
}
