package api

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/lander"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/verify"
)

// Config is .fleet/config.json, written by `fleet init` and read by fleetd.
type Config struct {
	LeaseTTL string `json:"lease_ttl"`
	// LeaseWait is how long lease_acquire blocks on a held path when the call gives no
	// wait_seconds: "1m" by default. A denial after it names the blockers, their goals and
	// when each frees, so the agent works on another file or task instead of waiting.
	// A config written before 0.0.2 says "10m0s" and keeps it until edited.
	LeaseWait string `json:"lease_wait"`
	// TicketWait is how long one wait on a ticket (lease_wait, the ticket route) blocks
	// before it answers "still queued": "10m" by default, at least lease_wait and at most
	// MaxTicketWait. The agent chose to wait, so it waits in one call, not one per minute.
	// A config written before it has none, and its ticket waits keep lease_wait's cap
	// raised to the default.
	TicketWait  string `json:"ticket_wait"`
	MaxPatterns int    `json:"max_patterns"`
	// MaxLeasesPerAgent bounds one agent's live leases plus its ticket in the queue
	// (DefaultMaxLeasesPerAgent when unset), so no agent can fill every other agent's
	// board and grants. Changed live by a reload.
	MaxLeasesPerAgent int      `json:"max_leases_per_agent,omitempty"`
	HotFiles          []string `json:"hot_files"`
	// LeaseMode is "shared" (what `fleet init` writes) or "exclusive". Shared: a lease may
	// overlap other shared leases, and only a request with exclusive set (a rename, a
	// reformat, a migration) waits for the file to be free; a real conflict is found at
	// landing and resolved by its author. Exclusive: every lease is exclusive, as before
	// 0.1.0. A config.json written before it has none and stays exclusive. Changed live by a reload.
	LeaseMode string `json:"lease_mode,omitempty"`
	// HotFileRules says how a hot file merges at landing; a hot file not
	// listed gets ruleUnion, the only rule in v0.
	HotFileRules map[string]string `json:"hot_file_rules,omitempty"`

	VerifierTag     string   `json:"verifier_tag"`      // image fleet-verifier:<tag>
	VerifierDir     string   `json:"verifier_dir"`      // holds build-deps.sh; empty means ../verifier next to the fleetd binary
	VerifyCPUs      string   `json:"verify_cpus"`       // docker --cpus
	VerifyMemory    string   `json:"verify_memory"`     // docker --memory; the /work tmpfs counts against it
	VerifyPids      int      `json:"verify_pids"`       // docker --pids-limit
	VerifyWorkTmpfs string   `json:"verify_work_tmpfs"` // size of /work: about three copies of the project
	VerifyTimeout   string   `json:"verify_timeout"`    // one container's whole run
	TestPaths       []string `json:"test_paths"`        // what the verifier runs
	// TestSlotLock, when set, is a file fleetd flocks around each verification,
	// so a whole setup runs at most one full suite at a time.
	TestSlotLock string `json:"test_slot_lock,omitempty"`
	// VerifyWidth is how many verifications run at once: the head of the lane and up
	// to VerifyWidth-1 jobs behind it, each verified on the commit of the job ahead and
	// landed in order (docs/design/0.1.0-batched-verification.md). 1, the default, is
	// the serial lane. The box must fit this many verifier containers beside the agents.
	VerifyWidth int `json:"verify_width,omitempty"`
	// WarmBaseline, on unless set false, computes trunk's baseline while the lane is idle
	// (at start, after an accepted trunk move, after a landing that left none), so the
	// first check on a trunk commit does not run trunk's suite before its own
	// (lander.warmLoop). It takes a test slot like a verification. Changed live by a reload.
	WarmBaseline *bool `json:"warm_baseline,omitempty"`
	// VerifierCommand, when set, replaces the container with one local command per
	// attempt (verify.Command). Only the LLM-free scale run uses it, to stub the suite.
	VerifierCommand []string `json:"verifier_command,omitempty"`

	// Socket overrides where fleetd listens. Containers mount the socket's own
	// directory, not .fleet, and a unix socket path is limited to 108 bytes.
	Socket string `json:"socket_path,omitempty"`
	// AllowPathLanding lets a land request name a checkout by path, for a person
	// driving the CLI on a plain clone. Off, an agent can only name its own
	// registered workspace and cannot point fleetd at any other directory.
	AllowPathLanding bool `json:"allow_path_landing,omitempty"`

	// DaemonRetry is how long the edit hook and the MCP server keep trying a fleetd that
	// does not answer (a restart, an upgrade) before they fail closed: "30s" by default.
	DaemonRetry string `json:"daemon_retry,omitempty"`
	// LogLevel is fleetd's log level: debug, info (default), warn or error.
	LogLevel string `json:"log_level,omitempty"`
}

