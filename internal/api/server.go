// Package api is fleetd's local HTTP API over a unix socket, and the small
// client the CLI (and later the hook and MCP server) uses to call it.
package api

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
)

// WaitDefault as a LeaseRequest.Wait means the daemon's configured wait.
const WaitDefault = "default"

// Request and response bodies.
type (
	RegisterRequest  struct{ Name string }
	RegisterResponse struct {
		Agent string `json:"agent"`
		Token string `json:"token"`
	}
	LeaseRequest struct {
		Goal          string        `json:"goal,omitempty"`
		Paths         []string      `json:"paths,omitempty"`
		NewPaths      []string      `json:"new_paths,omitempty"`
		Checks        []lease.Check `json:"checks,omitempty"`
		HumanApproved bool          `json:"human_approved,omitempty"`
		Wait          string        `json:"wait,omitempty"` // Go duration, e.g. "30s", or WaitDefault
	}
	// EditCheckRequest asks whether the caller may edit a repo-relative path now.
	EditCheckRequest struct {
		Path string `json:"path"`
	}
	Board struct {
		Leases []lease.Lease `json:"leases"`
		Waits  []WaitView    `json:"waits"`
	}
	WaitView struct {
		Agent    string          `json:"agent"`
		Patterns []string        `json:"patterns"`
		Victim   bool            `json:"victim,omitempty"`
		Blockers []lease.Blocker `json:"blockers"`
	}
	Status struct {
		Epoch       uint64    `json:"epoch"`
		LastEventID int64     `json:"last_event_id"`
		Agents      []string  `json:"agents"`
		LiveLeases  int       `json:"live_leases"`
		Waiting     int       `json:"waiting"`
		LeaseTTL    string    `json:"lease_ttl"`
		RenewStep   string    `json:"renew_step"`
		MaxPatterns int       `json:"max_patterns"`
		HotFiles    []string  `json:"hot_files"`
		Now         time.Time `json:"now"`
	}
	errorBody struct {
		Error string `json:"error"`
	}
)

// Options wires what the API needs from outside the engine.
type Options struct {
	// TrunkTip reads trunk's current tip, for a human accepting an external move.
	TrunkTip func(context.Context) (string, error)
	// Workspace looks a workspace up in the index: where it is and whose it is.
	Workspace func(name string) (path, agent string, err error)
	// AllowPathLanding: see Config.AllowPathLanding.
	AllowPathLanding bool
	// WorkspacesOf lists the checkouts of an agent's workspaces, for the early warning.
	WorkspacesOf func(agent string) ([]string, error)
	// FleetDir is the .fleet directory; "" turns the early warning off.
	FleetDir string
}

type server struct {
	e     *engine.Engine
	log   *slog.Logger
	opts  Options
	check *wsChecker // nil: no early warning
}

// Handler routes the v1 API to the engine.
func Handler(e *engine.Engine, log *slog.Logger, opts Options) http.Handler {
	s := &server{e: e, log: log, opts: opts}
	if opts.FleetDir != "" {
		check, err := newWsChecker(opts.FleetDir)
		if err != nil { // the warning is advice: landing still checks everything
			log.Warn("no early warning: cannot set up the workspace check", "err", err)
		} else {
			s.check = check
		}
	}
	mux := http.NewServeMux()
	mux.HandleFunc("POST /v1/agents", s.register)
	mux.HandleFunc("POST /v1/leases", s.lease)
	mux.HandleFunc("POST /v1/leases/{id}/{action}", s.lease)
	mux.HandleFunc("POST /v1/edits/check", s.editCheck)
	mux.HandleFunc("POST /v1/activity", s.activity)
	mux.HandleFunc("POST /v1/workspace/check", s.workspaceCheck)
	mux.HandleFunc("GET /v1/board", s.board)
	mux.HandleFunc("GET /v1/status", s.status)
	mux.HandleFunc("GET /v1/events", s.events)
	mux.HandleFunc("POST /v1/land", s.landSubmit)
	mux.HandleFunc("GET /v1/land", s.landList)
	mux.HandleFunc("GET /v1/land/{job}", s.landStatus)
	mux.HandleFunc("GET /v1/land/{job}/wait", s.landWait)
	mux.HandleFunc("POST /v1/land/{job}/{action}", s.landDecide)
	mux.HandleFunc("GET /v1/queue", s.queueStatus)
	mux.HandleFunc("POST /v1/queue/{action}", s.queueControl)
	mux.HandleFunc("GET /v1/digest", s.digest)
	mux.HandleFunc("POST /v1/workspaces", s.workspaceEvent)
	return mux
}

