// Command fleet is the CLI for fleetd: set up a repo, register agents,
// take and release leases, and read the board and the event log.
package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/url"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"github.com/rutts29/fleet/internal/api"
	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/lease"
)

// Exit codes: 0 ok, 1 error, 2 denied or rejected, 3 parked for a human, 4 timed out.
const (
	exitOK       = 0
	exitError    = 1
	exitDenied   = 2
	exitParked   = 3
	exitTimedOut = 4
)

const usage = `usage: fleet <command> [flags]

  init [--repo DIR]                       set up .fleet/ and the trunk remote
  uninstall [--repo DIR] [--force]        remove .fleet/, the remote and the exclude line
  agent register NAME                     mint an agent token (shown once)
  agent setup NAME [--workspace W] [--take-over]   write a session's config into workspace W, then register the agent;
                                          --take-over gives W (made for a revoked agent) to NAME, recorded in the log
  agent command NAME [--workspace W]      print the claude -p command line for that agent
  mcp                                     the MCP server for one agent session (Claude Code starts it)
  hook pre-tool-use                       the edit hook (Claude Code runs it)
  lease acquire --goal G --path P [--path P ...] [--new-path P] [--check NODE=keep|establish] [--wait 30s] [--exclusive]
  lease extend ID --path P [--new-path P] [--wait 30s] [--exclusive]
  lease release ID | --all                give up a lease, or every lease you hold that is not frozen for landing
  lease list                              your live leases (needs FLEET_TOKEN)
  lease check [--commit]                  files you changed outside your leases (the post-commit hook runs this)
  board                                   live intents: who holds what, for which goal, until when
  events [--since N]                      the event log
  status                                  daemon summary
  land submit --lease ID [--workspace-name W | --workspace DIR] [--commit SHA]   queue a commit for landing; prints a job at once
  land wait JOB [--timeout 15m]           block until landed, rejected or parked (exit 0, 2, 3; 4 on timeout)
  land status [JOB]                       one job, or all of them
  land approve JOB [--message M]          land a job parked for a human (a human: no FLEET_TOKEN)
  land reject JOB [--message M]           end any job not yet landing, parked or queued or verifying; jobs built behind it are
                                          verified again. A job already landing always finishes (its ref update may have run) (a human)
  queue pause|resume [--accept-trunk]|status   hold or release the lane (a human); accept a trunk that moved outside fleetd
  digest [--since N]                      what landed after event N, built from the diffs
  drain [--wait [--timeout 30m]] [--off]  finish the lane, refuse new landings until fleetd restarts (a human)
  reload                                  re-read config.json and apply what is safe live (a human; also SIGHUP to fleetd)
  lease evict ID --reason R               take an active lease back; its holder is told on its next call (a human)
  agent revoke NAME                       end an agent's token now; its leases run out by TTL, its queued jobs stay until
                                          you reject them (a human)
  gc [--apply] [--keep N] [--deps-age D]  landing refs, baselines and dependency caches nothing in the lane uses (a human; dry run by default)
  baseline status                         tests trunk's baseline keeps as required although trunk fails them (a human)
  baseline accept TEST... | --all --reason R   stop requiring them: trunk changed on purpose (a human; recorded in the log)
  console [--addr A] [--open] [--replay DIR] [--allow-remote]   a read-only web console of this fleet on 127.0.0.1:7474
                                          (a human); --replay serves a recorded run's event log, scrubbable to any event
  health                                  liveness, last event id, lane and drain state (no token needed)
  export BRANCH [--remote R] [--force]    push trunk's main to refs/heads/BRANCH on your remote for a pull request (a human, on the host;
                                          never the remote's default branch: pushing to GitHub's main stays your decision, --force-default)

Common flags: --dir (or FLEET_DIR, or found by walking up), --json.
Agent calls read their token from FLEET_TOKEN, or from the file FLEET_TOKEN_FILE names.`

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	code := run(ctx, os.Args[1:], os.Stdout)
	stop()
	os.Exit(code)
}

