package engine

import (
	"context"
	"path/filepath"
	"reflect"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/lease"
)

// Decisions row 25: a retried acquire (or extend) whose lease has since died answers a
// not_active denial naming it, as a ticket wait does (review 0.1.0 F5), never the lease
// as it was granted. While the lease lives the retry answers exactly as the first call
// did. Three ways to die: a lapse with no lease_expired event yet, a release, a reaped expiry.
func TestReplayedGrantOfADeadLeaseIsNotActive(t *testing.T) {
	ctx := context.Background()
	clk := &reviewClock{t: time.Date(2026, 11, 10, 12, 0, 0, 0, time.UTC)}
	p := lease.DefaultPolicy()
	_, e := reviewOpen(t, filepath.Join(t.TempDir(), "events.db"), p, clk.now)
	if _, err := e.Do(ctx, NewKey(), lease.Register{Agent: "a1", TokenSHA256: "h"}, 0); err != nil {
		t.Fatal(err)
	}
	notActive := func(when string, res Result, id string, paths []string) {
		t.Helper()
		if !res.Replayed || res.Lease != nil || res.Denial == nil || res.Denial.Reason != lease.NotActive ||
			res.Denial.LeaseID != id || res.Denial.Agent != "a1" || len(res.Denial.Paths) != len(paths) {
			t.Fatalf("%s: a retry of the grant of %s answers %+v (denial %+v), want a not_active denial naming it", when, id, res, res.Denial)
		}
	}

	// 1. The TTL passes; no reap has run, so the log still says "granted".
	acq := lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{"a.py"}}
	first, err := e.Do(ctx, "K1", acq, 0)
	if err != nil || first.Lease == nil {
		t.Fatal(first, err)
	}
	if again, err := e.Do(ctx, "K1", acq, 0); err != nil || !again.Replayed || again.Lease == nil || !reflect.DeepEqual(again.Lease, first.Lease) || again.Denial != nil {
		t.Fatalf("a retry while the lease lives answers as the first call did: %+v %v", again, err)
	}
	clk.add(p.TTL + time.Second)
	again, err := e.Do(ctx, "K1", acq, 0)
	if err != nil {
		t.Fatal(err)
	}
	notActive("lapsed", again, first.Lease.ID, []string{"a.py"})

	// 2. Released.
	acq2 := lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{"b.py"}}
	l2, err := e.Do(ctx, "K2", acq2, 0)
	if err != nil || l2.Lease == nil {
		t.Fatal(l2, err)
	}
	if _, err := e.Do(ctx, NewKey(), lease.Release{Agent: "a1", LeaseID: l2.Lease.ID}, 0); err != nil {
		t.Fatal(err)
	}
	again, err = e.Do(ctx, "K2", acq2, 0)
	if err != nil {
		t.Fatal(err)
	}
	notActive("released", again, l2.Lease.ID, []string{"b.py"})

	// 3. An extend's retry after the lease expired and was reaped.
	acq3 := lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{"c.py"}}
	l3, err := e.Do(ctx, NewKey(), acq3, 0)
	if err != nil || l3.Lease == nil {
		t.Fatal(l3, err)
	}
	ext := lease.Extend{Agent: "a1", LeaseID: l3.Lease.ID, Paths: []string{"d.py"}}
	if x, err := e.Do(ctx, "K3", ext, 0); err != nil || x.Lease == nil {
		t.Fatal(x, err)
	}
	clk.add(p.TTL + time.Second)
	if _, err := e.Do(ctx, NewKey(), lease.Reap{}, 0); err != nil {
		t.Fatal(err)
	}
	again, err = e.Do(ctx, "K3", ext, 0)
	if err != nil {
		t.Fatal(err)
	}
	notActive("extend, reaped", again, l3.Lease.ID, []string{"c.py", "d.py"})
}
