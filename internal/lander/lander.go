// Package lander is the one worker that drives landing jobs: a loop that takes
// the oldest job and runs one function per state. All side effects of the lane
// live here (git, Docker). Every decision is made by the queue from what the
// lander reports, and every result is an event before anything acts on it, so
// a crash at any line leaves a state recover knows how to finish.
package lander

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/gitx"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
	"github.com/rutts29/fleet/internal/verify"
)

// mainRef is the branch fleetd owns inside trunk.git.
const mainRef = "refs/heads/main"

// Verifier is what the lander needs from package verify; tests use a fake.
type Verifier interface {
	Verify(ctx context.Context, q verify.Request) (queue.Verdict, error)
	KillOrphans(ctx context.Context) error
	// PromoteBaseline tells the verifier sha is trunk now, so the full-suite
	// result of the verification that passed it can serve as trunk's baseline.
	PromoteBaseline(sha string) error
}

// HotFile is a file merged by rule instead of leased. Rule is "union" in v0.
type HotFile struct{ Path, Rule string }

// Lander owns the lane's side effects for one .fleet directory.
type Lander struct {
	eng      *engine.Engine
	verifier Verifier
	dir      string
	trunk    gitx.Repo
	hot      []HotFile
	log      *slog.Logger
	retry    time.Duration
	// PauseBeforeCAS, when set, runs after the landing event is in the log and
	// before the ref moves. It exists so a proof can kill -9 exactly there.
	PauseBeforeCAS func(ctx context.Context)
}

// New returns a lander for the .fleet directory dir.
func New(eng *engine.Engine, v Verifier, dir string, hot []HotFile, log *slog.Logger) *Lander {
	return &Lander{eng: eng, verifier: v, dir: dir, trunk: TrunkRepo(dir), hot: hot, log: log, retry: 5 * time.Second}
}

// TrunkRepo is the handle for .fleet/trunk.git.
func TrunkRepo(dir string) gitx.Repo { return gitx.Hermetic(filepath.Join(dir, "trunk.git")) }

// TrunkTip reads the tip of trunk's main.
func TrunkTip(ctx context.Context, trunk gitx.Repo) (string, error) {
	return trunk.Run(ctx, "rev-parse", "--verify", mainRef)
}

// Run recovers, then works the lane until ctx ends. A step that fails for an
// outside reason (disk, a git lock) is retried: nothing it did is on record.
func (l *Lander) Run(ctx context.Context) error {
	if err := l.Recover(ctx); err != nil {
		if ctx.Err() != nil {
			return nil
		}
		return fmt.Errorf("lander recovery: %w", err)
	}
	for {
		var j queue.Job
		err := l.eng.Await(ctx, "queue", func(s *engine.State, _ time.Time) (ok bool) {
			j, ok = s.Queue.Next()
			return ok
		})
		if err != nil {
			return nil // ctx ended: every job is exactly where the log says, for recover to pick up
		}
		if err := l.step(ctx, j); err != nil {
			if ctx.Err() != nil {
				return nil
			}
			if errors.Is(err, engine.ErrBroken) {
				return err
			}
			l.log.Error("landing step failed; will retry", "job", j.ID, "state", j.State, "err", err)
			select {
			case <-time.After(l.retry):
			case <-ctx.Done():
				return nil
			}
		}
	}
}

// Recover makes the log and the world agree before the lane runs (review
// A10, A16, A17). It runs before anything else can act, so what it sees of
// trunk is what the crash left.
func (l *Lander) Recover(ctx context.Context) error {
	// info/attributes outranks anything in a tree: a candidate's own
	// .gitattributes must not hide files from the verifier with export-ignore,
	// or the tree verified would not be the tree that lands.
	// `*.py !diff` keeps the digest's hunk context on git's default rule (see PythonSymbols).
	attrs := "* -export-ignore -export-subst\n*.py !diff\n"
	info := filepath.Join(l.dir, "trunk.git", "info")
	if err := os.MkdirAll(info, 0o755); err != nil {
		return err
	}
	if err := os.WriteFile(filepath.Join(info, "attributes"), []byte(attrs), 0o644); err != nil {
		return err
	}
	if err := l.verifier.KillOrphans(ctx); err != nil {
		// No Docker at all is not fatal until a job needs it, and then the
		// job says so as verifier_error.
		l.log.Warn("could not check for orphan verifier containers", "err", err)
	}
	var j queue.Job
	var ok bool
	l.eng.View(func(s *engine.State, _ time.Time, _ int64) { j, ok = s.Queue.Head() })
	if ok {
		var err error
		switch j.State {
		case queue.Landing: // read trunk: the ref is the only record of whether the CAS ran
			err = l.recoverLanding(ctx, j)
		case queue.Verifying: // the old attempt's result can no longer be accepted
			err = l.do(ctx, queue.StartVerify{Job: j.ID})
		case queue.Checked, queue.Rebased:
			err = l.do(ctx, queue.Restart{Job: j.ID})
		case queue.Submitted, queue.NeedsHuman, queue.Landed, queue.Rejected:
		}
		if err != nil {
			return fmt.Errorf("recover %s: %w", j.ID, err)
		}
	}
	// After landing is settled, or a crash between the ref and landed would
	// read as an external move.
	return l.observeTrunk(ctx)
}

