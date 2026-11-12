package api

import (
	"os"
	"path/filepath"
	"testing"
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
