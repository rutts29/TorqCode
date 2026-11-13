package lease

import (
	"fmt"
	"maps"
	"slices"
	"strings"
	"testing"
	"time"

	"pgregory.net/rapid"
)

var (
	segments  = []string{"rich", "tests", "a", "b", "exp", "export_html.py", "x.py", "a.py", "exp*.py", "export*.py", "*.py", "*", "**", "t?st", "[ab]*", "{a,b}", "{a,b}.py", "test_*.py"}
	pathParts = []string{"rich", "tests", "a", "b", "exp", "exp.py", "export.py", "export_html.py", "x.py", "a.py", "b.py", "test", "tast", "test_x.py"}
)

func genPattern(t *rapid.T, label string) string {
	n := rapid.IntRange(1, 3).Draw(t, label+"_n")
	parts := make([]string, n)
	for i := range parts {
		parts[i] = rapid.SampledFrom(segments).Draw(t, fmt.Sprintf("%s_%d", label, i))
	}
	return strings.Join(parts, "/")
}

func genPath(t *rapid.T, label string) string {
	n := rapid.IntRange(1, 4).Draw(t, label+"_n")
	parts := make([]string, n)
	for i := range parts {
		parts[i] = rapid.SampledFrom(pathParts).Draw(t, fmt.Sprintf("%s_%d", label, i))
	}
	return strings.Join(parts, "/")
}

// TestOverlapIsSound: if any concrete path is covered by both patterns,
// Overlap must say so. False positives are allowed; false negatives are not.
func TestOverlapIsSound(t *testing.T) {
	rapid.Check(t, func(t *rapid.T) {
		p, err1 := normalize(genPattern(t, "p"))
		q, err2 := normalize(genPattern(t, "q"))
		if err1 != nil || err2 != nil {
			t.Skip("invalid pattern")
		}
		for i := range 40 {
			x := genPath(t, fmt.Sprintf("x%d", i))
			if Covers(p, x) && Covers(q, x) && !Overlap(p, q) {
				t.Fatalf("%q and %q both cover %q but Overlap is false", p, q, x)
			}
		}
	})
}

// Exhaustively check the sampled universe too, since rapid only samples it.
func TestOverlapIsSoundExhaustive(t *testing.T) {
	var pats []string
	for _, a := range segments {
		pats = append(pats, a)
		for _, b := range segments {
			pats = append(pats, a+"/"+b)
		}
	}
	var paths []string
	for _, a := range pathParts {
		paths = append(paths, a)
		for _, b := range pathParts {
			paths = append(paths, a+"/"+b)
			for _, c := range pathParts[:6] {
				paths = append(paths, a+"/"+b+"/"+c)
			}
		}
	}
	for _, p := range pats {
		for _, x := range paths {
			if !Covers(p, x) {
				continue
			}
			for _, q := range pats {
				if Covers(q, x) && !Overlap(p, q) {
					t.Fatalf("%q and %q both cover %q but Overlap is false", p, q, x)
				}
			}
		}
	}
}

var (
	agents     = []string{"a1", "a2", "a3"}
	leasePats  = []string{"rich/table.py", "rich", "rich/exp*.py", "rich/export*.py", "rich/export_html.py", "tests/**", "tests/test_*.py", "tests/test_table.py", "rich/{a,b}.py", "rich/[a-c]*.py", "CHANGELOG.md", "docs/hot/x.md", "docs/x.md", "**", "*.md", "rich/console.py", "rich/progress.py"}
	probePaths = []string{"rich/table.py", "rich/export_html.py", "rich/exp.py", "rich/a.py", "rich/b.py", "rich/c.py", "rich/sub/table.py", "tests/test_table.py", "tests/x/y.py", "CHANGELOG.md", "docs/x.md", "docs/hot/x.md", "rich/console.py", "rich/progress.py", "README.md"}
	testPolicy = Policy{TTL: 10 * time.Minute, RenewStep: time.Minute, MaxPatterns: 4, HotFiles: []string{"CHANGELOG.md", "docs/hot/**"}}
)