func (l *Lander) recoverLanding(ctx context.Context, j queue.Job) error {
	tip, err := TrunkTip(ctx, l.trunk)
	if err != nil {
		return err
	}
	switch tip {
	case j.New:
		return l.finish(ctx, j)
	case j.Old:
		return l.land(ctx, j)
	}
	// Someone pushed on top after the CAS: the job's commit is in trunk's history, so
	// it landed (review B2). Record it; the observe that follows Recover puts the push
	// on record and pauses the lane.
	if _, err := l.trunk.Run(ctx, "merge-base", "--is-ancestor", j.New, tip); err == nil {
		return l.finish(ctx, j)
	}
	msg := fmt.Sprintf("trunk is at %s, neither %s nor %s", tip, j.Old, j.New)
	return l.do(ctx, queue.Reject{Job: j.ID, Rejection: queue.Rejection{Reason: queue.TrunkMovedExternally, Message: msg}})
}

func (l *Lander) step(ctx context.Context, j queue.Job) error {
	switch j.State {
	case queue.Submitted:
		return l.check(ctx, j)
	case queue.Checked:
		return l.rebase(ctx, j, false)
	case queue.Rebased:
		return l.do(ctx, queue.StartVerify{Job: j.ID})
	case queue.Verifying:
		return l.verify(ctx, j)
	case queue.Landing:
		return l.land(ctx, j)
	case queue.NeedsHuman, queue.Landed, queue.Rejected:
	}
	return fmt.Errorf("job %s in state %s is not the lander's to work", j.ID, j.State)
}

// observeTrunk reports the tip, so the queue pauses if the log does not explain it (A17).
func (l *Lander) observeTrunk(ctx context.Context) error {
	tip, err := TrunkTip(ctx, l.trunk)
	if err != nil {
		return err
	}
	return l.do(ctx, queue.ObserveTrunk{Tip: tip})
}

// check brings the candidate into trunk.git and reports what it touches.
func (l *Lander) check(ctx context.Context, j queue.Job) error {
	if err := l.observeTrunk(ctx); err != nil { // before each job
		return err
	}
	var moved bool
	l.eng.View(func(s *engine.State, _ time.Time, _ int64) { moved = s.Queue.TrunkMoved != nil })
	if moved {
		return nil
	}
	reject := func(r queue.RejectReason, msg string) error {
		return l.do(ctx, queue.Reject{Job: j.ID, Rejection: queue.Rejection{Reason: r, Message: msg}})
	}
	ref := "refs/fleet/cand/" + j.ID
	// A recovered job may be redoing this after its agent and workspace are gone; the ref is enough.
	if got, err := l.trunk.Run(ctx, "rev-parse", "--verify", "--quiet", ref); err != nil || got != j.Candidate {
		if _, err := l.trunk.Run(ctx, "-c", "transfer.fsckObjects=true", "fetch", "--quiet", "--no-tags", "--no-recurse-submodules",
			"--upload-pack", "git -c uploadpack.allowAnySHA1InWant=true upload-pack", j.Workspace, j.Candidate+":"+ref); err != nil {
			if ctx.Err() != nil {
				return ctx.Err()
			}
			return reject(queue.BadCandidate, fmt.Sprintf("cannot fetch %s from %s: %v", j.Candidate, j.Workspace, err))
		}
	}
	tip, err := TrunkTip(ctx, l.trunk)
	if err != nil {
		return err
	}
	base, err := l.trunk.Run(ctx, "merge-base", tip, j.Candidate)
	if err != nil {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		return reject(queue.BadCandidate, "no common history with trunk")
	}
	merges, err := l.trunk.Run(ctx, "rev-list", "--min-parents=2", base+".."+j.Candidate)
	if err != nil {
		return err
	}
	if merges != "" {
		return reject(queue.MergeCommit, "merge commits cannot land; rebase onto trunk: "+strings.ReplaceAll(merges, "\n", " "))
	}
	changes, err := l.trunk.Changes(ctx, base, j.Candidate)
	if err != nil {
		return err
	}
	if len(changes) == 0 {
		return reject(queue.EmptyDiff, fmt.Sprintf("no changes between %s and %s", base, j.Candidate))
	}
	var paths []string
	for _, c := range changes {
		if c.OldPath != "" { // a rename touches both sides
			paths = append(paths, c.OldPath)
		}
		paths = append(paths, c.Path)
	}
	return l.do(ctx, queue.CheckDone{Job: j.ID, MergeBase: base, Paths: paths})
}

