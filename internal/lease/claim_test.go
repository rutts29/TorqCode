package lease

import "testing"

// A waiting request is judged by what granting it needs now (review 2026-11-12 #2):
// these sequences change a ticket's claim after it queued, through its own lease.

func agentsOf(ts []Ticket) []string {
	var out []string
	for _, t := range ts {
		out = append(out, t.Agent)
	}
	return out
}

func blockerAgents(bs []Blocker) []string {
	var out []string
	for _, b := range bs {
		out = append(out, b.Agent)
	}
	return out
}

// An upgrade ticket whose lease gains a path while it waits: the gained path is part of
// what it waits for, so a later shared request on it queues behind the ticket, the
// agent is told who really blocks it, and it is granted when they leave.
func TestUpgradeTicketClaimsPathsItsLeaseGainedWhileWaiting(t *testing.T) {
	s := sharedState(t)
	apply(t, s, Register{Agent: "d", TokenSHA256: "h-d"}, t0)
	apply(t, s, Acquire{Agent: "a", Goal: "ga", Paths: []string{"a.py"}, Shared: true}, t0) // L1
	apply(t, s, Acquire{Agent: "b", Goal: "gb", Paths: []string{"a.py"}, Shared: true}, t0) // L2
	q := lastOf(apply(t, s, Extend{Agent: "a", LeaseID: "L1", Paths: []string{"a.py"}, Wait: StartWait}, t0), WaitStarted)
	if q == nil {
		t.Fatal("a's upgrade queues on b")
	}
	apply(t, s, Acquire{Agent: "c", Goal: "gc", Paths: []string{"b.py"}, Shared: true}, t0) // L3
	// a keeps working while queued: a shared extend of L1 with b.py, which c shares.
	if g := lastOf(apply(t, s, Extend{Agent: "a", LeaseID: "L1", Paths: []string{"b.py"}, Shared: true}, t0), LeaseExtended); g == nil || !g.Lease.Shared {
		t.Fatalf("a's shared extend over free paths is granted, still shared: %+v", g)
	}
	apply(t, s, Release{Agent: "b", LeaseID: "L2"}, t0)
	if _, ok := s.Waits["a"]; !ok {
		t.Fatal("a's ticket needs b.py exclusive now, and c shares it: it must still wait")
	}
	_, d := s.TicketStatus(q.Ticket, t0)
	if d == nil || d.Reason != Queued || len(d.Blockers) != 1 || d.Blockers[0].Agent != "c" || d.Position != 1 {
		t.Fatalf("a's ticket is queued behind c's lease on b.py: %+v", d)
	}
	if bl := blockerAgents(s.Blockers("a", t0)); len(bl) != 1 || bl[0] != "c" {
		t.Fatalf("the board names c as a's blocker: %v", bl)
	}
	// A later shared request on b.py stands behind the exclusive ticket, not past it.
	den := lastOf(apply(t, s, Acquire{Agent: "d", Goal: "gd", Paths: []string{"b.py"}, Shared: true}, t0), LeaseDenied)
	if den == nil || den.Denial.Reason != Conflict || len(den.Denial.Ahead) != 1 || den.Denial.Ahead[0].Agent != "a" || !within(den.Denial.Ahead[0].Paths, "b.py") {
		t.Fatalf("d's shared request on b.py must queue behind a's ticket: %+v", den)
	}
	g := lastOf(apply(t, s, Release{Agent: "c", LeaseID: "L3"}, t0), LeaseExtended)
	if g == nil || g.Ticket != q.Ticket || g.Lease.Shared || !g.Lease.Covers("a.py") || !g.Lease.Covers("b.py") {
		t.Fatalf("a's ticket is granted, exclusive over a.py and b.py, when c leaves: %+v", g)
	}
}

