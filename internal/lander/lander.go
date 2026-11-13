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
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/gitx"
	"github.com/rutts29/fleet/internal/queue"
	"github.com/rutts29/fleet/internal/verify"
	"github.com/rutts29/fleet/internal/workspace"
)

// mainRef is the branch fleetd owns inside trunk.git.
const mainRef = "refs/heads/main"

// Verifier is what the lander needs from package verify; tests use a fake.
type Verifier interface {
	Verify(ctx context.Context, q verify.Request) (queue.Verdict, error)
	KillOrphans(ctx context.Context) error
	// PromoteBaseline tells the verifier sha is trunk now, so the full-suite
	// result of the verification that passed it can serve as trunk's baseline.
	PromoteBaseline(ctx context.Context, sha string) error
}

// Warmer computes trunk's baseline ahead of need (verify.Runner; the scale run's stub
// has none). See warmLoop.
type Warmer interface {
	HasBaseline(sha string) bool
	WarmBaseline(ctx context.Context, sha string, keep func() bool) error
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
	// verifyWidth is how many verifications run at once (config verify_width, SetWidth): the
	// head's, and up to width-1 jobs behind it, each verified on the commit of the job
	// ahead (docs/design/0.1.0-batched-verification.md). 0 or 1 is the serial lane.
	verifyWidth atomic.Int64
	kick        chan struct{} // wakes Run to look at the lane again
	// warm is config warm_baseline (SetWarm): compute trunk's baseline while the lane is idle.
	warm     atomic.Bool
	warmKick chan struct{}
}

// SetWarm turns the ahead-of-need baseline on or off (config warm_baseline, live). Off
// starts no new background run; one already running finishes, since a verification
// may be waiting for it.
func (l *Lander) SetWarm(on bool) {
	l.warm.Store(on)
	select {
	case l.warmKick <- struct{}{}:
	default:
	}
}

func (l *Lander) width() int { return max(int(l.verifyWidth.Load()), 1) }

// SetWidth changes the width live (config reload). Narrower cancels the verifications
// of jobs now outside the window, so their slots free and the head never waits for a
// job behind it (review adversarial-0.1.0 L4); each runs again as a new attempt once it is
// inside the window. Wider lets the next job in the window start now.
func (l *Lander) SetWidth(n int) {
	l.verifyWidth.Store(int64(n))
	select {
	case l.kick <- struct{}{}:
	default:
	}
}

// New returns a lander for the .fleet directory dir.
func New(eng *engine.Engine, v Verifier, dir string, hot []HotFile, log *slog.Logger) *Lander {
	l := &Lander{eng: eng, verifier: v, dir: dir, trunk: TrunkRepo(dir), hot: hot, log: log, retry: 5 * time.Second,
		kick: make(chan struct{}, 1), warmKick: make(chan struct{}, 1)}
	l.warm.Store(true)
	return l
}

// TrunkRepo is the handle for .fleet/trunk.git.
func TrunkRepo(dir string) gitx.Repo { return gitx.Hermetic(filepath.Join(dir, "trunk.git")) }

// TrunkTip reads the tip of trunk's main.
func TrunkTip(ctx context.Context, trunk gitx.Repo) (string, error) {
	return trunk.Run(ctx, "rev-parse", "--verify", mainRef)
}

