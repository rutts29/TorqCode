package lander

// Adversarial reviews of v0.0.1, flipped where 0.0.2 fixed the finding: B1 and B2 from
// reviews/adversarial-v0.0.1/B-core-correctness.md (copied from B-evidence/tests/lander),
// and F4's J6 from A-threat-model.md.

import (
	"context"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
)

// B1, fixed: a push to trunk.git between a job's check and its rebase is put on
// record as trunk_moved_externally and pauses the lane; the job is rebased onto the
// foreign tip, and lands only after a human accepts the move. The log's chain holds.
func TestReviewExternalPushBetweenCheckAndRebasePauses(t *testing.T) {
	e := newEnv(t)
	ctx := context.Background()
	l := e.lander()
	if err := l.Recover(ctx); err != nil {
		t.Fatal(err)
	}
	id := e.acquire("a1", "rich/a.py")
	ws := e.workspace("ws")
	writeFile(t, ws, "rich/a.py", "class A:\n    pass\n")
	job := e.submit("a1", id, ws, commitAll(t, ws, "a change"))
	if err := l.step(ctx, e.job(job)); err != nil { // check: observes trunk == logged
		t.Fatal(err)
	}
	foreign := e.moveTrunkExternally("rich/b.py", "def b():\n    return 'pushed behind fleetd'\n")
	if err := l.step(ctx, e.job(job)); err != nil { // rebase: sees the push
		t.Fatal(err)
	}
	if !slices.Contains(e.eventTypes(), string(queue.TrunkMovedEvent)) {
		t.Fatal("the push must be on record as trunk_moved_externally")
	}
	var next bool
	e.eng.View(func(s *engine.State, _ time.Time, _ int64) { _, next = s.Queue.Next() })
	if j := e.job(job); next || j.State != queue.Rebased || j.Base != foreign {
		t.Fatalf("the lane must pause with the job rebased onto the foreign tip: next=%v %+v", next, j)
	}
	if _, err := e.eng.Do(ctx, engine.NewKey(), queue.Resume{Accept: true, Tip: foreign}, 0); err != nil {
		t.Fatal(err)
	}
	for range 3 { // start verify, verify, land
		if err := l.step(ctx, e.job(job)); err != nil {
			t.Fatal(err)
		}
	}
	if j := e.job(job); j.State != queue.Landed || j.Old != foreign || parent(t, e, e.tip()) != foreign {
		t.Fatalf("after the human accepted the move: %+v", j)
	}
}

