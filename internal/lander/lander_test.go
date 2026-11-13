package lander

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/eventlog"
	"github.com/rutts29/fleet/internal/gitx"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
	"github.com/rutts29/fleet/internal/verify"
)

// fakeVerifier records what it was asked and answers from a script.
type fakeVerifier struct {
	mu      sync.Mutex
	calls   []verify.Request
	orphans int
	landed  []string // PromoteBaseline calls, in order
	answer  func(ctx context.Context, q verify.Request, call int) (queue.Verdict, error)
}

func (f *fakeVerifier) Verify(ctx context.Context, q verify.Request) (queue.Verdict, error) {
	f.mu.Lock()
	f.calls = append(f.calls, q)
	n := len(f.calls)
	answer := f.answer
	f.mu.Unlock()
	if answer != nil {
		return answer(ctx, q, n)
	}
	return queue.Verdict{Verdict: queue.VerdictPass}, nil
}

func (f *fakeVerifier) KillOrphans(context.Context) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.orphans++
	return nil
}

func (f *fakeVerifier) PromoteBaseline(_ context.Context, sha string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.landed = append(f.landed, sha)
	return nil
}

func (f *fakeVerifier) promoted() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return slices.Clone(f.landed)
}

func (f *fakeVerifier) orphanChecks() int {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.orphans
}

func (f *fakeVerifier) requests() []verify.Request {
	f.mu.Lock()
	defer f.mu.Unlock()
	return slices.Clone(f.calls)
}

// env is a real trunk.git, a real event log, and a daemon that can be stopped and restarted.
type env struct {
	t     *testing.T
	root  string
	dir   string
	trunk gitx.Repo
	log   *eventlog.Log
	eng   *engine.Engine
	fake  *fakeVerifier
	stop  func()
	pause func(ctx context.Context)
	retry time.Duration // the lander's wait after a failed step; 0 keeps its default
	width int           // verify_width; FLEET_LANDER_TEST_WIDTH runs the whole suite at another width
	v     Verifier      // when set, the lander's verifier instead of fake (warm_test.go)
	warm  *bool         // when set, warm_baseline at start
	l     *Lander       // the running daemon's lander
}

var gitIdent = []string{"GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_NOSYSTEM=1", "GIT_AUTHOR_NAME=agent", "GIT_AUTHOR_EMAIL=agent@x",
	"GIT_COMMITTER_NAME=agent", "GIT_COMMITTER_EMAIL=agent@x"}

func git(t *testing.T, dir string, args ...string) string {
	t.Helper()
	out, err := gitx.Repo{Dir: dir, Env: gitIdent}.Run(context.Background(), args...)
	if err != nil {
		t.Fatal(err)
	}
	return out
}

func writeFile(t *testing.T, root, path, content string) {
	t.Helper()
	p := filepath.Join(root, path)
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(p, []byte(content), 0o644); err != nil {
		t.Fatal(err)
	}
}

func mkdir(t *testing.T, root, path string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Join(root, path), 0o755); err != nil {
		t.Fatal(err)
	}
}

func commitAll(t *testing.T, dir, msg string) string {
	t.Helper()
	git(t, dir, "add", "-A")
	git(t, dir, "commit", "--quiet", "-m", msg)
	return git(t, dir, "rev-parse", "HEAD")
}

const changelog = "# Changelog\n\n## Unreleased\n\n### Fixed\n\n- old entry\n"

func newEnv(t *testing.T) *env {
	t.Helper()
	ctx := context.Background()
	root := t.TempDir()
	e := &env{t: t, root: root, dir: filepath.Join(root, ".fleet"), fake: &fakeVerifier{}}
	e.width, _ = strconv.Atoi(os.Getenv("FLEET_LANDER_TEST_WIDTH"))
	seed := filepath.Join(root, "seed")
	git(t, root, "init", "--quiet", "--initial-branch=main", seed)
	writeFile(t, seed, "rich/a.py", "class A:\n    def f(self):\n        return 1\n")
	writeFile(t, seed, "rich/b.py", "def b():\n    return 2\n")
	writeFile(t, seed, "rich/moved.py", "line one\nline two\nline three\nline four\nline five\n")
	writeFile(t, seed, "CHANGELOG.md", changelog)
	tip := commitAll(t, seed, "seed")
	if err := os.MkdirAll(e.dir, 0o755); err != nil {
		t.Fatal(err)
	}
	git(t, root, "clone", "--quiet", "--bare", seed, filepath.Join(e.dir, "trunk.git"))
	e.trunk = TrunkRepo(e.dir)
	log, err := eventlog.Open(ctx, filepath.Join(e.dir, "events.db"))
	if err != nil {
		t.Fatal(err)
	}
	e.log = log
	t.Cleanup(func() {
		e.stopDaemon()
		// Whatever a test did, the SQLite log must rebuild the exact live state.
		replayed, _, _, err := engine.Replay(ctx, log, lease.DefaultPolicy())
		if err != nil {
			t.Errorf("replay: %v", err)
		} else {
			e.eng.View(func(live *engine.State, _ time.Time, _ int64) {
				if !reflect.DeepEqual(live, replayed) {
					t.Errorf("replayed state differs:\nlive   %+v\nreplay %+v", live.Queue, replayed.Queue)
				}
			})
		}
		if err := log.Close(); err != nil {
			t.Error(err)
		}
	})
	if err := engine.RecordTrunkInit(ctx, log, tip, time.Now()); err != nil {
		t.Fatal(err)
	}
	e.openEngine()
	for _, a := range []string{"a1", "a2"} {
		if _, err := e.eng.Do(ctx, engine.NewKey(), lease.Register{Agent: a, TokenSHA256: "h-" + a}, 0); err != nil {
			t.Fatal(err)
		}
	}
	return e
}

// openEngine replays the log, as a restarted fleetd does.
func (e *env) openEngine() {
	e.t.Helper()
	eng, err := engine.Open(context.Background(), e.log, lease.DefaultPolicy(), time.Now)
	if err != nil {
		e.t.Fatal(err)
	}
	e.eng = eng
}

func (e *env) lander() *Lander {
	var v Verifier = e.fake
	if e.v != nil {
		v = e.v
	}
	l := New(e.eng, v, e.dir, []HotFile{{Path: "CHANGELOG.md", Rule: "union"}}, slog.New(slog.NewTextHandler(io.Discard, nil)))
	l.PauseBeforeCAS = e.pause
	l.SetWidth(e.width)
	if e.warm != nil {
		l.SetWarm(*e.warm)
	}
	if e.retry > 0 {
		l.retry = e.retry
	}
	return l
}

