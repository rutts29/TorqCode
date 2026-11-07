// Package lease is the pure core of fleet's intent leases. Decide turns a
// command into events; Apply folds one event into State. Nothing here reads
// the clock, touches disk or starts goroutines: the engine passes `now` in and
// persists the events, so replaying the log rebuilds exactly the same State.
package lease

import (
	"errors"
	"fmt"
	"path"
	"strings"
	"time"

	"github.com/bmatcuk/doublestar/v4"
)

// Status is where a lease is in its life. Allowed moves are in canMove.
type Status string

const (
	Active   Status = "active"   // live until ExpiresAt; renewed by any call from its agent
	Frozen   Status = "frozen"   // its change is in the landing queue: live, no TTL, not the agent's to release (review A3)
	Released Status = "released" // terminal
	Expired  Status = "expired"  // terminal: TTL lapsed and someone needed the paths, or the reaper saw it
)

// canMove is the transition table. Released and Expired are terminal, so an
// expired lease can never come back to life over a lease granted after it.
func canMove(from, to Status) bool {
	switch from {
	case Active:
		return to == Frozen || to == Released || to == Expired
	case Frozen:
		return to == Active || to == Released
	case Released, Expired:
		return false
	}
	return false
}

// CheckMode says what a declared check must do at landing (brief §4.4).
type CheckMode string

const (
	Keep      CheckMode = "keep"      // must pass before and after (PASS_TO_PASS)
	Establish CheckMode = "establish" // must fail on trunk, pass on the candidate (FAIL_TO_PASS)
)

// Check is a pytest node id the agent promises to keep or establish.
type Check struct {
	Node string    `json:"node"`
	Mode CheckMode `json:"mode"`
}

// Lease is a write intent on a set of path patterns.
type Lease struct {
	ID        string    `json:"id"`
	Agent     string    `json:"agent"`
	Goal      string    `json:"goal"`
	Paths     []string  `json:"paths,omitempty"`
	NewPaths  []string  `json:"new_paths,omitempty"` // files the agent will create; they overlap like Paths (review A7)
	Checks    []Check   `json:"checks,omitempty"`
	Epoch     uint64    `json:"epoch"` // fencing token: bumped on grant and on every extension
	ExpiresAt time.Time `json:"expires_at"`
	Status    Status    `json:"status"`
}

// Live is the only definition of liveness. A missing expiry counts as
// expired; a frozen lease is live whatever the clock says.
func (l Lease) Live(now time.Time) bool {
	switch l.Status {
	case Frozen:
		return true
	case Active:
		return !l.ExpiresAt.IsZero() && l.ExpiresAt.After(now)
	case Released, Expired:
		return false
	}
	return false
}

// Patterns is every pattern the lease holds, existing and new files alike.
func (l Lease) Patterns() []string {
	return append(append([]string(nil), l.Paths...), l.NewPaths...)
}

// Covers reports whether the lease covers a concrete repo-relative path.
func (l Lease) Covers(p string) bool {
	for _, pat := range l.Patterns() {
		if Covers(pat, p) {
			return true
		}
	}
	return false
}

// Policy is daemon configuration. It is not derived from events, so a
// restart with a different TTL changes future grants, never past ones.
type Policy struct {
	TTL         time.Duration `json:"ttl"`
	RenewStep   time.Duration `json:"renew_step"` // only renew when expiry moves by at least this much
	MaxPatterns int           `json:"max_patterns"`
	HotFiles    []string      `json:"hot_files"`    // merged by rule at landing, never leased (review A11)
	DefaultWait time.Duration `json:"default_wait"` // how long a tool call blocks on a held path unless it says otherwise (brief §4.2)
}

// DefaultPolicy is the brief's defaults: 30 minute TTL, 32 patterns, CHANGELOG.md hot.
// A ten minute wait outlasts most of a holder's edit-and-verify cycle.
func DefaultPolicy() Policy {
	return Policy{TTL: 30 * time.Minute, RenewStep: time.Minute, MaxPatterns: 32, HotFiles: []string{"CHANGELOG.md"}, DefaultWait: 10 * time.Minute}
}

