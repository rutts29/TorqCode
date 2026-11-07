package workspace

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"

	"github.com/rutts29/fleet/internal/gitx"
	"github.com/rutts29/fleet/internal/queue"
)

// SyncStatus is how a Sync ended.
type SyncStatus string

const (
	UpToDate    SyncStatus = "up-to-date"   // the branch already contains trunk's tip
	FastForward SyncStatus = "fast-forward" // the branch had no commits of its own
	Rebased     SyncStatus = "rebased"      // own commits replayed onto trunk's tip
	Conflict    SyncStatus = "conflict"     // rebase stopped; resolve and `git rebase --continue`
)

// SyncResult is returned as data so an agent does not have to parse git.
type SyncResult struct {
	Status    SyncStatus `json:"status"`
	Base      string     `json:"base"`                // trunk's tip (the new base unless Conflict)
	Conflicts []string   `json:"conflicts,omitempty"` // unmerged paths, set with Conflict
}

// Sync brings the workspace branch up to trunk and records the new base in the
// workspace's record. The work is SyncDir.
func (l *Local) Sync(ctx context.Context, name string) (SyncResult, error) {
	info, err := l.load(name)
	if err != nil {
		return SyncResult{}, err
	}
	res, err := SyncDir(ctx, info.Path, l.branch(), info.Base)
	if err != nil || res.Status == Conflict {
		return res, err
	}
	info.Base = res.Base
	if err := l.save(info); err != nil {
		return SyncResult{}, err
	}
	return res, nil
}

// SyncDir runs in the checkout at dir: fetch the trunk remote, then rebase onto
// its tip (finding D5: a rejected entry needs a way back to trunk that does not
// go through whatever remote the agent finds). It needs no workspace index, so
// it also works where the index cannot be seen, inside an agent's container. On a
// conflict the rebase is left in progress and the unmerged paths are returned;
// run again after `git rebase --continue` to record the new base. Uncommitted
// changes are refused, not auto-stashed: a stash that conflicts on re-apply is a
// second conflict the agent cannot see in this result. branch "" means main;
// base is what a conflict reports as the current base, "" for the tracking ref.
func SyncDir(ctx context.Context, dir, branch, base string) (SyncResult, error) {
	if branch == "" {
		branch = "main"
	}
	track := "refs/remotes/trunk/" + branch
	if base == "" {
		base, _ = gitx.Run(ctx, dir, "rev-parse", "--verify", "--quiet", track)
	}
	if inRebase(ctx, dir) {
		return conflictOrContinue(ctx, dir, base)
	}
	if out, err := gitx.Run(ctx, dir, "status", "--porcelain", "--untracked-files=no"); err != nil {
		return SyncResult{}, err
	} else if out != "" {
		return SyncResult{}, ErrDirty
	}
	if _, err := gitx.Run(ctx, dir, "fetch", "--quiet", "--no-tags", "trunk"); err != nil {
		return SyncResult{}, err
	}
	tip, err := gitx.Run(ctx, dir, "rev-parse", track)
	if err != nil {
		return SyncResult{}, err
	}
	res := SyncResult{Base: tip}
	switch {
	case isAncestor(ctx, dir, tip, "HEAD"):
		res.Status = UpToDate
	default:
		res.Status = Rebased
		if isAncestor(ctx, dir, "HEAD", tip) {
			res.Status = FastForward
		}
		args := []string{"rebase", "--quiet", tip}
		if done := alreadyLanded(ctx, dir, tip); done != "" {
			// Everything up to the landed candidate is on trunk as one squashed
			// commit. Git cannot see that by patch: replaying the first of several
			// commits onto their squash conflicts with the later ones.
			args = []string{"rebase", "--quiet", "--onto", tip, done}
			if isAncestor(ctx, dir, "HEAD", done) {
				res.Status = FastForward
			}
		}
		if _, err := gitx.Run(ctx, dir, args...); err != nil {
			if inRebase(ctx, dir) {
				return conflictOrContinue(ctx, dir, base)
			}
			return SyncResult{}, err
		}
	}
	return res, nil
}

var commitID = regexp.MustCompile(`^[0-9a-f]{40}([0-9a-f]{24})?$`)

// alreadyLanded finds the newest commit of this branch that trunk took as a squash,
// from the trailer of the landings it has not seen yet. It only saves a conflict,
// so a failure to find out counts as no.
func alreadyLanded(ctx context.Context, dir, tip string) string {
	base, err := gitx.Run(ctx, dir, "merge-base", "HEAD", tip)
	if err != nil {
		return ""
	}
	out, err := gitx.Run(ctx, dir, "log", "--format=%(trailers:key="+queue.CandidateTrailer+",valueonly)", base+".."+tip)
	if err != nil {
		return ""
	}
	for c := range strings.FieldsSeq(out) {
		if commitID.MatchString(c) && isAncestor(ctx, dir, c, "HEAD") {
			return c
		}
	}
	return ""
}

// conflictOrContinue reports the unmerged paths of a rebase that is in
// progress. If there are none, the agent has resolved them but not continued.
func conflictOrContinue(ctx context.Context, dir, base string) (SyncResult, error) {
	out, err := gitx.Run(ctx, dir, "diff", "--name-only", "--diff-filter=U")
	if err != nil {
		return SyncResult{}, err
	}
	if out == "" {
		return SyncResult{}, fmt.Errorf("a rebase is in progress with nothing left to resolve: run `git rebase --continue` (or --abort), then sync again")
	}
	return SyncResult{Status: Conflict, Base: base, Conflicts: strings.Split(out, "\n")}, nil
}

func inRebase(ctx context.Context, dir string) bool {
	for _, d := range []string{"rebase-merge", "rebase-apply"} {
		p, err := gitx.Run(ctx, dir, "rev-parse", "--git-path", d)
		if err != nil {
			continue
		}
		if !filepath.IsAbs(p) {
			p = filepath.Join(dir, p)
		}
		if _, err := os.Stat(p); err == nil {
			return true
		}
	}
	return false
}

// isAncestor: git merge-base --is-ancestor exits 0 or 1; anything else is
// an error, which counts as "no" here and surfaces in the next git call.
func isAncestor(ctx context.Context, dir, a, b string) bool {
	_, err := gitx.Run(ctx, dir, "merge-base", "--is-ancestor", a, b)
	return err == nil
}
