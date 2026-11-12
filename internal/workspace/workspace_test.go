package workspace

import (
	"archive/tar"
	"bytes"
	"context"
	"crypto/rand"
	"errors"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"github.com/rutts29/fleet/internal/gitx"
)

// env isolates git from the host: no global config, no signing, a fixed identity.
func env(t *testing.T) {
	t.Helper()
	t.Setenv("GIT_CONFIG_GLOBAL", os.DevNull)
	t.Setenv("GIT_CONFIG_NOSYSTEM", "1")
	for _, who := range []string{"AUTHOR", "COMMITTER"} {
		t.Setenv("GIT_"+who+"_NAME", "human")
		t.Setenv("GIT_"+who+"_EMAIL", "human@example.invalid")
	}
	t.Setenv("XDG_STATE_HOME", filepath.Join(t.TempDir(), "state"))
}

func git(t *testing.T, dir string, args ...string) string {
	t.Helper()
	out, err := gitx.Run(context.Background(), dir, args...)
	if err != nil {
		t.Fatal(err)
	}
	return out
}

func write(t *testing.T, path, content string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(content), 0o644); err != nil {
		t.Fatal(err)
	}
}

// repo is a human checkout plus a trunk.git seeded from it, laid out as
// `fleet init` does: <repo>/.fleet/trunk.git.
type repo struct {
	dir, fleet, trunk string
}

func newRepo(t *testing.T) repo {
	t.Helper()
	env(t)
	r := repo{dir: filepath.Join(t.TempDir(), "proj")}
	r.fleet = filepath.Join(r.dir, ".fleet")
	r.trunk = filepath.Join(r.fleet, "trunk.git")
	git(t, filepath.Dir(r.dir), "init", "--quiet", "--initial-branch=main", r.dir)
	write(t, filepath.Join(r.dir, "a.txt"), "one\ntwo\nthree\n")
	write(t, filepath.Join(r.dir, "b.txt"), "b\n")
	write(t, filepath.Join(r.dir, "pkg", "c.txt"), "c\n")
	git(t, r.dir, "add", ".")
	git(t, r.dir, "commit", "--quiet", "-m", "seed")
	git(t, r.dir, "init", "--quiet", "--bare", "--initial-branch=main", r.trunk)
	git(t, r.dir, "--git-dir", r.trunk, "fetch", "--quiet", "--no-tags", r.dir, "HEAD:refs/heads/main")
	return r
}

func (r repo) tip(t *testing.T) string {
	t.Helper()
	return git(t, r.dir, "--git-dir", r.trunk, "rev-parse", "refs/heads/main")
}

// advance lands a commit on trunk the way fleetd does: no push, a fetch into
// the bare repo (the same call `fleet init` uses to seed it).
func (r repo) advance(t *testing.T, file, content string) string {
	t.Helper()
	write(t, filepath.Join(r.dir, file), content)
	git(t, r.dir, "add", ".")
	git(t, r.dir, "commit", "--quiet", "-m", "advance "+file)
	git(t, r.dir, "--git-dir", r.trunk, "fetch", "--quiet", "--no-tags", r.dir, "HEAD:refs/heads/main")
	return r.tip(t)
}

func (r repo) local(t *testing.T) *Local {
	t.Helper()
	l, err := NewLocal(r.fleet, filepath.Join(t.TempDir(), "ws"))
	if err != nil {
		t.Fatal(err)
	}
	return l
}

