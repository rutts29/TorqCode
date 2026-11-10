package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"text/tabwriter"
	"time"
	"unicode"

	"github.com/rutts29/fleet/internal/api"
	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/eventlog"
	"github.com/rutts29/fleet/internal/gitx"
)

type initResult struct {
	Dir    string `json:"dir"`
	Trunk  string `json:"trunk"`
	Head   string `json:"head"`
	Main   string `json:"main"`
	Seeded bool   `json:"seeded"` // false on a re-run: trunk's main is fleetd's and is never moved by init
}

// initRepo makes .fleet/ with a bare trunk.git seeded from the checkout's
// HEAD, writes the default config, hides .fleet/ from git, and adds a
// `fleet` remote so the human can fetch trunk. GitHub remotes are untouched.
// Every step checks before it acts, so running it twice changes nothing.
func (c *cli) initRepo(args []string) error {
	repo := c.fs.String("repo", ".", "the git checkout to set up")
	if _, err := c.parse(args, ""); err != nil {
		return err
	}
	ctx := c.ctx
	top, err := gitx.Run(ctx, *repo, "rev-parse", "--show-toplevel")
	if err != nil {
		return fmt.Errorf("%s is not a git checkout: %w", *repo, err)
	}
	head, err := gitx.Run(ctx, top, "rev-parse", "HEAD")
	if err != nil {
		return err
	}
	r := initResult{Dir: filepath.Join(top, ".fleet"), Head: head}
	r.Trunk = filepath.Join(r.Dir, "trunk.git")
	if err := os.MkdirAll(r.Dir, 0o700); err != nil {
		return fmt.Errorf("make .fleet: %w", err)
	}
	if _, err := os.Stat(filepath.Join(r.Trunk, "HEAD")); errors.Is(err, os.ErrNotExist) {
		if _, err := gitx.Run(ctx, top, "init", "--quiet", "--bare", "--initial-branch=main", r.Trunk); err != nil {
			return err
		}
	}
	r.Main, err = gitx.Run(ctx, top, "--git-dir", r.Trunk, "rev-parse", "--verify", "--quiet", "refs/heads/main")
	if err != nil { // no main yet: seed it from the checkout's HEAD commit
		if _, err := gitx.Run(ctx, top, "--git-dir", r.Trunk, "fetch", "--quiet", "--no-tags", top, "HEAD:refs/heads/main"); err != nil {
			return err
		}
		r.Main, r.Seeded = head, true
	}
	cfgPath := filepath.Join(r.Dir, "config.json")
	if _, err := os.Stat(cfgPath); errors.Is(err, os.ErrNotExist) {
		b, err := json.MarshalIndent(api.DefaultConfig(), "", "  ")
		if err == nil {
			err = os.WriteFile(cfgPath, append(b, '\n'), 0o600)
		}
		if err != nil {
			return fmt.Errorf("write config: %w", err)
		}
	}
	if err := excludeFleet(c, top); err != nil {
		return err
	}
	if err := c.recordTrunkStart(r.Dir, r.Main); err != nil {
		return err
	}
	if url, err := gitx.Run(ctx, top, "remote", "get-url", "fleet"); err != nil {
		if _, err := gitx.Run(ctx, top, "remote", "add", "fleet", r.Trunk); err != nil {
			return err
		}
	} else if url != r.Trunk {
		return fmt.Errorf("a remote named fleet already points at %s, not %s; remove it and rerun", url, r.Trunk)
	}
	return c.print(r, func(p *printer) {
		p.printf("fleet set up in %s\n  trunk %s (main %s)\n  fetch it with: git fetch fleet\n  start the daemon: fleetd --dir %s\n", r.Dir, r.Trunk, r.Main[:12], r.Dir)
	})
}

// recordTrunkStart gives the external-move check its starting point: the tip
// trunk had when fleet took it over. It appends directly to the log since no
// daemon is running; if one is, it recorded the tip itself when it started, and
// the log has one writer.
func (c *cli) recordTrunkStart(dir, tip string) error {
	lock, err := os.OpenFile(filepath.Join(dir, "fleetd.lock"), os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return fmt.Errorf("open lock: %w", err)
	}
	defer func() { _ = lock.Close() }()
	if err := syscall.Flock(int(lock.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		return nil // fleetd holds it
	}
	log, err := eventlog.Open(c.ctx, filepath.Join(dir, "events.db"))
	if err != nil {
		return err
	}
	return errors.Join(engine.RecordTrunkInit(c.ctx, log, tip, time.Now()), log.Close())
}

func excludeFleet(c *cli, top string) error {
	p, err := gitx.Run(c.ctx, top, "rev-parse", "--git-path", "info/exclude")
	if err != nil {
		return err
	}
	if !filepath.IsAbs(p) {
		p = filepath.Join(top, p)
	}
	b, err := os.ReadFile(p)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return fmt.Errorf("read exclude: %w", err)
	}
	if slices.Contains(strings.Split(string(b), "\n"), ".fleet/") {
		return nil
	}
	if len(b) > 0 && !strings.HasSuffix(string(b), "\n") {
		b = append(b, '\n')
	}
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
		return fmt.Errorf("make info dir: %w", err)
	}
	return os.WriteFile(p, append(b, ".fleet/\n"...), 0o644)
}

// print writes v as JSON with --json, otherwise runs human through a
// tab-aligned printer.
func (c *cli) print(v any, human func(*printer)) error {
	if c.json {
		enc := json.NewEncoder(c.out)
		enc.SetIndent("", "  ")
		return enc.Encode(v)
	}
	tw := tabwriter.NewWriter(c.out, 0, 4, 2, ' ', 0)
	p := &printer{w: tw}
	human(p)
	return errors.Join(p.err, tw.Flush())
}

// printer keeps the first write error so human output stays readable. Every string it
// prints is escaped when it holds a control or invisible format character (shown), so a
// goal, a path pattern, a file name or a test id that an agent wrote cannot move the
// cursor, erase a line or draw a fake row in a person's terminal (surface review F1a).
// fleet's own multi-line text says so by being a trusted value.
type printer struct {
	w   io.Writer
	err error
}

func (p *printer) printf(format string, a ...any) {
	if p.err == nil {
		_, p.err = fmt.Fprintf(p.w, format, shownArgs(a)...)
	}
}

// trusted is text fleet wrote itself (a generated config file), printed as it is.
type trusted string

// shown is a string printed safely: as it is when every rune is printable, else quoted
// with Go escapes, as %q would. %q itself still quotes it once.
type shown string

func (s shown) Format(f fmt.State, verb rune) {
	t := string(s)
	if verb != 'q' {
		t = safeText(t)
	}
	_, _ = fmt.Fprintf(f, fmt.FormatString(f, verb), t)
}

// safeText is s, or s quoted when it holds a character a terminal acts on (C0 and C1
// controls, DEL, tab and newline included) or one that reorders or hides text.
func safeText(s string) string {
	if strings.IndexFunc(s, func(r rune) bool { return unicode.IsControl(r) || unicode.Is(unicode.Cf, r) }) < 0 {
		return s
	}
	return strconv.Quote(s)
}

func shownArgs(a []any) []any {
	out := make([]any, len(a))
	for i, v := range a {
		switch x := v.(type) {
		case trusted:
			out[i] = string(x)
		case string:
			out[i] = shown(x)
		case []string:
			ss := make([]string, len(x))
			for j, e := range x {
				ss[j] = safeText(e)
			}
			out[i] = ss
		case error:
			out[i] = shown(x.Error())
		default:
			out[i] = v
		}
	}
	return out
}
