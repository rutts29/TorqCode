package lease

import (
	"errors"
	"fmt"
	"slices"
	"sort"
	"time"
)

// EventType names an event in the log.
type EventType string

const (
	AgentRegistered EventType = "agent_registered"
	DaemonStarted   EventType = "daemon_started"
	LeaseGranted    EventType = "lease_granted"
	LeaseExtended   EventType = "lease_extended"
	LeaseRenewed    EventType = "lease_renewed"
	LeaseReleased   EventType = "lease_released"
	LeaseFrozen     EventType = "lease_frozen"
	LeaseUnfrozen   EventType = "lease_unfrozen"
	LeaseExpired    EventType = "lease_expired"
	LeaseDenied     EventType = "lease_denied"
	WaitStarted     EventType = "wait_started"
	WaitEnded       EventType = "wait_ended"
	DeadlockVictim  EventType = "deadlock_victim"
	EditChecked     EventType = "edit_checked"
	// The early warning, which needs nothing from the agent's harness: a path was
	// seen changed outside the agent's leases, and later no longer was.
	EditWarned      EventType = "edit_warned"
	EditWarnCleared EventType = "edit_warn_cleared"
	// A workspace came or went. Nothing in the state depends on them: the log is
	// the one ordered record, and the benchmark reads workspaces from it.
	WorkspaceCreated   EventType = "workspace_created"
	WorkspaceDestroyed EventType = "workspace_destroyed"
)

// Event is one fact. Type says which fields are set; the rest stay empty.
type Event struct {
	Type        EventType `json:"-"`
	Agent       string    `json:"agent,omitempty"`
	TokenSHA256 string    `json:"token_sha256,omitempty"` // agent_registered: the token itself is never stored
	Lease       *Lease    `json:"lease,omitempty"`        // granted, extended: the full lease after the change
	Dropped     []string  `json:"dropped,omitempty"`      // granted, extended: hot files left to union-merge
	LeaseID     string    `json:"lease_id,omitempty"`     // released, frozen, unfrozen, expired
	LeaseIDs    []string  `json:"lease_ids,omitempty"`    // renewed
	ExpiresAt   time.Time `json:"expires_at,omitzero"`    // renewed, unfrozen
	Denial      *Denial   `json:"denial,omitempty"`       // denied
	Patterns    []string  `json:"patterns,omitempty"`     // wait_started
	Reason      string    `json:"reason,omitempty"`       // wait_ended: granted, timeout, cancelled, deadlock
	Edit        *Edit     `json:"edit,omitempty"`         // edit_checked
	Warned      *Warned   `json:"warned,omitempty"`       // edit_warned, edit_warn_cleared

	Workspace *WorkspaceNote `json:"workspace,omitempty"` // workspace_created, workspace_destroyed
}

// WorkspaceNote names a workspace in the log.
type WorkspaceNote struct {
	Name  string `json:"name"`
	Agent string `json:"agent,omitempty"`
	Path  string `json:"path,omitempty"`
}

// Reason says why a request was denied.
type Reason string

const (
	Conflict        Reason = "conflict"              // a live lease of another agent overlaps
	Timeout         Reason = "timeout"               // waited, still conflicting
	Deadlock        Reason = "deadlock"              // waiting would close a wait-for cycle; release or land what you hold
	NotHolder       Reason = "not_holder"            // the lease belongs to another agent
	NotActive       Reason = "not_active"            // the lease is released, expired, or frozen for landing
	RootGlob        Reason = "root_glob_needs_human" // a pattern with no literal prefix (review A6)
	OutOfLease      Reason = "out_of_lease"          // land_submit: the candidate touches files outside the lease it names
	TooManyPatterns Reason = "too_many_patterns"
)

// Denial is data: who holds what, for which goal, and until when.
type Denial struct {
	Reason   Reason    `json:"reason"`
	Agent    string    `json:"agent"`
	LeaseID  string    `json:"lease_id,omitempty"`
	Paths    []string  `json:"paths,omitempty"`
	Blockers []Blocker `json:"blockers,omitempty"`
}