func run(ctx context.Context, args []string, out io.Writer) int {
	if len(args) == 0 {
		fmt.Fprintln(os.Stderr, usage)
		return exitError
	}
	cmd, rest := args[0], args[1:]
	if (cmd == "agent" || cmd == "lease" || cmd == "land" || cmd == "queue" || cmd == "baseline") && len(rest) > 0 {
		cmd, rest = cmd+" "+rest[0], rest[1:]
	}
	// A warning on any reply reaches the agent's terminal, on stderr so --json output stays parseable.
	var warned api.WarningSink
	ctx = api.WithWarningSink(ctx, &warned)
	defer func() {
		if w := warned.Warning(); w != nil && len(w.OutOfLease) > 0 {
			fmt.Fprintln(os.Stderr, warningLine(w)) // its paths are escaped there
		}
		if w := warned.Warning(); w != nil && len(w.Evicted) > 0 {
			fmt.Fprintln(os.Stderr, evictedLine(w.Evicted)) // its patterns are escaped there
		}
	}()
	c := &cli{ctx: ctx, out: out, fs: flag.NewFlagSet("fleet "+cmd, flag.ContinueOnError)}
	c.fs.StringVar(&c.dir, "dir", os.Getenv("FLEET_DIR"), "the .fleet directory")
	c.fs.BoolVar(&c.json, "json", false, "print JSON")
	var err error
	switch cmd {
	case "init":
		err = c.initRepo(rest)
	case "uninstall":
		err = c.uninstall(rest)
	case "agent register":
		err = c.register(rest)
	case "agent setup":
		err = c.agentSetup(rest)
	case "agent command":
		err = c.agentPrintCommand(rest)
	case "mcp":
		err = c.mcpServe(rest)
	case "hook":
		err = c.hookCmd(rest)
	case "lease acquire", "lease extend":
		err = c.acquireOrExtend(cmd == "lease extend", rest)
	case "lease release":
		err = c.transition(strings.TrimPrefix(cmd, "lease "), rest)
	case "lease list", "board":
		err = c.board(cmd == "lease list", rest)
	case "lease check":
		err = c.leaseCheck(rest)
	case "events":
		err = c.events(rest)
	case "status":
		err = c.status(rest)
	case "land submit":
		err = c.landSubmit(rest)
	case "land wait":
		err = c.landWait(rest)
	case "land status":
		err = c.landStatus(rest)
	case "land approve", "land reject":
		err = c.landDecide(strings.TrimPrefix(cmd, "land "), rest)
	case "queue pause", "queue resume":
		err = c.queueControl(strings.TrimPrefix(cmd, "queue "), rest)
	case "queue status":
		err = c.queueStatus(rest)
	case "digest":
		err = c.digest(rest)
	case "export":
		err = c.export(rest)
	case "drain":
		err = c.drain(rest)
	case "reload":
		err = c.reload(rest)
	case "lease evict":
		err = c.leaseEvict(rest)
	case "agent revoke":
		err = c.agentRevoke(rest)
	case "gc":
		err = c.gc(rest)
	case "baseline status":
		err = c.baselineStatus(rest)
	case "baseline accept":
		err = c.baselineAccept(rest)
	case "health":
		err = c.health(rest)
	case "console":
		err = c.consoleCmd(rest)
	case "workspace", "sync":
		err = c.workspaceCmd(cmd, rest)
	case "help", "-h", "--help":
		if _, err := fmt.Fprintln(out, usage); err != nil {
			return exitError
		}
		return exitOK
	default:
		fmt.Fprintf(os.Stderr, "fleet: unknown command %q\n%s\n", cmd, usage)
		return exitError
	}
	var denied *deniedError
	var outcome *landOutcome
	var hook *hookBlocked
	switch {
	case err == nil:
		return exitOK
	case errors.As(err, &hook):
		fmt.Fprintln(os.Stderr, "fleet:", safeText(hook.Error()))
		return exitHookBlock
	case errors.As(err, &denied):
		return exitDenied
	case errors.As(err, &outcome):
		fmt.Fprintln(os.Stderr, "fleet:", safeText(outcome.what))
		return outcome.code
	case errors.Is(err, flag.ErrHelp):
		return exitOK
	}
	fmt.Fprintln(os.Stderr, "fleet:", safeText(err.Error())) // a refusal can quote what an agent wrote
	return exitError
}