// startDaemon runs the lander until stopDaemon; it fails the test if Run errs.
func (e *env) startDaemon() {
	e.t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	l := e.lander()
	e.l = l
	go func() { done <- l.Run(ctx) }()
	e.stop = func() {
		cancel()
		if err := <-done; err != nil {
			e.t.Errorf("lander: %v", err)
		}
	}
}

func (e *env) stopDaemon() {
	if e.stop != nil {
		e.stop()
		e.stop = nil
	}
}

// crashAndRestart is what kill -9 leaves: no shutdown work, only the log and the disk.
func (e *env) crashAndRestart() {
	e.t.Helper()
	e.stopDaemon()
	e.openEngine()
	e.startDaemon()
}

func (e *env) acquire(agent string, paths ...string) string {
	e.t.Helper()
	res, err := e.eng.Do(context.Background(), engine.NewKey(), lease.Acquire{Agent: agent, Goal: "goal of " + agent, Paths: paths}, 0)
	if err != nil || res.Lease == nil {
		e.t.Fatalf("acquire %v: %+v %v", paths, res, err)
	}
	return res.Lease.ID
}

func (e *env) release(agent, id string) {
	e.t.Helper()
	res, err := e.eng.Do(context.Background(), engine.NewKey(), lease.Release{Agent: agent, LeaseID: id}, 0)
	if err != nil || res.Denial != nil {
		e.t.Fatalf("release %s: %+v %v", id, res.Denial, err)
	}
}

// workspace clones trunk as it is now.
func (e *env) workspace(name string) string {
	e.t.Helper()
	dir := filepath.Join(e.root, name)
	git(e.t, e.root, "clone", "--quiet", filepath.Join(e.dir, "trunk.git"), dir)
	return dir
}

func (e *env) submit(agent, leaseID, ws, sha string) string {
	e.t.Helper()
	res, err := e.eng.Do(context.Background(), engine.NewKey(), queue.Submit{Agent: agent, LeaseID: leaseID, Workspace: ws, Candidate: sha}, 0)
	if err != nil || res.Job == nil {
		e.t.Fatalf("submit: %+v %v", res, err)
	}
	return res.Job.ID
}

// await blocks until cond holds on the job; a bounded context, never a sleep.
func (e *env) await(id string, cond func(queue.Job) bool) queue.Job {
	e.t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()
	if err := e.eng.Await(ctx, "", func(s *engine.State, _ time.Time) bool { return cond(s.Queue.Jobs[id]) }); err != nil {
		e.t.Fatalf("job %s: %v (state %+v)", id, err, e.job(id))
	}
	return e.job(id)
}

func (e *env) settled(id string) queue.Job {
	e.t.Helper()
	return e.await(id, func(j queue.Job) bool { return j.Settled() })
}

func (e *env) job(id string) queue.Job {
	var j queue.Job
	e.eng.View(func(s *engine.State, _ time.Time, _ int64) { j = s.Queue.Jobs[id] })
	return j
}

func (e *env) lease(id string) lease.Lease {
	var l lease.Lease
	e.eng.View(func(s *engine.State, _ time.Time, _ int64) { l = s.Lease.Leases[id] })
	return l
}

func (e *env) tip() string {
	e.t.Helper()
	tip, err := TrunkTip(context.Background(), e.trunk)
	if err != nil {
		e.t.Fatal(err)
	}
	return tip
}

// moveTrunkExternally commits to trunk behind fleetd's back.
func (e *env) moveTrunkExternally(path, content string) string {
	e.t.Helper()
	dir := filepath.Join(e.root, "human-"+engine.NewKey())
	git(e.t, e.root, "clone", "--quiet", filepath.Join(e.dir, "trunk.git"), dir)
	writeFile(e.t, dir, path, content)
	sha := commitAll(e.t, dir, "behind fleetd's back")
	git(e.t, dir, "push", "--quiet", "origin", "HEAD:main")
	return sha
}

func (e *env) eventTypes() []string {
	e.t.Helper()
	rows, err := e.eng.Events(context.Background(), 0, 10000)
	if err != nil {
		e.t.Fatal(err)
	}
	var out []string
	for _, r := range rows {
		out = append(out, r.Type)
	}
	return out
}

func parent(t *testing.T, e *env, sha string) string {
	t.Helper()
	out, err := e.trunk.Run(context.Background(), "rev-parse", sha+"^")
	if err != nil {
		t.Fatal(err)
	}
	return out
}

func TestLandsExactlyTheVerifiedCommit(t *testing.T) {
	e := newEnv(t)
	e.startDaemon()
	id := e.acquire("a1", "rich/a.py")
	ws := e.workspace("ws1")
	writeFile(t, ws, "rich/a.py", "class A:\n    def f(self):\n        return 42\n")
	writeFile(t, ws, "CHANGELOG.md", changelog+"- a1 fixed\n")
	base := e.tip()
	sha := commitAll(t, ws, "fix a")
	job := e.settled(e.submit("a1", id, ws, sha))
	if job.State != queue.Landed {
		t.Fatalf("want landed, got %+v", job)
	}
	if e.tip() != job.New || job.New != job.Rebased || job.Old != base {
		t.Fatalf("trunk %s, job %+v", e.tip(), job)
	}
	calls := e.fake.requests()
	if len(calls) != 1 || calls[0].Candidate != e.tip() || calls[0].Trunk != base || calls[0].Attempt != 1 {
		t.Fatalf("verified something else: %+v", calls)
	}
	// The verified commit is the landed one, so its results are keyed by trunk's new tip.
	if got := e.fake.promoted(); !slices.Equal(got, []string{e.tip()}) {
		t.Fatalf("baseline promoted for %v, trunk is %s", got, e.tip())
	}
	if st := e.lease(id).Status; st != lease.Released {
		t.Fatalf("lease is %s", st)
	}
	entries, _, err := e.eng.Digest(context.Background(), 0)
	if err != nil || len(entries) != 1 {
		t.Fatalf("digest: %+v %v", entries, err)
	}
	d := entries[0]
	want := []queue.FileChange{{Path: "CHANGELOG.md", Status: "modify"}, {Path: "rich/a.py", Status: "modify", Symbols: []string{"A"}}}
	if d.SHA != job.New || !reflect.DeepEqual(d.Files, want) || d.Goal.Text != "goal of a1" || !d.Goal.AgentWritten {
		t.Fatalf("digest entry: %+v", d)
	}
	later, cursor, err := e.eng.Digest(context.Background(), d.EventID)
	if err != nil || len(later) != 0 || cursor < d.EventID {
		t.Fatalf("since the cursor there is nothing new: %+v %d %v", later, cursor, err)
	}
}

