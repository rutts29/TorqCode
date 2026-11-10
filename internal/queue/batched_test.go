package queue_test

// Batched (speculative) verification, docs/design/0.1.0-batched-verification.md: the
// five invariants of the design note as rapid properties over the combined state, then
// table tests for invalidation.

import (
	"encoding/json"
	"errors"
	"fmt"
	"reflect"
	"slices"
	"testing"
	"time"

	"pgregory.net/rapid"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
)

// verification is what a passing (or parked) result was for: the moment its attempt
// started, and the trunk and commit it ran on. The trunk is the baseline it used.
type verification struct {
	started       int
	base, rebased string
}

type tb interface {
	Helper()
	Fatal(args ...any)
	Fatalf(format string, args ...any)
}

// replay is roundTrip for either kind of test: the event as the log stores and reads it.
func replay(t tb, ev engine.Event) engine.Event {
	var err error
	out := engine.Event{}
	if ev.Queue != nil {
		b, merr := json.Marshal(ev.Queue)
		out.Queue = &queue.Event{}
		err = errors.Join(merr, json.Unmarshal(b, out.Queue))
		out.Queue.Type = ev.Queue.Type
	} else {
		b, merr := json.Marshal(ev.Lease)
		out.Lease = &lease.Event{}
		err = errors.Join(merr, json.Unmarshal(b, out.Lease))
		out.Lease.Type = ev.Lease.Type
	}
	if err != nil {
		t.Fatal(err)
	}
	return out
}

// lane is the model a property checks against, kept from the events alone.
type lane struct {
	t          tb
	rt         *rapid.T // draws; nil in the table tests
	s, replica *engine.State
	w          int
	seq        int                     // events applied so far
	started    map[string]verification // job -> its current attempt
	passed     map[string]verification // job -> the verification its landing rests on
	freshAfter map[string]int          // job -> last rebase or invalidation: a landing needs a verification started after it
	chain      []string                // trunk tips as landings and accepted moves made them
	landed     int
	sha        int
	// coverage: landings verified behind the head, and landings after an invalidation
	specLanded, relanded int
	invalid              map[string]bool
}

func newLane(t tb, rt *rapid.T, w int) *lane {
	m := &lane{t: t, rt: rt, s: engine.NewState(lease.DefaultPolicy()), replica: engine.NewState(lease.DefaultPolicy()), w: w,
		started: map[string]verification{}, passed: map[string]verification{}, freshAfter: map[string]int{}, invalid: map[string]bool{}}
	must(t, m.step(lease.Register{Agent: "a", TokenSHA256: "h"}, time.Time{}))
	must(t, m.step(queue.ObserveTrunk{Tip: "t0"}, time.Time{}))
	m.chain = []string{"t0"}
	return m
}

func (m *lane) step(cmd lease.Command, now time.Time) error {
	if now.IsZero() {
		now = time.Date(2026, 11, 9, 12, 0, 0, 0, time.UTC).Add(time.Duration(m.seq) * time.Second)
	}
	evs, err := m.s.Decide(cmd, now)
	if err != nil {
		return err
	}
	for _, ev := range evs {
		m.check(ev)
		if err := m.s.Apply(ev); err != nil {
			m.t.Fatalf("Apply(%s) after Decide(%#v): %v", ev.Type(), cmd, err)
		}
		if err := m.replica.Apply(replay(m.t, ev)); err != nil {
			m.t.Fatalf("replica Apply(%s): %v", ev.Type(), err)
		}
		m.seq++
		m.after(ev)
	}
	if !reflect.DeepEqual(m.s, m.replica) {
		m.t.Fatalf("replay differs from live after %#v", cmd)
	}
	m.lanes()
	return nil
}