// Run recovers, then works the lane until ctx ends. Git steps run here, one at a
// time, oldest job first; each verification runs in its own goroutine, at most
// Width at once, and ends in an event like any other step. A step that fails for an
// outside reason (disk, a git lock) is retried: nothing it did is on record.
func (l *Lander) Run(ctx context.Context) error {
	if err := l.Recover(ctx); err != nil {
		if ctx.Err() != nil {
			return nil
		}
		return fmt.Errorf("lander recovery: %w", err)
	}
	type attempt struct {
		n      int
		cancel context.CancelFunc
	}
	type ended struct {
		job string
		n   int
		err error
	}
	// voided: an attempt given up with no verdict, which never gets one. The job runs
	// again as a new attempt once it may: a speculative attempt that ended in an
	// error, only as the head (the error may be the commit ahead's, review adversarial-0.1.0
	// L3); one cut by a narrower width, once inside the window again (L4). Keyed by the
	// attempt, so an invalidation or any new attempt voids the note.
	type voided struct {
		n         int
		untilHead bool
	}
	running := map[string]attempt{} // job -> its verification in flight
	deferred := map[string]string{} // job -> the commit ahead its speculative rebase could not use
	void := map[string]voided{}
	finished := make(chan ended, l.width())
	kick := l.kick
	var wg sync.WaitGroup
	defer wg.Wait()
	done := make(chan struct{}) // closed before the Wait: a widened lane can outgrow finished
	defer close(done)
	if w, ok := l.verifier.(Warmer); ok { // after Recover: it removed what a crashed run left
		wctx, stopWarm := context.WithCancel(ctx)
		defer stopWarm() // before the Wait, also when the lane stops on an error
		wg.Add(1)
		go func() {
			defer wg.Done()
			l.warmLoop(wctx, w)
		}()
	}
	for {
		for drained := false; !drained; {
			select {
			case e := <-finished:
				delete(running, e.job)
				if errors.Is(e.err, engine.ErrBroken) {
					return e.err
				}
				if errors.Is(e.err, errHeld) {
					void[e.job] = voided{e.n, true}
				}
				if e.err != nil && ctx.Err() == nil && !errors.Is(e.err, context.Canceled) { // canceled: invalidated, or narrowed
					l.log.Error("verification step failed; will retry", "job", e.job, "err", e.err)
					l.noteFailing(ctx, e.job, queue.Verifying, e.err)
				} else if e.err == nil {
					l.noteRecovered(ctx, e.job, queue.Verifying)
				}
			default:
				drained = true
			}
		}
		var work []queue.Job
		var heads map[string]string // job -> the commit it builds on: the job ahead's, or "" at the head
		var unheld []string         // held jobs whose hold ended without a new attempt from Run (invalidated)
		waitCtx, stop := context.WithCancel(ctx)
		go func() {
			select {
			case <-kick:
				stop()
			case <-waitCtx.Done():
			}
		}()
		err := l.eng.Await(waitCtx, "queue", func(s *engine.State, _ time.Time) bool {
			work, heads = nil, map[string]string{}
			for id, a := range running {
				switch j := s.Queue.Jobs[id]; {
				case j.State != queue.Verifying || j.Attempt != a.n: // invalidated, rebased or ended under it: stop the container
					a.cancel()
				case slices.Index(s.Queue.Lane, id) >= l.width(): // narrowed: outside the window now (L4)
					a.cancel()
					void[id] = voided{a.n, false}
				}
			}
			for id, v := range void { // notes on attempts that are over, and on jobs that left the lane
				if j := s.Queue.Jobs[id]; j.State != queue.Verifying || j.Attempt != v.n {
					delete(void, id)
					if v.untilHead && !j.State.Terminal() { // invalidated while held: the hold is over
						unheld = append(unheld, id)
					}
				}
			}
			for id := range deferred {
				if s.Queue.Jobs[id].State.Terminal() {
					delete(deferred, id)
				}
			}
			for _, j := range s.Queue.Ready(l.width()) {
				if pos := slices.Index(s.Queue.Lane, j.ID); pos > 0 {
					heads[j.ID] = s.Queue.Jobs[s.Queue.Lane[pos-1]].Rebased
				}
				_, busy := running[j.ID]
				behind := heads[j.ID] != ""
				switch {
				case j.State == queue.Verifying && busy:
				case j.State == queue.Verifying && behind && void[j.ID].untilHead: // held until it is the head (L3)
				case j.State == queue.Verifying && behind && len(running) >= l.width(): // a slot frees with a kick; the head never waits (L4)
				case j.State == queue.Checked && behind && deferred[j.ID] == heads[j.ID]:
				default:
					work = append(work, j)
				}
			}
			return len(work) > 0
		})
		stop()
		for _, id := range unheld { // its failing-step record goes; a failure from here on is a new one
			l.noteRecovered(ctx, id, queue.Verifying)
		}
		if err != nil {
			if ctx.Err() != nil {
				return nil // ctx ended: every job is exactly where the log says, for recover to pick up
			}
			continue // a verification ended: look again
		}
		for _, j := range work {
			var err error
			if j.State == queue.Verifying {
				if heads[j.ID] != "" && len(running) >= l.width() {
					continue
				}
				moved, renewed := false, false
				if v, ok := void[j.ID]; ok && v.n == j.Attempt { // a new attempt replaces the one given up
					if v.untilHead { // the hold is over: closing its record lets a failure at the head go on record
						l.noteRecovered(ctx, j.ID, queue.Verifying)
					}
					if renewed, err = true, l.do(ctx, queue.StartVerify{Job: j.ID, Width: l.width()}); err == nil {
						delete(void, j.ID)
					}
				} else if heads[j.ID] == "" { // the head: trunk may have moved under it
					moved, err = l.headMoved(ctx, j)
				}
				if err == nil && !moved && !renewed {
					actx, cancel := context.WithCancel(ctx)
					running[j.ID] = attempt{j.Attempt, cancel}
					wg.Add(1)
					go func() {
						defer wg.Done()
						defer cancel()
						select {
						case finished <- ended{j.ID, j.Attempt, l.attempt(actx, j, heads[j.ID] != "")}:
						case <-done:
						}
						select {
						case kick <- struct{}{}:
						default:
						}
					}()
					continue
				}
			} else {
				err = l.step(ctx, j)
			}
			switch {
			case err == nil:
				if j.State != queue.Verifying { // a verification's outcome is reported when it ends
					l.noteRecovered(ctx, j.ID, j.State)
				}
			case ctx.Err() != nil:
				return nil
			case errors.Is(err, engine.ErrBroken):
				return err
			case errors.Is(err, queue.ErrNotYet):
				deferred[j.ID] = heads[j.ID] // tried on this commit ahead; again once it lands or changes
			default:
				l.log.Error("landing step failed; will retry", "job", j.ID, "state", j.State, "err", err)
				l.noteFailing(ctx, j.ID, j.State, err)
				select {
				case <-time.After(l.retry):
				case <-ctx.Done():
					return nil
				}
			}
			break // the state moved: look again before the next step
		}
	}
}

