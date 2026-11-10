package api

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

// Review E4: the operator's routes are the human's only; health needs no token and says
// nothing about agents; a revoked or expired token gets a 401 that says which; the holder
// of an evicted lease is told on its next call, the hook's included.
func TestOperatorRoutesAndWhatAgentsAreTold(t *testing.T) {
	h := newAPI(t)
	_, reg := call(t, h, "POST", "/v1/agents", testHuman, map[string]any{"Name": "bob"})
	bob := reg["token"].(string)
	_, reg = call(t, h, "POST", "/v1/agents", testHuman, map[string]any{"Name": "eve", "ttl": "1ns"})
	eve := reg["token"].(string)
	for _, p := range []string{"/v1/drain", "/v1/reload", "/v1/leases/L1/evict", "/v1/agents/bob/revoke", "/v1/gc", "/v1/baseline/accept"} {
		if code, _ := call(t, h, "POST", p, bob, map[string]any{"reason": "x"}); code != http.StatusForbidden {
			t.Errorf("an agent calling %s: %d, want 403", p, code)
		}
		if code, _ := call(t, h, "POST", p, "", map[string]any{"reason": "x"}); code != http.StatusUnauthorized {
			t.Errorf("no token on %s: %d, want 401", p, code)
		}
	}
	if code, _ := call(t, h, "GET", "/v1/baseline", bob, nil); code != http.StatusForbidden {
		t.Errorf("an agent reading the baseline: %d, want 403", code)
	}
	if code, _ := call(t, h, "POST", "/v1/baseline/accept", testHuman, map[string]any{"all": true, "reason": "x"}); code != http.StatusNotImplemented {
		t.Errorf("accept with no baseline store: %d, want 501", code)
	}
	code, health := call(t, h, "GET", "/v1/health", "", nil)
	if b, _ := json.Marshal(health); code != http.StatusOK || health["ok"] != true || strings.Contains(string(b), "bob") {
		t.Fatalf("health with no token: %d %s", code, b)
	}
	if code, out := call(t, h, "GET", "/v1/board", eve, nil); code != http.StatusUnauthorized || !strings.Contains(out["error"].(string), "eve expired") {
		t.Errorf("an expired token: %d %v", code, out)
	}

	_, res := call(t, h, "POST", "/v1/leases", bob, map[string]any{"goal": "g", "paths": []string{"a.py"}})
	id := res["lease"].(map[string]any)["id"].(string)
	if code, out := call(t, h, "POST", "/v1/leases/"+id+"/evict", testHuman, map[string]any{}); code != http.StatusBadRequest {
		t.Errorf("an eviction with no reason: %d %v", code, out)
	}
	if code, out := call(t, h, "POST", "/v1/leases/"+id+"/evict", testHuman, map[string]any{"reason": "looping"}); code != http.StatusOK {
		t.Fatalf("evict: %d %v", code, out)
	}
	for _, p := range []string{"/v1/activity?hook=1", "/v1/edits/check"} {
		req := httptest.NewRequest("POST", p, strings.NewReader(`{"path":"a.py"}`))
		req.Header.Set("Authorization", "Bearer "+bob)
		w := httptest.NewRecorder()
		h.ServeHTTP(w, req)
		if got := w.Header().Get(WarningHeader); !strings.Contains(got, `"reason":"looping"`) || !strings.Contains(got, id) {
			t.Errorf("%s: the holder is not told of the eviction: %q", p, got)
		}
	}
	if code, out := call(t, h, "POST", "/v1/drain", testHuman, nil); code != http.StatusOK || out["draining"] != true {
		t.Fatalf("drain: %d %v", code, out)
	}
	if code, out := call(t, h, "POST", "/v1/agents/bob/revoke", testHuman, nil); code != http.StatusOK || out["agent"] != "bob" {
		t.Fatalf("revoke: %d %v", code, out)
	}
	if code, out := call(t, h, "GET", "/v1/board", bob, nil); code != http.StatusUnauthorized || !strings.Contains(out["error"].(string), "bob was revoked") {
		t.Errorf("a revoked token: %d %v", code, out)
	}
}