// check runs before an event is applied: the landing invariants.
func (m *lane) check(ev engine.Event) {
	q := ev.Queue
	if q == nil || q.Type != queue.JobLanded {
		return
	}
	j := m.s.Queue.Jobs[q.Job]
	v, ok := m.passed[j.ID]
	// 1. The landed chain is the log's chain.
	if j.Old != m.s.Queue.Trunk || j.Old != m.chain[len(m.chain)-1] {
		m.t.Fatalf("%s lands from %s; the log's trunk is %s, the chain's tip %s", j.ID, j.Old, m.s.Queue.Trunk, m.chain[len(m.chain)-1])
	}
	// 2. The verified tree is the landed tree.
	if !ok || v.rebased != j.New {
		m.t.Fatalf("%s lands %s but its verification was of %+v", j.ID, j.New, v)
	}
	// 3. No job lands while a job ahead of it is unlanded.
	if m.s.Queue.Lane[0] != j.ID {
		m.t.Fatalf("%s lands while %s is ahead of it", j.ID, m.s.Queue.Lane[0])
	}
	for id, other := range m.s.Queue.Jobs {
		if id != j.ID && !other.State.Terminal() && jobNum(id) < jobNum(j.ID) {
			m.t.Fatalf("%s lands while %s, submitted earlier, is %s", j.ID, id, other.State)
		}
	}
	// 4. After a rebase or an invalidation, no landing without a verification started after it.
	if v.started <= m.freshAfter[j.ID] {
		m.t.Fatalf("%s lands on a verification started at %d, before its invalidation or rebase at %d", j.ID, v.started, m.freshAfter[j.ID])
	}
	// 5. The baseline it was verified against is the trunk it lands on.
	if v.base != m.s.Queue.Trunk {
		m.t.Fatalf("%s verified against %s, lands on %s", j.ID, v.base, m.s.Queue.Trunk)
	}
	m.landed++
	if len(j.SpeculativeOn) > 0 {
		m.specLanded++
	}
	if m.invalid[j.ID] {
		m.relanded++
	}
}

// after runs once an event is applied: what the model remembers.
func (m *lane) after(ev engine.Event) {
	q := ev.Queue
	if q == nil {
		return
	}
	j := m.s.Queue.Jobs[q.Job]
	switch q.Type {
	case queue.JobVerifyStarted:
		m.started[j.ID] = verification{m.seq, j.Base, j.Rebased}
	case queue.JobVerifyResult:
		if q.Verdict.Verdict == queue.VerdictPass || q.Verdict.Verdict == queue.VerdictNeedsHuman {
			m.passed[j.ID] = m.started[j.ID]
		}
	case queue.JobRebased, queue.JobVerifyInvalidated, queue.JobRestarted:
		m.freshAfter[j.ID] = m.seq
		m.invalid[j.ID] = m.invalid[j.ID] || q.Type == queue.JobVerifyInvalidated
	case queue.JobLanded:
		m.chain = append(m.chain, j.New)
	case queue.QueueResumed:
		if q.Tip != "" {
			m.chain = append(m.chain, q.Tip)
		}
	case queue.TrunkInitialized, queue.TrunkMovedEvent, queue.QueuePaused, queue.JobSubmitted, queue.JobResubmitted, queue.JobChecked,
		queue.JobParked, queue.JobLanding, queue.JobRejected, queue.QueueDrainStarted, queue.QueueDrainEnded,
		queue.JobStepFailing, queue.JobStepRecovered:
	}
}

// lanes checks the shape of the lane after every command: built jobs form a chain from
// trunk, inside the window, and every live job's lease stays frozen.
func (m *lane) lanes() {
	q := m.s.Queue
	for pos, id := range q.Lane {
		j := q.Jobs[id]
		if m.s.Lease.Leases[j.LeaseID].Status != lease.Frozen {
			m.t.Fatalf("live job %s holds lease %s, which is not frozen", id, j.LeaseID)
		}
		if !j.State.Built() {
			continue
		}
		if pos >= m.w {
			m.t.Fatalf("%s is %s at position %d, outside a window of %d", id, j.State, pos, m.w)
		}
		if pos > 0 {
			ahead := q.Jobs[q.Lane[pos-1]]
			on := j.SpeculativeOn[max(0, len(j.SpeculativeOn)-pos):] // the ones ahead that landed since have left the lane
			for _, gone := range j.SpeculativeOn[:len(j.SpeculativeOn)-len(on)] {
				if q.Jobs[gone].State != queue.Landed {
					m.t.Fatalf("%s speculated on %s, which left the lane %s", id, gone, q.Jobs[gone].State)
				}
			}
			if !ahead.State.Built() || j.Base != ahead.Rebased || !slices.Equal(on, q.Lane[:pos]) {
				m.t.Fatalf("%s at %d is built on %s (speculating on %v); ahead %s is %s with %s", id, pos, j.Base, j.SpeculativeOn, ahead.ID, ahead.State, ahead.Rebased)
			}
		}
	}
}

