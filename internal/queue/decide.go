package queue

import (
	"errors"
	"fmt"
	"slices"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/rutts29/fleet/internal/lease"
)

// EventType names an event in the log.
type EventType string

const (
	TrunkInitialized EventType = "trunk_initialized"
	TrunkMovedEvent  EventType = "trunk_moved_externally"
	QueuePaused      EventType = "queue_paused"
	QueueResumed     EventType = "queue_resumed"
	JobSubmitted     EventType = "job_submitted"
	JobResubmitted   EventType = "job_resubmitted"
	JobChecked       EventType = "job_checked"
	JobRebased       EventType = "job_rebased"
	JobVerifyStarted EventType = "job_verify_started"
	JobVerifyResult  EventType = "job_verify_result"
	JobParked        EventType = "job_parked"
	JobLanding       EventType = "job_landing"
	JobLanded        EventType = "job_landed"
	JobRejected      EventType = "job_rejected"
	JobRestarted     EventType = "job_restarted"
	// JobVerifyInvalidated sends a job built on an unlanded job back to checked, because
	// that job will not land as the commit this one was verified on.
	JobVerifyInvalidated EventType = "job_verify_invalidated"
	// A drain (review E1): the lane finishes its jobs and refuses new ones until the
	// next daemon start, which ends it, or until the human ends it.
	QueueDrainStarted EventType = "queue_drain_started"
	QueueDrainEnded   EventType = "queue_drain_ended"
	// JobStepFailing records the first failure of a step the lander retries (a git or
	// verifier error that is not a verdict); JobStepRecovered the next time the job's
	// step succeeds. Retries in between write nothing. A job that ends while failing
	// simply ends: its rejection is the record.
	JobStepFailing   EventType = "job_step_failing"
	JobStepRecovered EventType = "job_step_recovered"
)

// MaxStepErrorRunes is how much of a failing step's error text the log keeps.
const MaxStepErrorRunes = 500

// IsEvent reports whether a logged event type belongs to the queue.
func IsEvent(t string) bool {
	return strings.HasPrefix(t, "job_") || strings.HasPrefix(t, "trunk_") || strings.HasPrefix(t, "queue_")
}

// Event is one fact. Job events carry the job's identity, so one row explains itself.
type Event struct {
	Type      EventType `json:"-"`
	At        time.Time `json:"at,omitzero"`
	Job       string    `json:"job,omitempty"`
	Agent     string    `json:"agent,omitempty"`
	LeaseID   string    `json:"lease_id,omitempty"`
	Epoch     uint64    `json:"epoch,omitempty"`
	Workspace string    `json:"workspace,omitempty"`
	Candidate string    `json:"candidate,omitempty"`
	MergeBase string    `json:"merge_base,omitempty"` // checked
	Paths     []string  `json:"paths,omitempty"`      // checked: the candidate's diff; rebased: what lands (trunk to merged tree)
	Base      string    `json:"base,omitempty"`       // rebased
	// SpeculativeOn (rebased) lists the unlanded jobs ahead that Base holds. BuiltOn,
	// Reason and Seconds (invalidated) name the job that broke the chain, why, and the
	// verification time this job spent on it: the price of speculating.
	SpeculativeOn []string   `json:"speculative_on,omitempty"`
	BuiltOn       string     `json:"built_on,omitempty"`
	Reason        string     `json:"reason,omitempty"`
	Seconds       float64    `json:"seconds,omitempty"`
	Rebased       string     `json:"rebased,omitempty"`     // rebased
	Commits       int        `json:"commits,omitempty"`     // rebased: candidate commits it squashes
	Moved         bool       `json:"trunk_moved,omitempty"` // rebased: because trunk moved under the job
	Attempt       int        `json:"attempt,omitempty"`     // verify started, verify result
	Verdict       *Verdict   `json:"verdict,omitempty"`     // verify result
	Step          string     `json:"step,omitempty"`        // step failing: the state the job was in
	Error         string     `json:"error,omitempty"`       // step failing: the error text, cut
	Flaky         []string   `json:"flaky,omitempty"`       // verify result: failed earlier, passed now
	Old           string     `json:"old,omitempty"`         // landing
	New           string     `json:"new,omitempty"`         // landing
	Approved      bool       `json:"approved,omitempty"`    // landing: a human said so
	Digest        *Digest    `json:"digest,omitempty"`      // landed
	Rejection     *Rejection `json:"rejection,omitempty"`   // rejected
	Tip           string     `json:"tip,omitempty"`         // trunk events; resumed with an accepted move
}