// Blocker is a live lease standing in the way. FreeAt is its expiry; zero
// when it is frozen, since it frees when its landing resolves.
type Blocker struct {
	LeaseID string    `json:"lease_id"`
	Agent   string    `json:"agent"`
	Goal    string    `json:"goal"`
	Paths   []string  `json:"paths"`
	Status  Status    `json:"status"`
	FreeAt  time.Time `json:"free_at,omitzero"`
}

// WaitMode tells Decide what to do when a request conflicts.
type WaitMode int

const (
	NoWait       WaitMode = iota // a fresh request that will not wait: deny now
	StartWait                    // record a wait unless it closes a cycle
	KeepWaiting                  // a retry inside a wait: stay quiet unless chosen as a victim
	FinalAttempt                 // the wait's time ran out: one last try, then deny as a timeout
)

// EditWhy says how an edit-time check came out.
type EditWhy string

const (
	EditCovered EditWhy = "covered"  // allowed: a live active lease of this agent covers the path
	EditHot     EditWhy = "hot_file" // allowed: hot files are merged by rule and never leased
	EditNoLease EditWhy = "no_lease" // denied: nobody holds it, but this agent does not either
	EditHeld    EditWhy = "held"     // denied: another agent's live lease covers it
	EditFrozen  EditWhy = "frozen"   // denied: this agent's lease on it is frozen for landing
)

// Edit is one edit-time check: the record behind the benchmark's lease
// compliance (allowed edits / all edits) and the data for the model's message.
type Edit struct {
	Path     string    `json:"path"`
	Allowed  bool      `json:"allowed"`
	Why      EditWhy   `json:"why"`
	LeaseID  string    `json:"lease_id,omitempty"` // covered or frozen: that lease; denied: the agent's lease to extend, if any
	Blockers []Blocker `json:"blockers,omitempty"` // held: who has it
}

// WarnVia says which check saw the paths.
type WarnVia string

const (
	WarnCall   WarnVia = "call"   // any fleet call: the workspace against all the agent's live leases
	WarnSubmit WarnVia = "submit" // land_submit: the candidate against the lease it names, and refused
	WarnCommit WarnVia = "commit" // the post-commit hook: the same check as a call
)

// Warned is what the early warning found. FirstSeen is when each path was first
// seen out of lease, so the time from detection to a fix or rejection is in the log.
type Warned struct {
	Via       WarnVia              `json:"via"`
	Paths     []string             `json:"paths"`
	FirstSeen map[string]time.Time `json:"first_seen"`
}

// Command is a request to change state. Actor is who the log records.
type Command interface{ Actor() string }

type (
	Register struct{ Agent, TokenSHA256 string }
	Acquire  struct {
		Agent, Goal     string
		Paths, NewPaths []string
		Checks          []Check
		HumanApproved   bool // lets a root glob through; only the CLI sets it
		Wait            WaitMode
	}
	Extend struct {
		Agent, LeaseID  string
		Paths, NewPaths []string
		HumanApproved   bool
		Wait            WaitMode
	}
	Release struct{ Agent, LeaseID string }
	Freeze  struct{ Agent, LeaseID string } // the agent's land_submit: live, no TTL, until the landing resolves
	Settle  struct {                        // the landing resolved: Released or back to Active. The agent did not call, so nothing renews.
		LeaseID string
		To      Status
	}
	Touch     struct{ Agent string } // any authenticated call: renews the agent's live leases
	EndWait   struct{ Agent, Reason string }
	EditCheck struct{ Agent, Path string } // the edit hook: may this agent edit this repo-relative path now?
	WarnEdits struct {                     // what fleetd found outside the agent's leases; the git work happened before this
		Agent string
		Via   WarnVia
		Paths []string
	}
	Reap  struct{} // expire active leases past their TTL (audit; correctness never waits for it)
	Start struct{} // the daemon started

	RecordWorkspace struct { // the CLI made or removed a workspace; the agent may not be registered yet
		Note      WorkspaceNote
		Destroyed bool
	}
)