func (s *server) register(w http.ResponseWriter, r *http.Request) {
	var req RegisterRequest
	key, ok := s.decode(w, r, &req)
	if !ok {
		return
	}
	if !validName(req.Name) {
		s.fail(w, r, http.StatusBadRequest, fmt.Errorf("agent name %q: use 1-64 of [A-Za-z0-9._-]", req.Name))
		return
	}
	// The log keeps only the token's SHA-256, so the token is shown once
	// and a replayed request cannot show it again.
	token := engine.NewKey() + engine.NewKey()
	res, err := s.e.Do(r.Context(), key, lease.Register{Agent: req.Name, TokenSHA256: hashToken(token)}, 0)
	if err == nil && res.Replayed {
		err = errors.New("this request already registered the agent; its token is shown only once")
	}
	if err != nil {
		s.fail(w, r, errStatus(err), err)
		return
	}
	s.reply(w, r, http.StatusOK, RegisterResponse{Agent: res.Agent, Token: token})
}

// lease serves acquire (no id) and extend/release on an id. Freezing and
// unfreezing belong to the landing queue and have no route.
func (s *server) lease(w http.ResponseWriter, r *http.Request) {
	agent, ok := s.auth(w, r, true)
	if !ok {
		return
	}
	var req LeaseRequest
	key, ok := s.decode(w, r, &req)
	if !ok {
		return
	}
	var wait time.Duration
	switch req.Wait {
	case "":
	case WaitDefault:
		s.e.View(func(st *engine.State, _ time.Time, _ int64) { wait = st.Lease.Policy.DefaultWait })
	default:
		var err error
		if wait, err = time.ParseDuration(req.Wait); err != nil || wait < 0 {
			s.fail(w, r, http.StatusBadRequest, fmt.Errorf("wait %q: not a duration", req.Wait))
			return
		}
	}
	id := r.PathValue("id")
	var cmd lease.Command
	switch r.PathValue("action") {
	case "":
		cmd = lease.Acquire{Agent: agent, Goal: req.Goal, Paths: req.Paths, NewPaths: req.NewPaths, Checks: req.Checks, HumanApproved: req.HumanApproved}
	case "extend":
		cmd = lease.Extend{Agent: agent, LeaseID: id, Paths: req.Paths, NewPaths: req.NewPaths, HumanApproved: req.HumanApproved}
	case "release":
		cmd = lease.Release{Agent: agent, LeaseID: id}
	default:
		s.fail(w, r, http.StatusNotFound, fmt.Errorf("unknown lease action %q", r.PathValue("action")))
		return
	}
	res, err := s.e.Do(r.Context(), key, cmd, wait)
	switch {
	case err != nil:
		s.fail(w, r, errStatus(err), err)
	case res.Denial != nil:
		s.reply(w, r, http.StatusConflict, res)
	default:
		s.reply(w, r, http.StatusOK, res)
	}
}