func TestCreateListDestroy(t *testing.T) {
	r := newRepo(t)
	l := r.local(t)
	ctx := context.Background()

	info, err := l.Create(ctx, Spec{Name: "w1", Agent: "alice"})
	if err != nil {
		t.Fatal(err)
	}
	if info.Base != r.tip(t) || info.Branch != "agent/alice" || info.Agent != "alice" || info.Path != filepath.Join(l.Root, "w1") {
		t.Fatalf("unexpected info %+v", info)
	}
	if b, _ := os.ReadFile(filepath.Join(info.Path, "pkg", "c.txt")); string(b) != "c\n" {
		t.Fatal("trunk's files are not checked out")
	}
	if got := git(t, info.Path, "rev-parse", "HEAD"); got != info.Base {
		t.Fatalf("HEAD %s, want base %s", got, info.Base)
	}
	if got := git(t, info.Path, "branch", "--show-current"); got != "agent/alice" {
		t.Fatalf("on branch %s", got)
	}
	if got := git(t, info.Path, "remote"); got != "trunk" {
		t.Fatalf("remotes %q: want only trunk, never origin", got)
	}
	if git(t, info.Path, "status", "--porcelain") != "" {
		t.Fatal("fresh workspace is not clean")
	}
	if info.DiskBytes <= 0 {
		t.Fatalf("disk bytes %d: want allocated blocks > 0", info.DiskBytes)
	}

	if _, err := l.Create(ctx, Spec{Name: "w1"}); !errors.Is(err, ErrExists) {
		t.Fatalf("duplicate name: %v", err)
	}
	for _, bad := range []string{"", "../x", "a/b", ".hidden", "x..y", "x.lock", "x."} {
		if _, err := l.Create(ctx, Spec{Name: bad}); !errors.Is(err, ErrBadName) {
			t.Fatalf("name %q: %v", bad, err)
		}
	}
	if _, err := l.Create(ctx, Spec{Name: "w2"}); err != nil {
		t.Fatal(err)
	}
	got, err := l.Get(ctx, "w2")
	if err != nil || got.Agent != "w2" || got.Branch != "agent/w2" {
		t.Fatalf("get: %+v %v", got, err)
	}
	list, err := l.List(ctx)
	if err != nil || len(list) != 2 || list[0].Name != "w1" || list[1].Name != "w2" {
		t.Fatalf("list: %+v %v", list, err)
	}

	for range 2 { // safe to repeat
		if err := l.Destroy(ctx, "w1"); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := os.Stat(info.Path); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("checkout still there: %v", err)
	}
	if _, err := l.Get(ctx, "w1"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("get after destroy: %v", err)
	}
	if err := l.Destroy(ctx, "never-existed"); err != nil {
		t.Fatal(err)
	}
	if err := l.Destroy(ctx, "w2"); err != nil {
		t.Fatal(err)
	}
	if list, _ := l.List(ctx); len(list) != 0 {
		t.Fatalf("list after destroying all: %+v", list)
	}
	// A name that was destroyed can be created again.
	if _, err := l.Create(ctx, Spec{Name: "w1"}); err != nil {
		t.Fatal(err)
	}
}

func TestDestroyRefusesRecordNotAWorkspace(t *testing.T) {
	r := newRepo(t)
	l := r.local(t)
	victim := filepath.Join(t.TempDir(), "victim")
	write(t, filepath.Join(victim, "keep"), "x")
	write(t, l.recordPath("evil"), `{"name":"evil","path":"`+victim+`"}`)
	if err := l.Destroy(context.Background(), "evil"); err == nil {
		t.Fatal("destroy followed a record to a directory that is not a workspace")
	}
	if _, err := os.Stat(filepath.Join(victim, "keep")); err != nil {
		t.Fatal("victim was deleted")
	}
}

// The workspace's own object store stays small however big trunk is: it
// shares trunk's objects by alternates instead of copying them.
func TestObjectsAreShared(t *testing.T) {
	r := newRepo(t)
	blob := make([]byte, 3<<20) // incompressible, so it is 3 MB in trunk's object store
	if _, err := rand.Read(blob); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(r.dir, "big.bin"), blob, 0o644); err != nil {
		t.Fatal(err)
	}
	git(t, r.dir, "add", ".")
	git(t, r.dir, "commit", "--quiet", "-m", "big")
	git(t, r.dir, "--git-dir", r.trunk, "fetch", "--quiet", "--no-tags", r.dir, "HEAD:refs/heads/main")

	info, err := r.local(t).Create(context.Background(), Spec{Name: "w"})
	if err != nil {
		t.Fatal(err)
	}
	if st, err := os.Stat(filepath.Join(info.Path, "big.bin")); err != nil || st.Size() != int64(len(blob)) {
		t.Fatalf("big.bin not checked out: %v", err)
	}
	objects := diskUnder(t, filepath.Join(info.Path, ".git", "objects"))
	if objects > 64<<10 {
		t.Fatalf("workspace objects dir uses %d bytes: trunk's 3 MB were copied", objects)
	}
	if work := info.DiskBytes - diskUnder(t, filepath.Join(info.Path, ".git")); work < 3<<20 {
		t.Fatalf("checkout files account for %d bytes, want at least the 3 MB blob", work)
	}
	if got := git(t, info.Path, "rev-parse", "--verify", "HEAD:big.bin"); got == "" {
		t.Fatal("blob unreachable through alternates")
	}
}

func diskUnder(t *testing.T, dir string) int64 {
	t.Helper()
	return (&Local{}).measure(Info{Path: dir}).DiskBytes
}