// A shared extend ticket whose lease is made exclusive meanwhile asks for its paths
// exclusively now: later shared requests queue behind it.
func TestSharedExtendTicketOfAnUpgradedLeaseStandsAheadOfSharedRequests(t *testing.T) {
	s := sharedState(t)
	apply(t, s, Register{Agent: "d", TokenSHA256: "h-d"}, t0)
	apply(t, s, Acquire{Agent: "b", Goal: "gb", Paths: []string{"t.py"}}, t0)               // L1 exclusive
	apply(t, s, Acquire{Agent: "a", Goal: "ga", Paths: []string{"c.py"}, Shared: true}, t0) // L2
	q := lastOf(apply(t, s, Extend{Agent: "a", LeaseID: "L2", Paths: []string{"t.py"}, Shared: true, Wait: StartWait}, t0), WaitStarted)
	if q == nil {
		t.Fatal("a's shared extend queues on b's exclusive lease")
	}
	if g := lastOf(apply(t, s, Extend{Agent: "a", LeaseID: "L2", Paths: []string{"p.py"}}, t0), LeaseExtended); g == nil || g.Lease.Shared {
		t.Fatalf("a's upgrade over free paths is granted: %+v", g)
	}
	apply(t, s, Acquire{Agent: "d", Goal: "gd", Paths: []string{"t.py"}, Shared: true, Wait: StartWait}, t0)
	if ah := agentsOf(s.Ahead("d", t0)); len(ah) != 1 || ah[0] != "a" {
		t.Fatalf("d's shared ticket is behind a's, which is exclusive now: %v", ah)
	}
	den := lastOf(apply(t, s, Acquire{Agent: "c", Goal: "gc", Paths: []string{"t.py"}, Shared: true}, t0), LeaseDenied)
	if den == nil || len(den.Denial.Ahead) != 1 || den.Denial.Ahead[0].Agent != "a" { // d's shared ticket is no obstacle to a shared request
		t.Fatalf("c is told a's ticket, and only it, is ahead: %+v", den)
	}
	evs := apply(t, s, Release{Agent: "b", LeaseID: "L1"}, t0)
	if g := lastOf(evs, LeaseExtended); g == nil || g.Ticket != q.Ticket || g.Lease.Shared {
		t.Fatalf("a's ticket is served first, exclusive: %+v", evs)
	}
	if lastOf(evs, LeaseGranted) != nil {
		t.Fatalf("d's shared ticket must wait for a's exclusive lease: %+v", evs)
	}
}

// deadlockSetup: a's upgrade of L1 {a.py, d.py} waits on c; b shares b.py.
func deadlockSetup(t *testing.T) (*State, uint64) {
	t.Helper()
	s := sharedState(t)
	apply(t, s, Acquire{Agent: "a", Goal: "ga", Paths: []string{"a.py", "d.py"}, Shared: true}, t0) // L1
	apply(t, s, Acquire{Agent: "c", Goal: "gc", Paths: []string{"a.py"}, Shared: true}, t0)         // L2
	apply(t, s, Acquire{Agent: "b", Goal: "gb", Paths: []string{"b.py"}, Shared: true}, t0)         // L3
	q := lastOf(apply(t, s, Extend{Agent: "a", LeaseID: "L1", Paths: []string{"a.py"}, Wait: StartWait}, t0), WaitStarted)
	if q == nil {
		t.Fatal("a's upgrade queues on c")
	}
	return s, q.Ticket
}

func noCycleLeft(t *testing.T, s *State) {
	t.Helper()
	for a, w := range s.Waits {
		if pats, shared := s.claim(w); !w.Victim && s.cycle(a, pats, shared, nil, t0) != nil {
			t.Fatalf("cycle left in the graph through %s", a)
		}
	}
}

// Gain, then enqueue: a's ticket gained b.py (b shares it); b then waits for d.py, which
// a holds. The cycle runs through the path a's ticket gained and must be found.
func TestDeadlockThroughAPathGainedWhileWaitingGainFirst(t *testing.T) {
	s, _ := deadlockSetup(t)
	if g := lastOf(apply(t, s, Extend{Agent: "a", LeaseID: "L1", Paths: []string{"b.py"}, Shared: true}, t0), LeaseExtended); g == nil {
		t.Fatal("a's shared extend with b.py closes no cycle yet: granted")
	}
	evs := apply(t, s, Acquire{Agent: "b", Goal: "gb2", Paths: []string{"d.py"}, Wait: StartWait}, t0)
	if lastOf(evs, DeadlockVictim) == nil && (lastOf(evs, LeaseDenied) == nil || lastOf(evs, LeaseDenied).Denial.Reason != Deadlock) {
		t.Fatalf("b waiting on a while a's ticket waits on b must be broken as a deadlock: %+v", evs)
	}
	noCycleLeft(t, s)
}

// Enqueue, then gain: b already waits for d.py, which a holds; a's extend with b.py
// would make a's ticket wait on b. Granting it would close the cycle, so it is denied.
func TestDeadlockThroughAPathGainedWhileWaitingEnqueueFirst(t *testing.T) {
	s, _ := deadlockSetup(t)
	if lastOf(apply(t, s, Acquire{Agent: "b", Goal: "gb2", Paths: []string{"d.py"}, Wait: StartWait}, t0), WaitStarted) == nil {
		t.Fatal("b queues on a's lease and ticket: no cycle yet")
	}
	evs := apply(t, s, Extend{Agent: "a", LeaseID: "L1", Paths: []string{"b.py"}, Shared: true}, t0)
	if d := lastOf(evs, LeaseDenied); d == nil || d.Denial.Reason != Deadlock || lastOf(evs, LeaseExtended) != nil {
		t.Fatalf("a's extend would close a cycle with b: denied as a deadlock: %+v", evs)
	}
	if l := s.Leases["L1"]; l.Covers("b.py") {
		t.Fatalf("L1 must not have gained b.py: %+v", l)
	}
	noCycleLeft(t, s)
}
