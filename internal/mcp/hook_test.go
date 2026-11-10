package mcp

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/api"
	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/lease"
)

// The fixtures are PreToolUse payloads recorded from Claude Code 2.1.319 itself:
// the real CLI, with its model turns scripted through a local API stub. This is
// the workspace they were recorded in.
const fixtureWorkspace = "/home/dev/fleet/.work/m3stub/s2/ws/a1"

func fixture(t *testing.T, name string) []byte {
	t.Helper()
	b, err := os.ReadFile(filepath.Join("testdata", "hook", name+".json"))
	if err != nil {
		t.Fatal(err)
	}
	return b
}

func TestEditTargetOnRecordedPayloads(t *testing.T) {
	for name, want := range map[string]struct {
		rel    string
		isEdit bool
	}{
		"edit":          {"README.md", true},
		"write":         {"new.txt", true},
		"notebook_edit": {"nb.ipynb", true},
		"bash":          {"", false},
		"read":          {"", false},
		"write_outside": {"", false},
	} {
		var in HookInput
		if err := json.Unmarshal(fixture(t, name), &in); err != nil {
			t.Fatal(err)
		}
		rel, isEdit := EditTarget(in, fixtureWorkspace)
		if rel != want.rel || isEdit != want.isEdit {
			t.Errorf("%s: got (%q, %v), want (%q, %v)", name, rel, isEdit, want.rel, want.isEdit)
		}
	}
	for name, in := range map[string]HookInput{
		"a relative notebook path":   {ToolName: "NotebookEdit", Cwd: "/w/sub", ToolInput: toolInput("", "n.ipynb")},
		"MultiEdit, if it ever runs": {ToolName: "MultiEdit", ToolInput: toolInput("/w/sub/n.ipynb", "")},
	} {
		if rel, ok := EditTarget(in, "/w"); !ok || rel != "sub/n.ipynb" {
			t.Errorf("%s: (%q, %v)", name, rel, ok)
		}
	}
	for name, p := range map[string]string{"sibling": "/w2/a.py", "parent": "/a.py", "the root": "/w", "escaping": "/w/../x.py"} {
		if _, ok := EditTarget(HookInput{ToolName: "Write", ToolInput: toolInput(p, "")}, "/w"); ok && p != "/w" {
			t.Errorf("%s: %s counted as inside", name, p)
		}
	}
}

func toolInput(file, notebook string) (ti struct {
	FilePath     string `json:"file_path"`
	NotebookPath string `json:"notebook_path"`
}) {
	ti.FilePath, ti.NotebookPath = file, notebook
	return ti
}

func TestDenyReasonNamesTheNextStep(t *testing.T) {
	free := time.Date(2026, 11, 6, 12, 0, 0, 0, time.UTC)
	holder := lease.Blocker{LeaseID: "L3", Agent: "a2", Goal: "tty work", FreeAt: free}
	for name, c := range map[string]struct {
		edit lease.Edit
		want []string
	}{
		"no lease at all": {lease.Edit{Path: "a.py", Why: lease.EditNoLease}, []string{"a.py", "lease_acquire", "retry"}},
		"has a lease":     {lease.Edit{Path: "a.py", Why: lease.EditNoLease, LeaseID: "L1"}, []string{"lease_extend", `"L1"`, `"a.py"`, "retry"}},
		"held":            {lease.Edit{Path: "a.py", Why: lease.EditHeld, LeaseID: "L1", Blockers: []lease.Blocker{holder}}, []string{"a2 holds it", "L3", `"tty work"`, "written by that agent", "lease_extend", "waits briefly", "2026-11-06T12:00:00Z"}},
		"held, no lease":  {lease.Edit{Path: "a.py", Why: lease.EditHeld, Blockers: []lease.Blocker{holder}}, []string{"a2 holds it", "lease_acquire", "waits briefly"}},
		"frozen":          {lease.Edit{Path: "a.py", Why: lease.EditFrozen, LeaseID: "L1"}, []string{"frozen", "land_wait", "L1"}},
	} {
		got := DenyReason(c.edit)
		for _, w := range c.want {
			if !strings.Contains(got, w) {
				t.Errorf("%s: %q lacks %q", name, got, w)
			}
		}
	}
}

