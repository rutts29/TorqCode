// Package queue is the pure core of the landing lane. Decide turns a command
// into events; Apply folds one event into State. Like package lease it reads
// no clock and touches no disk: the lander does the git and Docker work and
// reports what it found as commands, so replaying the log rebuilds exactly the
// same queue, and every rule here can be tested without a repository.
package queue

import (
	"errors"
	"fmt"
	"slices"
	"time"
)

// JobState is where a landing job is. Allowed moves are in canMove.
type JobState string

const (
	Submitted  JobState = "submitted"   // accepted; its lease is frozen
	Checked    JobState = "checked"     // inside its lease, not a merge, not empty
	Rebased    JobState = "rebased"     // squashed onto a trunk tip, or onto the job ahead's commit; that exact commit gets verified
	Verifying  JobState = "verifying"   // attempt n is running, or must run again
	NeedsHuman JobState = "needs_human" // parked: it holds the lane until a person decides
	Landing    JobState = "landing"     // old and new are on record; the ref may or may not have moved (behind the head: it cannot yet)
	Landed     JobState = "landed"      // terminal
	Rejected   JobState = "rejected"    // terminal
)

// canMove is the transition table of the lane (brief §4.3).
//
//	submitted -> checked -> rebased -> verifying -> landing -> landed
//	any non-terminal state -> rejected
//	verifying -> verifying          the flaky retry, or a new attempt after a crash
//	verifying -> needs_human -> landing
//	verifying, landing -> rebased   trunk moved under the job
//	checked, rebased -> submitted   crash recovery: redo from check
//	rebased, verifying, needs_human, landing -> checked
//	                                invalidated: the job it was built on will not land as verified
func canMove(from, to JobState) bool {
	switch from {
	case Submitted:
		return to == Checked || to == Rejected
	case Checked:
		return to == Rebased || to == Submitted || to == Rejected
	case Rebased:
		return to == Verifying || to == Submitted || to == Rejected || to == Checked
	case Verifying:
		return to == Verifying || to == Landing || to == NeedsHuman || to == Rebased || to == Rejected || to == Checked
	case NeedsHuman:
		return to == Landing || to == Rejected || to == Checked
	case Landing:
		return to == Landed || to == Rebased || to == Rejected || to == Checked
	case Landed, Rejected:
		return false
	}
	return false
}

// Terminal reports whether no event can move a job in this state.
func (s JobState) Terminal() bool { return s == Landed || s == Rejected }

// Built reports whether the job has a rebased commit that a job behind it may build on.
func (s JobState) Built() bool {
	return s == Rebased || s == Verifying || s == NeedsHuman || s == Landing
}

// RejectReason is a fixed vocabulary, because agents act on it.
type RejectReason string

const (
	OutOfLease           RejectReason = "out_of_lease"
	LeaseLost            RejectReason = "lease_lost"
	BadCandidate         RejectReason = "bad_candidate"
	MergeCommit          RejectReason = "merge_commit"
	EmptyDiff            RejectReason = "empty_diff"
	RebaseConflict       RejectReason = "rebase_conflict"
	ConflictMarkers      RejectReason = "conflict_markers" // the change adds a conflict block (workspace.MarkerRule): never retried
	VerificationFailed   RejectReason = "verification_failed"
	VerifierError        RejectReason = "verifier_error"
	TrunkMovedExternally RejectReason = "trunk_moved_externally"
	HumanRejected        RejectReason = "human_rejected"
)

// Rejection is the structured reason an agent can act on.
type Rejection struct {
	Reason    RejectReason  `json:"reason"`
	Message   string        `json:"message,omitempty"`
	Paths     []string      `json:"paths,omitempty"`     // out_of_lease, rebase_conflict, conflict_markers
	Tests     []FailingTest `json:"tests,omitempty"`     // verification_failed
	Retry     RetryPath     `json:"retry,omitempty"`     // verification_failed: which way the rule went
	Conflicts []Overlap     `json:"conflicts,omitempty"` // rebase_conflict: what landed on each file meanwhile
}

