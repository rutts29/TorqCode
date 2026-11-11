package verify

// Review adversarial-0.1.0 of the landing lane: L1, L2, L5 and L6, ported from the review's
// evidence (reviews/adversarial-0.1.0/lane/evidence/verify_review_test.go.txt). Each test
// failed on 7a53bd2 and asserts the fixed behaviour.

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/gitx"
	"github.com/rutts29/fleet/internal/queue"
)

// symlinkRepo is a repository whose one commit holds pyproject.toml and poetry.lock,
// each a symbolic link to the given absolute host path, or a small regular file when
// the target is "": what a candidate can commit under a lease on those two paths.
func symlinkRepo(t *testing.T, pyproject, lock string) (gitx.Repo, string) {
	t.Helper()
	dir := t.TempDir()
	repo := gitx.Repo{Dir: dir, Env: []string{"GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_NOSYSTEM=1", "GIT_AUTHOR_NAME=t",
		"GIT_AUTHOR_EMAIL=t@x", "GIT_COMMITTER_NAME=t", "GIT_COMMITTER_EMAIL=t@x"}}
	ctx := context.Background()
	if _, err := repo.Run(ctx, "init", "-q", "-b", "main"); err != nil {
		t.Fatal(err)
	}
	for name, target := range map[string]string{"pyproject.toml": pyproject, "poetry.lock": lock} {
		if target == "" {
			if err := os.WriteFile(filepath.Join(dir, name), []byte("[project]\nname = \"x\"\n"), 0o644); err != nil {
				t.Fatal(err)
			}
		} else if err := os.Symlink(target, filepath.Join(dir, name)); err != nil {
			t.Fatal(err)
		}
	}
	for _, a := range [][]string{{"add", "-A"}, {"commit", "-qm", "candidate"}} {
		if _, err := repo.Run(ctx, a...); err != nil {
			t.Fatal(err)
		}
	}
	sha, err := repo.Run(ctx, "rev-parse", "HEAD")
	if err != nil {
		t.Fatal(err)
	}
	return repo, sha
}

// exported is the real export of sha, as Verify makes it.
func exported(t *testing.T, repo gitx.Repo, sha string) (*Runner, string) {
	t.Helper()
	fleet := t.TempDir()
	r := New(Config{}, fleet, repo, slog.New(slog.NewTextHandler(io.Discard, nil)))
	work := filepath.Join(fleet, "tmp", "J2-1")
	tree := filepath.Join(work, "trunk")
	if err := r.export(context.Background(), sha, tree, work); err != nil {
		t.Fatal(err)
	}
	return r, tree
}