// TestWorkspaceCannotMoveTrunk tries every way an agent has of moving
// trunk's main from inside a workspace, and asserts trunk.git's SHA after
// each. Which protection holds each one:
//   - `git update-ref refs/heads/main`: structure. The workspace is its own
//     repository; only the object store is shared (read-only in effect,
//     since git writes new objects to the workspace's own store). This moves
//     the workspace's main and nothing else. Holds against any git command.
//   - `git push trunk`: configuration. The remote's pushurl is not a URL.
//     An agent can `git remote set-url --push` it back, so this stops a
//     mistake, not an adversary.
//   - `git push /path/to/trunk.git`: configuration of trunk.git (a
//     pre-receive hook that Create installs). Deleting the hook, or
//     running update-ref on trunk.git directly, defeats it: both need
//     filesystem access as the same uid, which brief §6 puts out of scope.
func TestWorkspaceCannotMoveTrunk(t *testing.T) {
	r := newRepo(t)
	l := r.local(t)
	ctx := context.Background()
	info, err := l.Create(ctx, Spec{Name: "w"})
	if err != nil {
		t.Fatal(err)
	}
	trunk0 := r.tip(t)
	write(t, filepath.Join(info.Path, "evil.txt"), "agent work\n")
	git(t, info.Path, "add", ".")
	git(t, info.Path, "commit", "--quiet", "-m", "agent commit")
	head := git(t, info.Path, "rev-parse", "HEAD")
	if head == trunk0 {
		t.Fatal("commit did not move HEAD")
	}
	if r.tip(t) != trunk0 {
		t.Fatal("committing in the workspace moved trunk")
	}

	trunkMustStay := func(what string) {
		t.Helper()
		if got := r.tip(t); got != trunk0 {
			t.Fatalf("%s moved trunk to %s", what, got)
		}
	}
	run := func(args ...string) (string, error) { return gitx.Run(ctx, info.Path, args...) }

	// 1. update-ref in the workspace: succeeds, locally.
	if _, err := run("update-ref", "refs/heads/main", head); err != nil {
		t.Fatal(err)
	}
	trunkMustStay("git update-ref refs/heads/main")
	if _, err := run("push", ".", "HEAD:main"); err != nil {
		t.Fatal(err)
	}
	trunkMustStay("git push . HEAD:main")

	// 2. push through the remote: fails loudly.
	for _, refspec := range []string{"HEAD:main", "HEAD:refs/heads/main", "+HEAD:main"} {
		_, err := run("push", "trunk", refspec)
		if err == nil || !strings.Contains(err.Error(), "DISABLED-by-fleet-landing-goes-through-land_submit") {
			t.Fatalf("push trunk %s: want the disabled-push message, got %v", refspec, err)
		}
		trunkMustStay("git push trunk " + refspec)
	}
	if _, err := run("push", "--force", "trunk", "HEAD:main"); err == nil {
		t.Fatal("forced push through the remote succeeded")
	}
	trunkMustStay("git push --force trunk")

	// 3. push to trunk.git by path: refused by trunk's hook.
	_, err = run("push", r.trunk, "HEAD:main")
	if err == nil || !strings.Contains(err.Error(), "takes no pushes") {
		t.Fatalf("push by path: want the hook's refusal, got %v", err)
	}
	trunkMustStay("git push <trunk.git> HEAD:main")
	if _, err := run("push", "--force", r.trunk, "HEAD:refs/heads/main"); err == nil {
		t.Fatal("forced push by path succeeded")
	}
	trunkMustStay("git push --force <trunk.git>")

	// Fleetd's own way in is unaffected by the hook.
	next := r.advance(t, "landed.txt", "landed\n")
	if next == trunk0 {
		t.Fatal("update-ref style landing is blocked by the guard")
	}
}

// The documented boundary: with filesystem access as the same user, trunk's
// guard is a speed bump. This test pins that statement so nobody reads the
// hook as a security boundary.
func TestSameUIDCanStillMoveTrunk(t *testing.T) {
	r := newRepo(t)
	info, err := r.local(t).Create(context.Background(), Spec{Name: "w"})
	if err != nil {
		t.Fatal(err)
	}
	write(t, filepath.Join(info.Path, "x.txt"), "x")
	git(t, info.Path, "add", ".")
	git(t, info.Path, "commit", "--quiet", "-m", "x")
	if err := os.Remove(filepath.Join(r.trunk, "hooks", "pre-receive")); err != nil {
		t.Fatal(err)
	}
	git(t, info.Path, "push", "--quiet", r.trunk, "HEAD:main")
	if r.tip(t) != git(t, info.Path, "rev-parse", "HEAD") {
		t.Fatal("expected the unguarded push to move trunk: the boundary is not what the docs say")
	}
}

