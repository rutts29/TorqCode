package lease

import (
	"errors"
	"testing"
	"time"
)

var t0 = time.Date(2026, 11, 6, 12, 0, 0, 0, time.UTC)

func TestTransitionTable(t *testing.T) {
	all := []Status{Active, Frozen, Released, Expired}
	allowed := map[[2]Status]bool{
		{Active, Frozen}: true, {Active, Released}: true, {Active, Expired}: true,
		{Frozen, Active}: true, {Frozen, Released}: true,
	}
	for _, from := range all {
		for _, to := range all {
			if got := canMove(from, to); got != allowed[[2]Status{from, to}] {
				t.Errorf("canMove(%s, %s) = %v", from, to, got)
			}
		}
	}
}

func TestLive(t *testing.T) {
	cases := []struct {
		name string
		l    Lease
		now  time.Time
		want bool
	}{
		{"active before expiry", Lease{Status: Active, ExpiresAt: t0.Add(time.Minute)}, t0, true},
		{"active at expiry", Lease{Status: Active, ExpiresAt: t0}, t0, false},
		{"active, no expiry", Lease{Status: Active}, t0, false},
		{"frozen past expiry", Lease{Status: Frozen, ExpiresAt: t0.Add(-time.Hour)}, t0, true},
		{"frozen, no expiry", Lease{Status: Frozen}, t0, true},
		{"released", Lease{Status: Released, ExpiresAt: t0.Add(time.Hour)}, t0, false},
		{"expired", Lease{Status: Expired, ExpiresAt: t0.Add(time.Hour)}, t0, false},
	}
	for _, c := range cases {
		if got := c.l.Live(c.now); got != c.want {
			t.Errorf("%s: Live = %v, want %v", c.name, got, c.want)
		}
	}
}

func TestOverlap(t *testing.T) {
	cases := []struct {
		p, q string
		want bool
	}{
		{"rich/exp*.py", "rich/export*.py", true},        // review A7: add/add on a future file
		{"rich/exp*.py", "rich/export_html.py", true},    // glob vs the literal it would create
		{"rich", "rich/table.py", true},                  // directory vs a file inside it
		{"rich/table.py", "rich/table.py", true},         // identical literals
		{"rich", "tests", false},                         // disjoint directories
		{"rich/table.py", "rich/table.pyi", false},       // literal prefix is not a path prefix
		{"rich/table.py", "rich/progress.py", false},     // siblings
		{"rich/**", "rich", true},                        // doublestar matches the directory itself
		{"rich/*.py", "tests/*.py", false},               // disjoint literal prefixes
		{"rich/{a,b}.py", "rich/c.py", true},             // false positive is allowed, a miss is not
		{"tests/test_*.py", "tests/test_table.py", true}, // glob vs a file it matches
	}
	for _, c := range cases {
		if got := Overlap(c.p, c.q); got != c.want {
			t.Errorf("Overlap(%q, %q) = %v, want %v", c.p, c.q, got, c.want)
		}
		if Overlap(c.p, c.q) != Overlap(c.q, c.p) {
			t.Errorf("Overlap(%q, %q) is not symmetric", c.p, c.q)
		}
	}
}

func TestNormalize(t *testing.T) {
	good := map[string]string{"./rich/table.py": "rich/table.py", "rich/": "rich", "rich/**/": "rich/**", "rich/../tests/x.py": "tests/x.py"}
	for in, want := range good {
		if got, err := normalize(in); err != nil || got != want {
			t.Errorf("normalize(%q) = %q, %v; want %q", in, got, err, want)
		}
	}
	for _, in := range []string{"", ".", "/etc/passwd", "../x", "rich/[", "a/../../b"} {
		if _, err := normalize(in); !errors.Is(err, ErrBadPattern) {
			t.Errorf("normalize(%q) err = %v, want ErrBadPattern", in, err)
		}
	}
}

// decideApply runs one command and applies its events, failing on any error.
func decideApply(t *testing.T, s *State, cmd Command, now time.Time) []Event {
	t.Helper()
	evs, err := s.Decide(cmd, now)
	if err != nil {
		t.Fatalf("Decide(%#v): %v", cmd, err)
	}
	for _, ev := range evs {
		if err := s.Apply(ev); err != nil {
			t.Fatalf("Apply(%s): %v", ev.Type, err)
		}
	}
	return evs
}