// warmLoop computes trunk's baseline ahead of need. The first check on a trunk commit
// with no stored baseline would otherwise run trunk's whole suite before its own (on
// pydantic-ai-long 200 of the first check's 493 s), while the lane sat idle as agents
// worked towards their first submission. So whenever the lane is idle (no job verifying
// or landing; not paused, no unaccepted move) and the log's trunk has no stored baseline
// (after init, after an accepted move, after a landing that left none), the baseline
// runs now, in a test slot like any verification's. A submission that arrives meanwhile
// waits for it, as it would have waited for its own, and joins it (verify.Runner); a
// failed run is tried again only on demand, by the first check, as without it; a run
// whose commit stops being trunk is cancelled and its result dropped. Nothing of it is
// in the event log, as no baseline computation is: the log replays the same either way.
func (l *Lander) warmLoop(ctx context.Context, w Warmer) {
	done := "" // the last trunk dealt with: stored, or its background run over either way
	for {
		var sha string
		kctx, stop := context.WithCancel(ctx)
		go func() {
			select {
			case <-l.warmKick:
				stop()
			case <-kctx.Done():
			}
		}()
		err := l.eng.Await(kctx, "queue", func(s *engine.State, _ time.Time) bool {
			sha = idleTrunk(s.Queue)
			return l.warm.Load() && sha != "" && sha != done
		})
		stop()
		if ctx.Err() != nil {
			return
		}
		if err != nil {
			continue // kicked: warm_baseline changed
		}
		done = sha
		if !w.HasBaseline(sha) {
			l.warmOne(ctx, w, sha)
		}
	}
}