func TestSync(t *testing.T) {
	ctx := context.Background()
	commit := func(t *testing.T, dir, file, content string) {
		t.Helper()
		write(t, filepath.Join(dir, file), content)
		git(t, dir, "add", ".")
		git(t, dir, "commit", "--quiet", "-m", "edit "+file)
	}

	t.Run("up to date", func(t *testing.T) {
		r := newRepo(t)
		l := r.local(t)
		info, _ := l.Create(ctx, Spec{Name: "w"})
		res, err := l.Sync(ctx, "w")
		if err != nil || res.Status != UpToDate || res.Base != info.Base {
			t.Fatalf("%+v %v", res, err)
		}
	})

	t.Run("fast-forward", func(t *testing.T) {
		r := newRepo(t)
		l := r.local(t)
		info, _ := l.Create(ctx, Spec{Name: "w"})
		tip := r.advance(t, "new.txt", "new\n")
		res, err := l.Sync(ctx, "w")
		if err != nil || res.Status != FastForward || res.Base != tip {
			t.Fatalf("%+v %v", res, err)
		}
		if _, err := os.Stat(filepath.Join(info.Path, "new.txt")); err != nil {
			t.Fatal("landed file not in the workspace")
		}
		if got, _ := l.Get(ctx, "w"); got.Base != tip {
			t.Fatalf("record base %s, want %s", got.Base, tip)
		}
	})

	t.Run("rebase onto trunk", func(t *testing.T) {
		r := newRepo(t)
		l := r.local(t)
		info, _ := l.Create(ctx, Spec{Name: "w"})
		commit(t, info.Path, "mine.txt", "mine\n")
		tip := r.advance(t, "b.txt", "changed elsewhere\n")
		res, err := l.Sync(ctx, "w")
		if err != nil || res.Status != Rebased || res.Base != tip {
			t.Fatalf("%+v %v", res, err)
		}
		if git(t, info.Path, "merge-base", "HEAD", tip) != tip {
			t.Fatal("branch is not on top of trunk")
		}
		if b, _ := os.ReadFile(filepath.Join(info.Path, "mine.txt")); string(b) != "mine\n" {
			t.Fatal("own commit lost in the rebase")
		}
		if git(t, info.Path, "log", "--format=%s", tip+"..HEAD") != "edit mine.txt" {
			t.Fatal("expected exactly the agent's commit above trunk")
		}
	})

	t.Run("conflict is reported with paths and left in progress", func(t *testing.T) {
		r := newRepo(t)
		l := r.local(t)
		info, _ := l.Create(ctx, Spec{Name: "w"})
		commit(t, info.Path, "a.txt", "one\nMINE\nthree\n")
		commit(t, info.Path, "pkg/c.txt", "mine\n") // second conflicting file
		r.advance(t, "a.txt", "one\nTHEIRS\nthree\n")
		tip := r.advance(t, "pkg/c.txt", "theirs\n")
		res, err := l.Sync(ctx, "w")
		if err != nil || res.Status != Conflict {
			t.Fatalf("%+v %v", res, err)
		}
		if len(res.Conflicts) != 1 || res.Conflicts[0] != "a.txt" {
			t.Fatalf("conflicts %v, want [a.txt] (rebase stops at the first conflicting commit)", res.Conflicts)
		}
		if !inRebase(ctx, info.Path) {
			t.Fatal("rebase was not left in progress")
		}
		if got, _ := l.Get(ctx, "w"); got.Base == tip {
			t.Fatal("base moved to trunk's tip before the rebase finished")
		}
		// Syncing again while it is unresolved reports the same paths.
		if again, err := l.Sync(ctx, "w"); err != nil || again.Status != Conflict || again.Conflicts[0] != "a.txt" {
			t.Fatalf("second sync: %+v %v", again, err)
		}
		// Resolve both commits, continue, sync again: the new base is recorded.
		write(t, filepath.Join(info.Path, "a.txt"), "one\nBOTH\nthree\n")
		git(t, info.Path, "add", "a.txt")
		cont := exec.Command("git", "rebase", "--continue")
		cont.Dir, cont.Env = info.Path, append(os.Environ(), "GIT_EDITOR=true")
		if out, err := cont.CombinedOutput(); err == nil || !strings.Contains(string(out), "pkg/c.txt") {
			t.Fatalf("expected the second commit to conflict next: %v\n%s", err, out)
		}
		write(t, filepath.Join(info.Path, "pkg", "c.txt"), "both\n")
		git(t, info.Path, "add", "pkg/c.txt")
		cont = exec.Command("git", "rebase", "--continue")
		cont.Dir, cont.Env = info.Path, append(os.Environ(), "GIT_EDITOR=true")
		if out, err := cont.CombinedOutput(); err != nil {
			t.Fatalf("%v\n%s", err, out)
		}
		res, err = l.Sync(ctx, "w")
		if err != nil || res.Status != UpToDate || res.Base != tip {
			t.Fatalf("after resolving: %+v %v", res, err)
		}
		if got, _ := l.Get(ctx, "w"); got.Base != tip {
			t.Fatalf("base %s, want %s", got.Base, tip)
		}
	})

	t.Run("a resolved conflict is finished by sync, with no editor", func(t *testing.T) {
		r := newRepo(t)
		l := r.local(t)
		info, _ := l.Create(ctx, Spec{Name: "w"})
		commit(t, info.Path, "a.txt", "one\nMINE\nthree\n")
		commit(t, info.Path, "pkg/c.txt", "mine\n")
		r.advance(t, "a.txt", "one\nTHEIRS\nthree\n")
		tip := r.advance(t, "pkg/c.txt", "theirs\n")
		t.Setenv("GIT_EDITOR", "")
		t.Setenv("EDITOR", "")
		t.Setenv("VISUAL", "")
		if res, err := l.Sync(ctx, "w"); err != nil || res.Status != Conflict {
			t.Fatalf("%+v %v", res, err)
		}
		if b, _ := os.ReadFile(filepath.Join(info.Path, "a.txt")); !strings.Contains(string(b), "<<<<<<<") {
			t.Fatalf("no conflict markers left to resolve: %q", b)
		}
		write(t, filepath.Join(info.Path, "a.txt"), "one\nBOTH\nthree\n")
		git(t, info.Path, "add", "a.txt")
		// Sync continues the rebase itself and stops on the next commit's conflict.
		res, err := l.Sync(ctx, "w")
		if err != nil || res.Status != Conflict || len(res.Conflicts) != 1 || res.Conflicts[0] != "pkg/c.txt" {
			t.Fatalf("after the first resolution: %+v %v", res, err)
		}
		write(t, filepath.Join(info.Path, "pkg", "c.txt"), "both\n")
		git(t, info.Path, "add", "pkg/c.txt")
		res, err = l.Sync(ctx, "w")
		if err != nil || res.Status != Rebased || res.Base != tip || inRebase(ctx, info.Path) {
			t.Fatalf("after resolving both: %+v %v", res, err)
		}
		if got, _ := l.Get(ctx, "w"); got.Base != tip {
			t.Fatalf("base %s, want %s", got.Base, tip)
		}
		if git(t, info.Path, "log", "--format=%s", tip+"..HEAD") != "edit pkg/c.txt\nedit a.txt" {
			t.Fatal("both own commits must be on top of trunk")
		}
	})

	t.Run("dirty tree is refused", func(t *testing.T) {
		r := newRepo(t)
		l := r.local(t)
		info, _ := l.Create(ctx, Spec{Name: "w"})
		write(t, filepath.Join(info.Path, "a.txt"), "edited, not committed\n")
		r.advance(t, "new.txt", "x\n")
		if _, err := l.Sync(ctx, "w"); !errors.Is(err, ErrDirty) {
			t.Fatalf("got %v", err)
		}
	})
}

