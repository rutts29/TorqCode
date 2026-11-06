package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"syscall"

	"github.com/rutts29/fleet/internal/api"
	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/gitx"
	"github.com/rutts29/fleet/internal/mcp"
	"github.com/rutts29/fleet/internal/workspace"
)

// exitHookBlock is how a PreToolUse hook blocks a call and shows the model why.
const exitHookBlock = 2

// hookBlocked is a hook that could not do its check: the call must not go ahead.
type hookBlocked struct{ err error }

func (h *hookBlocked) Error() string { return h.err.Error() }

// mcpServe runs `fleet mcp`: the stdio MCP server for one agent session. The
// token and the fleet directory come from the environment, set by the generated
// config. Logs go to stderr, because stdout belongs to the protocol.
func (c *cli) mcpServe(args []string) error {
	if _, err := c.parse(args, ""); err != nil {
		return err
	}
	if c.dir == "" {
		return errors.New("FLEET_DIR is not set")
	}
	cwd, err := os.Getwd()
	if err != nil {
		return fmt.Errorf("find the workspace: %w", err)
	}
	client := api.NewClient(api.SocketPath(c.dir), os.Getenv("FLEET_TOKEN"))
	sync := func(ctx context.Context) (workspace.SyncResult, error) {
		name, err := gitx.Run(ctx, cwd, "config", "--get", "fleet.workspace")
		if err != nil || name == "" {
			return workspace.SyncResult{}, errors.New("this session is not running in a fleet workspace (no fleet.workspace in the repository's git config)")
		}
		l, err := workspace.NewLocal(c.dir, "")
		if err != nil {
			return workspace.SyncResult{}, err
		}
		return l.Sync(ctx, name)
	}
	log := slog.New(slog.NewTextHandler(os.Stderr, nil))
	err = mcp.NewServer(client, cwd, sync, log).Serve(c.ctx, os.Stdin, c.out)
	if errors.Is(err, context.Canceled) {
		return nil // told to stop: the normal end of a session
	}
	return err
}

// hookCmd runs `fleet hook pre-tool-use`. It fails closed: when the check cannot
// happen it exits 2, and Claude Code blocks the call and shows the model stderr.
func (c *cli) hookCmd(args []string) error {
	if len(args) == 0 || args[0] != "pre-tool-use" {
		return &hookBlocked{errors.New("usage: fleet hook pre-tool-use")}
	}
	if _, err := c.parse(args[1:], ""); err != nil {
		return &hookBlocked{err}
	}
	if c.dir == "" {
		return &hookBlocked{errors.New("FLEET_DIR is not set, so this call could not be checked and is blocked")}
	}
	client := api.NewClient(api.SocketPath(c.dir), os.Getenv("FLEET_TOKEN"))
	if err := mcp.RunHook(c.ctx, os.Stdin, c.out, client, os.Getenv("FLEET_WORKSPACE_DIR")); err != nil {
		return &hookBlocked{fmt.Errorf("could not check this call with fleetd, so it is blocked: %w. Retrying will not help until fleetd is back: end your turn and report this", err)}
	}
	return nil
}

// agentResult is what `fleet agent setup` and `fleet agent command` print.
type agentResult struct {
	Agent     string            `json:"agent"`
	Token     string            `json:"token,omitempty"` // setup only, once
	Workspace string            `json:"workspace"`
	Files     mcp.AgentFiles    `json:"files"`
	Env       map[string]string `json:"env"`
	Flags     []string          `json:"flags"`
	VenvBin   string            `json:"venv_bin,omitempty"` // put first on the session's PATH
	Command   string            `json:"command"`
}