// The hook against a real API: the decision, the record, and the fail-closed path.
func TestRunHook(t *testing.T) {
	r := newRig(t)
	c := r.agent("a1")
	ws, err := filepath.EvalSymlinks(r.repo)
	if err != nil {
		t.Fatal(err)
	}
	payload := func(tool, path string) *bytes.Reader {
		b, err := json.Marshal(map[string]any{"tool_name": tool, "cwd": ws, "tool_input": map[string]string{"file_path": path}})
		if err != nil {
			t.Fatal(err)
		}
		return bytes.NewReader(b)
	}
	hook := func(tool, path string, cl *api.Client) (string, error) {
		var out bytes.Buffer
		err := RunHook(context.Background(), payload(tool, path), &out, cl, ws)
		return out.String(), err
	}
	out, err := hook("Edit", filepath.Join(ws, "a.py"), c)
	if err != nil {
		t.Fatal(err)
	}
	var o hookOutput
	if err := json.Unmarshal([]byte(out), &o); err != nil {
		t.Fatalf("deny must be one JSON object on stdout: %q", out)
	}
	if o.HookSpecificOutput.HookEventName != "PreToolUse" || o.HookSpecificOutput.PermissionDecision != "deny" || !strings.Contains(o.HookSpecificOutput.PermissionDecisionReason, "lease_acquire") {
		t.Errorf("deny: %+v", o)
	}
	var res engine.Result
	if _, err := c.Call(context.Background(), "POST", "/v1/leases", "", api.LeaseRequest{Goal: "g", Paths: []string{"a.py"}}, &res); err != nil {
		t.Fatal(err)
	}
	if out, err := hook("Edit", filepath.Join(ws, "a.py"), c); err != nil || out != "" {
		t.Errorf("covered must be silent: %q, %v", out, err)
	}
	if out, err := hook("Write", filepath.Join(ws, "CHANGELOG.md"), c); err != nil || out != "" {
		t.Errorf("a hot file must be silent: %q, %v", out, err)
	}
	if out, err := hook("Write", "/somewhere/else.py", c); err != nil || out != "" {
		t.Errorf("outside the workspace must be silent: %q, %v", out, err)
	}
	if out, err := hook("Bash", "", c); err != nil || out != "" {
		t.Errorf("Bash must be silent: %q, %v", out, err)
	}
	evs, err := r.eng.Events(context.Background(), 0, 1000)
	if err != nil {
		t.Fatal(err)
	}
	var allowed, denied int
	for _, ev := range evs {
		if ev.Type != string(lease.EditChecked) {
			continue
		}
		var p lease.Event
		if err := json.Unmarshal(ev.Payload, &p); err != nil {
			t.Fatal(err)
		}
		if p.Edit.Allowed {
			allowed++
		} else {
			denied++
		}
	}
	if allowed != 2 || denied != 1 {
		t.Errorf("edit_checked: %d allowed, %d denied; want 2 and 1 (Bash and outside are not edits)", allowed, denied)
	}
	// Fail closed: every way the check cannot happen is an error, never a silent allow.
	if _, err := hook("Edit", filepath.Join(ws, "a.py"), api.NewClient(filepath.Join(ws, "no-socket"), "t")); err == nil {
		t.Error("fleetd unreachable: the hook must fail")
	}
	if _, err := hook("Edit", filepath.Join(ws, "a.py"), api.NewClient(r.socket, "not-a-token")); err == nil {
		t.Error("an unknown token: the hook must fail")
	}
	if err := RunHook(context.Background(), strings.NewReader("not json"), &bytes.Buffer{}, c, ws); err == nil {
		t.Error("a garbled payload: the hook must fail")
	}
	if err := RunHook(context.Background(), payload("Edit", "/x"), &bytes.Buffer{}, c, ""); err == nil {
		t.Error("no workspace: the hook must fail")
	}
}