// idleTrunk is the log's trunk when the lane is idle, else "".
func idleTrunk(q *queue.State) string {
	if q.Paused || q.TrunkMoved != nil {
		return ""
	}
	for _, id := range q.Lane {
		if st := q.Jobs[id].State; st == queue.Verifying || st == queue.Landing {
			return ""
		}
	}
	return q.Trunk
}

// warmOne runs one background baseline of sha, cancelled if sha stops being the log's trunk.
func (l *Lander) warmOne(ctx context.Context, w Warmer, sha string) {
	rctx, cancel := context.WithCancel(ctx)
	defer cancel()
	go func() {
		if l.eng.Await(rctx, "queue", func(s *engine.State, _ time.Time) bool {
			return s.Queue.Trunk != sha || s.Queue.TrunkMoved != nil
		}) == nil {
			cancel()
		}
	}()
	// Asked just before the store: still the log's trunk, and still trunk.git's tip (a
	// push since the lane last looked is not on record yet).
	keep := func() bool {
		var ok bool
		l.eng.View(func(s *engine.State, _ time.Time, _ int64) { ok = s.Queue.Trunk == sha && s.Queue.TrunkMoved == nil })
		tip, err := TrunkTip(ctx, l.trunk)
		return ok && err == nil && tip == sha
	}
	start := time.Now()
	l.log.Info("computing trunk's baseline while the lane is idle", "trunk", sha)
	err := w.WarmBaseline(rctx, sha, keep)
	switch {
	case ctx.Err() != nil:
	case err != nil && rctx.Err() != nil:
		l.log.Info("trunk moved on: the background baseline of the old trunk is cancelled (if it had run, nothing was stored)", "trunk", sha)
	case err != nil:
		l.log.Warn("background baseline failed: the first check on this trunk computes it", "trunk", sha, "err", err)
	default:
		l.log.Info("trunk's baseline is ready", "trunk", sha, "seconds", time.Since(start).Round(time.Second).Seconds())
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
		// No Docker at all is not fatal until a job needs it. Then the dependency
		// build fails at the head, which the lane retries with the failure on record
		// (attempt), or the container does, which rejects the job as verifier_error.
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
		case queue.Checked, queue.Rebased: // a restart invalidates whatever was built behind it
			err = l.do(ctx, queue.Restart{Job: j.ID})
		case queue.Submitted, queue.NeedsHuman, queue.Landed, queue.Rejected:
		}
		if err != nil {
			return fmt.Errorf("recover %s: %w", j.ID, err)
		}
	}
	// A speculative verification in flight at the crash is lost: it runs again as a
	// new attempt. Behind the head nothing has moved trunk, so nothing else is redone.
	var behind []queue.StartVerify
	l.eng.View(func(s *engine.State, _ time.Time, _ int64) {
		for pos, id := range s.Queue.Lane {
			if pos > 0 && s.Queue.Jobs[id].State == queue.Verifying {
				behind = append(behind, queue.StartVerify{Job: id, Width: pos + 1})
			}
		}
	})
	for _, c := range behind {
		if err := l.do(ctx, c); err != nil {
			return fmt.Errorf("recover %s: %w", c.Job, err)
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
		return l.do(ctx, queue.StartVerify{Job: j.ID, Width: l.width()})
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
	reject := func(r queue.RejectReason, msg string) error { // what check finds holds on any trunk, so behind the head too
		return l.do(ctx, queue.Reject{Job: j.ID, Rejection: queue.Rejection{Reason: r, Message: msg}, Width: l.width()})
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
	renamed := map[string]string{}
	for _, c := range changes {
		if c.OldPath != "" { // a rename touches both sides
			paths = append(paths, c.OldPath)
			renamed[c.Path] = c.OldPath
		}
		paths = append(paths, c.Path)
	}
	// No unresolved conflict reaches trunk: a staged half-resolved file merges cleanly and
	// a test sees it only if it imports it. The rule is workspace.MarkerRule, on the
	// candidate's own change; a rejection, not a park, as it is almost always the agent's.
	ms, err := workspace.FindMarkers(ctx, l.trunk, base, j.Candidate, renamed)
	if err != nil {
		return err
	}
	if len(ms) > 0 {
		var files, where []string
		for i, m := range ms {
			files = append(files, m.Path)
			if i < maxConflictFiles {
				where = append(where, m.String())
			}
		}
		return l.do(ctx, queue.Reject{Job: j.ID, Rejection: queue.Rejection{Reason: queue.ConflictMarkers, Paths: files,
			Message: fmt.Sprintf("unresolved conflict markers at %s (file:first-last line). A conflict block is %s. Edit each so both changes hold, commit, then submit again", strings.Join(where, " "), workspace.MarkerRule)}, Width: l.width()})
	}
	return l.do(ctx, queue.CheckDone{Job: j.ID, MergeBase: base, Paths: paths, Width: l.width()})
}

// rebase builds the one commit a job lands: the candidate's whole change, merged
// onto the trunk tip. A candidate's own history stays in its workspace. Trunk gets
// only what is verified, so an agent that fixed and recommitted leaves no untested
// commit behind. It happens in a scratch repo made fresh each time (never the
// human's checkout, never the agent's workspace) that shares trunk's objects and
// supplies the merge rules for hot files through info/attributes, which outranks
// anything in the tree. Nothing a candidate carries can pick its own merge rule.
//
// Behind the head (speculative) the commit goes onto the rebased commit of the job
// ahead instead, and every outcome that holds only on that commit (a conflict, the
// fence, nothing left to land) is ErrNotYet: decided again once the job is the head.
func (l *Lander) rebase(ctx context.Context, j queue.Job, moved bool) error {
	tip, err := TrunkTip(ctx, l.trunk)
	if err != nil {
		return err
	}
	var logged, ahead string
	l.eng.View(func(s *engine.State, _ time.Time, _ int64) {
		logged = s.Queue.Trunk
		if pos := slices.Index(s.Queue.Lane, j.ID); pos > 0 {
			ahead = s.Queue.Jobs[s.Queue.Lane[pos-1]].Rebased
		}
	})
	switch {
	case ahead != "":
		tip = ahead
	case tip != logged && !moved: // pushed since check observed it (review B1): on record, and the lane pauses
		return l.movedUnder(ctx, j)
	}
	reject := func(r queue.Rejection) error {
		if ahead != "" {
			return fmt.Errorf("%w: on %s: %s %s", queue.ErrNotYet, ahead, r.Reason, r.Message)
		}
		return l.do(ctx, queue.Reject{Job: j.ID, Rejection: r})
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
		return reject(queue.Rejection{Reason: queue.BadCandidate, Message: msg})
	}
	if len(list) == 0 {
		return reject(queue.Rejection{Reason: queue.EmptyDiff, Message: "every change is already on trunk"})
	}
	tree, conflicts, err := scratch.MergeTree(ctx, j.MergeBase, tip, j.Candidate)
	if err != nil {
		return unusable(err)
	}
	if len(conflicts) > 0 {
		msg := fmt.Sprintf("candidate %s does not apply on trunk %s; sync, resolve and resubmit", j.Candidate, tip)
		r := queue.Rejection{Reason: queue.RebaseConflict, Message: msg, Paths: conflicts}
		if ahead == "" { // behind the head it is decided again later, so nobody reads this
			r.Conflicts = l.overlaps(ctx, j.MergeBase, tip, conflicts)
		}
		return reject(r)
	}
	tipTree, err := scratch.Run(ctx, "rev-parse", tip+"^{tree}")
	if err != nil {
		return err
	}
	if tree == tipTree { // already on trunk, as git rebase would drop it
		return reject(queue.Rejection{Reason: queue.EmptyDiff, Message: "every change is already on trunk"})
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
	return l.do(ctx, queue.RebaseDone{Job: j.ID, Base: tip, Rebased: cur, Commits: len(list), Moved: moved, Paths: paths, Width: l.width()})
}

// Bounds on what a conflict rejection names: it is in the log and in the agent's answer.
const (
	maxConflictFiles   = 10
	maxOverlapsPerFile = 3
)

// overlaps finds, for each conflicting file, the newest landings on trunk since the
// candidate's base that touched it: the job, its agent and goal from the trailers fleet
// writes on every landing commit. A commit without them (the seed, a move a human
// accepted) is named by its SHA alone. Advice: a git failure leaves the file with no landing.
func (l *Lander) overlaps(ctx context.Context, base, tip string, files []string) []queue.Overlap {
	var out []queue.Overlap
	for _, f := range files[:min(len(files), maxConflictFiles)] {
		log, err := l.trunk.Run(ctx, "log", fmt.Sprintf("-%d", maxOverlapsPerFile), "--format=%H%x00%(trailers:key=Fleet-Job,valueonly,separator=)", base+".."+tip, "--", f)
		if err != nil || log == "" {
			out = append(out, queue.Overlap{Path: f})
			continue
		}
		for line := range strings.SplitSeq(log, "\n") {
			sha, job, _ := strings.Cut(line, "\x00")
			o := queue.Overlap{Path: f, SHA: sha}
			l.eng.View(func(s *engine.State, _ time.Time, _ int64) {
				if lj, ok := s.Queue.Jobs[strings.TrimSpace(job)]; ok && lj.New == sha { // a trailer counts only on the commit that job landed
					o.Job, o.Agent, o.Goal = lj.ID, lj.Agent, s.Lease.Leases[lj.LeaseID].Goal
				}
			})
			out = append(out, o)
		}
	}
	return out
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
	var speculative bool
	l.eng.View(func(s *engine.State, _ time.Time, _ int64) { speculative = s.Queue.Lane[0] != j.ID })
	if !speculative {
		if moved, err := l.headMoved(ctx, j); err != nil || moved {
			return err
		}
	}
	return l.attempt(ctx, j, speculative)
}

// headMoved checks trunk before the head's verification. If it moved, verifying this
// commit can no longer land it: the move goes on record and the job is rebased.
func (l *Lander) headMoved(ctx context.Context, j queue.Job) (bool, error) {
	tip, err := TrunkTip(ctx, l.trunk)
	if err != nil || tip == j.Base {
		return false, err
	}
	return true, l.movedUnder(ctx, j)
}

// errHeld ends a speculative attempt that gave no verdict: Run starts a new attempt
// once the job is the head.
var errHeld = errors.New("held until it is the head of the lane, then verified again")

// attempt runs one verification and reports it. It touches no git state, so the lane
// runs several at once. A speculative one (behind the head) has the job ahead's
// commit as its trunk, and that job's own full-suite result as its baseline.
//
// Two outcomes are not the candidate's to answer for, and are not reported as a
// verdict. Behind the head, a Go error or a verdict of error may be about the
// commit ahead, which no gate has passed (review adversarial-0.1.0 L3): the attempt
// returns errHeld, which the log records as a failing step, and the job is verified
// again as the head (or invalidated, if the job ahead does not land). At the head, a
// failed dependency build is trunk's: the attempt waits the retry interval and
// returns the error, so the lane retries with the failure on record instead of
// rejecting every job in turn (L6, after a human approved a dependency change).
func (l *Lander) attempt(ctx context.Context, j queue.Job, speculative bool) error {
	q := verify.Request{Job: j.ID, Attempt: j.Attempt, Trunk: j.Base, Candidate: j.Rebased, Speculative: speculative}
	var ahead string
	l.eng.View(func(s *engine.State, _ time.Time, _ int64) {
		q.Checks = s.Lease.Leases[j.LeaseID].Checks
		if pos := slices.Index(s.Queue.Lane, j.ID); speculative && pos > 0 {
			ahead = s.Queue.Lane[pos-1]
		}
	})
	if ahead != "" { // its pass on record: from then on its result is the one trunk gets if it lands
		q.HandOff = func(ctx context.Context) error {
			return l.eng.Await(ctx, "job:"+ahead, func(s *engine.State, _ time.Time) bool {
				st := s.Queue.Jobs[ahead].State
				return st == queue.Landing || st == queue.Landed || st == queue.NeedsHuman
			})
		}
	}
	v, err := l.submodules(ctx, j)
	if err == nil && v.Verdict == "" {
		v, err = l.verifier.Verify(ctx, q)
	}
	if ctx.Err() != nil {
		return ctx.Err() // stopping, invalidated or narrowed: this attempt is void and a later one replaces it
	}
	switch {
	case speculative && (err != nil || v.Verdict == queue.VerdictError):
		if err == nil {
			err = errors.New(v.Summary)
		}
		return fmt.Errorf("%w: the verification on %s, the job ahead's commit that no gate has passed yet, gave no verdict: %w", errHeld, j.Base, err)
	case errors.Is(err, verify.ErrDepsBuild):
		select {
		case <-time.After(l.retry):
		case <-ctx.Done():
			return ctx.Err()
		}
		return fmt.Errorf("trunk %s: no job can be verified until its dependency build works; the lane retries every %s. "+
			"If trunk's dependency files are at fault, a human pushes the repair to trunk.git and runs `fleet queue resume --accept-trunk`; "+
			"otherwise the build's own needs (Docker, network, disk) are: %w", j.Base, l.retry, err)
	case err != nil:
		v = queue.Verdict{Verdict: queue.VerdictError, Summary: err.Error()}
	}
	return l.do(ctx, queue.VerifyDone{Job: j.ID, Attempt: j.Attempt, Verdict: v})
}

// submodules fails a job whose commit changes a submodule pointer or .gitmodules,
// before any verifier runs. The verifier exports trees with git archive, which
// leaves a gitlink as an empty directory, so whatever the pointer brings in would
// land with no gate having seen it (review A, F7). Submodule changes stay a human
// step by design. The code is static: a rerun reads the same diff. An empty
// verdict means there is nothing of the kind.
func (l *Lander) submodules(ctx context.Context, j queue.Job) (queue.Verdict, error) {
	paths, err := l.trunk.Submodules(ctx, j.Base, j.Rebased)
	if err != nil || len(paths) == 0 {
		return queue.Verdict{}, err
	}
	v := queue.Verdict{Verdict: queue.VerdictFail, Codes: []string{"submodule_changed"},
		Summary: "submodule_changed: " + strings.Join(paths, ", ") + ": submodule changes stay a human step by design, " +
			"since no gate sees a submodule's content; land the rest without them"}
	for _, p := range paths { // what the rejection names: the agent acts on these paths
		v.Failing = append(v.Failing, queue.FailingTest{ID: p, Message: "submodule change: a human step by design"})
	}
	return v, nil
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
	if err := l.verifier.PromoteBaseline(ctx, j.New); err != nil {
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

// noteFailing and noteRecovered put a retried step's first failure and its recovery
// in the log. The queue decides whether a call is news (one event per run of failures),
// so calling them on every retry is cheap; the log is a record, so a failure to write
// it is logged and does not stop the lane.
func (l *Lander) noteFailing(ctx context.Context, job string, step queue.JobState, err error) {
	if e := l.do(ctx, queue.StepFailed{Job: job, Step: string(step), Error: err.Error()}); e != nil && ctx.Err() == nil {
		l.log.Error("cannot record the failing step", "job", job, "err", e)
	}
}

func (l *Lander) noteRecovered(ctx context.Context, job string, step queue.JobState) {
	var failing bool
	l.eng.View(func(s *engine.State, _ time.Time, _ int64) {
		f := s.Queue.Jobs[job].Failing
		failing = f != nil && f.Step == string(step)
	})
	if !failing {
		return
	}
	if e := l.do(ctx, queue.StepRecovered{Job: job, Step: string(step)}); e != nil && ctx.Err() == nil {
		l.log.Error("cannot record the recovered step", "job", job, "err", e)
	}
}

func (l *Lander) do(ctx context.Context, cmd queue.Command) error {
	_, err := l.eng.Do(ctx, engine.NewKey(), cmd, 0)
	return err
}
