package lease

import (
	"encoding/json"
	"testing"
	"time"
)

// sharedState is three registered agents and the test policy.
func sharedState(t *testing.T) *State {
	t.Helper()
	s := NewState(testPolicy)
	for _, a := range []string{"a", "b", "c"} {
		apply(t, s, Register{Agent: a, TokenSHA256: "h-" + a}, t0)
	}
	return s
}

// apply decides and applies one command, then serves as the engine does.
func apply(t *testing.T, s *State, cmd Command, now time.Time) []Event {
	t.Helper()
	evs, err := s.Decide(cmd, now)
	if err != nil {
		t.Fatalf("%#v: %v", cmd, err)
	}
	for _, ev := range evs {
		if err := s.Apply(ev); err != nil {
			t.Fatalf("apply %s: %v", ev.Type, err)
		}
	}
	served, err := s.Decide(Serve{}, now)
	if err != nil {
		t.Fatal(err)
	}
	for _, ev := range served {
		if err := s.Apply(ev); err != nil {
			t.Fatalf("apply served %s: %v", ev.Type, err)
		}
	}
	return append(evs, served...)
}

func lastOf(evs []Event, typ EventType) *Event {
	for i := len(evs) - 1; i >= 0; i-- {
		if evs[i].Type == typ {
			return &evs[i]
		}
	}
	return nil
}

func TestSharedLeasesOnOneFileAreGrantedTogether(t *testing.T) {
	s := sharedState(t)
	f := []string{"rich/console.py"}
	ga := lastOf(apply(t, s, Acquire{Agent: "a", Goal: "ga", Paths: f, Shared: true}, t0), LeaseGranted)
	gb := lastOf(apply(t, s, Acquire{Agent: "b", Goal: "gb", Paths: f, Shared: true}, t0), LeaseGranted)
	if ga == nil || gb == nil || !ga.Lease.Shared || !gb.Lease.Shared {
		t.Fatalf("both shared requests must be granted at once: %+v %+v", ga, gb)
	}
	if ga.Lease.Epoch == gb.Lease.Epoch {
		t.Fatalf("each grant takes its own fencing epoch, got %d twice", ga.Lease.Epoch)
	}
	if o := s.Others("b", f, t0); len(o) != 1 || o[0].Agent != "a" || !o[0].Shared || o[0].Goal != "ga" {
		t.Fatalf("b must see a in its file: %+v", o)
	}
	// The hook: a third agent on that file is told who is there, and a shared acquire is
	// granted, so it is no_lease, not held.
	e := lastOf(apply(t, s, EditCheck{Agent: "c", Path: "rich/console.py"}, t0), EditChecked).Edit
	if e.Allowed || e.Why != EditNoLease || len(e.Blockers) != 2 {
		t.Fatalf("edit by c with two shared holders: %+v", e)
	}
}

func TestExclusiveWaitsForSharedHoldersAndIsNotStarved(t *testing.T) {
	s := sharedState(t)
	f := []string{"rich/console.py"}
	apply(t, s, Acquire{Agent: "a", Goal: "ga", Paths: f, Shared: true}, t0)
	// An exclusive request waits for the shared holder and takes a ticket.
	q := lastOf(apply(t, s, Acquire{Agent: "b", Goal: "rename", Paths: f, Wait: StartWait}, t0), WaitStarted)
	if q == nil {
		t.Fatal("exclusive request on a shared-held file must queue")
	}
	if bl := s.Blockers("b", t0); len(bl) != 1 || bl[0].Agent != "a" {
		t.Fatalf("b waits on a: %+v", bl)
	}
	// A later shared request is behind the exclusive ticket: it does not overtake it.
	d := lastOf(apply(t, s, Acquire{Agent: "c", Goal: "gc", Paths: f, Shared: true}, t0), LeaseDenied)
	if d == nil || d.Denial.Reason != Conflict || len(d.Denial.Ahead) != 1 || d.Denial.Ahead[0].Agent != "b" {
		t.Fatalf("shared request behind an exclusive ticket must wait for it: %+v", d)
	}
	// a lands (releases): b's exclusive ticket is served; c is then blocked by b's lease.
	evs := apply(t, s, Release{Agent: "a", LeaseID: "L1"}, t0)
	g := lastOf(evs, LeaseGranted)
	if g == nil || g.Lease.Agent != "b" || g.Lease.Shared {
		t.Fatalf("b's exclusive ticket is served when a leaves: %+v", evs)
	}
	d = lastOf(apply(t, s, Acquire{Agent: "c", Goal: "gc", Paths: f, Shared: true}, t0), LeaseDenied)
	if d == nil || len(d.Denial.Blockers) != 1 || d.Denial.Blockers[0].Agent != "b" {
		t.Fatalf("an exclusive lease blocks a shared request: %+v", d)
	}
}

