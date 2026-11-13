package api

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/eventlog"
	"github.com/rutts29/fleet/internal/gitx"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
)

// pairFix is a trunk with one 20-line file, and one workspace per agent cloned from it.
type pairFix struct {
	t        *testing.T
	dir      string
	trunk    string
	base     string
	ws       map[string]string
	s        *server
	eng      *engine.Engine
	log      *eventlog.Log
	evPath   string
	ctx      context.Context
	stopBack context.CancelFunc
	clock    atomic.Int64 // the telling limiter's clock, in unix nanoseconds: later moves it on
}

// later moves the telling limiter's clock past tellEvery, so an overlap that changed may be told again.
func (f *pairFix) later() { f.clock.Add(int64(tellEvery + time.Second)) }

func lines(edit map[int]string) string {
	var b strings.Builder
	for i := 1; i <= 20; i++ {
		l := fmt.Sprintf("line%02d", i)
		if e, ok := edit[i]; ok {
			l = e
		}
		b.WriteString(l + "\n")
	}
	return b.String()
}

// newPairFix makes agents with a workspace each. Its overlapper's own context is already
// ended, so no background pass runs: the test calls pass itself (back: a live one).
func newPairFix(t *testing.T, back bool, agents ...string) *pairFix {
	t.Helper()
	root := t.TempDir()
	f := &pairFix{t: t, dir: filepath.Join(root, ".fleet"), ws: map[string]string{}, ctx: context.Background()}
	f.trunk = filepath.Join(f.dir, "trunk.git")
	seed := filepath.Join(root, "seed")
	run(t, root, "init", "-q", "-b", "main", seed)
	put(t, seed, "calc.py", lines(nil))
	put(t, seed, "other.py", "x = 1\n")
	run(t, seed, "add", "-A")
	run(t, seed, "commit", "-qm", "seed")
	if err := os.MkdirAll(f.dir, 0o755); err != nil {
		t.Fatal(err)
	}
	run(t, root, "clone", "-q", "--bare", seed, f.trunk)
	f.base = run(t, seed, "rev-parse", "HEAD")
	for _, a := range agents {
		f.ws[a] = filepath.Join(root, "ws-"+a)
		run(t, root, "clone", "-q", f.trunk, f.ws[a])
	}
	f.evPath = filepath.Join(f.dir, "events.db")
	f.open()
	if err := engine.RecordTrunkInit(f.ctx, f.log, f.base, time.Now()); err != nil {
		t.Fatal(err)
	}
	f.open()
	for _, a := range agents {
		f.do(lease.Register{Agent: a, TokenSHA256: "h-" + a})
	}
	check, err := newWsChecker(f.dir)
	if err != nil {
		t.Fatal(err)
	}
	f.s = &server{e: f.eng, log: slog.New(slog.NewTextHandler(io.Discard, nil)), check: check, opts: Options{
		FleetDir:     f.dir,
		WorkspacesOf: func(a string) ([]string, error) { return []string{f.ws[a]}, nil },
		TrunkTip: func(ctx context.Context) (string, error) {
			return gitx.Repo{Dir: f.trunk}.Run(ctx, "rev-parse", "refs/heads/main")
		},
	}}
	octx, cancel := context.WithCancel(context.Background())
	if !back {
		cancel()
	}
	f.stopBack = cancel
	f.s.ov = newOverlapper(f.s, octx)
	f.clock.Store(time.Now().UnixNano())
	f.s.ov.now = func() time.Time { return time.Unix(0, f.clock.Load()) }
	f.s.ov.free = func(string) (int64, error) { return 1 << 40, nil } // the box's own disk is shared and nearly full: not this test's business
	t.Cleanup(func() { cancel(); f.s.ov.wg.Wait() })                  // before TempDir goes: no git outlives the test
	return f
}

// open (re)opens the log and replays it into a fresh engine, as a fleetd start does.
func (f *pairFix) open() {
	f.t.Helper()
	if f.log != nil {
		_ = f.log.Close()
	}
	var err error
	if f.log, err = eventlog.Open(f.ctx, f.evPath); err != nil {
		f.t.Fatal(err)
	}
	l := f.log
	f.t.Cleanup(func() { _ = l.Close() })
	if f.eng, err = engine.Open(f.ctx, f.log, lease.DefaultPolicy(), time.Now); err != nil {
		f.t.Fatal(err)
	}
	if f.s != nil {
		f.s.e = f.eng
	}
}