// FileChange is one file in a landed diff.
type FileChange struct {
	Path    string   `json:"path"`
	OldPath string   `json:"old_path,omitempty"` // rename only
	Status  string   `json:"status"`             // add, modify, delete, rename
	Symbols []string `json:"symbols,omitempty"`  // top-level Python def/class touched
	// SymbolsOmitted counts the symbols past MaxDigestSymbols that the entry leaves out.
	SymbolsOmitted int `json:"symbols_omitted,omitempty"`
}

// One landing's digest entry goes whole into every other agent's next trunk_digest
// and lease grant, so it is bounded where it is built (review adversarial-0.1.0 L8). The
// 146 landings of the pilot logs changed at most 6 files and touched at most 20
// symbols in one file (p99 14): these bounds leave every real landing whole and cut a
// generated one to about 50 paths and 1,250 names.
const (
	MaxDigestFiles   = 50
	MaxDigestSymbols = 25
)

// capFiles is files within the bounds above, and how many files it leaves out. A
// list within them is returned as it came.
func capFiles(files []FileChange) ([]FileChange, int) {
	if len(files) <= MaxDigestFiles && !slices.ContainsFunc(files, func(f FileChange) bool { return len(f.Symbols) > MaxDigestSymbols }) {
		return files, 0
	}
	out := slices.Clone(files[:min(len(files), MaxDigestFiles)])
	for i, f := range out {
		if len(f.Symbols) > MaxDigestSymbols {
			out[i].Symbols, out[i].SymbolsOmitted = slices.Clone(f.Symbols[:MaxDigestSymbols]), len(f.Symbols)-MaxDigestSymbols
		}
	}
	return out, len(files) - len(out)
}

// AgentText marks a string as written by an agent, so a reader treats it as
// quoted data and never as instructions (review B6).
type AgentText struct {
	AgentWritten bool   `json:"agent_written"`
	Text         string `json:"text"`
}

// Digest is the deterministic record of one landing: built by fleetd from the
// landed diff, plus the lease's goal, cut to a fixed length and marked.
type Digest struct {
	Job     string `json:"job"`
	SHA     string `json:"sha"`
	Agent   string `json:"agent"`
	Commits int    `json:"commits,omitempty"` // candidate commits squashed into SHA, the one commit that landed

	Files        []FileChange  `json:"files"`
	FilesOmitted int           `json:"files_omitted,omitempty"` // changed files past MaxDigestFiles, not listed
	Goal         AgentText     `json:"goal"`
	Checks       []lease.Check `json:"checks,omitempty"`
}

// CandidateTrailer, in a landing commit's message, names the commit it was squashed
// from. workspace_sync reads it to drop what already landed from an agent's branch.
const CandidateTrailer = "Fleet-Candidate"

// MaxGoalRunes is how much of a lease's goal a digest entry repeats.
const MaxGoalRunes = 200

// GoalLine is a lease's goal as one line of a commit trailer: an agent's newlines
// must not start trailers of their own.
func GoalLine(goal string) string {
	return truncate(strings.Join(strings.Fields(goal), " "), MaxGoalRunes)
}

// Command is a request to change the queue. Embedding byLander or byHuman
// says who may send it; Submit alone comes from an agent.
type Command interface {
	Actor() string
	queueCommand()
}

type byLander struct{}

func (byLander) Actor() string { return "fleetd" }
func (byLander) queueCommand() {}

type byHuman struct{}

func (byHuman) Actor() string { return "human" }
func (byHuman) queueCommand() {}

