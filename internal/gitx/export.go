package gitx

import (
	"context"
	"errors"
	"fmt"
	"os/exec"
	"strings"
)

// RefSHA returns the object a ref names, or "" when the ref does not exist.
func (r Repo) RefSHA(ctx context.Context, ref string) (string, error) {
	out, err := r.exec(ctx, nil, "rev-parse", "--verify", "--quiet", ref+"^{commit}")
	var ee *exec.ExitError
	if err != nil && errors.As(err, &ee) && ee.ExitCode() == 1 {
		return "", nil // --quiet: exit 1 and no message means "no such ref"
	}
	return strings.TrimSpace(out), err
}

// IsAncestor says whether ancestor is reachable from descendant. A commit this
// repository does not have is not an ancestor of anything in it.
func (r Repo) IsAncestor(ctx context.Context, ancestor, descendant string) (bool, error) {
	_, err := r.exec(ctx, nil, "merge-base", "--is-ancestor", ancestor, descendant)
	if err == nil {
		return true, nil
	}
	var ee *exec.ExitError
	if errors.As(err, &ee) && ee.ExitCode() == 1 {
		return false, nil
	}
	if _, cerr := r.exec(ctx, nil, "cat-file", "-e", ancestor+"^{commit}"); cerr != nil {
		return false, nil
	}
	return false, err
}

// CheckBranchName refuses a name git would not accept as a branch.
func CheckBranchName(ctx context.Context, name string) error {
	if strings.HasPrefix(name, "refs/") || strings.HasPrefix(name, "-") {
		return fmt.Errorf("%q is not a branch name: give the short name, for example review/fleet-1", name)
	}
	if _, err := Run(ctx, "", "check-ref-format", "--branch", name); err != nil {
		return fmt.Errorf("%q is not a valid branch name", name)
	}
	return nil
}

// CheckRemote refuses a remote that git would read as an option (--upload-pack=...,
// -oProxyCommand=...) or whose transport runs a command (ext::, fd::), whether a human typed
// it or a repo's config holds it. Every gitx call that takes a remote checks it again and
// puts "--" before it.
func CheckRemote(remote string) error {
	low := strings.ToLower(remote)
	switch {
	case remote == "":
		return errors.New("the remote is empty: pass --remote <name|url>")
	case strings.HasPrefix(remote, "-"):
		return fmt.Errorf("%q is not a remote: it starts with '-', which git would read as an option", remote)
	case strings.HasPrefix(low, "ext::"), strings.HasPrefix(low, "fd::"):
		return fmt.Errorf("%q is not a remote fleet export pushes to: the %s transport runs a command or uses a file descriptor", remote, low[:strings.Index(low, "::")+2])
	}
	return nil
}

// RemoteDefaultBranch is the branch a remote's HEAD names ("" when the remote
// does not say, as an empty repository may not).
func (r Repo) RemoteDefaultBranch(ctx context.Context, remote string) (string, error) {
	if err := CheckRemote(remote); err != nil {
		return "", err
	}
	out, err := r.Run(ctx, "ls-remote", "--symref", "--", remote, "HEAD")
	if err != nil {
		return "", err
	}
	for line := range strings.SplitSeq(out, "\n") {
		if ref, ok := strings.CutPrefix(line, "ref: refs/heads/"); ok {
			name, _, _ := strings.Cut(ref, "\t")
			return name, nil
		}
	}
	return "", nil
}

// RemoteBranch is the commit a branch has on the remote, or "" if it has none.
func (r Repo) RemoteBranch(ctx context.Context, remote, branch string) (string, error) {
	if err := CheckRemote(remote); err != nil {
		return "", err
	}
	out, err := r.Run(ctx, "ls-remote", "--", remote, "refs/heads/"+branch)
	if err != nil {
		return "", err
	}
	sha, _, _ := strings.Cut(out, "\t")
	return sha, nil
}

// PushCommit publishes commit as refs/heads/<branch> on the remote. Without
// force it is an ordinary push, which git refuses when it is not a
// fast-forward. With force it moves the branch only from the commit the caller
// saw (force-with-lease), so a push that raced with someone else's fails.
func (r Repo) PushCommit(ctx context.Context, remote, commit, branch string, force bool, saw string) error {
	if err := CheckRemote(remote); err != nil {
		return err
	}
	args := []string{"push", "--quiet"}
	if force {
		args = append(args, "--force-with-lease=refs/heads/"+branch+":"+saw)
	}
	_, err := r.Run(ctx, append(args, "--", remote, commit+":refs/heads/"+branch)...)
	return err
}
