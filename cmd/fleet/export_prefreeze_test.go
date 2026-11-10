package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// Decisions row 25: no value a human passes to fleet export (--remote, the branch) or the
// origin URL it reads from config reaches a git command line where git could read it as an
// option or as a transport that runs a command. A git wrapper first on PATH records every
// argv; the export is refused and no git invocation carries the value.
func TestExportRefusesOptionShapedValues(t *testing.T) {
	f := newExportFixture(t, "main")
	real, err := exec.LookPath("git")
	if err != nil {
		t.Fatal(err)
	}
	bin, argv := t.TempDir(), filepath.Join(t.TempDir(), "argv")
	wrapper := "#!/bin/sh\nprintf '%s\\n' \"$*\" >> " + argv + "\nexec " + real + " \"$@\"\n"
	if err := os.WriteFile(filepath.Join(bin, "git"), []byte(wrapper), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	canary := filepath.Join(t.TempDir(), "ran")
	ran := func(value string) {
		t.Helper()
		b, _ := os.ReadFile(argv)
		if strings.Contains(string(b), value) {
			t.Fatalf("git ran with %q:\n%s", value, b)
		}
		if _, err := os.Stat(canary); err == nil {
			t.Fatalf("%q ran a command", value)
		}
	}
	for _, remote := range []string{
		"--upload-pack=touch " + canary,
		"-oProxyCommand=touch " + canary,
		"--receive-pack=touch " + canary,
		"ext::sh -c touch% " + canary,
		"EXT::sh -c touch% " + canary,
		"fd::3",
	} {
		if out, code := f.fleet("review/x", "--remote="+remote); code == 0 {
			t.Fatalf("--remote=%q was accepted: %s", remote, out)
		}
		ran(remote)
	}
	for _, branch := range []string{"-oProxyCommand=touch " + canary, "--upload-pack=touch " + canary} {
		if out, code := f.fleet("--remote=file://"+f.remote, "--", branch); code == 0 {
			t.Fatalf("branch %q was accepted: %s", branch, out)
		}
		ran(branch)
	}
	// The origin URL comes from the repo's config, which the human may not have written.
	mustGit(t, f.top, "init", "--quiet")
	mustGit(t, f.top, "config", "remote.origin.url", "--upload-pack=touch "+canary)
	if err := os.Remove(argv); err != nil && !os.IsNotExist(err) {
		t.Fatal(err)
	}
	if out, code := f.fleet("review/x"); code == 0 {
		t.Fatalf("an option-shaped origin was accepted: %s", out)
	}
	b, _ := os.ReadFile(argv)
	for line := range strings.SplitSeq(strings.TrimSpace(string(b)), "\n") {
		if strings.Contains(line, "--upload-pack") && !strings.HasPrefix(line, "remote get-url") {
			t.Fatalf("git ran with the origin URL as an option: %q", line)
		}
	}
	// Control: an ordinary remote still exports.
	if out, code := f.fleet("review/ok", "--remote=file://"+f.remote); code != 0 || f.remoteBranch(t, "review/ok") == "" {
		t.Fatalf("an ordinary export: code %d %s", code, out)
	}
}
