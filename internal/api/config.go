package api

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"time"

	"github.com/rutts29/fleet/internal/lease"
)

// Config is .fleet/config.json, written by `fleet init` and read by fleetd.
type Config struct {
	LeaseTTL    string   `json:"lease_ttl"`
	MaxPatterns int      `json:"max_patterns"`
	HotFiles    []string `json:"hot_files"`
}

// DefaultConfig mirrors lease.DefaultPolicy.
func DefaultConfig() Config {
	p := lease.DefaultPolicy()
	return Config{LeaseTTL: p.TTL.String(), MaxPatterns: p.MaxPatterns, HotFiles: p.HotFiles}
}

// LoadConfig reads dir/config.json; a missing file means defaults.
func LoadConfig(dir string) (Config, error) {
	c := DefaultConfig()
	b, err := os.ReadFile(filepath.Join(dir, "config.json"))
	if errors.Is(err, os.ErrNotExist) {
		return c, nil
	}
	if err != nil {
		return c, fmt.Errorf("read config: %w", err)
	}
	if err := json.Unmarshal(b, &c); err != nil {
		return c, fmt.Errorf("parse config: %w", err)
	}
	return c, nil
}

// Policy turns the config into a lease policy. ttl overrides the file
// when non-zero. Renewal is skipped unless it moves expiry by a quarter of
// the TTL or a minute, whichever is less, so short test TTLs still renew.
func (c Config) Policy(ttl time.Duration) (lease.Policy, error) {
	if ttl == 0 {
		d, err := time.ParseDuration(c.LeaseTTL)
		if err != nil {
			return lease.Policy{}, fmt.Errorf("config lease_ttl: %w", err)
		}
		ttl = d
	}
	if ttl <= 0 || c.MaxPatterns <= 0 {
		return lease.Policy{}, errors.New("config: lease_ttl and max_patterns must be positive")
	}
	return lease.Policy{TTL: ttl, RenewStep: min(time.Minute, ttl/4), MaxPatterns: c.MaxPatterns, HotFiles: c.HotFiles}, nil
}

// SocketPath is where fleetd listens inside the .fleet directory.
func SocketPath(dir string) string { return filepath.Join(dir, "fleetd.sock") }