func TestSharedTicketsDoNotQueueBehindEachOther(t *testing.T) {
	s := sharedState(t)
	f := []string{"rich/console.py"}
	apply(t, s, Acquire{Agent: "a", Goal: "x", Paths: f}, t0) // exclusive
	apply(t, s, Acquire{Agent: "b", Goal: "gb", Paths: f, Shared: true, Wait: StartWait}, t0)
	d := lastOf(apply(t, s, Acquire{Agent: "c", Goal: "gc", Paths: f, Shared: true, Wait: StartWait}, t0), WaitStarted)
	if d == nil {
		t.Fatal("c queues on a's exclusive lease")
	}
	if ah := s.Ahead("c", t0); len(ah) != 0 {
		t.Fatalf("a shared ticket is not behind another shared ticket: %+v", ah)
	}
	evs := apply(t, s, Release{Agent: "a", LeaseID: "L1"}, t0)
	n := 0
	for _, ev := range evs {
		if ev.Type == LeaseGranted {
			n++
		}
	}
	if n != 2 {
		t.Fatalf("both shared tickets are served in one pass, got %d grants: %+v", n, evs)
	}
}

func TestUpgradeToExclusiveCoversTheWholeLeaseAndDeadlockIsBroken(t *testing.T) {
	s := sharedState(t)
	f := []string{"rich/console.py"}
	apply(t, s, Acquire{Agent: "a", Goal: "ga", Paths: f, Shared: true}, t0)
	apply(t, s, Acquire{Agent: "b", Goal: "gb", Paths: f, Shared: true}, t0)
	// a makes its shared lease exclusive by an extend adding another file: the file it
	// already holds must be free of b too, so it queues on b.
	q := lastOf(apply(t, s, Extend{Agent: "a", LeaseID: "L1", Paths: []string{"rich/table.py"}, Wait: StartWait}, t0), WaitStarted)
	if q == nil || !within(q.Patterns, "rich/console.py") {
		t.Fatalf("an upgrade queues on the whole lease: %+v", q)
	}
	// b does the same: the classic upgrade deadlock. It must be broken, not left.
	evs := apply(t, s, Extend{Agent: "b", LeaseID: "L2", Paths: f, Wait: StartWait}, t0)
	if lastOf(evs, DeadlockVictim) == nil && (lastOf(evs, LeaseDenied) == nil || lastOf(evs, LeaseDenied).Denial.Reason != Deadlock) {
		t.Fatalf("two shared holders upgrading on one file must be broken as a deadlock: %+v", evs)
	}
	for a, w := range s.Waits {
		if want, shared := s.claim(w); !w.Victim && s.cycle(a, want, shared, nil, t0) != nil {
			t.Fatalf("cycle left in the graph through %s", a)
		}
	}
}

func TestExtendNeverWeakensAnExclusiveLease(t *testing.T) {
	s := sharedState(t)
	apply(t, s, Acquire{Agent: "a", Goal: "x", Paths: []string{"rich/console.py"}}, t0)
	g := lastOf(apply(t, s, Extend{Agent: "a", LeaseID: "L1", Paths: []string{"rich/table.py"}, Shared: true}, t0), LeaseExtended)
	if g == nil || g.Lease.Shared {
		t.Fatalf("a shared extend of an exclusive lease keeps it exclusive: %+v", g)
	}
	// The 5d622e1 merge never absorbs an exclusive lease into a shared one.
	apply(t, s, Acquire{Agent: "a", Goal: "y", Paths: []string{"rich/progress.py"}, Shared: true}, t0)
	evs := apply(t, s, Extend{Agent: "a", LeaseID: "L3", Paths: []string{"rich/console.py", "rich/table.py"}, Shared: true}, t0)
	if lastOf(evs, LeaseReleased) != nil {
		t.Fatalf("exclusive L1 absorbed into shared L3: %+v", evs)
	}
	if l := s.Leases["L1"]; l.Status != Active || l.Shared {
		t.Fatalf("L1 must stay active and exclusive: %+v", l)
	}
	if d := lastOf(apply(t, s, Acquire{Agent: "b", Goal: "z", Paths: []string{"rich/console.py"}, Shared: true}, t0), LeaseDenied); d == nil {
		t.Fatal("another agent still cannot share a file a holds exclusively")
	}
}