func jobNum(id string) int {
	var n int
	_, _ = fmt.Sscanf(id, "J%d", &n)
	return n
}

func (m *lane) fresh(prefix string) string {
	m.sha++
	return fmt.Sprintf("%s%d", prefix, m.sha)
}

// move plays the lander's next correct move for one ready job, with the verdicts and
// the trouble (rejections, trunk moves, crashes, humans) drawn at random.
func (m *lane) move(j queue.Job) lease.Command {
	q := m.s.Queue
	pos := slices.Index(q.Lane, j.ID)
	w := m.w
	switch j.State {
	case queue.Submitted:
		if rapid.IntRange(0, 9).Draw(m.rt, "checkReject") == 0 {
			return queue.Reject{Job: j.ID, Rejection: queue.Rejection{Reason: queue.MergeCommit}, Width: w}
		}
		return queue.CheckDone{Job: j.ID, MergeBase: "b", Paths: m.s.Lease.Leases[j.LeaseID].Patterns(), Width: w}
	case queue.Checked:
		base := q.Trunk
		if pos > 0 {
			base = q.Jobs[q.Lane[pos-1]].Rebased
		}
		return queue.RebaseDone{Job: j.ID, Base: base, Rebased: m.fresh("r"), Width: w}
	case queue.Rebased:
		return queue.StartVerify{Job: j.ID, Width: w}
	case queue.Verifying:
		v := rapid.SampledFrom([]string{queue.VerdictPass, queue.VerdictPass, queue.VerdictPass, queue.VerdictFail, queue.VerdictNeedsHuman, queue.VerdictError}).Draw(m.rt, "verdict")
		return queue.VerifyDone{Job: j.ID, Attempt: j.Attempt, Verdict: queue.Verdict{Verdict: v}}
	case queue.Landing:
		if rapid.IntRange(0, 7).Draw(m.rt, "pushed") == 0 { // trunk moved under the landing head (B1)
			tip := m.fresh("x")
			if err := m.step(queue.ObserveTrunk{Tip: tip}, time.Time{}); err != nil {
				m.t.Fatal(err)
			}
			return queue.RebaseDone{Job: j.ID, Base: tip, Rebased: m.fresh("r"), Moved: true, Width: w}
		}
		return queue.LandDone{Job: j.ID}
	case queue.NeedsHuman, queue.Landed, queue.Rejected:
	}
	return nil
}