// Wait is an agent blocked on a request. The wait-for edges are computed
// from Patterns against live leases, so they are never stale.
type Wait struct {
	Patterns []string `json:"patterns"`
	Victim   bool     `json:"victim,omitempty"` // chosen to break a deadlock; its next attempt is denied
}

// State is the projection of the event log that lease decisions need.
type State struct {
	Policy Policy
	Epoch  uint64            // highest fencing epoch handed out
	Agents map[string]string // agent name -> hex SHA-256 of its token
	Leases map[string]Lease  // every lease ever granted, by ID
	Waits  map[string]Wait   // agent -> its blocked request
	// Warned is what the early warning currently reports per agent, with when each
	// path was first seen outside a lease. It is what makes "first detection" a fact.
	Warned map[string]map[string]time.Time
}

// NewState returns the empty state a replay starts from.
func NewState(p Policy) *State {
	return &State{Policy: p, Agents: map[string]string{}, Leases: map[string]Lease{}, Waits: map[string]Wait{}, Warned: map[string]map[string]time.Time{}}
}

// ErrCorrupt means an event cannot follow the state it is applied to.
var ErrCorrupt = errors.New("event does not apply to state")

// Apply folds one event into the state. It validates every transition so a
// log that does not replay cleanly stops the daemon instead of diverging.
func (s *State) Apply(ev Event) error {
	switch ev.Type {
	case AgentRegistered:
		if _, ok := s.Agents[ev.Agent]; ok || ev.TokenSHA256 == "" {
			return fmt.Errorf("%w: register %q", ErrCorrupt, ev.Agent)
		}
		s.Agents[ev.Agent] = ev.TokenSHA256
	case DaemonStarted:
		s.Waits = map[string]Wait{} // blocked connections do not survive a restart
	case LeaseGranted, LeaseExtended:
		if ev.Lease == nil || ev.Lease.Epoch <= s.Epoch || ev.Lease.Status != Active {
			return fmt.Errorf("%w: %s without a newer active lease", ErrCorrupt, ev.Type)
		}
		old, exists := s.Leases[ev.Lease.ID]
		if exists != (ev.Type == LeaseExtended) || (exists && old.Status != Active) {
			return fmt.Errorf("%w: %s %s", ErrCorrupt, ev.Type, ev.Lease.ID)
		}
		s.Epoch = ev.Lease.Epoch
		s.Leases[ev.Lease.ID] = *ev.Lease
	case LeaseRenewed:
		for _, id := range ev.LeaseIDs {
			l, ok := s.Leases[id]
			if !ok || l.Status != Active {
				return fmt.Errorf("%w: renew %s", ErrCorrupt, id)
			}
			l.ExpiresAt = ev.ExpiresAt
			s.Leases[id] = l
		}
	case LeaseReleased:
		return s.move(ev.LeaseID, Released, time.Time{})
	case LeaseFrozen:
		return s.move(ev.LeaseID, Frozen, time.Time{})
	case LeaseUnfrozen:
		return s.move(ev.LeaseID, Active, ev.ExpiresAt)
	case LeaseExpired:
		return s.move(ev.LeaseID, Expired, time.Time{})
	case LeaseDenied, EditChecked, WorkspaceCreated, WorkspaceDestroyed:
		// Nothing changes; the record is the point (the benchmark counts denials and edits).
	case EditWarned, EditWarnCleared:
		if ev.Warned == nil {
			return fmt.Errorf("%w: %s without paths", ErrCorrupt, ev.Type)
		}
		s.applyWarned(ev)
	case WaitStarted:
		s.Waits[ev.Agent] = Wait{Patterns: ev.Patterns}
	case WaitEnded:
		delete(s.Waits, ev.Agent)
	case DeadlockVictim:
		w, ok := s.Waits[ev.Agent]
		if !ok {
			return fmt.Errorf("%w: victim %s is not waiting", ErrCorrupt, ev.Agent)
		}
		w.Victim = true
		s.Waits[ev.Agent] = w
	default:
		return fmt.Errorf("%w: unknown event type %q", ErrCorrupt, ev.Type)
	}
	return nil
}

