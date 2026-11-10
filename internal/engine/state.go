package engine

import (
	"fmt"
	"slices"
	"time"

	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
)

// State is everything the log projects to. Both halves are pure; this file
// is the only place they meet, so "a landing and its lease change are one
// batch" (review A3) is true in exactly one function.
type State struct {
	Lease   *lease.State
	Queue   *queue.State
	Digests digests // the newest landings' digests, for trunk_digest
}

// digestWindow is how many landings trunk_digest answers from memory.
const digestWindow = 1024

// digests is a bounded window of job_landed digests with their event ids. It is
// kept beside Apply because a digest's cursor is the event's id, which Apply never sees.
type digests struct {
	floor   int64 // the id of the newest entry dropped from the window; 0 if none was
	entries []DigestEntry
}

func (d *digests) record(id int64, ev Event) {
	if ev.Queue == nil || ev.Queue.Type != queue.JobLanded || ev.Queue.Digest == nil {
		return
	}
	d.entries = append(d.entries, DigestEntry{EventID: id, Digest: *ev.Queue.Digest})
	if len(d.entries) > digestWindow {
		d.floor = d.entries[0].EventID
		d.entries = slices.Delete(d.entries, 0, 1)
	}
}

// NewState returns the empty state a replay starts from.
func NewState(p lease.Policy) *State {
	return &State{Lease: lease.NewState(p), Queue: queue.NewState()}
}

// Event is one fact from either half.
type Event struct {
	Lease *lease.Event
	Queue *queue.Event
}

// Type is the name the log stores.
func (e Event) Type() string {
	if e.Queue != nil {
		return string(e.Queue.Type)
	}
	return string(e.Lease.Type)
}

func (e Event) payload() any {
	if e.Queue != nil {
		return e.Queue
	}
	return e.Lease
}

// Apply folds one event into the half it belongs to.
func (s *State) Apply(ev Event) error {
	if ev.Queue != nil {
		return s.Queue.Apply(*ev.Queue)
	}
	return s.Lease.Apply(*ev.Lease)
}

// Decide routes a command by type. A queue command's events come with the
// lease events they imply: submitting freezes the lease, landing releases it,
// rejecting hands it back to the agent (or frees it, if the agent's token has ended).
func (s *State) Decide(cmd lease.Command, now time.Time) ([]Event, error) {
	qc, ok := cmd.(queue.Command)
	if !ok {
		evs, err := s.Lease.Decide(cmd, now)
		return wrapLease(evs), err
	}
	qevs, err := s.Queue.Decide(qc, s.Lease, now)
	if err != nil {
		return nil, err
	}
	var out []Event
	for i := range qevs {
		qe := &qevs[i]
		switch qe.Type {
		case queue.JobSubmitted:
			// Freeze first: a lease that is lapsed, released, frozen or someone
			// else's is refused here, and then there is no job at all. That is
			// the fence at submit. It also renews the agent's other leases,
			// since this is a call from the agent.
			evs, err := s.Lease.Decide(lease.Freeze{Agent: qe.Agent, LeaseID: qe.LeaseID}, now)
			if err != nil {
				return nil, err
			}
			out = append(out, wrapLease(evs)...)
			if denied(evs) {
				return out, nil
			}
			out = append(out, Event{Queue: qe})
		case queue.JobLanded, queue.JobRejected:
			to := lease.Active
			if qe.Type == queue.JobLanded {
				to = lease.Released
			}
			evs, err := s.Lease.Decide(lease.Settle{LeaseID: qe.LeaseID, To: to}, now)
			if err != nil {
				return nil, fmt.Errorf("settle lease of %s: %w", qe.Job, err)
			}
			out = append(append(out, Event{Queue: qe}), wrapLease(evs)...)
		case queue.TrunkInitialized, queue.TrunkMovedEvent, queue.QueuePaused, queue.QueueResumed, queue.JobResubmitted,
			queue.JobChecked, queue.JobRebased, queue.JobVerifyStarted, queue.JobVerifyResult, queue.JobParked,
			queue.JobLanding, queue.JobRestarted, queue.JobVerifyInvalidated, queue.QueueDrainStarted, queue.QueueDrainEnded,
			queue.JobStepFailing, queue.JobStepRecovered:
			out = append(out, Event{Queue: qe})
		}
	}
	return out, nil
}

func denied(evs []lease.Event) bool {
	for _, ev := range evs {
		if ev.Type == lease.LeaseDenied {
			return true
		}
	}
	return false
}

func wrapLease(evs []lease.Event) []Event {
	out := make([]Event, len(evs))
	for i := range evs {
		out[i] = Event{Lease: &evs[i]}
	}
	return out
}
