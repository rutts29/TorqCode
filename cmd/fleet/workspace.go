package main

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"

	"github.com/rutts29/fleet/internal/api"
	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/gitx"
	"github.com/rutts29/fleet/internal/workspace"
)

const workspaceUsage = `usage:
  fleet workspace create NAME [--agent A] [--with-venv] [--python 3.12] [--root DIR] [--standalone] [--trunk-url URL]
  fleet workspace list [--json]
  fleet workspace destroy NAME
  fleet workspace exec NAME -- CMD...
  fleet sync                              run inside a workspace: fetch trunk, rebase onto it`

// wsExitError carries the exit status of a command run by `workspace exec`.
// run() maps every error it does not know to exit 1; the status is in the
// message, and ExitCode() is there for the day run() reads it.
type wsExitError struct{ code int }

func (e *wsExitError) Error() string { return fmt.Sprintf("command exited with status %d", e.code) }
func (e *wsExitError) ExitCode() int { return e.code }

// wsConflictError: a sync that stopped on conflicts. The paths were already printed.
type wsConflictError struct{ paths []string }

func (e *wsConflictError) Error() string {
	return fmt.Sprintf("sync stopped on %d conflicting path(s); resolve, `git rebase --continue`, then `fleet sync` again", len(e.paths))
}

// workspaceCmd serves `fleet workspace ...` and `fleet sync`.
func (c *cli) workspaceCmd(cmd string, args []string) error {
	if cmd == "sync" {
		return c.wsSync(args)
	}
	if len(args) == 0 {
		return errors.New(workspaceUsage)
	}
	sub, rest := args[0], args[1:]
	switch sub {
	case "create":
		return c.wsCreate(rest)
	case "list":
		return c.wsList(rest)
	case "destroy":
		return c.wsDestroy(rest)
	case "exec":
		return c.wsExec(rest)
	}
	return fmt.Errorf("unknown workspace command %q\n%s", sub, workspaceUsage)
}

// wsFleetDir finds .fleet: --dir or $FLEET_DIR, the nearest one above the
// working directory, or, inside a workspace (which lives outside the repo),
// the fleet.dir recorded in the workspace's git config.
func (c *cli) wsFleetDir() (string, error) {
	if c.dir != "" {
		return c.dir, nil
	}
	if wd, err := os.Getwd(); err == nil {
		for d := wd; ; d = filepath.Dir(d) {
			if st, err := os.Stat(filepath.Join(d, ".fleet")); err == nil && st.IsDir() {
				return filepath.Join(d, ".fleet"), nil
			}
			if filepath.Dir(d) == d {
				break
			}
		}
	}
	if dir, err := gitx.Run(c.ctx, ".", "config", "--get", "fleet.dir"); err == nil && dir != "" {
		return dir, nil
	}
	return "", errors.New("no .fleet directory here or above, and this is not a fleet workspace; run `fleet init` or pass --dir")
}

func (c *cli) wsProvider(root string) (workspace.Backend, error) {
	dir, err := c.wsFleetDir()
	if err != nil {
		return nil, err
	}
	return workspace.Open(dir, root)
}

func (c *cli) wsCreate(args []string) error {
	agent := c.fs.String("agent", "", "agent the workspace is for (default: NAME)")
	withVenv := c.fs.Bool("with-venv", false, "also build a Python venv from the trunk lockfile (poetry.lock)")
	python := c.fs.String("python", "", "interpreter for the venv (default "+workspace.DefaultPython+")")
	root := c.fs.String("root", "", "directory to create workspaces in (default: workspace_root in config.json, else under $XDG_STATE_HOME/fleet)")
	standalone := c.fs.Bool("standalone", false, "a self-contained repository with no alternates, for an agent in a container")
	trunkURL := c.fs.String("trunk-url", "", "the trunk remote's URL as the workspace's git will see it (default: trunk.git's path here)")
	name, err := c.parse(args, "NAME")
	if err != nil {
		return err
	}
	l, err := c.wsProvider(*root)
	if err != nil {
		return err
	}
	info, err := l.Create(c.ctx, workspace.Spec{Name: name, Agent: *agent, WithVenv: *withVenv, Python: *python, Standalone: *standalone, TrunkURL: *trunkURL})
	if err != nil {
		return err
	}
	c.noteWorkspace(api.WorkspaceEvent{Name: info.Name, Agent: info.Agent, Path: info.Path})
	return c.print(info, func(p *printer) {
		p.printf("workspace %s for %s\n  path   %s\n  branch %s at trunk %s\n", info.Name, info.Agent, info.Path, info.Branch, short(info.Base))
		if info.Venv {
			p.printf("  venv   .venv (package files: %s)\n", info.VenvLink)
		}
		p.printf("  run:   fleet workspace exec %s -- CMD...\n", info.Name)
	})
}