// rebase builds the one commit a job lands: the candidate's whole change, merged
// onto the trunk tip. A candidate's own history stays in its workspace. Trunk gets
// only what is verified, so an agent that fixed and recommitted leaves no untested
// commit behind. It happens in a scratch repo made fresh each time (never the
// human's checkout, never the agent's workspace) that shares trunk's objects and
// supplies the merge rules for hot files through info/attributes, which outranks
// anything in the tree. Nothing a candidate carries can pick its own merge rule.
func (l *Lander) rebase(ctx context.Context, j queue.Job, moved bool) error {
	tip, err := TrunkTip(ctx, l.trunk)
	if err != nil {
		return err
	}
	var logged string
	l.eng.View(func(s *engine.State, _ time.Time, _ int64) { logged = s.Queue.Trunk })
	if tip != logged && !moved { // pushed since check observed it (review B1): on record, and the lane pauses
		return l.movedUnder(ctx, j)
	}
	scratch, err := l.freshScratch(ctx)
	if err != nil {
		return err
	}
	commits, err := l.trunk.Run(ctx, "rev-list", "--reverse", j.MergeBase+".."+j.Candidate)
	if err != nil {
		return err
	}
	list := strings.Fields(commits)
	// A commit git cannot merge would fail the same way forever and block the
	// lane, so it ends the job instead of going round the retry loop.
	unusable := func(err error) error {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		msg := fmt.Sprintf("cannot apply candidate %s: %v", j.Candidate, err)
		return l.do(ctx, queue.Reject{Job: j.ID, Rejection: queue.Rejection{Reason: queue.BadCandidate, Message: msg}})
	}
	if len(list) == 0 {
		return l.do(ctx, queue.Reject{Job: j.ID, Rejection: queue.Rejection{Reason: queue.EmptyDiff, Message: "every change is already on trunk"}})
	}
	tree, conflicts, err := scratch.MergeTree(ctx, j.MergeBase, tip, j.Candidate)
	if err != nil {
		return unusable(err)
	}
	if len(conflicts) > 0 {
		msg := fmt.Sprintf("candidate %s does not apply on trunk %s; fetch trunk, rebase and resubmit", j.Candidate, tip)
		return l.do(ctx, queue.Reject{Job: j.ID, Rejection: queue.Rejection{Reason: queue.RebaseConflict, Message: msg, Paths: conflicts}})
	}
	tipTree, err := scratch.Run(ctx, "rev-parse", tip+"^{tree}")
	if err != nil {
		return err
	}
	if tree == tipTree { // already on trunk, as git rebase would drop it
		return l.do(ctx, queue.Reject{Job: j.ID, Rejection: queue.Rejection{Reason: queue.EmptyDiff, Message: "every change is already on trunk"}})
	}
	landed, err := scratch.Changes(ctx, tip, tree) // what lands: the queue fences these, not only the candidate's diff
	if err != nil {
		return err
	}
	var paths []string
	for _, c := range landed {
		if c.OldPath != "" {
			paths = append(paths, c.OldPath)
		}
		paths = append(paths, c.Path)
	}
	var goal string
	l.eng.View(func(s *engine.State, _ time.Time, _ int64) { goal = s.Lease.Leases[j.LeaseID].Goal })
	cur, err := squashCommit(ctx, scratch, j, list[0], tip, tree, goal)
	if err != nil {
		return unusable(err)
	}
	// The verified commit must exist in trunk.git before the CAS can point at it.
	ref := "refs/fleet/rebased/" + j.ID
	if _, err := scratch.Run(ctx, "update-ref", ref, cur); err != nil {
		return err
	}
	if _, err := l.trunk.Run(ctx, "fetch", "--quiet", "--no-tags", "--force", scratch.Dir, ref+":"+ref); err != nil {
		return err
	}
	return l.do(ctx, queue.RebaseDone{Job: j.ID, Base: tip, Rebased: cur, Commits: len(list), Moved: moved, Paths: paths})
}

