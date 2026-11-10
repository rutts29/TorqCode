package api

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"path"
	"slices"
	"strings"
	"time"
	"unicode"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/lease"
)

// Limits on what an agent writes into a lease (surface review F1a, F1b, F5b, F7). Every
// lease request, from the MCP server, the CLI or a raw HTTP client, reaches the engine
// through the lease handler, so these hold for every entry point. Other agents read
// these strings in their tool results and the human reads them in a terminal: a
// control character there can rewrite the human's screen, and their size is paid in
// every other agent's replies.
const (
	MaxPatternBytes = 300  // one path pattern
	MaxNodeBytes    = 300  // one check's pytest node id
	MaxGoalBytes    = 2000 // a lease's goal; the board and the digest show its first 200 characters
	// DefaultMaxLeasesPerAgent is config max_leases_per_agent when unset: live leases (frozen
	// ones included) plus a ticket in the queue, per agent.
	DefaultMaxLeasesPerAgent = 16
)

// CheckModes is every mode a declared check can have: the list the checker accepts
// (verifier/fleet_verifier/__main__.py, load_spec; a test keeps the two equal).
var CheckModes = []lease.CheckMode{lease.Keep, lease.Establish}

// ValidCheck refuses a check the checker would raise on, and a node that is not one line
// of a bounded length.
func ValidCheck(c lease.Check) error {
	if !slices.Contains(CheckModes, c.Mode) {
		return fmt.Errorf("check %q: mode %q: want keep or establish", clip(c.Node), c.Mode)
	}
	if c.Node == "" {
		return errors.New("check: node is empty: want a pytest node id, e.g. tests/test_x.py::test_y")
	}
	if err := agentString("check node", c.Node, MaxNodeBytes); err != nil {
		return err
	}
	return nil
}

// validPattern refuses a pattern with a control or invisible format character, longer
// than MaxPatternBytes, or naming a .git directory: nothing under .git is ever landed,
// and the hook's own settings and the agent's token live there (F5b).
func validPattern(p string) error {
	if err := agentString("path pattern", p, MaxPatternBytes); err != nil {
		return err
	}
	for _, seg := range strings.Split(path.Clean(strings.TrimSpace(p)), "/") {
		if strings.EqualFold(seg, ".git") {
			return fmt.Errorf("path pattern %q: .git is never leased: nothing under it lands, and the session's own settings live there", p)
		}
	}
	return nil
}

// agentString refuses an agent-written string that is too long or carries a character a
// terminal or a model could read as something other than text.
func agentString(what, s string, max int) error {
	if len(s) > max {
		return fmt.Errorf("%s %q: %d bytes, at most %d", what, clip(s), len(s), max)
	}
	if i := strings.IndexFunc(s, unsafeRune); i >= 0 {
		return fmt.Errorf("%s %q: control or format character %U at byte %d", what, clip(s), []rune(s[i:])[0], i)
	}
	return nil
}

// unsafeRune is a control character (C0, DEL, C1) or an invisible format character
// (bidirectional overrides, zero-width joiners): what can move a cursor or reorder text.
func unsafeRune(r rune) bool { return unicode.IsControl(r) || unicode.Is(unicode.Cf, r) }

// clip keeps an error message about an oversized string short.
func clip(s string) string {
	if len(s) > 60 {
		return s[:60] + "..."
	}
	return s
}

// checkLease refuses a lease request whose agent-written parts break the limits above.
// maxPatterns bounds the checks too: a lease's checks are as many as its patterns at most.
func checkLease(req LeaseRequest, maxPatterns int) error {
	if len(req.Goal) > MaxGoalBytes {
		return fmt.Errorf("goal: %d bytes, at most %d: say in a sentence or two what you are changing", len(req.Goal), MaxGoalBytes)
	}
	for _, p := range append(slices.Clone(req.Paths), req.NewPaths...) {
		if err := validPattern(p); err != nil {
			return err
		}
	}
	if len(req.Checks) > maxPatterns {
		return fmt.Errorf("%d checks, at most %d (max_patterns)", len(req.Checks), maxPatterns)
	}
	for _, c := range req.Checks {
		if err := ValidCheck(c); err != nil {
			return err
		}
	}
	return nil
}

// errTooManyLeases is an acquire over max_leases_per_agent.
var errTooManyLeases = errors.New("too many live leases")

// admitAcquire counts an acquire against the agent's cap: its live leases, its ticket
// in the queue, and its acquires still in flight here. The count and the reservation
// happen under one lock, so concurrent acquires of one agent cannot all pass on the
// same count; a request the engine has already seen (a retry under the same
// Idempotency-Key) is a replay, never a new lease, and is let through. The caller
// runs done when its acquire has returned.
func (s *server) admitAcquire(ctx context.Context, r *http.Request, agent string) (done func(), err error) {
	limit := DefaultMaxLeasesPerAgent
	if s.opts.MaxLeasesPerAgent != nil {
		if n := s.opts.MaxLeasesPerAgent(); n > 0 {
			limit = n
		}
	}
	s.capMu.Lock()
	defer s.capMu.Unlock()
	held := s.inflight[agent]
	s.e.View(func(st *engine.State, now time.Time, _ int64) {
		held += len(st.Lease.LiveOf(agent, now))
		if w, ok := st.Lease.Waits[agent]; ok && w.Live(now) {
			held++
		}
	})
	if held >= limit && !s.replay(ctx, r) {
		return nil, fmt.Errorf("%w: %s holds %d (live leases, a ticket in the queue and acquires in flight), at most %d (config max_leases_per_agent): land or release one, or extend a lease you hold, before acquiring another",
			errTooManyLeases, agent, held, limit)
	}
	s.inflight[agent]++
	return func() {
		s.capMu.Lock()
		defer s.capMu.Unlock()
		if s.inflight[agent]--; s.inflight[agent] <= 0 {
			delete(s.inflight, agent)
		}
	}, nil
}

// replay says whether the request's Idempotency-Key was already used. decode has
// already answered 409 to the same key with another body, so an earlier use is this
// same request: the engine replays its result and grants nothing new.
func (s *server) replay(ctx context.Context, r *http.Request) bool {
	key := r.Header.Get("Idempotency-Key")
	if key == "" {
		return false
	}
	_, _, used, err := s.e.KeyUsedWithOtherBody(ctx, key, "-") // tags are hex, so none is "-": this finds any earlier use
	return err == nil && used
}