func last(evs []Event) Event { return evs[len(evs)-1] }

func newTestState(t *testing.T, agents ...string) *State {
	s := NewState(DefaultPolicy())
	for _, a := range agents {
		decideApply(t, s, Register{Agent: a, TokenSHA256: "h-" + a}, t0)
	}
	return s
}

func TestGrantDenyAndHotFiles(t *testing.T) {
	s := newTestState(t, "a1", "a2")
	ev := last(decideApply(t, s, Acquire{Agent: "a1", Goal: "tables", Paths: []string{"rich/table.py", "CHANGELOG.md"}}, t0))
	if ev.Type != LeaseGranted || len(ev.Lease.Paths) != 1 || len(ev.Dropped) != 1 || ev.Dropped[0] != "CHANGELOG.md" {
		t.Fatalf("want grant with CHANGELOG.md dropped, got %+v", ev)
	}
	ev = last(decideApply(t, s, Acquire{Agent: "a2", Goal: "x", Paths: []string{"rich/table.py"}}, t0))
	if ev.Type != LeaseDenied || ev.Denial.Reason != Conflict || ev.Denial.Blockers[0].Agent != "a1" || ev.Denial.Blockers[0].Goal != "tables" {
		t.Fatalf("want conflict naming a1, got %+v", ev)
	}
	ev = last(decideApply(t, s, Acquire{Agent: "a2", Goal: "x", Paths: []string{"**/*.py"}}, t0))
	if ev.Denial == nil || ev.Denial.Reason != RootGlob {
		t.Fatalf("want root glob refusal, got %+v", ev)
	}
	ev = last(decideApply(t, s, Release{Agent: "a2", LeaseID: "L1"}, t0))
	if ev.Denial == nil || ev.Denial.Reason != NotHolder {
		t.Fatalf("want not_holder, got %+v", ev)
	}
	if _, err := s.Decide(Acquire{Agent: "a2", Paths: []string{"CHANGELOG.md"}}, t0); !errors.Is(err, ErrNoPaths) {
		t.Fatalf("hot-only request: err = %v", err)
	}
}

func TestExpiryIsPermanentOnRegrant(t *testing.T) {
	s := newTestState(t, "a1", "a2")
	decideApply(t, s, Acquire{Agent: "a1", Paths: []string{"rich/table.py"}}, t0)
	later := t0.Add(31 * time.Minute)
	evs := decideApply(t, s, Acquire{Agent: "a2", Paths: []string{"rich/table.py"}}, later)
	if evs[0].Type != LeaseExpired || last(evs).Type != LeaseGranted || last(evs).Lease.Epoch != 2 {
		t.Fatalf("want expire+grant, got %+v", evs)
	}
	// The clock stepping back must not revive a1's lease over a2's.
	if s.Leases["L1"].Live(t0) {
		t.Fatal("L1 is live again after the clock stepped back")
	}
}

func TestFrozenBlocksPastExpiry(t *testing.T) {
	s := newTestState(t, "a1", "a2")
	decideApply(t, s, Acquire{Agent: "a1", Paths: []string{"rich/table.py"}}, t0)
	decideApply(t, s, Freeze{Agent: "a1", LeaseID: "L1"}, t0)
	ev := last(decideApply(t, s, Acquire{Agent: "a2", Paths: []string{"rich"}}, t0.Add(10*time.Hour)))
	if ev.Denial == nil || ev.Denial.Blockers[0].Status != Frozen || !ev.Denial.Blockers[0].FreeAt.IsZero() {
		t.Fatalf("want denial by a frozen lease, got %+v", ev)
	}
}

