package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/rutts29/fleet/internal/workspace"
)

// `fleet agent command` hands a session what it needs and forces nothing on it: no
// permission mode, no tool list, no MCP exclusivity (CLAUDE.md rule 9, review C/N2).
func TestAgentCommandForcesNoModeOrToolSet(t *testing.T) {
	ws := filepath.Join(t.TempDir(), "alice")
	if err := os.MkdirAll(filepath.Join(ws, ".git", "fleet"), 0o755); err != nil {
		t.Fatal(err)
	}
	info := workspace.Info{Name: "alice", Path: ws, Venv: true}
	tokenFile := filepath.Join(ws, ".git", "fleet", "token")
	r := agentCommand("alice", info, seenPaths{tokenFile: tokenFile}, "/repo/.fleet", "", true)

	for _, want := range []string{"FLEET_DIR=/repo/.fleet", "FLEET_WORKSPACE=alice", "FLEET_WORKSPACE_DIR=" + ws, "FLEET_TOKEN_FILE=" + tokenFile,
		"--mcp-config", "--settings", "claude -p"} {
		if !strings.Contains(r.Command, want) {
			t.Errorf("example lacks %q:\n%s", want, r.Command)
		}
	}
	for _, forced := range []string{"--permission-mode", "dontAsk", "--allowedTools", "--strict-mcp-config", "--model"} {
		if strings.Contains(r.Command, forced) {
			t.Errorf("example forces %q:\n%s", forced, r.Command)
		}
	}
	if strings.Contains(r.Command, "FLEET_TOKEN=") {
		t.Errorf("the token file is the reference, not FLEET_TOKEN:\n%s", r.Command)
	}

	var out bytes.Buffer
	renderSession(&printer{w: &out}, agentCommand("alice", info, seenPaths{}, "/repo/.fleet", "", false), ws)
	text := out.String()
	for _, want := range []string{"FLEET_WORKSPACE=alice", "FLEET_TOKEN=<your agent token>", "MCP server entry", "Hook entry, optional"} {
		if !strings.Contains(text, want) {
			t.Errorf("session text lacks %q:\n%s", want, text)
		}
	}
	if strings.Contains(text, "claude -p") || strings.Contains(text, "dontAsk") {
		t.Errorf("session text prints a command or a mode without being asked:\n%s", text)
	}

	if err := writeTokenFile(tokenFile, "SECRET"); err != nil {
		t.Fatal(err)
	}
	if st, err := os.Stat(tokenFile); err != nil || st.Mode().Perm() != 0o600 {
		t.Fatalf("token file mode: %v %v", st, err)
	}
}