// Retry is daemon_retry as a duration; the default when unset.
func (c Config) Retry() (time.Duration, error) {
	if c.DaemonRetry == "" {
		return DefaultDaemonRetry, nil
	}
	d, err := time.ParseDuration(c.DaemonRetry)
	if err != nil || d < 0 {
		return 0, fmt.Errorf("config daemon_retry %q: want a duration", c.DaemonRetry)
	}
	return d, nil
}

// Level is log_level as a slog level.
func (c Config) Level() (slog.Level, error) {
	var l slog.Level
	if err := l.UnmarshalText([]byte(cmpOr(c.LogLevel, "info"))); err != nil {
		return 0, fmt.Errorf("config log_level %q: want debug, info, warn or error", c.LogLevel)
	}
	return l, nil
}

const ruleUnion = "union"

// The two values of lease_mode.
const (
	LeaseShared    = "shared"
	LeaseExclusive = "exclusive"
)

// Mode is lease_mode, checked: absent is exclusive (a config from before it).
func (c Config) Mode() (string, error) {
	switch c.LeaseMode {
	case "", LeaseExclusive:
		return LeaseExclusive, nil
	case LeaseShared:
		return LeaseShared, nil
	}
	return "", fmt.Errorf("config lease_mode %q: want %q or %q", c.LeaseMode, LeaseShared, LeaseExclusive)
}

// DefaultConfig mirrors lease.DefaultPolicy.
func DefaultConfig() Config {
	p := lease.DefaultPolicy()
	return Config{LeaseTTL: p.TTL.String(), LeaseWait: p.DefaultWait.String(), TicketWait: p.TicketWait.String(), MaxPatterns: p.MaxPatterns, MaxLeasesPerAgent: DefaultMaxLeasesPerAgent, HotFiles: p.HotFiles, LeaseMode: LeaseShared,
		VerifierTag: "dev", VerifyCPUs: "2", VerifyMemory: "2g", VerifyPids: 1024, VerifyWorkTmpfs: "1g",
		VerifyTimeout: "15m", TestPaths: []string{"tests"}}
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
	c.TicketWait = "" // absent from the file is a config from before ticket_wait, not the default
	c.LeaseMode = ""  // and from before lease_mode: exclusive, as it was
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
	wait, err := time.ParseDuration(c.LeaseWait)
	if err != nil || wait < 0 {
		return lease.Policy{}, fmt.Errorf("config lease_wait %q: want a duration", c.LeaseWait)
	}
	ticket := max(lease.DefaultPolicy().TicketWait, wait) // no ticket_wait: a config from before it
	if c.TicketWait != "" {
		t, err := time.ParseDuration(c.TicketWait)
		if err != nil || t < wait || t > MaxTicketWait {
			return lease.Policy{}, fmt.Errorf("config ticket_wait %q: want a duration from lease_wait (%s) to %s", c.TicketWait, wait, MaxTicketWait)
		}
		ticket = t
	}
	return lease.Policy{TTL: ttl, RenewStep: min(time.Minute, ttl/4), MaxPatterns: c.MaxPatterns, HotFiles: c.HotFiles, DefaultWait: wait, TicketWait: ticket}, nil
}

// MaxTicketWait is the longest ticket_wait fleetd takes: the MCP server's longest
// blocking call, which stays under the 20 minute per-server tool timeout that
// `fleet agent setup` writes for Claude Code, so fleet answers before the client gives up.
const MaxTicketWait = 15 * time.Minute

