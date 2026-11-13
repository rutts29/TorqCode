package api

import (
	"context"
	"crypto/rand"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"log/slog"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/gitx"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
)

// Tests for the six findings of reviews/2026-11-12/overlap-warning-review.md and its closing point.

func dirBytes(t *testing.T, dir string) int64 {
	t.Helper()
	var n int64
	err := filepath.WalkDir(dir, func(_ string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if !d.IsDir() {
			fi, err := d.Info()
			if err != nil {
				return err
			}
			n += fi.Size()
		}
		return nil
	})
	if err != nil && !os.IsNotExist(err) {
		t.Fatal(err)
	}
	return n
}

func randomFile(t *testing.T, path string, n int) {
	t.Helper()
	b := make([]byte, n)
	if _, err := rand.Read(b); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, b, 0o644); err != nil {
		t.Fatal(err)
	}
}

// 1. An agent rewriting one untracked file every pass must not grow the store pass after
// pass: what a pass wrote is gone by the next, and a temp object a killed git left with it.
func TestOverlapStoreDoesNotGrowUnderARewritingAgent(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false)
	f.edit("a2", map[int]string{5: "FIVE by a2"}, false)
	big := filepath.Join(f.ws["a1"], "data.txt")
	var most int64
	for i := range 12 {
		randomFile(t, big, 1<<20) // under the per-file limit: stored, but only for one pass
		if i == 6 {
			if err := os.WriteFile(filepath.Join(f.s.ov.store, "tmp_obj_killed"), make([]byte, 4096), 0o644); err != nil {
				t.Fatal(err)
			}
		}
		f.s.ov.pass(f.ctx)
		most = max(most, dirBytes(t, f.s.ov.store))
	}
	if most > 3<<20 {
		t.Fatalf("the store reached %d bytes under one rewritten 1 MiB file: it keeps what earlier passes wrote", most)
	}
	if _, err := os.Stat(filepath.Join(f.s.ov.store, "tmp_obj_killed")); !os.IsNotExist(err) {
		t.Fatalf("a killed git's temp object outlived the pass: %v", err)
	}
}

// 1. A file over the per-file limit is not stored at all: it cannot make a text overlap.
func TestOverlapLargeFileIsNotStored(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false)
	f.edit("a2", map[int]string{5: "FIVE by a2"}, false)
	randomFile(t, filepath.Join(f.ws["a1"], "blob.bin"), 6<<20)
	if got := f.told("a1"); len(got) != 1 {
		t.Fatalf("the collision on calc.py is still told: %+v", got)
	}
	if n := dirBytes(t, f.s.ov.store); n > 1<<20 {
		t.Fatalf("the store holds %d bytes after one pass over a 6 MiB file", n)
	}
}

// 2. A workspace with no history in common with trunk (an orphan commit) has no base to
// merge from: nothing in it is read, and nothing is told.
func TestOverlapOrphanWorkspaceIsNotMerged(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	ws := f.ws["a1"]
	run(t, ws, "checkout", "-q", "--orphan", "alone")
	var b strings.Builder
	for i := range 20000 {
		b.WriteString("distinct line " + strings.Repeat("x", i%50) + string(rune('a'+i%26)) + "\n")
	}
	put(t, ws, "calc.py", b.String())
	run(t, ws, "add", "-A")
	run(t, ws, "commit", "-qm", "orphan")
	put(t, ws, "calc.py", "small\n")
	f.s.ov.pass(f.ctx)
	if got, _ := f.s.ov.overlapsFor(f.ctx, "a1", "call"); len(got) != 0 {
		t.Fatalf("an orphan workspace was merged onto trunk and told: %+v", got)
	}
}

