package mcp

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"github.com/rutts29/fleet/internal/api"
)

// Surface review F5a: a workspace named through a symlink, in the payload's path or in
// FLEET_WORKSPACE_DIR, is the same workspace; a symlink inside it that leads out is out.
func TestEditTargetResolvesSymlinksOnBothSides(t *testing.T) {
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	ws, out := filepath.Join(root, "ws"), filepath.Join(root, "elsewhere")
	for _, d := range []string{filepath.Join(ws, "pkg"), out} {
		if err := os.MkdirAll(d, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	lnk := filepath.Join(root, "lnk")
	if err := os.Symlink(ws, lnk); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(out, filepath.Join(ws, "away")); err != nil {
		t.Fatal(err)
	}
	write := func(p string) HookInput { return HookInput{ToolName: "Write", Cwd: root, ToolInput: toolInput(p, "")} }
	for _, c := range []struct {
		name, path, workspace, rel string
		inside                     bool
	}{
		{"the file named through the symlink", filepath.Join(lnk, "pkg", "a.py"), ws, "pkg/a.py", true},
		{"a new file under a directory that does not exist yet, through the symlink", filepath.Join(lnk, "new", "dir", "b.py"), ws, "new/dir/b.py", true},
		{"the workspace named through the symlink", filepath.Join(ws, "pkg", "a.py"), lnk, "pkg/a.py", true},
		{"both through the symlink", filepath.Join(lnk, "pkg", "a.py"), lnk, "pkg/a.py", true},
		{"a symlink in the workspace that leads out", filepath.Join(ws, "away", "x.py"), ws, "", false},
		{"a sibling", filepath.Join(out, "x.py"), ws, "", false},
	} {
		rel, inside := EditTarget(write(c.path), c.workspace)
		if rel != c.rel || inside != c.inside {
			t.Errorf("%s: (%q, %v), want (%q, %v)", c.name, rel, inside, c.rel, c.inside)
		}
	}
}

// Surface review F5b: a write tool into .git is denied by the hook itself, without
// asking fleetd, so not even a lease a human approved over the whole tree reaches it.
func TestHookDeniesGitDirectoryEdits(t *testing.T) {
	ws, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	for _, p := range []string{".git/fleet/settings.json", ".git/hooks/post-commit", "sub/.GIT/config"} {
		b, _ := json.Marshal(map[string]any{"tool_name": "Write", "cwd": ws, "tool_input": map[string]string{"file_path": filepath.Join(ws, p)}})
		var out bytes.Buffer
		down := api.NewClient(filepath.Join(ws, "no-socket"), "t") // never reached
		if err := RunHook(context.Background(), bytes.NewReader(b), &out, down, ws); err != nil {
			t.Fatalf("%s: %v", p, err)
		}
		if !strings.Contains(out.String(), `"permissionDecision":"deny"`) || !strings.Contains(out.String(), ".git directory") {
			t.Errorf("%s: %s", p, out.String())
		}
	}
}

// First-time trip-up 2: the hook entry carries its own settings, as the MCP entry does.
func TestHookEntryCarriesItsSettings(t *testing.T) {
	b, err := Settings("/bin/fleet", map[string]string{"FLEET_DIR": "/r/.fleet", "FLEET_WORKSPACE_DIR": "/w/a", "FLEET_TOKEN_FILE": "/w/a/.git/fleet/token", "FLEET_TOKEN": "never"})
	if err != nil {
		t.Fatal(err)
	}
	var s struct {
		Hooks struct {
			PreToolUse []struct {
				Hooks []struct {
					Args []string `json:"args"`
				} `json:"hooks"`
			} `json:"PreToolUse"`
		} `json:"hooks"`
	}
	if err := json.Unmarshal(b, &s); err != nil {
		t.Fatal(err)
	}
	args := s.Hooks.PreToolUse[0].Hooks[0].Args
	want := []string{"hook", "pre-tool-use", "--dir", "/r/.fleet", "--workspace-dir", "/w/a", "--token-file", "/w/a/.git/fleet/token"}
	if !slices.Equal(args, want) {
		t.Fatalf("args %v, want %v", args, want)
	}
	if bytes.Contains(b, []byte("never")) {
		t.Fatal("a token value must never be written into the settings")
	}
	if b, _ := Settings("/bin/fleet", nil); !bytes.Contains(b, []byte(`"pre-tool-use"`)) || bytes.Contains(b, []byte("--dir")) {
		t.Fatalf("no env: the environment, as before: %s", b)
	}
}

// Surface review F3b: an overlay workspace's .git is a file pointing at its git
// directory; setup writes there, not into a .git/ that cannot exist.
func TestWriteAgentFilesFollowsAGitFile(t *testing.T) {
	root := t.TempDir()
	ws, gd := filepath.Join(root, "mnt", "ov1"), filepath.Join(root, "layer", "ov1", "git")
	for _, d := range []string{ws, filepath.Join(gd, "info")} {
		if err := os.MkdirAll(d, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(filepath.Join(ws, ".git"), []byte("gitdir: "+gd+"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	f, err := WriteAgentFiles(ws, AgentOptions{Bin: "/bin/fleet", HotFiles: []string{"CHANGELOG.md"}})
	if err != nil {
		t.Fatal(err)
	}
	if f.Dir != filepath.Join(gd, "fleet") {
		t.Fatalf("config in %s, want %s", f.Dir, filepath.Join(gd, "fleet"))
	}
	for _, p := range []string{filepath.Join(gd, "fleet", "settings.json"), filepath.Join(gd, "info", "exclude"), filepath.Join(gd, "hooks", "post-commit"), filepath.Join(gd, "info", "attributes"), filepath.Join(ws, ProtocolFile)} {
		if _, err := os.Stat(p); err != nil {
			t.Errorf("%s: %v", p, err)
		}
	}
	// A linked worktree: info/ and hooks/ are the common directory's.
	common := filepath.Join(root, "main", ".git")
	wt := filepath.Join(common, "worktrees", "w")
	if err := os.MkdirAll(wt, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(wt, "commondir"), []byte("../..\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	ws2 := filepath.Join(root, "w")
	if err := os.MkdirAll(ws2, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(ws2, ".git"), []byte("gitdir: "+wt+"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if g, c := GitDirs(ws2); g != wt || c != common {
		t.Fatalf("worktree: %s %s", g, c)
	}
}