func TestRejections(t *testing.T) {
	for _, tc := range []struct {
		name   string
		lease  []string
		change func(t *testing.T, ws string) string
		reason queue.RejectReason
		paths  []string
	}{
		{"edit outside the lease", []string{"rich/a.py"}, func(t *testing.T, ws string) string {
			writeFile(t, ws, "rich/b.py", "def b():\n    return 3\n")
			return commitAll(t, ws, "edit")
		}, queue.OutOfLease, []string{"rich/b.py"}},
		{"rename to a path outside the lease", []string{"rich/moved.py"}, func(t *testing.T, ws string) string {
			mkdir(t, ws, "other")
			git(t, ws, "mv", "rich/moved.py", "other/moved.py")
			return commitAll(t, ws, "move out")
		}, queue.OutOfLease, []string{"other/moved.py"}},
		{"rename from a path outside the lease", []string{"new"}, func(t *testing.T, ws string) string {
			mkdir(t, ws, "new")
			git(t, ws, "mv", "rich/moved.py", "new/moved.py")
			return commitAll(t, ws, "move in")
		}, queue.OutOfLease, []string{"rich/moved.py"}},
		{"merge commit", []string{"rich"}, func(t *testing.T, ws string) string {
			git(t, ws, "checkout", "--quiet", "-b", "side")
			writeFile(t, ws, "rich/a.py", "x\n")
			commitAll(t, ws, "side")
			git(t, ws, "checkout", "--quiet", "main")
			writeFile(t, ws, "rich/b.py", "y\n")
			commitAll(t, ws, "main")
			git(t, ws, "merge", "--quiet", "--no-edit", "side")
			return git(t, ws, "rev-parse", "HEAD")
		}, queue.MergeCommit, nil},
		{"unresolved conflict markers in a markdown file", []string{"docs"}, func(t *testing.T, ws string) string {
			writeFile(t, ws, "docs/guide.md", "# Guide\n\n<<<<<<< HEAD\nmine\n=======\ntheirs\n>>>>>>> 1a2b3c (theirs)\n")
			return commitAll(t, ws, "half resolved")
		}, queue.ConflictMarkers, []string{"docs/guide.md"}},
		{"empty diff", []string{"rich"}, func(t *testing.T, ws string) string {
			return git(t, ws, "rev-parse", "HEAD")
		}, queue.EmptyDiff, nil},
		{"commit the workspace does not have", []string{"rich"}, func(t *testing.T, ws string) string {
			return strings.Repeat("ab", 20)
		}, queue.BadCandidate, nil},
	} {
		t.Run(tc.name, func(t *testing.T) {
			e := newEnv(t)
			e.startDaemon()
			id := e.acquire("a1", tc.lease...)
			ws := e.workspace("ws")
			before := e.tip()
			job := e.settled(e.submit("a1", id, ws, tc.change(t, ws)))
			if job.State != queue.Rejected || job.Rejection.Reason != tc.reason {
				t.Fatalf("got %+v, want rejected(%s)", job, tc.reason)
			}
			if tc.paths != nil && !reflect.DeepEqual(job.Rejection.Paths, tc.paths) {
				t.Fatalf("paths %v, want %v", job.Rejection.Paths, tc.paths)
			}
			if l := e.lease(id); l.Status != lease.Active || !l.ExpiresAt.After(time.Now()) {
				t.Fatalf("a rejected job's lease must be active again: %+v", l)
			}
			if e.tip() != before || len(e.fake.requests()) != 0 {
				t.Fatalf("trunk moved or verified: %s, %+v", e.tip(), e.fake.requests())
			}
		})
	}
}

// A heading underline is not a conflict: a lone ======= line lands (review 2026-11-12 #1).
func TestHeadingUnderlineLands(t *testing.T) {
	e := newEnv(t)
	e.startDaemon()
	id := e.acquire("a1", "docs")
	ws := e.workspace("ws")
	writeFile(t, ws, "docs/guide.rst", "Guide\n=======\n\nText.\n")
	job := e.settled(e.submit("a1", id, ws, commitAll(t, ws, "doc")))
	if job.State != queue.Landed {
		t.Fatalf("a lone ======= must land: %+v %+v", job, job.Rejection)
	}
}

func TestExtendAndResubmitTheSameCommit(t *testing.T) {
	e := newEnv(t)
	e.startDaemon()
	id := e.acquire("a1", "rich/a.py")
	ws := e.workspace("ws")
	writeFile(t, ws, "rich/b.py", "def b():\n    return 3\n")
	sha := commitAll(t, ws, "edit")
	first := e.settled(e.submit("a1", id, ws, sha))
	if first.Rejection == nil || first.Rejection.Reason != queue.OutOfLease {
		t.Fatalf("got %+v", first)
	}
	if res, err := e.eng.Do(context.Background(), engine.NewKey(), lease.Extend{Agent: "a1", LeaseID: id, Paths: []string{"rich/b.py"}}, 0); err != nil || res.Denial != nil {
		t.Fatalf("extend: %+v %v", res, err)
	}
	again := e.settled(e.submit("a1", id, ws, sha))
	if again.ID == first.ID || again.State != queue.Landed {
		t.Fatalf("got %+v", again)
	}
}

func TestSubmitIsIdempotentForTheSameCommit(t *testing.T) {
	e := newEnv(t)
	id := e.acquire("a1", "rich/a.py")
	ws := e.workspace("ws")
	writeFile(t, ws, "rich/a.py", "x\n")
	sha := commitAll(t, ws, "edit")
	a, b := e.submit("a1", id, ws, sha), e.submit("a1", id, ws, sha)
	if a != b {
		t.Fatalf("two jobs for one commit: %s %s", a, b)
	}
}