type cli struct {
	ctx      context.Context
	out      io.Writer
	fs       *flag.FlagSet
	dir      string
	json     bool
	approved bool // --human-approved, confirmed at the terminal: send the human's token along
}

type deniedError struct{ reason lease.Reason }

func (d *deniedError) Error() string { return "denied: " + string(d.reason) }

// parse parses flags, allowing one positional argument before or among them.
func (c *cli) parse(args []string, positional string) (string, error) {
	if err := c.fs.Parse(args); err != nil {
		return "", err
	}
	if positional == "" {
		if c.fs.NArg() > 0 {
			return "", fmt.Errorf("unexpected argument %q", c.fs.Arg(0))
		}
		return "", nil
	}
	if c.fs.NArg() == 0 {
		return "", fmt.Errorf("missing %s", positional)
	}
	val := c.fs.Arg(0)
	if err := c.fs.Parse(c.fs.Args()[1:]); err != nil {
		return "", err
	}
	if c.fs.NArg() > 0 {
		return "", fmt.Errorf("unexpected argument %q", c.fs.Arg(0))
	}
	return val, nil
}

// client finds the .fleet directory: --dir, $FLEET_DIR, the nearest .fleet above the
// working directory, or, inside a workspace, the one its git config names (fleet.dir),
// as `fleet sync` does: a workspace is not under the repository it came from.
func (c *cli) client() (*api.Client, error) {
	if c.dir == "" {
		dir, err := c.wsFleetDir()
		if err != nil {
			return nil, err
		}
		c.dir = dir
	}
	// Without an agent token, the caller is the human on this host: the human's token
	// is in .fleet, which only the host can read (review A, F2).
	human, herr := api.HumanToken(c.dir, false)
	token := agentToken()
	if token == "" {
		token = human
	}
	cl := api.NewDirClient(c.dir, token)
	if c.approved {
		if herr != nil || human == "" {
			return nil, fmt.Errorf("--human-approved needs the human's token in %s: %w", filepath.Join(c.dir, api.HumanTokenFile), herr)
		}
		cl = cl.ApprovedBy(human)
	}
	return cl, nil
}

// agentToken is the caller's identity. A token file lets an agent's tools have it
// without it being in the environment the agent's shell commands inherit, where
// an `env` would print it into the logs. An unreadable file means no token: fleetd
// then refuses the call, and the hook fails closed.
func agentToken() string {
	if t := os.Getenv("FLEET_TOKEN"); t != "" {
		return t
	}
	if f := os.Getenv("FLEET_TOKEN_FILE"); f != "" {
		if b, err := os.ReadFile(f); err == nil {
			return strings.TrimSpace(string(b))
		}
	}
	return ""
}

// call runs one request with a fresh idempotency key, so a transport retry
// of this invocation is safe, and prints the reply.
func (c *cli) call(method, path string, in, out any, human func(*printer)) error {
	cl, err := c.client()
	if err != nil {
		return err
	}
	code, err := cl.Call(c.ctx, method, path, engine.NewKey(), in, out)
	if err != nil {
		return err
	}
	if err := c.print(out, human); err != nil {
		return fmt.Errorf("print: %w", err)
	}
	if res, ok := out.(*engine.Result); ok && code == 409 && res.Denial != nil {
		return &deniedError{reason: res.Denial.Reason}
	}
	return nil
}