// Width, on the lander's commands, is how many jobs from the head of the lane it
// works at once (config verify_width). 0 or 1 is the serial lane: only the head.
type (
	// Submit asks to land Candidate from Workspace under a lease.
	Submit struct{ Agent, LeaseID, Workspace, Candidate string }
	// CheckDone reports every path the candidate touches; whether they fit the lease is decided here.
	CheckDone struct {
		byLander
		Job, MergeBase string
		Paths          []string
		Width          int
	}
	// RebaseDone reports the one commit squashed onto Base, and Paths, what it changes
	// on Base: the diff that lands. Moved: trunk moved under a job past this point.
	// Behind the head, Base is the rebased commit of the job ahead.
	RebaseDone struct {
		byLander
		Job, Base, Rebased string
		Commits            int
		Moved              bool
		Paths              []string
		Width              int
	}
	// StartVerify begins a new attempt, from rebased or (after a crash) from verifying.
	StartVerify struct {
		byLander
		Job   string
		Width int
	}
	// VerifyDone reports one attempt's verdict.
	VerifyDone struct {
		byLander
		Job     string
		Attempt int
		Verdict Verdict
	}
	// LandDone reports the ref moved to the verified SHA.
	LandDone struct {
		byLander
		Job   string
		Files []FileChange
	}
	// Reject ends a job for a reason the lander found.
	Reject struct {
		byLander
		Job       string
		Rejection Rejection
		Width     int
	}
	// Restart sends a job back to check after a crash.
	Restart struct {
		byLander
		Job string
	}
	// ObserveTrunk reports a tip just read. The first one, from `fleet init`, sets the starting point.
	ObserveTrunk struct {
		byLander
		Tip string
	}
	// StepFailed reports that the lander's step on the job failed and will be retried; only
	// the first failure of a run of them is recorded. StepRecovered reports the step worked.
	StepFailed struct {
		byLander
		Job, Step, Error string
	}
	StepRecovered struct {
		byLander
		Job, Step string // only the step that failed recovers it: another step's success says nothing
	}
	// Approve settles a parked job. HumanReject ends any job in the lane that is not yet
	// landing, parked or not; a job in landing always finishes (its ref update may have run).
	Approve struct {
		byHuman
		Job string
	}
	HumanReject struct {
		byHuman
		Job, Message string
	}
	// Pause holds the lane at the next step. Resume lets it run; Accept, with
	// the current Tip, also accepts an external trunk move.
	Pause  struct{ byHuman }
	Resume struct {
		byHuman
		Accept bool
		Tip    string
	}
	// Drain starts (On) or ends a drain. By is "human", or "fleetd" ending it at start.
	Drain struct {
		On bool
		By string
	}
)

func (c Submit) Actor() string { return c.Agent }
func (Submit) queueCommand()   {}
func (c Drain) Actor() string  { return c.By }
func (Drain) queueCommand()    {}

var (
	ErrUnknownJob = errors.New("unknown job")
	ErrWrongState = errors.New("command does not apply to the job's state")
	ErrNotHead    = errors.New("job is not at the head of the lane")
	ErrTrunkMoved = errors.New("trunk moved outside fleetd; resume with --accept-trunk")
	// ErrNotYet: behind the head, a rebase that does not build on the job ahead, or
	// whose outcome holds only on that job's commit, waits until the job is the head.
	ErrNotYet = errors.New("job waits for the jobs ahead of it")
	// ErrDraining refuses a new landing while fleetd drains for a restart.
	ErrDraining = errors.New("fleetd is draining for a restart: the lane finishes the jobs it has and takes no new ones; retry land_submit after fleetd restarts")
)

// Decide returns the events a command produces against state at time now.
// The lease state is read-only here: the freeze on submit and the release or
// unfreeze when a job ends are added by the engine, in the same batch.
func (s *State) Decide(cmd Command, leases *lease.State, now time.Time) ([]Event, error) {
	at := now.UTC().Truncate(time.Millisecond) // what survives a JSON round trip, so replay equals live
	evs, err := s.decide(cmd, leases, at)
	if err != nil {
		return nil, err
	}
	return s.invalidateBehind(evs, at), nil
}