func (f *pairFix) do(cmd lease.Command) engine.Result {
	f.t.Helper()
	res, err := f.eng.Do(f.ctx, engine.NewKey(), cmd, 0)
	if err != nil {
		f.t.Fatal(err)
	}
	return res
}

func (f *pairFix) lease(agent, goal string, paths ...string) string {
	f.t.Helper()
	res := f.do(lease.Acquire{Agent: agent, Goal: goal, Paths: paths, Shared: true})
	if res.Lease == nil {
		f.t.Fatalf("acquire: %+v", res)
	}
	return res.Lease.ID
}

func (f *pairFix) edit(agent string, edit map[int]string, commit bool) {
	f.t.Helper()
	put(f.t, f.ws[agent], "calc.py", lines(edit))
	if commit {
		run(f.t, f.ws[agent], "commit", "-qam", "work of "+agent)
	}
}

// told runs one pass and returns what agent is told on its next call.
func (f *pairFix) told(agent string) []OverlapWarning {
	f.t.Helper()
	f.s.ov.pass(f.ctx)
	got, _ := f.s.ov.overlapsFor(f.ctx, agent, "call")
	return got
}

func (f *pairFix) count(typ lease.EventType) int {
	f.t.Helper()
	rows, err := f.eng.Events(f.ctx, 0, 10000)
	if err != nil {
		f.t.Fatal(err)
	}
	n := 0
	for _, r := range rows {
		if r.Type == string(typ) {
			n++
		}
	}
	return n
}

func TestOverlapTellsBothOnceEach(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	f.lease("a1", "rename line five", "calc.py")
	f.lease("a2", "fix line five", "calc.py")
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false) // uncommitted work counts
	f.edit("a2", map[int]string{5: "FIVE by a2"}, true)
	f.s.ov.pass(f.ctx)
	to1, _ := f.s.ov.overlapsFor(f.ctx, "a1", "call")
	to2, _ := f.s.ov.overlapsFor(f.ctx, "a2", "call")
	if len(to1) != 1 || len(to2) != 1 {
		t.Fatalf("each side is told one overlap: a1 %+v, a2 %+v", to1, to2)
	}
	w := to1[0]
	if w.Other != "a2" || !w.AgentWritten || w.State != "working" || w.Goal.Text != "fix line five" || !w.Goal.AgentWritten ||
		len(w.Files) != 1 || w.Files[0].Path != "calc.py" || w.Files[0].Their != "FIVE by a2" || w.Advice == "" {
		t.Fatalf("a1 is told a2's lines, goal and advice: %+v", w)
	}
	if to2[0].Other != "a1" || to2[0].Files[0].Their != "FIVE by a1" {
		t.Fatalf("a2 is told a1's lines: %+v", to2[0])
	}
	if again := f.told("a1"); len(again) != 0 {
		t.Fatalf("nothing new, nothing told: %+v", again)
	}
	if again := f.told("a2"); len(again) != 0 {
		t.Fatalf("nothing new, nothing told: %+v", again)
	}
	if n := f.count(lease.OverlapWarned); n != 2 {
		t.Fatalf("%d overlap_warned, want 2: one per agent told", n)
	}
}

func TestOverlapSameFileOtherLinesIsNone(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	f.edit("a1", map[int]string{2: "TWO by a1"}, true)
	f.edit("a2", map[int]string{18: "EIGHTEEN by a2"}, false)
	if got := f.told("a1"); len(got) != 0 {
		t.Fatalf("git merges these: no overlap, got %+v", got)
	}
	if got := f.told("a2"); len(got) != 0 {
		t.Fatalf("git merges these: no overlap, got %+v", got)
	}
	if n := f.count(lease.OverlapWarned); n != 0 {
		t.Fatalf("%d overlap_warned", n)
	}
}

