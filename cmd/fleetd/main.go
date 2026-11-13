// Command fleetd is the fleet daemon: it owns the event log, the lease state,
// the landing lane and trunk.git, and serves the local API on a unix socket.
package main

import (
	"cmp"
	"context"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"sync"
	"syscall"
	"time"

	"github.com/rutts29/fleet/internal/api"
	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/eventlog"
	"github.com/rutts29/fleet/internal/lander"
	"github.com/rutts29/fleet/internal/verify"
	"github.com/rutts29/fleet/internal/workspace"
)

func main() {
	level := new(slog.LevelVar) // config log_level, changed live by a reload
	log := slog.New(slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{Level: level}))
	if err := run(log, level); err != nil {
		log.Error("fleetd stopped", "err", err)
		os.Exit(1)
	}
}

func run(log *slog.Logger, level *slog.LevelVar) error {
	// SIGHUP reloads the config and never stops the daemon: taken from the first moment,
	// so one sent while fleetd is still starting waits for the reloader instead of killing it.
	hup := make(chan os.Signal, 1)
	signal.Notify(hup, syscall.SIGHUP)
	defer signal.Stop(hup)
	dir := flag.String("dir", os.Getenv("FLEET_DIR"), "the .fleet directory (default $FLEET_DIR)")
	ttl := flag.Duration("lease-ttl", 0, "lease TTL; overrides config.json")
	flag.Parse()
	if *dir == "" {
		return errors.New("--dir is required (the .fleet directory made by `fleet init`)")
	}
	// git, tar and docker -v all run from other directories and need absolute paths.
	abs, err := filepath.Abs(*dir)
	if err != nil {
		return fmt.Errorf("--dir: %w", err)
	}
	dir = &abs
	cfg, err := api.LoadConfig(*dir)
	if err != nil {
		return err
	}
	policy, err := cfg.Policy(*ttl)
	if err != nil {
		return err
	}
	lv, err := cfg.Level()
	if err != nil {
		return err
	}
	if _, err := cfg.Mode(); err != nil {
		return err
	}
	level.Set(lv)
	live := &liveConfig{dir: *dir, ttl: *ttl, cfg: cfg, eng: nil, level: level, log: log}
	if live.retry, err = cfg.Retry(); err != nil {
		return err
	}

	// An flock dies with the process, so a kill -9 never leaves a stale lock,
	// and a second daemon on the same directory is refused.
	lockFile, err := os.OpenFile(filepath.Join(*dir, "fleetd.lock"), os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return fmt.Errorf("open lock: %w", err)
	}
	defer func() { _ = lockFile.Close() }()
	if err := syscall.Flock(int(lockFile.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		return fmt.Errorf("another fleetd is running on %s: %w", *dir, err)
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	evlog, err := eventlog.Open(ctx, filepath.Join(*dir, "events.db"))
	if err != nil {
		return err
	}
	defer func() { _ = evlog.Close() }()
	eng, err := engine.Open(ctx, evlog, policy, time.Now)
	if err != nil {
		return err
	}

	land, runner, err := newLander(eng, cfg, *dir, log)
	if err != nil {
		return err
	}
	live.land, live.runner = land, runner

	sock := api.ListenPath(*dir) // the config, never the socket file: that names the last run's socket
	if len(sock) > api.MaxSocketPath {
		return fmt.Errorf("socket %s is %d bytes, past the %d a unix socket path can have: set socket_path in %s to a shorter path (for example /tmp/fleet-%d.sock) and start fleetd again",
			sock, len(sock), api.MaxSocketPath, filepath.Join(*dir, "config.json"), os.Getuid())
	}
	if err := os.MkdirAll(filepath.Dir(sock), 0o700); err != nil {
		return fmt.Errorf("make socket directory: %w", err)
	}
	if err := os.Remove(sock); err != nil && !errors.Is(err, os.ErrNotExist) {
		return fmt.Errorf("remove stale socket: %w", err)
	}
	// The human's token (.fleet/human.token, 0600, made once) exists before the socket
	// does, so a client that waits for the socket can read it.
	human, err := api.HumanToken(*dir, true)
	if err != nil {
		return fmt.Errorf("human token: %w", err)
	}
	ln, err := net.Listen("unix", sock)
	if err != nil {
		return fmt.Errorf("listen: %w", err)
	}
	if err := os.Chmod(sock, 0o600); err != nil {
		return errors.Join(fmt.Errorf("chmod socket: %w", err), ln.Close())
	}
	// Clients dial what this file says, not config.json: an edit of socket_path while
	// fleetd runs then waits for the restart instead of cutting every client off.
	if err := api.WriteSocketFile(*dir, sock); err != nil {
		return errors.Join(fmt.Errorf("write %s: %w", api.SocketFile, err), ln.Close())
	}

	// Handlers inherit ctx, so a blocked --wait request ends (and records
	// its wait as cancelled) when we are told to stop.
	trunkTip := func(ctx context.Context) (string, error) { return lander.TrunkTip(ctx, lander.TrunkRepo(*dir)) }
	index, err := workspace.Open(*dir, "")
	if err != nil {
		return errors.Join(err, ln.Close())
	}
	live.eng = eng
	opts := api.Options{TrunkTip: trunkTip, Workspace: index.Lookup, AllowPathLanding: cfg.AllowPathLanding, WorkspacesOf: index.PathsOf, FleetDir: *dir, HumanToken: human,
		Reload: live.reload, DaemonRetry: live.daemonRetry, MaxLeasesPerAgent: live.maxLeases, LeaseMode: live.leaseMode, Overlaps: ctx}
	if runner != nil {
		opts.Baselines = runner
	}
	srv := &http.Server{Handler: api.Handler(eng, log, opts), BaseContext: func(net.Listener) context.Context { return ctx }, ReadHeaderTimeout: 10 * time.Second}
	errc := make(chan error, 3)
	landed := make(chan error, 1)
	go func() { errc <- srv.Serve(ln) }()
	go func() { errc <- eng.RunReaper(ctx, min(policy.TTL/10, 30*time.Second)) }()
	go func() { landed <- land.Run(ctx) }()
	log.Info("fleetd listening", "socket", sock, "lease_ttl", policy.TTL, "pid", os.Getpid())
	go func() {
		for {
			select {
			case <-ctx.Done():
				return
			case <-hup:
				if _, err := live.reload(); err != nil {
					log.Error("reload refused, the running config stays", "err", err)
				}
			}
		}
	}()

	select {
	case <-ctx.Done():
	case err := <-errc:
		if err != nil && !errors.Is(err, http.ErrServerClosed) {
			return err
		}
	case err := <-landed:
		if err != nil {
			return err
		}
	}
	stop() // also stops the lander, if something else ended the select
	shutdownCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 10*time.Second)
	defer cancel()
	err = srv.Shutdown(shutdownCtx)
	// The lander removes its container before returning; wait so the log stays open for it.
	select {
	case lerr := <-landed:
		err = errors.Join(err, lerr)
	case <-time.After(45 * time.Second):
		log.Warn("lander did not stop in time; recovery will clean up")
	}
	log.Info("fleetd stopped cleanly")
	return err
}

// newLander wires the lane to the real verifier, which it also returns (nil with the
// scale run's stub).
func newLander(eng *engine.Engine, cfg api.Config, dir string, log *slog.Logger) (*lander.Lander, *verify.Runner, error) {
	vc, err := cfg.Verifier(binDir())
	if err != nil {
		return nil, nil, err
	}
	hot, err := cfg.Hot()
	if err != nil {
		return nil, nil, err
	}
	trunk := lander.TrunkRepo(dir)
	if _, err := lander.TrunkTip(context.Background(), trunk); err != nil {
		return nil, nil, fmt.Errorf("no trunk in %s (run `fleet init`): %w", dir, err)
	}
	runner := verify.New(vc, dir, trunk, log)
	var v lander.Verifier = runner
	if len(cfg.VerifierCommand) > 0 { // the scale run's stub: no containers
		log.Warn("verifier_command set: verifying with a local command, not the container", "argv", cfg.VerifierCommand)
		v, runner = verify.Command{Argv: cfg.VerifierCommand, Timeout: vc.Timeout}, nil
	}
	l := lander.New(eng, v, dir, hot, log)
	l.SetWidth(cfg.Width())
	l.SetWarm(cfg.Warm())
	if os.Getenv("FLEETD_DEBUG_PAUSE_BEFORE_CAS") != "" {
		// Debug only: proofs use this to kill -9 between the landing event and the ref update.
		l.PauseBeforeCAS = func(ctx context.Context) {
			log.Warn("FLEETD_DEBUG_PAUSE_BEFORE_CAS: holding before the ref update until stopped")
			<-ctx.Done()
		}
	}
	return l, runner, nil
}

// binDir is where fleetd's binary is: the default verifier_dir is beside it.
func binDir() string {
	exe, err := os.Executable()
	if err != nil {
		return "" // Verifier then needs verifier_dir set
	}
	return filepath.Dir(exe)
}

// liveConfig is the config a running fleetd can change: a reload (SIGHUP, `fleet reload`)
// re-reads config.json and applies the settings that are safe live; the rest wait for a restart.
type liveConfig struct {
	dir    string
	ttl    time.Duration // --lease-ttl, which outranks the file
	eng    *engine.Engine
	level  *slog.LevelVar
	log    *slog.Logger
	land   *lander.Lander
	runner *verify.Runner // nil with verifier_command: the stub keeps its started timeout

	mu    sync.Mutex
	cfg   api.Config
	retry time.Duration
}

func (l *liveConfig) maxLeases() int {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.cfg.MaxLeasesPerAgent
}

// leaseMode is lease_mode as it stands now (checked at start and on every reload).
func (l *liveConfig) leaseMode() string {
	l.mu.Lock()
	defer l.mu.Unlock()
	m, _ := l.cfg.Mode()
	return m
}

func (l *liveConfig) daemonRetry() time.Duration {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.retry
}

// reload applies lease_ttl, lease_wait, ticket_wait, max_patterns (the lease policy: Apply never reads
// it, so the log replays the same whatever was in force), lease_mode (read per request in the API
// layer; each lease carries its own mode in the log), daemon_retry, log_level,
// verify_width and verify_timeout (taken by each verification as it starts: one running
// keeps what it started with), warm_baseline (a background baseline already running
// finishes). Everything else is reported as needing a restart and left as it was started:
// paths fleetd has open, the hot files (the lander holds its own copy of their rules), and
// the container's other settings.
func (l *liveConfig) reload() (api.ReloadReport, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	rep := api.ReloadReport{Changed: []string{}, NeedsRestart: []string{}}
	next, err := api.LoadConfig(l.dir)
	if err != nil {
		return rep, err
	}
	policy, err := next.Policy(l.ttl)
	if err != nil {
		return rep, err
	}
	lv, err := next.Level()
	if err != nil {
		return rep, err
	}
	retry, err := next.Retry()
	if err != nil {
		return rep, err
	}
	vc, err := next.Verifier(binDir())
	if err != nil {
		return rep, err
	}
	if _, err := next.Hot(); err != nil { // the restart a reload asks for must not then fail on it
		return rep, err
	}
	if _, err := next.Mode(); err != nil {
		return rep, err
	}
	old := l.cfg
	note := func(list *[]string, name string, from, to any) {
		if fmt.Sprint(from) != fmt.Sprint(to) {
			*list = append(*list, fmt.Sprintf("%s: %v -> %v", name, from, to))
		}
	}
	if l.ttl == 0 {
		note(&rep.Changed, "lease_ttl", old.LeaseTTL, next.LeaseTTL)
	} else {
		note(&rep.NeedsRestart, "lease_ttl (fleetd runs with --lease-ttl)", old.LeaseTTL, next.LeaseTTL)
	}
	note(&rep.Changed, "lease_wait", old.LeaseWait, next.LeaseWait)
	note(&rep.Changed, "ticket_wait", cmp.Or(old.TicketWait, "unset"), cmp.Or(next.TicketWait, "unset"))
	note(&rep.Changed, "max_patterns", old.MaxPatterns, next.MaxPatterns)
	note(&rep.Changed, "max_leases_per_agent", old.MaxLeasesPerAgent, next.MaxLeasesPerAgent)
	om, _ := old.Mode()
	nm, _ := next.Mode()
	note(&rep.Changed, "lease_mode (new requests; held leases keep theirs)", om, nm)
	note(&rep.Changed, "daemon_retry", old.DaemonRetry, next.DaemonRetry)
	note(&rep.Changed, "log_level", old.LogLevel, next.LogLevel)
	note(&rep.Changed, "verify_width", old.VerifyWidth, next.VerifyWidth)
	note(&rep.Changed, "warm_baseline", old.Warm(), next.Warm())
	timeoutLive := l.runner != nil
	if timeoutLive {
		note(&rep.Changed, "verify_timeout", old.VerifyTimeout, next.VerifyTimeout)
	} else {
		note(&rep.NeedsRestart, "verify_timeout (verifier_command keeps its started timeout)", old.VerifyTimeout, next.VerifyTimeout)
	}
	for _, f := range []struct {
		name     string
		from, to any
	}{
		{"socket_path", old.Socket, next.Socket}, {"hot_files", old.HotFiles, next.HotFiles}, {"hot_file_rules", old.HotFileRules, next.HotFileRules},
		{"verify_cpus", old.VerifyCPUs, next.VerifyCPUs}, {"verify_memory", old.VerifyMemory, next.VerifyMemory}, {"verify_pids", old.VerifyPids, next.VerifyPids},
		{"verify_work_tmpfs", old.VerifyWorkTmpfs, next.VerifyWorkTmpfs}, {"verifier_tag", old.VerifierTag, next.VerifierTag},
		{"verifier_dir", old.VerifierDir, next.VerifierDir}, {"verifier_command", old.VerifierCommand, next.VerifierCommand},
		{"test_paths", old.TestPaths, next.TestPaths}, {"test_slot_lock", old.TestSlotLock, next.TestSlotLock},
		{"allow_path_landing", old.AllowPathLanding, next.AllowPathLanding},
	} {
		note(&rep.NeedsRestart, f.name, f.from, f.to)
	}
	// What needs a restart keeps its started value, also in the policy: the hot files.
	cur := l.cfg
	cur.LeaseTTL, cur.LeaseWait, cur.TicketWait, cur.MaxPatterns, cur.DaemonRetry, cur.LogLevel = next.LeaseTTL, next.LeaseWait, next.TicketWait, next.MaxPatterns, next.DaemonRetry, next.LogLevel
	cur.MaxLeasesPerAgent, cur.LeaseMode = next.MaxLeasesPerAgent, next.LeaseMode
	cur.VerifyWidth, cur.WarmBaseline = next.VerifyWidth, next.WarmBaseline
	if l.land != nil {
		l.land.SetWidth(next.Width())
		l.land.SetWarm(next.Warm())
	}
	if timeoutLive {
		cur.VerifyTimeout = next.VerifyTimeout
		l.runner.SetLive(next.Width(), vc.Timeout)
	}
	policy.HotFiles = old.HotFiles
	l.eng.SetPolicy(policy)
	l.level.Set(lv)
	l.cfg, l.retry = cur, retry
	l.log.Info("config reloaded", "changed", rep.Changed, "needs_restart", rep.NeedsRestart)
	return rep, nil
}
