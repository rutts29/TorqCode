package engine

import (
	"context"
	"path/filepath"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/eventlog"
	"github.com/rutts29/fleet/internal/lease"
)

// One wait on a ticket that lasts several lease TTLs keeps the agent present for its
// whole length, not only at its start: the ticket does not lapse under the reaper. The
// same silence without the wait does lapse it, so the test can fail.
func TestLongTicketWaitKeepsTheTicketLive(t *testing.T) {
	ctx := context.Background()
	log, err := eventlog.Open(ctx, filepath.Join(t.TempDir(), "e.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = log.Close() }()
	p := lease.DefaultPolicy()
	p.TTL, p.RenewStep, p.DefaultWait, p.TicketWait = 400*time.Millisecond, 100*time.Millisecond, 10*time.Millisecond, 2*time.Second
	e, err := Open(ctx, log, p, time.Now)
	if err != nil {
		t.Fatal(err)
	}
	register(t, e, "h", "w", "s")
	if _, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "h", Paths: []string{"hub.py"}}, 0); err != nil {
		t.Fatal(err)
	}
	stop := make(chan struct{})
	defer close(stop)
	go func() { // the holder keeps working, and reaps as fleetd's reaper would
		for {
			select {
			case <-stop:
				return
			case <-time.After(50 * time.Millisecond):
				_, _ = e.Do(ctx, NewKey(), lease.Touch{Agent: "h"}, 0)
				_, _ = e.Do(ctx, NewKey(), lease.Reap{}, 0)
			}
		}
	}()
	queue := func(agent string) uint64 {
		res, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: agent, Paths: []string{"hub.py"}}, time.Millisecond)
		if err != nil || res.Denial == nil || res.Denial.Reason != lease.Queued {
			t.Fatalf("%s queued: %+v %v", agent, res, err)
		}
		return res.Denial.Ticket
	}
	tw, ts := queue("w"), queue("s")
	start := time.Now()
	res, err := e.WaitTicket(ctx, "w", tw, 1500*time.Millisecond) // almost four TTLs in one call
	if err != nil || res.Denial == nil || res.Denial.Reason != lease.Queued || res.Denial.Ticket != tw || time.Since(start) < 1400*time.Millisecond {
		t.Fatalf("after a wait of %v: %+v %v", time.Since(start), res, err)
	}
	var wLive, sThere bool
	e.View(func(st *State, now time.Time, _ int64) {
		w, ok := st.Lease.Waits["w"]
		wLive = ok && w.Live(now)
		_, sThere = st.Lease.Waits["s"]
	})
	if !wLive {
		t.Error("the waiting agent's ticket lapsed during its own wait")
	}
	if sThere {
		t.Errorf("control: the silent agent's ticket %d should have lapsed in the same time", ts)
	}
}
