package workspace

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"
)

// These run against real fuse-overlayfs mounts: faking the mount would prove
// nothing about stat data, copy-up or a dead helper.
func overlayFixture(t *testing.T) (*Overlay, string) {
	t.Helper()
	for _, bin := range []string{"fuse-overlayfs", "fusermount3", "git"} {
		if _, err := exec.LookPath(bin); err != nil {
			t.Skipf("needs %s", bin)
		}
	}
	dir := t.TempDir()
	t.Setenv("GIT_CONFIG_GLOBAL", "/dev/null")
	t.Setenv("GIT_CONFIG_NOSYSTEM", "1")
	t.Setenv("GIT_AUTHOR_NAME", "t")
	t.Setenv("GIT_AUTHOR_EMAIL", "t@example.invalid")
	t.Setenv("GIT_COMMITTER_NAME", "t")
	t.Setenv("GIT_COMMITTER_EMAIL", "t@example.invalid")
	seed := filepath.Join(dir, "seed")
	gitOK(t, dir, "init", "-q", "--initial-branch=main", seed)
	writeFile(t, filepath.Join(seed, "a.txt"), "one\n", 0o644)
	writeFile(t, filepath.Join(seed, "d", "b.txt"), "two\n", 0o644)
	writeFile(t, filepath.Join(seed, "d", "run.sh"), "#!/bin/sh\n", 0o755)
	if err := os.Symlink("a.txt", filepath.Join(seed, "link")); err != nil {
		t.Fatal(err)
	}
	gitOK(t, seed, "add", "-A")
	gitOK(t, seed, "commit", "-qm", "seed")
	fleet := filepath.Join(dir, ".fleet")
	gitOK(t, dir, "clone", "-q", "--bare", seed, filepath.Join(fleet, "trunk.git"))
	o, err := NewOverlay(fleet, filepath.Join(dir, "root"), FuseOverlayfs{})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		ctx := context.Background()
		ms, _ := mountsUnder(filepath.Join(o.Root, "mnt"))
		for _, m := range ms {
			_ = o.Mech.Unmount(ctx, m)
		}
		_ = removeTree(o.Root)
	})
	return o, filepath.Join(fleet, "trunk.git")
}

func gitOK(t *testing.T, dir string, args ...string) string {
	t.Helper()
	cmd := exec.Command("git", args...)
	cmd.Dir = dir
	out, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatalf("git %v: %v\n%s", args, err, out)
	}
	return strings.TrimSpace(string(out))
}

func writeFile(t *testing.T, p, content string, mode os.FileMode) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(p, []byte(content), mode); err != nil {
		t.Fatal(err)
	}
}

// advanceTrunk lands a commit the way fleetd does in effect: objects in, ref moved.
func advanceTrunk(t *testing.T, trunk, file, content string) string {
	t.Helper()
	admin := t.TempDir()
	gitOK(t, admin, "clone", "-q", trunk, "c")
	c := filepath.Join(admin, "c")
	writeFile(t, filepath.Join(c, file), content, 0o644)
	gitOK(t, c, "add", "-A")
	gitOK(t, c, "commit", "-qm", "advance")
	gitOK(t, trunk, "fetch", "-q", "--no-tags", c, "HEAD:refs/heads/main")
	return gitOK(t, trunk, "rev-parse", "refs/heads/main")
}

func mustCreate(t *testing.T, o *Overlay, name string) Info {
	t.Helper()
	info, err := o.Create(context.Background(), Spec{Name: name})
	if err != nil {
		t.Fatalf("create %s: %v", name, err)
	}
	return info
}

func assertNoMounts(t *testing.T, o *Overlay) {
	t.Helper()
	ms, err := mountsUnder(o.Root)
	if err != nil {
		t.Fatal(err)
	}
	if len(ms) != 0 {
		t.Fatalf("still mounted: %v", ms)
	}
}