// TestLeaseInvariants drives random command sequences against a fake clock
// (which may step backwards) and checks every invariant after every step. Every
// request is exclusive, as before shared leases: the old no-overlap property.
func TestLeaseInvariants(t *testing.T) { leaseInvariants(t, false) }

// TestLeaseInvariantsMixed draws shared and exclusive requests (acquire and extend,
// either flag, through tickets and Serve): two live leases of different agents overlap
// only when both are shared, and the wait-for graph is never left with a cycle.
func TestLeaseInvariantsMixed(t *testing.T) { leaseInvariants(t, true) }

func leaseInvariants(t *testing.T, mixed bool) {
	rapid.Check(t, func(t *rapid.T) {
		s := NewState(testPolicy)
		now := t0
		for _, a := range agents {
			mustApply(t, s, Register{Agent: a, TokenSHA256: "h-" + a}, now)
		}
		skew := rapid.Bool().Draw(t, "skew") // allow the clock to step back
		steps := rapid.IntRange(1, 60).Draw(t, "steps")
		for i := range steps {
			lo := 0
			if skew {
				lo = -3
			}
			// Mostly small steps so leases and waits pile up; sometimes a jump past the TTL.
			dt := time.Duration(rapid.IntRange(lo, 3).Draw(t, "dt")) * time.Minute
			if rapid.IntRange(0, 9).Draw(t, "jump") == 0 {
				dt = 11 * time.Minute
			}
			now = now.Add(dt)
			cmd := genCommand(t, s, mixed)
			evs, err := s.Decide(cmd, now)
			if err != nil {
				continue // malformed requests are errors and change nothing
			}
			checkEvents(t, s, cmd, evs, now)
			for _, ev := range evs {
				if err := s.Apply(ev); err != nil {
					t.Fatalf("step %d: Apply(%s) after Decide(%#v): %v", i, ev.Type, cmd, err)
				}
			}
			serveAll(t, s, now) // the engine serves after every batch that frees paths
			checkState(t, s, now, !skew)
			if !mixed && slices.ContainsFunc(slices.Collect(maps.Values(s.Leases)), func(l Lease) bool { return l.Shared }) {
				t.Fatal("a shared lease from exclusive requests only")
			}
			checkIndexes(t, s, now)
			checkQueue(t, s, now)
		}
	})
}

// serveAll runs Serve as the engine does, and checks its grants against the queue
// before they are applied: oldest first, and none past an older ticket on its paths.
func serveAll(t *rapid.T, s *State, now time.Time) {
	evs, err := s.Decide(Serve{}, now)
	if err != nil {
		t.Fatal(err)
	}
	checkEvents(t, s, Serve{}, evs, now)
	var last uint64
	for _, ev := range evs {
		if (ev.Type == LeaseGranted || ev.Type == LeaseExtended) && ev.Ticket != 0 {
			if ev.Ticket <= last {
				t.Fatalf("ticket %d served after ticket %d", ev.Ticket, last)
			}
			last = ev.Ticket
		}
	}
	for _, ev := range evs {
		if err := s.Apply(ev); err != nil {
			t.Fatalf("Apply(%s) after Serve: %v", ev.Type, err)
		}
	}
}

// checkQueue: after Serve, no live ticket is left waiting that could be granted:
// tickets are granted in creation order whenever their paths allow.
type claim struct {
	pats   []string
	shared bool
}

