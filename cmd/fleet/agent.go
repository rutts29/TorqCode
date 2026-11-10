package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"maps"
	"os"
	"path/filepath"
	"slices"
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
	// The workspace is FLEET_WORKSPACE_DIR when the session says so, not wherever the
	// client happened to start the server: an IDE starts MCP servers from the project
	// it has open (surface review N2).
	cwd := os.Getenv("FLEET_WORKSPACE_DIR")
	if cwd == "" {
		var err error
		if cwd, err = os.Getwd(); err != nil {
			return fmt.Errorf("find the workspace: %w", err)
		}
	}
	client := api.NewDirClient(c.dir, agentToken())
	client = client.RetryDown(mcpRetry(c.ctx, client, c.dir), waitingNote(os.Stderr))
	sync := func(ctx context.Context) (workspace.SyncResult, error) { return syncHere(ctx, c.dir, cwd) }
	log := slog.New(slog.NewTextHandler(os.Stderr, nil))
	err := mcp.NewServer(client, cwd, os.Getenv("FLEET_WORKSPACE"), sync, log).Serve(c.ctx, os.Stdin, c.out)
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
	retry := c.fs.Duration("retry", 0, "how long to keep trying a fleetd that is down (default FLEET_DAEMON_RETRY, config daemon_retry, 30s)")
	// The generated hook entry carries these, so it needs nothing from the session's environment.
	wsDir := c.fs.String("workspace-dir", os.Getenv("FLEET_WORKSPACE_DIR"), "the agent's workspace (default $FLEET_WORKSPACE_DIR)")
	tokenFile := c.fs.String("token-file", os.Getenv("FLEET_TOKEN_FILE"), "the file holding the agent's token, when $FLEET_TOKEN is not set (default $FLEET_TOKEN_FILE)")
	if _, err := c.parse(args[1:], ""); err != nil {
		return &hookBlocked{err}
	}
	const fix = "so this call could not be checked and is blocked. This is the session's setup, not fleetd: use the hook entry `fleet agent setup` wrote (it names everything it needs), or start the session with the environment `fleet agent command NAME` prints"
	if c.dir == "" {
		return &hookBlocked{errors.New("FLEET_DIR is not set and the hook entry has no --dir, " + fix)}
	}
	if *wsDir == "" {
		return &hookBlocked{errors.New("FLEET_WORKSPACE_DIR is not set and the hook entry has no --workspace-dir, " + fix)}
	}
	token := os.Getenv("FLEET_TOKEN")
	if token == "" && *tokenFile != "" {
		b, err := os.ReadFile(*tokenFile)
		if err != nil {
			return &hookBlocked{fmt.Errorf("read the agent's token: %w, %s", err, fix)}
		}
		token = strings.TrimSpace(string(b))
	}
	// A fleetd restart must not stop every agent at once (review E1): wait for it, within
	// the handler timeout Claude Code gives the hook, then fail closed saying so.
	bound := min(daemonRetry(c.dir, *retry), mcp.HookRetryMax)
	client := api.NewDirClient(c.dir, token).RetryDown(bound, waitingNote(os.Stderr))
	if err := mcp.RunHook(c.ctx, os.Stdin, c.out, client, *wsDir); err != nil {
		var refused *api.Error
		if errors.As(err, &refused) && refused.Status == 401 { // revoked or expired: the daemon is fine, the token is not
			return &hookBlocked{fmt.Errorf("fleetd refused this agent, so the call is blocked: %w. Retrying will not help: end your turn and report this", err)}
		}
		return &hookBlocked{fmt.Errorf("could not check this call with fleetd, so it is blocked: %w. Retrying will not help until fleetd is back: end your turn and report this", err)}
	}
	return nil
}