// editCheck is the edit hook's one round trip. It records the check, allowed or
// not, and renews the agent's leases in the same decision.
func (s *server) editCheck(w http.ResponseWriter, r *http.Request) {
	agent, ok := s.auth(w, r, true)
	if !ok {
		return
	}
	var req EditCheckRequest
	key, ok := s.decode(w, r, &req)
	if !ok {
		return
	}
	if !filepath.IsLocal(req.Path) {
		s.fail(w, r, http.StatusBadRequest, fmt.Errorf("path %q: want a path relative to the repository root", req.Path))
		return
	}
	res, err := s.e.Do(r.Context(), key, lease.EditCheck{Agent: agent, Path: filepath.ToSlash(filepath.Clean(req.Path))}, 0)
	if err != nil {
		s.fail(w, r, errStatus(err), err)
		return
	}
	s.reply(w, r, http.StatusOK, res)
}

// activity is a call that only says "this agent is alive": a Bash hook, or a
// tool that does its work outside fleetd.
func (s *server) activity(w http.ResponseWriter, r *http.Request) {
	agent, ok := s.auth(w, r, true)
	if !ok {
		return
	}
	if err := s.touch(r.Context(), agent); err != nil {
		s.fail(w, r, errStatus(err), err)
		return
	}
	s.reply(w, r, http.StatusOK, struct{}{})
}

func (s *server) board(w http.ResponseWriter, r *http.Request) {
	me, ok := s.auth(w, r, false)
	if !ok {
		return
	}
	mine := r.URL.Query().Get("mine") != ""
	b := Board{Leases: []lease.Lease{}, Waits: []WaitView{}}
	s.e.View(func(es *engine.State, now time.Time, _ int64) {
		st := es.Lease
		for _, l := range st.Leases {
			if l.Live(now) && (!mine || l.Agent == me) {
				b.Leases = append(b.Leases, l)
			}
		}
		for agent, wt := range st.Waits {
			if mine && agent != me {
				continue
			}
			b.Waits = append(b.Waits, WaitView{Agent: agent, Patterns: wt.Patterns, Victim: wt.Victim, Blockers: st.Blockers(agent, now)})
		}
	})
	sort.Slice(b.Leases, func(i, j int) bool { return b.Leases[i].Epoch < b.Leases[j].Epoch })
	sort.Slice(b.Waits, func(i, j int) bool { return b.Waits[i].Agent < b.Waits[j].Agent })
	s.reply(w, r, http.StatusOK, b)
}

func (s *server) status(w http.ResponseWriter, r *http.Request) {
	if _, ok := s.auth(w, r, false); !ok {
		return
	}
	var st Status
	s.e.View(func(es *engine.State, now time.Time, lastID int64) {
		ls := es.Lease
		p := ls.Policy
		st = Status{Epoch: ls.Epoch, LastEventID: lastID, Agents: []string{}, Waiting: len(ls.Waits), Now: now,
			LeaseTTL: p.TTL.String(), RenewStep: p.RenewStep.String(), MaxPatterns: p.MaxPatterns, HotFiles: p.HotFiles}
		for a := range ls.Agents {
			st.Agents = append(st.Agents, a)
		}
		for _, l := range ls.Leases {
			if l.Live(now) {
				st.LiveLeases++
			}
		}
	})
	sort.Strings(st.Agents)
	s.reply(w, r, http.StatusOK, st)
}

func (s *server) events(w http.ResponseWriter, r *http.Request) {
	since, err1 := strconv.ParseInt(cmpOr(r.URL.Query().Get("since"), "0"), 10, 64)
	limit, err2 := strconv.Atoi(cmpOr(r.URL.Query().Get("limit"), "1000"))
	if err := errors.Join(err1, err2); err != nil || limit < 1 || limit > 10000 {
		s.fail(w, r, http.StatusBadRequest, fmt.Errorf("since/limit: %w", err))
		return
	}
	evs, err := s.e.Events(r.Context(), since, limit)
	if err != nil {
		s.fail(w, r, http.StatusInternalServerError, err)
		return
	}
	if evs == nil {
		s.reply(w, r, http.StatusOK, []any{})
		return
	}
	s.reply(w, r, http.StatusOK, evs)
}

