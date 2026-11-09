package gitx

import (
	"context"
	"path/filepath"
	"strings"
	"testing"
)

func TestExportHelpers(t *testing.T) {
	ctx := context.Background()
	src := repo(t)
	write(t, src, "a", "1")
	first := commitAll(t, src, "first")
	write(t, src, "a", "2")
	second := commitAll(t, src, "second")

	if got, err := src.RefSHA(ctx, "refs/heads/main"); err != nil || got != second {
		t.Fatalf("RefSHA = %q, %v", got, err)
	}
	if got, err := src.RefSHA(ctx, "refs/heads/nope"); err != nil || got != "" {
		t.Fatalf("RefSHA of a missing ref = %q, %v; want empty and no error", got, err)
	}
	for _, tc := range []struct {
		a, d string
		want bool
	}{{first, second, true}, {second, first, false}, {second, second, true}, {strings.Repeat("a", 40), second, false}} {
		if got, err := src.IsAncestor(ctx, tc.a, tc.d); err != nil || got != tc.want {
			t.Errorf("IsAncestor(%.7s, %.7s) = %v, %v; want %v", tc.a, tc.d, got, err, tc.want)
		}
	}

	remote := filepath.Join(t.TempDir(), "remote.git")
	must(t, Repo{Dir: filepath.Dir(remote)}, "init", "--quiet", "--bare", "--initial-branch=trunkish", remote)
	if got, err := src.RemoteDefaultBranch(ctx, remote); err != nil || (got != "" && got != "trunkish") {
		t.Fatalf("RemoteDefaultBranch = %q, %v", got, err)
	}
	if got, err := src.RemoteBranch(ctx, remote, "review/x"); err != nil || got != "" {
		t.Fatalf("RemoteBranch before the push = %q, %v", got, err)
	}
	if err := src.PushCommit(ctx, remote, first, "review/x", false, ""); err != nil {
		t.Fatal(err)
	}
	if got, _ := src.RemoteBranch(ctx, remote, "review/x"); got != first {
		t.Fatalf("remote has %s, want %s", got, first)
	}
	if err := src.PushCommit(ctx, remote, second, "review/x", false, ""); err != nil {
		t.Fatalf("fast-forward push: %v", err)
	}
	// a plain push of a commit that is not a descendant is refused by git
	if err := src.PushCommit(ctx, remote, first, "review/x", false, ""); err == nil {
		t.Fatal("a rewind was pushed without force")
	}
	// force moves it only from the commit the caller saw
	if err := src.PushCommit(ctx, remote, first, "review/x", true, first); err == nil {
		t.Fatal("force-with-lease moved a branch from a stale view")
	}
	if err := src.PushCommit(ctx, remote, first, "review/x", true, second); err != nil {
		t.Fatalf("force from the seen commit: %v", err)
	}

	for _, bad := range []string{"refs/heads/x", "-x", "a..b", "a b", ""} {
		if CheckBranchName(ctx, bad) == nil {
			t.Errorf("branch name %q accepted", bad)
		}
	}
	if err := CheckBranchName(ctx, "review/fleet-1"); err != nil {
		t.Errorf("review/fleet-1: %v", err)
	}
}