func TestDeadlockVictimIsYoungest(t *testing.T) {
	s := newTestState(t, "a1", "a2")
	decideApply(t, s, Acquire{Agent: "a2", Paths: []string{"rich/progress.py"}}, t0) // L1, older
	decideApply(t, s, Acquire{Agent: "a1", Paths: []string{"rich/console.py"}}, t0)  // L2, younger
	evs := decideApply(t, s, Acquire{Agent: "a1", Paths: []string{"rich/progress.py"}, Wait: StartWait}, t0)
	if last(evs).Type != WaitStarted {
		t.Fatalf("want a1 waiting, got %+v", evs)
	}
	// a2 closes the cycle; a1 holds the youngest lease, so a1 is the victim.
	evs = decideApply(t, s, Acquire{Agent: "a2", Paths: []string{"rich/console.py"}, Wait: StartWait}, t0)
	if evs[0].Type != DeadlockVictim || evs[0].Agent != "a1" || last(evs).Type != WaitStarted {
		t.Fatalf("want a1 victim and a2 waiting, got %+v", evs)
	}
	ev := last(decideApply(t, s, Acquire{Agent: "a1", Paths: []string{"rich/progress.py"}, Wait: KeepWaiting}, t0))
	if ev.Denial == nil || ev.Denial.Reason != Deadlock {
		t.Fatalf("want a1 denied with deadlock, got %+v", ev)
	}
	if _, waiting := s.Waits["a1"]; waiting {
		t.Fatal("a1 still waiting after its deadlock denial")
	}
}

func TestApplyRejectsCorruptLog(t *testing.T) {
	s := newTestState(t, "a1")
	if err := s.Apply(Event{Type: LeaseReleased, LeaseID: "L9"}); !errors.Is(err, ErrCorrupt) {
		t.Fatalf("release of unknown lease: err = %v", err)
	}
	l := Lease{ID: "L1", Agent: "a1", Paths: []string{"x"}, Epoch: 0, Status: Active}
	if err := s.Apply(Event{Type: LeaseGranted, Lease: &l}); !errors.Is(err, ErrCorrupt) {
		t.Fatalf("non-increasing epoch: err = %v", err)
	}
}

func TestEditCheck(t *testing.T) {
	s := NewState(DefaultPolicy())
	for _, a := range []string{"a1", "a2"} {
		decideApply(t, s, Register{Agent: a, TokenSHA256: "x" + a}, t0)
	}
	check := func(agent, path string, now time.Time) *Edit {
		t.Helper()
		ev := last(decideApply(t, s, EditCheck{Agent: agent, Path: path}, now))
		if ev.Type != EditChecked || ev.Edit == nil || ev.Edit.Path != path {
			t.Fatalf("event = %+v", ev)
		}
		return ev.Edit
	}
	if e := check("a1", "rich/console.py", t0); e.Allowed || e.Why != EditNoLease || e.LeaseID != "" {
		t.Errorf("no lease anywhere: %+v", e)
	}
	if e := check("a1", "CHANGELOG.md", t0); !e.Allowed || e.Why != EditHot {
		t.Errorf("hot file: %+v", e)
	}
	l1 := last(decideApply(t, s, Acquire{Agent: "a1", Goal: "g1", Paths: []string{"rich/console.py"}, NewPaths: []string{"tests/new.py"}}, t0)).Lease
	l2 := last(decideApply(t, s, Acquire{Agent: "a2", Goal: "g2", Paths: []string{"docs/*.txt"}}, t0)).Lease
	if e := check("a1", "rich/console.py", t0); !e.Allowed || e.Why != EditCovered || e.LeaseID != l1.ID {
		t.Errorf("covered: %+v", e)
	}
	if e := check("a1", "tests/new.py", t0); !e.Allowed {
		t.Errorf("a new path counts as covered: %+v", e)
	}
	e := check("a1", "docs/a.txt", t0)
	if e.Allowed || e.Why != EditHeld || e.LeaseID != l1.ID || len(e.Blockers) != 1 || e.Blockers[0].Agent != "a2" || e.Blockers[0].Goal != "g2" {
		t.Errorf("held by a2, extend L1: %+v", e)
	}
	if e := check("a2", "rich/console.py", t0); e.Why != EditHeld || len(e.Blockers) != 1 || e.Blockers[0].Agent != "a1" || e.LeaseID != l2.ID {
		t.Errorf("a2 asking about a1's file: %+v", e)
	}
	// docs/*.txt might overlap docs/x.py as a pattern, but it does not cover it: a2 must not be named.
	if e := check("a1", "docs/x.py", t0); e.Allowed || e.Why != EditNoLease || len(e.Blockers) != 0 {
		t.Errorf("a glob that does not cover the path names nobody: %+v", e)
	}
	decideApply(t, s, Freeze{Agent: "a1", LeaseID: l1.ID}, t0)
	if e := check("a1", "rich/console.py", t0); e.Allowed || e.Why != EditFrozen || e.LeaseID != l1.ID {
		t.Errorf("frozen: %+v", e)
	}
	later := t0.Add(2 * DefaultPolicy().TTL)
	if e := check("a2", "docs/a.txt", later); e.Allowed || e.Why != EditNoLease {
		t.Errorf("a lapsed lease covers nothing: %+v", e)
	}
}