// agentResult is what `fleet agent setup` and `fleet agent command` print.
type agentResult struct {
	Agent     string            `json:"agent"`
	Token     string            `json:"token,omitempty"`      // setup --print-token only, once
	TokenFile string            `json:"token_file,omitempty"` // setup: where the token was written (mode 600)
	Workspace string            `json:"workspace"`
	Files     mcp.AgentFiles    `json:"files"`
	Env       map[string]string `json:"env"`
	Flags     []string          `json:"flags"`              // the two files, for a client that takes flags: no mode, no tool list
	Headless  []string          `json:"headless_flags"`     // what fleet's unattended proofs add; fleet does not need them
	VenvBin   string            `json:"venv_bin,omitempty"` // put first on the session's PATH
	Command   string            `json:"command,omitempty"`  // --headless-example only
	// EarlyWarning says when fleetd's look at uncommitted edits is off for this
	// workspace, and why (surface review F3c); empty when it is on.
	EarlyWarning string `json:"early_warning,omitempty"`
}

// agentSetup registers an agent and writes what a session needs into its
// workspace. The token goes to a mode-600 file in the config directory and its
// path is printed; --print-token prints the token once and writes it nowhere.
//
// Everything that can fail is written before the agent is registered, and the
// registration comes last (surface review F6): a failed write leaves the name free for
// a rerun. A workspace whose agent was revoked gets a new agent with --take-over, which
// moves the workspace's record to the new name and puts that in the log.
func (c *cli) agentSetup(args []string) error {
	wsName := c.fs.String("workspace", "", "the workspace to configure (default: NAME)")
	bin := c.fs.String("bin", "", "the fleet binary as the agent will see it (default: this one)")
	wsPath := c.fs.String("workspace-path", "", "the workspace's path as the agent will see it, for agents in containers")
	dirSeen := c.fs.String("fleet-dir-path", "", "the .fleet directory as the agent will see it, for agents in containers")
	configDir := c.fs.String("config-dir", "", "write mcp.json and settings.json here, not in the workspace's .git, so they can be mounted read-only")
	configSeen := c.fs.String("config-dir-path", "", "that directory as the agent will see it")
	tokenFile := c.fs.String("token-file-path", "", "the file the agent's tools read the token from, as the agent will see it; the caller writes it")
	noInstructions := c.fs.Bool("no-instructions", false, "do not write CLAUDE.local.md: the caller gives the agent the protocol itself")
	ttl := c.fs.Duration("ttl", 0, "the token expires this long after setup (default: never)")
	printToken := c.fs.Bool("print-token", false, "print the token once and keep it nowhere, instead of writing it to a mode-600 file")
	takeOver := c.fs.Bool("take-over", false, "give the workspace to NAME although it was made for another agent (after `fleet agent revoke` of that one); recorded in the log")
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
	// Where the token goes. A caller that names the file (--token-file-path) writes it
	// itself and gets the token back; --print-token keeps the token in the output;
	// otherwise fleet writes it into the config directory, where only the owner reads it.
	hostConfig := mcp.FilesFor(info.Path).Dir
	if *configDir != "" {
		hostConfig = *configDir
	}
	seen := seenPaths{dir: *dirSeen, workspace: *wsPath, config: *configSeen, tokenFile: *tokenFile}
	if seen.config == "" {
		seen.config = *configDir // no path as the agent sees it: the host's
	}
	hostTokenFile := ""
	if *tokenFile == "" && !*printToken {
		hostTokenFile = filepath.Join(hostConfig, "token")
		seen.tokenFile = hostTokenFile
		if *configSeen != "" {
			seen.tokenFile = filepath.Join(*configSeen, "token")
		}
	}
	r := agentCommand(name, info, seen, dir, "", false)
	opts := mcp.AgentOptions{Bin: *bin, HotFiles: cfg.HotFiles, ConfigDir: *configDir, NoInstructions: *noInstructions, HookEnv: map[string]string{}}
	// Nothing in these is secret, so they can be literal: the hook entry then needs
	// nothing from the session's environment but, with --print-token, the token.
	for _, k := range []string{"FLEET_DIR", "FLEET_WORKSPACE_DIR", "FLEET_TOKEN_FILE"} {
		opts.HookEnv[k] = r.Env[k]
	}
	if seen.tokenFile != "" {
		opts.MCPEnv = map[string]string{}
		for _, k := range []string{"FLEET_DIR", "FLEET_WORKSPACE", "FLEET_WORKSPACE_DIR", "FLEET_TOKEN_FILE"} {
			opts.MCPEnv[k] = r.Env[k]
		}
	}
	if _, err := mcp.WriteAgentFiles(info.Path, opts); err != nil {
		return err
	}
	newTokenFile := false
	if hostTokenFile != "" { // made (or found) writable now; an existing token stays until the new one replaces it
		newTokenFile = !fileExists(hostTokenFile)
		f, err := os.OpenFile(hostTokenFile, os.O_WRONLY|os.O_CREATE, 0o600)
		if err != nil {
			return fmt.Errorf("the token file: %w", err)
		}
		if err := f.Close(); err != nil {
			return err
		}
	}
	owner := info.Agent
	if owner != name && *takeOver {
		if err := c.assignWorkspace(dir, info, name); err != nil {
			return err
		}
	}
	var reg api.RegisterResponse
	if _, err := api.NewDirClient(dir, humanTokenOrEmpty(dir)).Call(c.ctx, "POST", "/v1/agents", engine.NewKey(), api.RegisterRequest{Name: name, TTL: ttlString(*ttl)}, &reg); err != nil {
		if owner != name && *takeOver { // put the record back: nothing was given to anyone
			_ = c.assignWorkspace(dir, info, owner)
		}
		if newTokenFile {
			_ = os.Remove(hostTokenFile)
		}
		return err
	}
	r.Token = reg.Token
	if _, ok := r.Env["FLEET_TOKEN"]; ok {
		r.Env["FLEET_TOKEN"] = reg.Token
	}
	if hostTokenFile != "" {
		if err := writeTokenFile(hostTokenFile, reg.Token); err != nil {
			return err
		}
		r.Token, r.TokenFile = "", hostTokenFile
	}
	switch {
	case owner != name && *takeOver:
		fmt.Fprintf(os.Stderr, "fleet: workspace %s now belongs to %s (it was %s's); the log records it\n", info.Name, name, safeText(owner))
	case owner != name:
		fmt.Fprintf(os.Stderr, "fleet: note: workspace %s belongs to agent %s, so %s cannot land from it; to give it to %s, revoke %s and run this again with --take-over\n",
			info.Name, safeText(owner), name, name, safeText(owner))
	}
	if st, err := os.Lstat(filepath.Join(info.Path, ".git")); err == nil && !st.IsDir() {
		r.EarlyWarning = "off: this workspace's .git is a file, which fleetd does not follow (the agent can point it anywhere), so fleetd does not look at its uncommitted edits and land_submit does not pre-check a commit against the lease; landing enforces the lease here as everywhere"
		fmt.Fprintf(os.Stderr, "fleet: note: early warning %s\n", r.EarlyWarning)
	}
	return c.print(r, func(p *printer) {
		p.printf("agent %s set up in workspace %s\n  config %s\n", name, info.Name, r.Files.Dir)
		if hostTokenFile != "" {
			p.printf("  token  %s   (mode 600; FLEET_TOKEN_FILE names it)\n", hostTokenFile)
		} else if *printToken {
			p.printf("  export FLEET_TOKEN=%s   (shown once; kept nowhere)\n", reg.Token)
		}
		p.printf("\n")
		renderSession(p, r, info.Path)
	})
}