// 3. One agent landing twice, each landing colliding with the same unsynced agent: told
// once, in every pass after, whatever order a map walks in.
func TestOverlapTwoLandingsByOneAgentToldOnce(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	f.lease("a1", "g1", "calc.py", "other.py")
	id2 := f.lease("a2", "g2", "calc.py", "other.py")
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false)
	put(t, f.ws["a1"], "other.py", "x = 'a1'\n")
	f.edit("a2", map[int]string{5: "FIVE by a2"}, true)
	f.land("a2", id2, "J1")
	put(t, f.ws["a2"], "other.py", "x = 'a2'\n")
	run(t, f.ws["a2"], "commit", "-qam", "other")
	f.land("a2", f.lease("a2", "g2 again", "calc.py", "other.py"), "J2")
	for range 20 {
		f.told("a1")
		f.later()
	}
	if n := f.count(lease.OverlapWarned); n != 1 {
		t.Fatalf("%d overlap_warned in 20 passes for one unchanged collision with two landings, want 1", n)
	}
}

// 3. The other agent has two workspaces: one telling per workspace pair, then none.
func TestOverlapTwoWorkspacesOfOneAgentToldOnceEach(t *testing.T) {
	f := newPairFix(t, false, "a1", "b", "c")
	f.ws["b2"] = filepath.Join(filepath.Dir(f.ws["b"]), "ws-b2")
	run(t, filepath.Dir(f.ws["b"]), "clone", "-q", f.trunk, f.ws["b2"])
	f.s.opts.WorkspacesOf = func(a string) ([]string, error) {
		if a == "b" {
			return []string{f.ws["b"], f.ws["b2"]}, nil
		}
		return []string{f.ws[a]}, nil
	}
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false)
	f.edit("b", map[int]string{5: "FIVE by b, one"}, false)
	f.edit("b2", map[int]string{5: "FIVE by b, two"}, false)
	f.edit("c", map[int]string{15: "FIFTEEN by c"}, false)
	for range 12 {
		f.told("a1")
		f.later()
	}
	n := 0
	f.eng.View(func(*engine.State, time.Time, int64) {})
	rows, err := f.eng.Events(f.ctx, 0, 10000)
	if err != nil {
		t.Fatal(err)
	}
	for _, r := range rows {
		if r.Type == string(lease.OverlapWarned) && r.Actor == "a1" {
			n++
		}
	}
	if n != 2 {
		t.Fatalf("a1 was told %d times in 12 passes about two unchanged workspaces of b, want 2", n)
	}
}

// 5. The landing that collided falls out of the newest few on the file: the same collision
// must not be told again under another name.
func TestOverlapSameCollisionNotRetoldWhenTheLandingIsOld(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2", "a3")
	f.lease("a1", "g1", "calc.py")
	id2 := f.lease("a2", "g2", "calc.py")
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false)
	f.edit("a2", map[int]string{5: "FIVE by a2"}, true)
	f.land("a2", id2, "J1")
	if got := f.told("a1"); len(got) != 1 || got[0].Job != "J1" {
		t.Fatalf("setup: a1 told of J1: %+v", got)
	}
	for i, l := range []int{14, 16, 18, 20} {
		f.later()
		run(t, f.ws["a3"], "fetch", "-q", "origin")
		run(t, f.ws["a3"], "reset", "-q", "--hard", "origin/main")
		f.edit("a3", map[int]string{5: "FIVE by a2", l: "far by a3"}, true)
		f.land("a3", f.lease("a3", "g3", "calc.py"), "J"+string(rune('2'+i)))
		if got := f.told("a1"); len(got) != 0 {
			t.Fatalf("landing %d elsewhere in the file re-told the same collision: %+v", i+1, got)
		}
	}
}