// Overlap is one landing on trunk, since a candidate's base, that touched a file the
// candidate does not merge on. Job, Agent and Goal (the agent's words) are empty for a
// commit fleet did not land; Path and SHA alone when nothing landed on the file.
type Overlap struct {
	Path  string `json:"path"`
	SHA   string `json:"sha,omitempty"`
	Job   string `json:"job,omitempty"`
	Agent string `json:"agent,omitempty"`
	Goal  string `json:"goal,omitempty"`
}

// RetryPath says how a failed verification reached its rejection.
type RetryPath string

const (
	NoRetryStatic RetryPath = "no_retry_static" // every reason was static: a rerun could not change it
	Retried       RetryPath = "retried"         // a test failed, so it ran again, and failed again
	RerunInCheck  RetryPath = "rerun_in_check"  // the checker ran its failing tests again itself, and the verdict held
)

// FailingTest is one test id with the first lines of its failure.
type FailingTest struct {
	ID      string `json:"id"`
	Message string `json:"message,omitempty"`
}

// Verdict values, as the checker prints them.
const (
	VerdictPass       = "pass"
	VerdictFail       = "fail"
	VerdictNeedsHuman = "needs_human"
	VerdictError      = "error"
)

// Verdict is what the log keeps of a verifier run; the full JSON stays on disk.
type Verdict struct {
	Verdict string        `json:"verdict"`
	Summary string        `json:"summary,omitempty"` // the checker's reason codes and messages
	Codes   []string      `json:"codes,omitempty"`   // the reason codes alone: what the retry rule reads
	Failing []FailingTest `json:"failing,omitempty"`
	// Rerun: the checker already ran this verdict's failing tests again (each on its own, then, unless one failed
	// again, the whole suite), so the verdict is final and the lane does not retry it (verifier/README.md).
	Rerun bool `json:"rerun,omitempty"`
	// Flaky: tests that failed in this verification and passed when the checker ran them again (C2).
	Flaky []string `json:"flaky,omitempty"`
}

// Job is one landing, from submit to a terminal state.
type Job struct {
	ID        string   `json:"id"`
	Agent     string   `json:"agent"`
	LeaseID   string   `json:"lease_id"`
	Epoch     uint64   `json:"epoch"` // the lease's fencing epoch when submitted
	Workspace string   `json:"workspace"`
	Candidate string   `json:"candidate"`
	State     JobState `json:"state"`

	MergeBase string   `json:"merge_base,omitempty"`
	Paths     []string `json:"paths,omitempty"` // every path it touches, both sides of a rename
	Base      string   `json:"base,omitempty"`  // the trunk tip it was rebased onto, or the rebased commit of the job ahead
	// SpeculativeOn lists the jobs ahead, unlanded when it was rebased, whose commits
	// Base holds: it lands only after they do, and is verified again if one does not.
	SpeculativeOn []string `json:"speculative_on,omitempty"`
	Rebased       string   `json:"rebased,omitempty"` // the exact commit under verification
	Commits       int      `json:"commits,omitempty"` // how many candidate commits it squashes
	Old           string   `json:"old,omitempty"`     // landing: the tip the CAS expects
	New           string   `json:"new,omitempty"`     // landing: the verified SHA

	Attempt  int          `json:"attempt,omitempty"`        // never resets, so a result from an older run can never match (A16)
	Spent    float64      `json:"verify_seconds,omitempty"` // finished attempts on the current Rebased, in seconds
	Failures int          `json:"failures,omitempty"`       // failed verifications of the current Rebased
	Approved bool         `json:"approved,omitempty"`       // a human accepted its flags; a re-verify does not park it again
	Flaky    []string     `json:"flaky,omitempty"`          // failed once, then passed (C2)
	Verdict  *Verdict     `json:"verdict,omitempty"`        // the latest
	Failing  *StepFailure `json:"failing,omitempty"`        // a step the lander retries has failed since Since (job_step_failing)

	Rejection *Rejection `json:"rejection,omitempty"`
	Times     Times      `json:"times"`
}

// StepFailure is the first failure of a run of failed retries of one step.
type StepFailure struct {
	Step  string    `json:"step"`
	Error string    `json:"error"`
	Since time.Time `json:"since,omitzero"`
}

