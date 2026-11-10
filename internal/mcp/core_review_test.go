package mcp

import (
	"strings"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/lease"
)

// Core review for 0.1.0 F5: lease_wait on a ticket whose grant has since lapsed tells the
// agent the lease is not active, not "Lease held. Edit inside it". The grace of a served
// ticket is two renew steps: 100 ms here.
func TestLeaseWaitOnADeadGrantSaysNotActive(t *testing.T) {
	p := lease.DefaultPolicy()
	p.RenewStep = 50 * time.Millisecond
	r := newRigWith(t, p)
	a1, a2 := r.session(r.agent("a1"), noSync), r.session(r.agent("a2"), noSync)
	if data, bad := a1.call("lease_acquire", map[string]any{"goal": "g", "paths": []string{"hub.py"}}); bad || data["lease_id"] != "L1" {
		t.Fatalf("grant: %v", data)
	}
	data, bad := a2.call("lease_acquire", map[string]any{"goal": "g", "paths": []string{"hub.py"}, "wait_seconds": 1})
	if !bad || data["ticket"] == nil {
		t.Fatalf("a ticket: %v", data)
	}
	ticket := data["ticket"]
	if _, bad := a1.call("lease_release", map[string]any{"lease_id": "L1"}); bad {
		t.Fatal("release")
	}
	time.Sleep(300 * time.Millisecond) // the grant's grace passes with a2 away
	data, bad = a2.call("lease_wait", map[string]any{"ticket": ticket, "wait_seconds": 1})
	next, _ := data["next"].(string)
	if !bad || data["denied"] != string(lease.NotActive) || data["lease_id"] != "L2" || strings.Contains(next, "held") || !strings.Contains(next, "not active") {
		t.Fatalf("lease_wait on a dead grant: %v", data)
	}
}
