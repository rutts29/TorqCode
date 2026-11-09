package api

import (
	"context"
	"encoding/json"
	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/eventlog"
	"github.com/rutts29/fleet/internal/lease"
	"io"
	"log/slog"
	"net"
	"net/http"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// A client's idempotency key is bound to the request body as fleetd understood it:
// the same body replays (however it is spaced or ordered), another body is a 409.
func TestIdempotencyKeyIsBoundToTheRequestBody(t *testing.T) {
	h := newAPI(t)
	_, reg := call(t, h, "POST", "/v1/agents", testHuman, map[string]any{"Name": "bob"})
	bob, _ := reg["token"].(string)
	key := []string{"Idempotency-Key", "retry-1"}
	code, first := call(t, h, "POST", "/v1/leases", bob, map[string]any{"goal": "g", "paths": []string{"rich/a.py"}}, key...)
	if code != http.StatusOK || first["lease"] == nil {
		t.Fatalf("first: %d %v", code, first)
	}
	// The same request again: a replay of the first answer, one lease.
	code, again := call(t, h, "POST", "/v1/leases", bob, map[string]any{"paths": []string{"rich/a.py"}, "goal": "g"}, key...)
	if code != http.StatusOK || again["replayed"] != true || again["lease"].(map[string]any)["id"] != first["lease"].(map[string]any)["id"] {
		t.Fatalf("the same body must replay: %d %v", code, again)
	}
	// How long to wait is not what is asked for: a retried cut wait may shorten it.
	if code, w := call(t, h, "POST", "/v1/leases", bob, map[string]any{"goal": "g", "paths": []string{"rich/a.py"}, "wait": "2s"}, key...); code != http.StatusOK || w["replayed"] != true {
		t.Fatalf("a different wait must replay: %d %v", code, w)
	}
	// Another body under the same key: refused, and nothing ran.
	code, other := call(t, h, "POST", "/v1/leases", bob, map[string]any{"goal": "g", "paths": []string{"rich/b.py"}}, key...)
	if code != http.StatusConflict || !strings.Contains(other["error"].(string), "different request body") {
		t.Fatalf("another body under the same key: %d %v", code, other)
	}
	_, board := call(t, h, "GET", "/v1/board", bob, nil)
	if n := strings.Count(toJSON(t, board), `"rich/b.py"`); n != 0 {
		t.Fatalf("the refused request must not run: %s", toJSON(t, board))
	}
	// Another agent's key stays refused by name (review B5), whatever its body.
	_, reg2 := call(t, h, "POST", "/v1/agents", testHuman, map[string]any{"Name": "carol"})
	carol, _ := reg2["token"].(string)
	if code, _ := call(t, h, "POST", "/v1/leases", carol, map[string]any{"goal": "g", "paths": []string{"rich/z.py"}}, key...); code != http.StatusUnprocessableEntity {
		t.Fatalf("another agent under bob's key: %d, want 422", code)
	}
	// A key of its own is a new request; '~' is reserved for the body tag.
	if code, _ := call(t, h, "POST", "/v1/leases", bob, map[string]any{"goal": "g", "paths": []string{"rich/b.py"}}, "Idempotency-Key", "retry-2"); code != http.StatusOK {
		t.Fatalf("a new key: %d", code)
	}
	if code, _ := call(t, h, "POST", "/v1/leases", bob, map[string]any{"goal": "g", "paths": []string{"rich/c.py"}}, "Idempotency-Key", "a~b"); code != http.StatusBadRequest {
		t.Fatalf("'~' in a key: %d", code)
	}
}

func toJSON(t *testing.T, v any) string {
	t.Helper()
	b, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	return string(b)
}

// The Go client (the one the fleet CLI and the MCP server use) marshals the request itself, so a
// retry of one call under the same key sends the same body and replays.
func TestClientRetryReplays(t *testing.T) {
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
	sock := filepath.Join(t.TempDir(), "s")
	ln, err := net.Listen("unix", sock)
	if err != nil {
		t.Fatal(err)
	}
	srv := &http.Server{Handler: Handler(e, slog.New(slog.NewTextHandler(io.Discard, nil)), Options{HumanToken: testHuman}), ReadHeaderTimeout: time.Second}
	go func() { _ = srv.Serve(ln) }()
	t.Cleanup(func() { _ = srv.Close() })

	var reg RegisterResponse
	if _, err := NewClient(sock, testHuman).Call(ctx, "POST", "/v1/agents", engine.NewKey(), RegisterRequest{Name: "bob"}, &reg); err != nil {
		t.Fatal(err)
	}
	c := NewClient(sock, reg.Token)
	req := LeaseRequest{Goal: "g", Paths: []string{"rich/a.py"}, NewPaths: []string{"rich/new.py"}}
	var first, again engine.Result
	for i, out := range []*engine.Result{&first, &again} {
		if code, err := c.Call(ctx, "POST", "/v1/leases", "client-retry", req, out); err != nil || code != http.StatusOK {
			t.Fatalf("call %d: %d %v", i, code, err)
		}
	}
	if first.Lease == nil || !again.Replayed || again.Lease == nil || again.Lease.ID != first.Lease.ID {
		t.Fatalf("the retry must replay the first answer: %+v then %+v", first, again)
	}
}