// B2, fixed: a crash after the CAS and before job_landed, then a human push on top
// before the restart. The job's commit is in trunk's history, so recovery records it
// as landed, and the push is on record and pauses the lane.
func TestReviewRecoveryLandsAJobThatIsOnTrunk(t *testing.T) {
	e := newEnv(t)
	j := reachLanding(t, e)
	e.stopDaemon()
	if _, err := e.trunk.Run(context.Background(), "update-ref", mainRef, j.New, j.Old); err != nil {
		t.Fatal(err)
	}
	e.moveTrunkExternally("rich/b.py", "def b():\n    return 'human'\n")
	e.openEngine()
	e.startDaemon()
	got := e.settled(j.ID)
	if got.State != queue.Landed {
		t.Fatalf("got %+v", got)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	if err := e.eng.Await(ctx, "queue", func(s *engine.State, _ time.Time) bool { return s.Queue.TrunkMoved != nil }); err != nil {
		t.Fatal("the push on top was never put on record")
	}
	types := e.eventTypes()
	if !slices.Contains(types, string(queue.JobLanded)) || !slices.Contains(types, string(queue.TrunkMovedEvent)) {
		t.Fatalf("want job_landed and then trunk_moved_externally: %v", types)
	}
}

// F4 (review A, J6), fixed: Dave renames rich/moved.py to rich/renamed.py and lands it;
// Erin leases rich/renamed.py. Carol, still on the old base, edits rich/moved.py under
// a lease on rich/moved.py only. Merging follows the rename, so her edit would land in
// Erin's file. The fence runs on the rebased diff and refuses it, naming the file.
func TestReviewRenameOnTrunkCannotMoveAnEditIntoAnotherLease(t *testing.T) {
	e := newEnv(t)
	for _, a := range []string{"dave", "erin", "carol"} {
		if _, err := e.eng.Do(context.Background(), engine.NewKey(), lease.Register{Agent: a, TokenSHA256: "h-" + a}, 0); err != nil {
			t.Fatal(err)
		}
	}
	e.startDaemon()
	carolWS := e.workspace("carol") // at the original base
	daveWS := e.workspace("dave")
	dave := e.acquire("dave", "rich/moved.py", "rich/renamed.py")
	git(t, daveWS, "mv", "rich/moved.py", "rich/renamed.py")
	if j := e.settled(e.submit("dave", dave, daveWS, commitAll(t, daveWS, "rename"))); j.State != queue.Landed {
		t.Fatalf("dave's rename: %+v", j)
	}
	e.acquire("erin", "rich/renamed.py")
	carol := e.acquire("carol", "rich/moved.py")
	writeFile(t, carolWS, "rich/moved.py", "line one\nline two\nline three\nline four\nline five\ndef backdoor():\n    return 'carol was here'\n")
	j := e.settled(e.submit("carol", carol, carolWS, commitAll(t, carolWS, "add helper")))
	if j.State != queue.Rejected || j.Rejection.Reason != queue.OutOfLease || !slices.Contains(j.Rejection.Paths, "rich/renamed.py") {
		t.Fatalf("want out_of_lease naming rich/renamed.py, got %+v %+v", j, j.Rejection)
	}
	if strings.Contains(git(t, filepath.Join(e.dir, "trunk.git"), "show", "main:rich/renamed.py"), "backdoor") {
		t.Fatal("carol's edit reached erin's file on trunk")
	}
}

// B8, fixed: the union merge rule is anchored at the repository root, as the lease
// policy's hot file is: a nested CHANGELOG.md is leased and merged like any file.
func TestReviewHotFileRuleIsAnchoredAtTheRoot(t *testing.T) {
	e := newEnv(t)
	scratch, err := e.lander().freshScratch(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	out, err := exec.Command("git", "--git-dir", scratch.Dir, "check-attr", "merge", "CHANGELOG.md", "docs/CHANGELOG.md", "libs/x/CHANGELOG.md").Output()
	if err != nil {
		t.Fatal(err)
	}
	want := "CHANGELOG.md: merge: union\ndocs/CHANGELOG.md: merge: unspecified\nlibs/x/CHANGELOG.md: merge: unspecified\n"
	if string(out) != want {
		t.Fatalf("check-attr:\n%s\nwant\n%s", out, want)
	}
}

// Review A, F7: a submodule pointer or .gitmodules never reaches the verifier. The
// job is rejected before any verification runs, with the static code that names
// the paths (no flaky rerun), and trunk does not move. An ordinary change in the
// same lease still lands.
func TestSubmoduleChangeIsRejectedBeforeVerification(t *testing.T) {
	e := newEnv(t)
	e.startDaemon()
	id := e.acquire("a1", "rich", ".gitmodules", "vendor")
	ws := e.workspace("ws")
	before := e.tip()
	writeFile(t, ws, ".gitmodules", "[submodule \"lib\"]\n\tpath = vendor/lib\n\turl = https://example.invalid/never-verified.git\n")
	git(t, ws, "add", ".gitmodules")
	git(t, ws, "update-index", "--add", "--cacheinfo", "160000,1111111111111111111111111111111111111111,vendor/lib")
	git(t, ws, "commit", "--quiet", "-m", "vendor a library")
	job := e.settled(e.submit("a1", id, ws, git(t, ws, "rev-parse", "HEAD")))
	if job.State != queue.Rejected || job.Rejection.Reason != queue.VerificationFailed || job.Rejection.Retry != queue.NoRetryStatic ||
		!slices.Equal(job.Verdict.Codes, []string{"submodule_changed"}) || !strings.Contains(job.Rejection.Message, ".gitmodules, vendor/lib") ||
		!strings.Contains(job.Rejection.Message, "human step by design") || len(job.Rejection.Tests) != 2 ||
		job.Rejection.Tests[0].ID != ".gitmodules" || job.Rejection.Tests[1].ID != "vendor/lib" {
		t.Fatalf("got %+v %+v", job, job.Rejection)
	}
	if e.tip() != before || len(e.fake.requests()) != 0 {
		t.Fatalf("trunk moved or a verifier ran: %s, %+v", e.tip(), e.fake.requests())
	}
	git(t, ws, "reset", "--quiet", "--hard", before)
	writeFile(t, ws, "rich/a.py", "class A:\n    def f(self):\n        return 2\n")
	if job := e.settled(e.submit("a1", id, ws, commitAll(t, ws, "ordinary"))); job.State != queue.Landed {
		t.Fatalf("the control did not land: %+v", job)
	}
}
