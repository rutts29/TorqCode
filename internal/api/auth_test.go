package api

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/eventlog"
	"github.com/rutts29/fleet/internal/lease"
)

const testHuman = "the-human-token"

func newAPI(t *testing.T) http.Handler {
	t.Helper()
	ctx := context.Background()
	log, err := eventlog.Open(ctx, filepath.Join(t.TempDir(), "e.db"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = log.Close() })
	e, err := engine.Open(ctx, log, lease.DefaultPolicy(), time.Now)
	if err != nil {
		t.Fatal(err)
	}
	return Handler(e, slog.New(slog.NewTextHandler(io.Discard, nil)), Options{HumanToken: testHuman})
}

func call(t *testing.T, h http.Handler, method, path, token string, body any, hdr ...string) (int, map[string]any) {
	t.Helper()
	var r io.Reader
	if body != nil {
		b, _ := json.Marshal(body)
		r = strings.NewReader(string(b))
	}
	req := httptest.NewRequest(method, path, r)
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	for i := 0; i+1 < len(hdr); i += 2 {
		req.Header.Set(hdr[i], hdr[i+1])
	}
	w := httptest.NewRecorder()
	h.ServeHTTP(w, req)
	var out map[string]any
	_ = json.Unmarshal(w.Body.Bytes(), &out)
	return w.Code, out
}

// Review A, F2 and F3: no actor without a token; only the human's token registers
// agents and does the human-only things; human_approved comes from the human's
// token, never from the request body.
func TestEveryCallNeedsATokenAndHumanThingsNeedTheHuman(t *testing.T) {
	h := newAPI(t)
	for _, c := range []struct{ method, path string }{
		{"POST", "/v1/agents"}, {"GET", "/v1/board"}, {"GET", "/v1/status"}, {"GET", "/v1/events"},
		{"POST", "/v1/queue/resume"}, {"POST", "/v1/land/J1/approve"}, {"POST", "/v1/leases"},
	} {
		if code, _ := call(t, h, c.method, c.path, "", map[string]any{"Name": "mallory"}); code != http.StatusUnauthorized {
			t.Errorf("%s %s with no token: %d, want 401", c.method, c.path, code)
		}
	}
	code, reg := call(t, h, "POST", "/v1/agents", testHuman, map[string]any{"Name": "bob"})
	bob, _ := reg["token"].(string)
	if code != http.StatusOK || bob == "" {
		t.Fatalf("the human registers bob: %d %v", code, reg)
	}
	if code, _ := call(t, h, "POST", "/v1/agents", bob, map[string]any{"Name": "mallory"}); code != http.StatusForbidden {
		t.Errorf("an agent minting an identity: %d, want 403", code)
	}
	if code, _ := call(t, h, "POST", "/v1/queue/pause", bob, nil); code != http.StatusForbidden {
		t.Errorf("an agent pausing the lane: %d, want 403", code)
	}
	if code, _ := call(t, h, "POST", "/v1/leases", testHuman, map[string]any{"paths": []string{"a.py"}}); code != http.StatusForbidden {
		t.Errorf("the human taking a lease as nobody: %d, want 403", code)
	}
	if code, out := call(t, h, "POST", "/v1/leases", bob, map[string]any{"paths": []string{"**"}, "human_approved": true}); code != http.StatusConflict || out["denial"].(map[string]any)["reason"] != string(lease.RootGlob) {
		t.Errorf("human_approved in the body is ignored: %d %v", code, out)
	}
	if code, out := call(t, h, "POST", "/v1/leases", bob, map[string]any{"paths": []string{"**"}}, HumanHeader, bob); code != http.StatusConflict {
		t.Errorf("an agent's own token is no approval: %d %v", code, out)
	}
	if code, out := call(t, h, "POST", "/v1/leases", bob, map[string]any{"paths": []string{"**"}}, HumanHeader, testHuman); code != http.StatusOK {
		t.Errorf("the human's token approves a root glob: %d %v", code, out)
	}
	if code, _ := call(t, h, "GET", "/v1/board", testHuman, nil); code != http.StatusOK {
		t.Errorf("the human reads the board: %d", code)
	}
}