// auth resolves the bearer token. Any authenticated call renews the
// agent's leases (review A4): writes renew inside their own decision, reads
// renew here. A call without a token is the human's view and renews nothing.
func (s *server) auth(w http.ResponseWriter, r *http.Request, required bool) (string, bool) {
	if _, has := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer "); !has && !required {
		return "", true
	}
	agent := s.tokenAgent(r)
	if agent == "" {
		s.fail(w, r, http.StatusUnauthorized, errors.New("missing or unknown agent token (set FLEET_TOKEN)"))
		return "", false
	}
	if r.Method == http.MethodGet {
		if err := s.touch(r.Context(), agent); err != nil {
			s.fail(w, r, errStatus(err), err)
			return "", false
		}
	}
	return agent, true
}

// tokenAgent is the agent a request's token belongs to; "" if none.
func (s *server) tokenAgent(r *http.Request) string {
	tok, has := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer ")
	if !has {
		return ""
	}
	h, agent := hashToken(tok), ""
	s.e.View(func(st *engine.State, _ time.Time, _ int64) {
		for name, sum := range st.Lease.Agents {
			if sum == h {
				agent = name
			}
		}
	})
	return agent
}

func (s *server) touch(ctx context.Context, agent string) error {
	_, err := s.e.Do(ctx, engine.NewKey(), lease.Touch{Agent: agent}, 0)
	return err
}

// decode reads the JSON body and the idempotency key. fleetd makes the key
// unless the client sends one; models never choose keys (review A15).
func (s *server) decode(w http.ResponseWriter, r *http.Request, v any) (string, bool) {
	key := r.Header.Get("Idempotency-Key")
	if key == "" {
		key = engine.NewKey()
	}
	if len(key) > 128 || strings.Contains(key, "#") {
		s.fail(w, r, http.StatusBadRequest, errors.New("Idempotency-Key: at most 128 bytes, no '#'"))
		return "", false
	}
	if r.ContentLength != 0 {
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(v); err != nil {
			s.fail(w, r, http.StatusBadRequest, fmt.Errorf("request body: %w", err))
			return "", false
		}
	}
	return key, true
}

func (s *server) reply(w http.ResponseWriter, r *http.Request, code int, v any) {
	// Here, because every reply passes here, and after the handler has acted: a
	// lease_extend's own reply already counts the paths it just covered.
	s.warnOnReply(w, r)
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(code)
	if err := json.NewEncoder(w).Encode(v); err != nil {
		s.log.Warn("write reply", "path", r.URL.Path, "err", err)
	}
	s.log.Info("request", "method", r.Method, "path", r.URL.Path, "status", code)
}

func (s *server) fail(w http.ResponseWriter, r *http.Request, code int, err error) {
	s.reply(w, r, code, errorBody{Error: err.Error()})
}

func errStatus(err error) int {
	switch {
	case errors.Is(err, lease.ErrUnknownLease), errors.Is(err, queue.ErrUnknownJob):
		return http.StatusNotFound
	case errors.Is(err, lease.ErrUnknownAgent):
		return http.StatusUnauthorized
	case errors.Is(err, lease.ErrBadPattern), errors.Is(err, lease.ErrNoPaths):
		return http.StatusBadRequest
	case errors.Is(err, lease.ErrAgentExists), errors.Is(err, lease.ErrAlreadyWaiting), errors.Is(err, engine.ErrInProgress),
		errors.Is(err, queue.ErrWrongState), errors.Is(err, queue.ErrNotHead), errors.Is(err, queue.ErrTrunkMoved):
		return http.StatusConflict
	}
	return http.StatusInternalServerError
}

func hashToken(t string) string {
	sum := sha256.Sum256([]byte(t))
	return hex.EncodeToString(sum[:])
}

func validName(n string) bool {
	if n == "" || len(n) > 64 || n == "fleetd" || n == "human" { // the log uses both as actors
		return false
	}
	for _, c := range n {
		if !(c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || strings.ContainsRune("._-", c)) {
			return false
		}
	}
	return true
}

func cmpOr(s, def string) string {
	if s == "" {
		return def
	}
	return s
}