// noteWorkspace records the event through the daemon. Workspaces work without one
// (the human may not have started it), so a daemon that is not there is no error;
// a daemon that refuses gets a warning.
func (c *cli) noteWorkspace(ev api.WorkspaceEvent) {
	dir, err := c.wsFleetDir()
	if err != nil {
		return
	}
	_, err = api.NewDirClient(dir, humanTokenOrEmpty(dir)).Call(c.ctx, "POST", "/v1/workspaces", engine.NewKey(), ev, nil)
	var refused *api.Error
	if errors.As(err, &refused) {
		fmt.Fprintln(os.Stderr, "fleet: warning: could not record the workspace event:", safeText(refused.Error()))
	}
}

func (c *cli) wsList(args []string) error {
	if _, err := c.parse(args, ""); err != nil {
		return err
	}
	l, err := c.wsProvider("")
	if err != nil {
		return err
	}
	list, err := l.List(c.ctx)
	if err != nil {
		return err
	}
	if list == nil {
		list = []workspace.Info{} // --json prints [], not null
	}
	return c.print(list, func(p *printer) {
		p.printf("NAME\tAGENT\tBRANCH\tBASE\tVENV\tDISK\tSHARED\tPATH\n")
		for _, w := range list {
			p.printf("%s\t%s\t%s\t%s\t%t\t%s\t%s\t%s\n", w.Name, w.Agent, w.Branch, short(w.Base), w.Venv, human(w.DiskBytes), human(w.SharedBytes), w.Path)
		}
	})
}

func (c *cli) wsDestroy(args []string) error {
	name, err := c.parse(args, "NAME")
	if err != nil {
		return err
	}
	l, err := c.wsProvider("")
	if err != nil {
		return err
	}
	// The record goes with the workspace, so read what the log needs first.
	note := api.WorkspaceEvent{Name: name, Destroyed: true}
	if path, agent, err := l.Lookup(name); err == nil {
		note.Path, note.Agent = path, agent
	}
	if err := l.Destroy(c.ctx, name); err != nil {
		return err
	}
	c.noteWorkspace(note)
	return c.print(map[string]any{"name": name, "destroyed": true}, func(p *printer) { p.printf("destroyed %s\n", name) })
}

// wsExec runs the command after `--` in the workspace, with the workspace's
// venv first on PATH. Output is streamed. A non-zero exit becomes wsExitError.
func (c *cli) wsExec(args []string) error {
	i := slices.Index(args, "--")
	if i < 0 {
		return errors.New("usage: fleet workspace exec NAME -- COMMAND [ARG ...]")
	}
	name, err := c.parse(args[:i], "NAME")
	if err != nil {
		return err
	}
	argv := args[i+1:]
	if len(argv) == 0 {
		return errors.New("usage: fleet workspace exec NAME -- COMMAND [ARG ...]")
	}
	l, err := c.wsProvider("")
	if err != nil {
		return err
	}
	res, err := l.Exec(c.ctx, name, workspace.Cmd{Argv: argv, Stdin: os.Stdin, Stdout: c.out, Stderr: os.Stderr})
	if err != nil {
		return err
	}
	if res.ExitCode != 0 {
		return &wsExitError{res.ExitCode}
	}
	return nil
}

// wsSync is `fleet sync`: it works from inside a workspace, at any depth,
// and names the workspace from the git config Create wrote.
func (c *cli) wsSync(args []string) error {
	if _, err := c.parse(args, ""); err != nil {
		return err
	}
	dir, err := c.wsFleetDir()
	if err != nil {
		return err
	}
	res, err := syncHere(c.ctx, dir, ".")
	if err != nil {
		return err
	}
	if err := c.print(res, func(p *printer) {
		switch res.Status {
		case workspace.UpToDate:
			p.printf("up to date with trunk %s\n", short(res.Base))
		case workspace.FastForward:
			p.printf("fast-forwarded to trunk %s\n", short(res.Base))
		case workspace.Rebased:
			p.printf("rebased your commits onto trunk %s\n", short(res.Base))
		case workspace.Conflict:
			p.printf("conflict: the rebase onto trunk stopped and is left in progress\n")
			for _, f := range res.Conflicts {
				p.printf("  %s\n", f)
			}
		}
	}); err != nil {
		return err
	}
	if res.Status == workspace.Conflict {
		return &wsConflictError{res.Conflicts}
	}
	return nil
}

func short(sha string) string {
	if len(sha) > 12 {
		return sha[:12]
	}
	return sha
}

func human(n int64) string {
	const unit = 1024
	if n < unit {
		return fmt.Sprintf("%dB", n)
	}
	div, exp := int64(unit), 0
	for m := n / unit; m >= unit; m /= unit {
		div *= unit
		exp++
	}
	return fmt.Sprintf("%.1f%ciB", float64(n)/float64(div), "KMGT"[exp])
}
