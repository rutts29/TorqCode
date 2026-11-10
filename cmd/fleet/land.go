package main

import (
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/rutts29/fleet/internal/api"
	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/gitx"
	"github.com/rutts29/fleet/internal/queue"
)

// landOutcome is a land wait that ended with something other than a landing.
// Its code tells a script what happened without parsing the output.
type landOutcome struct {
	code int
	what string
}

func (o *landOutcome) Error() string { return o.what }

func (c *cli) landSubmit(args []string) error {
	var req api.SubmitRequest
	name := c.fs.String("workspace-name", os.Getenv("FLEET_WORKSPACE"), "the workspace holding the commit (default: this checkout's)")
	path := c.fs.String("workspace", "", "path form, for a person on a plain clone: the checkout holding the commit; fleetd needs allow_path_landing")
	commit := c.fs.String("commit", "HEAD", "the commit to land")
	c.fs.StringVar(&req.LeaseID, "lease", "", "the lease this change was made under")
	if _, err := c.parse(args, ""); err != nil {
		return err
	}
	if req.LeaseID == "" {
		return errors.New("--lease is required")
	}
	checkout := "."
	if *path != "" {
		checkout = *path
	}
	top, err := gitx.Run(c.ctx, checkout, "rev-parse", "--show-toplevel")
	if err != nil {
		return fmt.Errorf("%s is not a git checkout: %w", checkout, err)
	}
	if *path != "" {
		if req.Workspace, err = filepath.Abs(top); err != nil {
			return fmt.Errorf("workspace path: %w", err)
		}
	} else if req.WorkspaceName = *name; req.WorkspaceName == "" {
		if req.WorkspaceName, err = gitx.Run(c.ctx, top, "config", "--get", "fleet.workspace"); err != nil || req.WorkspaceName == "" {
			return errors.New("not a fleet workspace: run this in one, or pass --workspace-name")
		}
	}
	if req.Candidate, err = gitx.Run(c.ctx, top, "rev-parse", "--verify", *commit+"^{commit}"); err != nil {
		return err
	}
	var res engine.Result
	return c.call("POST", "/v1/land", req, &res, func(p *printer) {
		if res.Denial != nil {
			p.result(res)
			return
		}
		if res.Job != nil {
			p.job(*res.Job)
		}
	})
}

func (c *cli) landWait(args []string) error {
	timeout := c.fs.Duration("timeout", 15*time.Minute, "how long to block")
	id, err := c.parse(args, "job ID")
	if err != nil {
		return err
	}
	var res api.WaitResponse
	path := "/v1/land/" + url.PathEscape(id) + "/wait?timeout=" + url.QueryEscape(timeout.String())
	if err := c.call("GET", path, nil, &res, func(p *printer) { p.job(res.Job) }); err != nil {
		return err
	}
	switch {
	case res.TimedOut:
		return &landOutcome{exitTimedOut, fmt.Sprintf("timed out with %s still %s", id, res.Job.State)}
	case res.Job.State == queue.Rejected:
		return &landOutcome{exitDenied, fmt.Sprintf("%s rejected", id)}
	case res.Job.State == queue.NeedsHuman:
		return &landOutcome{exitParked, fmt.Sprintf("%s is waiting for a human: fleet land approve|reject %s", id, id)}
	}
	return nil
}

func (c *cli) landStatus(args []string) error {
	if err := c.fs.Parse(args); err != nil {
		return err
	}
	if c.fs.NArg() == 0 {
		var list api.JobList
		return c.call("GET", "/v1/land", nil, &list, func(p *printer) {
			if len(list.Jobs) == 0 {
				p.printf("no landings yet\n")
			}
			for _, j := range list.Jobs {
				p.job(j)
			}
		})
	}
	id, err := c.parse(args, "job ID")
	if err != nil {
		return err
	}
	var res api.JobResponse
	return c.call("GET", "/v1/land/"+url.PathEscape(id), nil, &res, func(p *printer) { p.job(res.Job) })
}