// Review F: a queued request answers at once with its ticket; one blocking call on
// the ticket returns the grant when the holder releases, and a dropped ticket says so.
func TestTicketRoutes(t *testing.T) {
	h := newAPI(t)
	tok := map[string]string{}
	for _, a := range []string{"h", "w"} {
		_, reg := call(t, h, "POST", "/v1/agents", testHuman, map[string]any{"Name": a})
		tok[a] = reg["token"].(string)
	}
	_, held := call(t, h, "POST", "/v1/leases", tok["h"], map[string]any{"paths": []string{"hub.py"}})
	code, q := call(t, h, "POST", "/v1/leases", tok["w"], map[string]any{"paths": []string{"hub.py"}, "wait": "1ms"})
	d, _ := q["denial"].(map[string]any)
	if code != http.StatusConflict || d["reason"] != string(lease.Queued) || d["ticket"] != float64(1) || d["position"] != float64(1) {
		t.Fatalf("queued with its ticket: %d %v", code, q)
	}
	done := make(chan map[string]any, 1)
	go func() {
		code, out := call(t, h, "GET", "/v1/leases/tickets/1/wait?timeout=1m", tok["w"], nil)
		out["code"] = float64(code)
		done <- out
	}()
	time.Sleep(50 * time.Millisecond)
	id := held["lease"].(map[string]any)["id"].(string)
	call(t, h, "POST", "/v1/leases/"+id+"/release", tok["h"], nil)
	if out := <-done; out["code"] != float64(http.StatusOK) || out["lease"].(map[string]any)["agent"] != "w" {
		t.Fatalf("the ticket call returns the grant: %v", out)
	}
	call(t, h, "POST", "/v1/leases", tok["h"], map[string]any{"paths": []string{"hub.py"}, "wait": "1ms"})
	if code, out := call(t, h, "POST", "/v1/leases/tickets/2/drop", tok["h"], nil); code != http.StatusOK || out["denial"].(map[string]any)["reason"] != string(lease.Dropped) {
		t.Fatalf("drop: %d %v", code, out)
	}
	if code, _ := call(t, h, "GET", "/v1/leases/tickets/2/wait", tok["w"], nil); code != http.StatusNotFound {
		t.Fatalf("another agent's ticket: %d", code)
	}
}

// fleet export's record: the human's call only, one exported event with actor human.
func TestExportIsRecordedForTheHumanOnly(t *testing.T) {
	h := newAPI(t)
	_, reg := call(t, h, "POST", "/v1/agents", testHuman, map[string]any{"Name": "bob"})
	body := map[string]any{"sha": strings.Repeat("a", 40), "branch": "review/fleet-1", "remote": "origin"}
	if code, _ := call(t, h, "POST", "/v1/exports", reg["token"].(string), body); code != http.StatusForbidden {
		t.Errorf("an agent recording an export: %d, want 403", code)
	}
	if code, _ := call(t, h, "POST", "/v1/exports", "", body); code != http.StatusUnauthorized {
		t.Errorf("no token: %d, want 401", code)
	}
	if code, out := call(t, h, "POST", "/v1/exports", testHuman, body); code != http.StatusOK {
		t.Fatalf("the human: %d %v", code, out)
	}
	req := httptest.NewRequest("GET", "/v1/events", nil)
	req.Header.Set("Authorization", "Bearer "+testHuman)
	w := httptest.NewRecorder()
	h.ServeHTTP(w, req)
	var evs []eventlog.Event
	if err := json.Unmarshal(w.Body.Bytes(), &evs); err != nil {
		t.Fatal(err)
	}
	var got []eventlog.Event
	for _, ev := range evs {
		if ev.Type == string(lease.Exported) {
			got = append(got, ev)
		}
	}
	var p struct{ SHA, Branch, Remote string }
	if len(got) != 1 || got[0].Actor != "human" || got[0].SchemaVersion != engine.SchemaVersion || json.Unmarshal(got[0].Payload, &p) != nil ||
		p.SHA != body["sha"] || p.Branch != "review/fleet-1" || p.Remote != "origin" {
		t.Fatalf("want one exported event by human with sha/branch/remote: %+v %+v", got, p)
	}
}
