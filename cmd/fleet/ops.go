package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"
	"time"

	"github.com/rutts29/fleet/internal/api"
	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/lease"
)

// The operator's commands (review E1, E4): drain, reload, evict, revoke, gc, health.
// Each but health needs the human's token, which only the host can read.

// daemonRetry is how long an agent's tools keep trying a fleetd that is down: the
// flag, else FLEET_DAEMON_RETRY, else config daemon_retry where .fleet is readable
// (on the host; in a container FLEET_DIR is the socket's directory), else 30 s.
func daemonRetry(dir string, flagValue time.Duration) time.Duration {
	if flagValue > 0 {
		return flagValue
	}
	if v := os.Getenv("FLEET_DAEMON_RETRY"); v != "" {
		if d, err := time.ParseDuration(v); err == nil && d >= 0 {
			return d
		}
	}
	if cfg, err := api.LoadConfig(dir); err == nil {
		if d, err := cfg.Retry(); err == nil {
			return d
		}
	}
	return api.DefaultDaemonRetry
}

// waitingNote is what a person (stderr) is told while a tool waits for fleetd, so an
// interactive session sees why the call is slow. The client says when (first, then every 5 s).
func waitingNote(w io.Writer) func(error, time.Duration, time.Duration) {
	return func(err error, waited, bound time.Duration) {
		_, _ = fmt.Fprintf(w, "fleet: waiting for fleetd (%v): %s of up to %s\n", err, waited.Round(time.Second), bound)
	}
}

func (c *cli) human(what string) error {
	if agentToken() != "" {
		return fmt.Errorf("%s is for a human: unset FLEET_TOKEN", what)
	}
	return nil
}

// drain: queued and running landings finish, new submits are refused until the next
// daemon start. --wait returns when the lane is empty; --off ends the drain now.
func (c *cli) drain(args []string) error {
	off := c.fs.Bool("off", false, "end the drain now: take new landings again")
	wait := c.fs.Bool("wait", false, "return when the lane is empty")
	timeout := c.fs.Duration("timeout", 30*time.Minute, "with --wait: give up after this long")
	if _, err := c.parse(args, ""); err != nil {
		return err
	}
	if err := c.human("drain"); err != nil {
		return err
	}
	cl, err := c.client()
	if err != nil {
		return err
	}
	var h api.Health
	if _, err := cl.Call(c.ctx, "POST", "/v1/drain", engine.NewKey(), api.DrainRequest{Off: *off}, &h); err != nil {
		return err
	}
	if *wait && !*off {
		deadline := time.Now().Add(*timeout)
		for h.Lane > 0 {
			if !time.Now().Before(deadline) {
				return &landOutcome{code: exitTimedOut, what: fmt.Sprintf("drain: %d job(s) still in the lane after %s (head %s is %s%s)", h.Lane, *timeout, h.Head, h.HeadState, stuck(h))}
			}
			select {
			case <-c.ctx.Done():
				return c.ctx.Err()
			case <-time.After(500 * time.Millisecond):
			}
			if _, err := cl.Call(c.ctx, "GET", "/v1/health", "", nil, &h); err != nil {
				return err
			}
		}
	}
	return c.print(h, func(p *printer) {
		switch {
		case !h.Draining:
			p.printf("not draining: fleetd takes new landings\n")
		case h.Lane == 0:
			p.printf("draining: the lane is empty; restart fleetd now (the restart ends the drain)\n")
		default:
			p.printf("draining: %d job(s) in the lane finish first (head %s is %s%s); new land_submit calls are refused\n", h.Lane, h.Head, h.HeadState, stuck(h))
		}
	})
}

// stuck says why a lane will not empty by itself.
func stuck(h api.Health) string {
	switch {
	case h.HeadState == "needs_human":
		return ": it waits for `fleet land approve|reject`"
	case h.TrunkMoved:
		return ": trunk moved outside fleetd, `fleet queue resume --accept-trunk`"
	case h.Paused:
		return ": the lane is paused, `fleet queue resume`"
	}
	return ""
}

func (c *cli) reload(args []string) error {
	if _, err := c.parse(args, ""); err != nil {
		return err
	}
	if err := c.human("reload"); err != nil {
		return err
	}
	var rep api.ReloadReport
	return c.call("POST", "/v1/reload", nil, &rep, func(p *printer) {
		p.printf("changed: %s\nneeds restart: %s\n", listOr(rep.Changed), listOr(rep.NeedsRestart))
	})
}

func (c *cli) leaseEvict(args []string) error {
	reason := c.fs.String("reason", "", "why: the holder is told it (required)")
	id, err := c.parse(args, "LEASE")
	if err != nil {
		return err
	}
	if err := c.human("lease evict"); err != nil {
		return err
	}
	var res engine.Result
	return c.call("POST", "/v1/leases/"+id+"/evict", api.EvictRequest{Reason: *reason}, &res, func(p *printer) {
		l := res.Lease
		p.printf("evicted %s of %s (epoch now %d) on %s; %s is told on its next call\n", l.ID, l.Agent, l.Epoch, strings.Join(l.Patterns(), " "), l.Agent)
	})
}

func (c *cli) agentRevoke(args []string) error {
	name, err := c.parse(args, "NAME")
	if err != nil {
		return err
	}
	if err := c.human("agent revoke"); err != nil {
		return err
	}
	var res api.Revoked
	return c.call("POST", "/v1/agents/"+name+"/revoke", nil, &res, func(p *printer) {
		var ids []string
		for _, l := range res.LiveLeases {
			ids = append(ids, fmt.Sprintf("%s (until %s)", l.ID, l.ExpiresAt.Local().Format(time.TimeOnly)))
		}
		p.printf("revoked %s: its calls get 401 from now on\n  its live leases run out by TTL (evict one to free it now): %s\n  its queued jobs stay in the lane: %s\n",
			res.Agent, listOr(ids), listOr(res.QueuedJobs))
		if len(res.QueuedJobs) > 0 {
			p.printf("  to stop them: fleet land reject JOB --message WHY, for each (any job not yet landing; one already landing finishes)\n")
		}
		p.printf("  its workspace: fleet agent setup NEW --workspace W --take-over gives it to a new agent\n")
	})
}

