// Package lease is the pure core of fleet's intent leases. Decide turns a
// command into events; Apply folds one event into State. Nothing here reads
// the clock, touches disk or starts goroutines: the engine passes `now` in and
// persists the events, so replaying the log rebuilds exactly the same State.
package lease

import (
	"cmp"
	"errors"
	"fmt"
	"path"
	"slices"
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
	Evicted  Status = "evicted"  // terminal: the human took it back (fleet lease evict)
)

// canMove is the transition table. Released and Expired are terminal, so an
// expired lease can never come back to life over a lease granted after it.
func canMove(from, to Status) bool {
	switch from {
	case Active:
		return to == Frozen || to == Released || to == Expired || to == Evicted
	case Frozen:
		return to == Active || to == Released
	case Released, Expired, Evicted:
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
	ID       string   `json:"id"`
	Agent    string   `json:"agent"`
	Goal     string   `json:"goal"`
	Paths    []string `json:"paths,omitempty"`
	NewPaths []string `json:"new_paths,omitempty"` // files the agent will create; they overlap like Paths (review A7)
	Checks   []Check  `json:"checks,omitempty"`
	Epoch    uint64   `json:"epoch"` // fencing token: bumped on grant and on every extension
	// Shared leases may overlap other shared leases; an exclusive one overlaps no other agent's
	// live lease. A lease logged before the field is exclusive, so old logs replay as they did.
	Shared    bool      `json:"shared,omitempty"`
	ExpiresAt time.Time `json:"expires_at"`
	Status    Status    `json:"status"`
	Evicted   *Eviction `json:"evicted,omitempty"` // evicted: by whom, why, when
}

// Eviction is the human taking a lease back: what its holder is told on its next call.
type Eviction struct {
	By     string    `json:"by"`
	Reason string    `json:"reason"`
	At     time.Time `json:"at"`
}

// Token is how an agent's token stands, when it can end: an expiry set at registration,
// or the human's revocation. A token with neither has no entry.
type Token struct {
	Expires time.Time `json:"expires,omitzero"`
	Revoked time.Time `json:"revoked,omitzero"`
}

// TokenEnd says whether a token still authenticates, and if not, why.
type TokenEnd string

const (
	TokenValid   TokenEnd = ""
	TokenRevoked TokenEnd = "revoked"
	TokenExpired TokenEnd = "expired"
)

// Ended says whether the token no longer authenticates at now, and why.
func (t Token) Ended(now time.Time) TokenEnd {
	switch {
	case !t.Revoked.IsZero():
		return TokenRevoked
	case !t.Expires.IsZero() && !now.Before(t.Expires):
		return TokenExpired
	}
	return TokenValid
}

// Live is the only definition of liveness. A missing expiry counts as
// expired; a frozen lease is live whatever the clock says.
func (l Lease) Live(now time.Time) bool {
	switch l.Status {
	case Frozen:
		return true
	case Active:
		return !l.ExpiresAt.IsZero() && l.ExpiresAt.After(now)
	case Released, Expired, Evicted:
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
	TicketWait  time.Duration `json:"ticket_wait"`  // how long one wait on a ticket may block (TicketCap)
}

// TicketCap is the longest one wait on a ticket blocks: TicketWait, never less than
// DefaultWait. The first call stays short so the agent learns who holds the path and can
// choose; an agent that then chooses to wait on its ticket waits in one long call, not one
// per minute (each call is a model turn).
func (p Policy) TicketCap() time.Duration { return max(p.TicketWait, p.DefaultWait) }

// DefaultPolicy is the brief's defaults: 30 minute TTL, 32 patterns, CHANGELOG.md hot.
// The wait is one minute: long enough to ride out a holder that is about to release,
// short enough that the agent is told who holds the path and can work on something else.
// Ten minutes (the first default) cost agents up to 5,121 s in one call in the pilot.
// A wait on a ticket, which the agent chose after that first answer, blocks up to ten.
func DefaultPolicy() Policy {
	return Policy{TTL: 30 * time.Minute, RenewStep: time.Minute, MaxPatterns: 32, HotFiles: []string{"CHANGELOG.md"}, DefaultWait: time.Minute, TicketWait: 10 * time.Minute}
}

// Wait is an agent's ticket: a blocked request kept in the queue for its paths
// until fleetd can grant it. Tickets are served in the order of the events that
// created them. Serve grants a ticket when no live lease of another agent and no
// older live ticket overlaps it, whether or not its agent is on a call right then;
// a ticket outlives the call that took it. Patterns is what was asked; what it waits
// for is its claim, computed from the state now, so the edges are never stale.
type Wait struct {
	Patterns []string  `json:"patterns"`
	Victim   bool      `json:"victim,omitempty"`  // chosen to break a deadlock (dropped in the same batch)
	Ticket   uint64    `json:"ticket"`            // its place: lower is older
	Until    time.Time `json:"until,omitzero"`    // the ticket lapses here: one lease TTL after its agent's last call
	Request  *Lease    `json:"request,omitempty"` // what to grant: no ID for an acquire, the lease's ID for an extend
	Dropped  []string  `json:"dropped,omitempty"` // hot files left out of the request
	Since    time.Time `json:"since,omitzero"`    // when the ticket was taken (zero in logs from before 0.1.0)
}

// claim is what granting ticket w needs now, read against the lease it extends as that
// lease stands: serve, who is ahead, ticket status, the board and the wait-for edges all
// read it, so they cannot disagree (review 2026-11-12 #2). A wait from before modes is exclusive.
func (s *State) claim(w Wait) ([]string, bool) {
	if w.Request == nil {
		return w.Patterns, false
	}
	cur, extend := s.Leases[w.Request.ID]
	return claimOn(w, cur, extend)
}

// claimOn is claim against cur, the lease w extends (none for an acquire). An extend is
// granted in the lease's mode, never weaker; one that makes it exclusive needs all of it free.
func claimOn(w Wait, cur Lease, extend bool) ([]string, bool) {
	if extend && cur.Shared && !w.Request.Shared {
		return union(cur.Patterns(), w.Patterns), false
	}
	return w.Patterns, w.Request.Shared && (!extend || cur.Shared)
}

// blocks is the one rule for who stands in whose way: two overlapping claims of different
// agents (leases or tickets) block each other unless both are shared.
func blocks(shared, other bool) bool { return !shared || !other }

// Live says whether the ticket still holds its place. A wait from before tickets had
// an expiry lives until it ends or the daemon restarts, as waits always did.
func (w Wait) Live(now time.Time) bool { return w.Until.IsZero() || w.Until.After(now) }

// TicketEnd is how a ticket left the queue: granted as LeaseID, or Reason.
type TicketEnd struct {
	Agent   string `json:"agent"`
	Reason  Reason `json:"reason"`
	LeaseID string `json:"lease_id,omitempty"`
}

// Ticket is a place in the queue ahead of a request.
type Ticket struct {
	Agent  string   `json:"agent"`
	Ticket uint64   `json:"ticket"`
	Paths  []string `json:"paths"`
}

// State is the projection of the event log that lease decisions need.
type State struct {
	Policy  Policy
	Epoch   uint64               // highest fencing epoch handed out
	Tickets uint64               // highest ticket handed out
	Agents  map[string]string    // agent name -> hex SHA-256 of its token
	Leases  map[string]Lease     // every lease ever granted, by ID
	Waits   map[string]Wait      // agent -> its ticket (one per agent)
	Ended   map[uint64]TicketEnd // ticket -> how it left the queue
	// Warned is what the early warning currently reports per agent, with when each
	// path was first seen outside a lease. It is what makes "first detection" a fact.
	Warned map[string]map[string]time.Time
	// Overlaps is, per agent and overlap (OverlapNote.TellKey), the Print it was last told.
	Overlaps map[string]map[string]string
	Tokens   map[string]Token // agent -> its token's expiry or revocation, for agents that have either
	// Evicted is, per agent, its leases the human evicted since its last grant: what its calls are told.
	Evicted map[string][]string

	// Indexes, kept by Apply from Status alone (never the clock), so a decision
	// costs what is open now and not every lease ever granted.
	byToken map[string]string              // hex SHA-256 of a token -> its agent
	open    map[string]map[string]struct{} // agent -> its leases not yet released or expired
	byLit   []litRef                       // the literal of each open lease's patterns, sorted
	lits    map[string]int                 // how many byLit entries have each literal
}

type litRef struct{ lit, id string }

// NewState returns the empty state a replay starts from.
func NewState(p Policy) *State {
	return &State{Policy: p, Agents: map[string]string{}, Leases: map[string]Lease{}, Waits: map[string]Wait{}, Ended: map[uint64]TicketEnd{}, Warned: map[string]map[string]time.Time{}, Overlaps: map[string]map[string]string{}, Tokens: map[string]Token{}, Evicted: map[string][]string{}, byToken: map[string]string{}, open: map[string]map[string]struct{}{}, lits: map[string]int{}}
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
		s.Agents[ev.Agent], s.byToken[ev.TokenSHA256] = ev.TokenSHA256, ev.Agent
		if !ev.ExpiresAt.IsZero() {
			s.Tokens[ev.Agent] = Token{Expires: ev.ExpiresAt}
		}
	case AgentRevoked:
		t, ok := s.Tokens[ev.Agent]
		if _, known := s.Agents[ev.Agent]; !known || (ok && !t.Revoked.IsZero()) {
			return fmt.Errorf("%w: revoke %q", ErrCorrupt, ev.Agent)
		}
		t.Revoked = ev.At
		s.Tokens[ev.Agent] = t
	case LeaseEvicted:
		l := s.Leases[ev.LeaseID]
		if err := s.move(ev.LeaseID, Evicted, time.Time{}); err != nil || ev.Evicted == nil {
			return fmt.Errorf("%w: evict %s", ErrCorrupt, ev.LeaseID)
		}
		s.Epoch++ // the fence moves: whatever the holder has under the old epoch is stale
		l.Status, l.Epoch, l.Evicted = Evicted, s.Epoch, ev.Evicted
		s.Leases[l.ID] = l
		s.Evicted[l.Agent] = append(s.Evicted[l.Agent], l.ID)
	case DaemonStarted:
		for a, w := range s.Waits {
			if w.Request == nil { // logged before tickets: a wait that was its connection's, gone with it
				delete(s.Waits, a)
			}
		}
	case LeaseGranted, LeaseExtended:
		if ev.Lease == nil || ev.Lease.Epoch <= s.Epoch || ev.Lease.Status != Active {
			return fmt.Errorf("%w: %s without a newer active lease", ErrCorrupt, ev.Type)
		}
		old, exists := s.Leases[ev.Lease.ID]
		if exists != (ev.Type == LeaseExtended) || (exists && old.Status != Active) {
			return fmt.Errorf("%w: %s %s", ErrCorrupt, ev.Type, ev.Lease.ID)
		}
		s.Epoch = ev.Lease.Epoch
		if ev.Type == LeaseGranted && ev.Ticket == 0 {
			delete(s.Evicted, ev.Lease.Agent) // the agent asked and got a new lease: that reply told it
		}
		if ev.Ticket != 0 {
			s.Ended[ev.Ticket] = TicketEnd{Agent: ev.Lease.Agent, Reason: Granted, LeaseID: ev.Lease.ID}
		}
		s.track(old, false)
		s.Leases[ev.Lease.ID] = *ev.Lease
		s.track(*ev.Lease, true)
	case LeaseRenewed:
		if w, ok := s.Waits[ev.Agent]; ok && ev.Ticket != 0 {
			if w.Ticket != ev.Ticket {
				return fmt.Errorf("%w: renew ticket %d of %s", ErrCorrupt, ev.Ticket, ev.Agent)
			}
			w.Until = ev.ExpiresAt
			s.Waits[ev.Agent] = w
		}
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
	case LeaseDenied, EditChecked, WorkspaceCreated, WorkspaceDestroyed, Exported, BaselineAccepted:
		// Nothing changes; the record is the point (the benchmark counts denials and edits).
	case EditWarned, EditWarnCleared:
		if ev.Warned == nil {
			return fmt.Errorf("%w: %s without paths", ErrCorrupt, ev.Type)
		}
		s.applyWarned(ev)
	case OverlapWarned:
		if ev.Overlap == nil {
			return fmt.Errorf("%w: %s without an overlap", ErrCorrupt, ev.Type)
		}
		if s.Overlaps[ev.Agent] == nil {
			s.Overlaps[ev.Agent] = map[string]string{}
		}
		s.Overlaps[ev.Agent][ev.Overlap.TellKey()] = ev.Overlap.Print
	case WaitStarted:
		t := ev.Ticket
		if t == 0 { // logged before tickets: the next one, in log order
			t = s.Tickets + 1
		}
		if t <= s.Tickets {
			return fmt.Errorf("%w: ticket %d after %d", ErrCorrupt, t, s.Tickets)
		}
		s.Tickets = t
		s.Waits[ev.Agent] = Wait{Patterns: ev.Patterns, Ticket: t, Until: ev.ExpiresAt, Request: ev.Lease, Dropped: ev.Dropped, Since: ev.At}
	case WaitEnded:
		if w, ok := s.Waits[ev.Agent]; ok {
			s.Ended[w.Ticket] = TicketEnd{Agent: ev.Agent, Reason: Reason(ev.Reason)}
		}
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
	return s.openWhere(agent, func(l Lease) bool { return l.Live(now) })
}

// AgentByToken is the agent whose token hashes to sum, or "".
func (s *State) AgentByToken(sum string) string { return s.byToken[sum] }

// LiveLeases returns every live lease, by ID.
func (s *State) LiveLeases(now time.Time) []Lease {
	return s.openWhere("", func(l Lease) bool { return l.Live(now) })
}

// openWhere returns the open leases of agent ("": of everyone) that keep accepts,
// by ID. Only the matches are sorted.
func (s *State) openWhere(agent string, keep func(Lease) bool) []Lease {
	var out []Lease
	each := func(ids map[string]struct{}) {
		for id := range ids {
			if l := s.Leases[id]; keep(l) {
				out = append(out, l)
			}
		}
	}
	if agent != "" {
		each(s.open[agent])
		return byID(out)
	}
	for _, ids := range s.open {
		each(ids)
	}
	return byID(out)
}

// overlapping returns the open leases that keep accepts and that may overlap want, by
// ID. Overlap(p, q) implies one literal is a prefix of the other, so only index
// entries whose literal is a prefix of literal(q), or has it as a prefix, are looked at.
func (s *State) overlapping(want []string, keep func(Lease) bool) []Lease {
	seen := map[string]bool{}
	var out []Lease
	add := func(id string) {
		if l := s.Leases[id]; !seen[id] && keep(l) && anyOverlap(l.Patterns(), want) {
			out = append(out, l)
		}
		seen[id] = true
	}
	for _, q := range want {
		lq := literal(q)
		for n := 0; n < len(lq); n++ { // proper prefixes of lq; most are no literal at all
			if s.lits[lq[:n]] == 0 {
				continue
			}
			for i := s.lowerBound(lq[:n]); i < len(s.byLit) && s.byLit[i].lit == lq[:n]; i++ {
				add(s.byLit[i].id)
			}
		}
		for i := s.lowerBound(lq); i < len(s.byLit) && strings.HasPrefix(s.byLit[i].lit, lq); i++ {
			add(s.byLit[i].id)
		}
	}
	return byID(out)
}

func (s *State) lowerBound(lit string) int {
	i, _ := slices.BinarySearchFunc(s.byLit, litRef{lit, ""}, compareRef)
	return i
}

// track adds a lease to the indexes or takes it out.
func (s *State) track(l Lease, in bool) {
	if l.ID == "" {
		return
	}
	switch ids := s.open[l.Agent]; {
	case in && ids == nil:
		s.open[l.Agent] = map[string]struct{}{l.ID: {}}
	case in:
		ids[l.ID] = struct{}{}
	default:
		if delete(ids, l.ID); len(ids) == 0 {
			delete(s.open, l.Agent)
		}
	}
	for _, p := range l.Patterns() {
		r := litRef{literal(p), l.ID}
		i, found := slices.BinarySearchFunc(s.byLit, r, compareRef)
		switch {
		case in && !found:
			s.byLit = slices.Insert(s.byLit, i, r)
			s.lits[r.lit]++
		case !in && found:
			s.byLit = slices.Delete(s.byLit, i, i+1)
			if s.lits[r.lit]--; s.lits[r.lit] == 0 {
				delete(s.lits, r.lit)
			}
		}
	}
}

func compareRef(a, b litRef) int {
	return cmp.Or(strings.Compare(a.lit, b.lit), strings.Compare(a.id, b.id))
}

// byID orders leases by ID numerically, so L9 comes before L10: oldest first (review B, S3).
func byID(ls []Lease) []Lease {
	slices.SortFunc(ls, func(a, b Lease) int { return cmp.Or(cmp.Compare(len(a.ID), len(b.ID)), strings.Compare(a.ID, b.ID)) })
	return ls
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
	if to == Released || to == Expired || to == Evicted {
		s.track(l, false)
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

// IsHot reports whether a requested pattern or changed path names a hot file. A
// plain entry is one file and names only itself: Covers would also take it as a
// directory, and then a directory named like a hot file would carry any files past
// the fence (review adversarial-0.1.0 L7). A glob entry matches by pattern.
func (p Policy) IsHot(pat string) bool {
	for _, h := range p.HotFiles {
		if pat == h || (isGlob(h) && !isGlob(pat) && Covers(h, pat)) {
			return true
		}
	}
	return false
}