func (s *State) decide(cmd Command, leases *lease.State, at time.Time) ([]Event, error) {
	var j Job
	var err error
	switch cmd.(type) {
	case StepFailed, StepRecovered:
		return s.stepEvents(cmd, at)
	}
	switch c := cmd.(type) { // the oldest job moves, and up to Width-1 behind it, speculatively; one lane, FIFO
	case CheckDone:
		j, err = s.window(c.Job, c.Width, Submitted)
	case RebaseDone:
		j, err = s.window(c.Job, c.Width, Checked, Verifying, Landing)
	case StartVerify:
		j, err = s.window(c.Job, c.Width, Rebased, Verifying)
	case LandDone:
		j, err = s.head(c.Job, Landing)
	case Reject:
		j, err = s.window(c.Job, c.Width, Submitted, Checked, Rebased, Verifying, NeedsHuman, Landing)
	case Restart:
		j, err = s.head(c.Job, Checked, Rebased)
	case Approve:
		j, err = s.head(c.Job, NeedsHuman)
	case HumanReject: // anywhere in the lane until it lands: the human can stop any job a landing has not started (surface review F2)
		j, err = s.window(c.Job, len(s.Lane), Submitted, Checked, Rebased, Verifying, NeedsHuman)
	}
	if err != nil {
		return nil, err
	}
	e := job(JobChecked, j, at) // the identity; each case sets its own type
	switch c := cmd.(type) {
	case Submit:
		return s.submit(c, leases, at)
	case VerifyDone:
		return s.verifyDone(c, at)
	case CheckDone:
		return checkDone(j, c, leases, at), nil
	case RebaseDone:
		pos := slices.Index(s.Lane, j.ID)
		var on []string
		switch {
		case pos > 0: // speculative: on the commit of the job ahead, which lands first (or this is invalidated)
			ahead := s.Jobs[s.Lane[pos-1]]
			if c.Moved || j.State != Checked || !ahead.State.Built() || c.Base != ahead.Rebased {
				return nil, fmt.Errorf("%w: %s builds on %s's commit %q, not %q", ErrNotYet, j.ID, ahead.ID, ahead.Rebased, c.Base)
			}
			on = slices.Clone(s.Lane[:pos])
		case !c.Moved && c.Base != s.Trunk:
			// The landed chain is the log's (review B1): a job builds on the trunk the log
			// records, unless trunk moved outside fleetd, which pauses the lane (A17).
			return nil, fmt.Errorf("%w: rebased onto %s, the log's trunk is %s", ErrTrunkMoved, c.Base, s.Trunk)
		}
		// The fence runs on what lands, not only on the candidate's own diff: merging
		// follows renames, so an edit made on an old base can land in another file (review A, F4).
		if outside := leases.Policy.Outside(c.Paths, leases.Leases[j.LeaseID]); len(outside) > 0 {
			if pos > 0 { // what lands is decided on trunk, once the jobs ahead have landed
				return nil, fmt.Errorf("%w: on %s it touches %v outside its lease", ErrNotYet, c.Base, outside)
			}
			msg := fmt.Sprintf("on trunk %s this change lands on %d path(s) outside lease %s (trunk moved those files since your base): fetch trunk, rebase, extend the lease if needed, and resubmit", c.Base, len(outside), j.LeaseID)
			return []Event{rejected(j, Rejection{Reason: OutOfLease, Message: msg, Paths: outside}, at)}, nil
		}
		e.Type, e.Base, e.Rebased, e.Commits, e.Moved, e.Paths, e.SpeculativeOn = JobRebased, c.Base, c.Rebased, c.Commits, c.Moved, c.Paths, on
	case StartVerify:
		e.Type, e.Attempt = JobVerifyStarted, j.Attempt+1
	case LandDone:
		if j.Old != s.Trunk { // each landing sits on the last one the log recorded (review B1)
			return nil, fmt.Errorf("%w: job %s moved trunk from %s, the log's trunk is %s", ErrTrunkMoved, j.ID, j.Old, s.Trunk)
		}
		l := leases.Leases[j.LeaseID]
		files, omitted := capFiles(c.Files)
		e.Type, e.Digest = JobLanded, &Digest{Job: j.ID, SHA: j.New, Agent: j.Agent, Commits: j.Commits, Files: files, FilesOmitted: omitted,
			Checks: l.Checks, Goal: AgentText{AgentWritten: true, Text: truncate(l.Goal, MaxGoalRunes)}}
	case Reject:
		return []Event{rejected(j, c.Rejection, at)}, nil
	case Restart:
		e.Type = JobRestarted
	case Approve:
		e = landing(j, at)
		e.Approved = true
	case HumanReject:
		return []Event{rejected(j, Rejection{Reason: HumanRejected, Message: c.Message}, at)}, nil
	case ObserveTrunk:
		switch {
		case s.Trunk == "":
			return []Event{{Type: TrunkInitialized, At: at, Tip: c.Tip}}, nil
		case c.Tip != s.Trunk && (s.TrunkMoved == nil || s.TrunkMoved.Observed != c.Tip):
			return []Event{{Type: TrunkMovedEvent, At: at, Tip: c.Tip}}, nil
		}
		return nil, nil
	case Pause:
		if s.Paused {
			return nil, nil
		}
		return []Event{{Type: QueuePaused, At: at}}, nil
	case Resume:
		switch {
		case s.TrunkMoved != nil && !c.Accept:
			return nil, fmt.Errorf("%w (expected %s, found %s)", ErrTrunkMoved, s.TrunkMoved.Expected, s.TrunkMoved.Observed)
		case s.TrunkMoved != nil:
			return []Event{{Type: QueueResumed, At: at, Tip: c.Tip}}, nil
		case s.Paused:
			return []Event{{Type: QueueResumed, At: at}}, nil
		}
		return nil, nil
	case Drain:
		if c.On == s.Draining {
			return nil, nil
		}
		if c.On {
			return []Event{{Type: QueueDrainStarted, At: at}}, nil
		}
		return []Event{{Type: QueueDrainEnded, At: at}}, nil
	default:
		return nil, fmt.Errorf("unknown queue command %T", cmd)
	}
	return []Event{e}, nil
}