// What makes an overlap news is the other side's colliding lines: an edit elsewhere in
// the file, by either side, is not; a new colliding block is.
func TestOverlapRepeatsOnlyWhenTheCollisionChanges(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false)
	f.edit("a2", map[int]string{5: "FIVE by a2"}, false)
	if len(f.told("a1")) != 1 {
		t.Fatal("setup: a1 is told")
	}
	f.edit("a2", map[int]string{5: "FIVE by a2", 15: "FIFTEEN by a2"}, false) // elsewhere: no collision there
	f.edit("a1", map[int]string{1: "ONE by a1", 5: "FIVE by a1, again"}, false)
	if got := f.told("a1"); len(got) != 0 {
		t.Fatalf("unrelated edits are not news: %+v", got)
	}
	f.edit("a1", map[int]string{1: "ONE by a1", 5: "FIVE by a1, again", 15: "FIFTEEN by a1"}, false) // a new collision
	if got := f.told("a1"); len(got) != 0 {
		t.Fatalf("news, but inside tellEvery of the last telling: held back, %+v", got)
	}
	f.later()
	got := f.told("a1")
	if len(got) != 1 || !strings.Contains(got[0].Files[0].Their, "FIFTEEN by a2") || got[0].HeldBack != 0 {
		t.Fatalf("a new colliding block is news, told after tellEvery (the held version is this one): %+v", got)
	}
}

// When the other side lands, the overlap is now with trunk: the same agent, told again,
// with what to do now.
func TestOverlapOtherSideLandingChangesTheMessage(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	f.lease("a1", "g1", "calc.py")
	id2 := f.lease("a2", "g2", "calc.py")
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false)
	f.edit("a2", map[int]string{5: "FIVE by a2"}, true)
	if got := f.told("a1"); len(got) != 1 || got[0].State != "working" {
		t.Fatalf("setup: %+v", got)
	}
	// a2 lands: its commit goes on trunk with the trailer the lander writes, and the log says so.
	cand := run(t, f.ws["a2"], "rev-parse", "HEAD")
	run(t, f.ws["a2"], "commit", "-q", "--amend", "-m", "work of a2\n\nFleet-Job: J1")
	landed := run(t, f.ws["a2"], "rev-parse", "HEAD")
	run(t, f.ws["a2"], "push", "-q", "origin", "HEAD:refs/heads/main")
	for _, cmd := range []queue.Command{
		queue.Submit{Agent: "a2", LeaseID: id2, Workspace: f.ws["a2"], Candidate: cand},
		queue.CheckDone{Job: "J1", MergeBase: f.base, Paths: []string{"calc.py"}},
		queue.RebaseDone{Job: "J1", Base: f.base, Rebased: landed, Commits: 1},
		queue.StartVerify{Job: "J1"},
		queue.VerifyDone{Job: "J1", Attempt: 1, Verdict: queue.Verdict{Verdict: queue.VerdictPass}},
		queue.LandDone{Job: "J1"},
	} {
		f.do(cmd)
	}
	got := f.told("a1")
	if len(got) != 1 || got[0].Other != "a2" || got[0].State != "landed" || got[0].Job != "J1" || got[0].Goal.Text != "g2" ||
		got[0].Files[0].Their != "FIVE by a2" || !strings.Contains(got[0].Advice, "workspace_sync") {
		t.Fatalf("a1 is told a2 landed on its lines, and to sync: %+v", got)
	}
	if again := f.told("a1"); len(again) != 0 {
		t.Fatalf("told once: %+v", again)
	}
	if got := f.told("a2"); len(got) != 0 {
		t.Fatalf("a2's landed work is no overlap for a2: %+v", got)
	}
}

// A finding from before trunk last moved is not delivered: the landing may settle it.
func TestOverlapFromBeforeALandingIsNotDelivered(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	id := f.lease("a1", "g1", "other.py")
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false)
	f.edit("a2", map[int]string{5: "FIVE by a2"}, false)
	f.s.ov.pass(f.ctx)
	put(t, f.ws["a1"], "other.py", "x = 2\n")
	run(t, f.ws["a1"], "commit", "-qm", "other", "--", "other.py")
	cand := run(t, f.ws["a1"], "rev-parse", "HEAD")
	f.do(queue.Submit{Agent: "a1", LeaseID: id, Workspace: f.ws["a1"], Candidate: cand})
	f.do(queue.CheckDone{Job: "J1", MergeBase: f.base, Paths: []string{"other.py"}})
	f.do(queue.RebaseDone{Job: "J1", Base: f.base, Rebased: cand, Commits: 1})
	f.do(queue.StartVerify{Job: "J1"})
	f.do(queue.VerifyDone{Job: "J1", Attempt: 1, Verdict: queue.Verdict{Verdict: queue.VerdictPass}})
	f.do(queue.LandDone{Job: "J1"})
	if got, _ := f.s.ov.overlapsFor(f.ctx, "a2", "call"); len(got) != 0 {
		t.Fatalf("delivered across a landing: %+v", got)
	}
}

