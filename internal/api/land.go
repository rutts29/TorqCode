package api

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/queue"
)

// Landing request and response bodies.
type (
	SubmitRequest struct {
		LeaseID   string `json:"lease_id"`
		Workspace string `json:"workspace"` // absolute path of the agent's checkout
		Candidate string `json:"candidate"` // full commit id
	}
	JobResponse struct {
		Job queue.Job `json:"job"`
	}
	JobList struct {
		Jobs []queue.Job `json:"jobs"`
	}
	WaitResponse struct {
		Job      queue.Job `json:"job"`
		TimedOut bool      `json:"timed_out"`
	}
	DecideRequest struct {
		Message string `json:"message,omitempty"`
	}
	ResumeRequest struct {
		AcceptTrunk bool `json:"accept_trunk,omitempty"`
	}
	QueueStatus struct {
		Paused     bool             `json:"paused"`
		TrunkMoved *queue.TrunkMove `json:"trunk_moved,omitempty"`
		Trunk      string           `json:"trunk"`
		Lane       []queue.Job      `json:"lane"` // non-terminal jobs, oldest first; the first is the one being worked on
	}
	DigestResponse struct {
		Entries []engine.DigestEntry `json:"entries"`
		Cursor  int64                `json:"cursor"` // pass as since= next time
	}
)

var fullSHA = regexp.MustCompile(`^[0-9a-f]{40}([0-9a-f]{24})?$`)

// landSubmit answers at once: 202 and a job id. The work happens in the lander.
func (s *server) landSubmit(w http.ResponseWriter, r *http.Request) {
	agent, ok := s.auth(w, r, true)
	if !ok {
		return
	}
	var req SubmitRequest
	key, ok := s.decode(w, r, &req)
	if !ok {
		return
	}
	if !fullSHA.MatchString(req.Candidate) || !filepath.IsAbs(req.Workspace) || req.LeaseID == "" {
		s.fail(w, r, http.StatusBadRequest, errors.New("lease_id, an absolute workspace and a full candidate commit id are required"))
		return
	}
	res, err := s.e.Do(r.Context(), key, queue.Submit{Agent: agent, LeaseID: req.LeaseID, Workspace: req.Workspace, Candidate: req.Candidate}, 0)
	switch {
	case err != nil:
		s.fail(w, r, errStatus(err), err)
	case res.Denial != nil: // the fence: the lease is not live, not active or not this agent's
		s.reply(w, r, http.StatusConflict, res)
	default:
		s.reply(w, r, http.StatusAccepted, res)
	}
}

func (s *server) landList(w http.ResponseWriter, r *http.Request) {
	if _, ok := s.auth(w, r, false); !ok {
		return
	}
	list := JobList{Jobs: []queue.Job{}}
	s.e.View(func(st *engine.State, _ time.Time, _ int64) {
		for _, j := range st.Queue.Jobs {
			list.Jobs = append(list.Jobs, j)
		}
	})
	sortJobs(list.Jobs)
	s.reply(w, r, http.StatusOK, list)
}

func (s *server) landStatus(w http.ResponseWriter, r *http.Request) {
	if _, ok := s.auth(w, r, false); !ok {
		return
	}
	if j, ok := s.job(w, r); ok {
		s.reply(w, r, http.StatusOK, JobResponse{Job: j})
	}
}

// landWait blocks here instead of having the agent poll (review B7: polling
// during a verification costs more tokens than the task). It returns when the
// job is terminal or parked, or at the timeout, and renews the caller's other
// leases as it goes: a blocked agent is not a silent one.
func (s *server) landWait(w http.ResponseWriter, r *http.Request) {
	agent, ok := s.auth(w, r, false)
	if !ok {
		return
	}
	timeout, err := time.ParseDuration(cmpOr(r.URL.Query().Get("timeout"), "15m"))
	if err != nil || timeout < 0 {
		s.fail(w, r, http.StatusBadRequest, fmt.Errorf("timeout: want a duration: %w", err))
		return
	}
	id := r.PathValue("job")
	if _, ok := s.job(w, r); !ok {
		return
	}
	settled := func(st *engine.State, _ time.Time) bool { return st.Queue.Jobs[id].Settled() }
	var step time.Duration
	s.e.View(func(st *engine.State, _ time.Time, _ int64) { step = st.Lease.Policy.RenewStep })
	deadline := time.Now().Add(timeout)
	for {
		ctx, cancel := contextUntil(r.Context(), time.Now().Add(step), deadline)
		err = s.e.Await(ctx, settled)
		cancel()
		if err == nil || r.Context().Err() != nil || !time.Now().Before(deadline) {
			break
		}
		if agent != "" {
			if err := s.touch(r.Context(), agent); err != nil {
				s.fail(w, r, errStatus(err), err)
				return
			}
		}
	}
	if r.Context().Err() != nil {
		return // the client left or the daemon is stopping
	}
	j, ok := s.job(w, r)
	if ok {
		s.reply(w, r, http.StatusOK, WaitResponse{Job: j, TimedOut: !j.Settled()})
	}
}

