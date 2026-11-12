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
	"sync"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
	"github.com/rutts29/fleet/internal/verify"
)

// WaitDefault as a LeaseRequest.Wait means the daemon's configured wait.
const WaitDefault = "default"

// Request and response bodies.
type (
	RegisterRequest struct {
		Name string
		TTL  string `json:"ttl,omitempty"` // Go duration: the token expires this long after registration; "": never
	}
	RegisterResponse struct {
		Agent string `json:"agent"`
		Token string `json:"token"`
	}
	LeaseRequest struct {
		Goal          string        `json:"goal,omitempty"`
		Paths         []string      `json:"paths,omitempty"`
		NewPaths      []string      `json:"new_paths,omitempty"`
		Checks        []lease.Check `json:"checks,omitempty"`
		HumanApproved bool          `json:"human_approved,omitempty"` // ignored: fleetd decides it from HumanHeader (review A, F3)
		Wait          string        `json:"wait,omitempty"`           // Go duration, e.g. "30s", or WaitDefault
		// Exclusive asks for a lease no other agent may overlap (a rename, a reformat, a
		// migration). Under lease_mode exclusive every new lease is. On an extend it makes the
		// lease exclusive; without it an extend keeps the lease's mode, whatever lease_mode says.
		Exclusive bool `json:"exclusive,omitempty"`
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
		Ticket   uint64          `json:"ticket"`
		Blockers []lease.Blocker `json:"blockers"`
		Ahead    []lease.Ticket  `json:"ahead,omitempty"` // older tickets on these paths, served first
		Since    time.Time       `json:"since,omitzero"`  // when the ticket was taken: how long it has waited
	}
	Status struct {
		Epoch       uint64    `json:"epoch"`
		LastEventID int64     `json:"last_event_id"`
		Agents      []string  `json:"agents"`
		LiveLeases  int       `json:"live_leases"`
		Waiting     int       `json:"waiting"`
		LeaseTTL    string    `json:"lease_ttl"`
		LeaseWait   string    `json:"lease_wait"`  // the longest lease_acquire or lease_extend blocks
		TicketWait  string    `json:"ticket_wait"` // the longest one wait on a ticket blocks
		RenewStep   string    `json:"renew_step"`
		MaxPatterns int       `json:"max_patterns"`
		HotFiles    []string  `json:"hot_files"`
		Now         time.Time `json:"now"`
		DaemonRetry string    `json:"daemon_retry"` // how long the hook and the MCP server retry a fleetd that does not answer
		LeaseMode   string    `json:"lease_mode"`   // shared or exclusive: what a request gets unless it asks for exclusive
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
	// HumanToken is the human's token (HumanToken in config.go): the caller of the
	// human-only routes and the approval behind a human_approved lease. "" means no
	// call can act as the human.
	HumanToken string
	// Reload re-reads the config and applies what is safe to change live (POST /v1/reload).
	Reload func() (ReloadReport, error)
	// DaemonRetry is config daemon_retry as it stands now; nil means DefaultDaemonRetry.
	DaemonRetry func() time.Duration
	// Baselines is the verifier's baseline store (`fleet baseline`); nil: none to accept in.
	Baselines Baselines
	// MaxLeasesPerAgent is config max_leases_per_agent as it stands now; nil or 0 means
	// DefaultMaxLeasesPerAgent.
	MaxLeasesPerAgent func() int
	// Overlaps turns the overlap warning on (overlap.go): its background passes run under
	// this context and end with it. nil: off.
	Overlaps context.Context
	// LeaseMode is config lease_mode as it stands now: LeaseShared makes a request shared
	// unless it asks for exclusive. nil or anything else: every lease is exclusive.
	LeaseMode func() string
}

// HumanHeader carries the human's token on an agent's call that a human approved
// (a root glob lease). The server decides human_approved from it, never from the body.
const HumanHeader = "X-Fleet-Human"

type server struct {
	e     *engine.Engine
	log   *slog.Logger
	opts  Options
	check *wsChecker  // nil: no early warning
	ov    *overlapper // nil: no overlap warning
	human string      // hex SHA-256 of the human's token; "" if none

	capMu    sync.Mutex
	inflight map[string]int // agent -> its acquires between admitAcquire and their reply
}

// Handler routes the v1 API to the engine.
func Handler(e *engine.Engine, log *slog.Logger, opts Options) http.Handler {
	s := &server{e: e, log: log, opts: opts, inflight: map[string]int{}}
	if opts.HumanToken != "" {
		s.human = hashToken(opts.HumanToken)
	}
	if opts.FleetDir != "" {
		check, err := newWsChecker(opts.FleetDir)
		if err != nil { // the warning is advice: landing still checks everything
			log.Warn("no early warning: cannot set up the workspace check", "err", err)
		} else {
			s.check = check
			if opts.Overlaps != nil && opts.WorkspacesOf != nil {
				s.ov = newOverlapper(s, opts.Overlaps)
			}
		}
	}
	mux := http.NewServeMux()
	mux.HandleFunc("POST /v1/agents", s.register)
	mux.HandleFunc("POST /v1/leases", s.lease)
	mux.HandleFunc("POST /v1/leases/{id}/{action}", s.lease)
	mux.HandleFunc("GET /v1/leases/tickets/{ticket}/wait", s.ticketWait)
	mux.HandleFunc("POST /v1/leases/tickets/{ticket}/drop", s.ticketDrop)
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
	mux.HandleFunc("POST /v1/exports", s.export)
	mux.HandleFunc("GET /v1/health", s.health)
	mux.HandleFunc("POST /v1/drain", s.drain)
	mux.HandleFunc("POST /v1/reload", s.reload)
	mux.HandleFunc("POST /v1/leases/{id}/evict", s.evict)
	mux.HandleFunc("POST /v1/agents/{name}/revoke", s.revoke)
	mux.HandleFunc("POST /v1/gc", s.gc)
	mux.HandleFunc("GET /v1/baseline", s.baselineStatus)
	mux.HandleFunc("POST /v1/baseline/accept", s.baselineAccept)
	return withCaller(mux)
}

// register mints an agent identity: the human's call, never an agent's (review A, F2).
func (s *server) register(w http.ResponseWriter, r *http.Request) {
	if !s.humanOnly(w, r) {
		return
	}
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
	var ttl time.Duration
	if req.TTL != "" {
		var err error
		if ttl, err = time.ParseDuration(req.TTL); err != nil || ttl <= 0 {
			s.fail(w, r, http.StatusBadRequest, fmt.Errorf("ttl %q: want a positive duration", req.TTL))
			return
		}
	}
	token := engine.NewKey() + engine.NewKey()
	res, err := s.e.Do(r.Context(), key, lease.Register{Agent: req.Name, TokenSHA256: hashToken(token), TTL: ttl}, 0)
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
	// A caller may shorten the wait, 0 included, never lengthen it: lease_wait is the
	// longest an acquire or extend blocks (a wait on the ticket after it: ticket_wait).
	s.e.View(func(st *engine.State, _ time.Time, _ int64) { wait = min(wait, st.Lease.Policy.DefaultWait) })
	id := r.PathValue("id")
	if action := r.PathValue("action"); action == "" || action == "extend" {
		var maxPatterns int
		s.e.View(func(st *engine.State, _ time.Time, _ int64) { maxPatterns = st.Lease.Policy.MaxPatterns })
		if err := checkLease(req, maxPatterns); err != nil {
			s.fail(w, r, http.StatusBadRequest, err)
			return
		}
	}
	var cmd lease.Command
	switch r.PathValue("action") {
	case "":
		done, err := s.admitAcquire(r.Context(), r, agent)
		if err != nil {
			s.fail(w, r, http.StatusConflict, err)
			return
		}
		defer done()
		cmd = lease.Acquire{Agent: agent, Goal: req.Goal, Paths: req.Paths, NewPaths: req.NewPaths, Checks: req.Checks, HumanApproved: s.approved(r), Shared: s.shared(req)}
	case "extend":
		// lease_mode is for new leases: an extend keeps its lease's mode (extend never weakens
		// an exclusive one) unless it asks for exclusive, so a reload changes no held lease.
		cmd = lease.Extend{Agent: agent, LeaseID: id, Paths: req.Paths, NewPaths: req.NewPaths, HumanApproved: s.approved(r), Shared: !req.Exclusive}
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
		s.reply(w, r, http.StatusOK, s.withOthers(res))
	}
}

// shared applies lease_mode: under shared a request is shared unless it says exclusive.
func (s *server) shared(req LeaseRequest) bool {
	return s.opts.LeaseMode != nil && s.opts.LeaseMode() == LeaseShared && !req.Exclusive
}

// withOthers adds to a grant who else is in its files: every other agent's live lease
// overlapping it, read after the grant. Advice: it never changes what was granted.
func (s *server) withOthers(res engine.Result) engine.Result {
	if res.Lease != nil {
		s.e.View(func(st *engine.State, now time.Time, _ int64) {
			res.Others = st.Lease.Others(res.Lease.Agent, res.Lease.Patterns(), now)
		})
	}
	return res
}

// ticketWait blocks until the caller's ticket is granted or ends, or the timeout
// passes (default and cap: ticket_wait, 10m unless configured). It answers 200 with
// the lease, or 409 with the ticket's denial: still queued (with its place, the
// holders and the tickets ahead), or how it ended. If fleetd stops meanwhile it
// answers 503: the ticket is in the log and keeps its place, so the call can be made again.
func (s *server) ticketWait(w http.ResponseWriter, r *http.Request) {
	agent, ok := s.auth(w, r, true)
	if !ok {
		return
	}
	ticket, err1 := strconv.ParseUint(r.PathValue("ticket"), 10, 64)
	var cap time.Duration
	s.e.View(func(st *engine.State, _ time.Time, _ int64) { cap = st.Lease.Policy.TicketCap() })
	timeout, err2 := time.ParseDuration(cmpOr(r.URL.Query().Get("timeout"), cap.String()))
	if err := errors.Join(err1, err2); err != nil || timeout < 0 {
		s.fail(w, r, http.StatusBadRequest, fmt.Errorf("ticket id and timeout: %w", err))
		return
	}
	timeout = min(timeout, cap) // a ticket wait blocks at most ticket_wait (review C/F: every blocking call is capped)
	res, err := s.e.WaitTicket(r.Context(), agent, ticket, timeout)
	switch {
	case r.Context().Err() != nil:
		// The caller left (then nobody reads this), or fleetd is stopping: say so, never an empty 200.
		s.fail(w, r, http.StatusServiceUnavailable, fmt.Errorf("fleetd stopped while you waited (a restart or an upgrade); ticket %d is kept in the log with its place: wait on it again", ticket))
	case err != nil:
		s.fail(w, r, errStatus(err), err)
	case res.Denial != nil:
		s.reply(w, r, http.StatusConflict, res)
	default:
		s.reply(w, r, http.StatusOK, s.withOthers(res))
	}
}

// ticketDrop gives up the caller's place in the queue.
func (s *server) ticketDrop(w http.ResponseWriter, r *http.Request) {
	agent, ok := s.auth(w, r, true)
	if !ok {
		return
	}
	ticket, err := strconv.ParseUint(r.PathValue("ticket"), 10, 64)
	if err != nil {
		s.fail(w, r, http.StatusBadRequest, fmt.Errorf("ticket id: %w", err))
		return
	}
	var mine bool
	s.e.View(func(st *engine.State, _ time.Time, _ int64) { mine = st.Lease.Waits[agent].Ticket == ticket })
	if !mine {
		s.fail(w, r, http.StatusNotFound, fmt.Errorf("%w: %d is not a ticket of yours in the queue", engine.ErrUnknownTicket, ticket))
		return
	}
	if _, err := s.e.Do(r.Context(), engine.NewKey(), lease.EndWait{Agent: agent, Reason: string(lease.Dropped)}, 0); err != nil {
		s.fail(w, r, errStatus(err), err)
		return
	}
	res, err := s.e.WaitTicket(r.Context(), agent, ticket, 0)
	if err != nil {
		s.fail(w, r, errStatus(err), err)
		return
	}
	s.reply(w, r, http.StatusOK, res)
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
		for _, l := range st.LiveLeases(now) {
			if !mine || l.Agent == me {
				b.Leases = append(b.Leases, l)
			}
		}
		for agent, wt := range st.Waits {
			if mine && agent != me {
				continue
			}
			if !wt.Live(now) {
				continue
			}
			b.Waits = append(b.Waits, WaitView{Agent: agent, Patterns: wt.Patterns, Victim: wt.Victim, Ticket: wt.Ticket,
				Blockers: st.Blockers(agent, now), Ahead: st.Ahead(agent, now), Since: wt.Since})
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
	// The live config has its own lock, which a reload holds while it takes the engine's
	// (SetPolicy): read it before View, never inside, or a status during a reload deadlocks.
	retry := s.daemonRetry().String()
	s.e.View(func(es *engine.State, now time.Time, lastID int64) {
		ls := es.Lease
		p := ls.Policy
		st = Status{Epoch: ls.Epoch, LastEventID: lastID, Agents: []string{}, Waiting: len(ls.Waits), Now: now,
			LeaseTTL: p.TTL.String(), LeaseWait: p.DefaultWait.String(), TicketWait: p.TicketCap().String(), RenewStep: p.RenewStep.String(), MaxPatterns: p.MaxPatterns, HotFiles: p.HotFiles,
			DaemonRetry: retry}
		for a := range ls.Agents {
			st.Agents = append(st.Agents, a)
		}
		st.LiveLeases = len(ls.LiveLeases(now))
	})
	sort.Strings(st.Agents)
	st.LeaseMode = LeaseExclusive // read outside View, as retry above
	if s.shared(LeaseRequest{}) {
		st.LeaseMode = LeaseShared
	}
	s.reply(w, r, http.StatusOK, st)
}

func (s *server) events(w http.ResponseWriter, r *http.Request) {
	if _, ok := s.auth(w, r, false); !ok {
		return
	}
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

// auth resolves the bearer token. Every call carries one (review A, F2): an agent's,
// or the human's for a read (agent ""), when the route allows it (agentOnly false).
// Any authenticated agent call renews the agent's leases (review A4): writes renew
// inside their own decision, reads renew here. The human's reads renew nothing.
func (s *server) auth(w http.ResponseWriter, r *http.Request, agentOnly bool) (string, bool) {
	if s.isHuman(r.Header.Get("Authorization")) {
		if agentOnly {
			s.fail(w, r, http.StatusForbidden, errors.New("this is an agent's call: use the agent's token (FLEET_TOKEN)"))
			return "", false
		}
		setCaller(r, "human")
		return "", true
	}
	agent := s.tokenAgent(r)
	if agent == "" {
		s.fail(w, r, http.StatusUnauthorized, errors.New("missing or unknown token: an agent sets FLEET_TOKEN; on the host, fleet reads .fleet/human.token"))
		return "", false
	}
	setCaller(r, agent)
	why, notice := s.standing(agent)
	if why != "" { // said by name: a revoked or expired token is not a typo
		s.fail(w, r, http.StatusUnauthorized, errors.New(why+"; ask the human for a new agent"))
		return "", false
	}
	sl := slot(r)
	sl.agent, sl.evicted = true, notice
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
	s.e.View(func(st *engine.State, _ time.Time, _ int64) { agent = st.Lease.AgentByToken(h) })
	return agent
}

func (s *server) touch(ctx context.Context, agent string) error {
	_, err := s.e.Do(ctx, engine.NewKey(), lease.Touch{Agent: agent}, 0)
	return err
}

// decode reads the JSON body and the idempotency key. fleetd makes the key
// unless the client sends one; models never choose keys (review A15).
//
// A key a client sends is bound to the request body and route as well as to the agent and
// the kind of request (review B5): the key fleetd uses is the client's plus a hash of the
// method, the URL path and the body as fleetd understood it (canonicalBody: spacing, field
// order and the wait do not matter). A
// retry that resends the body replays; the same key with another body is a 409. The
// check and the write are two steps, so two concurrent requests that share a key and
// differ in body can both run; a retry that follows a failure cannot.
func (s *server) decode(w http.ResponseWriter, r *http.Request, v any) (string, bool) {
	client := r.Header.Get("Idempotency-Key")
	key := client
	if key == "" {
		key = engine.NewKey()
	}
	// Printable ASCII only: the log's key lookups count bytes where SQLite counts characters (review 0.1.0 F6).
	if len(key) > 128 || strings.ContainsAny(key, "#~") || strings.ContainsFunc(key, func(c rune) bool { return c < 0x20 || c >= 0x7f }) {
		s.fail(w, r, http.StatusBadRequest, errors.New("Idempotency-Key: at most 128 bytes of printable ASCII, no '#' or '~'"))
		return "", false
	}
	if r.ContentLength != 0 {
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(v); err != nil {
			s.fail(w, r, http.StatusBadRequest, fmt.Errorf("request body: %w", err))
			return "", false
		}
	}
	if client == "" {
		return key, true
	}
	canon, err := canonicalBody(v)
	if err != nil {
		s.fail(w, r, http.StatusBadRequest, fmt.Errorf("request body: %w", err))
		return "", false
	}
	// The route is part of the request: release and extend name their lease in the URL (review 0.1.0 F4).
	sum := sha256.Sum256(append([]byte(r.Method+" "+r.URL.Path+"\n"), canon...))
	tag := hex.EncodeToString(sum[:8])
	used, usedBy, other, err := s.e.KeyUsedWithOtherBody(r.Context(), key, tag)
	if err != nil {
		s.fail(w, r, errStatus(err), err)
		return "", false
	}
	if other {
		if old := sha256.Sum256(canon); used == key+"~"+hex.EncodeToString(old[:8]) {
			return used, true // tagged before the route counted: a retry across that upgrade replays as it did then
		}
		if agent := s.tokenAgent(r); agent != "" && agent != usedBy {
			// Another agent's key (review B5): the engine refuses it by name, as before, whatever the body.
			return used, true
		}
		s.fail(w, r, http.StatusConflict, fmt.Errorf("Idempotency-Key %q was already used with a different request body or route; a retry resends the same body, a different request needs a new key", key))
		return "", false
	}
	return key + "~" + tag, true
}

// canonicalBody is the request as fleetd understood it, with sorted keys, minus "wait":
// how long a call may block is how it is delivered, not what it asks for, and a client
// retrying a cut wait (review B3, B4) may ask for a different one.
func canonicalBody(v any) ([]byte, error) {
	b, err := json.Marshal(v)
	if err != nil {
		return nil, err
	}
	var m map[string]any
	if json.Unmarshal(b, &m) != nil { // not an object: the bytes are canonical already
		return b, nil
	}
	delete(m, "wait")
	return json.Marshal(m) // map keys are written sorted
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
	s.log.Info("request", "method", r.Method, "path", r.URL.Path, "status", code, "agent", caller(r))
}

func (s *server) fail(w http.ResponseWriter, r *http.Request, code int, err error) {
	s.reply(w, r, code, errorBody{Error: err.Error()})
}

func errStatus(err error) int {
	switch {
	case errors.Is(err, lease.ErrUnknownLease), errors.Is(err, queue.ErrUnknownJob):
		return http.StatusNotFound
	case errors.Is(err, lease.ErrUnknownAgent), errors.Is(err, lease.ErrTokenEnded):
		return http.StatusUnauthorized
	case errors.Is(err, queue.ErrDraining):
		return http.StatusServiceUnavailable
	case errors.Is(err, lease.ErrNotEvictable):
		return http.StatusConflict
	case errors.Is(err, lease.ErrBadPattern), errors.Is(err, lease.ErrNoPaths), errors.Is(err, verify.ErrNotCarried):
		return http.StatusBadRequest
	case errors.Is(err, engine.ErrKeyReused):
		return http.StatusUnprocessableEntity
	case errors.Is(err, engine.ErrUnknownTicket):
		return http.StatusNotFound
	case errors.Is(err, lease.ErrAgentExists), errors.Is(err, lease.ErrAlreadyWaiting),
		errors.Is(err, queue.ErrWrongState), errors.Is(err, queue.ErrNotHead), errors.Is(err, queue.ErrTrunkMoved), errors.Is(err, verify.ErrNoBaseline):
		return http.StatusConflict
	}
	return http.StatusInternalServerError
}

// isHuman says whether an Authorization value carries the human's token.
func (s *server) isHuman(authz string) bool {
	tok, has := strings.CutPrefix(authz, "Bearer ")
	return has && s.human != "" && hashToken(tok) == s.human
}

// approved is human_approved for a lease request: the human's token rides along in
// HumanHeader. A model cannot set it by writing JSON (review A, F3).
func (s *server) approved(r *http.Request) bool {
	return s.isHuman("Bearer " + r.Header.Get(HumanHeader))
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

func (s *server) daemonRetry() time.Duration {
	if s.opts.DaemonRetry == nil {
		return DefaultDaemonRetry
	}
	return s.opts.DaemonRetry()
}

func cmpOr(s, def string) string {
	if s == "" {
		return def
	}
	return s
}