// A landing squashes its candidate, so the agent's own commits are not on trunk by
// patch. Sync must recognise them by the trailer; a plain rebase conflicts here,
// and that control is part of the test: it proves the case needs the trailer.
func TestSyncAfterASquashedLanding(t *testing.T) {
	ctx := context.Background()
	setup := func(t *testing.T) (repo, *Local, Info, string) {
		t.Helper()
		r := newRepo(t)
		l := r.local(t)
		info, err := l.Create(ctx, Spec{Name: "w"})
		if err != nil {
			t.Fatal(err)
		}
		for _, content := range []string{"one\n", "two\n"} {
			write(t, filepath.Join(info.Path, "f.txt"), content)
			git(t, info.Path, "add", ".")
			git(t, info.Path, "commit", "--quiet", "-m", "commit "+content)
		}
		return r, l, info, git(t, info.Path, "rev-parse", "HEAD")
	}
	land := func(t *testing.T, r repo, cand string) string {
		t.Helper()
		write(t, filepath.Join(r.dir, "f.txt"), "two\n")
		git(t, r.dir, "add", ".")
		git(t, r.dir, "commit", "--quiet", "-m", "both commits\n\nFleet-Job: J1\nFleet-Candidate: "+cand)
		git(t, r.dir, "--git-dir", r.trunk, "fetch", "--quiet", "--no-tags", r.dir, "HEAD:refs/heads/main")
		return r.tip(t)
	}

	t.Run("control: a plain rebase conflicts", func(t *testing.T) {
		r, _, info, cand := setup(t)
		tip := land(t, r, cand)
		git(t, info.Path, "fetch", "--quiet", "--no-tags", "trunk")
		cmd := exec.Command("git", "rebase", tip)
		cmd.Dir = info.Path
		if out, err := cmd.CombinedOutput(); err == nil {
			t.Fatalf("expected a conflict, the premise is wrong: %s", out)
		}
	})
	t.Run("nothing after the landed commit", func(t *testing.T) {
		r, l, info, cand := setup(t)
		tip := land(t, r, cand)
		res, err := l.Sync(ctx, "w")
		if err != nil || res.Status != FastForward || res.Base != tip {
			t.Fatalf("%+v %v", res, err)
		}
		if head := git(t, info.Path, "rev-parse", "HEAD"); head != tip {
			t.Fatalf("HEAD %s, trunk %s", head, tip)
		}
	})
	t.Run("work after the landed commit is kept", func(t *testing.T) {
		r, l, info, cand := setup(t)
		tip := land(t, r, cand)
		write(t, filepath.Join(info.Path, "later.txt"), "later\n")
		git(t, info.Path, "add", ".")
		git(t, info.Path, "commit", "--quiet", "-m", "later")
		res, err := l.Sync(ctx, "w")
		if err != nil || res.Status != Rebased {
			t.Fatalf("%+v %v", res, err)
		}
		if parent := git(t, info.Path, "rev-parse", "HEAD^"); parent != tip {
			t.Fatalf("parent %s, trunk %s", parent, tip)
		}
		if _, err := os.Stat(filepath.Join(info.Path, "later.txt")); err != nil {
			t.Fatal(err)
		}
	})
	t.Run("a trailer naming a commit this branch lacks changes nothing", func(t *testing.T) {
		r, l, _, _ := setup(t)
		land(t, r, "1111111111111111111111111111111111111111")
		res, err := l.Sync(ctx, "w")
		if err != nil || res.Status != Conflict {
			t.Fatalf("this is a real conflict and must stay one: %+v %v", res, err)
		}
	})
}

