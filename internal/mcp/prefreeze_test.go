package mcp

import (
	"context"
	"strings"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/api"
	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/lease"
)

// Decisions row 25, the sentence: lease_acquire mints a new key per tool call, so no tool
// call replays one; a retry under a key happens in the client (fleetd restarting). The
// denial fleetd returns for that retry, once the lease died, reads as lease_acquire would
// say it: not active, never "held".
func TestRetriedAcquireOfADeadLeaseSaysNotActive(t *testing.T) {
	r := newRig(t)
	c := r.agent("a1")
	ctx := context.Background()
	req := api.LeaseRequest{Goal: "g", Paths: []string{"a.py"}}
	var first, again engine.Result
	if _, err := c.Call(ctx, "POST", "/v1/leases", "acq-1", req, &first); err != nil || first.Lease == nil {
		t.Fatal(first, err)
	}
	if _, err := c.Call(ctx, "POST", "/v1/leases/"+first.Lease.ID+"/release", engine.NewKey(), nil, nil); err != nil {
		t.Fatal(err)
	}
	if _, err := c.Call(ctx, "POST", "/v1/leases", "acq-1", req, &again); err != nil || !again.Replayed || again.Denial == nil {
		t.Fatalf("the retry: %+v %v", again, err)
	}
	a := denied(*again.Denial, "lease_acquire", nil, time.Now())
	if !a.bad || a.data["denied"] != lease.NotActive || a.data["lease_id"] != first.Lease.ID || strings.Contains(a.next, "held") || !strings.Contains(a.next, "not active") {
		t.Fatalf("lease_acquire's answer to that denial: %v %q", a.data, a.next)
	}
}