func TestOverlayFreshWorkspaceIsCleanWithNoStatDirtyEntries(t *testing.T) {
	o, trunk := overlayFixture(t)
	info := mustCreate(t, o, "w1")
	tip := gitOK(t, trunk, "rev-parse", "refs/heads/main")
	if info.Base != tip || info.Branch != "agent/w1" || info.Path != o.mergedDir("w1") {
		t.Fatalf("info = %+v", info)
	}
	if got := gitOK(t, info.Path, "status", "--porcelain"); got != "" {
		t.Fatalf("status not clean: %q", got)
	}
	// diff-files does not refresh: a stat mismatch would show here, and in real
	// use would mean re-hashing every file through the mount.
	if got := gitOK(t, info.Path, "diff-files", "--name-only"); got != "" {
		t.Fatalf("stat-dirty entries: %q", got)
	}
	if got := gitOK(t, info.Path, "rev-parse", "HEAD"); got != tip {
		t.Fatalf("HEAD = %s, want %s", got, tip)
	}
	if got := gitOK(t, info.Path, "rev-list", "--count", "HEAD"); got != "1" {
		t.Fatalf("history: %s", got)
	}
	if fi, err := os.Stat(filepath.Join(info.Path, "d", "run.sh")); err != nil || fi.Mode().Perm()&0o700 != 0o700 {
		t.Fatalf("run.sh mode through the merged view: %v %v", fi, err)
	}
	if fi, err := os.Stat(filepath.Join(info.Path, "a.txt")); err != nil || fi.Mode().Perm()&0o700 != 0o600 {
		t.Fatalf("a.txt mode through the merged view: %v %v", fi, err)
	}
	if got, err := os.Readlink(filepath.Join(info.Path, "link")); err != nil || got != "a.txt" {
		t.Fatalf("symlink: %q %v", got, err)
	}
	// Surface review F3a: the index is the workspace's own file, not the base's inode,
	// so an agent writing its index in place changes no other workspace.
	w2 := mustCreate(t, o, "w2")
	var inodes []uint64
	for _, p := range []string{o.baseIndex(tip), filepath.Join(o.layerDir("w1"), "git", "index"), filepath.Join(o.layerDir("w2"), "git", "index")} {
		fi, err := os.Stat(p)
		if err != nil {
			t.Fatal(err)
		}
		inodes = append(inodes, fi.Sys().(*syscall.Stat_t).Ino)
	}
	if inodes[0] == inodes[1] || inodes[0] == inodes[2] || inodes[1] == inodes[2] {
		t.Fatalf("an index shares an inode: base, w1, w2 = %v", inodes)
	}
	idx := filepath.Join(o.layerDir("w1"), "git", "index")
	if err := os.WriteFile(idx, []byte("not an index"), 0o644); err != nil {
		t.Fatal(err)
	}
	if got := gitOK(t, w2.Path, "status", "--porcelain"); got != "" {
		t.Fatalf("w1 overwrote its index in place and w2 changed: %q", got)
	}
}

func TestOverlayBaseIsSealedAndWritesStayInOneWorkspace(t *testing.T) {
	o, trunk := overlayFixture(t)
	w1, w2 := mustCreate(t, o, "w1"), mustCreate(t, o, "w2")
	tip := gitOK(t, trunk, "rev-parse", "refs/heads/main")
	base := o.baseDir(tip)
	if err := os.WriteFile(filepath.Join(base, "a.txt"), []byte("no"), 0o644); !errors.Is(err, os.ErrPermission) {
		t.Fatalf("write to sealed base: %v", err)
	}
	if err := os.WriteFile(filepath.Join(base, "new"), []byte("no"), 0o644); !errors.Is(err, os.ErrPermission) {
		t.Fatalf("create in sealed base: %v", err)
	}
	writeFile(t, filepath.Join(w1.Path, "a.txt"), "changed\n", 0o644)
	writeFile(t, filepath.Join(w1.Path, "d", "new.txt"), "new\n", 0o644)
	if err := os.Remove(filepath.Join(w1.Path, "d", "b.txt")); err != nil {
		t.Fatal(err)
	}
	gitOK(t, w1.Path, "add", "-A")
	gitOK(t, w1.Path, "commit", "-qm", "w1 work")
	if b, _ := os.ReadFile(filepath.Join(w2.Path, "a.txt")); string(b) != "one\n" {
		t.Fatalf("w2 sees %q", b)
	}
	if _, err := os.Stat(filepath.Join(w2.Path, "d", "new.txt")); err == nil {
		t.Fatal("w2 sees w1's new file")
	}
	if _, err := os.Stat(filepath.Join(w2.Path, "d", "b.txt")); err != nil {
		t.Fatal("w2 lost b.txt to w1's delete")
	}
	if b, _ := os.ReadFile(filepath.Join(base, "a.txt")); string(b) != "one\n" {
		t.Fatalf("base changed: %q", b)
	}
	if got := gitOK(t, w2.Path, "status", "--porcelain"); got != "" {
		t.Fatalf("w2 dirty: %q", got)
	}
	if got := gitOK(t, trunk, "rev-parse", "refs/heads/main"); got != tip {
		t.Fatal("trunk moved")
	}
}