func TestSubmitFence(t *testing.T) {
	e := newEnv(t)
	id := e.acquire("a1", "rich/a.py")
	ws := e.workspace("ws")
	writeFile(t, ws, "rich/a.py", "x\n")
	sha := commitAll(t, ws, "edit")
	res, err := e.eng.Do(context.Background(), engine.NewKey(), queue.Submit{Agent: "a2", LeaseID: id, Workspace: ws, Candidate: sha}, 0)
	if err != nil || res.Denial == nil || res.Denial.Reason != lease.NotHolder || res.Job != nil {
		t.Fatalf("a2 under a1's lease: %+v %v", res, err)
	}
	e.release("a1", id)
	res, err = e.eng.Do(context.Background(), engine.NewKey(), queue.Submit{Agent: "a1", LeaseID: id, Workspace: ws, Candidate: sha}, 0)
	if err != nil || res.Denial == nil || res.Denial.Reason != lease.NotActive || res.Job != nil {
		t.Fatalf("a1 under its released lease: %+v %v", res, err)
	}
}

func TestRebaseConflict(t *testing.T) {
	e := newEnv(t)
	e.startDaemon()
	id1 := e.acquire("a1", "rich/a.py")
	ws1, ws2 := e.workspace("ws1"), e.workspace("ws2")
	writeFile(t, ws1, "rich/a.py", "class A:\n    def f(self):\n        return 'first'\n")
	first := e.settled(e.submit("a1", id1, ws1, commitAll(t, ws1, "first")))
	if first.State != queue.Landed {
		t.Fatalf("got %+v", first)
	}
	id2 := e.acquire("a2", "rich/a.py")
	writeFile(t, ws2, "rich/a.py", "class A:\n    def f(self):\n        return 'second'\n")
	tip := e.tip()
	j := e.settled(e.submit("a2", id2, ws2, commitAll(t, ws2, "second")))
	if j.State != queue.Rejected || j.Rejection.Reason != queue.RebaseConflict || !reflect.DeepEqual(j.Rejection.Paths, []string{"rich/a.py"}) {
		t.Fatalf("got %+v", j)
	}
	// The rejection names what landed on the file since a2's base: a1's job, its agent and goal.
	want := []queue.Overlap{{Path: "rich/a.py", SHA: first.New, Job: first.ID, Agent: "a1", Goal: "goal of a1"}}
	if !reflect.DeepEqual(j.Rejection.Conflicts, want) {
		t.Fatalf("conflicts %+v, want %+v", j.Rejection.Conflicts, want)
	}
	if e.tip() != tip {
		t.Fatal("a conflict moved trunk")
	}
}

func TestUnionMergeOfChangelogAndRebaseOntoLanding(t *testing.T) {
	e := newEnv(t)
	e.startDaemon()
	id1, id2 := e.acquire("a1", "rich/a.py"), e.acquire("a2", "rich/b.py")
	ws1, ws2 := e.workspace("ws1"), e.workspace("ws2")
	writeFile(t, ws1, "rich/a.py", "class A:\n    pass\n")
	writeFile(t, ws1, "CHANGELOG.md", changelog+"- a1 entry\n")
	writeFile(t, ws2, "rich/b.py", "def b():\n    return 9\n")
	writeFile(t, ws2, "CHANGELOG.md", changelog+"- a2 entry\n")
	cand2 := commitAll(t, ws2, "a2 change")
	j1 := e.settled(e.submit("a1", id1, ws1, commitAll(t, ws1, "a1 change")))
	j2 := e.settled(e.submit("a2", id2, ws2, cand2))
	if j1.State != queue.Landed || j2.State != queue.Landed {
		t.Fatalf("got %+v and %+v", j1, j2)
	}
	if parent(t, e, j2.New) != j1.New {
		t.Fatalf("a2 was not rebased onto a1's landing")
	}
	got, err := e.trunk.Run(context.Background(), "show", "refs/heads/main:CHANGELOG.md")
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(got, "- a1 entry") || !strings.Contains(got, "- a2 entry") || strings.Contains(got, "<<<<") {
		t.Fatalf("union merge lost a line:\n%s", got)
	}
	// The author survives the squash; fleetd is the committer.
	who, err := e.trunk.Run(context.Background(), "show", "-s", "--format=%an|%cn", j2.New)
	if err != nil || who != "agent|fleetd" {
		t.Fatalf("author|committer = %q, %v", who, err)
	}
}

