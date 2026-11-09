package api

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"strings"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
)

// The operator's side of fleetd (review E, findings A1 and B1-B4): a health endpoint,
// drain, config reload, lease eviction, token revocation, and who made each request.

// DefaultDaemonRetry is how long the hook and the MCP server keep trying a fleetd that
// does not answer before they fail closed (config daemon_retry).
const DefaultDaemonRetry = 30 * time.Second

type (
	// Health is GET /v1/health: enough for a supervisor to tell a wedged fleetd from a
	// quiet one, and nothing an agent could use against another (no names, paths or goals).
	Health struct {
		OK          bool      `json:"ok"`
		LastEventID int64     `json:"last_event_id"`
		Draining    bool      `json:"draining"`
		Paused      bool      `json:"paused"`
		TrunkMoved  bool      `json:"trunk_moved"`
		Lane        int       `json:"lane"`                 // jobs not yet landed or rejected
		Head        string    `json:"head,omitempty"`       // the oldest of them
		HeadState   string    `json:"head_state,omitempty"` // and where it is
		Now         time.Time `json:"now"`
	}
	DrainRequest struct {
		Off bool `json:"off,omitempty"`
	}
	EvictRequest struct {
		Reason string `json:"reason"`
	}
	// Revoked is what a revocation leaves behind, so the operator sees the documented choice
	// play out: the agent's leases run out by their TTL, its queued jobs stay in the lane.
	Revoked struct {
		Agent      string        `json:"agent"`
		LiveLeases []lease.Lease `json:"live_leases"`
		QueuedJobs []string      `json:"queued_jobs"`
	}
	// ReloadReport says what a reload changed, live, and what it left for a restart.
	ReloadReport struct {
		Changed      []string `json:"changed"`
		NeedsRestart []string `json:"needs_restart"`
	}
)

// callerKey holds, per request, who the call is from: what the request log line names,
// and, for an agent's call that authenticated, the eviction notice its reply carries.
type callerKey struct{}

type callerSlot struct {
	who     string   // an agent's name, "human", or "" (the log line's agent)
	agent   bool     // an agent's call that authenticated: its reply may carry warnings
	evicted *Warning // read before the handler acts, so a grant in this very call cannot swallow it
}

func withCaller(h http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		h.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), callerKey{}, &callerSlot{})))
	})
}

func slot(r *http.Request) *callerSlot {
	if p, ok := r.Context().Value(callerKey{}).(*callerSlot); ok {
		return p
	}
	return &callerSlot{}
}

func setCaller(r *http.Request, who string) { slot(r).who = who }

func caller(r *http.Request) string { return slot(r).who }

// health needs no token: a supervisor or a load balancer asks it.
func (s *server) health(w http.ResponseWriter, r *http.Request) {
	s.reply(w, r, http.StatusOK, s.healthView())
}

func (s *server) healthView() Health {
	var h Health
	s.e.View(func(st *engine.State, now time.Time, lastID int64) {
		q := st.Queue
		h = Health{OK: true, LastEventID: lastID, Draining: q.Draining, Paused: q.Paused, TrunkMoved: q.TrunkMoved != nil, Lane: len(q.Lane), Now: now}
		if j, ok := q.Head(); ok {
			h.Head, h.HeadState = j.ID, string(j.State)
		}
	})
	return h
}

// drain is the human starting or ending a drain. The lane finishes what it has; a new
// land_submit is refused until the next daemon start, which ends the drain by itself.
func (s *server) drain(w http.ResponseWriter, r *http.Request) {
	if !s.humanOnly(w, r) {
		return
	}
	var req DrainRequest
	key, ok := s.decode(w, r, &req)
	if !ok {
		return
	}
	if _, err := s.e.Do(r.Context(), key, queue.Drain{On: !req.Off, By: "human"}, 0); err != nil {
		s.fail(w, r, errStatus(err), err)
		return
	}
	s.reply(w, r, http.StatusOK, s.healthView())
}