func checkQueue(t *rapid.T, s *State, now time.Time) {
	var older []claim
	for _, tk := range s.tickets(func(w Wait) bool { return w.Live(now) && w.Request != nil }) {
		w := s.Waits[tk.Agent]
		want, shared := s.claim(w) // the code under test: serve and every reader of a ticket use it
		free := len(s.blockersOf(tk.Agent, want, shared, now)) == 0
		for _, o := range older {
			free = free && !(blocks(shared, o.shared) && anyOverlap(o.pats, want))
		}
		if free {
			t.Fatalf("ticket %d of %s is free to grant and still waiting: %v", tk.Ticket, tk.Agent, w.Patterns)
		}
		older = append(older, claim{want, shared})
	}
}

// checkIndexes: the open set and the literal index answer exactly what a scan of
// every lease ever granted answers, for every lease pattern as a request.
func checkIndexes(t *rapid.T, s *State, now time.Time) {
	var all []Lease
	for id, l := range s.Leases {
		_, in := s.open[l.Agent][id]
		if in != (l.Status == Active || l.Status == Frozen) {
			t.Fatalf("lease %s (%s): in the open set = %v", id, l.Status, in)
		}
		all = append(all, l)
	}
	all = byID(all)
	n := 0
	for _, c := range s.lits {
		n += c
	}
	if n != len(s.byLit) {
		t.Fatalf("literal counts sum to %d, index has %d entries", n, len(s.byLit))
	}
	for _, a := range agents {
		for _, want := range leasePats {
			var scan []Lease
			for _, l := range all {
				if l.Agent != a && l.Live(now) && anyOverlap(l.Patterns(), []string{want}) {
					scan = append(scan, l)
				}
			}
			got := s.overlapping([]string{want}, func(l Lease) bool { return l.Agent != a && l.Live(now) })
			if fmt.Sprint(got) != fmt.Sprint(scan) {
				t.Fatalf("overlapping(%q) for %s: index %v, scan %v", want, a, got, scan)
			}
		}
	}
}

func mustApply(t *rapid.T, s *State, cmd Command, now time.Time) {
	evs, err := s.Decide(cmd, now)
	if err != nil {
		t.Fatal(err)
	}
	for _, ev := range evs {
		if err := s.Apply(ev); err != nil {
			t.Fatal(err)
		}
	}
}

func genCommand(t *rapid.T, s *State, mixed bool) Command {
	agent := rapid.SampledFrom(agents).Draw(t, "agent")
	pats := func(label string, min int) []string {
		return rapid.SliceOfN(rapid.SampledFrom(leasePats), min, 3).Draw(t, label)
	}
	leaseID := "L0"
	if s.Epoch > 0 {
		leaseID = fmt.Sprintf("L%d", rapid.Uint64Range(1, s.Epoch).Draw(t, "lease"))
	}
	wait := WaitMode(rapid.IntRange(0, 1).Draw(t, "wait"))
	human := rapid.IntRange(0, 9).Draw(t, "human") == 0
	shared := mixed && rapid.IntRange(0, 2).Draw(t, "shared") > 0
	switch rapid.IntRange(0, 11).Draw(t, "kind") {
	case 0, 1, 2:
		return Acquire{Agent: agent, Goal: "g", Paths: pats("paths", 1), NewPaths: pats("new", 0), HumanApproved: human, Wait: wait, Shared: shared}
	case 3:
		return Extend{Agent: agent, LeaseID: leaseID, Paths: pats("paths", 1), HumanApproved: human, Wait: wait, Shared: shared}
	case 4:
		return Release{Agent: agent, LeaseID: leaseID}
	case 5:
		return Freeze{Agent: agent, LeaseID: leaseID}
	case 6:
		return Settle{LeaseID: leaseID, To: rapid.SampledFrom([]Status{Active, Released}).Draw(t, "to")}
	case 7:
		return Touch{Agent: agent}
	case 8:
		return Reap{}
	case 9:
		return EditCheck{Agent: agent, Path: genPath(t, "edit")}
	case 10:
		via := rapid.SampledFrom([]WarnVia{WarnCall, WarnSubmit, WarnCommit}).Draw(t, "via")
		return WarnEdits{Agent: agent, Via: via, Paths: rapid.SliceOfNDistinct(rapid.SampledFrom(leasePats), 0, 3, rapid.ID[string]).Draw(t, "warned")}
	default:
		switch rapid.IntRange(0, 9).Draw(t, "other") {
		case 0, 1:
			return Start{}
		case 2, 3:
			return Serve{}
		case 4, 5:
			return Evict{LeaseID: leaseID, Reason: "operator"} // the human's controls (review E4)
		case 6: // the overlap warning: a few fingerprints, so repeats happen
			other := rapid.SampledFrom([]string{"a1", "a2", "(trunk)"}).Draw(t, "other")
			return WarnOverlap{Agent: agent, OverlapNote: OverlapNote{Other: other, Files: []string{"x.py"}, Via: "call", Print: rapid.SampledFrom([]string{"p1", "p2"}).Draw(t, "print")}}
		case 7:
			return Revoke{Agent: agent}
		}
		return EndWait{Agent: agent, Reason: string(Dropped)}
	}
}