func (m *lane) drive(steps int) {
	for range steps {
		var ready []queue.Job
		if head, ok := m.s.Queue.Head(); ok && head.State == queue.NeedsHuman {
			ready = append(ready, head) // a human, eventually
		}
		ready = append(ready, m.s.Queue.Ready(m.w)...)
		var cmd lease.Command
		switch k := rapid.IntRange(0, 19).Draw(m.rt, "kind"); {
		case k < 3 || len(ready) == 0:
			path := []string{fmt.Sprintf("pkg/m%d.py", m.s.Lease.Epoch)}
			evs, err := m.s.Decide(lease.Acquire{Agent: "a", Goal: "g", Paths: path}, time.Date(2026, 11, 9, 12, 0, 0, 0, time.UTC))
			if err == nil {
				for _, ev := range evs {
					if err := m.s.Apply(ev); err != nil {
						m.t.Fatal(err)
					}
					if err := m.replica.Apply(replay(m.t, ev)); err != nil {
						m.t.Fatal(err)
					}
				}
				id := evs[len(evs)-1].Lease.Lease.ID
				cmd = queue.Submit{Agent: "a", LeaseID: id, Workspace: "/w", Candidate: "c" + id}
			}
		case k == 3: // a crash: the head restarts from check if it can
			if h, ok := m.s.Queue.Head(); ok {
				cmd = queue.Restart{Job: h.ID}
			}
		case k == 4: // the lander gets it wrong: a wrong base, a job outside the window, a stale attempt
			if n := m.s.Queue.NextJob - 1; n > 0 {
				id := fmt.Sprintf("J%d", rapid.IntRange(1, n).Draw(m.rt, "job"))
				cmd = rapid.SampledFrom([]lease.Command{
					queue.RebaseDone{Job: id, Base: "t0", Rebased: m.fresh("r"), Width: m.w},
					queue.CheckDone{Job: id, MergeBase: "b", Paths: []string{"pkg/m0.py"}, Width: m.w + 1},
					queue.StartVerify{Job: id, Width: m.w},
					queue.VerifyDone{Job: id, Attempt: m.s.Queue.Jobs[id].Attempt - 1, Verdict: queue.Verdict{Verdict: queue.VerdictPass}},
					queue.LandDone{Job: id},
					queue.Reject{Job: id, Rejection: queue.Rejection{Reason: queue.VerifierError}, Width: m.w},
				}).Draw(m.rt, "wrong")
			}
		case k == 6 && len(ready) > 0: // a rebase onto the wrong commit: trunk instead of the job ahead, or a stale one
			j := rapid.SampledFrom(ready).Draw(m.rt, "wrongBase")
			base := rapid.SampledFrom([]string{m.s.Queue.Trunk, "t0", m.fresh("r")}).Draw(m.rt, "base")
			cmd = queue.RebaseDone{Job: j.ID, Base: base, Rebased: m.fresh("r"), Width: m.w}
		case k == 7 && len(m.s.Queue.Lane) > 0: // a human stops a job anywhere in the lane (surface review F2)
			id := rapid.SampledFrom(m.s.Queue.Lane).Draw(m.rt, "humanStops")
			cmd = queue.HumanReject{Job: id}
		case k == 5 && m.s.Queue.TrunkMoved != nil:
			cmd = queue.Resume{Accept: true, Tip: m.s.Queue.TrunkMoved.Observed}
		default:
			j := rapid.SampledFrom(ready).Draw(m.rt, "ready")
			if j.State == queue.NeedsHuman {
				cmd = queue.Approve{Job: j.ID}
				if rapid.Bool().Draw(m.rt, "humanRejects") {
					cmd = queue.HumanReject{Job: j.ID}
				}
			} else {
				cmd = m.move(j)
			}
		}
		if cmd != nil {
			_ = m.step(cmd, time.Time{}) // a refused command changes nothing, which the replica check confirms
		}
	}
}

// TestSpeculativeLaneInvariants is the design note's list: with a window of 1 to 3,
// random verdicts, rejections at check and verification, humans, crashes, trunk moved
// under a landing, and a lander that sometimes sends the wrong thing, (1) the landed
// chain is the log's, (2) the verified commit is the landed commit, (3) no job lands
// while one ahead is unlanded, (4) no job lands on a verification older than its last
// invalidation or rebase, and (5) the trunk it was verified against, whose baseline it
// used, is the trunk it lands on.
func TestSpeculativeLaneInvariants(t *testing.T) {
	landings, speculated, relanded := 0, 0, 0
	rapid.Check(t, func(t *rapid.T) {
		m := newLane(t, t, rapid.IntRange(1, 3).Draw(t, "width"))
		m.drive(rapid.IntRange(10, 200).Draw(t, "steps"))
		landings, speculated, relanded = landings+m.landed, speculated+m.specLanded, relanded+m.relanded
	})
	t.Logf("landings %d, verified behind the head %d, landed after an invalidation %d", landings, speculated, relanded)
	if landings == 0 || speculated == 0 || relanded == 0 {
		t.Fatal("the property did not exercise every kind of landing")
	}
}

