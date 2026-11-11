package api

import (
	"context"
	"io"
	"log/slog"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/eventlog"
	"github.com/rutts29/fleet/internal/lease"
)

// ticket_wait: written by default, at least lease_wait, at most MaxTicketWait; a config
// from before it keeps working, its ticket waits at least the default.
func TestTicketWaitConfig(t *testing.T) {
	c := DefaultConfig()
	p, err := c.Policy(0)
	if err != nil || c.TicketWait != "10m0s" || p.TicketWait != 10*time.Minute || p.TicketCap() != 10*time.Minute || p.DefaultWait != time.Minute {
		t.Fatalf("default: %q -> %+v (%v)", c.TicketWait, p, err)
	}
	load := func(body string) (Config, lease.Policy, error) {
		dir := t.TempDir()
		if err := os.WriteFile(filepath.Join(dir, "config.json"), []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		c, err := LoadConfig(dir)
		if err != nil {
			return c, lease.Policy{}, err
		}
		p, err := c.Policy(0)
		return c, p, err
	}
	for body, want := range map[string]time.Duration{
		`{"lease_wait": "1m"}`:                       10 * time.Minute, // before ticket_wait: the default
		`{"lease_wait": "12m"}`:                      12 * time.Minute, // before ticket_wait, a long lease_wait: never shorter than it
		`{"lease_wait": "20m"}`:                      20 * time.Minute, // the MCP server's own cap still holds the call to 15m
		`{"lease_wait": "5s", "ticket_wait": "40s"}`: 40 * time.Second,
		`{"lease_wait": "5s", "ticket_wait": "5s"}`:  5 * time.Second,
		`{"lease_wait": "1m", "ticket_wait": "15m"}`: 15 * time.Minute,
	} {
		if c, p, err := load(body); err != nil || p.TicketCap() != want {
			t.Errorf("%s: ticket cap %v (%v, config %q), want %v", body, p.TicketCap(), err, c.TicketWait, want)
		}
	}
	for _, body := range []string{
		`{"lease_wait": "5s", "ticket_wait": "2s"}`,  // shorter than the first wait
		`{"lease_wait": "1m", "ticket_wait": "16m"}`, // past what the MCP server blocks
		`{"lease_wait": "1m", "ticket_wait": "soon"}`,
		`{"lease_wait": "1m", "ticket_wait": "-1m"}`,
	} {
		if _, _, err := load(body); err == nil || !strings.Contains(err.Error(), "ticket_wait") {
			t.Errorf("%s: want a ticket_wait error, got %v", body, err)
		}
	}
}

// The ticket route blocks up to ticket_wait, not the shorter acquire wait; a longer
// timeout is capped to it; status shows both.
func TestTicketRouteIsCappedAtTicketWait(t *testing.T) {
	ctx := context.Background()
	log, err := eventlog.Open(ctx, filepath.Join(t.TempDir(), "e.db"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = log.Close() })
	p := lease.DefaultPolicy()
	p.DefaultWait, p.TicketWait = 50*time.Millisecond, 600*time.Millisecond
	e, err := engine.Open(ctx, log, p, time.Now)
	if err != nil {
		t.Fatal(err)
	}
	h := Handler(e, slog.New(slog.NewTextHandler(io.Discard, nil)), Options{HumanToken: testHuman})
	tok := map[string]string{}
	for _, a := range []string{"h", "w"} {
		_, reg := call(t, h, "POST", "/v1/agents", testHuman, map[string]any{"Name": a})
		tok[a] = reg["token"].(string)
	}
	call(t, h, "POST", "/v1/leases", tok["h"], map[string]any{"paths": []string{"hub.py"}})
	start := time.Now()
	code, q := call(t, h, "POST", "/v1/leases", tok["w"], map[string]any{"paths": []string{"hub.py"}, "wait": "1h"})
	if took := time.Since(start); code != http.StatusConflict || took > 400*time.Millisecond {
		t.Fatalf("an acquire is capped at lease_wait (50ms): %d after %v %v", code, took, q)
	}
	for _, path := range []string{"/v1/leases/tickets/1/wait?timeout=1h", "/v1/leases/tickets/1/wait"} {
		start = time.Now()
		code, out := call(t, h, "GET", path, tok["w"], nil)
		took := time.Since(start)
		if d, _ := out["denial"].(map[string]any); code != http.StatusConflict || d["reason"] != string(lease.Queued) || took < 550*time.Millisecond || took > 3*time.Second {
			t.Errorf("%s: want still queued after ticket_wait (600ms), got %d after %v: %v", path, code, took, out)
		}
	}
	_, st := call(t, h, "GET", "/v1/status", tok["w"], nil)
	if st["lease_wait"] != "50ms" || st["ticket_wait"] != "600ms" {
		t.Errorf("status: lease_wait %v ticket_wait %v", st["lease_wait"], st["ticket_wait"])
	}
}
