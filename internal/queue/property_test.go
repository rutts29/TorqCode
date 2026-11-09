package queue_test

import (
	"encoding/json"
	"fmt"
	"maps"
	"reflect"
	"slices"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
	"pgregory.net/rapid"
)

// TestQueueInvariants drives the combined state (queue and leases together)
// with random commands, the good, the stale and the plainly wrong, and checks
// after each one the properties the lane is built on. Every event also goes
// through a JSON round trip into a replica, which must stay deeply equal: that
// is "replay equals live", without a database.
func TestQueueInvariants(t *testing.T) {
	agents := []string{"a1", "a2", "a3"}
	paths := []string{"rich/a.py", "rich/b.py", "rich/c.py", "CHANGELOG.md", "docs/x.md"}
	rapid.Check(t, func(t *rapid.T) {
		now := time.Date(2026, 11, 6, 12, 0, 0, 0, time.UTC)
		live, replica := engine.NewState(lease.DefaultPolicy()), engine.NewState(lease.DefaultPolicy())
		step := func(cmd lease.Command) []engine.Event {
			evs, err := live.Decide(cmd, now)
			if err != nil {
				return nil // a request that makes no sense changes nothing
			}
			for _, ev := range evs {
				if err := live.Apply(ev); err != nil {
					t.Fatalf("Apply(%s) after Decide(%#v): %v", ev.Type(), cmd, err)
				}
				if err := replica.Apply(roundTrip(t, ev)); err != nil {
					t.Fatalf("replica Apply(%s): %v", ev.Type(), err)
				}
			}
			return evs
		}
		for _, a := range agents {
			step(lease.Register{Agent: a, TokenSHA256: "h-" + a})
		}
		step(queue.ObserveTrunk{Tip: "t0"})

		for range rapid.IntRange(1, 120).Draw(t, "steps") {
			now = now.Add(time.Duration(rapid.IntRange(0, 600).Draw(t, "dt")) * time.Second)
			before := maps.Clone(live.Queue.Jobs)
			cmd := genCommand(t, live, agents, paths)
			evs := step(cmd)
			checkInvariants(t, live, before, cmd, evs)
			if !reflect.DeepEqual(live, replica) {
				t.Fatalf("replica differs after %#v:\nlive    %+v\nreplica %+v", cmd, live.Queue, replica.Queue)
			}
		}
	})
}

func roundTrip(t *rapid.T, ev engine.Event) engine.Event {
	if ev.Queue != nil {
		b, err := json.Marshal(ev.Queue)
		if err != nil {
			t.Fatal(err)
		}
		var out queue.Event
		if err := json.Unmarshal(b, &out); err != nil {
			t.Fatal(err)
		}
		out.Type = ev.Queue.Type
		return engine.Event{Queue: &out}
	}
	b, err := json.Marshal(ev.Lease)
	if err != nil {
		t.Fatal(err)
	}
	var out lease.Event
	if err := json.Unmarshal(b, &out); err != nil {
		t.Fatal(err)
	}
	out.Type = ev.Lease.Type
	return engine.Event{Lease: &out}
}