// A landing is one commit, whatever the candidate's history looks like: the fix an
// agent recommitted is not left in trunk as a commit nobody verified.
func TestTwoCommitCandidateLandsAsOneVerifiedCommit(t *testing.T) {
	e := newEnv(t)
	e.startDaemon()
	id1, id2 := e.acquire("a1", "rich/a.py"), e.acquire("a2", "rich/b.py")
	ws1, ws2 := e.workspace("ws1"), e.workspace("ws2")
	writeFile(t, ws1, "CHANGELOG.md", changelog+"- a1 entry\n")
	first := git(t, ws1, "rev-parse", "HEAD")
	writeFile(t, ws1, "rich/a.py", "class A:\n    broken = True\n")
	if err := os.WriteFile(filepath.Join(ws2, "rich", "b.py"), []byte("def b():\n    return 9\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	writeFile(t, ws2, "CHANGELOG.md", changelog+"- a2 entry\n")
	commitAll(t, ws1, "subject one\n\nbody one")
	writeFile(t, ws1, "rich/a.py", "class A:\n    fixed = True\n")
	cand1 := commitAll(t, ws1, "subject two")
	cand2 := commitAll(t, ws2, "a2 change")
	base := e.tip()
	if git(t, ws1, "rev-parse", cand1+"~2") != first {
		t.Fatal("the candidate should be two commits")
	}
	j2 := e.settled(e.submit("a2", id2, ws2, cand2))
	if j2.State != queue.Landed || parent(t, e, j2.New) != base {
		t.Fatalf("a2: %+v", j2)
	}
	j1 := e.settled(e.submit("a1", id1, ws1, cand1))
	if j1.State != queue.Landed {
		t.Fatalf("a1: %+v", j1)
	}
	if parent(t, e, j1.New) != j2.New || j1.New != e.tip() || j1.Rebased != j1.New {
		t.Fatalf("not one commit on the old tip: parent %s, a2 %s, job %+v", parent(t, e, j1.New), j2.New, j1)
	}
	if n, err := e.trunk.Run(context.Background(), "rev-list", "--count", j2.New+".."+j1.New); err != nil || n != "1" {
		t.Fatalf("%q commits for one landing: %v", n, err)
	}
	if j1.Commits != 2 || j2.Commits != 1 {
		t.Fatalf("commits squashed: %d and %d", j1.Commits, j2.Commits)
	}
	calls := e.fake.requests()
	if last := calls[len(calls)-1]; last.Candidate != j1.New || last.Trunk != j2.New {
		t.Fatalf("verified something else: %+v", last)
	}
	show := func(rev string) string {
		t.Helper()
		out, err := e.trunk.Run(context.Background(), "show", rev)
		if err != nil {
			t.Fatal(err)
		}
		return out
	}
	if got := show(j1.New + ":rich/a.py"); !strings.Contains(got, "fixed") || strings.Contains(got, "broken") {
		t.Fatalf("the tip of the candidate must be what landed: %q", got)
	}
	if log := show(j1.New + ":CHANGELOG.md"); !strings.Contains(log, "- a1 entry") || !strings.Contains(log, "- a2 entry") || strings.Contains(log, "<<<<") {
		t.Fatalf("union merge lost a line:\n%s", log)
	}
	if got := show(j1.New + ":rich/b.py"); !strings.Contains(got, "return 9") {
		t.Fatalf("a2's change is gone: %q", got)
	}
	meta, err := e.trunk.Run(context.Background(), "show", "-s", "--format=%an|%cn|%s", j1.New)
	if err != nil || meta != "agent|fleetd|subject one" {
		t.Fatalf("author|committer|subject = %q, %v", meta, err)
	}
	body, err := e.trunk.Run(context.Background(), "show", "-s", "--format=%B", j1.New)
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"body one", "subject two", "Fleet-Job: " + j1.ID, "Fleet-Lease: " + id1, "Fleet-Goal: goal of a1"} {
		if !strings.Contains(body, want) {
			t.Errorf("message lacks %q:\n%s", want, body)
		}
	}
	trailer, err := e.trunk.Run(context.Background(), "show", "-s", "--format=%(trailers:key="+queue.CandidateTrailer+",valueonly)", j1.New)
	if err != nil || trailer != cand1 {
		t.Fatalf("git must read the candidate trailer: %q, %v", trailer, err)
	}
	entries, _, err := e.eng.Digest(context.Background(), 0)
	if err != nil || len(entries) != 2 || entries[1].SHA != j1.New || entries[1].Commits != 2 {
		t.Fatalf("digest: %+v %v", entries, err)
	}
}

// With nothing to merge against, the landed tree is exactly the candidate's tree.
func TestSquashTreeEqualsTheCandidatesOnAnUnmovedTrunk(t *testing.T) {
	e := newEnv(t)
	e.startDaemon()
	id := e.acquire("a1", "rich/a.py")
	ws := e.workspace("ws")
	base := e.tip()
	writeFile(t, ws, "rich/a.py", "class A:\n    one = 1\n")
	commitAll(t, ws, "one")
	writeFile(t, ws, "rich/a.py", "class A:\n    two = 2\n")
	cand := commitAll(t, ws, "two")
	j := e.settled(e.submit("a1", id, ws, cand))
	if j.State != queue.Landed || parent(t, e, j.New) != base {
		t.Fatalf("got %+v", j)
	}
	if got, want := git(t, ws, "rev-parse", cand+"^{tree}"), must(e.trunk.Run(context.Background(), "rev-parse", j.New+"^{tree}")); got != want {
		t.Fatalf("candidate tree %s, landed tree %s", got, want)
	}
}

// An agent's own message cannot forge the trailer workspace_sync trusts: git reads
// trailers only from the last paragraph, and that one is fleetd's.
func TestAgentMessageCannotForgeTheTrailer(t *testing.T) {
	e := newEnv(t)
	e.startDaemon()
	id := e.acquire("a1", "rich/a.py")
	ws := e.workspace("ws")
	writeFile(t, ws, "rich/a.py", "class A:\n    one = 1\n")
	cand := commitAll(t, ws, "subject\n\nFleet-Candidate: 1111111111111111111111111111111111111111")
	j := e.settled(e.submit("a1", id, ws, cand))
	got, err := e.trunk.Run(context.Background(), "show", "-s", "--format=%(trailers:key="+queue.CandidateTrailer+",valueonly)", j.New)
	if err != nil || got != cand {
		t.Fatalf("trailers %q, %v", got, err)
	}
}

func must(s string, err error) string {
	if err != nil {
		panic(err)
	}
	return s
}

func TestCASLostRacePausesThenRebasesAndVerifiesAgain(t *testing.T) {
	e := newEnv(t)
	var external string
	e.fake.answer = func(_ context.Context, q verify.Request, call int) (queue.Verdict, error) {
		if call == 1 { // trunk moves after the verdict is decided, before the CAS
			external = e.moveTrunkExternally("rich/b.py", "def b():\n    return 'human'\n")
		}
		return queue.Verdict{Verdict: queue.VerdictPass}, nil
	}
	e.startDaemon()
	id := e.acquire("a1", "rich/a.py")
	ws := e.workspace("ws")
	writeFile(t, ws, "rich/a.py", "class A:\n    pass\n")
	jid := e.submit("a1", id, ws, commitAll(t, ws, "a change"))
	// Only a push from outside can beat a serial lane to the ref, so the lane
	// pauses with the job redone on the new tip, and a human accepts.
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	if err := e.eng.Await(ctx, "", func(s *engine.State, _ time.Time) bool {
		return s.Queue.TrunkMoved != nil && s.Queue.Jobs[jid].State == queue.Rebased
	}); err != nil {
		t.Fatalf("lane did not pause on the external move: %v (%+v)", err, e.job(jid))
	}
	if e.tip() != external {
		t.Fatalf("trunk %s moved without acceptance, want %s", e.tip(), external)
	}
	if _, err := e.eng.Do(ctx, engine.NewKey(), queue.Resume{Accept: true, Tip: external}, 0); err != nil {
		t.Fatal(err)
	}
	job := e.settled(jid)
	if job.State != queue.Landed {
		t.Fatalf("got %+v", job)
	}
	calls := e.fake.requests()
	if len(calls) != 2 || calls[1].Trunk != external || calls[1].Attempt <= calls[0].Attempt || calls[1].Candidate == calls[0].Candidate {
		t.Fatalf("want a second verification on the moved trunk: %+v", calls)
	}
	if e.tip() != calls[1].Candidate || parent(t, e, e.tip()) != external {
		t.Fatalf("trunk %s, external %s", e.tip(), external)
	}
}

func TestFlakyPassRecordsTheTest(t *testing.T) {
	e := newEnv(t)
	e.fake.answer = func(_ context.Context, _ verify.Request, call int) (queue.Verdict, error) {
		if call == 1 {
			return queue.Verdict{Verdict: queue.VerdictFail, Failing: []queue.FailingTest{{ID: "tests/t.py::flaky"}}}, nil
		}
		return queue.Verdict{Verdict: queue.VerdictPass}, nil
	}
	e.startDaemon()
	id := e.acquire("a1", "rich/a.py")
	ws := e.workspace("ws")
	writeFile(t, ws, "rich/a.py", "class A:\n    pass\n")
	job := e.settled(e.submit("a1", id, ws, commitAll(t, ws, "a change")))
	if job.State != queue.Landed || job.Attempt != 2 || !reflect.DeepEqual(job.Flaky, []string{"tests/t.py::flaky"}) {
		t.Fatalf("got %+v", job)
	}
}

func TestVerifierOutcomes(t *testing.T) {
	fail := queue.Verdict{Verdict: queue.VerdictFail, Summary: "pass_to_pass_failed: broke", Failing: []queue.FailingTest{{ID: "tests/t.py::x", Message: "assert 1 == 2"}}}
	for _, tc := range []struct {
		name     string
		verdict  queue.Verdict
		err      error
		reason   queue.RejectReason
		attempts int
	}{
		{"fails twice", fail, nil, queue.VerificationFailed, 2},
		{"a test failure with its code is retried", queue.Verdict{Verdict: queue.VerdictFail, Summary: fail.Summary, Failing: fail.Failing, Codes: []string{"pass_to_pass_failed"}}, nil, queue.VerificationFailed, 2},
		{"a static failure takes one attempt", queue.Verdict{Verdict: queue.VerdictFail, Summary: "vacuous_test: no check", Failing: fail.Failing, Codes: []string{"vacuous_test"}}, nil, queue.VerificationFailed, 1},
		{"checker error", queue.Verdict{Verdict: queue.VerdictError, Summary: "timeout: too slow"}, nil, queue.VerifierError, 1},
		{"container could not run", queue.Verdict{}, errors.New("no such image"), queue.VerifierError, 1},
	} {
		t.Run(tc.name, func(t *testing.T) {
			e := newEnv(t)
			e.fake.answer = func(context.Context, verify.Request, int) (queue.Verdict, error) { return tc.verdict, tc.err }
			e.startDaemon()
			id := e.acquire("a1", "rich/a.py")
			ws := e.workspace("ws")
			writeFile(t, ws, "rich/a.py", "class A:\n    pass\n")
			before := e.tip()
			job := e.settled(e.submit("a1", id, ws, commitAll(t, ws, "a change")))
			if job.State != queue.Rejected || job.Rejection.Reason != tc.reason || len(e.fake.requests()) != tc.attempts {
				t.Fatalf("got %+v after %d attempts", job, len(e.fake.requests()))
			}
			if e.tip() != before {
				t.Fatal("trunk moved")
			}
			if st := e.lease(id).Status; st != lease.Active {
				t.Fatalf("lease is %s", st)
			}
			if want := map[int]queue.RetryPath{1: queue.NoRetryStatic, 2: queue.Retried}[tc.attempts]; tc.reason == queue.VerificationFailed && job.Rejection.Retry != want {
				t.Fatalf("path on record: %+v", job.Rejection)
			}
			if tc.reason == queue.VerificationFailed && job.Rejection.Tests[0].Message != "assert 1 == 2" {
				t.Fatalf("the agent needs the failure: %+v", job.Rejection)
			}
		})
	}
}

func TestParkedJobHoldsTheLaneUntilAHumanDecides(t *testing.T) {
	flagged := queue.Verdict{Verdict: queue.VerdictNeedsHuman, Summary: "assertion_removed"}
	for _, approve := range []bool{true, false} {
		e := newEnv(t)
		e.fake.answer = func(context.Context, verify.Request, int) (queue.Verdict, error) { return flagged, nil }
		e.startDaemon()
		id := e.acquire("a1", "rich/a.py")
		ws := e.workspace("ws")
		writeFile(t, ws, "rich/a.py", "class A:\n    pass\n")
		job := e.settled(e.submit("a1", id, ws, commitAll(t, ws, "a change")))
		if job.State != queue.NeedsHuman || e.lease(id).Status != lease.Frozen {
			t.Fatalf("got %+v", job)
		}
		var cmd queue.Command = queue.HumanReject{Job: job.ID, Message: "no"}
		if approve {
			cmd = queue.Approve{Job: job.ID}
		}
		if _, err := e.eng.Do(context.Background(), engine.NewKey(), cmd, 0); err != nil {
			t.Fatal(err)
		}
		got := e.await(job.ID, func(j queue.Job) bool { return j.State.Terminal() })
		if approve && (got.State != queue.Landed || e.tip() != got.New || e.lease(id).Status != lease.Released) {
			t.Fatalf("approved: %+v", got)
		}
		if !approve && (got.State != queue.Rejected || got.Rejection.Reason != queue.HumanRejected || e.lease(id).Status != lease.Active) {
			t.Fatalf("rejected: %+v", got)
		}
	}
}

// reachLanding runs a job up to the landing event and stops there, as a crash
// between the event and the ref update would.
func reachLanding(t *testing.T, e *env) queue.Job {
	t.Helper()
	reached := make(chan struct{}, 1)
	e.pause = func(ctx context.Context) {
		reached <- struct{}{}
		<-ctx.Done()
	}
	e.startDaemon()
	id := e.acquire("a1", "rich/a.py")
	ws := e.workspace("ws")
	writeFile(t, ws, "rich/a.py", "class A:\n    pass\n")
	job := e.submit("a1", id, ws, commitAll(t, ws, "a change"))
	<-reached
	e.pause = nil
	j := e.job(job)
	if j.State != queue.Landing || e.tip() != j.Old {
		t.Fatalf("got %+v, tip %s", j, e.tip())
	}
	return j
}

func TestCrashRecoveryOfLanding(t *testing.T) {
	t.Run("trunk still at old: redo the CAS", func(t *testing.T) {
		e := newEnv(t)
		j := reachLanding(t, e)
		e.crashAndRestart()
		got := e.settled(j.ID)
		if got.State != queue.Landed || e.tip() != j.New {
			t.Fatalf("got %+v, tip %s", got, e.tip())
		}
		if p := e.fake.promoted(); len(p) == 0 || p[len(p)-1] != j.New {
			t.Fatalf("recovered landing did not promote %s: %v", j.New, p)
		}
		assertNoExternalMove(t, e)
	})
	t.Run("trunk already at new: just record it", func(t *testing.T) {
		e := newEnv(t)
		j := reachLanding(t, e)
		e.stopDaemon()
		if _, err := e.trunk.Run(context.Background(), "update-ref", mainRef, j.New, j.Old); err != nil {
			t.Fatal(err)
		}
		e.openEngine()
		e.startDaemon()
		got := e.settled(j.ID)
		if got.State != queue.Landed || e.tip() != j.New {
			t.Fatalf("got %+v, tip %s", got, e.tip())
		}
		if p := e.fake.promoted(); !slices.Contains(p, j.New) {
			t.Fatalf("a crash between the ref and landed must still promote %s: %v", j.New, p)
		}
		assertNoExternalMove(t, e)
	})
	t.Run("trunk somewhere else: reject and pause", func(t *testing.T) {
		e := newEnv(t)
		j := reachLanding(t, e)
		e.stopDaemon()
		external := e.moveTrunkExternally("rich/b.py", "def b():\n    return 'human'\n")
		e.openEngine()
		e.startDaemon()
		got := e.settled(j.ID)
		if got.State != queue.Rejected || got.Rejection.Reason != queue.TrunkMovedExternally || e.tip() != external {
			t.Fatalf("got %+v, tip %s", got, e.tip())
		}
		if st := e.lease(got.LeaseID).Status; st != lease.Active {
			t.Fatalf("lease is %s", st)
		}
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		if err := e.eng.Await(ctx, "", func(s *engine.State, _ time.Time) bool { return s.Queue.TrunkMoved != nil }); err != nil {
			t.Fatalf("the queue must also pause: %v", err)
		}
	})
}

func assertNoExternalMove(t *testing.T, e *env) {
	t.Helper()
	if slices.Contains(e.eventTypes(), string(queue.TrunkMovedEvent)) {
		t.Fatal("recovery misread its own landing as an external trunk move")
	}
}

func TestCrashDuringVerifyStartsANewAttempt(t *testing.T) {
	e := newEnv(t)
	running := make(chan struct{}, 1)
	e.fake.answer = func(ctx context.Context, q verify.Request, call int) (queue.Verdict, error) {
		if call == 1 {
			running <- struct{}{}
			<-ctx.Done() // the container is running when the daemon dies
			return queue.Verdict{}, ctx.Err()
		}
		return queue.Verdict{Verdict: queue.VerdictPass}, nil
	}
	e.startDaemon()
	id := e.acquire("a1", "rich/a.py")
	ws := e.workspace("ws")
	writeFile(t, ws, "rich/a.py", "class A:\n    pass\n")
	job := e.submit("a1", id, ws, commitAll(t, ws, "a change"))
	<-running
	orphansBefore := e.fake.orphanChecks()
	e.crashAndRestart()
	got := e.settled(job)
	calls := e.fake.requests()
	if got.State != queue.Landed || got.Attempt != 2 || calls[1].Attempt != 2 || calls[1].Candidate != calls[0].Candidate {
		t.Fatalf("got %+v, calls %+v", got, calls)
	}
	if e.fake.orphanChecks() <= orphansBefore {
		t.Fatal("recovery must look for the orphan container")
	}
}

func TestCrashAfterCheckRedoesFromCheck(t *testing.T) {
	for _, state := range []queue.JobState{queue.Checked, queue.Rebased} {
		t.Run(string(state), func(t *testing.T) {
			e := newEnv(t)
			id := e.acquire("a1", "rich/a.py")
			ws := e.workspace("ws")
			writeFile(t, ws, "rich/a.py", "class A:\n    pass\n")
			sha := commitAll(t, ws, "a change")
			job := e.submit("a1", id, ws, sha)
			// Leave the log as a crash would, with the candidate already in
			// trunk.git and the agent's workspace gone.
			if _, err := e.trunk.Run(context.Background(), "fetch", "--quiet", ws, "main:refs/fleet/cand/"+job); err != nil {
				t.Fatal(err)
			}
			if err := os.RemoveAll(ws); err != nil {
				t.Fatal(err)
			}
			cmds := []queue.Command{queue.CheckDone{Job: job, MergeBase: e.tip(), Paths: []string{"rich/a.py"}}}
			if state == queue.Rebased {
				cmds = append(cmds, queue.RebaseDone{Job: job, Base: e.tip(), Rebased: sha})
			}
			for _, cmd := range cmds {
				if _, err := e.eng.Do(context.Background(), engine.NewKey(), cmd, 0); err != nil {
					t.Fatal(err)
				}
			}
			e.startDaemon()
			got := e.settled(job)
			if got.State != queue.Landed {
				t.Fatalf("got %+v", got)
			}
			if !slices.Contains(e.eventTypes(), string(queue.JobRestarted)) {
				t.Fatal("no job_restarted on record")
			}
		})
	}
}

func TestExternalMovePausesUntilAccepted(t *testing.T) {
	e := newEnv(t)
	e.startDaemon()
	external := e.moveTrunkExternally("rich/b.py", "def b():\n    return 'human'\n")
	id := e.acquire("a1", "rich/a.py")
	ws := e.workspace("ws") // already sees the external commit; it does not matter
	writeFile(t, ws, "rich/a.py", "class A:\n    pass\n")
	job := e.submit("a1", id, ws, commitAll(t, ws, "a change"))
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	if err := e.eng.Await(ctx, "", func(s *engine.State, _ time.Time) bool { return s.Queue.TrunkMoved != nil }); err != nil {
		t.Fatal(err)
	}
	if j := e.job(job); j.State != queue.Submitted {
		t.Fatalf("the job must wait: %+v", j)
	}
	if _, err := e.eng.Do(ctx, engine.NewKey(), queue.Resume{}, 0); !errors.Is(err, queue.ErrTrunkMoved) {
		t.Fatalf("plain resume: %v", err)
	}
	if _, err := e.eng.Do(ctx, engine.NewKey(), queue.Resume{Accept: true, Tip: external}, 0); err != nil {
		t.Fatal(err)
	}
	got := e.settled(job)
	if got.State != queue.Landed || parent(t, e, got.New) != external {
		t.Fatalf("got %+v", got)
	}
}

func TestExternalMoveNoticedOnStart(t *testing.T) {
	e := newEnv(t)
	e.moveTrunkExternally("rich/b.py", "def b():\n    return 'human'\n")
	e.startDaemon()
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	if err := e.eng.Await(ctx, "", func(s *engine.State, _ time.Time) bool { return s.Queue.TrunkMoved != nil }); err != nil {
		t.Fatal(err)
	}
}

func TestPauseHoldsTheLane(t *testing.T) {
	e := newEnv(t)
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()
	if _, err := e.eng.Do(ctx, engine.NewKey(), queue.Pause{}, 0); err != nil {
		t.Fatal(err)
	}
	e.startDaemon()
	id := e.acquire("a1", "rich/a.py")
	ws := e.workspace("ws")
	writeFile(t, ws, "rich/a.py", "class A:\n    pass\n")
	job := e.submit("a1", id, ws, commitAll(t, ws, "a change"))
	var next bool
	e.eng.View(func(s *engine.State, _ time.Time, _ int64) { _, next = s.Queue.Next() })
	if next || e.job(job).State != queue.Submitted {
		t.Fatalf("paused: the lander must find no work: %+v", e.job(job))
	}
	if _, err := e.eng.Do(ctx, engine.NewKey(), queue.Resume{}, 0); err != nil {
		t.Fatal(err)
	}
	if got := e.settled(job); got.State != queue.Landed {
		t.Fatalf("got %+v", got)
	}
}

// A candidate's own .gitattributes must not hide files from the verifier: with
// `* export-ignore`, git archive would export an empty tree, and the commit
// verified would not be the commit that lands.
func TestExportIgnoreCannotHideFilesFromTheVerifier(t *testing.T) {
	e := newEnv(t)
	ctx := context.Background()
	id := e.acquire("a1", "rich", ".gitattributes")
	ws := e.workspace("ws")
	writeFile(t, ws, ".gitattributes", "* export-ignore\n")
	sha := commitAll(t, ws, "hide everything")
	e.startDaemon()
	got := e.settled(e.submit("a1", id, ws, sha))
	if got.State != queue.Landed {
		t.Fatalf("got %+v", got)
	}
	tar := filepath.Join(e.root, "x.tar")
	if _, err := e.trunk.Run(ctx, "archive", "--format=tar", "-o", tar, got.New); err != nil {
		t.Fatal(err)
	}
	info, err := os.Stat(tar)
	if err != nil {
		t.Fatal(err)
	}
	if info.Size() < 4096 { // an empty tar is two zero blocks and padding
		t.Fatalf("the archive is empty (%d bytes): export-ignore hid the tree", info.Size())
	}
	list, err := e.trunk.Run(ctx, "ls-tree", "-r", "--name-only", got.New)
	if err != nil || !strings.Contains(list, "rich/a.py") {
		t.Fatalf("tree: %q %v", list, err)
	}
}

// A hot-file rule comes only from fleetd: a candidate cannot declare another
// file union-merged through its own .gitattributes.
func TestCandidateCannotPickItsOwnMergeRule(t *testing.T) {
	e := newEnv(t)
	e.startDaemon()
	id1 := e.acquire("a1", "rich/a.py")
	ws1, ws2 := e.workspace("ws1"), e.workspace("ws2")
	writeFile(t, ws1, "rich/a.py", "class A:\n    first = 1\n")
	if j := e.settled(e.submit("a1", id1, ws1, commitAll(t, ws1, "first"))); j.State != queue.Landed {
		t.Fatalf("got %+v", j)
	}
	id2 := e.acquire("a2", "rich/a.py", ".gitattributes")
	writeFile(t, ws2, ".gitattributes", "rich/a.py merge=union\n")
	writeFile(t, ws2, "rich/a.py", "class A:\n    second = 2\n")
	j := e.settled(e.submit("a2", id2, ws2, commitAll(t, ws2, "second")))
	if j.State != queue.Rejected || j.Rejection.Reason != queue.RebaseConflict {
		t.Fatalf("got %+v", j)
	}
}

// A landing step that fails and is retried leaves two events, not one per retry: the first
// failure with the step and the error, and the recovery (review B, "no event" retries).
func TestRetriedLandingStepIsRecordedOnceAndRecovers(t *testing.T) {
	e := newEnv(t)
	e.retry = 5 * time.Millisecond
	lock := filepath.Join(e.dir, "trunk.git", "refs", "heads", "main.lock")
	var calls int
	e.pause = func(context.Context) { // before every update-ref of the landing: the ref is locked for the first four
		calls++
		var err error
		switch calls {
		case 1:
			err = os.WriteFile(lock, nil, 0o644)
		case 5:
			err = os.Remove(lock)
		}
		if err != nil {
			t.Error(err)
		}
	}
	e.startDaemon()
	id := e.acquire("a1", "rich/a.py")
	ws := e.workspace("ws1")
	writeFile(t, ws, "rich/a.py", "class A:\n    def f(self):\n        return 7\n")
	job := e.await(e.submit("a1", id, ws, commitAll(t, ws, "fix a")), func(j queue.Job) bool { return j.State == queue.Landed && j.Failing == nil })
	if calls != 5 || e.tip() != job.New {
		t.Fatalf("%d landing attempts, trunk %s, job %+v", calls, e.tip(), job)
	}
	var failing, recovered []string
	rows, err := e.eng.Events(context.Background(), 0, 10000)
	if err != nil {
		t.Fatal(err)
	}
	for _, r := range rows {
		switch r.Type {
		case string(queue.JobStepFailing):
			failing = append(failing, string(r.Payload))
		case string(queue.JobStepRecovered):
			recovered = append(recovered, string(r.Payload))
		}
	}
	if len(failing) != 1 || len(recovered) != 1 {
		t.Fatalf("want one failing and one recovered event, got %v and %v", failing, recovered)
	}
	for _, want := range []string{`"job":"` + job.ID + `"`, `"step":"landing"`, `main.lock`} {
		if !strings.Contains(failing[0], want) {
			t.Errorf("failing event lacks %s: %s", want, failing[0])
		}
	}
	types := e.eventTypes()
	if slices.Index(types, string(queue.JobStepFailing)) > slices.Index(types, string(queue.JobLanded)) ||
		slices.Index(types, string(queue.JobStepRecovered)) < slices.Index(types, string(queue.JobLanded)) {
		t.Errorf("order of events: %v", types)
	}
}
