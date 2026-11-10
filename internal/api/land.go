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
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
)

// Landing request and response bodies.
type (
	SubmitRequest struct {
		LeaseID       string `json:"lease_id"`
		WorkspaceName string `json:"workspace_name,omitempty"` // a registered workspace of the calling agent
		Workspace     string `json:"workspace,omitempty"`      // path form: absolute; only with allow_path_landing
		Candidate     string `json:"candidate"`                // full commit id
	}
	// WorkspaceEvent is the CLI telling the log a workspace came or went.
	WorkspaceEvent struct {
		Name      string `json:"name"`
		Agent     string `json:"agent"`
		Path      string `json:"path"`
		Destroyed bool   `json:"destroyed,omitempty"`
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
		Draining   bool             `json:"draining,omitempty"`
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
	if !fullSHA.MatchString(req.Candidate) || req.LeaseID == "" {
		s.fail(w, r, http.StatusBadRequest, errors.New("lease_id and a full candidate commit id are required"))
		return
	}
	path, code, err := s.landingPath(req, agent)
	if err != nil {
		s.fail(w, r, code, err)
		return
	}
	if denial := s.refuseOutOfLease(r.Context(), agent, req.LeaseID, path, req.Candidate); denial != nil {
		s.reply(w, r, http.StatusConflict, engine.Result{Denial: denial})
		return
	}
	res, err := s.e.Do(r.Context(), key, queue.Submit{Agent: agent, LeaseID: req.LeaseID, Workspace: path, Candidate: req.Candidate}, 0)
	switch {
	case err != nil:
		s.fail(w, r, errStatus(err), err)
	case res.Denial != nil: // the fence: the lease is not live, not active or not this agent's
		s.reply(w, r, http.StatusConflict, res)
	default:
		s.reply(w, r, http.StatusAccepted, res)
	}
}

// landingPath finds the host path fleetd will fetch the candidate from. The agent
// names a workspace and fleetd looks it up: a path the agent sent would mean
// fleetd reads whatever directory an agent points it at, and a path inside a
// container means nothing on the host. The path form exists for a person on a
// plain clone, and only when the config says so.
func (s *server) landingPath(req SubmitRequest, agent string) (string, int, error) {
	if req.WorkspaceName != "" {
		if s.opts.Workspace == nil {
			return "", http.StatusBadRequest, errors.New("this fleetd has no workspace index")
		}
		path, owner, err := s.opts.Workspace(req.WorkspaceName)
		if err != nil {
			return "", http.StatusNotFound, err
		}
		if owner != agent {
			return "", http.StatusForbidden, fmt.Errorf("workspace %q belongs to %q, not to %q", req.WorkspaceName, owner, agent)
		}
		return path, 0, nil
	}
	if !s.opts.AllowPathLanding {
		return "", http.StatusForbidden, errors.New("name your workspace: landing from a path needs allow_path_landing in fleetd's config")
	}
	if !filepath.IsAbs(req.Workspace) {
		return "", http.StatusBadRequest, errors.New("an absolute workspace path is required")
	}
	return req.Workspace, 0, nil
}

// ExportRequest is `fleet export` telling the log that trunk went out to a remote branch.
type ExportRequest struct {
	SHA    string `json:"sha"`
	Branch string `json:"branch"`
	Remote string `json:"remote"`
}

// export records a push of trunk to the human's remote: a human's act, so only the
// human's token may record it (review A, F2). Nothing in the state changes.
func (s *server) export(w http.ResponseWriter, r *http.Request) {
	if !s.humanOnly(w, r) {
		return
	}
	var req ExportRequest
	key, ok := s.decode(w, r, &req)
	if !ok {
		return
	}
	if !fullSHA.MatchString(req.SHA) || req.Branch == "" || req.Remote == "" {
		s.fail(w, r, http.StatusBadRequest, errors.New("sha (a full commit id), branch and remote are required"))
		return
	}
	res, err := s.e.Do(r.Context(), key, lease.RecordExport{SHA: req.SHA, Branch: req.Branch, Remote: req.Remote}, 0)
	if err != nil {
		s.fail(w, r, errStatus(err), err)
		return
	}
	s.reply(w, r, http.StatusOK, res)
}

// workspaceEvent puts a workspace's creation or removal in the log. The CLI makes
// the directory itself; this is the record. It is a human's call, like the CLI
// that made the workspace, so an agent's token is refused.
func (s *server) workspaceEvent(w http.ResponseWriter, r *http.Request) {
	if !s.humanOnly(w, r) {
		return
	}
	var req WorkspaceEvent
	key, ok := s.decode(w, r, &req)
	if !ok {
		return
	}
	if req.Name == "" {
		s.fail(w, r, http.StatusBadRequest, errors.New("name is required"))
		return
	}
	cmd := lease.RecordWorkspace{Note: lease.WorkspaceNote{Name: req.Name, Agent: req.Agent, Path: req.Path}, Destroyed: req.Destroyed}
	if _, err := s.e.Do(r.Context(), key, cmd, 0); err != nil {
		s.fail(w, r, errStatus(err), err)
		return
	}
	s.reply(w, r, http.StatusOK, struct{}{})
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
		err = s.e.Await(ctx, "job:"+id, settled)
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

// landDecide is a human approving a parked job, or rejecting any job not yet landing (surface review F2).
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
		st.Paused, st.TrunkMoved, st.Trunk, st.Draining = q.Paused, q.TrunkMoved, q.Trunk, q.Draining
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
			tip, err := s.opts.TrunkTip(r.Context())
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

// humanOnly admits only the human's token: the person at the CLI registers agents,
// approves weakened tests, rejects a parked job or accepts a moved trunk. Dropping a
// token no longer makes a caller human (review A, F2): the human's token lives in
// .fleet/human.token, which agent containers never see. A process on the host running
// as the same user can read it; that is the threat model's local user (brief §6).
func (s *server) humanOnly(w http.ResponseWriter, r *http.Request) bool {
	switch authz := r.Header.Get("Authorization"); {
	case s.isHuman(authz):
		setCaller(r, "human")
		return true
	case authz == "":
		s.fail(w, r, http.StatusUnauthorized, errors.New("this needs a human: on the host, fleet reads .fleet/human.token"))
	default:
		s.fail(w, r, http.StatusForbidden, errors.New("this needs a human: an agent's token cannot do it"))
	}
	return false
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