// fixture for the table tests: n jobs submitted, the head and the jobs behind it built
// as a chain with width w.
func chainOf(t *testing.T, n, w int) *lane {
	t.Helper()
	m := newLane(t, nil, w)
	for i := range n {
		path := []string{fmt.Sprintf("pkg/f%d.py", i)}
		evs, err := m.s.Decide(lease.Acquire{Agent: "a", Goal: "g", Paths: path}, time.Date(2026, 11, 9, 12, 0, 0, 0, time.UTC))
		if err != nil {
			t.Fatal(err)
		}
		for _, ev := range evs {
			if err := errors.Join(m.s.Apply(ev), m.replica.Apply(replay(t, ev))); err != nil {
				t.Fatal(err)
			}
		}
		must(t, m.step(queue.Submit{Agent: "a", LeaseID: evs[len(evs)-1].Lease.Lease.ID, Workspace: "/w", Candidate: fmt.Sprintf("c%d", i)}, time.Time{}))
	}
	for i := range min(n, w) {
		id := m.s.Queue.Lane[i]
		base := m.s.Queue.Trunk
		if i > 0 {
			base = m.s.Queue.Jobs[m.s.Queue.Lane[i-1]].Rebased
		}
		must(t, m.step(queue.CheckDone{Job: id, MergeBase: "b", Paths: m.s.Lease.Leases[m.s.Queue.Jobs[id].LeaseID].Patterns(), Width: w}, time.Time{}))
		must(t, m.step(queue.RebaseDone{Job: id, Base: base, Rebased: "r" + id, Width: w}, time.Time{}))
		must(t, m.step(queue.StartVerify{Job: id, Width: w}, time.Time{}))
	}
	return m
}

