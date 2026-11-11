package lease

import (
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	"pgregory.net/rapid"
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
	if evs[0].Type != DeadlockVictim || evs[0].Agent != "a1" || evs[1].Type != WaitEnded || last(evs).Type != WaitStarted {
		t.Fatalf("want a1 victim, its ticket dropped, and a2 waiting, got %+v", evs)
	}
	if _, d := s.TicketStatus(1, t0); d == nil || d.Reason != Deadlock {
		t.Fatalf("a1's ticket ends with deadlock: %+v", d)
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

// One ticket per agent, and nothing but its owner's drop, a grant or its lapse ends
// it. An agent in the queue for one file may still take free ones without waiting.
func TestAQueuedAgentMayTakeFreePaths(t *testing.T) {
	s := newTestState(t, "a1", "a2")
	decideApply(t, s, Acquire{Agent: "a2", Paths: []string{"held.py"}}, t0)
	mine := last(decideApply(t, s, Acquire{Agent: "a1", Paths: []string{"mine.py"}}, t0)).Lease
	if ev := last(decideApply(t, s, Acquire{Agent: "a1", Paths: []string{"held.py"}, Wait: StartWait}, t0)); ev.Type != WaitStarted || ev.Ticket != 1 {
		t.Fatalf("want ticket 1, got %+v", ev)
	}
	if _, err := s.Decide(Acquire{Agent: "a1", Paths: []string{"held.py", "other.py"}, Wait: StartWait}, t0); !errors.Is(err, ErrAlreadyWaiting) {
		t.Errorf("a second ticket: err = %v", err)
	}
	for name, cmd := range map[string]Command{
		"no-wait acquire of a free path": Acquire{Agent: "a1", Paths: []string{"free.py"}},
		"no-wait extend":                 Extend{Agent: "a1", LeaseID: mine.ID, Paths: []string{"free2.py"}},
		"edit check":                     EditCheck{Agent: "a1", Path: "mine.py"},
		"touch":                          Touch{Agent: "a1"},
	} {
		for _, ev := range decideApply(t, s, cmd, t0.Add(time.Minute)) {
			if ev.Type == WaitEnded || ev.Type == LeaseDenied {
				t.Errorf("%s: %+v", name, ev)
			}
		}
	}
	if got, want := s.Waits["a1"].Until, t0.Add(time.Minute+DefaultPolicy().TTL); !got.Equal(want) {
		t.Fatalf("the agent's calls renew its ticket as they renew its leases: until %v, want %v", got, want)
	}
	if _, d := s.TicketStatus(1, t0); d == nil || d.Reason != Queued || d.Position != 1 || d.Blockers[0].Agent != "a2" {
		t.Fatalf("still queued behind a2: %+v", d)
	}
	decideApply(t, s, EndWait{Agent: "a1", Reason: string(Dropped)}, t0)
	if _, d := s.TicketStatus(1, t0); d == nil || d.Reason != Dropped {
		t.Fatalf("dropped: %+v", d)
	}
}

// Tickets are served in the order they were taken, and a request with no ticket is
// behind all of them. The grant happens in Serve, whoever is on a call.
func TestTicketsAreServedInOrder(t *testing.T) {
	s := newTestState(t, "h", "w1", "w2", "w3")
	held := last(decideApply(t, s, Acquire{Agent: "h", Paths: []string{"hub.py"}}, t0)).Lease
	decideApply(t, s, Acquire{Agent: "w1", Paths: []string{"hub.py"}, Wait: StartWait}, t0)
	decideApply(t, s, Acquire{Agent: "w2", Goal: "second", Paths: []string{"hub.py", "w2.py"}, Wait: StartWait}, t0)
	d := last(decideApply(t, s, Acquire{Agent: "w3", Paths: []string{"hub.py"}}, t0)).Denial
	if d == nil || d.Reason != Conflict || d.Position != 3 || len(d.Ahead) != 2 || d.Ahead[0].Agent != "w1" || d.Ahead[1].Agent != "w2" {
		t.Fatalf("a newcomer is behind both tickets: %+v", d)
	}
	if evs := decideApply(t, s, Serve{}, t0); len(evs) != 0 {
		t.Fatalf("nothing to serve while h holds it: %+v", evs)
	}
	now := t0.Add(time.Minute)
	decideApply(t, s, Release{Agent: "h", LeaseID: held.ID}, now)
	evs := decideApply(t, s, Serve{}, now)
	if len(evs) != 2 || evs[1].Type != LeaseGranted || evs[1].Agent != "w1" || evs[1].Ticket != 1 {
		t.Fatalf("w1 first, and only w1: %+v", evs)
	}
	if !evs[1].Lease.ExpiresAt.Equal(now.Add(2 * DefaultPolicy().RenewStep)) {
		t.Fatalf("a grant from a ticket lives for the grace until its agent calls: %v", evs[1].Lease.ExpiresAt)
	}
	if _, d := s.TicketStatus(2, now); d == nil || d.Reason != Queued || d.Position != 1 || d.Blockers[0].Agent != "w1" {
		t.Fatalf("w2 now waits on w1's lease: %+v", d)
	}
	if l, _ := s.TicketStatus(1, now); l == nil || l.Agent != "w1" {
		t.Fatalf("ticket 1 answers with its lease: %+v", l)
	}
	// w1 never calls: its grace runs out, the reaper expires it, and w2 is next.
	later := now.Add(3 * DefaultPolicy().RenewStep)
	decideApply(t, s, Reap{}, later)
	evs = decideApply(t, s, Serve{}, later)
	if len(evs) != 2 || evs[1].Agent != "w2" || evs[1].Lease.Goal != "second" || len(evs[1].Lease.Paths) != 2 {
		t.Fatalf("w2 next, with its whole request: %+v", evs)
	}
	// A ticket nobody serves lapses after one TTL.
	decideApply(t, s, Acquire{Agent: "w3", Paths: []string{"hub.py"}, Wait: StartWait}, later)
	evs = decideApply(t, s, Reap{}, later.Add(DefaultPolicy().TTL+time.Second))
	if _, d := s.TicketStatus(3, later); d == nil || d.Reason != Lapsed {
		t.Fatalf("lapsed ticket: %+v %+v", d, evs)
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
		// review adversarial-0.1.0 L7: the file replaced by a directory of that name; the delete is hot, what is under it is not
		{"a directory named like a hot file is not hot", []string{"CHANGELOG.md", "CHANGELOG.md/payload.py", "CHANGELOG.md/deep/conftest.py"},
			[]Lease{l1}, []string{"CHANGELOG.md/payload.py", "CHANGELOG.md/deep/conftest.py"}},
		{"a directory replaced by a hot file: its files still need a lease", []string{"CHANGELOG.md/old.md", "CHANGELOG.md"}, nil, []string{"CHANGELOG.md/old.md"}},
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

// TestIsHotPlainEntryIsOneFile: a plain hot entry names only itself, as a path or as a
// requested pattern; a glob entry matches by pattern (review adversarial-0.1.0 L7).
func TestIsHotPlainEntryIsOneFile(t *testing.T) {
	p := Policy{HotFiles: []string{"CHANGELOG.md", "docs/hot/**", "*.lock"}}
	for path, want := range map[string]bool{
		"CHANGELOG.md": true, "CHANGELOG.md/payload.py": false, "CHANGELOG.md/deep/conftest.py": false, "CHANGELOG.mdx": false,
		"docs/CHANGELOG.md": false, "docs/hot/a.md": true, "docs/hot/x/y.md": true, "docs/hot": true /* doublestar: ** matches nothing too */, "uv.lock": true,
		"docs/hot/**": true, "CHANGELOG.md/**": false,
	} {
		if got := p.IsHot(path); got != want {
			t.Errorf("IsHot(%q) = %v, want %v", path, got, want)
		}
	}
}

// TestIsHotProperty: for any plain entry, IsHot of a concrete path is equality; for a
// glob entry it is the glob's match.
func TestIsHotProperty(t *testing.T) {
	rapid.Check(t, func(t *rapid.T) {
		h, err := normalize(genPattern(t, "h"))
		if err != nil {
			t.Skip()
		}
		p := genPath(t, "p")
		if rapid.Bool().Draw(t, "under") && !isGlob(h) {
			p = h + "/" + p // the shape of L7: a path under the hot entry's name
		}
		want := p == h
		if isGlob(h) {
			want = Covers(h, p)
		}
		if got := (Policy{HotFiles: []string{h}}).IsHot(p); got != want {
			t.Fatalf("IsHot(%q) with hot entry %q = %v, want %v", p, h, got, want)
		}
	})
}

func TestOutOfLeaseReadsOnlyThisAgentsLiveLeases(t *testing.T) {
	s := NewState(DefaultPolicy())
	put := func(l Lease) { // as the log would leave them; the index is part of the state
		s.Leases[l.ID] = l
		s.track(l, l.Status == Active || l.Status == Frozen)
	}
	put(Lease{ID: "L1", Agent: "a", Paths: []string{"active.py"}, Status: Active, ExpiresAt: t0.Add(time.Hour)})
	put(Lease{ID: "L2", Agent: "a", Paths: []string{"frozen.py"}, Status: Frozen})
	put(Lease{ID: "L3", Agent: "a", Paths: []string{"lapsed.py"}, Status: Active, ExpiresAt: t0.Add(-time.Second)})
	put(Lease{ID: "L4", Agent: "a", Paths: []string{"released.py"}, Status: Released})
	put(Lease{ID: "L5", Agent: "b", Paths: []string{"theirs.py"}, Status: Active, ExpiresAt: t0.Add(time.Hour)})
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

// Lease IDs order numerically: L9 is older than L10 (review B, S3), so "oldest first"
// and the warning's "newest lease to extend" are right past L9.
func TestLeasesOrderByIDNumerically(t *testing.T) {
	s := newTestState(t, "a1")
	for i := range 10 {
		decideApply(t, s, Acquire{Agent: "a1", Paths: []string{fmt.Sprintf("f%d.py", i)}}, t0)
	}
	var ids []string
	for _, l := range s.LiveOf("a1", t0) {
		ids = append(ids, l.ID)
	}
	if got := strings.Join(ids, " "); got != "L1 L2 L3 L4 L5 L6 L7 L8 L9 L10" {
		t.Fatalf("LiveOf order: %s", got)
	}
}

// An agent with two leases extends one over the other's paths while another agent's
// ticket waits on both: the smoke of 2026-11-11 (agno, refresh-tools). Before the
// merge rule the extend queued behind that ticket, the ticket waited on this agent,
// and the answer was "deadlock": the agent could not land a commit across its leases.
func TestExtendOverTheAgentsOwnLeaseMergesIt(t *testing.T) {
	s := newTestState(t, "a1", "a2")
	models := last(decideApply(t, s, Acquire{Agent: "a1", Paths: []string{"models/base.py"}, NewPaths: []string{"tests/test_new.py"}}, t0)).Lease
	wiring := last(decideApply(t, s, Acquire{Agent: "a1", Paths: []string{"agent/agent.py"}}, t0)).Lease
	if ev := last(decideApply(t, s, Acquire{Agent: "a2", Paths: []string{"models/base.py", "agent/agent.py"}, Wait: StartWait}, t0)); ev.Type != WaitStarted {
		t.Fatalf("a2 queues behind both leases: %+v", ev)
	}
	evs := decideApply(t, s, Extend{Agent: "a1", LeaseID: wiring.ID, Paths: []string{"models/base.py"}, NewPaths: []string{"tests/test_new.py"}, Wait: StartWait}, t0)
	var extended, released bool
	for _, ev := range evs {
		extended = extended || (ev.Type == LeaseExtended && ev.Lease.ID == wiring.ID && ev.Lease.Covers("models/base.py") && ev.Lease.Covers("tests/test_new.py"))
		released = released || (ev.Type == LeaseReleased && ev.LeaseID == models.ID)
	}
	if !extended || !released || s.Leases[models.ID].Status != Released {
		t.Fatalf("want %s extended over %s's paths and %s released, got %+v", wiring.ID, models.ID, models.ID, evs)
	}
	if _, d := s.TicketStatus(1, t0); d == nil || d.Reason != Queued {
		t.Fatalf("a2 keeps its place: %+v", d)
	}
	// a path the agent does not hold is still behind the ticket, and with it the whole request
	if ev := last(decideApply(t, s, Extend{Agent: "a1", LeaseID: wiring.ID, Paths: []string{"other.py"}}, t0)); ev.Type != LeaseExtended {
		t.Fatalf("a free path no ticket wants: %+v", ev)
	}
	decideApply(t, s, Acquire{Agent: "a1", Paths: []string{"kept.py"}}, t0)
	decideApply(t, s, EndWait{Agent: "a2", Reason: string(Dropped)}, t0)
	decideApply(t, s, Acquire{Agent: "a2", Paths: []string{"kept.py", "wanted.py"}, Wait: StartWait}, t0)
	if ev := last(decideApply(t, s, Extend{Agent: "a1", LeaseID: wiring.ID, Paths: []string{"kept.py", "wanted.py"}}, t0)); ev.Type != LeaseDenied || ev.Denial.Reason != Conflict {
		t.Fatalf("wanted.py is behind a2's ticket, so the request is not a merge: %+v", ev)
	}
	// an acquire is not a merge: it names no lease to survive, so it stays behind the ticket
	if ev := last(decideApply(t, s, Acquire{Agent: "a1", Paths: []string{"kept.py"}}, t0)); ev.Type != LeaseDenied || ev.Denial.Reason != Conflict {
		t.Fatalf("an acquire of a held path a ticket wants: %+v", ev)
	}
}