// 5. A pass between the ref update and job_landed must not tell the collision as "(trunk)"
// and then again under the landing's name.
func TestOverlapRefBeforeLandedEventToldOnceByName(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	f.lease("a1", "g1", "calc.py")
	id2 := f.lease("a2", "g2", "calc.py")
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false)
	f.edit("a2", map[int]string{5: "FIVE by a2"}, true)
	ws := f.ws["a2"]
	cand := run(t, ws, "rev-parse", "HEAD")
	run(t, ws, "commit", "-q", "--amend", "-m", "work of a2\n\nFleet-Job: J1")
	landed := run(t, ws, "rev-parse", "HEAD")
	run(t, ws, "push", "-q", "origin", "HEAD:refs/heads/main") // the lander moved the ref; the log has not caught up
	early := f.told("a1")
	for _, cmd := range []queue.Command{
		queue.Submit{Agent: "a2", LeaseID: id2, Workspace: ws, Candidate: cand},
		queue.CheckDone{Job: "J1", MergeBase: f.base, Paths: []string{"calc.py"}},
		queue.RebaseDone{Job: "J1", Base: f.base, Rebased: landed, Commits: 1},
		queue.StartVerify{Job: "J1"},
		queue.VerifyDone{Job: "J1", Attempt: 1, Verdict: queue.Verdict{Verdict: queue.VerdictPass}},
		queue.LandDone{Job: "J1"},
	} {
		f.do(cmd)
	}
	f.later()
	late := f.told("a1")
	f.later()
	f.told("a1")
	if n := f.count(lease.OverlapWarned); n != 1 {
		t.Fatalf("%d overlap_warned (early %+v, late %+v), want one telling", n, early, late)
	}
	all := append(early, late...)
	if len(all) != 1 || all[0].Other != "a2" || all[0].Job != "J1" {
		t.Fatalf("the one telling names a2's J1: %+v", all)
	}
}

// 7. A telling through the hook does not spend the once: the next MCP call carries it too.
func TestOverlapHookTellingDoesNotConsumeTheCall(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false)
	f.edit("a2", map[int]string{5: "FIVE by a2"}, false)
	f.s.ov.pass(f.ctx)
	if got, _ := f.s.ov.overlapsFor(f.ctx, "a1", "hook"); len(got) != 1 {
		t.Fatalf("setup: the hook carries it: %+v", got)
	}
	if got, _ := f.s.ov.overlapsFor(f.ctx, "a1", "call"); len(got) != 1 {
		t.Fatalf("the next MCP call carries it too, in case the hook's context was dropped: %+v", got)
	}
	f.later()
	if got, _ := f.s.ov.overlapsFor(f.ctx, "a1", "hook"); len(got) != 0 {
		t.Fatalf("each route once: %+v", got)
	}
	if got, _ := f.s.ov.overlapsFor(f.ctx, "a1", "call"); len(got) != 0 {
		t.Fatalf("each route once: %+v", got)
	}
	vias := map[string]int{}
	rows, err := f.eng.Events(f.ctx, 0, 10000)
	if err != nil {
		t.Fatal(err)
	}
	for _, r := range rows {
		if r.Type == string(lease.OverlapWarned) && r.Actor == "a1" {
			switch {
			case strings.Contains(string(r.Payload), `"via":"hook"`):
				vias["hook"]++
			case strings.Contains(string(r.Payload), `"via":"call"`):
				vias["call"]++
			}
		}
	}
	if vias["hook"] != 1 || vias["call"] != 1 {
		t.Fatalf("one event per route, the route recorded: %v", vias)
	}
}

func logTo(f *pairFix) *strings.Builder {
	var b strings.Builder
	f.s.log = slog.New(slog.NewTextHandler(&lockedWriter{w: &b}, nil))
	return &b
}

type lockedWriter struct {
	mu sync.Mutex
	w  io.Writer
}

func (l *lockedWriter) Write(p []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.w.Write(p)
}