// landDecide is a human approving a parked job, or rejecting any job that is not yet
// landing (surface review F2: queued, verifying or parked; a landing always finishes,
// since its ref update may already have run). Humans have no token.
func (c *cli) landDecide(action string, args []string) error {
	var req api.DecideRequest
	c.fs.StringVar(&req.Message, "message", "", "why (recorded in the log)")
	id, err := c.parse(args, "job ID")
	if err != nil {
		return err
	}
	if agentToken() != "" {
		return fmt.Errorf("land %s is for a human: unset FLEET_TOKEN", action)
	}
	var res api.JobResponse
	return c.call("POST", "/v1/land/"+url.PathEscape(id)+"/"+action, req, &res, func(p *printer) { p.job(res.Job) })
}

func (c *cli) queueControl(action string, args []string) error {
	var req api.ResumeRequest
	if action == "resume" {
		c.fs.BoolVar(&req.AcceptTrunk, "accept-trunk", false, "accept a trunk tip fleetd did not put there")
	}
	if _, err := c.parse(args, ""); err != nil {
		return err
	}
	if agentToken() != "" {
		return fmt.Errorf("queue %s is for a human: unset FLEET_TOKEN", action)
	}
	var st api.QueueStatus
	return c.call("POST", "/v1/queue/"+action, req, &st, func(p *printer) { p.queue(st) })
}

func (c *cli) queueStatus(args []string) error {
	if _, err := c.parse(args, ""); err != nil {
		return err
	}
	var st api.QueueStatus
	return c.call("GET", "/v1/queue", nil, &st, func(p *printer) { p.queue(st) })
}

func (c *cli) digest(args []string) error {
	since := c.fs.Int64("since", 0, "only landings after this event id")
	if _, err := c.parse(args, ""); err != nil {
		return err
	}
	var res api.DigestResponse
	return c.call("GET", fmt.Sprintf("/v1/digest?since=%d", *since), nil, &res, func(p *printer) {
		for _, e := range res.Entries {
			p.printf("%d\t%s\t%s\t%s\tgoal (agent-written): %q\n", e.EventID, e.Job, e.SHA[:12], e.Agent, e.Goal.Text)
			for _, f := range e.Files {
				p.printf("  %s\t%s\t%s\n", f.Status, f.Path, strings.Join(f.Symbols, " "))
			}
		}
		p.printf("cursor %d\n", res.Cursor)
	})
}

func (p *printer) job(j queue.Job) {
	p.printf("%s\t%s\tagent %s\tlease %s\t%s\n", j.ID, j.State, j.Agent, j.LeaseID, j.Candidate[:12])
	if j.Rebased != "" {
		p.printf("  rebased %s on %s, attempt %d\n", j.Rebased[:12], j.Base[:12], j.Attempt)
	}
	if len(j.Flaky) > 0 {
		p.printf("  flaky: %s\n", strings.Join(j.Flaky, " "))
	}
	if f := j.Failing; f != nil {
		p.printf("  step %s failed and is being retried (since %s): %s\n", f.Step, f.Since.Format(time.RFC3339), f.Error)
	}
	if j.State == queue.NeedsHuman && j.Verdict != nil {
		p.printf("  needs a human: %s\n", j.Verdict.Summary)
	}
	if r := j.Rejection; r != nil {
		p.printf("  rejected (%s): %s\n", r.Reason, r.Message)
		for _, path := range r.Paths {
			p.printf("    %s\n", path)
		}
		for _, t := range r.Tests {
			p.printf("    %s\n", t.ID)
		}
	}
}

func (p *printer) queue(st api.QueueStatus) {
	state := "running"
	if st.Paused {
		state = "paused"
	}
	if m := st.TrunkMoved; m != nil {
		state = fmt.Sprintf("paused: trunk moved outside fleetd (expected %s, found %s); fleet queue resume --accept-trunk", m.Expected[:12], m.Observed[:12])
	}
	p.printf("queue %s, trunk %s, %d job(s) in the lane\n", state, st.Trunk, len(st.Lane))
	for _, j := range st.Lane {
		p.job(j)
	}
}