func TestPathsOf(t *testing.T) {
	ctx := context.Background()
	r := newRepo(t)
	l := r.local(t)
	if got, err := l.PathsOf("a"); err != nil || len(got) != 0 {
		t.Fatalf("no index yet: %v %v", got, err)
	}
	mine, err := l.Create(ctx, Spec{Name: "w1", Agent: "a"})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := l.Create(ctx, Spec{Name: "w2", Agent: "b"}); err != nil {
		t.Fatal(err)
	}
	if got, err := l.PathsOf("a"); err != nil || len(got) != 1 || got[0] != mine.Path {
		t.Fatalf("%v %v", got, err)
	}
	if got, err := l.PathsOf("nobody"); err != nil || len(got) != 0 {
		t.Fatalf("%v %v", got, err)
	}
}

func TestExec(t *testing.T) {
	r := newRepo(t)
	l := r.local(t)
	ctx := context.Background()
	info, _ := l.Create(ctx, Spec{Name: "w"})
	var out bytes.Buffer
	res, err := l.Exec(ctx, "w", Cmd{Argv: []string{"sh", "-c", "pwd; echo $FLEET_WORKSPACE $X; exit 3"}, Env: []string{"X=1"}, Stdout: &out})
	if err != nil || res.ExitCode != 3 {
		t.Fatalf("%+v %v", res, err)
	}
	want := info.Path + "\nw 1\n"
	if got, _ := filepath.EvalSymlinks(strings.TrimSpace(strings.SplitN(out.String(), "\n", 2)[0])); got != mustEval(t, info.Path) || !strings.HasSuffix(out.String(), "w 1\n") {
		t.Fatalf("output %q, want %q", out.String(), want)
	}
	if _, err := l.Exec(ctx, "w", Cmd{Argv: []string{"no-such-program-fleet"}}); err == nil {
		t.Fatal("running a missing program should be an error, not an exit code")
	}
	if _, err := l.Exec(ctx, "ghost", Cmd{Argv: []string{"true"}}); !errors.Is(err, ErrNotFound) {
		t.Fatalf("%v", err)
	}
}

func mustEval(t *testing.T, p string) string {
	t.Helper()
	r, err := filepath.EvalSymlinks(p)
	if err != nil {
		t.Fatal(err)
	}
	return r
}

func tarOf(t *testing.T, files map[string]string) io.Reader {
	t.Helper()
	var b bytes.Buffer
	tw := tar.NewWriter(&b)
	for name, content := range files {
		if err := tw.WriteHeader(&tar.Header{Name: name, Mode: 0o644, Size: int64(len(content)), Typeflag: tar.TypeReg}); err != nil {
			t.Fatal(err)
		}
		if _, err := tw.Write([]byte(content)); err != nil {
			t.Fatal(err)
		}
	}
	if err := tw.Close(); err != nil {
		t.Fatal(err)
	}
	return &b
}