// 1. More changed bytes than one snapshot may stage: the workspace is left out for a
// while, said in the log, and nothing of it is stored.
func TestOverlapSnapshotByteBudget(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	logs := logTo(f)
	f.s.ov.lim.snap = 1 << 20
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false)
	f.edit("a2", map[int]string{5: "FIVE by a2"}, false)
	for i := range 3 {
		randomFile(t, filepath.Join(f.ws["a1"], fmt.Sprintf("d%d.txt", i)), 600<<10)
	}
	f.s.ov.pass(f.ctx)
	if !strings.Contains(logs.String(), "bound=bytes") || !strings.Contains(logs.String(), "ws-a1") {
		t.Fatalf("the log says which workspace hit the byte bound: %s", logs.String())
	}
	if n := dirBytes(t, f.s.ov.store); n > 64<<10 {
		t.Fatalf("the store took %d bytes from an over-budget workspace", n)
	}
	if _, ok := f.s.ov.slow[f.ws["a1"]]; !ok {
		t.Fatal("the workspace is not backed off")
	}
}

// 1. A nearly full volume stops the pass, says so, and leaves the last results standing.
func TestOverlapStopsWhenTheVolumeIsNearlyFull(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false)
	f.edit("a2", map[int]string{5: "FIVE by a2"}, false)
	logs := logTo(f)
	f.s.ov.free = func(string) (int64, error) { return 100 << 20, nil }
	f.s.ov.pass(f.ctx)
	if got, _ := f.s.ov.overlapsFor(f.ctx, "a1", "call"); len(got) != 0 {
		t.Fatalf("a pass with no room still told: %+v", got)
	}
	if !strings.Contains(logs.String(), "no room for the store") || dirBytes(t, f.s.ov.store) != 0 {
		t.Fatalf("the pass stops before writing, and says so: %d bytes, %s", dirBytes(t, f.s.ov.store), logs.String())
	}
	f.s.ov.free = func(string) (int64, error) { return 1 << 40, nil }
	if got := f.told("a1"); len(got) != 1 {
		t.Fatalf("with room again, told: %+v", got)
	}
}

// 2. No read of a file's content takes more than the per-file bound: its size is asked first.
func TestOverlapBlobReadIsBounded(t *testing.T) {
	f := newPairFix(t, false, "a1")
	if err := f.s.ov.freshStore(); err != nil {
		t.Fatal(err)
	}
	r := f.s.ov.repoFor(&snap{ws: f.ws["a1"]})
	f.s.ov.lim.file = 64
	if _, err := f.s.ov.blob(f.ctx, r, f.base+":calc.py"); !errors.Is(err, errTooLarge) {
		t.Fatalf("a 140-byte file under a 64-byte bound: %v", err)
	}
	if got := f.s.ov.ownLines(f.ctx, r, f.base, "calc.py", []string{"line05"}); got != "line05\n\x00" {
		t.Fatalf("a base too large to read counts as having none of the lines: %q", got)
	}
	f.s.ov.lim.file = maxFileBytes
	if got, err := f.s.ov.blob(f.ctx, r, f.base+":calc.py"); err != nil || !strings.HasPrefix(got, "line01") {
		t.Fatalf("under the bound it reads: %q %v", got, err)
	}
}

// mergesOf counts merges per pair of workspaces (by the alternates a merge sees) and fails
// every merge whose alternates include all of fail.
func mergesOf(f *pairFix, fail ...string) map[string]int {
	var mu sync.Mutex
	n := map[string]int{}
	real := f.s.ov.merge
	f.s.ov.merge = func(r gitx.Repo, ctx context.Context, base, ours, theirs string) (string, []string, error) {
		var alt string
		for _, e := range r.Env {
			if v, ok := strings.CutPrefix(e, "GIT_ALTERNATE_OBJECT_DIRECTORIES="); ok {
				alt = v
			}
		}
		var who []string
		for a, ws := range f.ws {
			if strings.Contains(alt, ws+"/.git") {
				who = append(who, a)
			}
		}
		slices.Sort(who)
		mu.Lock()
		n[strings.Join(who, "+")]++
		mu.Unlock()
		if len(fail) > 0 && !slices.ContainsFunc(fail, func(a string) bool { return !slices.Contains(who, a) }) && len(who) == len(fail) {
			return "", nil, context.DeadlineExceeded
		}
		return real(r, ctx, base, ours, theirs)
	}
	return n
}

