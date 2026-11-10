package api

// Core review for 0.1.0 (reviews/adversarial-0.1.0/core/findings.md) F4, F5 and F6, at the API.

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/eventlog"
	"github.com/rutts29/fleet/internal/lease"
)

func crAPI(t *testing.T, p lease.Policy) (http.Handler, *engine.Engine) {
	t.Helper()
	ctx := context.Background()
	log, err := eventlog.Open(ctx, filepath.Join(t.TempDir(), "e.db"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = log.Close() })
	e, err := engine.Open(ctx, log, p, time.Now)
	if err != nil {
		t.Fatal(err)
	}
	return Handler(e, slog.New(slog.NewTextHandler(io.Discard, nil)), Options{HumanToken: testHuman}), e
}

func crLeaseStatus(e *engine.Engine, id string) (st lease.Status, paths []string) {
	e.View(func(s *engine.State, _ time.Time, _ int64) {
		l := s.Lease.Leases[id]
		st, paths = l.Status, l.Patterns()
	})
	return st, paths
}

// F4: one key on two lease ids is a reused key (409), not a replay of the first call's
// answer; the second lease is untouched. Before the fix it was 200 with the first lease.
func TestKeyIsBoundToTheRoute(t *testing.T) {
	h, e := crAPI(t, lease.DefaultPolicy())
	_, reg := call(t, h, "POST", "/v1/agents", testHuman, map[string]any{"Name": "bob"})
	bob, _ := reg["token"].(string)
	acq := func(p string) string {
		t.Helper()
		_, out := call(t, h, "POST", "/v1/leases", bob, map[string]any{"goal": "g", "paths": []string{p}})
		return out["lease"].(map[string]any)["id"].(string)
	}
	la, lb, lc, ld := acq("a.py"), acq("b.py"), acq("c.py"), acq("d.py")
	if code, _ := call(t, h, "POST", "/v1/leases/"+la+"/release", bob, nil, "Idempotency-Key", "K-release"); code != http.StatusOK {
		t.Fatalf("first release: %d", code)
	}
	code, out := call(t, h, "POST", "/v1/leases/"+lb+"/release", bob, nil, "Idempotency-Key", "K-release")
	if code != http.StatusConflict || !strings.Contains(out["error"].(string), "already used") {
		t.Fatalf("release of %s under %s's key: %d %v", lb, la, code, out)
	}
	if st, _ := crLeaseStatus(e, lb); st != lease.Active {
		t.Fatalf("%s should be untouched, is %s", lb, st)
	}
	// The same release again under its key still replays.
	if code, out := call(t, h, "POST", "/v1/leases/"+la+"/release", bob, nil, "Idempotency-Key", "K-release"); code != http.StatusOK || out["replayed"] != true {
		t.Fatalf("a retry of the first release: %d %v", code, out)
	}
	body := map[string]any{"paths": []string{"e.py"}}
	if code, _ := call(t, h, "POST", "/v1/leases/"+lc+"/extend", bob, body, "Idempotency-Key", "K-extend"); code != http.StatusOK {
		t.Fatalf("first extend: %d", code)
	}
	if code, _ := call(t, h, "POST", "/v1/leases/"+ld+"/extend", bob, body, "Idempotency-Key", "K-extend"); code != http.StatusConflict {
		t.Fatalf("extend of %s under %s's key: %d", ld, lc, code)
	}
	if _, paths := crLeaseStatus(e, ld); strings.Join(paths, ",") != "d.py" {
		t.Fatalf("%s should be unchanged, holds %v", ld, paths)
	}
	// A key used before the route was in the tag (its rows carry the body-only tag) replays as
	// it did then: a retry across the upgrade is answered, not refused.
	canon, err := canonicalBody(&LeaseRequest{})
	if err != nil {
		t.Fatal(err)
	}
	sum := sha256.Sum256(canon)
	if _, err := e.Do(context.Background(), "K-old~"+hex.EncodeToString(sum[:8]), lease.Release{Agent: "bob", LeaseID: lb}, 0); err != nil {
		t.Fatal(err)
	}
	if code, out := call(t, h, "POST", "/v1/leases/"+lb+"/release", bob, nil, "Idempotency-Key", "K-old"); code != http.StatusOK || out["replayed"] != true {
		t.Fatalf("a retry across the upgrade: %d %v", code, out)
	}
}

// F6: a key with a byte outside printable ASCII is refused up front (400). Before the fix a
// non-ASCII key was accepted and its identical retry was a 409.
func TestKeyMustBePrintableASCII(t *testing.T) {
	h, _ := crAPI(t, lease.DefaultPolicy())
	_, reg := call(t, h, "POST", "/v1/agents", testHuman, map[string]any{"Name": "bob"})
	bob, _ := reg["token"].(string)
	body := map[string]any{"goal": "g", "paths": []string{"u.py"}}
	for _, k := range []string{"clé-1", "a\tb", "a\x7fb", "a\x01b", "\xff"} {
		code, out := call(t, h, "POST", "/v1/leases", bob, body, "Idempotency-Key", k)
		if code != http.StatusBadRequest || !strings.Contains(out["error"].(string), "printable ASCII") {
			t.Errorf("key %q: %d %v", k, code, out)
		}
	}
	if code, out := call(t, h, "POST", "/v1/leases", bob, body, "Idempotency-Key", "cle-1"); code != http.StatusOK {
		t.Fatalf("ASCII key: %d %v", code, out)
	}
	if code, out := call(t, h, "POST", "/v1/leases", bob, body, "Idempotency-Key", "cle-1"); code != http.StatusOK || out["replayed"] != true {
		t.Fatalf("the ASCII key's retry replays: %v", out)
	}
}

// F5: a wait on a ticket whose lease has since lapsed is a 409 that names the lease as not
// active, not a 200 "granted". The grace of a served ticket is two renew steps: 100 ms here.
func TestTicketWaitOnADeadGrantIsNotActive(t *testing.T) {
	p := lease.DefaultPolicy()
	p.RenewStep = 50 * time.Millisecond
	h, _ := crAPI(t, p)
	tok := map[string]string{}
	for _, a := range []string{"a1", "a2"} {
		_, reg := call(t, h, "POST", "/v1/agents", testHuman, map[string]any{"Name": a})
		tok[a], _ = reg["token"].(string)
	}
	_, out := call(t, h, "POST", "/v1/leases", tok["a1"], map[string]any{"goal": "g", "paths": []string{"hub.py"}})
	l1 := out["lease"].(map[string]any)["id"].(string)
	code, out := call(t, h, "POST", "/v1/leases", tok["a2"], map[string]any{"goal": "g", "paths": []string{"hub.py"}, "wait": "1ms"})
	if code != http.StatusConflict || out["denial"].(map[string]any)["reason"] != "queued" {
		t.Fatalf("a ticket: %d %v", code, out)
	}
	ticket := out["denial"].(map[string]any)["ticket"].(float64)
	if code, _ := call(t, h, "POST", "/v1/leases/"+l1+"/release", tok["a1"], nil); code != http.StatusOK {
		t.Fatal("release")
	}
	time.Sleep(300 * time.Millisecond) // the grant's grace passes with a2 away
	code, out = call(t, h, "GET", fmt.Sprintf("/v1/leases/tickets/%d/wait?timeout=1s", int(ticket)), tok["a2"], nil)
	d, _ := out["denial"].(map[string]any)
	if code != http.StatusConflict || d == nil || d["reason"] != string(lease.NotActive) || d["lease_id"] != "L2" || out["lease"] != nil {
		t.Fatalf("a wait on a dead grant: %d %v", code, out)
	}
}
