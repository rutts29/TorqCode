// Command fleetd is the fleet daemon: it owns the event log, the lease state
// and (from milestone 2) trunk.git, and serves the local API on a unix socket.
package main

import (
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
	"syscall"
	"time"

	"github.com/rutts29/fleet/internal/api"
	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/eventlog"
)

func main() {
	log := slog.New(slog.NewTextHandler(os.Stderr, nil))
	if err := run(log); err != nil {
		log.Error("fleetd stopped", "err", err)
		os.Exit(1)
	}
}

func run(log *slog.Logger) error {
	dir := flag.String("dir", os.Getenv("FLEET_DIR"), "the .fleet directory (default $FLEET_DIR)")
	ttl := flag.Duration("lease-ttl", 0, "lease TTL; overrides config.json")
	flag.Parse()
	if *dir == "" {
		return errors.New("--dir is required (the .fleet directory made by `fleet init`)")
	}
	cfg, err := api.LoadConfig(*dir)
	if err != nil {
		return err
	}
	policy, err := cfg.Policy(*ttl)
	if err != nil {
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

	sock := api.SocketPath(*dir)
	if err := os.Remove(sock); err != nil && !errors.Is(err, os.ErrNotExist) {
		return fmt.Errorf("remove stale socket: %w", err)
	}
	ln, err := net.Listen("unix", sock)
	if err != nil {
		return fmt.Errorf("listen: %w", err)
	}
	if err := os.Chmod(sock, 0o600); err != nil {
		return errors.Join(fmt.Errorf("chmod socket: %w", err), ln.Close())
	}

	// Handlers inherit ctx, so a blocked --wait request ends (and records
	// its wait as cancelled) when we are told to stop.
	srv := &http.Server{Handler: api.Handler(eng, log), BaseContext: func(net.Listener) context.Context { return ctx }, ReadHeaderTimeout: 10 * time.Second}
	errc := make(chan error, 2)
	go func() { errc <- srv.Serve(ln) }()
	go func() { errc <- eng.RunReaper(ctx, min(policy.TTL/10, 30*time.Second)) }()
	log.Info("fleetd listening", "socket", sock, "lease_ttl", policy.TTL, "pid", os.Getpid())

	select {
	case <-ctx.Done():
	case err := <-errc:
		if err != nil && !errors.Is(err, http.ErrServerClosed) {
			return err
		}
	}
	shutdownCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 10*time.Second)
	defer cancel()
	err = srv.Shutdown(shutdownCtx)
	log.Info("fleetd stopped cleanly")
	return err
}
