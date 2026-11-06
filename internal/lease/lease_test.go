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