func (c *cli) register(args []string) error {
	name, err := c.parse(args, "NAME")
	if err != nil {
		return err
	}
	var res api.RegisterResponse
	return c.call("POST", "/v1/agents", api.RegisterRequest{Name: name}, &res, func(p *printer) {
		p.printf("registered %s (the token is shown once; the log keeps only its SHA-256)\nexport FLEET_TOKEN=%s\n", res.Agent, res.Token)
	})
}

type multi []string

func (m *multi) String() string     { return strings.Join(*m, ",") }
func (m *multi) Set(v string) error { *m = append(*m, v); return nil }

func (c *cli) acquireOrExtend(extend bool, args []string) error {
	var req api.LeaseRequest
	var paths, newPaths, checks multi
	var wait time.Duration
	c.fs.StringVar(&req.Goal, "goal", "", "what this lease is for (shown to other agents)")
	c.fs.Var(&paths, "path", "path, directory or glob to lease (repeatable)")
	c.fs.Var(&newPaths, "new-path", "file or glob you will create (repeatable)")
	c.fs.Var(&checks, "check", "pytest node id with =keep or =establish (repeatable)")
	c.fs.DurationVar(&wait, "wait", 0, "block up to this long if the paths are held")
	c.fs.BoolVar(&req.HumanApproved, "human-approved", false, "allow a root glob (needs a terminal)")
	c.fs.BoolVar(&req.Exclusive, "exclusive", false, "no other agent may overlap this lease (lease_mode shared; a rename, a reformat, a migration)")
	positional := ""
	if extend {
		positional = "lease ID"
	}
	id, err := c.parse(args, positional)
	if err != nil {
		return err
	}
	if req.HumanApproved {
		if err := confirmOnTTY(fmt.Sprintf("approve %s for %v", strings.Join(paths, " "), req.Goal)); err != nil {
			return err
		}
		c.approved, req.HumanApproved = true, false // fleetd reads the approval from the human's token, not the body
	}
	req.Paths, req.NewPaths = paths, newPaths
	if wait > 0 {
		req.Wait = wait.String()
	}
	for _, ch := range checks {
		node, mode, ok := strings.Cut(ch, "=")
		if !ok || (mode != string(lease.Keep) && mode != string(lease.Establish)) {
			return fmt.Errorf("--check %q: want NODE=keep or NODE=establish", ch)
		}
		req.Checks = append(req.Checks, lease.Check{Node: node, Mode: lease.CheckMode(mode)})
	}
	path := "/v1/leases"
	if extend {
		path += "/" + url.PathEscape(id) + "/extend"
	}
	var res engine.Result
	return c.call("POST", path, req, &res, func(p *printer) { p.result(res) })
}

func (c *cli) transition(action string, args []string) error {
	all := c.fs.Bool("all", false, "every lease you hold that is not frozen for landing")
	if err := c.fs.Parse(args); err != nil {
		return err
	}
	if *all {
		return c.releaseAll()
	}
	id, err := c.parse(args, "lease ID")
	if err != nil {
		return err
	}
	var res engine.Result
	return c.call("POST", "/v1/leases/"+url.PathEscape(id)+"/"+action, nil, &res, func(p *printer) { p.result(res) })
}

// releaseAll gives up what an agent still holds when its session ended without
// landing, so others are not blocked for the rest of the TTL. A frozen lease
// belongs to a job in the lane and is left alone: the landing settles it.
func (c *cli) releaseAll() error {
	if agentToken() == "" {
		return errors.New("lease release --all needs the agent's token")
	}
	cl, err := c.client()
	if err != nil {
		return err
	}
	var b api.Board
	if _, err := cl.Call(c.ctx, "GET", "/v1/board?mine=1", "", nil, &b); err != nil {
		return err
	}
	out := struct {
		Released []string `json:"released"`
		Frozen   []string `json:"frozen"`
	}{Released: []string{}, Frozen: []string{}}
	for _, l := range b.Leases {
		if l.Status == lease.Frozen {
			out.Frozen = append(out.Frozen, l.ID)
			continue
		}
		var res engine.Result
		if _, err := cl.Call(c.ctx, "POST", "/v1/leases/"+url.PathEscape(l.ID)+"/release", engine.NewKey(), nil, &res); err != nil {
			return err
		}
		if res.Denial == nil {
			out.Released = append(out.Released, l.ID)
		}
	}
	return c.print(out, func(p *printer) {
		p.printf("released %d lease(s) %s; left %d frozen for landing %s\n", len(out.Released), strings.Join(out.Released, " "), len(out.Frozen), strings.Join(out.Frozen, " "))
	})
}

