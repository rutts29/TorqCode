package verify

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"time"
)

// HasBaseline says whether trunk commit sha has a stored baseline.
func (r *Runner) HasBaseline(sha string) bool {
	_, err := os.Stat(filepath.Join(r.baselineDir(), sha+".json"))
	return err == nil
}

// WarmBaseline computes the baseline of trunk commit sha ahead of need, so the first
// verification on sha finds it stored, or joins this run, instead of running trunk's
// suite inside its own check (the lander starts it when the lane is idle). It is the
// same computation ensureBaseline makes (computeBaseline), in a test slot taken like a
// verification's, recorded in verify/slots.jsonl as job warm-<sha> with baseline "computed: warm".
//
// Nothing runs twice for one commit: once it holds a slot it claims sha, and if sha is
// stored by then, or a verification is computing it, it returns at once. keep is asked
// just before the result is stored; false (sha is no longer trunk) drops it. An error
// leaves nothing behind: the first verification computes the baseline as it always has.
func (r *Runner) WarmBaseline(ctx context.Context, sha string, keep func() bool) error {
	r = r.started()
	if r.HasBaseline(sha) {
		return nil
	}
	r.runs.mu.Lock()
	r.runs.tries++
	q := Request{Job: "warm-" + sha[:min(len(sha), 12)], Attempt: r.runs.tries, Trunk: sha}
	r.runs.mu.Unlock()
	work := filepath.Join(r.dir, "tmp", fmt.Sprintf("%s-%d", q.Job, q.Attempt))
	if err := os.RemoveAll(work); err != nil {
		return err
	}
	defer func() {
		if err := os.RemoveAll(work); err != nil {
			r.log.Warn("remove attempt dir", "err", err)
		}
	}()
	trunkTree := filepath.Join(work, "trunk")
	if err := r.export(ctx, sha, trunkTree, work); err != nil {
		return err
	}
	deps, err := r.ensureDeps(ctx, trunkTree)
	if err != nil {
		return err
	}
	run := slotRun{Job: q.Job, Attempt: q.Attempt, Trunk: sha, RequestedAt: unixSeconds(time.Now())}
	release, err := r.takeSlot(ctx)
	if err != nil {
		return err
	}
	defer release()
	// Claimed only with a slot held: a verification waiting for this run never holds
	// the slot this run needs.
	stored, running, mine := r.runs.claim(filepath.Join(r.baselineDir(), sha+".json"), sha)
	if !mine {
		r.log.Info("trunk's baseline needs no background run", "trunk", sha, "stored", stored != nil)
		return nil
	}
	run.StartedAt = unixSeconds(time.Now())
	_, err = r.computeBaseline(ctx, q, trunkTree, deps, work, &run, keep)
	run.Baseline += ": warm"
	switch {
	case err == nil:
		run.Verdict = "pass"
	case errors.Is(err, errNotTrunk):
		run.Verdict = "dropped"
	case ctx.Err() != nil:
		run.Verdict = "cancelled"
	default:
		run.Verdict = "error"
	}
	// On record before a verification waiting for it starts, and inside the slot's hold
	// (the release is deferred above), as in Verify.
	run.EndedAt = unixSeconds(time.Now())
	r.recordSlot(run)
	r.runs.end(sha, running)
	return err
}
