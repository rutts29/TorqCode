package engine

import (
	"context"
	"errors"
	"path/filepath"
	"reflect"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
)

// The human's operations (review E1, E4) through the real engine and a real log: what each
// does, what the agent is told, and that a restart replays to the same state.
func TestOperationsAreEventsAndReplay(t *testing.T) {
	ctx := context.Background()
	path := filepath.Join(t.TempDir(), "events.db")
	clk := &reviewClock{t: time.Date(2026, 11, 9, 12, 0, 0, 0, time.UTC)}
	log, e := reviewOpen(t, path, reviewPolicy(), clk.now)
	do := func(cmd lease.Command) Result {
		t.Helper()
		res, err := e.Do(ctx, NewKey(), cmd, 0)
		if err != nil {
			t.Fatalf("%#v: %v", cmd, err)
		}
		return res
	}
	do(lease.Register{Agent: "a", TokenSHA256: "ha"})
	do(lease.Register{Agent: "b", TokenSHA256: "hb"})
	do(lease.Register{Agent: "c", TokenSHA256: "hc", TTL: time.Hour})
	do(queue.ObserveTrunk{Tip: "t0"})
	l1 := do(lease.Acquire{Agent: "a", Goal: "g", Paths: []string{"x.py"}}).Lease
	l2 := do(lease.Acquire{Agent: "a", Goal: "g", Paths: []string{"y.py"}}).Lease

	// b queues for x.py; the eviction of a's lease frees it and serves b's ticket.
	queue1 := func(cmd lease.Command) Result { // take a ticket and return at once
		t.Helper()
		res, err := e.exec(ctx, NewKey(), withWait(cmd, lease.StartWait))
		if err != nil {
			t.Fatal(err)
		}
		return res
	}
	q := queue1(lease.Acquire{Agent: "b", Goal: "g", Paths: []string{"x.py"}})
	if q.Denial == nil || q.Denial.Reason != lease.Queued {
		t.Fatalf("b should queue: %+v", q)
	}
	var since time.Time
	e.View(func(s *State, _ time.Time, _ int64) { since = s.Lease.Waits["b"].Since })
	if since.Before(clk.now()) || since.After(clk.now().Add(time.Second)) { // daemon time runs on from the fake clock's reading
		t.Fatalf("ticket start %v, want about %v", since, clk.now())
	}
	clk.add(time.Minute)
	ev := do(lease.Evict{LeaseID: l1.ID, Reason: "hung"})
	if ev.Lease.Status != lease.Evicted || ev.Lease.Epoch <= l2.Epoch || ev.Lease.Evicted.Reason != "hung" {
		t.Fatalf("evicted lease: %+v", ev.Lease)
	}
	e.View(func(s *State, now time.Time, _ int64) {
		if got := s.Lease.Evicted["a"]; !reflect.DeepEqual(got, []string{l1.ID}) {
			t.Fatalf("a's notice: %v", got)
		}
		if _, waiting := s.Lease.Waits["b"]; waiting || len(s.Lease.LiveOf("b", now)) != 1 {
			t.Fatal("b's ticket was not served when the eviction freed x.py")
		}
	})
	// The holder's late calls on the evicted lease are told who and why.
	for _, cmd := range []lease.Command{lease.Extend{Agent: "a", LeaseID: l1.ID, Paths: []string{"z.py"}}, lease.Release{Agent: "a", LeaseID: l1.ID},
		queue.Submit{Agent: "a", LeaseID: l1.ID, Workspace: "/w", Candidate: "c1"}} {
		res := do(cmd)
		if res.Denial == nil || res.Denial.Reason != lease.EvictedReason || res.Denial.Evicted == nil || res.Denial.Evicted.Reason != "hung" {
			t.Fatalf("%T on an evicted lease: %+v", cmd, res.Denial)
		}
	}
	// A frozen lease is past the fence: refused, never half-done.
	do(queue.Submit{Agent: "a", LeaseID: l2.ID, Workspace: "/w", Candidate: "c2"})
	if _, err := e.Do(ctx, NewKey(), lease.Evict{LeaseID: l2.ID, Reason: "x"}, 0); !errors.Is(err, lease.ErrNotEvictable) {
		t.Fatalf("evicting a frozen lease: %v", err)
	}
	// Drain: a new submit is refused, the job it has is not; a restart ends the drain.
	do(queue.Drain{On: true, By: "human"})
	l3 := do(lease.Acquire{Agent: "b", Goal: "g", Paths: []string{"w.py"}}).Lease
	if _, err := e.Do(ctx, NewKey(), queue.Submit{Agent: "b", LeaseID: l3.ID, Workspace: "/w", Candidate: "c3"}, 0); !errors.Is(err, queue.ErrDraining) {
		t.Fatalf("submit while draining: %v", err)
	}
	if res := do(queue.Submit{Agent: "a", LeaseID: l2.ID, Workspace: "/w", Candidate: "c2"}); res.Job == nil {
		t.Fatal("the job fleetd already has must still answer while draining")
	}
	e.View(func(s *State, now time.Time, _ int64) {
		if l := s.Lease.Leases[l3.ID]; l.Status != lease.Active || !l.Live(now) {
			t.Fatalf("a refused submit froze the lease: %+v", l)
		}
	})
	// Revoke: b's calls stop, its leases stay to run out, its ticket goes.
	queue1(lease.Acquire{Agent: "b", Goal: "g", Paths: []string{"y.py"}})
	do(lease.Revoke{Agent: "b"})
	if _, err := e.Do(ctx, NewKey(), lease.Touch{Agent: "b"}, 0); !errors.Is(err, lease.ErrTokenEnded) {
		t.Fatalf("a revoked agent's call: %v", err)
	}
	e.View(func(s *State, now time.Time, _ int64) {
		if _, waiting := s.Lease.Waits["b"]; waiting || len(s.Lease.LiveOf("b", now)) != 2 {
			t.Fatal("revoke should end b's ticket and leave its two leases")
		}
	})
	// Expiry: c works for an hour, then not.
	do(lease.Touch{Agent: "c"})
	clk.add(time.Hour)
	if _, err := e.Do(ctx, NewKey(), lease.Touch{Agent: "c"}, 0); !errors.Is(err, lease.ErrTokenEnded) {
		t.Fatalf("an expired agent's call: %v", err)
	}

	// kill and restart: the replay equals the live state, and the start ends the drain.
	var live *State
	e.View(func(s *State, _ time.Time, _ int64) { live = s })
	replayed, _, _, err := Replay(ctx, log, reviewPolicy())
	if err != nil || !reflect.DeepEqual(live, replayed) {
		t.Fatalf("replay differs from live (err %v)", err)
	}
	if err := log.Close(); err != nil {
		t.Fatal(err)
	}
	log, e = reviewOpen(t, path, reviewPolicy(), clk.now)
	defer func() { _ = log.Close() }()
	e.View(func(s *State, _ time.Time, _ int64) {
		if s.Queue.Draining || s.Lease.Leases[l1.ID].Status != lease.Evicted || s.Lease.Tokens["b"].Ended(clk.now()) != lease.TokenRevoked ||
			s.Lease.Tokens["c"].Ended(clk.now()) != lease.TokenExpired {
			t.Fatal("after a restart: drain must be over, the eviction and the token ends kept")
		}
	})
}
