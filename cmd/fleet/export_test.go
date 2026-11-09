package main

import (
	"bytes"
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/rutts29/fleet/internal/gitx"
)

func TestPlanExport(t *testing.T) {
	base := exportFacts{Branch: "review/fleet-1", DefaultBranch: "main", TrunkSHA: "aaa", RemoteSHA: ""}
	tests := []struct {
		name   string
		mod    func(*exportFacts)
		want   exportAction
		errHas string
	}{
		{"new branch", func(*exportFacts) {}, exportCreate, ""},
		{"same sha is a no-op", func(f *exportFacts) { f.RemoteSHA = "aaa" }, exportNoop, ""},
		{"fast-forward", func(f *exportFacts) { f.RemoteSHA, f.Ancestor = "bbb", true }, exportFF, ""},
		{"diverged needs --force", func(f *exportFacts) { f.RemoteSHA = "bbb" }, "", "--force"},
		{"diverged with --force", func(f *exportFacts) { f.RemoteSHA, f.Force = "bbb", true }, exportForce, ""},
		{"default branch refused", func(f *exportFacts) { f.Branch = "main" }, "", "default branch"},
		{"default branch refused even as a no-op", func(f *exportFacts) { f.Branch, f.RemoteSHA = "main", "aaa" }, "", "default branch"},
		{"--force does not unlock the default branch", func(f *exportFacts) { f.Branch, f.Force = "main", true }, "", "default branch"},
		{"--force-default unlocks it", func(f *exportFacts) { f.Branch, f.ForceDefault = "main", true }, exportCreate, ""},
		{"a remote default other than main", func(f *exportFacts) { f.DefaultBranch, f.Branch = "develop", "develop" }, "", "default branch"},
		{"main is fine when the default is develop", func(f *exportFacts) { f.DefaultBranch, f.Branch = "develop", "main" }, exportCreate, ""},
		{"unknown default: main refused", func(f *exportFacts) { f.DefaultBranch, f.Branch = "", "main" }, "", "default branch"},
		{"unknown default: master refused", func(f *exportFacts) { f.DefaultBranch, f.Branch = "", "master" }, "", "default branch"},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			f := base
			tc.mod(&f)
			got, err := planExport(f)
			if tc.errHas != "" {
				if err == nil || !strings.Contains(err.Error(), tc.errHas) {
					t.Fatalf("err = %v, want one containing %q", err, tc.errHas)
				}
				return
			}
			if err != nil || got != tc.want {
				t.Fatalf("got %q, %v; want %q", got, err, tc.want)
			}
		})
	}
}

func TestRefuseAgent(t *testing.T) {
	for _, k := range agentEnv {
		env := map[string]string{k: "x"}
		if err := refuseAgent(func(s string) string { return env[s] }); err == nil || !strings.Contains(err.Error(), k) {
			t.Errorf("%s set: err = %v", k, err)
		}
	}
	if err := refuseAgent(func(string) string { return "" }); err != nil {
		t.Errorf("a human's environment was refused: %v", err)
	}
}

func TestRedactAndLinks(t *testing.T) {
	if got := redact("https://bob:s3cret@github.com/o/r.git"); strings.Contains(got, "s3cret") || strings.Contains(got, "bob") {
		t.Errorf("credentials survived: %s", got)
	}
	if got := redact("git@github.com:o/r.git"); got != "git@github.com:o/r.git" {
		t.Errorf("scp form changed: %s", got)
	}
	for _, remote := range []string{"git@github.com:o/r.git", "https://github.com/o/r", "https://tok:x@github.com/o/r.git", "ssh://git@github.com/o/r.git"} {
		cmd, cmp := pullRequestLinks(remote, "review/fleet-1")
		if cmp != "https://github.com/o/r/compare/review/fleet-1?expand=1" || cmd != "gh pr create --head review/fleet-1" {
			t.Errorf("%s: %q %q", remote, cmd, cmp)
		}
	}
	if _, cmp := pullRequestLinks("file:///x/y.git", "b"); cmp != "" {
		t.Errorf("a non-GitHub remote got a compare URL: %s", cmp)
	}
}

// exportFixture is a repository with .fleet/trunk.git holding one commit on main,
// a human token, and a bare remote. No fleetd runs.
type exportFixture struct {
	top, dir, remote string
	trunk            gitx.Repo
}