// Only the request that owns a wait may end it. A parallel call from the same
// agent is refused before it can touch the wait or add wait-for edges.
func TestOtherRequestsCannotEndAWait(t *testing.T) {
	s := NewState(DefaultPolicy())
	for _, a := range []string{"a1", "a2"} {
		decideApply(t, s, Register{Agent: a, TokenSHA256: "x" + a}, t0)
	}
	decideApply(t, s, Acquire{Agent: "a2", Paths: []string{"held.py"}}, t0)
	mine := last(decideApply(t, s, Acquire{Agent: "a1", Paths: []string{"mine.py"}}, t0)).Lease
	decideApply(t, s, Acquire{Agent: "a1", Paths: []string{"held.py"}, Wait: StartWait}, t0)
	for name, cmd := range map[string]Command{
		"no-wait acquire of a free path": Acquire{Agent: "a1", Paths: []string{"free.py"}},
		"waiting acquire":                Acquire{Agent: "a1", Paths: []string{"free.py"}, Wait: StartWait},
		"no-wait extend":                 Extend{Agent: "a1", LeaseID: mine.ID, Paths: []string{"free.py"}},
		"bad extend":                     Extend{Agent: "a1", LeaseID: mine.ID, Paths: []string{"*"}},
	} {
		if _, err := s.Decide(cmd, t0); !errors.Is(err, ErrAlreadyWaiting) {
			t.Errorf("%s: err = %v", name, err)
		}
	}
	for name, cmd := range map[string]Command{
		"edit check": EditCheck{Agent: "a1", Path: "mine.py"},
		"touch":      Touch{Agent: "a1"},
		"release":    Release{Agent: "a1", LeaseID: mine.ID},
	} {
		evs, err := s.Decide(cmd, t0.Add(time.Hour/10))
		if err != nil {
			t.Errorf("%s: %v", name, err)
		}
		for _, ev := range evs {
			if ev.Type == WaitEnded {
				t.Errorf("%s ended the wait", name)
			}
		}
	}
	if _, ok := s.Waits["a1"]; !ok {
		t.Fatal("the wait is gone")
	}
	evs, err := s.Decide(Acquire{Agent: "a1", Paths: []string{"held.py"}, Wait: FinalAttempt}, t0)
	if err != nil || last(evs).Denial == nil || last(evs).Denial.Reason != Timeout {
		t.Errorf("the owner's last attempt must deny as a timeout: %+v, %v", evs, err)
	}
}

// Outside is the one definition of out of lease, for the fence, the refusal and the warning.
func TestOutside(t *testing.T) {
	p := DefaultPolicy()
	l1 := Lease{Paths: []string{"rich/console.py", "tests/"}, NewPaths: []string{"rich/new_*.py"}}
	l2 := Lease{Paths: []string{"docs"}}
	for _, c := range []struct {
		name   string
		paths  []string
		leases []Lease
		want   []string
	}{
		{"covered file", []string{"rich/console.py"}, []Lease{l1}, nil},
		{"a new file by glob", []string{"rich/new_x.py"}, []Lease{l1}, nil},
		{"under a leased directory", []string{"docs/a/b.md"}, []Lease{l2}, nil},
		{"a hot file needs no lease", []string{"CHANGELOG.md"}, nil, nil},
		{"outside, in order", []string{"z.py", "rich/console.py", "a.py"}, []Lease{l1}, []string{"z.py", "a.py"}},
		{"a sibling with a shared prefix is not covered", []string{"docs2/a.md"}, []Lease{l2}, []string{"docs2/a.md"}},
		{"covered by the second lease", []string{"rich/console.py", "docs/x"}, []Lease{l1, l2}, nil},
		{"no lease at all", []string{"a.py"}, nil, []string{"a.py"}},
		{"nothing changed", nil, []Lease{l1}, nil},
	} {
		got := p.Outside(c.paths, c.leases...)
		if len(got) != len(c.want) {
			t.Errorf("%s: got %v, want %v", c.name, got, c.want)
			continue
		}
		for i := range got {
			if got[i] != c.want[i] {
				t.Errorf("%s: got %v, want %v", c.name, got, c.want)
			}
		}
	}
}