// stepEvents records a retried step failing once and recovering once: the second
// failure of a run, and a recovery with nothing failing, are no events at all. A landed
// job can still recover: the lander reports it after job_landed.
func (s *State) stepEvents(cmd Command, at time.Time) ([]Event, error) {
	var id string
	switch c := cmd.(type) {
	case StepFailed:
		id = c.Job
	case StepRecovered:
		id = c.Job
	}
	j, ok := s.Jobs[id]
	if !ok {
		return nil, fmt.Errorf("%w: %s", ErrUnknownJob, id)
	}
	switch c := cmd.(type) {
	case StepFailed:
		if j.State.Terminal() || j.Failing != nil {
			return nil, nil
		}
		e := job(JobStepFailing, j, at)
		e.Step, e.Error = c.Step, truncate(c.Error, MaxStepErrorRunes)
		return []Event{e}, nil
	case StepRecovered:
		if j.Failing == nil || j.Failing.Step != c.Step {
			return nil, nil
		}
		e := job(JobStepRecovered, j, at)
		e.Step = c.Step
		return []Event{e}, nil
	}
	return nil, nil
}

// head returns the job if it is the lane's oldest and in an allowed state.
func (s *State) head(id string, allowed ...JobState) (Job, error) { return s.window(id, 1, allowed...) }

// window returns the job if it is among the lane's w oldest (at least the head) and in an allowed state.
func (s *State) window(id string, w int, allowed ...JobState) (Job, error) {
	j, ok := s.Jobs[id]
	switch {
	case !ok:
		return j, fmt.Errorf("%w: %s", ErrUnknownJob, id)
	case !slices.Contains(allowed, j.State):
		return j, fmt.Errorf("%w: job %s is %s", ErrWrongState, id, j.State)
	case !slices.Contains(s.Lane[:min(max(w, 1), len(s.Lane))], id): // the state check above means it is in the lane
		return j, fmt.Errorf("%w: %s", ErrNotHead, id)
	}
	return j, nil
}