// 4. A pair whose merge hits its bound is left out for a while, and the rotation still
// reaches every other pair within ceil(pairs/cap) passes.
func TestOverlapSlowPairBacksOffAndTheRestRotate(t *testing.T) {
	agents := []string{"a1", "a2", "a3", "a4"}
	f := newPairFix(t, false, agents...)
	f.s.ov.pairCap = 2
	for _, a := range agents {
		f.edit(a, map[int]string{5: "FIVE by " + a}, false)
	}
	n := mergesOf(f, "a1", "a2")
	for range 3 { // six pairs, two per pass
		f.s.ov.pass(f.ctx)
	}
	for i, a := range agents {
		for _, b := range agents[i+1:] {
			if n[a+"+"+b] == 0 {
				t.Fatalf("pair %s+%s not merged in three passes: %v", a, b, n)
			}
		}
	}
	for range 4 {
		f.s.ov.pass(f.ctx)
	}
	if n["a1+a2"] != 1 {
		t.Fatalf("the failing pair was merged %d times in seven passes, want 1 (backed off): %v", n["a1+a2"], n)
	}
}

// 4. A workspace whose merge onto trunk fails is merged once per pass, not again for every
// pair it is in, and then left out for a while.
func TestOverlapFailedTrunkMergeIsNotRetried(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2", "a3", "a9")
	id9 := f.lease("a9", "g9", "calc.py")
	put(t, f.ws["a9"], "other.py", "x = 9\n")
	run(t, f.ws["a9"], "commit", "-qam", "nine")
	f.land("a9", id9, "J1") // trunk moves: every other workspace's work is merged onto it
	for _, a := range []string{"a1", "a2", "a3"} {
		f.edit(a, map[int]string{5: "FIVE by " + a}, false)
	}
	n := mergesOf(f, "a1")
	for range 3 {
		f.s.ov.pass(f.ctx)
	}
	if n["a1"] != 1 || n["a1+a2"] != 0 || n["a1+a3"] != 0 {
		t.Fatalf("a1's trunk merge failed: once, and no pair with it merged: %v", n)
	}
	if n["a2+a3"] == 0 {
		t.Fatalf("the others still merge: %v", n)
	}
}

// 6. The other side changing its colliding line every pass: told once, the changes held
// back until tellEvery, then the newest told once with the count of what was held.
func TestOverlapFloodIsHeldBack(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false)
	f.edit("a2", map[int]string{5: "FIVE by a2, v0"}, false)
	if got := f.told("a1"); len(got) != 1 {
		t.Fatalf("setup: told: %+v", got)
	}
	for i := 1; i <= 4; i++ {
		f.edit("a2", map[int]string{5: fmt.Sprintf("FIVE by a2, v%d", i)}, false)
		if got := f.told("a1"); len(got) != 0 {
			t.Fatalf("change %d inside tellEvery was told: %+v", i, got)
		}
	}
	f.later()
	f.edit("a2", map[int]string{5: "FIVE by a2, v5"}, false)
	got := f.told("a1")
	if len(got) != 1 || !strings.Contains(got[0].Files[0].Their, "v5") || got[0].HeldBack != 4 {
		t.Fatalf("the newest told, with the four held back: %+v", got)
	}
	if got := f.told("a1"); len(got) != 0 {
		t.Fatalf("held count shown once: %+v", got)
	}
	if n := f.count(lease.OverlapWarned); n != 2 { // a1's two; a2 made no call
		t.Fatalf("%d overlap_warned, want 2", n)
	}
}

// 6. However often it changes and however long, one overlap is told at most maxUnitPerHour
// times in any hour.
func TestOverlapHourlyCap(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false)
	told := 0
	for i := range 30 { // 30 changes, each tellEvery+1s apart: 60.5 minutes
		f.edit("a2", map[int]string{5: fmt.Sprintf("FIVE by a2, v%d", i)}, false)
		told += len(f.told("a1"))
		if i < 29 {
			f.later()
		}
	}
	if told != maxUnitPerHour {
		t.Fatalf("told %d times in an hour of changes, want the cap %d", told, maxUnitPerHour)
	}
}