func TestOverlayCannotMoveTrunk(t *testing.T) {
	o, trunk := overlayFixture(t)
	w := mustCreate(t, o, "w1")
	tip := gitOK(t, trunk, "rev-parse", "refs/heads/main")
	writeFile(t, filepath.Join(w.Path, "x"), "x", 0o644)
	gitOK(t, w.Path, "add", "-A")
	gitOK(t, w.Path, "commit", "-qm", "x")
	gitOK(t, w.Path, "update-ref", "refs/heads/main", "HEAD")
	for _, args := range [][]string{{"push", "trunk", "HEAD:main"}, {"push", trunk, "HEAD:main"}} {
		cmd := exec.Command("git", args...)
		cmd.Dir = w.Path
		if out, err := cmd.CombinedOutput(); err == nil {
			t.Fatalf("git %v succeeded: %s", args, out)
		}
	}
	if got := gitOK(t, trunk, "rev-parse", "refs/heads/main"); got != tip {
		t.Fatal("trunk moved")
	}
}

func TestOverlayNewBasePerEpochSyncAndGC(t *testing.T) {
	ctx := context.Background()
	o, trunk := overlayFixture(t)
	w1, w2 := mustCreate(t, o, "w1"), mustCreate(t, o, "w2")
	tip0 := gitOK(t, trunk, "rev-parse", "refs/heads/main")
	tip1 := advanceTrunk(t, trunk, "landed.txt", "landed\n")
	w3 := mustCreate(t, o, "w3")
	if sha, _, _ := o.Lower("w3"); sha != tip1 || w3.Base != tip1 {
		t.Fatalf("w3 on %s, want new base %s", sha, tip1)
	}
	if sha, _, _ := o.Lower("w1"); sha != tip0 {
		t.Fatalf("w1 moved to %s", sha)
	}
	if _, err := os.Stat(filepath.Join(o.baseDir(tip0), "landed.txt")); err == nil {
		t.Fatal("old base changed")
	}
	if _, err := os.Stat(filepath.Join(w1.Path, "landed.txt")); err == nil {
		t.Fatal("w1 sees the new commit before sync")
	}

	res, err := o.Sync(ctx, "w1")
	if err != nil || res.Status != FastForward || res.Base != tip1 {
		t.Fatalf("sync: %+v %v", res, err)
	}
	if _, err := os.Stat(filepath.Join(w1.Path, "landed.txt")); err != nil {
		t.Fatal("w1 lacks the landed file after sync")
	}
	if got := gitOK(t, w1.Path, "status", "--porcelain"); got != "" {
		t.Fatalf("w1 dirty after sync: %q", got)
	}
	if sha, _, _ := o.Lower("w1"); sha != tip0 {
		t.Fatalf("sync must not move the lower: %s", sha)
	}
	if info, _ := o.Get(ctx, "w1"); info.Base != tip1 {
		t.Fatalf("sync did not record the base: %+v", info)
	}

	// w1 still pins the old base after syncing; w2 too.
	if removed, err := o.GC(ctx); err != nil || len(removed) != 0 {
		t.Fatalf("gc with pinned bases: %v %v", removed, err)
	}
	if err := o.Destroy(ctx, "w1"); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(o.baseDir(tip0)); err != nil {
		t.Fatal("old base removed while w2 uses it")
	}
	if got := gitOK(t, w2.Path, "status", "--porcelain"); got != "" {
		t.Fatalf("w2 dirty: %q", got)
	}
	if err := o.Destroy(ctx, "w2"); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(o.baseDir(tip0)); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("old base not collected: %v", err)
	}
	if _, err := os.Stat(o.baseIndex(tip0)); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("old base index not collected: %v", err)
	}
	if err := o.Destroy(ctx, "w3"); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(o.baseDir(tip1)); err != nil {
		t.Fatal("the newest base must stay for the next create")
	}
	assertNoMounts(t, o)
	if err := o.Destroy(ctx, "w3"); err != nil {
		t.Fatalf("second destroy: %v", err)
	}
}

