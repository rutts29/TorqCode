package api

import (
	"net/http"
	"testing"

	"github.com/rutts29/fleet/internal/lease"
)

// Decisions row 25, at the API: a retried acquire under its key while the lease lives is the
// first answer (200, the lease); after the lease died it is a 409 naming the lease as
// not active, as a ticket wait on a dead grant is (F5), with no lease in the body.
func TestRetriedAcquireOfADeadLeaseIsNotActive(t *testing.T) {
	h, _ := crAPI(t, lease.DefaultPolicy())
	_, reg := call(t, h, "POST", "/v1/agents", testHuman, map[string]any{"Name": "a1"})
	tok, _ := reg["token"].(string)
	body := map[string]any{"goal": "g", "paths": []string{"a.py"}}
	code, out := call(t, h, "POST", "/v1/leases", tok, body, "Idempotency-Key", "acq-1")
	if code != http.StatusOK {
		t.Fatalf("grant: %d %v", code, out)
	}
	id := out["lease"].(map[string]any)["id"].(string)
	if code, out := call(t, h, "POST", "/v1/leases", tok, body, "Idempotency-Key", "acq-1"); code != http.StatusOK || out["replayed"] != true || out["lease"].(map[string]any)["id"] != id {
		t.Fatalf("a retry while the lease lives: %d %v", code, out)
	}
	if code, _ := call(t, h, "POST", "/v1/leases/"+id+"/release", tok, nil); code != http.StatusOK {
		t.Fatal("release")
	}
	code, out = call(t, h, "POST", "/v1/leases", tok, body, "Idempotency-Key", "acq-1")
	d, _ := out["denial"].(map[string]any)
	if code != http.StatusConflict || out["replayed"] != true || d == nil || d["reason"] != string(lease.NotActive) || d["lease_id"] != id || out["lease"] != nil {
		t.Fatalf("a retry after the lease died: %d %v", code, out)
	}
}