// Times are when a job reached each stage: the benchmark's queue-wait numbers.
type Times struct {
	Submitted    time.Time `json:"submitted,omitzero"`
	Checked      time.Time `json:"checked,omitzero"`
	Rebased      time.Time `json:"rebased,omitzero"`
	VerifyStart  time.Time `json:"verify_start,omitzero"`
	AttemptStart time.Time `json:"attempt_start,omitzero"` // the current attempt's start
	Landing      time.Time `json:"landing,omitzero"`
	Done         time.Time `json:"done,omitzero"`
}

// Settled reports whether land_wait should return: nothing more happens
// without someone acting.
func (j Job) Settled() bool { return j.State.Terminal() || j.State == NeedsHuman }

// TrunkMove is an observed trunk tip that no landing explains.
type TrunkMove struct {
	Expected string `json:"expected"`
	Observed string `json:"observed"`
}

// State is the projection of the event log that landing decisions need.
type State struct {
	Trunk      string         // what trunk's tip should be: the init SHA, the last landing, or an accepted move
	Paused     bool           // a human asked
	Draining   bool           // a human asked: the lane finishes what it has and takes no new submit until restart
	TrunkMoved *TrunkMove     // set until a human accepts it
	Jobs       map[string]Job // every job ever submitted: a history looked up by id, never scanned per command
	Lane       []string       // non-terminal jobs, oldest first; only Lane[0] is ever worked on
	NextJob    int

	byLease map[string][]string          // lease -> its jobs, for submit's dedupe
	landed  map[string]map[string]string // agent -> workspace -> candidate of its latest landing
}

// NewState returns the empty state a replay starts from.
func NewState() *State {
	return &State{Jobs: map[string]Job{}, NextJob: 1, byLease: map[string][]string{}, landed: map[string]map[string]string{}}
}

// LastLanded is, per workspace, the candidate of the agent's latest landing.
func (s *State) LastLanded(agent string) map[string]string { return s.landed[agent] }

// Head returns the oldest non-terminal job.
func (s *State) Head() (Job, bool) {
	if len(s.Lane) == 0 {
		return Job{}, false
	}
	return s.Jobs[s.Lane[0]], true
}

// Next returns the job the lander should work on, if any. A parked job holds
// the lane but needs nothing from the lander. A job already in landing always
// finishes, paused or not: its outcome is decided and only the ref is left.
func (s *State) Next() (Job, bool) {
	j, ok := s.Head()
	if !ok || j.State == NeedsHuman {
		return Job{}, false
	}
	return j, j.State == Landing || (!s.Paused && s.TrunkMoved == nil)
}

// Ready lists the jobs the lander should work on with up to w verifications at once:
// the head as Next says, then, if the lane runs, each job inside the window that can
// move without the ones ahead landing. A job behind the head that is parked or has
// passed (landing) waits for them; one that is checked rebases once the job ahead has
// a commit to build on. It is a function of (state, w) only: the scheduling choice is
// as replayable as everything else here.
func (s *State) Ready(w int) []Job {
	var out []Job
	if j, ok := s.Next(); ok {
		out = append(out, j)
	}
	for i := 1; i < min(w, len(s.Lane)) && !s.Paused && s.TrunkMoved == nil; i++ {
		switch j := s.Jobs[s.Lane[i]]; j.State {
		case Submitted, Rebased, Verifying:
			out = append(out, j)
		case Checked:
			if s.Jobs[s.Lane[i-1]].State.Built() {
				out = append(out, j)
			}
		case NeedsHuman, Landing, Landed, Rejected:
		}
	}
	return out
}

// ErrCorrupt means an event cannot follow the state it is applied to.
var ErrCorrupt = errors.New("queue event does not apply to state")