func (c Register) Actor() string  { return c.Agent }
func (c Acquire) Actor() string   { return c.Agent }
func (c Extend) Actor() string    { return c.Agent }
func (c Release) Actor() string   { return c.Agent }
func (c Freeze) Actor() string    { return c.Agent }
func (Settle) Actor() string      { return "fleetd" }
func (c Touch) Actor() string     { return c.Agent }
func (c EndWait) Actor() string   { return c.Agent }
func (c EditCheck) Actor() string { return c.Agent }
func (c WarnEdits) Actor() string { return c.Agent }
func (Reap) Actor() string        { return "fleetd" }
func (Start) Actor() string       { return "fleetd" }

func (RecordWorkspace) Actor() string { return "fleetd" }

var (
	ErrUnknownAgent   = errors.New("unknown agent")
	ErrAgentExists    = errors.New("agent already registered")
	ErrUnknownLease   = errors.New("unknown lease")
	ErrNoPaths        = errors.New("no paths left to lease")
	ErrAlreadyWaiting = errors.New("this agent already has a blocked lease request; wait for it to return, then try again")
)

// Decide returns the events a command produces against state at time now.
// Policy refusals are lease_denied events, not errors: errors are only for
// requests that make no sense (unknown agent or lease, bad pattern).
func (s *State) Decide(cmd Command, now time.Time) ([]Event, error) {
	if a := cmd.Actor(); a != "fleetd" {
		if _, ok := s.Agents[a]; !ok {
			if _, reg := cmd.(Register); !reg {
				return nil, fmt.Errorf("%w: %q", ErrUnknownAgent, a)
			}
		}
	}
	switch c := cmd.(type) {
	case Register:
		if _, ok := s.Agents[c.Agent]; ok {
			return nil, fmt.Errorf("%w: %q", ErrAgentExists, c.Agent)
		}
		return []Event{{Type: AgentRegistered, Agent: c.Agent, TokenSHA256: c.TokenSHA256}}, nil
	case Start:
		return []Event{{Type: DaemonStarted}}, nil
	case RecordWorkspace:
		typ := WorkspaceCreated
		if c.Destroyed {
			typ = WorkspaceDestroyed
		}
		return []Event{{Type: typ, Workspace: &c.Note}}, nil
	case Touch:
		return s.renewals(c.Agent, now), nil
	case Reap:
		var evs []Event
		for _, id := range sortedIDs(s.Leases) {
			if l := s.Leases[id]; l.Status == Active && !l.Live(now) {
				evs = append(evs, Event{Type: LeaseExpired, LeaseID: id})
			}
		}
		return evs, nil
	case EndWait:
		if _, ok := s.Waits[c.Agent]; !ok {
			return nil, nil
		}
		return []Event{{Type: WaitEnded, Agent: c.Agent, Reason: c.Reason}}, nil
	case Acquire:
		return s.acquire(c, now)
	case Extend:
		return s.extend(c, now)
	case Release:
		return s.transition(c.Agent, c.LeaseID, Released, now)
	case Freeze:
		return s.transition(c.Agent, c.LeaseID, Frozen, now)
	case Settle:
		return s.settle(c, now)
	case EditCheck:
		return append(s.renewals(c.Agent, now), Event{Type: EditChecked, Agent: c.Agent, Edit: s.checkEdit(c, now)}), nil
	case WarnEdits:
		return s.warnEdits(c, now), nil
	}
	return nil, fmt.Errorf("unknown command %T", cmd)
}