// Verifier is the verifier's share of the config. A relative or empty
// verifier_dir is resolved against the directory of the fleetd binary.
func (c Config) Verifier(binDir string) (verify.Config, error) {
	timeout, err := time.ParseDuration(c.VerifyTimeout)
	if err != nil || timeout <= 0 {
		return verify.Config{}, fmt.Errorf("config verify_timeout %q: want a positive duration", c.VerifyTimeout)
	}
	if len(c.TestPaths) == 0 || c.VerifyPids <= 0 {
		return verify.Config{}, errors.New("config: test_paths and verify_pids are required")
	}
	dir := c.VerifierDir
	if dir == "" {
		dir = filepath.Join("..", "verifier")
	}
	if !filepath.IsAbs(dir) {
		dir = filepath.Join(binDir, dir)
	}
	return verify.Config{Tag: c.VerifierTag, CPUs: c.VerifyCPUs, Memory: c.VerifyMemory, Pids: c.VerifyPids,
		WorkTmpfs: c.VerifyWorkTmpfs, Timeout: timeout, TestPaths: c.TestPaths, VerifierDir: dir, SlotLock: c.TestSlotLock, Width: c.Width()}, nil
}

// Warm is warm_baseline: on unless the file says false.
func (c Config) Warm() bool { return c.WarmBaseline == nil || *c.WarmBaseline }

// Width is verify_width, at least 1.
func (c Config) Width() int { return max(c.VerifyWidth, 1) }

// Hot lists the hot files with their merge rule, refusing a rule v0 lacks.
func (c Config) Hot() ([]lander.HotFile, error) {
	out := make([]lander.HotFile, 0, len(c.HotFiles))
	for _, f := range c.HotFiles {
		rule := c.HotFileRules[f]
		if rule == "" {
			rule = ruleUnion
		}
		if rule != ruleUnion {
			return nil, fmt.Errorf("config: hot file %s: unknown rule %q (v0 has only %q)", f, rule, ruleUnion)
		}
		out = append(out, lander.HotFile{Path: f, Rule: rule})
	}
	return out, nil
}

// ListenPath is where fleetd is to listen: socket_path from dir's config, else inside
// the directory. Only fleetd reads it, at start; clients read SocketPath.
func ListenPath(dir string) string {
	if c, err := LoadConfig(dir); err == nil && c.Socket != "" {
		return c.Socket
	}
	return filepath.Join(dir, "fleetd.sock")
}

// SocketFile is .fleet/socket: the path the running (or last) fleetd listens on, written
// by fleetd once it listens. Clients dial what it says, so an edit of socket_path in
// config.json takes effect at fleetd's next start and never cuts clients off from the
// daemon that is running (surface review F4).
const SocketFile = "socket"

// SocketPath is where a client dials fleetd: what the running fleetd wrote to
// dir/socket, else ListenPath. A container sees only the socket's directory, so there
// the directory it is told about has neither file and the default is right.
func SocketPath(dir string) string {
	if b, err := os.ReadFile(filepath.Join(dir, SocketFile)); err == nil {
		if p := strings.TrimSpace(string(b)); filepath.IsAbs(p) {
			return p
		}
	}
	return ListenPath(dir)
}

// WriteSocketFile records where fleetd listens, atomically, mode 0600.
func WriteSocketFile(dir, sock string) error {
	tmp, err := os.CreateTemp(dir, ".socket-*")
	if err != nil {
		return err
	}
	_, werr := tmp.WriteString(sock + "\n")
	if err := errors.Join(werr, tmp.Chmod(0o600), tmp.Close()); err != nil {
		_ = os.Remove(tmp.Name())
		return err
	}
	return os.Rename(tmp.Name(), filepath.Join(dir, SocketFile))
}

// MaxSocketPath is the longest unix socket path Linux binds (sun_path is 108 bytes,
// one of them the terminating NUL).
const MaxSocketPath = 107

// HumanTokenFile holds the human's token, in .fleet with mode 0600. It is never in
// the socket's own directory, which agent containers are given.
const HumanTokenFile = "human.token"

// HumanToken reads the human's token from dir, making it first if create is set and
// there is none (fleetd does that on start; the CLI only reads it).
func HumanToken(dir string, create bool) (string, error) {
	p := filepath.Join(dir, HumanTokenFile)
	b, err := os.ReadFile(p)
	if errors.Is(err, fs.ErrNotExist) && create {
		tok := engine.NewKey() + engine.NewKey()
		f, err := os.OpenFile(p, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
		if err != nil {
			return "", err
		}
		_, werr := f.WriteString(tok + "\n")
		return tok, errors.Join(werr, f.Close())
	}
	return strings.TrimSpace(string(b)), err
}