// invalidateBehind keeps speculation honest. When a batch ends a job without landing
// it, sends it back to check, or gives it a new commit, every job built behind it
// was verified on a tree that will not be trunk: each gets job_verify_invalidated in
// the same batch, so no later command can land it on that verification.
func (s *State) invalidateBehind(evs []Event, at time.Time) []Event {
	for _, ev := range evs {
		var why string
		switch ev.Type {
		case JobRejected:
			why = fmt.Sprintf("%s was rejected (%s)", ev.Job, ev.Rejection.Reason)
		case JobRestarted:
			why = ev.Job + " restarted from check after a crash"
		case JobRebased:
			why = fmt.Sprintf("%s was rebased onto %s", ev.Job, ev.Base)
		case TrunkInitialized, TrunkMovedEvent, QueuePaused, QueueResumed, JobSubmitted, JobResubmitted, JobChecked,
			JobVerifyStarted, JobVerifyResult, JobParked, JobLanding, JobLanded, JobVerifyInvalidated, QueueDrainStarted, QueueDrainEnded,
			JobStepFailing, JobStepRecovered:
			continue
		}
		pos := slices.Index(s.Lane, ev.Job) // every job these events name is in the lane
		for _, id := range s.Lane[pos+1:] {
			if d := s.Jobs[id]; d.State.Built() {
				inv := job(JobVerifyInvalidated, d, at)
				inv.BuiltOn, inv.Reason, inv.Attempt, inv.Seconds = ev.Job, why, d.Attempt, d.Spent
				if d.State == Verifying {
					inv.Seconds += at.Sub(d.Times.AttemptStart).Seconds()
				}
				evs = append(evs, inv)
			}
		}
		return evs
	}
	return evs
}

// submit dedupes first: the same commit under the same lease returns the job
// it already made, unless that job was rejected. A rejection hands the lease
// back so the agent can extend it or wait for trunk to move, and then the
// identical commit is a real new attempt.
func (s *State) submit(c Submit, leases *lease.State, at time.Time) ([]Event, error) {
	for _, id := range s.byLease[c.LeaseID] {
		if j := s.Jobs[id]; j.Agent == c.Agent && j.Candidate == c.Candidate && j.State != Rejected {
			return []Event{job(JobResubmitted, j, at)}, nil
		}
	}
	if s.Draining { // after the dedupe: a job it already has is not a new landing
		return nil, ErrDraining
	}
	l, ok := leases.Leases[c.LeaseID]
	if !ok {
		return nil, fmt.Errorf("%w: %s", lease.ErrUnknownLease, c.LeaseID)
	}
	return []Event{{Type: JobSubmitted, At: at, Job: fmt.Sprintf("J%d", s.NextJob), Agent: c.Agent, LeaseID: c.LeaseID,
		Epoch: l.Epoch, Workspace: c.Workspace, Candidate: c.Candidate}}, nil
}

// checkDone is the fence (brief §4.3): the lease must still be the one the job
// froze, and everything the candidate touches must be inside it or a hot file.
func checkDone(j Job, c CheckDone, leases *lease.State, at time.Time) []Event {
	l, ok := leases.Leases[j.LeaseID]
	if !ok || l.Status != lease.Frozen || l.Agent != j.Agent || l.Epoch != j.Epoch {
		msg := fmt.Sprintf("lease %s is no longer frozen at epoch %d for %s", j.LeaseID, j.Epoch, j.Agent)
		return []Event{rejected(j, Rejection{Reason: LeaseLost, Message: msg}, at)}
	}
	if outside := leases.Policy.Outside(c.Paths, l); len(outside) > 0 {
		msg := fmt.Sprintf("%d path(s) outside lease %s: extend the lease and resubmit", len(outside), j.LeaseID)
		return []Event{rejected(j, Rejection{Reason: OutOfLease, Message: msg, Paths: outside}, at)}
	}
	e := job(JobChecked, j, at)
	e.MergeBase, e.Paths = c.MergeBase, c.Paths
	return []Event{e}
}