func TestGeneratedConfig(t *testing.T) {
	dir := t.TempDir()
	if err := os.MkdirAll(filepath.Join(dir, ".git", "info"), 0o755); err != nil {
		t.Fatal(err)
	}
	f, err := WriteAgentFiles(dir, AgentOptions{Bin: "/bin/fleet", HotFiles: []string{"CHANGELOG.md"}})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := WriteAgentFiles(dir, AgentOptions{Bin: "/bin/fleet", HotFiles: []string{"CHANGELOG.md"}}); err != nil {
		t.Fatal(err)
	}
	var m struct {
		MCPServers map[string]struct {
			Command    string            `json:"command"`
			Args       []string          `json:"args"`
			Env        map[string]string `json:"env"`
			Timeout    int               `json:"timeout"`
			AlwaysLoad bool              `json:"alwaysLoad"`
		} `json:"mcpServers"`
	}
	b, err := os.ReadFile(f.MCP)
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(b, &m); err != nil {
		t.Fatal(err)
	}
	fl := m.MCPServers["fleet"]
	if fl.Command != "/bin/fleet" || fl.Args[0] != "mcp" || !fl.AlwaysLoad || fl.Timeout <= int(maxBlock.Milliseconds()) {
		t.Errorf("mcp config: %+v", fl)
	}
	if fl.Env["FLEET_TOKEN"] != "${FLEET_TOKEN}" {
		t.Errorf("the token must be a reference, never a value: %q", fl.Env["FLEET_TOKEN"])
	}
	s, err := os.ReadFile(f.Settings)
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{`"onFailure": "block"`, "Edit|Write|NotebookEdit|MultiEdit|Bash", "pre-tool-use"} {
		if !bytes.Contains(s, []byte(want)) {
			t.Errorf("settings lack %q:\n%s", want, s)
		}
	}
	for _, p := range []string{filepath.Join(".git", "info", "exclude"), filepath.Join(".git", "info", "attributes")} {
		got, err := os.ReadFile(filepath.Join(dir, p))
		if err != nil {
			t.Fatal(err)
		}
		if lines := strings.Split(strings.TrimSpace(string(got)), "\n"); len(lines) != 1 {
			t.Errorf("%s must not grow on a second run: %q", p, got)
		}
	}
	if !strings.Contains(string(mustRead(t, filepath.Join(dir, ".git", "info", "attributes"))), "/CHANGELOG.md merge=union") {
		t.Error("hot files must union-merge in the workspace too")
	}
	proto := Protocol([]string{"CHANGELOG.md"})
	if n := strings.Count(proto, "\n"); n > 25 {
		t.Errorf("the protocol is %d lines; it is paid on every request", n)
	}
	for _, tool := range []string{"lease_acquire", "land_submit", "land_wait", "board_intents", "trunk_digest", "workspace_sync", "CHANGELOG.md"} {
		if !strings.Contains(proto, tool) {
			t.Errorf("the protocol does not mention %s", tool)
		}
	}
	flags := strings.Join(append(Flags(f), HeadlessFlags()...), " ")
	if got := Flags(f); len(got) != 4 || got[0] != "--settings" || got[2] != "--mcp-config" {
		t.Errorf("Flags must be the two files and nothing else: %v", got)
	}
	for _, want := range []string{"--permission-mode dontAsk", "--strict-mcp-config", "mcp__fleet__*"} {
		if !strings.Contains(flags, want) {
			t.Errorf("flags lack %q: %s", want, flags)
		}
	}
	if Env("/d", "/w", "w", "tok", "")["CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS"] != "0" {
		t.Error("land_wait would be backgrounded after 2 minutes")
	}
}