func TestSharedExtendTicketServedAfterUpgradeStaysExclusive(t *testing.T) {
	s := sharedState(t)
	apply(t, s, Acquire{Agent: "b", Goal: "x", Paths: []string{"rich/table.py"}}, t0) // exclusive L1
	apply(t, s, Acquire{Agent: "a", Goal: "y", Paths: []string{"rich/console.py"}, Shared: true}, t0)
	// a queues a shared extend on b's file, then makes its lease exclusive meanwhile.
	if lastOf(apply(t, s, Extend{Agent: "a", LeaseID: "L2", Paths: []string{"rich/table.py"}, Shared: true, Wait: StartWait}, t0), WaitStarted) == nil {
		t.Fatal("a must queue on b's exclusive lease")
	}
	if g := lastOf(apply(t, s, Extend{Agent: "a", LeaseID: "L2", Paths: []string{"rich/progress.py"}}, t0), LeaseExtended); g == nil || g.Lease.Shared {
		t.Fatalf("a's upgrade over free paths is granted: %+v", g)
	}
	g := lastOf(apply(t, s, Release{Agent: "b", LeaseID: "L1"}, t0), LeaseExtended)
	if g == nil || g.Lease.Shared || !g.Lease.Covers("rich/table.py") {
		t.Fatalf("the shared ticket is served on the lease as it is now, exclusive: %+v", g)
	}
}

// TestOldLogReplaysExclusive: a lease_granted written before the field has no "shared"
// key, and two of them on one file cannot both be live, as before.
func TestOldLogReplaysExclusive(t *testing.T) {
	var l Lease
	if err := json.Unmarshal([]byte(`{"id":"L1","agent":"a","goal":"g","paths":["rich/console.py"],"epoch":1,"expires_at":"2026-11-06T12:30:00Z","status":"active"}`), &l); err != nil {
		t.Fatal(err)
	}
	s := sharedState(t)
	if err := s.Apply(Event{Type: LeaseGranted, Agent: "a", Lease: &l}); err != nil {
		t.Fatal(err)
	}
	if l.Shared {
		t.Fatal("a lease without the field must read as exclusive")
	}
	if d := lastOf(apply(t, s, Acquire{Agent: "b", Goal: "g", Paths: []string{"rich/console.py"}, Shared: true}, t0), LeaseDenied); d == nil || d.Denial.Reason != Conflict {
		t.Fatalf("an old lease blocks a shared request like any exclusive one: %+v", d)
	}
	b, _ := json.Marshal(Lease{ID: "L9", Status: Active})
	if string(b) != `{"id":"L9","agent":"","goal":"","epoch":0,"expires_at":"0001-01-01T00:00:00Z","status":"active"}` {
		t.Fatalf("an exclusive lease writes no shared key, so new logs of exclusive mode match old ones: %s", b)
	}
}

// An extend ticket whose lease has ended is dropped at the next serve, not left standing
// ahead of other agents until its paths free (it could never be granted).
func TestDeadExtendTicketStandsAheadOfNobody(t *testing.T) {
	s := sharedState(t)
	f := []string{"rich/console.py"}
	apply(t, s, Acquire{Agent: "a", Goal: "ga", Paths: f, Shared: true}, t0) // L1
	apply(t, s, Acquire{Agent: "b", Goal: "gb", Paths: f, Shared: true}, t0) // L2
	if lastOf(apply(t, s, Extend{Agent: "a", LeaseID: "L1", Paths: f, Wait: StartWait}, t0), WaitStarted) == nil {
		t.Fatal("a's upgrade to exclusive queues on b")
	}
	evs := apply(t, s, Release{Agent: "a", LeaseID: "L1"}, t0)
	if e := lastOf(evs, WaitEnded); e == nil || e.Agent != "a" || e.Reason != string(NotActive) {
		t.Fatalf("a's ticket must end when its lease does: %+v", evs)
	}
	if g := lastOf(apply(t, s, Acquire{Agent: "c", Goal: "gc", Paths: f, Shared: true}, t0), LeaseGranted); g == nil {
		t.Fatal("c's shared request is granted at once: nothing real stands ahead of it")
	}
}

// Another agent's exclusive extend is denied not_holder and names only what it asked
// for, never the holder's other paths.
func TestExclusiveExtendOfAnotherAgentsLeaseNamesNoPathsOfIt(t *testing.T) {
	s := sharedState(t)
	apply(t, s, Acquire{Agent: "a", Goal: "ga", Paths: []string{"rich/console.py", "secret/plan.md"}, Shared: true}, t0)
	d := lastOf(apply(t, s, Extend{Agent: "b", LeaseID: "L1", Paths: []string{"rich/table.py"}}, t0), LeaseDenied)
	if d == nil || d.Denial.Reason != NotHolder || len(d.Denial.Paths) != 1 || d.Denial.Paths[0] != "rich/table.py" {
		t.Fatalf("not_holder naming only b's paths: %+v", d)
	}
}
