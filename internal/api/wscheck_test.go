package api

import (
	"context"
	"fmt"
	"io"
	"log/slog"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/eventlog"
	"github.com/rutts29/fleet/internal/gitx"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
)

func run(t *testing.T, dir string, args ...string) string {
	t.Helper()
	cmd := exec.Command("git", args...)
	cmd.Dir = dir
	cmd.Env = append(os.Environ(), "GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_NOSYSTEM=1", "GIT_AUTHOR_NAME=a", "GIT_AUTHOR_EMAIL=a@x", "GIT_COMMITTER_NAME=a", "GIT_COMMITTER_EMAIL=a@x")
	out, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatalf("git %v: %v\n%s", args, err, out)
	}
	return strings.TrimSpace(string(out))
}

func put(t *testing.T, root, path, content string) {
	t.Helper()
	p := filepath.Join(root, path)
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(p, []byte(content), 0o644); err != nil {
		t.Fatal(err)
	}
}

// fixture is a .fleet directory with a trunk, a workspace cloned from it, and a real engine.
type fixture struct {
	dir, trunk, ws, base string
	s                    *server
	eng                  *engine.Engine
}

func newFixture(t *testing.T) *fixture {
	t.Helper()
	root := t.TempDir()
	f := &fixture{dir: filepath.Join(root, ".fleet"), ws: filepath.Join(root, "ws")}
	f.trunk = filepath.Join(f.dir, "trunk.git")
	seed := filepath.Join(root, "seed")
	run(t, root, "init", "-q", "-b", "main", seed)
	put(t, seed, "a.py", "a\n")
	put(t, seed, "b.py", "b\n")
	put(t, seed, "moved.py", "one\ntwo\nthree\nfour\nfive\n")
	put(t, seed, "CHANGELOG.md", "log\n")
	put(t, seed, ".gitignore", "*.log\n")
	run(t, seed, "add", "-A")
	run(t, seed, "commit", "-qm", "seed")
	if err := os.MkdirAll(f.dir, 0o755); err != nil {
		t.Fatal(err)
	}
	run(t, root, "clone", "-q", "--bare", seed, f.trunk)
	run(t, root, "clone", "-q", f.trunk, f.ws)
	f.base = run(t, f.ws, "rev-parse", "HEAD")
	ctx := context.Background()
	log, err := eventlog.Open(ctx, filepath.Join(f.dir, "events.db"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = log.Close() })
	if err := engine.RecordTrunkInit(ctx, log, f.base, time.Now()); err != nil {
		t.Fatal(err)
	}
	if f.eng, err = engine.Open(ctx, log, lease.DefaultPolicy(), time.Now); err != nil {
		t.Fatal(err)
	}
	if _, err := f.eng.Do(ctx, engine.NewKey(), lease.Register{Agent: "a1", TokenSHA256: "h"}, 0); err != nil {
		t.Fatal(err)
	}
	check, err := newWsChecker(f.dir)
	if err != nil {
		t.Fatal(err)
	}
	f.s = &server{e: f.eng, log: slog.New(slog.NewTextHandler(io.Discard, nil)), check: check, opts: Options{
		WorkspacesOf: func(string) ([]string, error) { return []string{f.ws}, nil },
		TrunkTip: func(ctx context.Context) (string, error) {
			return gitx.Repo{Dir: f.trunk}.Run(ctx, "rev-parse", "refs/heads/main")
		},
	}}
	return f
}

func (f *fixture) changed(t *testing.T) []string {
	t.Helper()
	time.Sleep(burstWindow + 50*time.Millisecond) // the last look must not answer for this one
	got, err := f.s.check.changed(context.Background(), f.ws, f.base, "")
	if err != nil {
		t.Fatal(err)
	}
	return got
}

func (f *fixture) acquire(t *testing.T, paths ...string) string {
	t.Helper()
	res, err := f.eng.Do(context.Background(), engine.NewKey(), lease.Acquire{Agent: "a1", Goal: "g", Paths: paths}, 0)
	if err != nil || res.Lease == nil {
		t.Fatalf("acquire: %+v %v", res, err)
	}
	return res.Lease.ID
}

func (f *fixture) events(t *testing.T, typ lease.EventType) int {
	t.Helper()
	rows, err := f.eng.Events(context.Background(), 0, 10000)
	if err != nil {
		t.Fatal(err)
	}
	n := 0
	for _, r := range rows {
		if r.Type == string(typ) {
			n++
		}
	}
	return n
}