// freshScratch makes an empty bare repo that borrows trunk's objects.
func (l *Lander) freshScratch(ctx context.Context) (gitx.Repo, error) {
	dir := filepath.Join(l.dir, "scratch", "rebase.git")
	if err := os.RemoveAll(dir); err != nil {
		return gitx.Repo{}, err
	}
	if err := os.MkdirAll(filepath.Join(dir, "objects", "info"), 0o755); err != nil {
		return gitx.Repo{}, err
	}
	if err := os.MkdirAll(filepath.Join(dir, "info"), 0o755); err != nil {
		return gitx.Repo{}, err
	}
	repo := gitx.Hermetic(dir)
	if _, err := repo.Run(ctx, "init", "--quiet", "--bare", "--template=", "--initial-branch=scratch", dir); err != nil {
		return gitx.Repo{}, err
	}
	alternates := filepath.Join(l.dir, "trunk.git", "objects") + "\n"
	if err := os.WriteFile(filepath.Join(dir, "objects", "info", "alternates"), []byte(alternates), 0o644); err != nil {
		return gitx.Repo{}, err
	}
	var attrs strings.Builder
	for _, h := range l.hot { // anchored: hot files are root-relative, as the lease policy reads them (review B8)
		fmt.Fprintf(&attrs, "/%s merge=%s\n", strings.TrimPrefix(h.Path, "/"), h.Rule)
	}
	return repo, os.WriteFile(filepath.Join(dir, "info", "attributes"), []byte(attrs.String()), 0o644)
}

// squashCommit writes the landing commit on top of parent. The author is the
// candidate's first author, and fleetd is the committer: it made this commit, the
// agent made the change. The message is the candidate's messages joined, oldest
// first, so its first subject is the subject, and then fleet's trailers.
func squashCommit(ctx context.Context, repo gitx.Repo, j queue.Job, first, parent, tree, goal string) (string, error) {
	meta, err := repo.Run(ctx, "show", "-s", "--format=%an%x00%ae%x00%aI", first)
	if err != nil {
		return "", err
	}
	f := strings.SplitN(meta, "\x00", 3)
	if len(f) != 3 {
		return "", fmt.Errorf("commit %s: unexpected metadata %q", first, meta)
	}
	msgs, err := repo.Run(ctx, "log", "--reverse", "--format=%B%x00", j.MergeBase+".."+j.Candidate)
	if err != nil {
		return "", err
	}
	return repo.With("GIT_AUTHOR_NAME="+f[0], "GIT_AUTHOR_EMAIL="+f[1], "GIT_AUTHOR_DATE="+f[2],
		"GIT_COMMITTER_NAME=fleetd", "GIT_COMMITTER_EMAIL=fleetd@fleet.invalid").CommitTree(ctx, tree, parent, landingMessage(j, msgs, goal))
}

// landingMessage joins NUL-separated commit messages and appends the trailers.
// They are the last paragraph, which is the only place git reads trailers from,
// so a line an agent wrote in its message cannot pass for one.
func landingMessage(j queue.Job, msgs, goal string) string {
	var parts []string
	for m := range strings.SplitSeq(msgs, "\x00") {
		if m = strings.TrimSpace(m); m != "" {
			parts = append(parts, m)
		}
	}
	if len(parts) == 0 {
		parts = []string{"Landing " + j.ID}
	}
	trailers := fmt.Sprintf("Fleet-Job: %s\nFleet-Lease: %s\n%s: %s\n", j.ID, j.LeaseID, queue.CandidateTrailer, j.Candidate)
	if g := queue.GoalLine(goal); g != "" {
		trailers += "Fleet-Goal: " + g + "\n"
	}
	return strings.Join(parts, "\n\n") + "\n\n" + trailers
}