// Apply folds one event into the state. It validates every job move, so a log
// that does not replay cleanly stops the daemon instead of diverging.
func (s *State) Apply(ev Event) error {
	j, known := s.Jobs[ev.Job]
	from := j.State
	switch ev.Type {
	case TrunkInitialized:
		s.Trunk = ev.Tip
		return nil
	case TrunkMovedEvent:
		s.TrunkMoved = &TrunkMove{Expected: s.Trunk, Observed: ev.Tip}
		return nil
	case QueuePaused:
		s.Paused = true
		return nil
	case QueueResumed:
		if ev.Tip != "" {
			s.Trunk = ev.Tip
		}
		s.Paused, s.TrunkMoved = false, nil
		return nil
	case JobResubmitted:
		return nil // the record is the point
	case QueueDrainStarted, QueueDrainEnded:
		s.Draining = ev.Type == QueueDrainStarted
		return nil
	case JobStepFailing, JobStepRecovered: // a note on the job: no move
		if !known || (ev.Type == JobStepFailing && j.State.Terminal()) { // a landing's recovery follows job_landed
			return fmt.Errorf("%w: %s for %s", ErrCorrupt, ev.Type, ev.Job)
		}
		j.Failing = nil
		if ev.Type == JobStepFailing {
			j.Failing = &StepFailure{Step: ev.Step, Error: ev.Error, Since: ev.At}
		}
		s.Jobs[ev.Job] = j
		return nil
	case JobSubmitted:
		if known {
			return fmt.Errorf("%w: job %s submitted twice", ErrCorrupt, ev.Job)
		}
		s.Jobs[ev.Job] = Job{ID: ev.Job, Agent: ev.Agent, LeaseID: ev.LeaseID, Epoch: ev.Epoch, Workspace: ev.Workspace,
			Candidate: ev.Candidate, State: Submitted, Times: Times{Submitted: ev.At}}
		s.Lane = append(s.Lane, ev.Job)
		s.byLease[ev.LeaseID] = append(s.byLease[ev.LeaseID], ev.Job)
		s.NextJob++
		return nil
	case JobVerifyResult:
		if !known || from != Verifying || j.Attempt != ev.Attempt || ev.Verdict == nil {
			return fmt.Errorf("%w: result for %s attempt %d", ErrCorrupt, ev.Job, ev.Attempt)
		}
		j.Verdict, j.Flaky, j.Spent = ev.Verdict, append(j.Flaky, ev.Flaky...), j.Spent+ev.At.Sub(j.Times.AttemptStart).Seconds()
		if ev.Verdict.Verdict == VerdictFail {
			j.Failures++
		}
		s.Jobs[ev.Job] = j
		return nil
	case JobChecked:
		j.State, j.MergeBase, j.Paths, j.Times.Checked = Checked, ev.MergeBase, ev.Paths, ev.At
	case JobRebased: // a new commit to verify: earlier failures say nothing about it
		j.State, j.Base, j.Rebased, j.Commits, j.Failures, j.Old, j.New, j.Times.Rebased = Rebased, ev.Base, ev.Rebased, ev.Commits, 0, "", "", ev.At
		j.SpeculativeOn, j.Spent = ev.SpeculativeOn, 0
	case JobVerifyInvalidated: // built on a commit that will not land: check again from the new tip
		j.State, j.Base, j.Rebased, j.SpeculativeOn, j.Old, j.New, j.Spent = Checked, "", "", nil, "", "", 0
	case JobVerifyStarted:
		j.State, j.Attempt, j.Times.AttemptStart = Verifying, ev.Attempt, ev.At
		if j.Times.VerifyStart.IsZero() {
			j.Times.VerifyStart = ev.At
		}
	case JobParked:
		j.State = NeedsHuman
	case JobLanding:
		j.State, j.Old, j.New, j.Approved, j.Times.Landing = Landing, ev.Old, ev.New, j.Approved || ev.Approved, ev.At
	case JobLanded:
		j.State, j.Times.Done = Landed, ev.At
		s.Trunk = j.New
		if s.landed[j.Agent] == nil {
			s.landed[j.Agent] = map[string]string{}
		}
		s.landed[j.Agent][j.Workspace] = j.Candidate
	case JobRejected:
		j.State, j.Rejection, j.Times.Done = Rejected, ev.Rejection, ev.At
	case JobRestarted:
		j.State, j.MergeBase, j.Paths, j.Base, j.Rebased, j.Commits = Submitted, "", nil, "", "", 0
	default:
		return fmt.Errorf("%w: unknown event type %q", ErrCorrupt, ev.Type)
	}
	if !known || !canMove(from, j.State) {
		return fmt.Errorf("%w: job %s cannot go from %q to %q", ErrCorrupt, ev.Job, from, j.State)
	}
	if j.State == Rejected {
		j.Failing = nil // it gave up: the rejection is the record
	}
	s.Jobs[ev.Job] = j
	if j.State.Terminal() {
		s.Lane = slices.DeleteFunc(s.Lane, func(id string) bool { return id == ev.Job })
	}
	return nil
}
