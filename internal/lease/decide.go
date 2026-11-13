package lease

import (
	"cmp"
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
	// An agent was told its work and another's do not merge (the overlap warning).
	OverlapWarned EventType = "overlap_warned"
	// A workspace came or went. Nothing in the state depends on them: the log is
	// the one ordered record, and the benchmark reads workspaces from it.
	WorkspaceCreated   EventType = "workspace_created"
	WorkspaceDestroyed EventType = "workspace_destroyed"
	// A human pushed trunk to a branch of their remote (`fleet export`). The record is the point.
	Exported EventType = "exported"
	// A human accepted tests trunk's baseline carried as required (`fleet baseline accept`):
	// the baseline file is the state, this is the record.
	BaselineAccepted EventType = "baseline_accepted"
	// The human's controls (review E4): a token revoked, a lease taken back.
	AgentRevoked EventType = "agent_revoked"
	LeaseEvicted EventType = "lease_evicted"
)

// Event is one fact. Type says which fields are set; the rest stay empty.
type Event struct {
	Type        EventType    `json:"-"`
	Agent       string       `json:"agent,omitempty"`
	At          time.Time    `json:"at,omitzero"`            // agent_revoked; wait_started: when the ticket was taken
	TokenSHA256 string       `json:"token_sha256,omitempty"` // agent_registered: the token itself is never stored
	Lease       *Lease       `json:"lease,omitempty"`        // granted, extended: the full lease after the change
	Dropped     []string     `json:"dropped,omitempty"`      // granted, extended: hot files left to union-merge
	LeaseID     string       `json:"lease_id,omitempty"`     // released, frozen, unfrozen, expired
	LeaseIDs    []string     `json:"lease_ids,omitempty"`    // renewed
	ExpiresAt   time.Time    `json:"expires_at,omitzero"`    // renewed, unfrozen; wait_started: when the ticket lapses; agent_registered: when the token does
	Ticket      uint64       `json:"ticket,omitempty"`       // wait_started: the request's place; granted, extended: served from it; renewed: renewed too
	Denial      *Denial      `json:"denial,omitempty"`       // denied
	Patterns    []string     `json:"patterns,omitempty"`     // wait_started
	Reason      string       `json:"reason,omitempty"`       // wait_ended: granted, expired, dropped, deadlock, not_active, too_many_patterns
	Edit        *Edit        `json:"edit,omitempty"`         // edit_checked
	Warned      *Warned      `json:"warned,omitempty"`       // edit_warned, edit_warn_cleared
	Overlap     *OverlapNote `json:"overlap,omitempty"`      // overlap_warned
	Evicted     *Eviction    `json:"evicted,omitempty"`      // lease_evicted

	Workspace *WorkspaceNote `json:"workspace,omitempty"` // workspace_created, workspace_destroyed

	SHA    string `json:"sha,omitempty"`    // exported: the trunk commit pushed
	Branch string `json:"branch,omitempty"` // exported: the remote branch it went to
	Remote string `json:"remote,omitempty"` // exported: the remote

	Tests []string `json:"tests,omitempty"` // baseline_accepted: the tests no longer required (SHA: the trunk, Reason: why)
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
	EvictedReason   Reason = "evicted" // the human took the lease back: Denial.Evicted says who and why
	// A ticket's life: queued until granted, or it ends another way.
	Queued  Reason = "queued"  // not granted yet; the ticket keeps the request's place
	Granted Reason = "granted" // a ticket's end: served as a lease
	Lapsed  Reason = "expired" // a ticket's end: a lease TTL passed with no grant
	Dropped Reason = "dropped" // a ticket's end: its agent gave up its place
)

// Denial is data: who holds what, for which goal, and until when.
type Denial struct {
	Reason   Reason    `json:"reason"`
	Agent    string    `json:"agent"`
	LeaseID  string    `json:"lease_id,omitempty"`
	Paths    []string  `json:"paths,omitempty"`
	Blockers []Blocker `json:"blockers,omitempty"`
	Ahead    []Ticket  `json:"ahead,omitempty"`    // older tickets of others on these paths, oldest first
	Position int       `json:"position,omitempty"` // the request's place for these paths: len(Ahead)+1
	Ticket   uint64    `json:"ticket,omitempty"`   // queued: the ticket to wait on
	Evicted  *Eviction `json:"evicted,omitempty"`  // evicted: by whom, why, when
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
	Shared  bool      `json:"shared,omitempty"`
}