// agentSetup registers an agent and writes what a headless session needs into
// its workspace. The token is printed once and written nowhere.
func (c *cli) agentSetup(args []string) error {
	wsName := c.fs.String("workspace", "", "the workspace to configure (default: NAME)")
	bin := c.fs.String("bin", "", "the fleet binary as the agent will see it (default: this one)")
	wsPath := c.fs.String("workspace-path", "", "the workspace's path as the agent will see it, for agents in containers")
	dirSeen := c.fs.String("fleet-dir-path", "", "the .fleet directory as the agent will see it, for agents in containers")
	name, err := c.parse(args, "NAME")
	if err != nil {
		return err
	}
	if *wsName == "" {
		*wsName = name
	}
	info, dir, err := c.loadWorkspace(*wsName)
	if err != nil {
		return err
	}
	if *bin == "" {
		if *bin, err = os.Executable(); err != nil {
			return fmt.Errorf("find the fleet binary: %w", err)
		}
	}
	cfg, err := api.LoadConfig(dir)
	if err != nil {
		return err
	}
	var reg api.RegisterResponse
	if _, err := api.NewClient(api.SocketPath(dir), "").Call(c.ctx, "POST", "/v1/agents", engine.NewKey(), api.RegisterRequest{Name: name}, &reg); err != nil {
		return err
	}
	if _, err := mcp.WriteAgentFiles(info.Path, *bin, cfg.HotFiles); err != nil {
		return err
	}
	r := agentCommand(name, info, dir, *wsPath, *dirSeen, reg.Token)
	return c.print(r, func(p *printer) {
		p.printf("agent %s set up in workspace %s\n  config %s\n  export FLEET_TOKEN=%s   (shown once; kept nowhere)\n\n%s\n", name, info.Name, r.Files.Dir, reg.Token, r.Command)
	})
}

// agentPrintCommand prints the command line again, for a session on an agent
// already set up. The token is the caller's to supply.
func (c *cli) agentPrintCommand(args []string) error {
	wsName := c.fs.String("workspace", "", "the agent's workspace (default: NAME)")
	wsPath := c.fs.String("workspace-path", "", "the workspace's path as the agent will see it, for agents in containers")
	dirSeen := c.fs.String("fleet-dir-path", "", "the .fleet directory as the agent will see it, for agents in containers")
	name, err := c.parse(args, "NAME")
	if err != nil {
		return err
	}
	if *wsName == "" {
		*wsName = name
	}
	info, dir, err := c.loadWorkspace(*wsName)
	if err != nil {
		return err
	}
	r := agentCommand(name, info, dir, *wsPath, *dirSeen, "")
	return c.print(r, func(p *printer) { p.printf("%s\n", r.Command) })
}

func (c *cli) loadWorkspace(name string) (workspace.Info, string, error) {
	dir, err := c.wsFleetDir()
	if err != nil {
		return workspace.Info{}, "", err
	}
	if dir, err = filepath.Abs(dir); err != nil {
		return workspace.Info{}, "", err
	}
	l, err := workspace.NewLocal(dir, "")
	if err != nil {
		return workspace.Info{}, "", err
	}
	info, err := l.Get(c.ctx, name)
	if err != nil {
		return workspace.Info{}, "", err
	}
	return info, dir, nil
}

func agentCommand(name string, info workspace.Info, dirReal, wsSeen, dirSeen, token string) agentResult {
	ws, dir := info.Path, dirReal
	if wsSeen != "" {
		ws = wsSeen
	}
	if dirSeen != "" {
		dir = dirSeen
	}
	files := mcp.FilesFor(ws)
	env := mcp.Env(dir, ws, token)
	flags := mcp.Flags(files)
	venvBin, path := "", ""
	if info.Venv {
		venvBin = filepath.Join(ws, ".venv", "bin")
		path = fmt.Sprintf("PATH=%s:\"$PATH\" VIRTUAL_ENV=%s ", shellQuote(venvBin), shellQuote(filepath.Join(ws, ".venv")))
	}
	var b strings.Builder
	fmt.Fprintf(&b, "cd %s && %sFLEET_DIR=%s FLEET_WORKSPACE_DIR=%s CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS=0 FLEET_TOKEN=\"$FLEET_TOKEN\" claude -p \"$PROMPT\" --output-format stream-json --verbose", shellQuote(ws), path, shellQuote(dir), shellQuote(ws))
	for _, f := range flags {
		fmt.Fprintf(&b, " %s", shellQuote(f))
	}
	return agentResult{Agent: name, Token: token, Workspace: ws, Files: files, Env: env, Flags: flags, VenvBin: venvBin, Command: b.String()}
}