// assignWorkspace moves a workspace's record to agent and records that in the log, as
// fleet workspace create records a new one. It needs fleetd: the record and the log
// must agree on who may land from the workspace.
func (c *cli) assignWorkspace(dir string, info workspace.Info, agent string) error {
	l, err := workspace.Open(dir, "")
	if err != nil {
		return err
	}
	if err := l.Assign(info.Name, agent); err != nil {
		return err
	}
	ev := api.WorkspaceEvent{Name: info.Name, Agent: agent, Path: info.Path}
	if _, err := api.NewDirClient(dir, humanTokenOrEmpty(dir)).Call(c.ctx, "POST", "/v1/workspaces", engine.NewKey(), ev, nil); err != nil {
		return errors.Join(fmt.Errorf("record the workspace's new agent: %w", err), l.Assign(info.Name, info.Agent))
	}
	return nil
}

// writeTokenFile writes the token for FLEET_TOKEN_FILE, readable by its owner only.
func writeTokenFile(path, token string) error {
	if err := os.WriteFile(path, []byte(token+"\n"), 0o600); err != nil {
		return fmt.Errorf("write the token file: %w", err)
	}
	return os.Chmod(path, 0o600) // a file that already existed keeps its old mode otherwise
}

// agentPrintCommand prints what a session on an agent already set up needs, again:
// the environment, the MCP server entry and the optional hook entry (--headless-example: only a labelled
// example `claude -p` line, which a script can run). It forces
// nothing on the session: no permission mode, no tool list, no workflow. The
// token is the caller's to supply, unless setup wrote it to a file.
func (c *cli) agentPrintCommand(args []string) error {
	wsName := c.fs.String("workspace", "", "the agent's workspace (default: NAME)")
	wsPath := c.fs.String("workspace-path", "", "the workspace's path as the agent will see it, for agents in containers")
	dirSeen := c.fs.String("fleet-dir-path", "", "the .fleet directory as the agent will see it, for agents in containers")
	headless := c.fs.Bool("headless-example", false, "print only an example `claude -p` line (a comment, then the line), for a script to run or adapt")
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
	seen := seenPaths{dir: *dirSeen, workspace: *wsPath}
	if f := filepath.Join(mcp.FilesFor(info.Path).Dir, "token"); fileExists(f) { // written by `fleet agent setup`
		seen.tokenFile = f
	}
	r := agentCommand(name, info, seen, dir, "", *headless)
	return c.print(r, func(p *printer) {
		if *headless {
			p.printf("# Example only (headless; choose your own permission mode and tools):\n%s\n", r.Command)
			return
		}
		renderSession(p, r, info.Path)
	})
}