// The told state is the log's: a restart replays it, and nothing is told twice.
func TestOverlapReplayEqualsLive(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false)
	f.edit("a2", map[int]string{5: "FIVE by a2"}, false)
	if len(f.told("a1")) != 1 || len(f.told("a2")) != 1 {
		t.Fatal("setup: both told")
	}
	var live map[string]map[string]string
	f.eng.View(func(st *engine.State, _ time.Time, _ int64) { live = clone2(st.Lease.Overlaps) })
	f.open() // a restart: a fresh engine from the same log
	var replayed map[string]map[string]string
	f.eng.View(func(st *engine.State, _ time.Time, _ int64) { replayed = clone2(st.Lease.Overlaps) })
	if len(live) != 2 || !reflect.DeepEqual(live, replayed) {
		t.Fatalf("live %v, replayed %v", live, replayed)
	}
	if got := f.told("a1"); len(got) != 0 {
		t.Fatalf("told again after a restart: %+v", got)
	}
}

func clone2(m map[string]map[string]string) map[string]map[string]string {
	out := map[string]map[string]string{}
	for k, v := range m {
		out[k] = map[string]string{}
		for k2, v2 := range v {
			out[k][k2] = v2
		}
	}
	return out
}

// A pass that hangs holds no answer up: replies read what the last pass left.
func TestOverlapSlowCheckDelaysNoAnswer(t *testing.T) {
	f := newPairFix(t, true, "a1", "a2")
	release := make(chan struct{})
	f.s.ov.snapshot = func(ctx context.Context, _, _, _, _ string) (*snap, error) {
		select {
		case <-release:
		case <-ctx.Done():
		}
		return nil, ctx.Err()
	}
	defer close(release)
	for i := range 5 {
		start := time.Now()
		if got, _ := f.s.ov.overlapsFor(f.ctx, "a1", "call"); len(got) != 0 {
			t.Fatal(got)
		}
		if d := time.Since(start); d > 200*time.Millisecond {
			t.Fatalf("call %d took %s while the pass hung", i, d)
		}
	}
	// And the whole reply path: a reply with the header waits on no git.
	rec := httptest.NewRecorder()
	req := httptest.NewRequest("POST", "/v1/activity", nil)
	req.Header.Set(OverlapsHeader, "call")
	req = withSlot(req, "a1")
	start := time.Now()
	f.s.warnOnReply(rec, req)
	if d := time.Since(start); d > 6*time.Second { // the existing workspace look keeps its own 5 s bound
		t.Fatalf("reply held %s", d)
	}
}