// verify runs the job's current attempt on the exact rebased commit.
func (l *Lander) verify(ctx context.Context, j queue.Job) error {
	tip, err := TrunkTip(ctx, l.trunk)
	if err != nil {
		return err
	}
	if tip != j.Base { // verifying this commit can no longer land it
		return l.movedUnder(ctx, j)
	}
	var checks []lease.Check
	l.eng.View(func(s *engine.State, _ time.Time, _ int64) { checks = s.Lease.Leases[j.LeaseID].Checks })
	v, err := l.verifier.Verify(ctx, verify.Request{Job: j.ID, Attempt: j.Attempt, Trunk: j.Base, Candidate: j.Rebased, Checks: checks})
	if ctx.Err() != nil {
		return ctx.Err() // the daemon is stopping: this attempt is void and recovery starts the next
	}
	if err != nil {
		v = queue.Verdict{Verdict: queue.VerdictError, Summary: err.Error()}
	}
	return l.do(ctx, queue.VerifyDone{Job: j.ID, Attempt: j.Attempt, Verdict: v})
}

// land moves trunk with a compare-and-swap. The landing event is already in
// the log, so a crash on either side of the ref update is decided by reading
// the ref (review A10).
func (l *Lander) land(ctx context.Context, j queue.Job) error {
	if l.PauseBeforeCAS != nil {
		l.PauseBeforeCAS(ctx)
		if ctx.Err() != nil {
			return ctx.Err()
		}
	}
	_, casErr := l.trunk.Run(ctx, "update-ref", mainRef, j.New, j.Old)
	if casErr == nil {
		return l.finish(ctx, j)
	}
	tip, err := TrunkTip(ctx, l.trunk)
	if err != nil {
		return errors.Join(casErr, err)
	}
	switch tip {
	case j.New:
		return l.finish(ctx, j)
	case j.Old: // the CAS failed for another reason (a lock, the disk): try again
		return casErr
	}
	l.log.Warn("trunk moved under a verified job", "job", j.ID, "expected", j.Old, "found", tip)
	return l.movedUnder(ctx, j)
}

// movedUnder handles a trunk tip that changed under a job past check. The lane
// is serial, so only a push from outside fleetd can do that: put it on record
// first, which pauses the lane until a human accepts the move (A17), then
// redo the job's commit on the new tip so it is ready to verify once they do.
func (l *Lander) movedUnder(ctx context.Context, j queue.Job) error {
	if err := l.observeTrunk(ctx); err != nil {
		return err
	}
	return l.rebase(ctx, j, true)
}

// finish appends landed with the digest built from the landed diff. Nothing
// here comes from agent text except the goal, which the queue marks as such.
func (l *Lander) finish(ctx context.Context, j queue.Job) error {
	// Before landed: the next job starts verifying once landed is in the log, and
	// should find its baseline. A failure costs that job one extra suite run, no more.
	if err := l.verifier.PromoteBaseline(j.New); err != nil {
		l.log.Warn("could not keep the landed commit's results as trunk's baseline", "job", j.ID, "err", err)
	}
	changes, err := l.trunk.Changes(ctx, j.Old, j.New)
	if err != nil {
		return err
	}
	syms, err := l.trunk.PythonSymbols(ctx, j.Old, j.New)
	if err != nil {
		return err
	}
	return l.do(ctx, queue.LandDone{Job: j.ID, Files: fileChanges(changes, syms)})
}

func fileChanges(changes []gitx.Change, syms map[string][]string) []queue.FileChange {
	out := make([]queue.FileChange, 0, len(changes))
	for _, c := range changes {
		fc := queue.FileChange{Path: c.Path, Symbols: syms[c.Path]}
		switch c.Status {
		case "A", "C":
			fc.Status = "add"
		case "D":
			fc.Status = "delete"
		case "R":
			fc.Status, fc.OldPath = "rename", c.OldPath
		default:
			fc.Status = "modify"
		}
		out = append(out, fc)
	}
	return out
}

func (l *Lander) do(ctx context.Context, cmd queue.Command) error {
	_, err := l.eng.Do(ctx, engine.NewKey(), cmd, 0)
	return err
}
