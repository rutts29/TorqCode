package gitx

import (
	"context"
	"strings"
	"testing"
)

// Decisions row 25: every gitx call that takes a remote refuses an option-shaped one or a
// command transport itself, before git runs, whatever its caller checked.
func TestRemoteCallsRefuseOptionsAndCommandTransports(t *testing.T) {
	ctx := context.Background()
	r := Repo{Dir: t.TempDir()}
	for _, bad := range []string{"--upload-pack=touch x", "-oProxyCommand=touch x", "ext::sh -c touch% x", "Fd::3", ""} {
		_, e1 := r.RemoteDefaultBranch(ctx, bad)
		_, e2 := r.RemoteBranch(ctx, bad, "b")
		e3 := r.PushCommit(ctx, bad, "HEAD", "b", false, "")
		for _, err := range []error{e1, e2, e3} {
			if err == nil || strings.Contains(err.Error(), "exit status") {
				t.Fatalf("%q: want a refusal before git runs, got %v", bad, err)
			}
		}
	}
	for _, ok := range []string{"origin", "file:///x/r.git", "git@github.com:o/r.git", "https://github.com/o/r", "../r.git"} {
		if err := CheckRemote(ok); err != nil {
			t.Fatalf("%q refused: %v", ok, err)
		}
	}
}