func fileExists(path string) bool {
	st, err := os.Stat(path)
	return err == nil && st.Mode().IsRegular()
}

func (c *cli) loadWorkspace(name string) (workspace.Info, string, error) {
	dir, err := c.wsFleetDir()
	if err != nil {
		return workspace.Info{}, "", err
	}
	if dir, err = filepath.Abs(dir); err != nil {
		return workspace.Info{}, "", err
	}
	l, err := workspace.Open(dir, "")
	if err != nil {
		return workspace.Info{}, "", err
	}
	info, err := l.Get(c.ctx, name)
	if err != nil {
		return workspace.Info{}, "", err
	}
	return info, dir, nil
}

// seenPaths is how an agent that does not run on the host sees things; each
// empty field means the host path.
type seenPaths struct{ dir, workspace, config, tokenFile string }

func agentCommand(name string, info workspace.Info, seen seenPaths, dirReal, token string, headless bool) agentResult {
	ws, dir := info.Path, dirReal
	if seen.workspace != "" {
		ws = seen.workspace
	}
	if seen.dir != "" {
		dir = seen.dir
	}
	files := mcp.FilesFor(ws)
	if seen.config != "" {
		files = mcp.FilesIn(seen.config)
	}
	env := mcp.Env(dir, ws, info.Name, token, seen.tokenFile)
	// Flags is for a harness to merge with its own: the two files. The mode and tool
	// list fleet's unattended proofs run with are apart, under headless_flags.
	flags := mcp.Flags(files)
	venvBin := ""
	if info.Venv {
		venvBin = filepath.Join(ws, ".venv", "bin")
	}
	r := agentResult{Agent: name, Token: token, Workspace: ws, Files: files, Env: env, Flags: flags, Headless: mcp.HeadlessFlags(), VenvBin: venvBin}
	if headless {
		r.Command = headlessExample(r)
	}
	return r
}