func newExportFixture(t *testing.T, remoteDefault string) *exportFixture {
	t.Helper()
	for _, k := range agentEnv {
		t.Setenv(k, "")
	}
	t.Setenv("GIT_CONFIG_GLOBAL", "/dev/null")
	t.Setenv("GIT_CONFIG_NOSYSTEM", "1")
	for _, k := range []string{"GIT_AUTHOR", "GIT_COMMITTER"} {
		t.Setenv(k+"_NAME", "t")
		t.Setenv(k+"_EMAIL", "t@x")
	}
	ctx := context.Background()
	root := t.TempDir()
	f := &exportFixture{top: filepath.Join(root, "repo"), remote: filepath.Join(root, "remote.git")}
	f.dir = filepath.Join(f.top, ".fleet")
	mustGit(t, root, "init", "--quiet", "--bare", "--initial-branch="+remoteDefault, f.remote)
	mustGit(t, root, "init", "--quiet", "--bare", "--initial-branch=main", filepath.Join(f.dir, "trunk.git"))
	if err := os.WriteFile(filepath.Join(f.dir, "human.token"), []byte("tok\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	f.trunk = gitx.Hermetic(filepath.Join(f.dir, "trunk.git"))
	f.advance(ctx, t, "first")
	return f
}

func mustGit(t *testing.T, dir string, args ...string) string {
	t.Helper()
	out, err := gitx.Run(context.Background(), dir, args...)
	if err != nil {
		t.Fatal(err)
	}
	return out
}

// advance adds a commit to trunk's main.
func (f *exportFixture) advance(ctx context.Context, t *testing.T, msg string) string {
	t.Helper()
	g := f.trunk.With("GIT_AUTHOR_NAME=t", "GIT_AUTHOR_EMAIL=t@x", "GIT_COMMITTER_NAME=t", "GIT_COMMITTER_EMAIL=t@x")
	tree, err := g.Run(ctx, "hash-object", "-t", "tree", "-w", "--stdin", "--literally")
	if err != nil {
		t.Fatal(err)
	}
	args := []string{"commit-tree", tree, "-m", msg}
	if parent, _ := f.trunk.RefSHA(ctx, "refs/heads/main"); parent != "" {
		args = append(args, "-p", parent)
	}
	sha, err := g.Run(ctx, args...)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := g.Run(ctx, "update-ref", "refs/heads/main", sha); err != nil {
		t.Fatal(err)
	}
	return sha
}

func (f *exportFixture) fleet(args ...string) (string, int) {
	var out bytes.Buffer
	code := run(context.Background(), append([]string{"export", "--dir", f.dir}, args...), &out)
	return out.String(), code
}

func (f *exportFixture) remoteBranch(t *testing.T, b string) string {
	t.Helper()
	sha, err := gitx.Repo{Dir: f.remote}.RefSHA(context.Background(), "refs/heads/"+b)
	if err != nil {
		t.Fatal(err)
	}
	return sha
}

func TestExportEndToEnd(t *testing.T) {
	ctx := context.Background()
	f := newExportFixture(t, "main")
	remote := "file://" + f.remote
	tip, _ := f.trunk.RefSHA(ctx, "refs/heads/main")

	if out, code := f.fleet("review/one", "--remote", remote); code != 0 || !strings.Contains(out, tip) {
		t.Fatalf("export: code %d out %q", code, out)
	}
	if got := f.remoteBranch(t, "review/one"); got != tip {
		t.Fatalf("remote branch = %s, want %s", got, tip)
	}
	if out, code := f.fleet("review/one", "--remote", remote); code != 0 || !strings.Contains(out, "nothing to push") {
		t.Fatalf("second export not a no-op: code %d out %q", code, out)
	}
	if _, code := f.fleet("main", "--remote", remote); code == 0 || f.remoteBranch(t, "main") != "" {
		t.Fatalf("pushed to the remote's default branch without --force-default (code %d)", code)
	}

	next := f.advance(ctx, t, "second")
	if _, code := f.fleet("review/one", "--remote", remote); code != 0 || f.remoteBranch(t, "review/one") != next {
		t.Fatalf("fast-forward export failed (code %d)", code)
	}
	// someone else's work lands on the review branch: trunk no longer contains it
	mustGit(t, f.dir, "--git-dir", f.remote, "update-ref", "refs/heads/review/one", mustGit(t, f.dir, "--git-dir", f.remote, "commit-tree", "-m", "theirs", mustGit(t, f.dir, "--git-dir", f.remote, "rev-parse", next+"^{tree}")))
	theirs := f.remoteBranch(t, "review/one")
	if _, code := f.fleet("review/one", "--remote", remote); code == 0 || f.remoteBranch(t, "review/one") != theirs {
		t.Fatalf("a non-fast-forward was pushed without --force (code %d)", code)
	}
	if _, code := f.fleet("review/one", "--remote", remote, "--force"); code != 0 || f.remoteBranch(t, "review/one") != next {
		t.Fatalf("--force did not replace the branch (code %d)", code)
	}
	if _, code := f.fleet("main", "--remote", remote, "--force-default"); code != 0 || f.remoteBranch(t, "main") != next {
		t.Fatalf("--force-default did not push to the default branch (code %d)", code)
	}
}

func TestExportRefusals(t *testing.T) {
	f := newExportFixture(t, "main")
	remote := "file://" + f.remote

	if _, code := f.fleet(); code == 0 {
		t.Error("no branch: want an error")
	}
	if _, code := f.fleet("refs/heads/x", "--remote", remote); code == 0 {
		t.Error("a full ref name was accepted")
	}
	if _, code := f.fleet("bad..name", "--remote", remote); code == 0 {
		t.Error("an invalid branch name was accepted")
	}
	if _, code := f.fleet("review/x"); code == 0 {
		t.Error("no --remote and no origin in the repo: want an error")
	}
	t.Setenv("FLEET_TOKEN", "agent-token")
	if _, code := f.fleet("review/x", "--remote", remote); code == 0 || f.remoteBranch(t, "review/x") != "" {
		t.Error("exported from an agent's environment")
	}
	t.Setenv("FLEET_TOKEN", "")
	if err := os.Remove(filepath.Join(f.dir, "human.token")); err != nil {
		t.Fatal(err)
	}
	if _, code := f.fleet("review/x", "--remote", remote); code == 0 || f.remoteBranch(t, "review/x") != "" {
		t.Error("exported without the human's token")
	}
}

func TestExportDefaultRemoteIsOrigin(t *testing.T) {
	f := newExportFixture(t, "main")
	mustGit(t, f.top, "init", "--quiet")
	mustGit(t, f.top, "remote", "add", "origin", "file://"+f.remote)
	if out, code := f.fleet("review/origin"); code != 0 {
		t.Fatalf("code %d: %s", code, out)
	}
	if f.remoteBranch(t, "review/origin") == "" {
		t.Fatal("did not push to origin")
	}
}