// 6. One agent flooding an overlap does not use up what the told agent may hear: another
// agent's new overlap is still told.
func TestOverlapFloodLeavesRoomForOthers(t *testing.T) {
	f := newPairFix(t, false, "a1", "b", "c")
	f.edit("a1", map[int]string{5: "FIVE by a1", 15: "FIFTEEN by a1"}, false)
	for i := range 25 { // 50 minutes of b changing its line: more than maxToldPerHour without the share
		f.edit("b", map[int]string{5: fmt.Sprintf("FIVE by b, v%d", i)}, false)
		f.told("a1")
		f.later()
	}
	f.edit("c", map[int]string{15: "FIFTEEN by c"}, false)
	got := f.told("a1")
	if len(got) != 1 || got[0].Other != "c" {
		t.Fatalf("c's new overlap, after b's flood: %+v", got)
	}
}

// 1. The store's own bound stops the pass before the next step that writes, and says so.
func TestOverlapStoreBoundStopsThePass(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2")
	logs := logTo(f)
	f.s.ov.lim.store = 512 << 10
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false)
	f.edit("a2", map[int]string{5: "FIVE by a2"}, false)
	randomFile(t, filepath.Join(f.ws["a1"], "data.txt"), 1<<20)
	f.s.ov.pass(f.ctx)
	if !strings.Contains(logs.String(), "no room for the store") || !strings.Contains(logs.String(), "its bound is 524288") {
		t.Fatalf("the pass says why it stops: %s", logs.String())
	}
	if n := dirBytes(t, f.s.ov.store); n > 512<<10+f.s.ov.lim.snap {
		t.Fatalf("the store took %d bytes: past its bound by more than one step", n)
	}
	if got, _ := f.s.ov.overlapsFor(f.ctx, "a2", "call"); len(got) != 0 {
		t.Fatalf("a2 was looked at after the store was full: %+v", got)
	}
}

// 4. Merges that each succeed but are slow add up per workspace and pass: past the bound,
// the workspace merges no more this pass and is left out for a while.
func TestOverlapSlowSuccessfulMergesAreBounded(t *testing.T) {
	f := newPairFix(t, false, "a1", "a2", "a3")
	f.lease("a1", "g1", "calc.py")
	f.edit("a1", map[int]string{5: "FIVE by a1"}, false)
	f.edit("a2", map[int]string{5: "FIVE by a2"}, true)
	f.land("a2", f.lease("a2", "g2", "calc.py"), "J1")
	for i, l := range []int{12, 14, 16, 18} { // landings elsewhere in the file: the walk to name J1 merges at each
		run(t, f.ws["a3"], "fetch", "-q", "origin")
		run(t, f.ws["a3"], "reset", "-q", "--hard", "origin/main")
		f.edit("a3", map[int]string{5: "FIVE by a2", l: "far by a3"}, true)
		f.land("a3", f.lease("a3", "g3", "calc.py"), "J"+string(rune('2'+i)))
	}
	n := mergesOf(f)
	real := f.s.ov.merge
	f.s.ov.merge = func(r gitx.Repo, ctx context.Context, base, ours, theirs string) (string, []string, error) {
		select {
		case <-time.After(1500 * time.Millisecond):
		case <-ctx.Done():
			return "", nil, ctx.Err()
		}
		return real(r, ctx, base, ours, theirs)
	}
	t0 := time.Now()
	f.s.ov.pass(f.ctx)
	if d := time.Since(t0); d > checkTimeout+2*time.Second {
		t.Fatalf("one workspace's merges took %v of the pass", d)
	}
	first := n["a1"]
	f.s.ov.pass(f.ctx)
	if first > 4 || n["a1"] != first {
		t.Fatalf("a1's merges: %d in the first pass (at most 4 fit its 5 s), %d after the second (want none: backed off)", first, n["a1"]-first)
	}
}