func (s *State) applyWarned(ev Event) {
	seen := s.Warned[ev.Agent]
	for _, p := range ev.Warned.Paths {
		switch {
		case ev.Type == EditWarnCleared:
			delete(seen, p)
		case seen == nil:
			seen = map[string]time.Time{p: ev.Warned.FirstSeen[p]}
		default:
			if _, ok := seen[p]; !ok {
				seen[p] = ev.Warned.FirstSeen[p]
			}
		}
	}
	if len(seen) == 0 {
		delete(s.Warned, ev.Agent)
		return
	}
	s.Warned[ev.Agent] = seen
}

// Outside returns the paths, in order, that none of the leases cover and that are
// not hot files. It is the one definition of "out of lease": the queue's fence at
// landing, the refusal at submit and the warning on a fleet call all read it.
func (p Policy) Outside(paths []string, leases ...Lease) []string {
	var out []string
	for _, path := range paths {
		covered := p.IsHot(path)
		for i := 0; i < len(leases) && !covered; i++ {
			covered = leases[i].Covers(path)
		}
		if !covered {
			out = append(out, path)
		}
	}
	return out
}

// LiveOf returns an agent's live leases, oldest first. A frozen lease counts: its
// paths are still this agent's while the landing is in the lane.
func (s *State) LiveOf(agent string, now time.Time) []Lease {
	var out []Lease
	for _, id := range sortedIDs(s.Leases) {
		if l := s.Leases[id]; l.Agent == agent && l.Live(now) {
			out = append(out, l)
		}
	}
	return out
}

// OutOfLease is the early warning's decision: which of these changed paths are
// outside everything this agent holds right now.
func (s *State) OutOfLease(agent string, paths []string, now time.Time) []string {
	return s.Policy.Outside(paths, s.LiveOf(agent, now)...)
}

func (s *State) move(id string, to Status, expires time.Time) error {
	l, ok := s.Leases[id]
	if !ok || !canMove(l.Status, to) {
		return fmt.Errorf("%w: lease %s cannot move to %s", ErrCorrupt, id, to)
	}
	l.Status = to
	if !expires.IsZero() {
		l.ExpiresAt = expires
	}
	s.Leases[id] = l
	return nil
}

// ---- patterns -------------------------------------------------------------

// A pattern is a repo-relative literal path (a file, or a directory and
// everything under it) or a doublestar glob.

func isGlob(p string) bool { return strings.ContainsAny(p, `*?[{\`) }

// literal is the part of a pattern before its first glob metacharacter.
// Every path a pattern covers starts with it.
func literal(p string) string {
	if i := strings.IndexAny(p, `*?[{\`); i >= 0 {
		return p[:i]
	}
	return p
}

// Overlap reports whether some path could be covered by both patterns. It
// must never miss a real overlap (false positives only cost a wait): any
// path covered by p starts with literal(p), so a common path forces one
// literal to be a prefix of the other. Two plain literals get the exact
// answer: equal, or one is a directory holding the other.
func Overlap(p, q string) bool {
	a, b := literal(p), literal(q)
	if !isGlob(p) && !isGlob(q) {
		return a == b || strings.HasPrefix(a, b+"/") || strings.HasPrefix(b, a+"/")
	}
	return strings.HasPrefix(a, b) || strings.HasPrefix(b, a)
}

// Covers reports whether pattern pat covers the concrete path p.
func Covers(pat, p string) bool {
	if !isGlob(pat) {
		return p == pat || strings.HasPrefix(p, pat+"/")
	}
	ok, err := doublestar.Match(pat, p)
	return err == nil && ok
}

// ErrBadPattern is returned for absolute, escaping or malformed patterns.
var ErrBadPattern = errors.New("bad path pattern")

func normalize(p string) (string, error) {
	c := path.Clean(strings.TrimSpace(p))
	if p == "" || path.IsAbs(c) || c == "." || c == ".." || strings.HasPrefix(c, "../") || !doublestar.ValidatePattern(c) {
		return "", fmt.Errorf("%w: %q", ErrBadPattern, p)
	}
	return c, nil
}

// IsHot reports whether a requested pattern or changed path names a hot file.
func (p Policy) IsHot(pat string) bool {
	for _, h := range p.HotFiles {
		if pat == h || (!isGlob(pat) && Covers(h, pat)) {
			return true
		}
	}
	return false
}