func (p *printer) result(res engine.Result) {
	if d := res.Denial; d != nil {
		p.printf("denied (%s): %s\n", d.Reason, strings.Join(d.Paths, " "))
		for _, b := range d.Blockers {
			until := "its landing resolves (frozen)"
			if !b.FreeAt.IsZero() {
				until = b.FreeAt.Local().Format(time.RFC3339)
			}
			p.printf("  held by %s in %s for goal %q until %s: %s\n", b.Agent, b.LeaseID, b.Goal, until, strings.Join(b.Paths, " "))
		}
		if d.Reason == lease.Deadlock {
			p.printf("  waiting would deadlock: release or land what you hold, then retry\n")
		}
		return
	}
	if l := res.Lease; l != nil {
		p.printf("%s %s epoch %d %s until %s: %s\n", l.ID, l.Status, l.Epoch, l.Agent, l.ExpiresAt.Local().Format(time.RFC3339), strings.Join(l.Patterns(), " "))
		if l.Shared {
			p.printf("  shared: other agents may work in these files too; a real conflict is found at landing\n")
		}
	}
	for _, o := range res.Others {
		p.printf("  also here: %s in %s for goal %q: %s\n", o.Agent, o.LeaseID, o.Goal, strings.Join(o.Paths, " "))
	}
	for _, d := range res.Dropped {
		p.printf("  %s is a hot file: not leased, handled by union-merge at landing\n", d)
	}
}

func (c *cli) board(mine bool, args []string) error {
	if _, err := c.parse(args, ""); err != nil {
		return err
	}
	path := "/v1/board"
	if mine {
		if agentToken() == "" {
			return errors.New("lease list needs FLEET_TOKEN")
		}
		path += "?mine=1"
	}
	var b api.Board
	return c.call("GET", path, nil, &b, func(p *printer) {
		p.printf("LEASE\tAGENT\tEPOCH\tSTATUS\tUNTIL\tGOAL\tPATHS\n")
		for _, l := range b.Leases {
			p.printf("%s\t%s\t%d\t%s\t%s\t%s\t%s\n", l.ID, l.Agent, l.Epoch, l.Status, l.ExpiresAt.Local().Format(time.TimeOnly), l.Goal, strings.Join(l.Patterns(), " "))
		}
		for _, w := range b.Waits {
			since := "-"
			if !w.Since.IsZero() {
				since = fmt.Sprintf("since %s (%s)", w.Since.Local().Format(time.TimeOnly), time.Since(w.Since).Round(time.Second))
			}
			p.printf("-\t%s\t-\twaiting\t%s\t-\t%s\n", w.Agent, since, strings.Join(w.Patterns, " "))
		}
	})
}

// safeList escapes each string as the printer does (safeText).
func safeList(ss []string) []string {
	out := make([]string, len(ss))
	for i, v := range ss {
		out[i] = safeText(v)
	}
	return out
}

// warningLine is the early warning as a person or an agent's shell reads it.
func warningLine(w *api.Warning) string {
	more := ""
	if w.More > 0 {
		more = fmt.Sprintf(" and %d more", w.More)
	}
	return fmt.Sprintf("fleet: warning: outside your lease: %s%s. %s", strings.Join(safeList(w.OutOfLease), " "), more, w.Next)
}