// killHelper kills every fuse-overlayfs serving one mount: for a moment after a
// mount the exiting parent matches too, and killing only that would kill nothing.
func killHelper(t *testing.T, target string) {
	t.Helper()
	out, err := exec.Command("pgrep", "-f", "fuse-overlayfs .*"+target+"$").Output()
	if err != nil {
		t.Fatalf("no helper for %s: %v", target, err)
	}
	for _, f := range strings.Fields(string(out)) {
		var pid int
		if _, err := fmt.Sscan(f, &pid); err != nil {
			t.Fatal(err)
		}
		_ = syscall.Kill(pid, syscall.SIGKILL)
	}
	for i := 0; i < 500; i++ {
		if s, _ := stateOf(target); s == mountStale {
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatalf("%s never went stale", target)
}

func TestOverlayDestroyAfterHelperKilled(t *testing.T) {
	o, _ := overlayFixture(t)
	w := mustCreate(t, o, "w1")
	killHelper(t, w.Path)
	if err := o.Destroy(context.Background(), "w1"); err != nil {
		t.Fatal(err)
	}
	assertNoMounts(t, o)
	if _, err := os.Lstat(w.Path); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("mount point left: %v", err)
	}
}

func TestOverlayAttachRemountsAfterHelperKilledAndKeepsWork(t *testing.T) {
	ctx := context.Background()
	o, _ := overlayFixture(t)
	w := mustCreate(t, o, "w1")
	writeFile(t, filepath.Join(w.Path, "keep.txt"), "kept\n", 0o644)
	killHelper(t, w.Path)
	var out strings.Builder
	res, err := o.Exec(ctx, "w1", Cmd{Argv: []string{"cat", "keep.txt"}, Stdout: &out})
	if err != nil || res.ExitCode != 0 || out.String() != "kept\n" {
		t.Fatalf("exec after kill: %+v %v %q", res, err, out.String())
	}
}

func TestOverlayCleanupStaleMountsAndOrphans(t *testing.T) {
	ctx := context.Background()
	o, _ := overlayFixture(t)
	healthy, stale, orphan := mustCreate(t, o, "healthy"), mustCreate(t, o, "stale"), mustCreate(t, o, "orphan")
	killHelper(t, stale.Path)
	killHelper(t, orphan.Path)
	if err := os.Remove(o.recordPath("orphan")); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(o.recordPath("deadcreate"), nil, 0o600); err != nil {
		t.Fatal(err)
	}
	rep, err := o.Cleanup(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(rep.StaleUnmounted, []string{"stale"}) || !slices.Equal(rep.OrphansRemoved, []string{"orphan"}) {
		t.Fatalf("report: %+v", rep)
	}
	if s, _ := stateOf(healthy.Path); s != mountHealthy {
		t.Fatal("cleanup touched a healthy workspace")
	}
	if _, err := os.Lstat(o.layerDir("orphan")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("orphan layer left: %v", err)
	}
	if _, err := os.Stat(o.recordPath("deadcreate")); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("dead reservation left")
	}
	if ms, _ := mountsUnder(o.Root); !slices.Equal(ms, []string{healthy.Path}) {
		t.Fatalf("mounts left: %v", ms)
	}
	if res, err := o.Exec(ctx, "stale", Cmd{Argv: []string{"true"}}); err != nil || res.ExitCode != 0 {
		t.Fatalf("stale workspace not usable after cleanup: %+v %v", res, err)
	}
}

func TestOverlayDestroyWithBusyMount(t *testing.T) {
	o, _ := overlayFixture(t)
	w := mustCreate(t, o, "w1")
	cmd := exec.Command("sleep", "60")
	cmd.Dir = w.Path // a process parked inside the mount makes it busy
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() { _ = cmd.Process.Kill(); _ = cmd.Wait() }()
	if err := o.Destroy(context.Background(), "w1"); err != nil {
		t.Fatal(err)
	}
	assertNoMounts(t, o)
}

func TestOverlayCrashedBaseBuildIsRebuilt(t *testing.T) {
	o, trunk := overlayFixture(t)
	tip := gitOK(t, trunk, "rev-parse", "refs/heads/main")
	if err := os.MkdirAll(o.baseDir(tip), 0o755); err != nil { // a build that died: a directory, no index
		t.Fatal(err)
	}
	writeFile(t, filepath.Join(o.baseDir(tip), "garbage"), "x", 0o644)
	w := mustCreate(t, o, "w1")
	if _, err := os.Stat(filepath.Join(w.Path, "garbage")); err == nil {
		t.Fatal("an unfinished base was reused")
	}
	if got := gitOK(t, w.Path, "status", "--porcelain"); got != "" {
		t.Fatalf("dirty: %q", got)
	}
}

// Creates and collections race on the base lock: every create must get a
// finished base that no collection removes under it, and there is only one.
func TestOverlayConcurrentCreatesShareOneBaseWhileGCRuns(t *testing.T) {
	ctx := context.Background()
	o, trunk := overlayFixture(t)
	mustCreate(t, o, "old")
	tip0 := gitOK(t, trunk, "rev-parse", "refs/heads/main")
	tip1 := advanceTrunk(t, trunk, "landed.txt", "landed\n")
	if err := o.Destroy(ctx, "old"); err != nil { // the old base is now collectable
		t.Fatal(err)
	}
	var wg sync.WaitGroup
	errs := make(chan error, 16)
	for i := range 8 {
		wg.Add(2)
		go func() {
			defer wg.Done()
			if _, err := o.Create(ctx, Spec{Name: fmt.Sprintf("c%d", i)}); err != nil {
				errs <- err
			}
		}()
		go func() {
			defer wg.Done()
			if _, err := o.GC(ctx); err != nil {
				errs <- err
			}
		}()
	}
	wg.Wait()
	close(errs)
	for err := range errs {
		t.Error(err)
	}
	ents, err := os.ReadDir(o.baseRoot())
	if err != nil {
		t.Fatal(err)
	}
	var dirs []string
	for _, e := range ents {
		if e.IsDir() {
			dirs = append(dirs, e.Name())
		}
	}
	if !slices.Equal(dirs, []string{tip1}) {
		t.Fatalf("bases = %v, want only %s (old was %s)", dirs, tip1, tip0)
	}
	for i := range 8 {
		d := o.mergedDir(fmt.Sprintf("c%d", i))
		if got := gitOK(t, d, "status", "--porcelain"); got != "" {
			t.Fatalf("c%d dirty: %q", i, got)
		}
		if got := gitOK(t, d, "rev-parse", "HEAD"); got != tip1 {
			t.Fatalf("c%d HEAD %s", i, got)
		}
	}
}

func TestOverlayCreateFailureLeavesNothing(t *testing.T) {
	ctx := context.Background()
	o, _ := overlayFixture(t)
	o.Mech = failingMount{o.Mech}
	if _, err := o.Create(ctx, Spec{Name: "w1"}); err == nil {
		t.Fatal("want failure")
	}
	if _, err := os.Stat(o.recordPath("w1")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("record left: %v", err)
	}
	if _, err := os.Stat(o.layerDir("w1")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("layers left: %v", err)
	}
	if _, err := o.Create(ctx, Spec{Name: "w1", Standalone: true}); err == nil {
		t.Fatal("standalone must be refused")
	}
}

func TestOverlayMountThatLiesIsAFailure(t *testing.T) {
	o, _ := overlayFixture(t)
	o.Mech = lyingMount{o.Mech}
	if _, err := o.Create(context.Background(), Spec{Name: "w1"}); err == nil || !strings.Contains(err.Error(), "nothing is mounted") {
		t.Fatalf("want a refusal, got %v", err)
	}
	if _, err := os.Stat(o.recordPath("w1")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("record left: %v", err)
	}
}

type lyingMount struct{ Mounter }

func (lyingMount) Mount(context.Context, string, string, string, string) error { return nil }

type failingMount struct{ Mounter }

func (failingMount) Mount(context.Context, string, string, string, string) error {
	return errors.New("no mount for you")
}

func TestOpenPicksTheConfiguredProvider(t *testing.T) {
	dir := t.TempDir()
	if b, err := Open(dir, filepath.Join(dir, "r")); err != nil || b.Name() != "local-clone" {
		t.Fatalf("no config: %v %v", b, err)
	}
	if got := IndexDir(dir); got != filepath.Join(dir, "workspaces") {
		t.Fatalf("index: %s", got)
	}
	root := filepath.Join(dir, "configured-root")
	writeFile(t, filepath.Join(dir, "config.json"), `{"workspace_provider":"overlay","workspace_root":"`+root+`"}`, 0o600)
	b, err := Open(dir, "")
	if err != nil {
		t.Fatal(err)
	}
	o, ok := b.(*Overlay)
	if !ok || !strings.HasPrefix(b.Name(), "overlay/") {
		t.Fatalf("got %T %s", b, b.Name())
	}
	if o.Root != root {
		t.Fatalf("workspace_root ignored: %s", o.Root)
	}
	if got := IndexDir(dir); got != filepath.Join(dir, "workspaces-overlay") {
		t.Fatalf("index: %s", got)
	}
	writeFile(t, filepath.Join(dir, "config.json"), `{"workspace_provider":"nonsense"}`, 0o600)
	if _, err := Open(dir, ""); err == nil {
		t.Fatal("an unknown provider must be refused")
	}
}

func TestParseMountsUnder(t *testing.T) {
	info := `565 56 0:79 / /r/mnt/w1 rw,nosuid - fuse.fuse-overlayfs fuse-overlayfs rw
566 56 0:80 / /r/mnt/with\040space rw - fuse.fuse-overlayfs fuse-overlayfs rw
567 56 0:81 / /r/mnt2/other rw - ext4 /dev/sda rw
`
	got := parseMountsUnder(info, "/r/mnt")
	if !slices.Equal(got, []string{"/r/mnt/w1", "/r/mnt/with space"}) {
		t.Fatalf("got %v", got)
	}
}
