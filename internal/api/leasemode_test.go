package api

import (
	"context"
	"io"
	"log/slog"
	"net/http"
	"os"
	"path/filepath"
	"sync/atomic"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/eventlog"
	"github.com/rutts29/fleet/internal/lease"
)

// lease_mode: a new config is shared; a config.json written before the key stays
// exclusive, as fleet was; a value that is neither is refused.
func TestLeaseModeConfig(t *testing.T) {
	if m, err := DefaultConfig().Mode(); err != nil || m != LeaseShared {
		t.Fatalf("a new config (fleet init) must be shared: %q %v", m, err)
	}
	load := func(body string) (string, error) {
		dir := t.TempDir()
		if body != "" {
			if err := os.WriteFile(filepath.Join(dir, "config.json"), []byte(body), 0o600); err != nil {
				t.Fatal(err)
			}
		}
		c, err := LoadConfig(dir)
		if err != nil {
			return "", err
		}
		return c.Mode()
	}
	for body, want := range map[string]string{
		"":                            LeaseShared, // no file: the defaults
		`{"lease_wait": "1m"}`:        LeaseExclusive,
		`{"lease_mode": "shared"}`:    LeaseShared,
		`{"lease_mode": "exclusive"}`: LeaseExclusive,
	} {
		if got, err := load(body); err != nil || got != want {
			t.Errorf("%q: mode %q (%v), want %q", body, got, err, want)
		}
	}
	if _, err := load(`{"lease_mode": "optimistic"}`); err == nil {
		t.Error("an unknown lease_mode must be refused")
	}
}

// The request's mode: shared only under lease_mode shared and without exclusive.
func TestRequestMode(t *testing.T) {
	for _, c := range []struct {
		mode      func() string
		exclusive bool
		want      bool
	}{
		{nil, false, false},
		{func() string { return LeaseExclusive }, false, false},
		{func() string { return LeaseShared }, false, true},
		{func() string { return LeaseShared }, true, false},
	} {
		s := &server{opts: Options{LeaseMode: c.mode}}
		if got := s.shared(LeaseRequest{Exclusive: c.exclusive}); got != c.want {
			t.Errorf("mode set %v, exclusive %v: shared %v, want %v", c.mode != nil, c.exclusive, got, c.want)
		}
	}
}

// A reload to lease_mode exclusive changes new requests, not held leases (review
// 2026-11-12 #3): an extend of a shared lease adding one free file stays shared and
// is granted while another agent shares its old file; a new acquire is exclusive; an
// extend that asks for exclusive makes the lease exclusive.
func TestExtendKeepsItsLeasesModeAfterReloadToExclusive(t *testing.T) {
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
	var mode atomic.Value
	mode.Store(LeaseShared)
	h := Handler(e, slog.New(slog.NewTextHandler(io.Discard, nil)), Options{HumanToken: testHuman, LeaseMode: func() string { return mode.Load().(string) }})
	tok := map[string]string{}
	for _, a := range []string{"a", "b"} {
		_, reg := call(t, h, "POST", "/v1/agents", testHuman, map[string]any{"Name": a})
		tok[a] = reg["token"].(string)
	}
	leaseOf := func(out map[string]any) map[string]any { l, _ := out["lease"].(map[string]any); return l }
	_, ga := call(t, h, "POST", "/v1/leases", tok["a"], map[string]any{"goal": "ga", "paths": []string{"hub.py"}})
	_, gb := call(t, h, "POST", "/v1/leases", tok["b"], map[string]any{"goal": "gb", "paths": []string{"hub.py"}, "wait": "0s"})
	if leaseOf(ga)["shared"] != true || leaseOf(gb)["shared"] != true {
		t.Fatalf("both shared under lease_mode shared: %v %v", ga, gb)
	}
	mode.Store(LeaseExclusive) // what a reload does
	id := leaseOf(ga)["id"].(string)
	code, ext := call(t, h, "POST", "/v1/leases/"+id+"/extend", tok["a"], map[string]any{"paths": []string{"free.py"}, "wait": "0s"})
	if l := leaseOf(ext); code != http.StatusOK || l["shared"] != true || len(l["paths"].([]any)) != 2 {
		t.Fatalf("extend of a held shared lease with a free file after reload: granted, still shared: %d %v", code, ext)
	}
	code, acq := call(t, h, "POST", "/v1/leases", tok["a"], map[string]any{"goal": "g2", "paths": []string{"new.py"}, "wait": "0s"})
	if l := leaseOf(acq); code != http.StatusOK || l["shared"] == true {
		t.Fatalf("a new acquire after reload is exclusive: %d %v", code, acq)
	}
	code, up := call(t, h, "POST", "/v1/leases/"+id+"/extend", tok["a"], map[string]any{"paths": []string{"free2.py"}, "exclusive": true, "wait": "0s"})
	if d, _ := up["denial"].(map[string]any); code != http.StatusConflict || d["reason"] != string(lease.Conflict) {
		t.Fatalf("an extend asking for exclusive is an upgrade, blocked by b on hub.py: %d %v", code, up)
	}
}