// checkEvents asserts properties of one decision before it is applied.
func checkEvents(t *rapid.T, s *State, cmd Command, evs []Event, now time.Time) {
	epoch := s.Epoch
	for _, ev := range evs {
		switch ev.Type {
		case LeaseGranted, LeaseExtended:
			if ev.Lease.Epoch <= epoch {
				t.Fatalf("epoch did not increase: %d after %d", ev.Lease.Epoch, epoch)
			}
			epoch = ev.Lease.Epoch
			if old, ok := s.Leases[ev.Lease.ID]; ok && !old.Shared && ev.Lease.Shared {
				t.Fatalf("exclusive lease %s weakened to shared by %T", old.ID, cmd)
			}
			if _, served := cmd.(Serve); served {
				if w := s.Waits[ev.Lease.Agent]; ev.Ticket == 0 || w.Ticket != ev.Ticket {
					t.Fatalf("Serve granted %s to %s without its ticket", ev.Lease.ID, ev.Lease.Agent)
				}
			} else if ev.Lease.Agent != cmd.Actor() {
				t.Fatalf("%s for %s decided on behalf of %s", ev.Type, ev.Lease.Agent, cmd.Actor())
			} else { // a request with no ticket is behind every live ticket that blocks what it adds, except what its agent already holds as strongly
				added := minus(ev.Lease.Patterns(), s.Leases[ev.Lease.ID].Patterns())
				if old, ok := s.Leases[ev.Lease.ID]; ok && old.Shared && !ev.Lease.Shared {
					added = ev.Lease.Patterns() // made exclusive: all of it is new to others
				}
				for _, o := range s.Leases {
					if _, ext := cmd.(Extend); ext && o.Agent == ev.Lease.Agent && o.ID != ev.Lease.ID && o.Status == Active && o.Live(now) && (ev.Lease.Shared || !o.Shared) {
						added = slices.DeleteFunc(added, func(p string) bool { return within(o.Patterns(), p) })
					}
				}
				for a, w := range s.Waits {
					if pats, shared := s.claim(w); a != ev.Lease.Agent && w.Live(now) && blocks(ev.Lease.Shared, shared) && anyOverlap(pats, added) {
						t.Fatalf("%s granted %v past %s's ticket %d on %v", ev.Lease.Agent, added, a, w.Ticket, pats)
					}
				}
			}
			if n := len(ev.Lease.Patterns()); n > testPolicy.MaxPatterns {
				t.Fatalf("lease has %d patterns, cap is %d", n, testPolicy.MaxPatterns)
			}
			for _, p := range ev.Lease.Patterns() {
				if testPolicy.IsHot(p) {
					t.Fatalf("hot pattern %q granted", p)
				}
			}
		case LeaseReleased, LeaseFrozen, LeaseUnfrozen:
			l := s.Leases[ev.LeaseID]
			if _, queue := cmd.(Settle); !queue && l.Agent != cmd.Actor() {
				t.Fatalf("%s acted on %s's lease %s", cmd.Actor(), l.Agent, ev.LeaseID)
			}
			if ev.Type == LeaseReleased && l.Status == Frozen {
				if _, queue := cmd.(Settle); !queue {
					t.Fatalf("%s released frozen lease %s out from under its landing", cmd.Actor(), l.ID)
				}
			}
			if ev.Type == LeaseFrozen && !l.Live(now) {
				t.Fatalf("lapsed lease %s was frozen back to life", l.ID)
			}
		case LeaseRenewed:
			for _, id := range ev.LeaseIDs {
				if !s.Leases[id].Live(now) {
					t.Fatalf("lapsed lease %s was renewed back to life", id)
				}
			}
		case LeaseDenied:
			if ev.Denial.Reason == Deadlock && ev.Denial.Agent == "" {
				t.Fatal("deadlock denial without a named victim")
			}
		case DeadlockVictim:
			if _, ok := s.Waits[ev.Agent]; !ok {
				t.Fatalf("victim %s was not waiting", ev.Agent)
			}
			// The requester is in every cycle it closes, so a victim other
			// than the requester must hold a younger lease (review A5).
			if maxEpoch(s, ev.Agent, now) <= maxEpoch(s, cmd.Actor(), now) {
				t.Fatalf("victim %s is older than requester %s", ev.Agent, cmd.Actor())
			}
		case EditChecked:
			// Allowed means this agent can really edit it: a hot file, or its own live active lease.
			e := ev.Edit
			if l := s.Leases[e.LeaseID]; e.Allowed && e.Why == EditCovered && (l.Agent != cmd.Actor() || l.Status != Active || !l.Live(now) || !l.Covers(e.Path)) {
				t.Fatalf("edit of %s allowed under %+v", e.Path, l)
			}
			for _, b := range e.Blockers {
				if b.Agent == cmd.Actor() {
					t.Fatalf("%s named as blocking itself on %s", b.Agent, e.Path)
				}
			}
		case LeaseEvicted: // only the human's Evict, only an active lease: never one in the landing lane
			if _, ok := cmd.(Evict); !ok || s.Leases[ev.LeaseID].Status != Active || ev.Evicted == nil {
				t.Fatalf("%T evicted %+v", cmd, s.Leases[ev.LeaseID])
			}
		case AgentRevoked:
			if _, ok := cmd.(Revoke); !ok {
				t.Fatalf("%T revoked %s", cmd, ev.Agent)
			}
		case OverlapWarned: // told once: never the fingerprint the agent was last told about that side
			c, ok := cmd.(WarnOverlap)
			if !ok || ev.Agent != c.Agent || ev.Overlap == nil || s.Overlaps[c.Agent][c.TellKey()] == c.Print {
				t.Fatalf("%T told %s %+v again", cmd, ev.Agent, ev.Overlap)
			}
		case EditWarned, EditWarnCleared:
			if ev.Agent != cmd.Actor() {
				t.Fatalf("%s for %s decided on behalf of %s", ev.Type, ev.Agent, cmd.Actor())
			}
			if len(ev.Warned.Paths) == 0 {
				t.Fatalf("%s with no paths", ev.Type)
			}
			for _, p := range ev.Warned.Paths {
				seen, ok := ev.Warned.FirstSeen[p]
				if !ok {
					t.Fatalf("%s: no first detection for %s", ev.Type, p)
				}
				// A path that stays out of lease keeps the moment it was first seen.
				if was, held := s.Warned[ev.Agent][p]; held && !was.Equal(seen) {
					t.Fatalf("%s moved the first detection of %s from %v to %v", ev.Type, p, was, seen)
				}
			}
		case AgentRegistered, DaemonStarted, LeaseExpired, WaitStarted, WaitEnded, WorkspaceCreated, WorkspaceDestroyed, Exported, BaselineAccepted:
		}
	}
}