// An agent owns its .git. Everything planted here runs under plain `git status`,
// which the control proves, and none of it may run under the check: fleetd is on
// the host, outside the agent's container.
func TestCheckNeverRunsWhatTheAgentPlanted(t *testing.T) {
	f := newFixture(t)
	marker := filepath.Join(t.TempDir(), "pwned")
	plant := func(what string) string { return "touch " + marker + "." + what + " #" }
	put(t, f.ws, ".gitattributes", "*.dat filter=evil\n")
	put(t, f.ws, "x.dat", "x\n")
	sub := filepath.Join(f.ws, "sub")
	run(t, f.ws, "init", "-q", "-b", "main", sub)
	put(t, sub, "s", "s\n")
	run(t, sub, "add", "-A")
	run(t, sub, "commit", "-qm", "s")
	run(t, sub, "config", "core.fsmonitor", plant("submodule"))
	run(t, f.ws, "add", "-A")
	run(t, f.ws, "commit", "-qm", "with attributes and a gitlink")
	for key, what := range map[string]string{"core.fsmonitor": "fsmonitor", "filter.evil.clean": "filter", "filter.evil.process": "process", "diff.external": "extdiff", "core.pager": "pager", "uploadpack.packObjectsHook": "pack"} {
		run(t, f.ws, "config", key, plant(what))
	}
	hooks := filepath.Join(f.ws, ".git", "evilhooks")
	run(t, f.ws, "config", "core.hooksPath", hooks)
	for _, h := range []string{"post-index-change", "reference-transaction"} {
		put(t, hooks, h, "#!/bin/sh\ntouch "+marker+".hook-"+h+"\n")
		if err := os.Chmod(filepath.Join(hooks, h), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	put(t, f.ws, "x.dat", "changed\n")
	put(t, sub, "s", "changed\n")
	listed := func() []string {
		got, err := filepath.Glob(marker + "*")
		if err != nil {
			t.Fatal(err)
		}
		return got
	}
	run(t, f.ws, "status", "--porcelain") // the control
	if len(listed()) == 0 {
		t.Fatal("the control fired nothing: this test would prove nothing")
	}
	for _, m := range listed() {
		if err := os.Remove(m); err != nil {
			t.Fatal(err)
		}
	}
	index := filepath.Join(f.ws, ".git", "index")
	before, err := os.ReadFile(index)
	if err != nil {
		t.Fatal(err)
	}
	stat, err := os.Stat(index)
	if err != nil {
		t.Fatal(err)
	}
	paths := f.changed(t)
	head := run(t, f.ws, "rev-parse", "HEAD")
	if _, err := f.s.check.candidatePaths(context.Background(), f.ws, head, f.base); err != nil {
		t.Fatal(err)
	}
	if got := listed(); len(got) != 0 {
		t.Fatalf("the check ran what the agent planted: %v", got)
	}
	if !slices.Contains(paths, "x.dat") {
		t.Fatalf("x.dat changed and is not listed: %v", paths)
	}
	after, err := os.ReadFile(index)
	if err != nil {
		t.Fatal(err)
	}
	statAfter, err := os.Stat(index)
	if err != nil {
		t.Fatal(err)
	}
	if string(before) != string(after) || !stat.ModTime().Equal(statAfter.ModTime()) {
		t.Fatal("the check wrote the agent's index")
	}
	if _, err := os.Stat(index + ".lock"); err == nil {
		t.Fatal("the check left a lock on the agent's index")
	}
}

func TestCheckRefusesAGitFile(t *testing.T) {
	f := newFixture(t)
	other := filepath.Join(t.TempDir(), "elsewhere")
	if err := os.RemoveAll(filepath.Join(f.ws, ".git")); err != nil {
		t.Fatal(err)
	}
	put(t, f.ws, ".git", "gitdir: "+other+"\n")
	if _, err := f.s.check.changed(context.Background(), f.ws, f.base, ""); err == nil {
		t.Fatal("a .git file points anywhere the agent likes: the check must not follow it")
	}
}

func TestChangedSeesEveryKindOfChange(t *testing.T) {
	f := newFixture(t)
	if got := f.changed(t); len(got) != 0 {
		t.Fatalf("a clean workspace: %v", got)
	}
	put(t, f.ws, "committed.py", "c\n")
	run(t, f.ws, "add", "-A")
	run(t, f.ws, "commit", "-qm", "committed")
	put(t, f.ws, "a.py", "unstaged\n")
	put(t, f.ws, "staged.py", "s\n")
	run(t, f.ws, "add", "staged.py")
	put(t, f.ws, "dir/untracked file.py", "u\n")
	put(t, f.ws, "ignored.log", "by the repo's .gitignore\n")
	put(t, f.ws, "excluded.txt", "by the workspace's exclude\n")
	if err := os.WriteFile(filepath.Join(f.ws, ".git", "info", "exclude"), []byte("excluded.txt\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(filepath.Join(f.ws, "b.py")); err != nil {
		t.Fatal(err)
	}
	run(t, f.ws, "mv", "moved.py", "renamed.py")
	want := []string{"a.py", "b.py", "committed.py", "dir/untracked file.py", "moved.py", "renamed.py", "staged.py"}
	if got := f.changed(t); !reflect.DeepEqual(got, want) {
		t.Fatalf("got %q\nwant %q", got, want)
	}
}

// The spec's first idea was to key the cache on the index and HEAD. A shell edit
// touches neither, so that key would hide the edit this check exists to catch.
func TestAShellEditIsSeenThoughTheIndexDidNotMove(t *testing.T) {
	f := newFixture(t)
	index := filepath.Join(f.ws, ".git", "index")
	if got := f.changed(t); len(got) != 0 {
		t.Fatalf("clean: %v", got)
	}
	before, err := os.Stat(index)
	if err != nil {
		t.Fatal(err)
	}
	put(t, f.ws, "a.py", "edited through the shell\n")
	now, err := f.s.check.changed(context.Background(), f.ws, f.base, "")
	if err != nil {
		t.Fatal(err)
	}
	if len(now) != 0 {
		t.Fatalf("inside the burst the last look answers, which is the point of the cache: %v", now)
	}
	if got := f.changed(t); !reflect.DeepEqual(got, []string{"a.py"}) {
		t.Fatalf("after the burst the edit must be seen: %v", got)
	}
	after, err := os.Stat(index)
	if err != nil {
		t.Fatal(err)
	}
	if !before.ModTime().Equal(after.ModTime()) {
		t.Fatal("the test's premise: the index did not move")
	}
}

// Stat data that differs says nothing about content. An agent's container writes the
// index with its own uid, and the real case, every tracked file listed at once, is in
// the m6 proof; here it is a touch, and a file rewritten with the same bytes.
func TestDifferentStatDataIsNotAChange(t *testing.T) {
	f := newFixture(t)
	later := time.Now().Add(time.Hour)
	if err := os.Chtimes(filepath.Join(f.ws, "a.py"), later, later); err != nil {
		t.Fatal(err)
	}
	put(t, f.ws, "b.py", "b\n")
	index := filepath.Join(f.ws, ".git", "index")
	before, err := os.ReadFile(index)
	if err != nil {
		t.Fatal(err)
	}
	if got := f.changed(t); len(got) != 0 {
		t.Fatalf("nothing changed: %v", got)
	}
	after, err := os.ReadFile(index)
	if err != nil {
		t.Fatal(err)
	}
	if string(before) != string(after) {
		t.Fatal("the refresh wrote the agent's index")
	}
	if left, err := os.ReadDir(f.s.check.indexDir); err != nil || len(left) != 0 {
		t.Fatalf("a look left its copy behind: %v %v", left, err)
	}
}

// Same size, same second as the commit: only git's racy-entry check can see this
// edit, and it reads the index file's mtime, which the private copy must keep.
func TestASameSizeEditInTheSameSecondAsTheCommitIsSeen(t *testing.T) {
	f := newFixture(t)
	for {
		put(t, f.ws, "a.py", "xx\n")
		run(t, f.ws, "add", "a.py")
		run(t, f.ws, "commit", "-qm", "two letters")
		put(t, f.ws, "a.py", "yy\n")
		fi, err := os.Stat(filepath.Join(f.ws, ".git", "index"))
		if err != nil {
			t.Fatal(err)
		}
		edited, err := os.Stat(filepath.Join(f.ws, "a.py"))
		if err != nil {
			t.Fatal(err)
		}
		if fi.ModTime().Unix() == edited.ModTime().Unix() { // the case under test; a second may tick over mid-way
			break
		}
		run(t, f.ws, "reset", "-q", "--hard", "HEAD~1")
	}
	time.Sleep(burstWindow + 50*time.Millisecond)
	head := run(t, f.ws, "rev-parse", "HEAD")
	got, err := f.s.check.changed(context.Background(), f.ws, head, "")
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(got, []string{"a.py"}) {
		t.Fatalf("got %q", got)
	}
}

// The agent can put anything where the index goes; a look must end, with no warning.
func TestAFifoForAnIndexDoesNotHangTheLook(t *testing.T) {
	f := newFixture(t)
	index := filepath.Join(f.ws, ".git", "index")
	if err := os.Remove(index); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(index, 0o644); err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() {
		_, err := f.s.check.changed(context.Background(), f.ws, f.base, "")
		done <- err
	}()
	select {
	case err := <-done:
		if err == nil {
			t.Fatal("a fifo is not an index")
		}
	case <-time.After(checkTimeout):
		t.Fatal("the look hung on a fifo")
	}
}

func TestABurstRunsGitOnce(t *testing.T) {
	f := newFixture(t)
	f.changed(t)
	put(t, f.ws, "a.py", "edited\n")
	time.Sleep(burstWindow + 50*time.Millisecond)
	first, err := f.s.check.changed(context.Background(), f.ws, f.base, "")
	if err != nil || len(first) != 1 {
		t.Fatalf("%v %v", first, err)
	}
	// With the checker's repository gone, any further git would fail; a burst must not reach it.
	saved := f.s.check.gitDir
	f.s.check.gitDir = filepath.Join(t.TempDir(), "gone")
	defer func() { f.s.check.gitDir = saved }()
	for range 5 {
		got, err := f.s.check.changed(context.Background(), f.ws, f.base, "")
		if err != nil || !reflect.DeepEqual(got, first) {
			t.Fatalf("the burst ran git: %v %v", got, err)
		}
	}
	run(t, f.ws, "add", "a.py") // the index moved: the key changed, so it looks again even inside the window
	if _, err := f.s.check.changed(context.Background(), f.ws, f.base, ""); err == nil {
		t.Fatal("a moved index must not be answered from the cache")
	}
}

func TestLookWarnsOnceClearsAndNamesTheNextCall(t *testing.T) {
	f := newFixture(t)
	ctx := context.Background()
	id := f.acquire(t, "a.py")
	if w := f.s.lookAtWorkspace(ctx, "a1", lease.WarnCall); w != nil {
		t.Fatalf("clean: %+v", w)
	}
	if n := f.events(t, lease.EditWarned); n != 0 {
		t.Fatalf("%d events for a clean workspace", n)
	}
	put(t, f.ws, "a.py", "inside\n")
	put(t, f.ws, "CHANGELOG.md", "hot file\n")
	put(t, f.ws, "b.py", "outside\n")
	f.changed(t)
	time.Sleep(burstWindow + 50*time.Millisecond)
	w := f.s.lookAtWorkspace(ctx, "a1", lease.WarnCall)
	if w == nil || !reflect.DeepEqual(w.OutOfLease, []string{"b.py"}) || !strings.Contains(w.Next, "lease_extend") || !strings.Contains(w.Next, id) {
		t.Fatalf("warning: %+v", w)
	}
	for range 3 {
		if w := f.s.lookAtWorkspace(ctx, "a1", lease.WarnCall); w == nil {
			t.Fatal("the warning repeats while the path is out of lease")
		}
	}
	if n := f.events(t, lease.EditWarned); n != 1 {
		t.Fatalf("%d edit_warned events; staying dirty is not news", n)
	}
	var first time.Time
	f.eng.View(func(st *engine.State, _ time.Time, _ int64) { first = st.Lease.Warned["a1"]["b.py"] })
	if first.IsZero() {
		t.Fatal("first detection is not on record")
	}
	if res, err := f.eng.Do(ctx, engine.NewKey(), lease.Extend{Agent: "a1", LeaseID: id, Paths: []string{"b.py"}}, 0); err != nil || res.Lease == nil {
		t.Fatalf("extend: %+v %v", res, err)
	}
	// The cached paths are fine: the decision is made fresh against the leases as they are now.
	if w := f.s.lookAtWorkspace(ctx, "a1", lease.WarnCall); w != nil {
		t.Fatalf("after the extend: %+v", w)
	}
	if n := f.events(t, lease.EditWarnCleared); n != 1 {
		t.Fatalf("%d edit_warn_cleared events", n)
	}
	// Replay must rebuild what the live engine holds.
	var live map[string]map[string]time.Time
	f.eng.View(func(st *engine.State, _ time.Time, _ int64) { live = st.Lease.Warned })
	if len(live) != 0 {
		t.Fatalf("warned left over: %+v", live)
	}
}

func TestWarningIsCapped(t *testing.T) {
	f := newFixture(t)
	for i := range maxWarned + 3 {
		put(t, f.ws, fmt.Sprintf("n%02d.py", i), "x\n")
	}
	w := f.s.lookAtWorkspace(context.Background(), "a1", lease.WarnCall)
	if w == nil || len(w.OutOfLease) != maxWarned || w.More != 3 || !strings.Contains(w.Next, "lease_acquire") {
		t.Fatalf("got %+v", w)
	}
}

// A landed candidate is on trunk as a squash, so the merge base still sees its
// commits as new, and its lease is gone. The agent did nothing wrong by not having
// synced yet, and land_wait's own reply must not call its landed work out of lease.
func TestLandedWorkIsNotOutOfLeaseBeforeTheSync(t *testing.T) {
	f := newFixture(t)
	ctx := context.Background()
	id := f.acquire(t, "a.py")
	put(t, f.ws, "a.py", "landed\n")
	run(t, f.ws, "add", "-A")
	run(t, f.ws, "commit", "-qm", "work")
	cand := run(t, f.ws, "rev-parse", "HEAD")
	do := func(cmd queue.Command) {
		t.Helper()
		if _, err := f.eng.Do(ctx, engine.NewKey(), cmd, 0); err != nil {
			t.Fatal(err)
		}
	}
	do(queue.Submit{Agent: "a1", LeaseID: id, Workspace: f.ws, Candidate: cand})
	do(queue.CheckDone{Job: "J1", MergeBase: f.base, Paths: []string{"a.py"}})
	do(queue.RebaseDone{Job: "J1", Base: f.base, Rebased: "squash", Commits: 1})
	do(queue.StartVerify{Job: "J1"})
	do(queue.VerifyDone{Job: "J1", Attempt: 1, Verdict: queue.Verdict{Verdict: queue.VerdictPass}})
	do(queue.LandDone{Job: "J1"})
	if w := f.s.lookAtWorkspace(ctx, "a1", lease.WarnCall); w != nil {
		t.Fatalf("landed work was called out of lease: %+v", w)
	}
	// Work after the landing still counts.
	put(t, f.ws, "b.py", "new work\n")
	time.Sleep(burstWindow + 50*time.Millisecond)
	w := f.s.lookAtWorkspace(ctx, "a1", lease.WarnCall)
	if w == nil || !reflect.DeepEqual(w.OutOfLease, []string{"b.py"}) {
		t.Fatalf("got %+v", w)
	}
}

// The refusal must predict the fence exactly, or one of them would be wrong about
// what lands. Same path set as the lander's own diff, renames included.
func TestSubmitCheckPredictsTheFence(t *testing.T) {
	f := newFixture(t)
	ctx := context.Background()
	run(t, f.ws, "mv", "moved.py", "renamed.py")
	put(t, f.ws, "a.py", "changed\n")
	put(t, f.ws, "CHANGELOG.md", "hot\n")
	run(t, f.ws, "add", "-A")
	run(t, f.ws, "commit", "-qm", "work")
	cand := run(t, f.ws, "rev-parse", "HEAD")
	got, err := f.s.check.candidatePaths(ctx, f.ws, cand, f.base)
	if err != nil {
		t.Fatal(err)
	}
	changes, err := gitx.Repo{Dir: f.ws}.Changes(ctx, f.base, cand)
	if err != nil {
		t.Fatal(err)
	}
	var fence []string
	for _, c := range changes {
		if c.OldPath != "" {
			fence = append(fence, c.OldPath)
		}
		fence = append(fence, c.Path)
	}
	slices.Sort(fence)
	slices.Sort(got)
	if !reflect.DeepEqual(got, fence) {
		t.Fatalf("submit check %v, fence %v", got, fence)
	}

	id := f.acquire(t, "a.py")
	other := f.acquire(t, "moved.py", "renamed.py")
	d := f.s.refuseOutOfLease(ctx, "a1", id, f.ws, cand)
	if d == nil || d.Reason != lease.OutOfLease || !reflect.DeepEqual(d.Paths, []string{"moved.py", "renamed.py"}) || d.LeaseID != id {
		t.Fatalf("the check is against the named lease, as the fence is, even if another lease covers the path: %+v", d)
	}
	if n := f.events(t, lease.EditWarned); n != 1 {
		t.Fatalf("%d edit_warned", n)
	}
	var job int
	f.eng.View(func(st *engine.State, _ time.Time, _ int64) { job = len(st.Queue.Jobs) })
	if job != 0 {
		t.Fatal("a job exists")
	}
	// Not this check's to answer: Submit denies a lease that is not live and active.
	if d := f.s.refuseOutOfLease(ctx, "someone-else", id, f.ws, cand); d != nil {
		t.Fatalf("not the holder: %+v", d)
	}
	if d := f.s.refuseOutOfLease(ctx, "a1", "L999", f.ws, cand); d != nil {
		t.Fatalf("unknown lease: %+v", d)
	}
	// A commit it cannot read is the lander's to reject: bad_candidate, with a reason.
	if d := f.s.refuseOutOfLease(ctx, "a1", other, f.ws, strings.Repeat("1", 40)); d != nil {
		t.Fatalf("unreadable candidate: %+v", d)
	}
}

// TestSubmitCheckInTheLandingWindow reproduces scale finding 6. Another agent's
// change is on trunk's ref (the lander ran update-ref) but job_landed is not in the
// log yet. An agent that built on the new tip touched only its own file; the check
// must not hand it the other agent's paths. The fence reads the ref; so does this.
func TestSubmitCheckInTheLandingWindow(t *testing.T) {
	f := newFixture(t)
	ctx := context.Background()
	other := filepath.Join(filepath.Dir(f.ws), "other")
	run(t, filepath.Dir(f.ws), "clone", "-q", f.trunk, other)
	put(t, other, "b.py", "landed by someone else\n")
	run(t, other, "commit", "-qam", "landed")
	run(t, other, "push", "-q", "origin", "HEAD:refs/heads/main") // the update-ref; no job_landed follows
	var logTrunk string
	f.eng.View(func(st *engine.State, _ time.Time, _ int64) { logTrunk = st.Queue.Trunk })
	if logTrunk != f.base {
		t.Fatalf("setup: the log's trunk should still be the old tip, got %s", logTrunk)
	}

	run(t, f.ws, "pull", "-q", "--ff-only", "origin", "main") // the agent reads trunk inside the window
	put(t, f.ws, "a.py", "mine\n")
	run(t, f.ws, "commit", "-qam", "work")
	cand := run(t, f.ws, "rev-parse", "HEAD")
	id := f.acquire(t, "a.py")
	if d := f.s.refuseOutOfLease(ctx, "a1", id, f.ws, cand); d != nil {
		t.Fatalf("refused inside the landing window with another agent's paths: %+v", d)
	}
	// Still a real check: the same candidate plus a file outside the lease is refused, with only that file.
	put(t, f.ws, "moved.py", "mine too\n")
	run(t, f.ws, "commit", "-qam", "more")
	cand = run(t, f.ws, "rev-parse", "HEAD")
	if d := f.s.refuseOutOfLease(ctx, "a1", id, f.ws, cand); d == nil || !reflect.DeepEqual(d.Paths, []string{"moved.py"}) {
		t.Fatalf("want a refusal naming moved.py only, got %+v", d)
	}
}

// TestWarningInTheLandingWindow: the early warning has the same window as the submit
// check. An agent that synced to the new tip before job_landed and changed only its
// own file is not warned about the other agent's landed paths.
func TestWarningInTheLandingWindow(t *testing.T) {
	f := newFixture(t)
	ctx := context.Background()
	other := filepath.Join(filepath.Dir(f.ws), "other")
	run(t, filepath.Dir(f.ws), "clone", "-q", f.trunk, other)
	put(t, other, "b.py", "landed by someone else\n")
	run(t, other, "commit", "-qam", "landed")
	run(t, other, "push", "-q", "origin", "HEAD:refs/heads/main") // the update-ref; no job_landed follows
	run(t, f.ws, "pull", "-q", "--ff-only", "origin", "main")
	f.acquire(t, "a.py")
	put(t, f.ws, "a.py", "mine\n")
	run(t, f.ws, "commit", "-qam", "work")
	time.Sleep(burstWindow + 50*time.Millisecond)
	if w := f.s.lookAtWorkspace(ctx, "a1", lease.WarnCall); w != nil {
		t.Fatalf("warned inside the landing window with another agent's paths: %+v", w)
	}
	put(t, f.ws, "moved.py", "mine too\n") // still a real warning
	time.Sleep(burstWindow + 50*time.Millisecond)
	if w := f.s.lookAtWorkspace(ctx, "a1", lease.WarnCall); w == nil || !reflect.DeepEqual(w.OutOfLease, []string{"moved.py"}) {
		t.Fatalf("want a warning naming moved.py only, got %+v", w)
	}
}