func shellQuote(s string) string {
	if s != "" && strings.IndexFunc(s, func(r rune) bool {
		return !(r >= 'a' && r <= 'z' || r >= 'A' && r <= 'Z' || r >= '0' && r <= '9' || strings.ContainsRune("-_./=:@", r))
	}) < 0 {
		return s
	}
	return "'" + strings.ReplaceAll(s, "'", `'\''`) + "'"
}

// uninstall leaves a normal repository: no .fleet/, no fleet remote, no exclude
// line. It refuses, rather than lose work, while fleetd runs, while workspaces
// exist, or while trunk holds commits the checkout does not have.
func (c *cli) uninstall(args []string) error {
	repo := c.fs.String("repo", ".", "the git checkout to clean up")
	force := c.fs.Bool("force", false, "remove even if workspaces exist or trunk has commits this checkout lacks")
	if _, err := c.parse(args, ""); err != nil {
		return err
	}
	ctx := c.ctx
	top, err := gitx.Run(ctx, *repo, "rev-parse", "--show-toplevel")
	if err != nil {
		return fmt.Errorf("%s is not a git checkout: %w", *repo, err)
	}
	dir := filepath.Join(top, ".fleet")
	trunk := filepath.Join(dir, "trunk.git")
	if _, err := os.Stat(dir); err == nil {
		if err := refuseIfRunning(dir); err != nil {
			return err
		}
		l, err := workspace.NewLocal(dir, "")
		if err != nil {
			return err
		}
		list, err := l.List(ctx)
		if err != nil {
			return err
		}
		if len(list) > 0 && !*force {
			return fmt.Errorf("%d workspace(s) still exist, and removing trunk.git breaks them; run `fleet workspace destroy` on each, or pass --force", len(list))
		}
		if !*force {
			if err := refuseIfUnmerged(ctx, top, trunk); err != nil {
				return err
			}
		}
		for _, w := range list {
			if err := l.Destroy(ctx, w.Name); err != nil {
				return err
			}
		}
	}
	if url, err := gitx.Run(ctx, top, "remote", "get-url", "fleet"); err == nil && url == trunk {
		if _, err := gitx.Run(ctx, top, "remote", "remove", "fleet"); err != nil {
			return err
		}
	}
	if err := unexcludeFleet(c, top); err != nil {
		return err
	}
	if err := os.RemoveAll(dir); err != nil {
		return fmt.Errorf("remove %s: %w", dir, err)
	}
	return c.print(map[string]any{"removed": dir, "repo": top}, func(p *printer) {
		p.printf("removed %s, the fleet remote and the exclude line; %s is a normal repository\n", dir, top)
	})
}

func refuseIfRunning(dir string) error {
	lock, err := os.OpenFile(filepath.Join(dir, "fleetd.lock"), os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return fmt.Errorf("open lock: %w", err)
	}
	defer func() { _ = lock.Close() }()
	if err := syscall.Flock(int(lock.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		return errors.New("fleetd is running on this repository: stop it first")
	}
	return nil
}

// refuseIfUnmerged protects what landed: trunk.git is the only copy of a landed
// commit until a human has fetched it into a branch or tag.
func refuseIfUnmerged(ctx context.Context, top, trunk string) error {
	tip, err := gitx.Run(ctx, top, "--git-dir", trunk, "rev-parse", "--verify", "refs/heads/main")
	if err != nil {
		return nil // no trunk to lose
	}
	out, err := gitx.Run(ctx, top, "rev-list", "-n", "1", tip, "--not", "--branches", "--tags")
	if err != nil || out != "" {
		return fmt.Errorf("trunk's main (%s) has commits on no branch or tag of this checkout; `git fetch fleet && git merge fleet/main` first, or pass --force to lose them", short(tip))
	}
	return nil
}

func unexcludeFleet(c *cli, top string) error {
	p, err := gitx.Run(c.ctx, top, "rev-parse", "--git-path", "info/exclude")
	if err != nil {
		return err
	}
	if !filepath.IsAbs(p) {
		p = filepath.Join(top, p)
	}
	b, err := os.ReadFile(p)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("read exclude: %w", err)
	}
	var keep []string
	for _, l := range strings.Split(string(b), "\n") {
		if l != ".fleet/" {
			keep = append(keep, l)
		}
	}
	return os.WriteFile(p, []byte(strings.Join(keep, "\n")), 0o644)
}