// genCommand mostly plays the lane's next correct move, because uniformly
// random commands almost never get a job as far as landing (measured: 0% of
// landing() covered), and a property that is never exercised proves nothing.
// The rest of the time it sends anything at all: wrong job, wrong state, stale
// attempt, someone else's lease.
func genCommand(t *rapid.T, s *engine.State, agents, paths []string) lease.Command {
	if rapid.IntRange(0, 9).Draw(t, "guided") < 7 {
		if cmd := nextMove(t, s, agents); cmd != nil {
			return cmd
		}
	}
	agent := rapid.SampledFrom(agents).Draw(t, "agent")
	jobID := "J0"
	if n := s.Queue.NextJob - 1; n > 0 {
		jobID = fmt.Sprintf("J%d", rapid.IntRange(1, n).Draw(t, "job"))
	}
	leaseID := "L0"
	if s.Lease.Epoch > 0 {
		leaseID = fmt.Sprintf("L%d", rapid.Uint64Range(1, s.Lease.Epoch).Draw(t, "lease"))
	}
	attempt := s.Queue.Jobs[jobID].Attempt + rapid.IntRange(-1, 1).Draw(t, "attemptSkew")
	verdict := genVerdict(t)
	sha := func(label string) string { return fmt.Sprintf("s%d", rapid.IntRange(0, 5).Draw(t, label)) }
	switch rapid.IntRange(0, 14).Draw(t, "kind") {
	case 0:
		return lease.Acquire{Agent: agent, Goal: "g", Paths: rapid.SliceOfN(rapid.SampledFrom(paths), 1, 2).Draw(t, "paths")}
	case 1:
		return lease.Release{Agent: agent, LeaseID: leaseID}
	case 2:
		return queue.Submit{Agent: agent, LeaseID: leaseID, Workspace: "/w", Candidate: sha("cand")}
	case 3, 4:
		return queue.CheckDone{Job: jobID, MergeBase: "b", Paths: rapid.SliceOfN(rapid.SampledFrom(paths), 1, 2).Draw(t, "touched")}
	case 5:
		return queue.RebaseDone{Job: jobID, Base: sha("base"), Rebased: sha("rebased"), Moved: rapid.Bool().Draw(t, "moved")}
	case 6:
		return queue.StartVerify{Job: jobID}
	case 7, 8:
		return queue.VerifyDone{Job: jobID, Attempt: attempt, Verdict: verdict}
	case 9:
		return queue.LandDone{Job: jobID, Files: []queue.FileChange{{Path: "rich/a.py", Status: "modify"}}}
	case 10:
		return queue.Reject{Job: jobID, Rejection: queue.Rejection{Reason: queue.VerifierError}}
	case 11:
		if rapid.Bool().Draw(t, "approve") {
			return queue.Approve{Job: jobID}
		}
		return queue.HumanReject{Job: jobID}
	case 12:
		return queue.Restart{Job: jobID}
	case 13:
		step := rapid.SampledFrom([]string{"landing", "checked", "verifying"}).Draw(t, "step")
		if rapid.Bool().Draw(t, "recovered") {
			return queue.StepRecovered{Job: jobID, Step: step}
		}
		return queue.StepFailed{Job: jobID, Step: step, Error: "e"}
	default:
		switch rapid.IntRange(0, 2).Draw(t, "control") {
		case 0:
			return queue.ObserveTrunk{Tip: sha("tip")}
		case 1:
			return queue.Pause{}
		}
		return queue.Resume{Accept: rapid.Bool().Draw(t, "accept"), Tip: sha("tip")}
	}
}

func genVerdict(t *rapid.T) queue.Verdict {
	v := rapid.SampledFrom([]string{queue.VerdictPass, queue.VerdictPass, queue.VerdictFail, queue.VerdictNeedsHuman, queue.VerdictError}).Draw(t, "verdict")
	return queue.Verdict{Verdict: v, Failing: []queue.FailingTest{{ID: "t::x"}}}
}

// nextMove is what a working agent and lander would send next, or nil if the lane is idle and no lease is free to submit under.
func nextMove(t *rapid.T, s *engine.State, agents []string) lease.Command {
	head, ok := s.Queue.Head()
	if !ok || rapid.IntRange(0, 2).Draw(t, "more") == 0 {
		for _, id := range sortedActive(s) { // queue up more work behind the head too
			l := s.Lease.Leases[id]
			return queue.Submit{Agent: l.Agent, LeaseID: l.ID, Workspace: "/w", Candidate: fmt.Sprintf("c%d", s.Queue.NextJob)}
		}
		// A path no one holds, so jobs pile up behind the head.
		fresh := fmt.Sprintf("pkg/m%d.py", s.Lease.Epoch)
		return lease.Acquire{Agent: rapid.SampledFrom(agents).Draw(t, "agent"), Goal: "g", Paths: []string{fresh}}
	}
	if len(s.Queue.Lane) > 1 && rapid.IntRange(0, 3).Draw(t, "cut") == 0 {
		// Try to work a job that is not the oldest: FIFO must refuse it.
		return queue.CheckDone{Job: s.Queue.Lane[len(s.Queue.Lane)-1], MergeBase: "b", Paths: []string{"pkg/m0.py"}}
	}
	switch head.State {
	case queue.Submitted:
		touched := s.Lease.Leases[head.LeaseID].Patterns()
		if rapid.IntRange(0, 4).Draw(t, "outside") == 0 {
			touched = append(touched, "outside/lease.py")
		}
		return queue.CheckDone{Job: head.ID, MergeBase: "b", Paths: touched}
	case queue.Checked:
		return queue.RebaseDone{Job: head.ID, Base: s.Queue.Trunk, Rebased: "r" + head.ID}
	case queue.Rebased:
		return queue.StartVerify{Job: head.ID}
	case queue.Verifying:
		return queue.VerifyDone{Job: head.ID, Attempt: head.Attempt, Verdict: genVerdict(t)}
	case queue.NeedsHuman:
		if rapid.Bool().Draw(t, "approve") {
			return queue.Approve{Job: head.ID}
		}
		return queue.HumanReject{Job: head.ID}
	case queue.Landing:
		if rapid.IntRange(0, 4).Draw(t, "moved") == 0 {
			return queue.RebaseDone{Job: head.ID, Base: "x", Rebased: "r2" + head.ID, Moved: true}
		}
		return queue.LandDone{Job: head.ID, Files: []queue.FileChange{{Path: "rich/a.py", Status: "modify"}}}
	case queue.Landed, queue.Rejected:
	}
	return nil
}