// The snapshot writes nothing into the agent's repository and runs nothing it planted.
func TestOverlapSnapshotRunsNothingTheAgentPlanted(t *testing.T) {
	f := newPairFix(t, false, "a1")
	ws := f.ws["a1"]
	marker := filepath.Join(t.TempDir(), "pwned")
	plant := func(what string) string { return "touch " + marker + "." + what + " #" }
	sub := filepath.Join(ws, "sub") // a nested repository, committed as a gitlink, with its own planted config
	run(t, ws, "init", "-q", "-b", "main", sub)
	put(t, sub, "s", "s\n")
	run(t, sub, "add", "-A")
	run(t, sub, "commit", "-qm", "s")
	run(t, sub, "config", "core.fsmonitor", plant("submodule"))
	put(t, sub, "s", "changed\n")
	put(t, sub, "untracked-in-sub", "x\n")
	put(t, ws, ".gitattributes", "*.dat filter=evil\n")
	put(t, ws, "x.dat", "x\n")
	run(t, ws, "add", "-A")
	run(t, ws, "commit", "-qm", "attributes and a gitlink")
	for key, what := range map[string]string{"core.fsmonitor": "fsmonitor", "filter.evil.clean": "filter", "filter.evil.process": "process", "filter.evil.smudge": "smudge"} {
		run(t, ws, "config", key, plant(what))
	}
	hooks := filepath.Join(ws, ".git", "evilhooks")
	run(t, ws, "config", "core.hooksPath", hooks)
	for _, h := range []string{"post-index-change", "reference-transaction", "pre-commit"} {
		put(t, hooks, h, "#!/bin/sh\ntouch "+marker+".hook-"+h+"\n")
		if err := os.Chmod(filepath.Join(hooks, h), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	f.edit("a1", map[int]string{5: "FIVE"}, false)
	put(t, ws, "new.py", "untracked\n")
	put(t, ws, "x.dat", "changed\n")
	run(t, ws, "status", "--porcelain") // the control: plain git runs the plants
	if got, _ := filepath.Glob(marker + "*"); len(got) == 0 {
		t.Fatal("the control fired nothing: this test would prove nothing")
	} else {
		t.Logf("the control fired: %v", got)
		for _, m := range got {
			_ = os.Remove(m)
		}
	}
	objects := func() int {
		n := 0
		_ = filepath.Walk(filepath.Join(ws, ".git", "objects"), func(_ string, fi os.FileInfo, _ error) error {
			if fi != nil && !fi.IsDir() {
				n++
			}
			return nil
		})
		return n
	}
	before := objects()
	index, err := os.ReadFile(filepath.Join(ws, ".git", "index"))
	if err != nil {
		t.Fatal(err)
	}
	if err := f.s.ov.freshStore(); err != nil {
		t.Fatal(err)
	}
	sn, err := f.s.ov.look(f.ctx, "a1", ws, f.base, "")
	if err != nil || sn == nil || !reflect.DeepEqual(sn.paths, []string{".gitattributes", "calc.py", "new.py", "x.dat"}) {
		t.Fatalf("snapshot: %+v %v", sn, err)
	}
	if got, _ := filepath.Glob(marker + "*"); len(got) != 0 {
		t.Fatalf("the snapshot ran what the agent planted: %v", got)
	}
	if after := objects(); after != before {
		t.Fatalf("the snapshot wrote %d objects into the agent's repository", after-before)
	}
	if after, _ := os.ReadFile(filepath.Join(ws, ".git", "index")); string(after) != string(index) {
		t.Fatal("the snapshot wrote the agent's index")
	}
}

// A workspace stopped in a rebase holds markers, which are nobody's work: skipped.
func TestOverlapSkipsAWorkspaceMidRebase(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	f.edit("a2", map[int]string{5: "FIVE by a2"}, false)
	f.edit("a1", map[int]string{5: "<<<<<<< x\nFIVE\n=======\nfive\n>>>>>>> y"}, false)
	if err := os.MkdirAll(filepath.Join(f.ws["a1"], ".git", "rebase-merge"), 0o755); err != nil {
		t.Fatal(err)
	}
	if got := f.told("a2"); len(got) != 0 {
		t.Fatalf("told about a workspace in the middle of a rebase: %+v", got)
	}
}

// N agents are N squared pairs: the cap holds, what it skipped is counted and said, and
// the skipped pairs are merged in a later pass.
func TestOverlapPairCap(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2", "a3")
	f.s.ov.pairCap = 1
	for _, a := range []string{"a1", "a2", "a3"} {
		f.edit(a, map[int]string{5: "FIVE by " + a}, false)
	}
	f.s.ov.pass(f.ctx)
	if f.s.ov.skipped["a1"]+f.s.ov.skipped["a2"]+f.s.ov.skipped["a3"] != 4 {
		t.Fatalf("three pairs, one merged: two skipped, each counted for both its agents: %v", f.s.ov.skipped)
	}
	told := map[string]int{}
	for range 3 { // in turn: every pair is merged within three passes
		f.s.ov.pass(f.ctx)
		for _, a := range []string{"a1", "a2", "a3"} {
			got, _ := f.s.ov.overlapsFor(f.ctx, a, "call")
			told[a] += len(got)
		}
	}
	if !reflect.DeepEqual(told, map[string]int{"a1": 2, "a2": 2, "a3": 2}) {
		t.Fatalf("each agent overlaps the other two: %v", told)
	}
}

// Another agent's lines travel in a header and reach a model: nothing in them may break
// either, and a giant line is cut.
func TestOverlapLinesAreCleanAndBounded(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	f.edit("a1", map[int]string{5: "mine"}, false)
	f.edit("a2", map[int]string{5: "cr\rdel\x7fbad\xff\xfeesc\x1b[31m " + strings.Repeat("x", 10000)}, false)
	f.s.ov.pass(f.ctx)
	rec := httptest.NewRecorder()
	req := httptest.NewRequest("POST", "/v1/activity", nil)
	req.Header.Set(OverlapsHeader, "call")
	f.s.warnOnReply(rec, withSlot(req, "a1"))
	h := rec.Header().Get(WarningHeader)
	if h == "" {
		t.Fatal("no warning header")
	}
	for _, c := range []byte(h) {
		if c < 0x20 || c == 0x7f {
			t.Fatalf("header holds byte %#x", c)
		}
	}
	if len(h) > 4000 {
		t.Fatalf("header is %d bytes", len(h))
	}
	var w Warning
	if err := json.Unmarshal([]byte(h), &w); err != nil || len(w.Overlaps) != 1 {
		t.Fatalf("%v %+v", err, w)
	}
	their := w.Overlaps[0].Files[0].Their
	if !strings.HasPrefix(their, "cr?del?bad??esc?[31m xxx") || !strings.HasSuffix(their, "...") {
		t.Fatalf("their_lines: %q", their)
	}
	// A client that does not ask is told nothing, and the overlap waits for one that does.
	rec = httptest.NewRecorder()
	f.s.warnOnReply(rec, withSlot(httptest.NewRequest("POST", "/v1/activity", nil), "a2"))
	if h := rec.Header().Get(WarningHeader); strings.Contains(h, "overlaps") {
		t.Fatalf("told a caller that did not ask: %s", h)
	}
	rec = httptest.NewRecorder()
	req = httptest.NewRequest("POST", "/v1/activity", nil)
	req.Header.Set(OverlapsHeader, "hook")
	f.s.warnOnReply(rec, withSlot(req, "a2"))
	if !strings.Contains(rec.Header().Get(WarningHeader), `"other":"a1"`) {
		t.Fatalf("the asking caller is told: %q", rec.Header().Get(WarningHeader))
	}
	var via string
	rows, _ := f.eng.Events(f.ctx, 0, 1000)
	for _, r := range rows {
		if r.Type == string(lease.OverlapWarned) && r.Actor == "a2" {
			var ev lease.Event
			_ = json.Unmarshal(r.Payload, &ev)
			via = ev.Overlap.Via
		}
	}
	if via != "hook" {
		t.Fatalf("the event records which reply carried it: %q", via)
	}
}

// withSlot marks a request as an authenticated agent's call, as auth does.
func withSlot(r *http.Request, agent string) *http.Request {
	r = r.WithContext(context.WithValue(r.Context(), callerKey{}, &callerSlot{}))
	sl := slot(r)
	sl.who, sl.agent = agent, true
	return r
}

// A workspace whose snapshot hits its bound is left out for a while, not retried every pass.
func TestOverlapBacksOffASlowWorkspace(t *testing.T) {
	f := newPairFix(t, false, "a1")
	calls := 0
	f.s.ov.snapshot = func(ctx context.Context, _, _, _, _ string) (*snap, error) {
		calls++
		time.Sleep(checkTimeout)
		return nil, context.DeadlineExceeded
	}
	f.s.ov.pass(f.ctx)
	f.s.ov.pass(f.ctx)
	if calls != 1 {
		t.Fatalf("the slow workspace was looked at %d times in two passes", calls)
	}
}

// land puts agent's committed work on trunk as job, with the lander's trailer, and records
// the landing in the log, as the lander would.
func (f *pairFix) land(agent, leaseID, job string) string {
	f.t.Helper()
	ws := f.ws[agent]
	var tipBefore string
	f.eng.View(func(st *engine.State, _ time.Time, _ int64) { tipBefore = st.Queue.Trunk })
	run(f.t, ws, "fetch", "-q", "origin")
	run(f.t, ws, "rebase", "-q", "origin/main")
	cand := run(f.t, ws, "rev-parse", "HEAD")
	run(f.t, ws, "commit", "-q", "--amend", "-m", "work of "+agent+"\n\nFleet-Job: "+job)
	landed := run(f.t, ws, "rev-parse", "HEAD")
	run(f.t, ws, "push", "-q", "origin", "HEAD:refs/heads/main")
	for _, cmd := range []queue.Command{
		queue.Submit{Agent: agent, LeaseID: leaseID, Workspace: ws, Candidate: cand},
		queue.CheckDone{Job: job, MergeBase: tipBefore, Paths: []string{"calc.py"}},
		queue.RebaseDone{Job: job, Base: tipBefore, Rebased: landed, Commits: 1},
		queue.StartVerify{Job: job},
		queue.VerifyDone{Job: job, Attempt: 1, Verdict: queue.Verdict{Verdict: queue.VerdictPass}},
		queue.LandDone{Job: job},
	} {
		f.do(cmd)
	}
	return landed
}

// A trunk overlap names the landing that collided, not the newest on the file: a landing
// elsewhere in the file since is not news, and does not take the blame.
func TestOverlapNamesTheLandingThatCollided(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2", "a3")
	f.lease("a1", "g1", "calc.py")
	id2 := f.lease("a2", "g2", "calc.py")
	id3 := f.lease("a3", "g3", "calc.py")
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false)
	f.edit("a2", map[int]string{5: "FIVE by a2"}, true)
	f.land("a2", id2, "J1")
	got := f.told("a1")
	if len(got) != 1 || got[0].Other != "a2" || got[0].Job != "J1" || got[0].State != "landed" {
		t.Fatalf("a1 is told a2's landing collided: %+v", got)
	}
	f.edit("a3", map[int]string{18: "EIGHTEEN by a3"}, true)
	f.land("a3", id3, "J2")
	if got := f.told("a1"); len(got) != 0 {
		t.Fatalf("a landing elsewhere in the file is not news, and not the one to blame: %+v", got)
	}
}

// The other side's change already in the lane says so, with its job.
func TestOverlapInTheLane(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	f.lease("a1", "g1", "calc.py")
	id2 := f.lease("a2", "g2", "calc.py")
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false)
	f.edit("a2", map[int]string{5: "FIVE by a2"}, true)
	f.do(queue.Submit{Agent: "a2", LeaseID: id2, Workspace: f.ws["a2"], Candidate: run(t, f.ws["a2"], "rev-parse", "HEAD")})
	got := f.told("a1")
	if len(got) != 1 || got[0].State != "in_lane" || got[0].Job != "J1" || got[0].Goal.Text != "g2" || !strings.Contains(got[0].Advice, "landing lane (job J1)") {
		t.Fatalf("a1 is told a2's change is in the lane: %+v", got)
	}
}