func (s *State) acquire(c Acquire, now time.Time) ([]Event, error) {
	l := Lease{ID: fmt.Sprintf("L%d", s.Epoch+1), Agent: c.Agent, Goal: c.Goal, Checks: nilIfEmpty(c.Checks)}
	return s.grow(c.Agent, l, LeaseGranted, c.Paths, c.NewPaths, c.HumanApproved, c.Wait, now)
}

func (s *State) extend(c Extend, now time.Time) ([]Event, error) {
	l, ok := s.Leases[c.LeaseID]
	if !ok {
		return nil, fmt.Errorf("%w: %s", ErrUnknownLease, c.LeaseID)
	}
	return s.grow(c.Agent, l, LeaseExtended, c.Paths, c.NewPaths, c.HumanApproved, c.Wait, now)
}

// grow adds patterns to a lease: a new one (acquire) or a held one
// (extend). Both pass the same caps and overlap rule, and both take a new
// fencing epoch.
func (s *State) grow(agent string, l Lease, typ EventType, paths, newPaths []string, human bool, wait WaitMode, now time.Time) ([]Event, error) {
	// One blocked request per agent: one set of wait-for edges. Only the
	// request that owns the wait (KeepWaiting, FinalAttempt) may end it, so a
	// parallel tool call is refused here instead of ending its sibling's wait.
	// Reads, edit checks, releases and land_submit never touch the wait.
	if _, ok := s.Waits[agent]; ok && (wait == StartWait || wait == NoWait) {
		return nil, ErrAlreadyWaiting
	}
	paths, newPaths, dropped, err := s.clean(paths, newPaths)
	if err != nil {
		return nil, err
	}
	evs := s.renewals(agent, now)
	add := append(append([]string(nil), paths...), newPaths...)
	merged := union(l.Paths, paths)
	mergedNew := nilIfEmpty(minus(union(l.NewPaths, newPaths), merged))
	d := Denial{Agent: agent, Paths: add}
	if typ == LeaseExtended {
		d.LeaseID = l.ID
	}
	switch {
	case typ == LeaseExtended && l.Agent != agent:
		d.Reason = NotHolder
	case typ == LeaseExtended && (l.Status != Active || !l.Live(now)):
		d.Reason = NotActive
	default:
		d.Reason = s.Policy.refuse(add, len(merged)+len(mergedNew), human)
	}
	if d.Reason != "" {
		return append(append(evs, s.endWait(agent, "denied")...), deny(d)), nil
	}
	d.Blockers, evs = s.conflicts(agent, add, now, evs)
	if len(d.Blockers) > 0 {
		return append(evs, s.blocked(agent, wait, add, d, now)...), nil
	}
	l.Paths, l.NewPaths, l.Status = merged, mergedNew, Active
	l.Epoch, l.ExpiresAt = s.Epoch+1, stamp(now.Add(s.Policy.TTL))
	evs = append(evs, s.endWait(agent, "granted")...)
	return append(evs, Event{Type: typ, Agent: agent, Lease: &l, Dropped: dropped}), nil
}

// checkEdit answers the edit hook from state alone. Holders are found with
// Covers, not Overlap: the question is about one concrete path, and the model
// is told who holds it, so a glob that merely might overlap must not be named.
func (s *State) checkEdit(c EditCheck, now time.Time) *Edit {
	e := &Edit{Path: c.Path}
	if s.Policy.IsHot(c.Path) {
		e.Allowed, e.Why = true, EditHot
		return e
	}
	var newest uint64
	for _, id := range sortedIDs(s.Leases) {
		l := s.Leases[id]
		switch {
		case !l.Live(now):
		case l.Agent != c.Agent:
			if l.Covers(c.Path) {
				e.Blockers = append(e.Blockers, blockerOf(l))
			}
		case l.Covers(c.Path) && l.Status == Active:
			e.Allowed, e.Why, e.LeaseID, e.Blockers = true, EditCovered, l.ID, nil
			return e
		case l.Covers(c.Path):
			e.Why, e.LeaseID = EditFrozen, l.ID
			newest = ^uint64(0) // nothing outranks the lease that names the path
		case l.Status == Active && l.Epoch > newest:
			e.LeaseID, newest = l.ID, l.Epoch
		}
	}
	switch {
	case e.Why == EditFrozen:
	case len(e.Blockers) > 0:
		e.Why = EditHeld
	default:
		e.Why = EditNoLease
	}
	return e
}