func (c *cli) gc(args []string) error {
	var req api.GCRequest
	c.fs.BoolVar(&req.Apply, "apply", false, "delete; without it, only say what would go")
	c.fs.IntVar(&req.Keep, "keep", 20, "keep the baselines of trunk's last N commits")
	c.fs.StringVar(&req.DepsAge, "deps-age", "168h", "remove dependency caches built longer ago than this (only while the lane is empty)")
	if _, err := c.parse(args, ""); err != nil {
		return err
	}
	if err := c.human("gc"); err != nil {
		return err
	}
	var rep api.GCReport
	return c.call("POST", "/v1/gc", req, &rep, func(p *printer) {
		verb := "would remove"
		if rep.Applied {
			verb = "removed"
		}
		p.printf("%s %d landing ref(s) of landed or rejected jobs (kept %d of jobs in the lane)\n", verb, len(rep.Refs), len(rep.RefsKept))
		p.printf("%s %d baseline(s), %s (kept %d)\n", verb, len(rep.Baselines), mib(rep.BaselineBytes), len(rep.BaselinesKept))
		if rep.DepsSkipped != "" {
			p.printf("dependency caches: skipped: %s\n", rep.DepsSkipped)
		} else {
			p.printf("%s %d dependency cache(s), %s (kept %d)\n", verb, len(rep.Deps), mib(rep.DepsBytes), len(rep.DepsKept))
		}
		if !rep.Applied {
			p.printf("dry run: pass --apply to delete\n")
		}
	})
}

func (c *cli) health(args []string) error {
	if _, err := c.parse(args, ""); err != nil {
		return err
	}
	var h api.Health
	return c.call("GET", "/v1/health", nil, &h, func(p *printer) {
		p.printf("ok\tlast event %d\tlane %d\tdraining %t\tpaused %t\n", h.LastEventID, h.Lane, h.Draining, h.Paused)
	})
}

func listOr(s []string) string {
	if len(s) == 0 {
		return "none"
	}
	return strings.Join(s, ", ")
}

func mib(n int64) string { return fmt.Sprintf("%.1f MiB", float64(n)/(1<<20)) }

// evictedLine is an eviction notice as a person or an agent's shell reads it.
func evictedLine(ls []lease.Lease) string {
	var b strings.Builder
	for _, l := range ls {
		if l.Evicted != nil {
			fmt.Fprintf(&b, "fleet: warning: your lease %s on %s was evicted by the %s at %s: %q\n", l.ID, strings.Join(safeList(l.Patterns()), " "),
				l.Evicted.By, l.Evicted.At.Local().Format(time.TimeOnly), l.Evicted.Reason)
		}
	}
	return strings.TrimSuffix(b.String(), "\n")
}

// mcpRetry is the MCP server's bound: what fleetd serves (daemon_retry in /v1/status) when
// it answers at session start, else the same sources as the hook's.
func mcpRetry(ctx context.Context, cl *api.Client, dir string) time.Duration {
	ctx, cancel := context.WithTimeout(ctx, 2*time.Second)
	defer cancel()
	var st api.Status
	if _, err := cl.Call(ctx, "GET", "/v1/status", "", nil, &st); err == nil {
		if d, err := time.ParseDuration(st.DaemonRetry); err == nil && os.Getenv("FLEET_DAEMON_RETRY") == "" {
			return d
		}
	}
	return daemonRetry(dir, 0)
}

func ttlString(d time.Duration) string {
	if d <= 0 {
		return ""
	}
	return d.String()
}

func (c *cli) baselineStatus(args []string) error {
	if _, err := c.parse(args, ""); err != nil {
		return err
	}
	if err := c.human("baseline status"); err != nil {
		return err
	}
	var st api.BaselineStatus
	return c.call("GET", "/v1/baseline", nil, &st, func(p *printer) {
		p.printf("trunk %s: %d test(s) carried as required although trunk does not pass them\n", st.Trunk, len(st.Carried))
		for _, t := range st.Carried {
			p.printf("  %s  outcome %s  since %s\n", t.Test, t.Outcome, t.Since)
		}
	})
}

// baselineAccept takes test ids and flags in any order (flag stops at the first id).
func (c *cli) baselineAccept(args []string) error {
	var req api.BaselineAcceptRequest
	c.fs.StringVar(&req.Reason, "reason", "", "why trunk no longer passes them (required; kept in the log)")
	c.fs.BoolVar(&req.All, "all", false, "every carried test")
	for {
		if err := c.fs.Parse(args); err != nil {
			return err
		}
		if c.fs.NArg() == 0 {
			break
		}
		req.Tests, args = append(req.Tests, c.fs.Arg(0)), c.fs.Args()[1:]
	}
	if req.Reason == "" || req.All == (len(req.Tests) > 0) {
		return errors.New("baseline accept: give test ids or --all, and --reason")
	}
	if err := c.human("baseline accept"); err != nil {
		return err
	}
	var res api.BaselineAccepted
	return c.call("POST", "/v1/baseline/accept", req, &res, func(p *printer) {
		p.printf("trunk %s: no longer required (event %v):\n", res.Trunk, res.EventIDs)
		for _, t := range res.Accepted {
			p.printf("  %s  (%s since %s)\n", t.Test, t.Outcome, t.Since)
		}
	})
}