// checkState asserts the invariants that must hold between commands.
func checkState(t *rapid.T, s *State, now time.Time, monotonic bool) {
	var live []Lease
	for _, l := range s.Leases {
		if l.Status == Active && l.ExpiresAt.IsZero() && l.Live(now) {
			t.Fatalf("lease %s without expiry is live", l.ID)
		}
		if l.Status == Frozen && !l.Live(now.Add(1000*time.Hour)) {
			t.Fatalf("frozen lease %s is not live past its expiry", l.ID)
		}
		if l.Live(now) {
			live = append(live, l)
		}
	}
	for i, a := range live {
		for _, b := range live[i+1:] {
			if a.Agent == b.Agent {
				continue
			}
			if a.Shared && b.Shared {
				continue // the one way two agents may share a path
			}
			if anyOverlap(a.Patterns(), b.Patterns()) {
				t.Fatalf("live leases overlap with one exclusive: %s(%s, shared=%v) %v and %s(%s, shared=%v) %v", a.ID, a.Agent, a.Shared, a.Patterns(), b.ID, b.Agent, b.Shared, b.Patterns())
			}
			for _, x := range probePaths {
				if a.Covers(x) && b.Covers(x) {
					t.Fatalf("live leases %s and %s both cover %s", a.ID, b.ID, x)
				}
			}
		}
	}
	// With a monotonic clock the wait-for graph never holds a cycle that
	// is not already broken by a marked victim.
	if monotonic {
		for a, w := range s.Waits {
			if w.Victim || !w.Live(now) { // a lapsed ticket holds no place and has no edges
				continue
			}
			if want, shared := s.claim(w); s.cycle(a, want, shared, nil, now) != nil {
				c := s.cycle(a, want, shared, nil, now)
				t.Fatalf("wait-for cycle without a victim: %v", c)
			}
		}
	}
}