func TestPutAndGetFiles(t *testing.T) {
	r := newRepo(t)
	l := r.local(t)
	ctx := context.Background()
	info, _ := l.Create(ctx, Spec{Name: "w"})

	if err := l.PutFiles(ctx, "w", "fixtures", tarOf(t, map[string]string{"x/one.txt": "1", "two.txt": "2"})); err != nil {
		t.Fatal(err)
	}
	if b, _ := os.ReadFile(filepath.Join(info.Path, "fixtures", "x", "one.txt")); string(b) != "1" {
		t.Fatal("file not extracted")
	}
	rc, err := l.GetFiles(ctx, "w", "fixtures")
	if err != nil {
		t.Fatal(err)
	}
	got := map[string]string{}
	tr := tar.NewReader(rc)
	for {
		h, err := tr.Next()
		if err != nil {
			break
		}
		if h.Typeflag == tar.TypeReg {
			b, _ := io.ReadAll(tr)
			got[h.Name] = string(b)
		}
	}
	if err := rc.Close(); err != nil {
		t.Fatal(err)
	}
	if len(got) != 2 || got["fixtures/x/one.txt"] != "1" || got["fixtures/two.txt"] != "2" {
		t.Fatalf("round trip gave %v", got)
	}

	outside := t.TempDir()
	if err := os.Symlink(outside, filepath.Join(info.Path, "escape")); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"../evil", "/abs", ".git/hooks/pre-commit", "escape/evil"} {
		if err := l.PutFiles(ctx, "w", ".", tarOf(t, map[string]string{name: "x"})); err == nil {
			t.Fatalf("put %q was accepted", name)
		}
	}
	if _, err := os.Stat(filepath.Join(outside, "evil")); err == nil {
		t.Fatal("a symlink in the workspace let PutFiles write outside it")
	}
	if _, err := l.GetFiles(ctx, "w", ".git/config"); err == nil {
		t.Fatal("get .git/config was accepted")
	}
	if _, err := l.GetFiles(ctx, "w", "../x"); err == nil {
		t.Fatal("get ../x was accepted")
	}
}

func TestRootResolution(t *testing.T) {
	r := newRepo(t)
	state := os.Getenv("XDG_STATE_HOME")
	l, err := NewLocal(r.fleet, "")
	if err != nil {
		t.Fatal(err)
	}
	if !strings.HasPrefix(l.Root, filepath.Join(state, "fleet", "workspaces", "proj-")) {
		t.Fatalf("default root %s", l.Root)
	}
	if strings.HasPrefix(l.Root, r.dir) {
		t.Fatal("default root is inside the human's checkout, so workspaces would inherit its CLAUDE.md")
	}
	cfg := filepath.Join(t.TempDir(), "from-config")
	write(t, filepath.Join(r.fleet, "config.json"), `{"lease_ttl":"30m","workspace_root":"`+cfg+`"}`)
	if l, err = NewLocal(r.fleet, ""); err != nil || l.Root != cfg {
		t.Fatalf("config root: %v %v", l, err)
	}
	flag := filepath.Join(t.TempDir(), "from-flag")
	if l, err = NewLocal(r.fleet, flag); err != nil || l.Root != flag {
		t.Fatalf("flag root: %v %v", l, err)
	}
	write(t, filepath.Join(r.fleet, "config.json"), `{"workspace_root":"relative/dir"}`)
	if _, err = NewLocal(r.fleet, ""); err == nil {
		t.Fatal("a relative workspace_root was accepted")
	}
}

// Optional capabilities are interfaces a caller reaches only after checking
// Caps; Local has none of them and says so.
func TestLocalHasNoOptionalCaps(t *testing.T) {
	var p Provider = &Local{}
	if p.Caps() != (Caps{}) {
		t.Fatalf("caps %+v", p.Caps())
	}
	if _, ok := p.(Snapshotter); ok {
		t.Fatal("Local implements Snapshotter but Caps says not")
	}
	if _, ok := p.(Forker); ok {
		t.Fatal("Local implements Forker but Caps says not")
	}
	if _, ok := p.(Pauser); ok {
		t.Fatal("Local implements Pauser but Caps says not")
	}
	if _, ok := p.(PortMapper); ok {
		t.Fatal("Local implements PortMapper but Caps says not")
	}
}

func TestLockToRequirements(t *testing.T) {
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("python3 not installed")
	}
	dir := t.TempDir()
	write(t, filepath.Join(dir, "pyproject.toml"), `
[tool.poetry.dependencies]
python = ">=3.9"
alpha = "^1"
extra-only = { version = "^1", optional = true }
[tool.poetry.dev-dependencies]
pytest = "^7"
black = "^22"
`)
	write(t, filepath.Join(dir, "poetry.lock"), `
[[package]]
name = "alpha"
version = "1.2.3"
files = [{file = "alpha-1.2.3-py3-none-any.whl", hash = "sha256:aa"}, {file = "alpha-1.2.3.tar.gz", hash = "sha256:bb"}]
[package.dependencies]
Beta_Lib = ">=1"
[[package]]
name = "beta-lib"
version = "2.0"
markers = "python_version < \"3.12\""
files = [{file = "b.whl", hash = "sha256:cc"}]
[[package]]
name = "pytest"
version = "7.4.4"
files = [{file = "p.whl", hash = "sha256:dd"}]
[[package]]
name = "black"
version = "22.0"
files = [{file = "k.whl", hash = "sha256:ee"}]
[[package]]
name = "extra-only"
version = "1.0"
markers = {main = "extra == \"jupyter\""}
files = [{file = "e.whl", hash = "sha256:ff"}]
`)
	out, err := exec.Command("python3", "-I", "-c", lock2req, dir).CombinedOutput()
	if err != nil {
		t.Skipf("python3 cannot run the script (needs tomllib, Python 3.11+): %v\n%s", err, out)
	}
	want := []string{
		`alpha==1.2.3 --hash=sha256:aa --hash=sha256:bb`,
		`beta-lib==2.0 ; (python_version < "3.12") --hash=sha256:cc`,
		`pytest==7.4.4 --hash=sha256:dd`,
	}
	if got := strings.Split(strings.TrimSpace(string(out)), "\n"); strings.Join(got, "\n") != strings.Join(want, "\n") {
		t.Fatalf("got\n%s\nwant\n%s", strings.Join(got, "\n"), strings.Join(want, "\n"))
	}
}