// L1: the key of an exported tree depends on that tree alone. A symlinked lockfile
// counts as its target's text, so fleetd reads no host file through it.
func TestDepsKeyDoesNotFollowACandidatesSymlink(t *testing.T) {
	secret := filepath.Join(t.TempDir(), "cloud.env")
	if err := os.WriteFile(secret, []byte("DAYTONA_API_KEY=one\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	repo, sha := symlinkRepo(t, "", secret)
	_, tree := exported(t, repo, sha)
	if target, err := os.Readlink(filepath.Join(tree, "poetry.lock")); err != nil || target != secret {
		t.Fatalf("the export does not hold the candidate's symlink: %q %v", target, err)
	}
	k1, err := depsKey(tree)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(secret, []byte("DAYTONA_API_KEY=two\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if k2, err := depsKey(tree); err != nil || k1 != k2 {
		t.Fatalf("the key follows the link to %s: %s -> %s (%v)", secret, k1, k2, err)
	}
	// Replacing the symlink by a regular file with the same content changes the key: they are different inputs.
	if err := os.Remove(filepath.Join(tree, "poetry.lock")); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(tree, "poetry.lock"), []byte("DAYTONA_API_KEY=two\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if k3, err := depsKey(tree); err != nil || k3 == k1 {
		t.Fatalf("a regular file has the symlink's key: %s %v", k3, err)
	}
}

// L1, the consequence that cost the daemon: a link to /dev/zero. depsKey runs in a
// child with a watchdog at 200 MB of heap, so a regression cannot take the box.
func TestDepsKeyOnDevZeroReturns(t *testing.T) {
	if tree := os.Getenv("FLEET_TEST_DEVZERO_TREE"); tree != "" {
		go func() {
			for {
				var m runtime.MemStats
				runtime.ReadMemStats(&m)
				if m.HeapAlloc > 200<<20 {
					_, _ = os.Stderr.WriteString("depsKey still reading: heap past 200 MB\n")
					os.Exit(42)
				}
				time.Sleep(2 * time.Millisecond)
			}
		}()
		if _, err := depsKey(tree); err != nil {
			t.Fatal(err)
		}
		return
	}
	repo, sha := symlinkRepo(t, "", "/dev/zero")
	_, tree := exported(t, repo, sha)
	cmd := exec.Command(os.Args[0], "-test.run=^TestDepsKeyOnDevZeroReturns$")
	cmd.Env = append(os.Environ(), "FLEET_TEST_DEVZERO_TREE="+tree)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("depsKey on poetry.lock -> /dev/zero: %v\n%s", err, out)
	}
}

// L1: anything that is not a regular file or a symlink is refused, a regular file
// past the bound is refused, and a regular file's key is the one cache/deps already
// holds (sha256 of the lockfile then pyproject.toml, first 16 hex digits).
func TestDepsKeyRefusesWhatIsNotAFileAndKeepsOldKeys(t *testing.T) {
	trunk, _ := trees(t, "[project]\nname = \"x\"\n", "")
	if err := os.WriteFile(filepath.Join(trunk, "poetry.lock"), []byte("lock"), 0o644); err != nil {
		t.Fatal(err)
	}
	sum := sha256.Sum256([]byte("lock[project]\nname = \"x\"\n"))
	if k, err := depsKey(trunk); err != nil || k != hex.EncodeToString(sum[:])[:16] {
		t.Fatalf("the key of regular files changed: %s %v", k, err)
	}
	dir, _ := trees(t, "", "")
	if err := os.Mkdir(filepath.Join(dir, "poetry.lock"), 0o755); err != nil {
		t.Fatal(err)
	}
	if _, err := depsKey(dir); err == nil || !strings.Contains(err.Error(), "not a regular file") {
		t.Fatalf("a directory named poetry.lock: %v", err)
	}
	big, _ := trees(t, "", "")
	f, err := os.Create(filepath.Join(big, "poetry.lock"))
	if err != nil {
		t.Fatal(err)
	}
	if err := errors.Join(f.Truncate(maxDepsInput+1), f.Close()); err != nil {
		t.Fatal(err)
	}
	if _, err := depsKey(big); err == nil || !strings.Contains(err.Error(), "larger than") {
		t.Fatalf("a lockfile past the bound: %v", err)
	}
}

// repoVerifier is the module's verifier/repo directory.
func repoVerifier(t *testing.T) string {
	t.Helper()
	dir, err := filepath.Abs(filepath.Join("..", "..", "verifier", "repo"))
	if err != nil {
		t.Fatal(err)
	}
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	return dir
}

// overlayFor writes the overlay the harness gives fleetd for a repo workload.
func overlayFor(t *testing.T, workdir string) {
	t.Helper()
	venv := filepath.Join(t.TempDir(), "venv")
	if err := os.MkdirAll(filepath.Join(venv, "lib", "python3.13", "site-packages"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(venv, "bin"), 0o755); err != nil { // every venv has one; the deps build copies its scripts (ebcc7b4)
		t.Fatal(err)
	}
	overlay := filepath.Join(t.TempDir(), "overlay.json")
	doc, _ := json.Marshal(map[string]any{"slug": "demo", "venv": venv, "workdir": workdir, "env": map[string]string{}, "pytest_args": []string{}})
	if err := os.WriteFile(overlay, doc, 0o644); err != nil {
		t.Fatal(err)
	}
	t.Setenv("FLEET_VERIFIER_OVERLAY", overlay)
}

// L2: with the repo workloads' build, a pyproject.toml that is a symlink to a host
// file never reaches /deps. fleetd refuses the tree before the build runs.
func TestEnsureDepsRefusesASymlinkedInput(t *testing.T) {
	vdir := repoVerifier(t)
	secret := filepath.Join(t.TempDir(), "cloud.env")
	if err := os.WriteFile(secret, []byte("DAYTONA_API_KEY=dtn_live_secret\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	repo, sha := symlinkRepo(t, secret, "")
	overlayFor(t, ".")
	r, tree := exported(t, repo, sha)
	r.cfg.VerifierDir = vdir
	if deps, err := r.ensureDeps(context.Background(), tree); !errors.Is(err, ErrDepsBuild) || !strings.Contains(err.Error(), "pyproject.toml is not a regular file") {
		t.Fatalf("ensureDeps on a symlinked pyproject.toml: %q, %v", deps, err)
	}
	entries, _ := os.ReadDir(filepath.Join(r.dir, "cache", "deps"))
	if len(entries) != 0 {
		t.Fatalf("cache/deps holds %v", entries)
	}
}

// L2, the build's own guard: build_deps.py refuses a pyproject.toml that is a link, or
// that sits under a linked directory on the way to the workdir, and copies a regular one.
func TestBuildDepsRefusesLinks(t *testing.T) {
	vdir := repoVerifier(t)
	secretDir := t.TempDir()
	if err := os.WriteFile(filepath.Join(secretDir, "pyproject.toml"), []byte("SECRET=1\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	run := func(tree, workdir string) (string, error) {
		overlayFor(t, workdir)
		out := t.TempDir()
		cmd := exec.Command(filepath.Join(vdir, "build-deps.sh"), tree, out)
		b, err := cmd.CombinedOutput()
		if err == nil {
			got, rerr := os.ReadFile(filepath.Join(out, ".fleet-pytest.toml"))
			return string(got), rerr
		}
		return string(b), err
	}
	leaf := t.TempDir()
	if err := os.Symlink(filepath.Join(secretDir, "pyproject.toml"), filepath.Join(leaf, "pyproject.toml")); err != nil {
		t.Fatal(err)
	}
	if out, err := run(leaf, "."); err == nil || !strings.Contains(out, "symbolic link") {
		t.Fatalf("a linked pyproject.toml: %v %s", err, out)
	}
	mid := t.TempDir()
	if err := os.MkdirAll(filepath.Join(mid, "libs"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(secretDir, filepath.Join(mid, "libs", "pkg")); err != nil {
		t.Fatal(err)
	}
	if out, err := run(mid, "libs/pkg"); err == nil || !strings.Contains(out, "libs/pkg is a symbolic link") {
		t.Fatalf("a linked directory on the way: %v %s", err, out)
	}
	dir := t.TempDir()
	if err := os.Mkdir(filepath.Join(dir, "pyproject.toml"), 0o755); err != nil {
		t.Fatal(err)
	}
	if out, err := run(dir, "."); err == nil || !strings.Contains(out, "not a regular file") {
		t.Fatalf("a directory named pyproject.toml: %v %s", err, out)
	}
	plain := t.TempDir()
	if err := os.WriteFile(filepath.Join(plain, "pyproject.toml"), []byte("[tool.pytest.ini_options]\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if out, err := run(plain, "."); err != nil || out != "[tool.pytest.ini_options]\n" {
		t.Fatalf("a regular pyproject.toml: %v %q", err, out)
	}
}

// L5: the baseline handed to the job behind is the baseline trunk gets when the job
// ahead lands, also when the store's guard carries a test the checker dropped.
// J1 (shas[1] of shrinkRepo) skips tests/test_d.py at module level and changes its
// parametrised test; the document is the checker's next baseline for it (the review's
// evidence/checker_side.py prints it).
func TestHandOffIsTheBaselineTrunkGetsWhenTheGuardCarries(t *testing.T) {
	repo, shas := shrinkRepo(t)
	r := New(Config{}, t.TempDir(), repo, slog.New(slog.NewTextHandler(io.Discard, nil)))
	ctx := context.Background()
	first := `{"outcomes":{"tests/test_a.py::test_x":"passed","tests/test_d.py::test_m[1]":"passed","tests/test_d.py::test_m[2]":"passed"},"collect_errors":{},"finished":true}`
	if _, err := r.storeBaseline(ctx, shas[0], []byte(first)); err != nil {
		t.Fatal(err)
	}
	trunkTree, candTree := trees(t, "[project]\n", "[project]\n")
	j1 := `{"collect_errors": {}, "finished": true, "outcomes": {"tests/test_a.py::test_x": "passed"}, "source": "landed_candidate"}`
	if got := r.offerNext(Request{Job: "J1", Candidate: shas[1]}, checkOutput("needs_human", j1, ""), trunkTree, candTree); got != "pending" {
		t.Fatal(got)
	}
	dest := filepath.Join(t.TempDir(), "baseline.json")
	r.handOff(ctx, Request{Job: "J2", Trunk: shas[1], HandOff: func(context.Context) error { return nil }}, dest)
	handed, err := os.ReadFile(dest)
	if err != nil {
		t.Fatal(err)
	}
	if err := r.PromoteBaseline(ctx, shas[1]); err != nil {
		t.Fatal(err)
	}
	promoted, err := os.ReadFile(filepath.Join(r.baselineDir(), shas[1]+".json"))
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(handed, promoted) {
		t.Fatalf("handed to J2:\n%s\ntrunk's baseline:\n%s", handed, promoted)
	}
	var doc baselineDoc
	if err := json.Unmarshal(handed, &doc); err != nil || doc.Carried["tests/test_d.py::test_m[1]"].Outcome != "missing" {
		t.Fatalf("the fixture no longer carries anything: %s %v", handed, err)
	}
	// After the landing the stored one is read: the same document.
	dest2 := filepath.Join(t.TempDir(), "baseline.json")
	r.handOff(ctx, Request{Job: "J3", Trunk: shas[1], HandOff: func(context.Context) error { return nil }}, dest2)
	if again, err := os.ReadFile(dest2); err != nil || !bytes.Equal(again, promoted) {
		t.Fatalf("after the landing: %s %v", again, err)
	}
}

// fakeDocker puts a docker on PATH that runs nothing: `run` prints this attempt's
// result for its mode (the last argument), with the nonce, as the checker would;
// everything else succeeds silently. FAKE_VERDICT sets the check's verdict.
func fakeDocker(t *testing.T) {
	t.Helper()
	bin := t.TempDir()
	script := `#!/bin/sh
[ "$1" = run ] || exit 0
for a; do mode=$a; done
if [ "$mode" = baseline ]; then
  printf '{"nonce":"%s","mode":"baseline","job":"%s","attempt":%s,"verdict":"pass","baseline":{"outcomes":{"tests/test_a.py::test_x":"passed"},"collect_errors":{},"finished":true}}\n' "$FLEET_VERDICT_NONCE" "$FLEET_JOB" "$FLEET_ATTEMPT"
else
  printf '{"nonce":"%s","mode":"check","job":"%s","attempt":%s,"verdict":"%s","reasons":[],"next_baseline":{"outcomes":{"tests/test_a.py::test_x":"passed"},"collect_errors":{},"finished":true}}\n' "$FLEET_VERDICT_NONCE" "$FLEET_JOB" "$FLEET_ATTEMPT" "${FAKE_VERDICT:-pass}"
fi
`
	if err := os.WriteFile(filepath.Join(bin, "docker"), []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
}

// L6: a candidate that changes what the dependency build reads is a human step. The
// gate runs (an approval lands it with no second verification), a pass becomes
// needs_human with dependency_build_changed naming the files, a fail stays a fail
// with its retry, and an unchanged pair is untouched.
func TestDependencyChangeNeedsAHuman(t *testing.T) {
	fakeDocker(t)
	repo, shas := shrinkRepo(t) // no commit of it has dependency inputs
	ctx := context.Background()
	stub := t.TempDir()
	if err := os.WriteFile(filepath.Join(stub, "build-deps.sh"), []byte("#!/bin/sh\nmkdir -p \"$2\"\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	r := New(Config{VerifierDir: stub, Timeout: time.Minute, Tag: "fake"}, t.TempDir(), repo, slog.New(slog.NewTextHandler(io.Discard, nil)))
	v, err := r.Verify(ctx, Request{Job: "J1", Attempt: 1, Trunk: shas[1], Candidate: shas[2]})
	if err != nil || v.Verdict != queue.VerdictPass || len(v.Codes) != 0 {
		t.Fatalf("no dependency change: %+v %v", v, err)
	}
	// A candidate on top of shas[2] that adds a poetry.lock.
	if err := os.WriteFile(filepath.Join(repo.Dir, "poetry.lock"), []byte("[[package]]\nname = \"requests\"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	for _, a := range [][]string{{"add", "-A"}, {"commit", "-qm", "add a lock"}} {
		if _, err := repo.Run(ctx, a...); err != nil {
			t.Fatal(err)
		}
	}
	cand, err := repo.Run(ctx, "rev-parse", "HEAD")
	if err != nil {
		t.Fatal(err)
	}
	v, err = r.Verify(ctx, Request{Job: "J2", Attempt: 1, Trunk: shas[2], Candidate: cand})
	if err != nil || v.Verdict != queue.VerdictNeedsHuman || len(v.Codes) != 1 || v.Codes[0] != DependencyBuildChanged ||
		len(v.Failing) != 1 || v.Failing[0].ID != "poetry.lock" || !strings.Contains(v.Summary, "were not built or tested") {
		t.Fatalf("a dependency change: %+v %v", v, err)
	}
	if _, err := os.Stat(filepath.Join(r.pendingDir(), cand+".json")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("a result on other dependencies was kept as the next baseline: %v", err)
	}
	t.Setenv("FAKE_VERDICT", "fail")
	if v, err = r.Verify(ctx, Request{Job: "J2", Attempt: 2, Trunk: shas[2], Candidate: cand}); err != nil || v.Verdict != queue.VerdictFail || len(v.Codes) != 0 {
		t.Fatalf("a failing dependency change: %+v %v", v, err)
	}
	if !queue.MayBeFlaky(queue.Verdict{Verdict: queue.VerdictFail, Codes: []string{"pass_to_pass_failed"}}) ||
		queue.MayBeFlaky(queue.Verdict{Verdict: queue.VerdictFail, Codes: []string{"pass_to_pass_failed", DependencyBuildChanged}}) {
		t.Fatal("the retry rule does not read dependency_build_changed as static")
	}
}