// sortedActive lists active leases by id, so a seed always draws the same run.
func sortedActive(s *engine.State) []string {
	var ids []string
	for id, l := range s.Lease.Leases {
		if l.Status == lease.Active {
			ids = append(ids, id)
		}
	}
	slices.Sort(ids)
	return ids
}

func checkInvariants(t *rapid.T, s *engine.State, before map[string]queue.Job, cmd lease.Command, evs []engine.Event) {
	// A stale verifier result never changes state, and appends nothing.
	if c, ok := cmd.(queue.VerifyDone); ok {
		if b, known := before[c.Job]; known && (b.State != queue.Verifying || b.Attempt != c.Attempt) {
			if len(evs) != 0 || !reflect.DeepEqual(before, s.Queue.Jobs) {
				t.Fatalf("stale result for %s attempt %d (job at %d, %s) was applied: %d events", c.Job, c.Attempt, b.Attempt, b.State, len(evs))
			}
		}
	}
	active := 0
	for id, j := range s.Queue.Jobs {
		// No job leaves a terminal state.
		if b, ok := before[id]; ok && b.State.Terminal() && !reflect.DeepEqual(b, j) {
			t.Fatalf("terminal job %s changed: %+v -> %+v", id, b, j)
		}
		// At most one job is past submitted and before terminal, and it is the oldest.
		if !j.State.Terminal() && j.State != queue.Submitted {
			active++
			if s.Queue.Lane[0] != id {
				t.Fatalf("job %s is in %s but the lane's head is %s", id, j.State, s.Queue.Lane[0])
			}
		}
		// A live job's lease is frozen, whatever the clock or the agent does.
		if !j.State.Terminal() && s.Lease.Leases[j.LeaseID].Status != lease.Frozen {
			t.Fatalf("job %s in %s holds lease %+v, which is not frozen", id, j.State, s.Lease.Leases[j.LeaseID])
		}
	}
	if active > 1 {
		t.Fatalf("%d jobs active at once", active)
	}
	// The batch that ends a job settles its lease.
	for _, ev := range evs {
		if ev.Queue == nil {
			continue
		}
		l := s.Lease.Leases[ev.Queue.LeaseID]
		switch ev.Queue.Type {
		case queue.JobLanded:
			if l.Status != lease.Released {
				t.Fatalf("job %s landed but lease %s is %s", ev.Queue.Job, l.ID, l.Status)
			}
		case queue.JobRejected:
			if l.Status != lease.Active {
				t.Fatalf("job %s rejected but lease %s is %s", ev.Queue.Job, l.ID, l.Status)
			}
		case queue.TrunkInitialized, queue.TrunkMovedEvent, queue.QueuePaused, queue.QueueResumed, queue.JobSubmitted, queue.JobResubmitted,
			queue.JobChecked, queue.JobRebased, queue.JobVerifyStarted, queue.JobVerifyResult, queue.JobParked, queue.JobLanding, queue.JobRestarted, queue.JobVerifyInvalidated,
			queue.QueueDrainStarted, queue.QueueDrainEnded,
			queue.JobStepFailing, queue.JobStepRecovered:
		}
	}
}