func must(t tb, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func eventsOf(t *testing.T, m *lane, cmd lease.Command) []queue.Event {
	t.Helper()
	evs, err := m.s.Decide(cmd, time.Date(2026, 11, 9, 13, 0, 0, 0, time.UTC))
	if err != nil {
		t.Fatalf("Decide(%#v): %v", cmd, err)
	}
	var out []queue.Event
	for _, ev := range evs {
		if err := m.s.Apply(ev); err != nil {
			t.Fatal(err)
		}
		if ev.Queue != nil {
			out = append(out, *ev.Queue)
		}
	}
	return out
}

func invalidated(evs []queue.Event) map[string]queue.Event {
	out := map[string]queue.Event{}
	for _, e := range evs {
		if e.Type == queue.JobVerifyInvalidated {
			out[e.Job] = e
		}
	}
	return out
}

func TestInvalidation(t *testing.T) {
	fail := queue.Verdict{Verdict: queue.VerdictFail, Codes: []string{"vacuous_test"}}
	cases := []struct {
		name string
		cmd  func(m *lane) lease.Command
		want []string // the jobs sent back to checked, in this batch
	}{
		{"head fails verification", func(*lane) lease.Command { return queue.VerifyDone{Job: "J1", Attempt: 1, Verdict: fail} }, []string{"J2", "J3"}},
		{"head verifier error", func(*lane) lease.Command {
			return queue.VerifyDone{Job: "J1", Attempt: 1, Verdict: queue.Verdict{Verdict: queue.VerdictError}}
		}, []string{"J2", "J3"}},
		{"middle job fails: only what is behind it", func(*lane) lease.Command { return queue.VerifyDone{Job: "J2", Attempt: 1, Verdict: fail} }, []string{"J3"}},
		{"last job fails: nothing behind it", func(*lane) lease.Command { return queue.VerifyDone{Job: "J3", Attempt: 1, Verdict: fail} }, nil},
		{"head flaky retry keeps the chain", func(*lane) lease.Command {
			return queue.VerifyDone{Job: "J1", Attempt: 1, Verdict: queue.Verdict{Verdict: queue.VerdictFail, Codes: []string{"pass_to_pass_failed"}}}
		}, nil},
		{"head parked keeps the chain: approval lands the same commit", func(*lane) lease.Command {
			return queue.VerifyDone{Job: "J1", Attempt: 1, Verdict: queue.Verdict{Verdict: queue.VerdictNeedsHuman}}
		}, nil},
		{"head passes keeps the chain", func(*lane) lease.Command {
			return queue.VerifyDone{Job: "J1", Attempt: 1, Verdict: queue.Verdict{Verdict: queue.VerdictPass}}
		}, nil},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			m := chainOf(t, 4, 3)
			before := m.s.Queue.Jobs["J2"]
			evs := eventsOf(t, m, c.cmd(m))
			inv := invalidated(evs)
			if got := slices.Sorted(func(yield func(string) bool) {
				for id := range inv {
					if !yield(id) {
						return
					}
				}
			}); !slices.Equal(got, c.want) {
				t.Fatalf("invalidated %v, want %v (events %v)", got, c.want, evs)
			}
			for _, id := range c.want {
				e, j := inv[id], m.s.Queue.Jobs[id]
				if j.State != queue.Checked || j.Rebased != "" || j.SpeculativeOn != nil || e.Attempt != 1 || e.BuiltOn == "" || e.Reason == "" || e.Seconds <= 0 {
					t.Fatalf("%s: %+v after %+v", id, j, e)
				}
			}
			if len(c.want) == 0 && m.s.Queue.Jobs["J2"].Rebased != before.Rebased {
				t.Fatal("a job behind one that can still land as verified was disturbed")
			}
		})
	}
	// Surface review F2: the human stops a job that is not parked, anywhere in the lane, and what is built behind it is invalidated.
	t.Run("human rejects a verifying head: what is built behind it goes back to check", func(t *testing.T) {
		m := chainOf(t, 4, 3)
		evs := eventsOf(t, m, queue.HumanReject{Job: "J1", Message: "stop"})
		if j := m.s.Queue.Jobs["J1"]; j.State != queue.Rejected || j.Rejection.Reason != queue.HumanRejected || slices.Contains(m.s.Queue.Lane, "J1") {
			t.Fatalf("J1 after the human's reject: %+v", j)
		}
		if inv := invalidated(evs); len(inv) != 2 || inv["J2"].BuiltOn != "J1" || inv["J3"].BuiltOn != "J1" {
			t.Fatalf("invalidated %v", evs)
		}
	})
	t.Run("human rejects a verifying job behind the head: only what is behind it", func(t *testing.T) {
		m := chainOf(t, 4, 3)
		evs := eventsOf(t, m, queue.HumanReject{Job: "J2"})
		if inv := invalidated(evs); len(inv) != 1 || inv["J3"].BuiltOn != "J2" || m.s.Queue.Jobs["J1"].State != queue.Verifying {
			t.Fatalf("invalidated %v; J1 %s", evs, m.s.Queue.Jobs["J1"].State)
		}
	})
	t.Run("human rejects a submitted job at the back of the lane", func(t *testing.T) {
		m := chainOf(t, 4, 3)
		if evs := eventsOf(t, m, queue.HumanReject{Job: "J4"}); len(invalidated(evs)) != 0 || m.s.Queue.Jobs["J4"].State != queue.Rejected {
			t.Fatalf("%v", evs)
		}
	})
	t.Run("a job in landing always finishes: the human cannot reject it", func(t *testing.T) {
		m := chainOf(t, 2, 1)
		eventsOf(t, m, queue.VerifyDone{Job: "J1", Attempt: 1, Verdict: queue.Verdict{Verdict: queue.VerdictPass}})
		if _, err := m.s.Decide(queue.HumanReject{Job: "J1"}, time.Now()); !errors.Is(err, queue.ErrWrongState) {
			t.Fatalf("a landing job: %v", err)
		}
	})
	t.Run("head rebased under a trunk move", func(t *testing.T) {
		m := chainOf(t, 3, 2)
		eventsOf(t, m, queue.VerifyDone{Job: "J1", Attempt: 1, Verdict: queue.Verdict{Verdict: queue.VerdictPass}}) // landing
		eventsOf(t, m, queue.ObserveTrunk{Tip: "x9"})
		evs := eventsOf(t, m, queue.RebaseDone{Job: "J1", Base: "x9", Rebased: "r9", Moved: true, Width: 2})
		if inv := invalidated(evs); len(inv) != 1 || inv["J2"].BuiltOn != "J1" {
			t.Fatalf("a head rebased under a trunk move must invalidate what is built on it: %v", evs)
		}
	})
	t.Run("head restarted after a crash", func(t *testing.T) {
		m := chainOf(t, 2, 1) // J1 verifying; J2 submitted
		eventsOf(t, m, queue.CheckDone{Job: "J2", MergeBase: "b", Paths: []string{"pkg/f1.py"}, Width: 2})
		eventsOf(t, m, queue.RebaseDone{Job: "J2", Base: "rJ1", Rebased: "rJ2", Width: 2})
		eventsOf(t, m, queue.RebaseDone{Job: "J1", Base: "x9", Rebased: "r9", Moved: true}) // J1 back in rebased
		eventsOf(t, m, queue.RebaseDone{Job: "J2", Base: "r9", Rebased: "rJ2b", Width: 2})
		evs := eventsOf(t, m, queue.Restart{Job: "J1"})
		if inv := invalidated(evs); len(inv) != 1 || inv["J2"].BuiltOn != "J1" || m.s.Queue.Jobs["J2"].State != queue.Checked {
			t.Fatalf("restart: %v", evs)
		}
	})
	t.Run("a speculative rebase must build on the job ahead", func(t *testing.T) {
		m := chainOf(t, 3, 1) // only J1 built
		must(t, m.step(queue.CheckDone{Job: "J2", MergeBase: "b", Paths: []string{"pkg/f1.py"}, Width: 2}, time.Time{}))
		for _, base := range []string{"t0", "rX"} {
			if _, err := m.s.Decide(queue.RebaseDone{Job: "J2", Base: base, Rebased: "r2", Width: 2}, time.Now()); !errors.Is(err, queue.ErrNotYet) {
				t.Fatalf("base %s: %v", base, err)
			}
		}
		evs := eventsOf(t, m, queue.RebaseDone{Job: "J2", Base: "rJ1", Rebased: "rJ2", Width: 2})
		if evs[0].Type != queue.JobRebased || !slices.Equal(evs[0].SpeculativeOn, []string{"J1"}) {
			t.Fatalf("%+v", evs)
		}
		if _, err := m.s.Decide(queue.CheckDone{Job: "J3", MergeBase: "b", Paths: []string{"pkg/f2.py"}, Width: 2}, time.Now()); !errors.Is(err, queue.ErrNotHead) {
			t.Fatalf("J3 is outside a window of 2: %v", err)
		}
		// A speculative rebase that reaches outside the lease waits for the head instead of rejecting.
		m2 := chainOf(t, 2, 1)
		must(t, m2.step(queue.CheckDone{Job: "J2", MergeBase: "b", Paths: []string{"pkg/f1.py"}, Width: 2}, time.Time{}))
		if _, err := m2.s.Decide(queue.RebaseDone{Job: "J2", Base: "rJ1", Rebased: "rJ2", Paths: []string{"pkg/f0.py"}, Width: 2}, time.Now()); !errors.Is(err, queue.ErrNotYet) {
			t.Fatalf("fence behind the head: %v", err)
		}
	})
	t.Run("a speculative job that passed waits, then lands on the head's commit", func(t *testing.T) {
		m := chainOf(t, 2, 2)
		eventsOf(t, m, queue.VerifyDone{Job: "J2", Attempt: 1, Verdict: queue.Verdict{Verdict: queue.VerdictPass}})
		if _, err := m.s.Decide(queue.LandDone{Job: "J2"}, time.Now()); !errors.Is(err, queue.ErrNotHead) {
			t.Fatalf("J2 cannot land before J1: %v", err)
		}
		if got := m.s.Queue.Ready(2); len(got) != 1 || got[0].ID != "J1" {
			t.Fatalf("a passed job behind the head is not the lander's to work: %v", got)
		}
		eventsOf(t, m, queue.VerifyDone{Job: "J1", Attempt: 1, Verdict: queue.Verdict{Verdict: queue.VerdictPass}})
		eventsOf(t, m, queue.LandDone{Job: "J1"})
		if evs := eventsOf(t, m, queue.LandDone{Job: "J2"}); evs[0].Type != queue.JobLanded || m.s.Queue.Trunk != "rJ2" {
			t.Fatalf("%+v trunk %s", evs, m.s.Queue.Trunk)
		}
	})
}

// With width 1 (or 0, which every command before 0.1.0 sends) nothing behind the head moves.
func TestWidthOneIsTheSerialLane(t *testing.T) {
	for _, w := range []int{0, 1} {
		m := chainOf(t, 3, 1)
		for _, cmd := range []lease.Command{
			queue.CheckDone{Job: "J2", MergeBase: "b", Paths: []string{"pkg/f1.py"}, Width: w},
			queue.Reject{Job: "J2", Rejection: queue.Rejection{Reason: queue.MergeCommit}, Width: w},
		} {
			if _, err := m.s.Decide(cmd, time.Now()); !errors.Is(err, queue.ErrNotHead) {
				t.Fatalf("width %d, %#v: %v", w, cmd, err)
			}
		}
		if got := m.s.Queue.Ready(w); len(got) != 1 || got[0].ID != "J1" {
			t.Fatalf("width %d: ready %v", w, got)
		}
	}
}