// WaitMode tells Decide what to do when a request conflicts.
type WaitMode int

const (
	NoWait    WaitMode = iota // deny now, naming the holders and the tickets ahead
	StartWait                 // take a ticket, unless that closes a wait-for cycle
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

// OverlapNote is one overlap warning as told to an agent: its work and Other's ("trunk" for
// a landing fleet cannot name) do not merge in Files. Print is what makes it news.
type OverlapNote struct {
	Other  string   `json:"other"`
	Files  []string `json:"files"`
	Job    string   `json:"job,omitempty"` // the other side's job, in the lane or landed
	Landed bool     `json:"landed,omitempty"`
	Via    string   `json:"via"` // call or hook: which reply carried it
	Print  string   `json:"print"`
	Key    string   `json:"key,omitempty"` // what makes two tellings the same overlap; Other in logs before it
}

// TellKey is the told state's key: Key, or Other for events written before it.
func (n OverlapNote) TellKey() string { return cmp.Or(n.Key, n.Other) }

// Command is a request to change state. Actor is who the log records.
type Command interface{ Actor() string }

type (
	Register struct {
		Agent, TokenSHA256 string
		TTL                time.Duration // the token expires this long after registration; 0: never
	}
	Acquire struct {
		Agent, Goal     string
		Paths, NewPaths []string
		Checks          []Check
		HumanApproved   bool // lets a root glob through; only the CLI sets it
		Wait            WaitMode
		Shared          bool // may overlap other shared leases; false (and every old command): exclusive
	}
	Extend struct {
		Agent, LeaseID  string
		Paths, NewPaths []string
		HumanApproved   bool
		Wait            WaitMode
		Shared          bool // false makes a shared lease exclusive (all of it); true never weakens an exclusive one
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
	WarnOverlap struct { // tell Agent of an overlap unless it was told this one (same Print) before
		Agent string
		OverlapNote
	}
	Reap  struct{} // expire active leases past their TTL and drop lapsed tickets (audit; correctness never waits for it)
	Serve struct{} // grant the tickets whose turn it is: run after anything that frees paths
	Start struct{} // the daemon started

	RecordWorkspace struct { // the CLI made or removed a workspace; the agent may not be registered yet
		Note      WorkspaceNote
		Destroyed bool
	}
	RecordExport struct{ SHA, Branch, Remote string } // the human exported trunk
	Revoke       struct{ Agent string }               // the human: this agent's token stops working now
	Evict        struct{ LeaseID, Reason string }     // the human: take back an active lease
)

// RecordBaselineAccept: the human accepts that Tests no longer pass on trunk SHA.
type RecordBaselineAccept struct {
	SHA, Reason string
	Tests       []string
}

func (c Register) Actor() string    { return c.Agent }
func (c Acquire) Actor() string     { return c.Agent }
func (c Extend) Actor() string      { return c.Agent }
func (c Release) Actor() string     { return c.Agent }
func (c Freeze) Actor() string      { return c.Agent }
func (Settle) Actor() string        { return "fleetd" }
func (c Touch) Actor() string       { return c.Agent }
func (c EndWait) Actor() string     { return c.Agent }
func (c EditCheck) Actor() string   { return c.Agent }
func (c WarnEdits) Actor() string   { return c.Agent }
func (c WarnOverlap) Actor() string { return c.Agent }
func (Reap) Actor() string          { return "fleetd" }
func (Serve) Actor() string         { return "fleetd" }
func (Start) Actor() string         { return "fleetd" }

func (RecordWorkspace) Actor() string { return "fleetd" }
func (RecordExport) Actor() string    { return "human" }
func (Revoke) Actor() string          { return "human" }
func (Evict) Actor() string           { return "human" }

func (RecordBaselineAccept) Actor() string { return "human" }

var (
	ErrUnknownAgent   = errors.New("unknown agent")
	ErrAgentExists    = errors.New("agent already registered")
	ErrUnknownLease   = errors.New("unknown lease")
	ErrNoPaths        = errors.New("no paths left to lease")
	ErrAlreadyWaiting = errors.New("this agent already holds a ticket; wait on it or drop it before queueing again")
	ErrTokenEnded     = errors.New("this agent's token was revoked or has expired")
	ErrNotEvictable   = errors.New("only an active lease can be evicted")
)

// Decide returns the events a command produces against state at time now.
// Policy refusals are lease_denied events, not errors: errors are only for
// requests that make no sense (unknown agent or lease, bad pattern).
func (s *State) Decide(cmd Command, now time.Time) ([]Event, error) {
	if a := cmd.Actor(); a != "fleetd" && a != "human" {
		if _, ok := s.Agents[a]; !ok {
			if _, reg := cmd.(Register); !reg {
				return nil, fmt.Errorf("%w: %q", ErrUnknownAgent, a)
			}
		}
		if why := s.Tokens[a].Ended(now); why != TokenValid {
			return nil, fmt.Errorf("%w: %q: %s", ErrTokenEnded, a, why)
		}
	}
	switch c := cmd.(type) {
	case Register:
		if _, ok := s.Agents[c.Agent]; ok {
			return nil, fmt.Errorf("%w: %q", ErrAgentExists, c.Agent)
		}
		ev := Event{Type: AgentRegistered, Agent: c.Agent, TokenSHA256: c.TokenSHA256}
		if c.TTL > 0 {
			ev.ExpiresAt = stamp(now.Add(c.TTL))
		}
		return []Event{ev}, nil
	case Revoke: // its leases run out by TTL (a frozen one is freed when its job is rejected) and its queued jobs stay: their commits are fleetd's already
		if _, ok := s.Agents[c.Agent]; !ok {
			return nil, fmt.Errorf("%w: %q", ErrUnknownAgent, c.Agent)
		}
		if !s.Tokens[c.Agent].Revoked.IsZero() {
			return nil, nil
		}
		evs := []Event{{Type: AgentRevoked, Agent: c.Agent, At: stamp(now)}}
		if _, waiting := s.Waits[c.Agent]; waiting { // a place it can never use must not hold up the paths
			evs = append(evs, Event{Type: WaitEnded, Agent: c.Agent, Reason: string(Dropped)})
		}
		return evs, nil
	case Evict:
		l, ok := s.Leases[c.LeaseID]
		switch {
		case !ok:
			return nil, fmt.Errorf("%w: %s", ErrUnknownLease, c.LeaseID)
		case l.Status != Active: // a frozen lease's job is past the fence: reject the job instead
			return nil, fmt.Errorf("%w: %s is %s", ErrNotEvictable, l.ID, l.Status)
		}
		return []Event{{Type: LeaseEvicted, Agent: l.Agent, LeaseID: l.ID, Evicted: &Eviction{By: "human", Reason: c.Reason, At: stamp(now)}}}, nil
	case Start:
		return []Event{{Type: DaemonStarted}}, nil
	case RecordWorkspace:
		typ := WorkspaceCreated
		if c.Destroyed {
			typ = WorkspaceDestroyed
		}
		return []Event{{Type: typ, Workspace: &c.Note}}, nil
	case RecordExport:
		return []Event{{Type: Exported, SHA: c.SHA, Branch: c.Branch, Remote: c.Remote}}, nil
	case RecordBaselineAccept:
		return []Event{{Type: BaselineAccepted, SHA: c.SHA, Reason: c.Reason, Tests: c.Tests}}, nil
	case Touch:
		return s.renewals(c.Agent, now), nil
	case Reap:
		var evs []Event
		for _, l := range s.openWhere("", func(l Lease) bool { return l.Status == Active && !l.Live(now) }) {
			evs = append(evs, Event{Type: LeaseExpired, LeaseID: l.ID})
		}
		for _, t := range s.tickets(func(Wait) bool { return true }) {
			if !s.Waits[t.Agent].Live(now) || s.Tokens[t.Agent].Ended(now) != TokenValid { // an expired agent cannot use its place
				evs = append(evs, Event{Type: WaitEnded, Agent: t.Agent, Reason: string(Lapsed)})
			}
		}
		return evs, nil
	case Serve:
		return s.serve(now), nil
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
	case WarnOverlap:
		if s.Overlaps[c.Agent][c.TellKey()] == c.Print {
			return nil, nil
		}
		return []Event{{Type: OverlapWarned, Agent: c.Agent, Overlap: &c.OverlapNote}}, nil
	}
	return nil, fmt.Errorf("unknown command %T", cmd)
}

func (s *State) acquire(c Acquire, now time.Time) ([]Event, error) {
	l := Lease{ID: fmt.Sprintf("L%d", s.Epoch+1), Agent: c.Agent, Goal: c.Goal, Checks: nilIfEmpty(c.Checks), Shared: c.Shared}
	return s.grow(c.Agent, l, LeaseGranted, c.Paths, c.NewPaths, c.HumanApproved, c.Wait, now)
}

func (s *State) extend(c Extend, now time.Time) ([]Event, error) {
	l, ok := s.Leases[c.LeaseID]
	if !ok {
		return nil, fmt.Errorf("%w: %s", ErrUnknownLease, c.LeaseID)
	}
	upgrade := l.Shared && !c.Shared && l.Agent == c.Agent // another agent's extend is denied not_holder, naming only its own paths
	l.Shared = l.Shared && c.Shared
	if upgrade { // becoming exclusive: every path it holds must be free of others, not only the new ones
		c.Paths = union(l.Paths, c.Paths)
		c.NewPaths = union(l.NewPaths, c.NewPaths)
	}
	return s.grow(c.Agent, l, LeaseExtended, c.Paths, c.NewPaths, c.HumanApproved, c.Wait, now)
}

// grow adds patterns to a lease: a new one (acquire) or a held one
// (extend). Both pass the same caps and overlap rule, and both take a new
// fencing epoch. A request that cannot be granted now is denied, or queued
// with a ticket if its caller asked to wait. It never touches the agent's own
// ticket: an agent in the queue for one file may still take free ones.
func (s *State) grow(agent string, l Lease, typ EventType, paths, newPaths []string, human bool, wait WaitMode, now time.Time) ([]Event, error) {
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
	case typ == LeaseExtended && l.Status == Evicted:
		d.Reason, d.Evicted = EvictedReason, l.Evicted
	case typ == LeaseExtended && (l.Status != Active || !l.Live(now)):
		d.Reason = NotActive
	default:
		d.Reason = s.Policy.refuse(add, len(merged)+len(mergedNew), human)
	}
	if d.Reason != "" {
		return append(evs, deny(d)), nil
	}
	// Extending a lease over what the agent already holds in another active lease of its
	// own is a merge: those paths are behind nobody's ticket. When nothing else it asks
	// for is contested it is granted now. Before, it queued behind tickets that were
	// waiting on the agent itself and was refused as a deadlock: an agent with two leases
	// could not land a commit across both. Safe because another agent's live lease overlaps
	// a path this agent holds only when both leases are shared: so the own lease is used
	// only when it is at least as strong as the result (an exclusive one for an exclusive
	// result), and the grant then blocks nobody the own lease did not; a ticket on that
	// path waits on the same agent as before.
	var own []Lease
	want := add
	if typ == LeaseExtended {
		own = s.overlapping(add, func(o Lease) bool {
			return o.Agent == agent && o.ID != l.ID && o.Status == Active && o.Live(now) && (l.Shared || !o.Shared)
		})
		rest := slices.DeleteFunc(slices.Clone(add), func(p string) bool {
			return slices.ContainsFunc(own, func(o Lease) bool { return within(o.Patterns(), p) })
		})
		if len(rest) < len(add) && len(s.blockersOf(agent, rest, l.Shared, now)) == 0 && len(s.ahead(agent, rest, l.Shared, 0, now)) == 0 {
			want = rest
		}
	}
	d.Blockers, evs = s.conflicts(agent, want, l.Shared, now, evs)
	d.Ahead = s.ahead(agent, want, l.Shared, 0, now) // a new request is behind every live ticket it would block or be blocked by
	if len(d.Blockers) > 0 || len(d.Ahead) > 0 {
		d.Position = len(d.Ahead) + 1
		if wait == NoWait {
			d.Reason = Conflict
			return append(evs, deny(d)), nil
		}
		if w, ok := s.Waits[agent]; ok && w.Live(now) {
			return nil, ErrAlreadyWaiting // one ticket per agent: one set of wait-for edges
		} else if ok { // its lapsed ticket ends on record before the new one replaces it
			evs = append(evs, Event{Type: WaitEnded, Agent: agent, Reason: string(Lapsed)})
		}
		req := Lease{Agent: agent, Goal: l.Goal, Paths: paths, NewPaths: nilIfEmpty(newPaths), Checks: l.Checks, Shared: l.Shared}
		if typ == LeaseExtended {
			req.ID = l.ID
		}
		return append(evs, s.enqueue(req, dropped, d, now)...), nil
	}
	l.Paths, l.NewPaths, l.Status = merged, mergedNew, Active
	// The grant changes the claim of the agent's own ticket on this lease, so its edges:
	// a cycle closed here is denied (no other edge into the agent changes: a ticket the
	// new paths would block is ahead of this request, which then waits).
	if w, ok := s.Waits[agent]; ok && typ == LeaseExtended && w.Live(now) && !w.Victim && w.Request != nil && w.Request.ID == l.ID {
		if want, shared := claimOn(w, l, true); s.cycle(agent, want, shared, nil, now) != nil {
			d.Reason = Deadlock
			return append(evs, deny(d)), nil
		}
	}
	l.Epoch, l.ExpiresAt = s.Epoch+1, stamp(now.Add(s.Policy.TTL))
	for _, o := range own { // a lease of the agent's whose every path this one now holds, as strongly, is absorbed: released first, so the batch ends on the grant
		if o.Shared == l.Shared && !slices.ContainsFunc(o.Patterns(), func(p string) bool { return !within(l.Patterns(), p) }) {
			evs = append(evs, Event{Type: LeaseReleased, Agent: agent, LeaseID: o.ID})
		}
	}
	return append(evs, Event{Type: typ, Agent: agent, Lease: &l, Dropped: dropped}), nil
}

// within reports whether pattern p is one of pats or inside one of them. Two globs are
// only compared for equality: matching one glob against another proves nothing.
func within(pats []string, p string) bool {
	return slices.ContainsFunc(pats, func(q string) bool { return q == p || ((!isGlob(p) || !isGlob(q)) && Covers(q, p)) })
}

// checkEdit answers the edit hook from state alone. Holders are found with
// Covers, not Overlap: the question is about one concrete path, and the model
// is told who holds it, so a glob that merely might overlap must not be named.
// A path can have several holders now: it is "held" only if one of them is
// exclusive; shared holders alone leave it no_lease (a shared acquire is granted).
func (s *State) checkEdit(c EditCheck, now time.Time) *Edit {
	e := &Edit{Path: c.Path}
	if s.Policy.IsHot(c.Path) {
		e.Allowed, e.Why = true, EditHot
		return e
	}
	var newest uint64
	for _, l := range s.LiveLeases(now) {
		switch {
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
	case slices.ContainsFunc(e.Blockers, func(b Blocker) bool { return !b.Shared }):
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
	// A lease goes back to its agent only if the agent can still call: one whose token
	// ended could neither use nor release it, and would hold the paths a full TTL.
	if c.To == Active && s.Tokens[l.Agent].Ended(now) == TokenValid {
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
	case l.Status == Evicted:
		d.Reason, d.Evicted = EvictedReason, l.Evicted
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
	case Active, Expired, Evicted:
	}
	return nil, fmt.Errorf("no command moves a lease to %s", to)
}

// enqueue gives a blocked request a ticket. Taking a place adds the requester's
// wait-for edges, which can close cycles, every one through the requester. Break
// each by its youngest member (highest epoch held), as review A5 proposes: a victim
// loses its ticket in this batch; if the requester is chosen, it is denied.
func (s *State) enqueue(req Lease, dropped []string, d Denial, now time.Time) []Event {
	agent, want := req.Agent, req.Patterns()
	var victims []string
	for {
		cycle := s.cycle(agent, want, req.Shared, victims, now)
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
	var evs []Event
	for _, v := range victims {
		evs = append(evs, Event{Type: DeadlockVictim, Agent: v}, Event{Type: WaitEnded, Agent: v, Reason: string(Deadlock)})
	}
	until := stamp(now.Add(s.Policy.TTL)) // a place is held for one lease TTL
	return append(evs, Event{Type: WaitStarted, Agent: agent, Patterns: want, Lease: &req, Dropped: dropped, Ticket: s.Tickets + 1, ExpiresAt: until, At: stamp(now)})
}

// serve grants the live tickets whose turn it is, oldest first: each one that no
// live lease of another agent overlaps, and no older ticket still waiting either.
// The engine runs it after anything that frees paths, in its own batch, so a grant
// lands whether or not the ticket's agent is on a call. A lease granted from a
// ticket lives for a short grace (two renew steps) until its agent's next call
// renews it to a full TTL: a waiter that went away holds the paths for minutes.
func (s *State) serve(now time.Time) []Event {
	type held struct {
		pats   []string
		shared bool
	}
	var before []held // tickets left waiting, and leases granted, earlier in this pass
	var evs []Event
	epoch, expired := s.Epoch, map[string]bool{}
	for _, t := range s.tickets(func(w Wait) bool { return w.Live(now) && w.Request != nil }) {
		if s.Tokens[t.Agent].Ended(now) != TokenValid {
			continue // a ticket of an agent whose token ended is never served; the reaper ends it
		}
		w := s.Waits[t.Agent]
		l, typ := *w.Request, LeaseGranted
		want, shared := s.claim(w)
		l.Shared = shared
		cur, isExtend := s.Leases[l.ID]
		if isExtend { // an extend: grow the lease as it is now, in its mode (never weakened)
			typ, l.Goal, l.Checks = LeaseExtended, cur.Goal, cur.Checks
			l.Paths = union(cur.Paths, l.Paths)
			l.NewPaths = nilIfEmpty(minus(union(cur.NewPaths, l.NewPaths), l.Paths))
			var end Reason
			switch {
			case cur.Agent != t.Agent || cur.Status != Active || !cur.Live(now):
				end = NotActive
			case len(l.Paths)+len(l.NewPaths) > s.Policy.MaxPatterns:
				end = TooManyPatterns
			}
			if end != "" { // decided before the paths: a ticket that can never be granted stands ahead of nobody
				evs = append(evs, Event{Type: WaitEnded, Agent: t.Agent, Reason: string(end)})
				continue
			}
		}
		if slices.ContainsFunc(before, func(h held) bool { return blocks(l.Shared, h.shared) && anyOverlap(h.pats, want) }) || len(s.blockersOf(t.Agent, want, l.Shared, now)) > 0 {
			before = append(before, held{want, l.Shared})
			continue
		}
		exp := stamp(now.Add(min(s.Policy.TTL, 2*s.Policy.RenewStep)))
		if l.ID == "" {
			l.ID = fmt.Sprintf("L%d", epoch+1)
		} else if cur.ExpiresAt.After(exp) {
			exp = cur.ExpiresAt
		}
		for _, x := range s.overlapping(want, func(x Lease) bool { return x.Agent != t.Agent && x.Status == Active && !x.Live(now) }) {
			if !expired[x.ID] {
				expired[x.ID] = true
				evs = append(evs, Event{Type: LeaseExpired, LeaseID: x.ID})
			}
		}
		epoch++
		l.Agent, l.Status, l.Epoch, l.ExpiresAt = t.Agent, Active, epoch, exp
		evs = append(evs, Event{Type: WaitEnded, Agent: t.Agent, Reason: string(Granted)},
			Event{Type: typ, Agent: t.Agent, Lease: &l, Dropped: w.Dropped, Ticket: t.Ticket})
		before = append(before, held{l.Patterns(), l.Shared})
	}
	return evs
}

// tickets lists the tickets keep accepts, oldest first.
func (s *State) tickets(keep func(Wait) bool) []Ticket {
	var out []Ticket
	for a, w := range s.Waits {
		if keep(w) {
			out = append(out, Ticket{Agent: a, Ticket: w.Ticket, Paths: w.Patterns})
		}
	}
	slices.SortFunc(out, func(x, y Ticket) int { return cmp.Compare(x.Ticket, y.Ticket) })
	return out
}

// TicketStatus is where a ticket stands now: granted (the lease as it is now),
// ended (a denial naming why), or queued (a denial with its place, the holders and
// the tickets ahead). An unknown ticket is neither.
func (s *State) TicketStatus(ticket uint64, now time.Time) (*Lease, *Denial) {
	for a, w := range s.Waits {
		if w.Ticket != ticket {
			continue
		}
		d := &Denial{Reason: Queued, Agent: a, Paths: w.Patterns, Ticket: ticket}
		if w.Request != nil {
			d.LeaseID = w.Request.ID
		}
		if w.Live(now) {
			want, shared := s.claim(w)
			d.Blockers, d.Ahead = s.blockersOf(a, want, shared, now), s.ahead(a, want, shared, ticket, now)
			d.Position = len(d.Ahead) + 1
		} else {
			d.Reason = Lapsed
		}
		return nil, d
	}
	end, ok := s.Ended[ticket]
	switch {
	case !ok:
		return nil, nil
	case end.LeaseID != "":
		l := s.Leases[end.LeaseID]
		if !l.Live(now) { // the grant ended since: say so, never "held" (review 0.1.0 F5)
			return nil, &Denial{Reason: NotActive, Agent: end.Agent, LeaseID: l.ID, Paths: l.Patterns(), Ticket: ticket}
		}
		return &l, nil
	}
	return nil, &Denial{Reason: end.Reason, Agent: end.Agent, Ticket: ticket}
}

// Frees says whether an event can let a ticket be served: a lease stopped being
// live, or a ticket ahead left the queue.
func Frees(ev Event) bool {
	return ev.Type == LeaseReleased || ev.Type == LeaseExpired || ev.Type == LeaseEvicted || (ev.Type == WaitEnded && ev.Reason != string(Granted))
}

// cycle returns a wait-for cycle through agent if it waited for want, or nil.
// An edge runs from a waiter to each holder of a live lease that blocks what it
// wants, and to each agent with an older live ticket that blocks it (served first):
// "blocks" is the one rule, overlap with either side exclusive, so shared requests
// on shared leases have no edges and can never deadlock. Ticket edges only point to
// older tickets, so tickets alone never close a cycle. Victims' edges no longer
// count: they are about to be denied.
func (s *State) cycle(agent string, want []string, shared bool, victims []string, now time.Time) []string {
	seen := map[string]bool{}
	var walk func(n string, path []string) []string
	walk = func(n string, path []string) []string {
		if n == agent {
			return path
		}
		w, ok := s.Waits[n]
		if seen[n] || !ok || !w.Live(now) || w.Victim || slices.Contains(victims, n) {
			return nil
		}
		seen[n] = true
		want, shared := s.claim(w)
		for _, next := range s.waitsFor(n, want, shared, w.Ticket, now) {
			if c := walk(next, append(slices.Clone(path), n)); c != nil {
				return c
			}
		}
		return nil
	}
	var mine uint64 // a new request has no ticket yet: every live ticket is ahead of it
	if w, ok := s.Waits[agent]; ok && w.Live(now) {
		mine = w.Ticket
	}
	for _, next := range s.waitsFor(agent, want, shared, mine, now) {
		if c := walk(next, []string{agent}); c != nil {
			return c
		}
	}
	return nil
}

// waitsFor is who a request for want waits on: holders, then tickets ahead.
func (s *State) waitsFor(agent string, want []string, shared bool, ticket uint64, now time.Time) []string {
	var out []string
	for _, b := range s.blockersOf(agent, want, shared, now) {
		out = append(out, b.Agent)
	}
	for _, t := range s.ahead(agent, want, shared, ticket, now) {
		out = append(out, t.Agent)
	}
	return out
}

// ahead lists the live tickets that block want (overlap, either side exclusive) and
// are older than ticket, oldest first. A shared request never queues behind a shared
// ticket, and an exclusive ticket keeps its place ahead of later shared requests. A request with no ticket (ticket 0) is behind every one,
// its own agent's included: an agent queued for a path waits on that ticket and
// cannot take the path past it with a second request. The one exception is
// grow's merge: an extend over paths the agent already holds in another lease.
func (s *State) ahead(agent string, want []string, shared bool, ticket uint64, now time.Time) []Ticket {
	var out []Ticket
	for a, w := range s.Waits {
		if pats, sh := s.claim(w); (a != agent || ticket == 0) && w.Live(now) && !w.Victim && (ticket == 0 || w.Ticket < ticket) && blocks(shared, sh) && anyOverlap(pats, want) {
			out = append(out, Ticket{Agent: a, Ticket: w.Ticket, Paths: pats})
		}
	}
	slices.SortFunc(out, func(x, y Ticket) int { return cmp.Compare(x.Ticket, y.Ticket) })
	return out
}

// Ahead lists the tickets ahead of a waiting agent's own (for the board).
func (s *State) Ahead(agent string, now time.Time) []Ticket {
	w, ok := s.Waits[agent]
	if !ok {
		return nil
	}
	want, shared := s.claim(w)
	return s.ahead(agent, want, shared, w.Ticket, now)
}

// youngest is the cycle member holding the highest-epoch live lease.
func (s *State) youngest(cycle []string, now time.Time) string {
	best, bestEpoch := "", uint64(0)
	for _, a := range cycle {
		for id := range s.open[a] {
			if l := s.Leases[id]; l.Live(now) && l.Epoch > bestEpoch { // epochs are unique, so no ties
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
	want, shared := s.claim(w)
	return s.blockersOf(agent, want, shared, now)
}

// blockersOf lists the live leases of other agents that block a request for want in
// this mode: overlapping, and either side exclusive.
func (s *State) blockersOf(agent string, want []string, shared bool, now time.Time) []Blocker {
	return s.holders(agent, want, func(l Lease) bool { return blocks(shared, l.Shared) }, now)
}

// Others lists every live lease of another agent overlapping want, whatever its mode:
// who else is in these files, for the answer to a shared grant.
func (s *State) Others(agent string, want []string, now time.Time) []Blocker {
	return s.holders(agent, want, func(Lease) bool { return true }, now)
}

func (s *State) holders(agent string, want []string, keep func(Lease) bool, now time.Time) []Blocker {
	var out []Blocker
	for _, l := range s.overlapping(want, func(l Lease) bool { return l.Agent != agent && l.Live(now) && keep(l) }) {
		out = append(out, blockerOf(l))
	}
	return out
}

func blockerOf(l Lease) Blocker {
	b := Blocker{LeaseID: l.ID, Agent: l.Agent, Goal: l.Goal, Paths: l.Patterns(), Status: l.Status, Shared: l.Shared}
	if l.Status == Active {
		b.FreeAt = l.ExpiresAt
	}
	return b
}

// conflicts returns the live blockers and appends lease_expired to evs for
// active leases of others that overlap but have lapsed. Expiring them in the
// same batch as the grant makes the lapse permanent: a clock that steps back
// can never revive them over the new holder.
func (s *State) conflicts(agent string, want []string, shared bool, now time.Time, evs []Event) ([]Blocker, []Event) {
	for _, l := range s.overlapping(want, func(l Lease) bool { return l.Agent != agent && l.Status == Active && !l.Live(now) }) {
		evs = append(evs, Event{Type: LeaseExpired, LeaseID: l.ID})
	}
	return s.blockersOf(agent, want, shared, now), evs
}

// renewals pushes the agent's live active leases, and its live ticket, to
// now+TTL, but only when that moves them by at least RenewStep, so not every
// call writes an event. A ticket lives as long as its agent does. A lapsed lease
// or ticket is never renewed: someone may hold the paths, or the place, by now.
func (s *State) renewals(agent string, now time.Time) []Event {
	exp := stamp(now.Add(s.Policy.TTL))
	var ids []string
	for _, l := range s.openWhere(agent, func(l Lease) bool {
		return l.Status == Active && l.Live(now) && exp.Sub(l.ExpiresAt) >= s.Policy.RenewStep
	}) {
		ids = append(ids, l.ID)
	}
	var ticket uint64
	if w, ok := s.Waits[agent]; ok && w.Live(now) && !w.Until.IsZero() && exp.Sub(w.Until) >= s.Policy.RenewStep {
		ticket = w.Ticket
	}
	if len(ids) == 0 && ticket == 0 {
		return nil
	}
	return []Event{{Type: LeaseRenewed, Agent: agent, LeaseIDs: ids, ExpiresAt: exp, Ticket: ticket}}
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

// stamp normalises a time to what survives a JSON round trip (UTC, ms, no
// monotonic reading), so a replayed state is deeply equal to the live one.
func stamp(t time.Time) time.Time { return t.UTC().Truncate(time.Millisecond) }