// landDecide is a human settling a parked job.
func (s *server) landDecide(w http.ResponseWriter, r *http.Request) {
	if !s.humanOnly(w, r) {
		return
	}
	var req DecideRequest
	key, ok := s.decode(w, r, &req)
	if !ok {
		return
	}
	id := r.PathValue("job")
	var cmd queue.Command
	switch r.PathValue("action") {
	case "approve":
		cmd = queue.Approve{Job: id}
	case "reject":
		cmd = queue.HumanReject{Job: id, Message: req.Message}
	default:
		s.fail(w, r, http.StatusNotFound, fmt.Errorf("unknown land action %q", r.PathValue("action")))
		return
	}
	if _, err := s.e.Do(r.Context(), key, cmd, 0); err != nil {
		s.fail(w, r, errStatus(err), err)
		return
	}
	if j, ok := s.job(w, r); ok {
		s.reply(w, r, http.StatusOK, JobResponse{Job: j})
	}
}

func (s *server) queueStatus(w http.ResponseWriter, r *http.Request) {
	if _, ok := s.auth(w, r, false); !ok {
		return
	}
	s.reply(w, r, http.StatusOK, s.queueView())
}

func (s *server) queueView() QueueStatus {
	st := QueueStatus{Lane: []queue.Job{}}
	s.e.View(func(es *engine.State, _ time.Time, _ int64) {
		q := es.Queue
		st.Paused, st.TrunkMoved, st.Trunk = q.Paused, q.TrunkMoved, q.Trunk
		for _, id := range q.Lane {
			st.Lane = append(st.Lane, q.Jobs[id])
		}
	})
	return st
}

// queueControl is a human pausing or resuming the lane.
func (s *server) queueControl(w http.ResponseWriter, r *http.Request) {
	if !s.humanOnly(w, r) {
		return
	}
	var req ResumeRequest
	key, ok := s.decode(w, r, &req)
	if !ok {
		return
	}
	var cmd queue.Command
	switch r.PathValue("action") {
	case "pause":
		cmd = queue.Pause{}
	case "resume":
		res := queue.Resume{Accept: req.AcceptTrunk}
		if req.AcceptTrunk {
			tip, err := s.trunkTip(r.Context())
			if err != nil {
				s.fail(w, r, http.StatusInternalServerError, err)
				return
			}
			res.Tip = tip
		}
		cmd = res
	default:
		s.fail(w, r, http.StatusNotFound, fmt.Errorf("unknown queue action %q", r.PathValue("action")))
		return
	}
	if _, err := s.e.Do(r.Context(), key, cmd, 0); err != nil {
		s.fail(w, r, errStatus(err), err)
		return
	}
	s.reply(w, r, http.StatusOK, s.queueView())
}

func (s *server) digest(w http.ResponseWriter, r *http.Request) {
	if _, ok := s.auth(w, r, false); !ok {
		return
	}
	since, err := strconv.ParseInt(cmpOr(r.URL.Query().Get("since"), "0"), 10, 64)
	if err != nil {
		s.fail(w, r, http.StatusBadRequest, fmt.Errorf("since: %w", err))
		return
	}
	entries, cursor, err := s.e.Digest(r.Context(), since)
	if err != nil {
		s.fail(w, r, http.StatusInternalServerError, err)
		return
	}
	s.reply(w, r, http.StatusOK, DigestResponse{Entries: entries, Cursor: cursor})
}

// humanOnly refuses a call carrying an agent token: only the person at the CLI
// approves weakened tests, rejects a parked job or accepts a moved trunk. An
// agent running as the same user could drop its token; that is the threat
// model's "malicious local user", out of scope in v0 (brief §6).
func (s *server) humanOnly(w http.ResponseWriter, r *http.Request) bool {
	if strings.HasPrefix(r.Header.Get("Authorization"), "Bearer ") {
		s.fail(w, r, http.StatusForbidden, errors.New("this needs a human: call it without FLEET_TOKEN"))
		return false
	}
	return true
}

func (s *server) job(w http.ResponseWriter, r *http.Request) (queue.Job, bool) {
	var j queue.Job
	var ok bool
	s.e.View(func(st *engine.State, _ time.Time, _ int64) { j, ok = st.Queue.Jobs[r.PathValue("job")] })
	if !ok {
		s.fail(w, r, http.StatusNotFound, fmt.Errorf("%w: %s", queue.ErrUnknownJob, r.PathValue("job")))
	}
	return j, ok
}

// sortJobs orders by submit order; ids are J1, J2, ... so a plain string sort would put J10 before J2.
func sortJobs(jobs []queue.Job) {
	num := func(j queue.Job) int {
		n, err := strconv.Atoi(strings.TrimPrefix(j.ID, "J"))
		if err != nil {
			return 0
		}
		return n
	}
	sort.Slice(jobs, func(a, b int) bool { return num(jobs[a]) < num(jobs[b]) })
}

func contextUntil(parent context.Context, a, b time.Time) (context.Context, context.CancelFunc) {
	if b.Before(a) {
		a = b
	}
	return context.WithDeadline(parent, a)
}