// warnEdits records changes only, so an agent that stays dirty across a hundred
// calls leaves one event. A refused submit is a fact each time and is always on
// record. Only the whole-workspace checks can say a path is fixed: a candidate's
// diff against one lease says nothing about the rest.
func (s *State) warnEdits(c WarnEdits, now time.Time) []Event {
	seen := s.Warned[c.Agent]
	first := map[string]time.Time{}
	var fresh []string
	for _, p := range c.Paths {
		if t, ok := seen[p]; ok {
			first[p] = t
		} else {
			first[p] = stamp(now)
			fresh = append(fresh, p)
		}
	}
	var evs []Event
	report := fresh
	if c.Via == WarnSubmit {
		report = c.Paths
	}
	if len(report) > 0 {
		evs = append(evs, Event{Type: EditWarned, Agent: c.Agent, Warned: &Warned{Via: c.Via, Paths: report, FirstSeen: first}})
	}
	if c.Via == WarnSubmit {
		return evs
	}
	var gone []string
	was := map[string]time.Time{}
	for p, t := range seen {
		if !slices.Contains(c.Paths, p) {
			gone = append(gone, p)
			was[p] = t
		}
	}
	if len(gone) > 0 {
		sort.Strings(gone)
		evs = append(evs, Event{Type: EditWarnCleared, Agent: c.Agent, Warned: &Warned{Via: c.Via, Paths: gone, FirstSeen: was}})
	}
	return evs
}

// settle ends a freeze. A lease that is not frozen has nothing to settle.
func (s *State) settle(c Settle, now time.Time) ([]Event, error) {
	l, ok := s.Leases[c.LeaseID]
	if !ok {
		return nil, fmt.Errorf("%w: %s", ErrUnknownLease, c.LeaseID)
	}
	if l.Status != Frozen {
		return nil, nil
	}
	if c.To == Active {
		return []Event{{Type: LeaseUnfrozen, Agent: l.Agent, LeaseID: l.ID, ExpiresAt: stamp(now.Add(s.Policy.TTL))}}, nil
	}
	return []Event{{Type: LeaseReleased, Agent: l.Agent, LeaseID: l.ID}}, nil
}

// transition handles release and freeze: holder only, by the table.
func (s *State) transition(agent, id string, to Status, now time.Time) ([]Event, error) {
	l, ok := s.Leases[id]
	if !ok {
		return nil, fmt.Errorf("%w: %s", ErrUnknownLease, id)
	}
	evs := s.renewals(agent, now)
	d := Denial{Agent: agent, LeaseID: id, Paths: l.Patterns()}
	switch {
	case l.Agent != agent:
		d.Reason = NotHolder
	case !canMove(l.Status, to), to == Frozen && !l.Live(now): // never freeze a lease that already lapsed
		d.Reason = NotActive
	case l.Status == Frozen: // its landing owns it now: no "release, then land" (review A3)
		d.Reason = NotActive
	}
	if d.Reason != "" {
		return append(evs, deny(d)), nil
	}
	switch to {
	case Released:
		return append(evs, Event{Type: LeaseReleased, Agent: agent, LeaseID: id}), nil
	case Frozen:
		return append(evs, Event{Type: LeaseFrozen, Agent: agent, LeaseID: id}), nil
	case Active, Expired:
	}
	return nil, fmt.Errorf("no command moves a lease to %s", to)
}