// TestWaitCyclesAlwaysBroken focuses on deadlock: three agents, three hub
// files, blocking requests only, a frozen clock. Every wait that would close
// a cycle must deny a victim, so the graph never holds an unbroken cycle.
func TestWaitCyclesAlwaysBroken(t *testing.T) {
	hubs := []string{"rich/console.py", "rich/table.py", "rich/progress.py"}
	rapid.Check(t, func(t *rapid.T) {
		s := NewState(testPolicy)
		for _, a := range agents {
			mustApply(t, s, Register{Agent: a, TokenSHA256: "h-" + a}, t0)
		}
		deadlocks := 0
		for range rapid.IntRange(1, 40).Draw(t, "steps") {
			agent := rapid.SampledFrom(agents).Draw(t, "agent")
			var cmd Command = Acquire{Agent: agent, Paths: []string{rapid.SampledFrom(hubs).Draw(t, "hub")}, Wait: StartWait}
			if rapid.IntRange(0, 5).Draw(t, "release") == 0 && s.Epoch > 0 {
				cmd = Release{Agent: agent, LeaseID: fmt.Sprintf("L%d", rapid.Uint64Range(1, s.Epoch).Draw(t, "lease"))}
			}
			evs, err := s.Decide(cmd, t0)
			if err != nil {
				continue
			}
			checkEvents(t, s, cmd, evs, t0)
			for _, ev := range evs {
				if ev.Type == DeadlockVictim || (ev.Type == LeaseDenied && ev.Denial.Reason == Deadlock) {
					deadlocks++
				}
				if err := s.Apply(ev); err != nil {
					t.Fatal(err)
				}
			}
			checkState(t, s, t0, true)
		}
		t.Log("deadlocks broken:", deadlocks)
	})
}

func maxEpoch(s *State, agent string, now time.Time) uint64 {
	var m uint64
	for _, l := range s.Leases {
		if l.Agent == agent && l.Live(now) && l.Epoch > m {
			m = l.Epoch
		}
	}
	return m
}