// headlessExample is one `claude -p` line, for someone who wants a starting point.
// It is an example: it names no permission mode, because that is the user's call.
func headlessExample(r agentResult) string {
	var b strings.Builder
	fmt.Fprintf(&b, "cd %s &&", shellQuote(r.Workspace))
	if r.VenvBin != "" {
		fmt.Fprintf(&b, " PATH=%s:\"$PATH\" VIRTUAL_ENV=%s", shellQuote(r.VenvBin), shellQuote(filepath.Join(r.Workspace, ".venv")))
	}
	for _, k := range slices.Sorted(maps.Keys(r.Env)) {
		v := r.Env[k]
		if k == "FLEET_TOKEN" && v == "" {
			v = "$FLEET_TOKEN"
		} else {
			v = shellQuote(v)
		}
		fmt.Fprintf(&b, " %s=%s", k, v)
	}
	b.WriteString(` claude -p "$PROMPT" --output-format stream-json --verbose`)
	for _, f := range []string{"--settings", r.Files.Settings, "--mcp-config", r.Files.MCP} { // the two files, and no more
		fmt.Fprintf(&b, " %s", shellQuote(f))
	}
	return b.String()
}

// renderSession prints what any session needs, whether it is an interactive
// terminal, an IDE or someone else's harness: the environment, the MCP server
// entry, and the optional hook entry. hostWorkspace is where to read the generated
// files from, which differs from r.Workspace for an agent in a container.
func renderSession(p *printer, r agentResult, hostWorkspace string) {
	p.printf("Environment for the session (the socket is %s):\n", api.SocketPath(r.Env["FLEET_DIR"]))
	for _, k := range slices.Sorted(maps.Keys(r.Env)) {
		v := r.Env[k]
		if k == "FLEET_TOKEN" && v == "" {
			v = "<your agent token>"
		}
		p.printf("  %s=%s\n", k, v)
	}
	if r.VenvBin != "" {
		p.printf("  PATH=%s:$PATH   (the workspace's virtualenv, for its tests)\n", r.VenvBin)
	}
	host := mcp.FilesFor(hostWorkspace)
	if r.Files.Dir != mcp.FilesFor(r.Workspace).Dir { // generated outside the workspace: only the caller knows where it is on the host
		host = r.Files
	}
	p.printf("\nMCP server entry, the fleet tools (merge it into your client's MCP config, or: claude --mcp-config %s):\n  %s\n", r.Files.MCP, r.Files.MCP)
	if b, err := os.ReadFile(host.MCP); err == nil {
		p.printf("%s\n", trusted(indent(string(b))))
	}
	p.printf("\nHook entry, optional: a PreToolUse hook that denies an edit outside your lease and says why (merge it into your settings, or: claude --settings %s). Landing enforces the same lease without it:\n  %s\n", r.Files.Settings, r.Files.Settings)
	if b, err := os.ReadFile(host.Settings); err == nil {
		p.printf("%s\n", trusted(indent(string(b))))
	}
}

func indent(s string) string {
	return "  " + strings.ReplaceAll(strings.TrimRight(s, "\n"), "\n", "\n  ")
}

// syncHere brings the checkout at cwd up to trunk. Where the workspace index is
// out of sight, inside an agent's container, there is no record to update and the
// checkout is all there is.
func syncHere(ctx context.Context, dir, cwd string) (workspace.SyncResult, error) {
	name, err := gitx.Run(ctx, cwd, "config", "--get", "fleet.workspace")
	if err != nil || name == "" {
		return workspace.SyncResult{}, errors.New("this is not a fleet workspace (no fleet.workspace in the repository's git config)")
	}
	if _, err := os.Stat(workspace.IndexDir(dir)); errors.Is(err, os.ErrNotExist) {
		top, err := gitx.Run(ctx, cwd, "rev-parse", "--show-toplevel")
		if err != nil {
			return workspace.SyncResult{}, err
		}
		return workspace.SyncDir(ctx, top, "", "")
	}
	l, err := workspace.Open(dir, "")
	if err != nil {
		return workspace.SyncResult{}, err
	}
	return l.Sync(ctx, name)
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
		l, err := workspace.Open(dir, "")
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