// leaseCheck asks fleetd to look at this agent's workspace now. Clean means silent:
// the post-commit hook runs this on every commit.
func (c *cli) leaseCheck(args []string) error {
	commit := c.fs.Bool("commit", false, "the post-commit hook is asking: record it as such")
	if _, err := c.parse(args, ""); err != nil {
		return err
	}
	if agentToken() == "" {
		return errors.New("lease check needs the agent's token")
	}
	path := "/v1/workspace/check"
	if *commit {
		path += "?via=" + string(lease.WarnCommit)
	}
	ctx, cancel := context.WithTimeout(c.ctx, 10*time.Second) // a commit must not wait long on advice
	defer cancel()
	c.ctx = ctx
	var res api.WorkspaceCheck
	return c.call("POST", path, nil, &res, func(p *printer) {
		if res.Warning != nil {
			p.printf("%s\n", warningLine(res.Warning))
		}
	})
}

func (c *cli) events(args []string) error {
	since := c.fs.Int64("since", 0, "only events after this id")
	if _, err := c.parse(args, ""); err != nil {
		return err
	}
	var evs []struct {
		ID             int64           `json:"id"`
		Type           string          `json:"type"`
		SchemaVersion  int             `json:"schema_version"`
		IdempotencyKey string          `json:"idempotency_key"`
		Actor          string          `json:"actor"`
		Payload        json.RawMessage `json:"payload"`
		CreatedAt      time.Time       `json:"created_at"`
	}
	return c.call("GET", fmt.Sprintf("/v1/events?since=%d&limit=10000", *since), nil, &evs, func(p *printer) {
		p.printf("ID\tTIME\tTYPE\tACTOR\tPAYLOAD\n")
		for _, e := range evs {
			payload := string(e.Payload)
			if len(payload) > 110 {
				payload = payload[:107] + "..."
			}
			p.printf("%d\t%s\t%s\t%s\t%s\n", e.ID, e.CreatedAt.Local().Format("15:04:05.000"), e.Type, e.Actor, payload)
		}
	})
}

func (c *cli) status(args []string) error {
	if _, err := c.parse(args, ""); err != nil {
		return err
	}
	var st api.Status
	return c.call("GET", "/v1/status", nil, &st, func(p *printer) {
		p.printf("fleetd on %s\n  events %d, epoch %d, live leases %d, waiting %d\n  agents %s\n  lease TTL %s (renew step %s), max %d patterns, hot files %s\n  lease wait %s (acquire, extend), ticket wait %s (one lease_wait call)\n",
			c.dir, st.LastEventID, st.Epoch, st.LiveLeases, st.Waiting, strings.Join(st.Agents, " "), st.LeaseTTL, st.RenewStep, st.MaxPatterns, strings.Join(st.HotFiles, " "), st.LeaseWait, st.TicketWait)
		p.printf("  lease mode %s (config lease_mode; a request may still ask for exclusive)\n", st.LeaseMode)
	})
}

// confirmOnTTY asks on the controlling terminal, not stdin, so an agent
// piping into the CLI cannot approve its own root glob. It is a speed bump,
// not a security boundary: anything running as the user can reach a tty.
func confirmOnTTY(what string) error {
	tty, err := os.OpenFile("/dev/tty", os.O_RDWR, 0)
	if err != nil {
		return fmt.Errorf("--human-approved needs a human at a terminal: %w", err)
	}
	defer func() { _ = tty.Close() }()
	if _, err := fmt.Fprintf(tty, "fleet: %s? type yes: ", what); err != nil {
		return fmt.Errorf("prompt: %w", err)
	}
	line, err := bufio.NewReader(tty).ReadString('\n')
	if err != nil || strings.TrimSpace(line) != "yes" {
		return errors.New("--human-approved: not confirmed")
	}
	return nil
}

// humanTokenOrEmpty is the host's human token for the human-only routes (register an
// agent, record a workspace); empty when .fleet has none, so the server's 401 says why.
func humanTokenOrEmpty(dir string) string {
	tok, err := api.HumanToken(dir, false)
	if err != nil {
		return ""
	}
	return tok
}