// blocked decides what a conflicting request turns into: a denial, a new
// wait, or nothing (a retry that is still waiting).
func (s *State) blocked(agent string, mode WaitMode, want []string, d Denial, now time.Time) []Event {
	w, waiting := s.Waits[agent]
	if waiting && w.Victim {
		d.Reason = Deadlock
		return append(s.endWait(agent, "deadlock"), deny(d))
	}
	switch mode {
	case NoWait, FinalAttempt:
		d.Reason = Conflict
		if waiting {
			d.Reason = Timeout
		}
		return append(s.endWait(agent, "timeout"), deny(d))
	case KeepWaiting, StartWait:
		if waiting {
			return nil // still blocked; the wait is already on record
		}
	}
	// Adding agent's edges can close cycles, and every such cycle runs
	// through agent. Break each by its youngest member (highest epoch held),
	// as review A5 proposes, until none is left or agent itself is chosen.
	var victims []string
	for {
		cycle := s.cycle(agent, want, victims, now)
		if cycle == nil {
			break
		}
		v := s.youngest(cycle, now)
		if v == agent {
			d.Reason = Deadlock
			return []Event{deny(d)}
		}
		victims = append(victims, v)
	}
	evs := make([]Event, 0, len(victims)+1)
	for _, v := range victims {
		evs = append(evs, Event{Type: DeadlockVictim, Agent: v})
	}
	return append(evs, Event{Type: WaitStarted, Agent: agent, Patterns: want})
}

// cycle returns a wait-for cycle through agent if it waited for want, or nil.
// An edge runs from a waiter to each holder of a live lease overlapping what
// it wants. Victims' edges no longer count: they are about to be denied.
func (s *State) cycle(agent string, want []string, victims []string, now time.Time) []string {
	seen := map[string]bool{}
	var walk func(n string, path []string) []string
	walk = func(n string, path []string) []string {
		if n == agent {
			return path
		}
		w, ok := s.Waits[n]
		if seen[n] || !ok || w.Victim || slices.Contains(victims, n) {
			return nil
		}
		seen[n] = true
		for _, b := range s.blockersOf(n, w.Patterns, now) {
			if c := walk(b.Agent, append(slices.Clone(path), n)); c != nil {
				return c
			}
		}
		return nil
	}
	for _, b := range s.blockersOf(agent, want, now) {
		if c := walk(b.Agent, []string{agent}); c != nil {
			return c
		}
	}
	return nil
}

// youngest is the cycle member holding the highest-epoch live lease.
func (s *State) youngest(cycle []string, now time.Time) string {
	best, bestEpoch := "", uint64(0)
	for _, a := range cycle {
		for _, l := range s.Leases {
			if l.Agent == a && l.Live(now) && l.Epoch > bestEpoch { // epochs are unique, so no ties
				best, bestEpoch = a, l.Epoch
			}
		}
	}
	return best
}

// Blockers lists the live leases of other agents that a waiting agent is
// blocked on (for the board and the engine's wake-up timer).
func (s *State) Blockers(agent string, now time.Time) []Blocker {
	w, ok := s.Waits[agent]
	if !ok {
		return nil
	}
	return s.blockersOf(agent, w.Patterns, now)
}

func (s *State) blockersOf(agent string, want []string, now time.Time) []Blocker {
	var out []Blocker
	for _, id := range sortedIDs(s.Leases) {
		l := s.Leases[id]
		if l.Agent == agent || !l.Live(now) || !anyOverlap(l.Patterns(), want) {
			continue
		}
		out = append(out, blockerOf(l))
	}
	return out
}

func blockerOf(l Lease) Blocker {
	b := Blocker{LeaseID: l.ID, Agent: l.Agent, Goal: l.Goal, Paths: l.Patterns(), Status: l.Status}
	if l.Status == Active {
		b.FreeAt = l.ExpiresAt
	}
	return b
}