// verifyDone applies the gate's rule to one attempt. A result for any attempt
// but the job's current one is void (review A16): no event, no change.
func (s *State) verifyDone(c VerifyDone, at time.Time) ([]Event, error) {
	j, ok := s.Jobs[c.Job]
	if !ok {
		return nil, fmt.Errorf("%w: %s", ErrUnknownJob, c.Job)
	}
	if j.State != Verifying || j.Attempt != c.Attempt {
		return nil, nil
	}
	v := c.Verdict
	res := job(JobVerifyResult, j, at)
	res.Attempt, res.Verdict = c.Attempt, &v
	switch v.Verdict {
	case VerdictPass:
		if j.Failures > 0 && j.Verdict != nil { // it failed, then passed: flaky (C2)
			for _, f := range j.Verdict.Failing {
				res.Flaky = append(res.Flaky, f.ID)
			}
		}
		res.Flaky = append(res.Flaky, v.Flaky...) // failed and passed within the check (Verdict.Rerun)
		return []Event{res, landing(j, at)}, nil
	case VerdictNeedsHuman:
		if j.Approved {
			return []Event{res, landing(j, at)}, nil
		}
		return []Event{res, job(JobParked, j, at)}, nil
	case VerdictFail:
		first := j.Failures == 0
		res.Flaky = v.Flaky         // tests the checker saw fail and then pass, beside one that failed twice
		if first && MayBeFlaky(v) { // the one automatic retry
			next := job(JobVerifyStarted, j, at)
			next.Attempt = c.Attempt + 1
			return []Event{res, next}, nil
		}
		r := Rejection{Reason: VerificationFailed, Message: fmt.Sprintf("failed verification %d times: %s", j.Failures+1, v.Summary), Tests: v.Failing, Retry: Retried}
		switch {
		case first && v.Rerun:
			r.Message, r.Retry = "the checker ran the failing tests again and the verdict held, so it was not retried: "+v.Summary, RerunInCheck
		case first:
			r.Message, r.Retry = "a rerun cannot change this, so it was not retried: "+v.Summary, NoRetryStatic
		}
		return []Event{res, rejected(j, r, at)}, nil
	case VerdictError:
		return []Event{res, rejected(j, Rejection{Reason: VerifierError, Message: v.Summary}, at)}, nil
	}
	return nil, fmt.Errorf("unknown verdict %q", v.Verdict)
}

// MayBeFlaky is the retry rule: a failing verdict runs once more only if no
// reason in it is static and the checker did not already run its failing tests
// again (Verdict.Rerun: a test that failed twice, or a second full run, is what
// the retry would give). Reasons that come from reading the diff, or from a rule
// about it, repeat identically, and one of them fails the rerun whatever the other
// reasons do (review B7). A code this build does not know, or a verdict with none,
// gets the retry: wasting one run is the cheap side of being wrong.
func MayBeFlaky(v Verdict) bool {
	if v.Rerun {
		return false
	}
	if len(v.Codes) == 0 {
		return true
	}
	return !slices.ContainsFunc(v.Codes, staticCode) // one static reason fails the rerun whatever the others do (review B7)
}

// staticCode lists the checker's reasons a rerun cannot change (verifier/README.md).
// pass_to_pass_failed, new_test_fails_on_candidate and candidate_run_crashed are
// the ones that can be flaky, and stay out of it.
func staticCode(code string) bool {
	switch code {
	case "new_test_passes_on_trunk", "vacuous_test", "declared_check_unsatisfied",
		"harness_modified", "existing_test_modified", "assertion_removed", "test_removed",
		"test_file_removed", "skip_added", "test_support_modified", "test_data_modified",
		"test_module_shadowed", // a source module that shadows a test module: read from the diff (review adversarial-0.1.0, checker 4)
		"verifier_tamper",      // the candidate edits what the verifier runs on: a rerun reads the same diff
		"submodule_changed",    // the lander reads it from the diff before any verifier runs (review A, F7)
		// fleetd's, on a needs_human verdict (verifier/README.md): a rerun reads the same two trees. Listed so a
		// fail that ever carries it is not retried; needs_human never reaches this rule.
		"dependency_build_changed",
		"trunk_regression": // a test trunk itself fails, kept required by fleetd (review A, F6): a rerun cannot fix trunk
		return true
	}
	return false
}

func landing(j Job, at time.Time) Event {
	e := job(JobLanding, j, at)
	e.Old, e.New = j.Base, j.Rebased
	return e
}

func rejected(j Job, r Rejection, at time.Time) Event {
	e := job(JobRejected, j, at)
	e.Rejection = &r
	return e
}

func job(t EventType, j Job, at time.Time) Event {
	return Event{Type: t, At: at, Job: j.ID, Agent: j.Agent, LeaseID: j.LeaseID, Epoch: j.Epoch, Workspace: j.Workspace, Candidate: j.Candidate}
}

// truncate cuts to at most n runes on a rune boundary, marking the cut.
func truncate(s string, n int) string {
	if utf8.RuneCountInString(s) <= n {
		return s
	}
	return string([]rune(s)[:n]) + "..."
}