// reload re-reads the config, as SIGHUP does.
func (s *server) reload(w http.ResponseWriter, r *http.Request) {
	if !s.humanOnly(w, r) {
		return
	}
	if s.opts.Reload == nil {
		s.fail(w, r, http.StatusNotImplemented, errors.New("this fleetd cannot reload its config"))
		return
	}
	rep, err := s.opts.Reload()
	if err != nil {
		s.fail(w, r, http.StatusBadRequest, fmt.Errorf("reload refused, the running config stays: %w", err))
		return
	}
	s.reply(w, r, http.StatusOK, rep)
}

// evict is the human taking an active lease back. Its holder hears on its next call.
func (s *server) evict(w http.ResponseWriter, r *http.Request) {
	if !s.humanOnly(w, r) {
		return
	}
	var req EvictRequest
	key, ok := s.decode(w, r, &req)
	if !ok {
		return
	}
	if req.Reason == "" {
		s.fail(w, r, http.StatusBadRequest, errors.New("an eviction needs a reason: its holder is told it"))
		return
	}
	id := r.PathValue("id")
	res, err := s.e.Do(r.Context(), key, lease.Evict{LeaseID: id, Reason: req.Reason}, 0)
	if errors.Is(err, lease.ErrNotEvictable) {
		s.e.View(func(st *engine.State, _ time.Time, _ int64) {
			for _, j := range st.Queue.Lane {
				if job := st.Queue.Jobs[j]; job.LeaseID == id {
					err = fmt.Errorf("%w; its change is in the landing lane as job %s (%s), past the fence: the lease frees when the job lands or is rejected", err, job.ID, job.State)
				}
			}
		})
	}
	if err != nil {
		s.fail(w, r, errStatus(err), err)
		return
	}
	s.reply(w, r, http.StatusOK, res)
}

// revoke ends an agent's token now. Its leases are left to run out by their TTL (evict
// one to free it sooner) and its queued jobs stay: their commits are fleetd's already.
func (s *server) revoke(w http.ResponseWriter, r *http.Request) {
	if !s.humanOnly(w, r) {
		return
	}
	key, ok := s.decode(w, r, &struct{}{})
	if !ok {
		return
	}
	agent := r.PathValue("name")
	if _, err := s.e.Do(r.Context(), key, lease.Revoke{Agent: agent}, 0); err != nil {
		s.fail(w, r, errStatus(err), err)
		return
	}
	out := Revoked{Agent: agent, LiveLeases: []lease.Lease{}, QueuedJobs: []string{}}
	s.e.View(func(st *engine.State, now time.Time, _ int64) {
		out.LiveLeases = append(out.LiveLeases, st.Lease.LiveOf(agent, now)...)
		for _, id := range st.Queue.Lane {
			if st.Queue.Jobs[id].Agent == agent {
				out.QueuedJobs = append(out.QueuedJobs, id)
			}
		}
	})
	s.reply(w, r, http.StatusOK, out)
}

// standing reads, in one look, why an agent's token no longer authenticates (as the 401
// says it; "" if it does) and the notice of the leases the human took back from it since
// its last grant (nil if none).
func (s *server) standing(agent string) (string, *Warning) {
	var msg string
	var out []lease.Lease
	s.e.View(func(st *engine.State, now time.Time, _ int64) {
		t := st.Lease.Tokens[agent]
		switch t.Ended(now) {
		case lease.TokenRevoked:
			msg = fmt.Sprintf("the token of agent %s was revoked by the human at %s", agent, t.Revoked.Format(time.RFC3339))
		case lease.TokenExpired:
			msg = fmt.Sprintf("the token of agent %s expired at %s", agent, t.Expires.Format(time.RFC3339))
		case lease.TokenValid:
		}
		for _, id := range st.Lease.Evicted[agent] {
			out = append(out, st.Lease.Leases[id])
		}
	})
	if len(out) == 0 {
		return msg, nil
	}
	ids := make([]string, len(out))
	for i, l := range out {
		ids[i] = l.ID
	}
	return msg, &Warning{OutOfLease: []string{}, Evicted: out, Next: fmt.Sprintf("The human evicted your lease(s) %s (who, why and when are in evicted): stop editing those paths, and call lease_acquire before you edit them again; board_intents shows who holds them now.", strings.Join(ids, ", "))}
}