// A container layout: config outside the workspace, no instructions file, and an
// MCP environment that holds no token and no reference to one.
func TestWriteAgentFilesForAContainer(t *testing.T) {
	dir, conf := t.TempDir(), filepath.Join(t.TempDir(), "conf")
	if err := os.MkdirAll(filepath.Join(dir, ".git", "info"), 0o755); err != nil {
		t.Fatal(err)
	}
	env := Env("/fleet", "/workspace", "w1", "", "/fleet-agent/token")
	if _, ok := env["FLEET_TOKEN"]; ok || env["FLEET_TOKEN_FILE"] != "/fleet-agent/token" || env["FLEET_WORKSPACE"] != "w1" {
		t.Errorf("env: %v", env)
	}
	f, err := WriteAgentFiles(dir, AgentOptions{Bin: "/usr/local/bin/fleet", HotFiles: []string{"CHANGELOG.md"}, ConfigDir: conf,
		NoInstructions: true, MCPEnv: map[string]string{"FLEET_TOKEN_FILE": env["FLEET_TOKEN_FILE"]}})
	if err != nil {
		t.Fatal(err)
	}
	if f.Dir != conf {
		t.Errorf("config went to %s", f.Dir)
	}
	if strings.Contains(string(mustRead(t, f.MCP)), "FLEET_TOKEN}") {
		t.Errorf("the MCP config still refers to a token variable: %s", mustRead(t, f.MCP))
	}
	if _, err := os.Stat(filepath.Join(dir, ProtocolFile)); !os.IsNotExist(err) {
		t.Errorf("%s was written: %v", ProtocolFile, err)
	}
	if _, err := os.Stat(filepath.Join(dir, ".git", "fleet")); !os.IsNotExist(err) {
		t.Errorf(".git/fleet was written: %v", err)
	}
	if !strings.Contains(string(mustRead(t, filepath.Join(dir, ".git", "info", "attributes"))), "/CHANGELOG.md merge=union") {
		t.Error("hot files must still union-merge in the workspace")
	}
}

// The benchmark measures the protocol users get: bench/harness/instructions/S3.md
// is Protocol's body, word for word. Change them together.
func TestBenchmarkInstructionsAreTheProtocol(t *testing.T) {
	file := strings.TrimSpace(string(mustRead(t, filepath.Join("..", "..", "bench", "harness", "instructions", "S3.md"))))
	body := strings.TrimSpace(strings.TrimPrefix(Protocol([]string{"CHANGELOG.md"}), "# Working with fleet"))
	if file != body {
		t.Errorf("S3.md and Protocol differ:\n--- S3.md\n%s\n--- Protocol\n%s", file, body)
	}
}

func mustRead(t *testing.T, p string) []byte {
	t.Helper()
	b, err := os.ReadFile(p)
	if err != nil {
		t.Fatal(err)
	}
	return b
}

// The post-commit hook is fleet's file in fleet's repository. It warns and must never
// fail a commit, whatever state fleet is in.
func TestPostCommitHookNeverBlocksACommit(t *testing.T) {
	ws := t.TempDir()
	run := func(args ...string) string {
		t.Helper()
		cmd := exec.Command("git", args...)
		cmd.Dir = ws
		cmd.Env = append(os.Environ(), "GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_NOSYSTEM=1", "GIT_AUTHOR_NAME=a", "GIT_AUTHOR_EMAIL=a@x", "GIT_COMMITTER_NAME=a", "GIT_COMMITTER_EMAIL=a@x")
		out, err := cmd.CombinedOutput()
		if err != nil {
			t.Fatalf("git %v: %v\n%s", args, err, out)
		}
		return string(out)
	}
	run("init", "-q", "-b", "main")
	// A fleet binary that says something and fails, with a space and a quote in its path.
	bin := filepath.Join(t.TempDir(), "it's a dir", "fleet")
	if err := os.MkdirAll(filepath.Dir(bin), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(bin, []byte("#!/bin/sh\necho \"called: $*\"\nexit 7\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	if _, err := WriteAgentFiles(ws, AgentOptions{Bin: bin, NoInstructions: true}); err != nil {
		t.Fatal(err)
	}
	fi, err := os.Stat(filepath.Join(ws, ".git", "hooks", "post-commit"))
	if err != nil || fi.Mode().Perm()&0o100 == 0 {
		t.Fatalf("hook: %v %v", fi, err)
	}
	if err := os.WriteFile(filepath.Join(ws, "f"), []byte("x\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	run("add", "f")
	out := run("commit", "-m", "work") // run fails the test on a non-zero exit
	if !strings.Contains(out, "called: lease check --commit") {
		t.Fatalf("the hook's output must reach whoever committed: %s", out)
	}
	if strings.TrimSpace(run("log", "--format=%s")) != "work" {
		t.Fatal("the commit is not there")
	}
	// With no binary at all, the commit still goes through, silently.
	if err := os.Remove(bin); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(ws, "f"), []byte("y\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	run("add", "f")
	run("commit", "-qm", "more")
}
