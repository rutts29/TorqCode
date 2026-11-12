package main

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"time"

	"github.com/rutts29/fleet/internal/api"
	"github.com/rutts29/fleet/internal/console"
)

// DefaultConsoleAddr is where fleet console listens unless --addr says otherwise.
const DefaultConsoleAddr = "127.0.0.1:7474"

// consoleCmd serves the web console for this fleet, or for a recorded one (--replay),
// until interrupted. It is read-only: it shows the fleet command for anything a person
// must do, and runs none.
func (c *cli) consoleCmd(args []string) error {
	addr := c.fs.String("addr", DefaultConsoleAddr, "where to listen (127.0.0.1:0 picks a free port)")
	open := c.fs.Bool("open", false, "open the console in the browser (only when this machine has a display)")
	remote := c.fs.Bool("allow-remote", false, "allow a listen address other machines can reach")
	replay := c.fs.String("replay", "", "serve a recorded fleet instead: a run directory, a .fleet directory or an events.db")
	if _, err := c.parse(args, ""); err != nil {
		return err
	}
	if !console.Loopback(*addr) && !*remote {
		return fmt.Errorf("--addr %s is reachable from other machines, and the console serves every agent's goals and files over plain HTTP, its key in clear on the network; "+
			"keep it on 127.0.0.1 (reach it over `ssh -L 7474:127.0.0.1:7474`), or pass --allow-remote if this network is yours", *addr)
	}
	var src console.Source
	var what string
	if *replay != "" {
		r, err := console.OpenReplay(c.ctx, *replay, os.TempDir())
		if err != nil {
			return fmt.Errorf("replay %s: %w", *replay, err)
		}
		src, what = r, "replay of "+*replay
	} else {
		if c.dir == "" {
			dir, err := c.wsFleetDir()
			if err != nil {
				return err
			}
			c.dir = dir
		}
		// Always the human's token, never FLEET_TOKEN: an agent's read renews its leases.
		human, err := api.HumanToken(c.dir, false)
		if err != nil || human == "" {
			return fmt.Errorf("the console reads with the human's token in %s, which this user cannot read: %w",
				filepath.Join(c.dir, api.HumanTokenFile), errors.Join(err, errors.New("no token")))
		}
		repo := filepath.Dir(c.dir)
		src = &console.Live{Client: api.NewDirClient(c.dir, human), Repo: repo, Socket: api.SocketPath(c.dir)}
		what = repo
	}
	ln, err := net.Listen("tcp", *addr)
	if err != nil {
		return fmt.Errorf("listen on %s: %w (another console? pass --addr 127.0.0.1:0 for a free port)", *addr, err)
	}
	// A key of this run, printed once inside the URL: the TCP port is open to every
	// local user, and fleetd's socket and token are the owner's only.
	var k [32]byte
	if _, err := rand.Read(k[:]); err != nil {
		return fmt.Errorf("make the console's key: %w", err)
	}
	key := hex.EncodeToString(k[:])
	access := console.Access{Names: slices.Clone(console.LoopbackAccess.Names), Key: key}
	if *remote { // this machine's name and IP literals too; a rebinding page's DNS name still is not
		access.AnyIP = true
		if name, err := os.Hostname(); err == nil {
			access.Names = append(access.Names, strings.ToLower(name))
		}
	}
	srv := &http.Server{Handler: console.Handler(src, access), ReadHeaderTimeout: 5 * time.Second}
	url := "http://" + ln.Addr().String() + "/?key=" + key
	if _, err := fmt.Fprintf(c.out, "fleet console for %s\n  %s\n  read-only; the key in the URL is this run's login (keep it to yourself); Ctrl-C stops it\n", safeText(what), url); err != nil {
		return err
	}
	if *open {
		if stop := openBrowser(url); stop != nil {
			defer stop()
		}
	}
	done := make(chan error, 1)
	go func() { done <- srv.Serve(ln) }()
	select {
	case err := <-done:
		return err
	case <-c.ctx.Done():
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	return srv.Shutdown(ctx)
}

// openBrowser asks the desktop to open url, when there is a desktop: on a server over
// ssh there is none, and the printed URL is the way in. The keyed URL never goes on a
// command line (any local user can read those): the browser is handed a file only this
// user can read, which sends it on. stop removes that file.
func openBrowser(url string) (stop func()) {
	f, err := os.CreateTemp("", "fleet-console-*.html") // mode 0600
	if err != nil {
		fmt.Fprintln(os.Stderr, "fleet console: could not open a browser:", err)
		return nil
	}
	stop = func() { _ = os.Remove(f.Name()) }
	_, err = fmt.Fprintf(f, "<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=\"0;url=%s\"><title>fleet console</title>", url)
	if err = errors.Join(err, f.Close()); err != nil {
		stop()
		fmt.Fprintln(os.Stderr, "fleet console: could not open a browser:", err)
		return nil
	}
	target := "file://" + f.Name()
	var cmd *exec.Cmd
	switch {
	case runtime.GOOS == "darwin":
		cmd = exec.Command("open", target)
	case os.Getenv("DISPLAY") != "" || os.Getenv("WAYLAND_DISPLAY") != "":
		cmd = exec.Command("xdg-open", target)
	default:
		fmt.Fprintln(os.Stderr, "fleet console: no display here, so no browser opened; open the URL above (over ssh: ssh -L 7474:127.0.0.1:7474)")
		return stop
	}
	if err := cmd.Start(); err != nil {
		fmt.Fprintln(os.Stderr, "fleet console: could not open a browser:", err)
		return stop
	}
	go func() { _ = cmd.Wait() }()
	return stop
}