func TestOutOfLeaseReadsOnlyThisAgentsLiveLeases(t *testing.T) {
	s := NewState(DefaultPolicy())
	s.Leases["L1"] = Lease{ID: "L1", Agent: "a", Paths: []string{"active.py"}, Status: Active, ExpiresAt: t0.Add(time.Hour)}
	s.Leases["L2"] = Lease{ID: "L2", Agent: "a", Paths: []string{"frozen.py"}, Status: Frozen}
	s.Leases["L3"] = Lease{ID: "L3", Agent: "a", Paths: []string{"lapsed.py"}, Status: Active, ExpiresAt: t0.Add(-time.Second)}
	s.Leases["L4"] = Lease{ID: "L4", Agent: "a", Paths: []string{"released.py"}, Status: Released}
	s.Leases["L5"] = Lease{ID: "L5", Agent: "b", Paths: []string{"theirs.py"}, Status: Active, ExpiresAt: t0.Add(time.Hour)}
	got := s.OutOfLease("a", []string{"active.py", "frozen.py", "lapsed.py", "released.py", "theirs.py", "CHANGELOG.md"}, t0)
	want := []string{"lapsed.py", "released.py", "theirs.py"}
	if len(got) != 3 || got[0] != want[0] || got[1] != want[1] || got[2] != want[2] {
		t.Fatalf("got %v, want %v", got, want)
	}
}

func TestWarnEditsRecordsChangesAndFirstSeen(t *testing.T) {
	s := NewState(DefaultPolicy())
	s.Agents["a"] = "h"
	do := func(c WarnEdits, at time.Time) []Event {
		t.Helper()
		evs, err := s.Decide(c, at)
		if err != nil {
			t.Fatal(err)
		}
		for _, ev := range evs {
			if err := s.Apply(ev); err != nil {
				t.Fatal(err)
			}
		}
		return evs
	}
	t1, t2, t3 := t0.Add(time.Minute), t0.Add(2*time.Minute), t0.Add(3*time.Minute)
	if evs := do(WarnEdits{Agent: "a", Via: WarnCall}, t0); len(evs) != 0 {
		t.Fatalf("clean and nothing to clear: %+v", evs)
	}
	evs := do(WarnEdits{Agent: "a", Via: WarnCall, Paths: []string{"x.py"}}, t1)
	if len(evs) != 1 || evs[0].Type != EditWarned || evs[0].Warned.Via != WarnCall || !evs[0].Warned.FirstSeen["x.py"].Equal(t1) {
		t.Fatalf("first detection: %+v", evs)
	}
	if evs := do(WarnEdits{Agent: "a", Via: WarnCall, Paths: []string{"x.py"}}, t2); len(evs) != 0 {
		t.Fatalf("still dirty is not news: %+v", evs)
	}
	evs = do(WarnEdits{Agent: "a", Via: WarnCommit, Paths: []string{"x.py", "y.py"}}, t2)
	if len(evs) != 1 || len(evs[0].Warned.Paths) != 1 || evs[0].Warned.Paths[0] != "y.py" || evs[0].Warned.Via != WarnCommit {
		t.Fatalf("only the new path: %+v", evs)
	}
	// A refused submit is on record every time, with when each path was first seen.
	evs = do(WarnEdits{Agent: "a", Via: WarnSubmit, Paths: []string{"x.py"}}, t3)
	if len(evs) != 1 || evs[0].Warned.Paths[0] != "x.py" || !evs[0].Warned.FirstSeen["x.py"].Equal(t1) {
		t.Fatalf("submit: %+v", evs)
	}
	if !s.Warned["a"]["y.py"].Equal(t2) {
		t.Fatalf("a submit says nothing about other paths: %+v", s.Warned)
	}
	evs = do(WarnEdits{Agent: "a", Via: WarnCall, Paths: []string{"y.py"}}, t3)
	if len(evs) != 1 || evs[0].Type != EditWarnCleared || evs[0].Warned.Paths[0] != "x.py" || !evs[0].Warned.FirstSeen["x.py"].Equal(t1) {
		t.Fatalf("fixed: %+v", evs)
	}
	do(WarnEdits{Agent: "a", Via: WarnCall}, t3)
	if _, ok := s.Warned["a"]; ok {
		t.Fatalf("nothing left must leave no entry, or replay would differ: %+v", s.Warned)
	}
}