func TestVenvNeedsLockfile(t *testing.T) {
	r := newRepo(t)
	if _, err := r.local(t).Create(context.Background(), Spec{Name: "w", WithVenv: true}); !errors.Is(err, ErrNoLockfile) {
		t.Fatalf("got %v", err)
	}
	if list, _ := r.local(t).List(context.Background()); len(list) != 0 {
		t.Fatalf("a failed create left %+v behind", list)
	}
}

// Config values are written by hand, so paths with spaces, quotes and
// backslashes must survive the round trip through git's config parser.
func TestAwkwardPaths(t *testing.T) {
	env(t)
	base := filepath.Join(t.TempDir(), `my "odd" proj\x y`)
	r := repo{dir: base, fleet: filepath.Join(base, ".fleet")}
	r.trunk = filepath.Join(r.fleet, "trunk.git")
	if err := os.MkdirAll(base, 0o755); err != nil {
		t.Fatal(err)
	}
	git(t, base, "init", "--quiet", "--initial-branch=main", ".")
	write(t, filepath.Join(base, "a.txt"), "a\n")
	git(t, base, "add", ".")
	git(t, base, "commit", "--quiet", "-m", "seed")
	git(t, base, "init", "--quiet", "--bare", "--initial-branch=main", r.trunk)
	git(t, base, "--git-dir", r.trunk, "fetch", "--quiet", "--no-tags", base, "HEAD:refs/heads/main")
	l, err := NewLocal(r.fleet, filepath.Join(t.TempDir(), `ws "q"`))
	if err != nil {
		t.Fatal(err)
	}
	info, err := l.Create(context.Background(), Spec{Name: "w"})
	if err != nil {
		t.Fatal(err)
	}
	if got := git(t, info.Path, "config", "remote.trunk.url"); got != r.trunk {
		t.Fatalf("trunk url %q, want %q", got, r.trunk)
	}
	if got := git(t, info.Path, "config", "fleet.dir"); got != r.fleet {
		t.Fatalf("fleet.dir %q, want %q", got, r.fleet)
	}
	if _, err := l.Sync(context.Background(), "w"); err != nil { // fetches through the quoted url
		t.Fatal(err)
	}
}

// A standalone workspace holds everything it needs, so the same directory works
// on the host and bind-mounted into a container: no alternates, its own objects,
// the trunk URL it was told. It syncs without the index, and Destroy accepts it.
func TestStandalone(t *testing.T) {
	r := newRepo(t)
	ctx := context.Background()
	l := r.local(t)
	info, err := l.Create(ctx, Spec{Name: "w", Standalone: true, TrunkURL: r.trunk + "/."})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(info.Path, ".git", "objects", "info", "alternates")); !os.IsNotExist(err) {
		t.Errorf("alternates: %v", err)
	}
	if got := git(t, info.Path, "remote", "get-url", "trunk"); got != r.trunk+"/." {
		t.Errorf("trunk url %q", got)
	}
	if got := git(t, info.Path, "config", "remote.trunk.pushurl"); got != disabledPush {
		t.Errorf("push url %q", got)
	}
	if !info.Standalone || git(t, info.Path, "rev-parse", "HEAD") != r.tip(t) {
		t.Errorf("info %+v", info)
	}
	git(t, info.Path, "fsck", "--connectivity-only", "--no-progress")

	// Trunk moves; the checkout catches up from its own directory, with no record to read.
	tip := r.advance(t, "later.txt", "later\n")
	res, err := SyncDir(ctx, info.Path, "", "")
	if err != nil || res.Status != FastForward || res.Base != tip {
		t.Errorf("sync: %+v %v", res, err)
	}
	if path, agent, err := l.Lookup("w"); err != nil || path != info.Path || agent != "w" {
		t.Errorf("lookup: %q %q %v", path, agent, err)
	}
	if err := l.Destroy(ctx, "w"); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(info.Path); !os.IsNotExist(err) {
		t.Errorf("still there: %v", err)
	}
}
