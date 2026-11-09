package queue_test

// Adversarial review of v0.0.1 (reviews/adversarial-v0.0.1/B-core-correctness.md),
// copied from B-evidence/tests/queue and flipped: each test now asserts the fix.

import (
	"testing"
	"time"

	"pgregory.net/rapid"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
)

// TestReviewLandedChainIsEnforcedByTheCore (B1, fixed) drives the lane the way the lander
// does, except that the Base it reports for a rebase is drawn from {the queue's
// trunk, some other SHA}. The invariant "each landing's Old is the trunk the log
// last recorded" (a CAS-consistent landed chain) is checked after every landed.
// The core now refuses a rebase onto any base but the log's trunk (unless trunk moved,
// which pauses the lane) and a landing whose Old is not the log's trunk.
func TestReviewLandedChainIsEnforcedByTheCore(t *testing.T) {
	broken := false
	f := func(t *rapid.T) {
		now := time.Date(2026, 11, 9, 12, 0, 0, 0, time.UTC)
		s := engine.NewState(lease.DefaultPolicy())
		step := func(cmd lease.Command) {
			evs, err := s.Decide(cmd, now)
			if err != nil {
				return
			}
			for _, ev := range evs {
				if ev.Queue != nil && ev.Queue.Type == queue.JobLanded {
					j := s.Queue.Jobs[ev.Queue.Job]
					if j.Old != s.Queue.Trunk {
						broken = true // job landed with old != the log's trunk
						t.Logf("job %s landed with old=%s but the log's trunk is %s", j.ID, j.Old, s.Queue.Trunk)
					}
				}
				if err := s.Apply(ev); err != nil {
					t.Fatalf("apply %s: %v", ev.Type(), err)
				}
			}
		}
		step(lease.Register{Agent: "a", TokenSHA256: "h"})
		step(queue.ObserveTrunk{Tip: "t0"})
		for i := range rapid.IntRange(1, 6).Draw(t, "jobs") {
			path := []string{"f" + string(rune('a'+i)) + ".py"}
			evs, _ := s.Decide(lease.Acquire{Agent: "a", Goal: "g", Paths: path}, now)
			for _, ev := range evs {
				_ = s.Apply(ev)
			}
			id := evs[len(evs)-1].Lease.Lease.ID
			step(queue.Submit{Agent: "a", LeaseID: id, Workspace: "/w", Candidate: "c" + id})
			h, _ := s.Queue.Head()
			step(queue.CheckDone{Job: h.ID, MergeBase: "b", Paths: path})
			base := s.Queue.Trunk
			if rapid.Bool().Draw(t, "foreign") {
				base = "foreign"
			}
			step(queue.RebaseDone{Job: h.ID, Base: base, Rebased: "r" + h.ID})
			step(queue.StartVerify{Job: h.ID})
			step(queue.VerifyDone{Job: h.ID, Attempt: s.Queue.Jobs[h.ID].Attempt, Verdict: queue.Verdict{Verdict: queue.VerdictPass}})
			step(queue.LandDone{Job: h.ID})
		}
	}
	rapid.Check(t, f)
	if broken {
		t.Fatal("the core admitted a landing whose old is not the logged trunk")
	}
}

// B7, fixed: a verdict that carries a static reason is not rerun, even if another
// of its reasons could be flaky: the static one fails the rerun whatever happens.
func TestReviewRetryDoesNotRerunAStaticFailure(t *testing.T) {
	v := queue.Verdict{Verdict: queue.VerdictFail, Codes: []string{"vacuous_test", "pass_to_pass_failed"}}
	if queue.MayBeFlaky(v) {
		t.Fatal("a verdict with a static code in it must not be retried")
	}
	if !queue.MayBeFlaky(queue.Verdict{Verdict: queue.VerdictFail, Codes: []string{"pass_to_pass_failed"}}) {
		t.Fatal("a verdict with only codes that can be flaky is retried")
	}
}