// conflicts returns the live blockers and appends lease_expired to evs for
// active leases of others that overlap but have lapsed. Expiring them in the
// same batch as the grant makes the lapse permanent: a clock that steps back
// can never revive them over the new holder.
func (s *State) conflicts(agent string, want []string, now time.Time, evs []Event) ([]Blocker, []Event) {
	for _, id := range sortedIDs(s.Leases) {
		l := s.Leases[id]
		if l.Agent != agent && l.Status == Active && !l.Live(now) && anyOverlap(l.Patterns(), want) {
			evs = append(evs, Event{Type: LeaseExpired, LeaseID: id})
		}
	}
	return s.blockersOf(agent, want, now), evs
}

// renewals pushes the agent's live active leases to now+TTL, but only when
// that moves them by at least RenewStep, so not every call writes an event.
// A lapsed lease is never renewed: someone may hold its paths by now.
func (s *State) renewals(agent string, now time.Time) []Event {
	exp := stamp(now.Add(s.Policy.TTL))
	var ids []string
	for _, id := range sortedIDs(s.Leases) {
		l := s.Leases[id]
		if l.Agent == agent && l.Status == Active && l.Live(now) && exp.Sub(l.ExpiresAt) >= s.Policy.RenewStep {
			ids = append(ids, id)
		}
	}
	if len(ids) == 0 {
		return nil
	}
	return []Event{{Type: LeaseRenewed, Agent: agent, LeaseIDs: ids, ExpiresAt: exp}}
}

func (s *State) endWait(agent, reason string) []Event {
	if _, ok := s.Waits[agent]; !ok {
		return nil
	}
	return []Event{{Type: WaitEnded, Agent: agent, Reason: reason}}
}

// clean normalises requested patterns and drops hot files.
func (s *State) clean(paths, newPaths []string) (p, np, dropped []string, err error) {
	split := func(in []string) ([]string, error) {
		var out []string
		for _, raw := range in {
			c, err := normalize(raw)
			if err != nil {
				return nil, err
			}
			if s.Policy.IsHot(c) {
				dropped = union(dropped, []string{c})
				continue
			}
			out = union(out, []string{c})
		}
		return out, nil
	}
	if p, err = split(paths); err != nil {
		return nil, nil, nil, err
	}
	if np, err = split(newPaths); err != nil {
		return nil, nil, nil, err
	}
	np = minus(np, p) // listed as existing wins; counted once against the cap
	if len(p)+len(np) == 0 {
		return nil, nil, nil, fmt.Errorf("%w (hot files dropped: %v)", ErrNoPaths, dropped)
	}
	return p, np, dropped, nil
}

// refuse applies the caps from review A6.
func (p Policy) refuse(pats []string, total int, human bool) Reason {
	if total > p.MaxPatterns {
		return TooManyPatterns
	}
	for _, pat := range pats {
		if literal(pat) == "" && !human {
			return RootGlob
		}
	}
	return ""
}

func deny(d Denial) Event { return Event{Type: LeaseDenied, Agent: d.Agent, Denial: &d} }

func anyOverlap(a, b []string) bool {
	for _, p := range a {
		for _, q := range b {
			if Overlap(p, q) {
				return true
			}
		}
	}
	return false
}

func union(a, b []string) []string {
	out := append([]string(nil), a...)
	for _, x := range b {
		if !slices.Contains(out, x) {
			out = append(out, x)
		}
	}
	return out
}

func minus(a, b []string) []string {
	var out []string
	for _, x := range a {
		if !slices.Contains(b, x) {
			out = append(out, x)
		}
	}
	return out
}

func nilIfEmpty[T any](s []T) []T {
	if len(s) == 0 {
		return nil
	}
	return s
}

func sortedIDs(m map[string]Lease) []string {
	ids := make([]string, 0, len(m))
	for id := range m {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	return ids
}

// stamp normalises a time to what survives a JSON round trip (UTC, ms, no
// monotonic reading), so a replayed state is deeply equal to the live one.
func stamp(t time.Time) time.Time { return t.UTC().Truncate(time.Millisecond) }