// The told agent widening its own edit over the collision is not news: the other side's
// lines are the same.
func TestOverlapOwnEditGrowingIsNoRepeat(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false)
	f.edit("a2", map[int]string{5: "FIVE by a2"}, false)
	if len(f.told("a1")) != 1 || len(f.told("a2")) != 1 {
		t.Fatal("setup: both told")
	}
	f.edit("a1", map[int]string{4: "FOUR by a1", 5: "FIVE by a1", 6: "SIX by a1", 7: "SEVEN by a1"}, false)
	if got := f.told("a1"); len(got) != 0 {
		t.Fatalf("a1 widened its own edit; a2's lines did not change: %+v", got)
	}
	f.later()
	if got := f.told("a2"); len(got) != 1 || !strings.Contains(got[0].Files[0].Their, "SEVEN by a1") {
		t.Fatalf("a2 is told: a1's lines in the collision changed: %+v", got)
	}
}

// A deleted file is part of the work: a delete against an edit is an overlap.
func TestOverlapSeesADeletedFile(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	if err := os.Remove(filepath.Join(f.ws["a1"], "other.py")); err != nil {
		t.Fatal(err)
	}
	put(t, f.ws["a2"], "other.py", "x = 2\n")
	got := f.told("a2")
	if len(got) != 1 || got[0].Files[0].Path != "other.py" || !strings.Contains(got[0].Files[0].Their, "no conflict block") {
		t.Fatalf("a delete against an edit: %+v", got)
	}
}
