// Package verify drives the verifier container (verifier/README.md). It turns
// "does this commit pass the gate on this trunk?" into exports of two trees, a
// spec file and one `docker run`, and gives back a verdict. The container gets
// no network, read-only mounts, and nothing of fleetd's: no event log, no trunk
// repo, no credentials. Its stdout is the only thing that comes back.
package verify

import (
	"bytes"
	"cmp"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"log/slog"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/rutts29/fleet/internal/gitx"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
)

// Config is the verifier's share of .fleet/config.json.
type Config struct {
	Tag         string        // image tag: fleet-verifier:<tag>
	CPUs        string        // docker --cpus
	Memory      string        // docker --memory
	Pids        int           // docker --pids-limit
	WorkTmpfs   string        // size of /work, about three copies of the project
	Timeout     time.Duration // one container's whole run
	TestPaths   []string
	VerifierDir string // holds build-deps.sh
	SlotLock    string // a file to flock around the test runs; "" means no lock
	Width       int    // test slots: SlotLock, SlotLock.1, ... SlotLock.<Width-1>; 0 or 1 is one
}

// Request names exactly what to verify.
type Request struct {
	Job       string
	Attempt   int
	Trunk     string // the trunk commit Candidate was rebased onto
	Candidate string // the exact commit that will land
	Checks    []lease.Check
	// Speculative: Trunk is the rebased commit of the job ahead, not yet landed. Its
	// baseline is that job's own full-suite result, which exists once its verification
	// passes: HandOff blocks until that pass is on record. The suite runs meanwhile.
	Speculative bool
	HandOff     func(ctx context.Context) error
}

// Runner verifies commits from a trunk repo in containers, one at a time.
type Runner struct {
	cfg   Config
	dir   string // the .fleet directory: cache/, tmp/, verify/
	trunk gitx.Repo
	log   *slog.Logger
	label string // scopes containers to this .fleet, so two fleets never kill each other's
	deps  *sync.Mutex
	store *sync.Mutex // one baseline read-compare-write at a time: storeBaseline and Accept
	live  *liveCfg    // what a reload changes: each verification copies it once, at its start
	runs  *baselineRuns
}

// baselineRuns is the trunk baselines being computed now, one per commit, so a
// verification that needs one joins the run in progress (WarmBaseline's, or another
// verification's) instead of starting a second.
type baselineRuns struct {
	mu    sync.Mutex
	m     map[string]chan struct{} // trunk SHA -> closed when its run ends, stored or not
	tries int                      // background runs started: each one's attempt number, so names and records are unique
}

// claim returns sha's stored baseline, or the run computing it, or (mine) a new run the
// caller now owns and must end. The file is read under the lock and a run stores before
// it ends, so a caller that finds neither is the only one computing it.
func (b *baselineRuns) claim(path, sha string) (stored []byte, running chan struct{}, mine bool) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if ch, ok := b.m[sha]; ok {
		return nil, ch, false
	}
	if doc, err := os.ReadFile(path); err == nil {
		return doc, nil, false
	}
	ch := make(chan struct{})
	b.m[sha] = ch
	return nil, ch, true
}

func (b *baselineRuns) end(sha string, ch chan struct{}) {
	b.mu.Lock()
	defer b.mu.Unlock()
	delete(b.m, sha)
	close(ch)
}

// await waits for the run computing sha, if there is one.
func (b *baselineRuns) await(ctx context.Context, sha string) error {
	b.mu.Lock()
	ch := b.m[sha]
	b.mu.Unlock()
	if ch == nil {
		return nil
	}
	select {
	case <-ch:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

// liveCfg is the part of Config a running fleetd changes (SetLive).
type liveCfg struct {
	mu      sync.Mutex
	width   int
	timeout time.Duration
}

// New returns a runner for the fleet in dir.
func New(cfg Config, dir string, trunk gitx.Repo, log *slog.Logger) *Runner {
	sum := sha256.Sum256([]byte(dir))
	return &Runner{cfg: cfg, dir: dir, trunk: trunk, log: log, label: hex.EncodeToString(sum[:])[:12], deps: &sync.Mutex{},
		store: &sync.Mutex{}, live: &liveCfg{width: cfg.Width, timeout: cfg.Timeout},
		runs: &baselineRuns{m: map[string]chan struct{}{}}}
}

// SetLive changes the test-slot width and the verification timeout (config reload).
// A verification takes both once, as it starts, so one already running keeps its
// timeout; a narrower width stops new ones from taking the slots beyond it, and a
// wider one opens (creates) the slot files it adds as the next verification starts.
func (r *Runner) SetLive(width int, timeout time.Duration) {
	r.live.mu.Lock()
	defer r.live.mu.Unlock()
	r.live.width, r.live.timeout = width, timeout
}

// started is r with the settings in force now, for one verification to use throughout.
func (r *Runner) started() *Runner {
	r.live.mu.Lock()
	defer r.live.mu.Unlock()
	c := *r
	c.cfg.Width, c.cfg.Timeout = r.live.width, r.live.timeout
	return &c
}

// Label is the value of the fleet.dir container label and part of container names.
func (r *Runner) Label() string { return r.label }

// KillOrphans removes every container this fleet left running, and the
// per-attempt trees they used. A kill -9 of fleetd kills the docker client
// only; the container runs on and must not be mistaken for a live attempt.
func (r *Runner) KillOrphans(ctx context.Context) error {
	out, err := r.docker(ctx, "ps", "-aq", "--filter", "label=fleet.dir="+r.label)
	if err != nil {
		return err
	}
	if ids := strings.Fields(out); len(ids) > 0 {
		r.log.Warn("removing orphan verifier containers", "count", len(ids))
		if _, err := r.docker(ctx, append([]string{"rm", "-f"}, ids...)...); err != nil {
			return err
		}
	}
	partial, err := filepath.Glob(filepath.Join(r.dir, "cache", "deps", "building-*"))
	if err != nil {
		return err
	}
	for _, p := range append(partial, filepath.Join(r.dir, "tmp")) {
		if err := os.RemoveAll(p); err != nil {
			return err
		}
	}
	return nil
}

// Verify runs the gate. A verdict of `error` is a verdict the checker gave; a
// Go error means the run could not happen. Cancelling ctx kills the container.
func (r *Runner) Verify(ctx context.Context, q Request) (queue.Verdict, error) {
	r = r.started()
	work := filepath.Join(r.dir, "tmp", fmt.Sprintf("%s-%d", q.Job, q.Attempt))
	if err := os.RemoveAll(work); err != nil {
		return queue.Verdict{}, err
	}
	// Whatever is pending for this commit belongs to an earlier attempt, whose pass is
	// not on record (or this one would not run), so only the attempt whose pass lands
	// can leave a baseline behind. Other commits' results stay: a job verifying behind
	// this one may be waiting for one (speculative), and the oldest are pruned.
	for _, clear := range []func() error{func() error { return os.Remove(filepath.Join(r.pendingDir(), q.Candidate+".json")) },
		func() error { return prune(r.pendingDir()) }} {
		if err := clear(); err != nil && !errors.Is(err, fs.ErrNotExist) {
			return queue.Verdict{}, err
		}
	}
	defer func() {
		if err := os.RemoveAll(work); err != nil {
			r.log.Warn("remove attempt dir", "err", err)
		}
	}()
	trunkTree, candTree := filepath.Join(work, "trunk"), filepath.Join(work, "cand")
	for _, x := range []struct{ tree, sha string }{{trunkTree, q.Trunk}, {candTree, q.Candidate}} {
		if err := r.export(ctx, x.sha, x.tree, work); err != nil {
			return queue.Verdict{}, err
		}
	}
	deps, err := r.ensureDeps(ctx, trunkTree)
	if err != nil {
		return queue.Verdict{}, err
	}
	// The slot covers the test runs and not the dependency build: that one runs no
	// tests and can take minutes on a cold cache.
	run := slotRun{Job: q.Job, Attempt: q.Attempt, Trunk: q.Trunk, RequestedAt: unixSeconds(time.Now())}
	if !q.Speculative { // trunk's baseline being computed (WarmBaseline): wait for it here, not in a slot it would leave idle
		if err := r.runs.await(ctx, q.Trunk); err != nil {
			return queue.Verdict{}, err
		}
	}
	release, err := r.takeSlot(ctx)
	if err != nil {
		return queue.Verdict{}, err
	}
	defer release()
	run.StartedAt = unixSeconds(time.Now())
	// This defer runs before the release above, so the interval on record is
	// inside the time the slot was held: the overlap audit can trust it.
	defer func() {
		run.EndedAt = unixSeconds(time.Now())
		r.recordSlot(run)
	}()
	mounts := []string{"-v", trunkTree + ":/trunk:ro", "-v", candTree + ":/cand:ro", "-v", deps + ":/deps:ro"}
	var baseline json.RawMessage
	handoff := ""
	if _, err := os.Stat(filepath.Join(r.baselineDir(), q.Trunk+".json")); q.Speculative && err != nil {
		handoff, run.Baseline = filepath.Join(work, "handoff"), "handoff"
		if err := os.MkdirAll(handoff, 0o755); err != nil {
			return queue.Verdict{}, err
		}
		mounts = append(mounts, "-v", handoff+":/handoff:ro")
		hctx, stop := context.WithCancel(ctx)
		defer stop()
		go r.handOff(hctx, q, filepath.Join(handoff, "baseline.json"))
	} else if baseline, err = r.ensureBaseline(ctx, q, trunkTree, deps, work, &run); err != nil {
		return queue.Verdict{}, err
	}
	specPath := filepath.Join(work, "spec.json")
	if err := r.writeSpec(specPath, q.Checks, baseline, handoff != ""); err != nil {
		return queue.Verdict{}, err
	}
	raw, err := r.runContainer(ctx, fmt.Sprintf("fleet-verify-%s-%s-%d", r.label, q.Job, q.Attempt), q, "check", &run,
		append(mounts, "-v", specPath+":/spec.json:ro")...)
	if ctx.Err() != nil {
		return queue.Verdict{}, ctx.Err()
	}
	if err != nil {
		return queue.Verdict{}, err // the lander records it as verdict error, never as a pass
	}
	var res result
	if jerr := json.Unmarshal(raw, &res); jerr != nil || res.Verdict == "" {
		return queue.Verdict{}, fmt.Errorf("verifier output is not a result: %w", jerr)
	}
	r.keep(q, raw)
	v := res.summary()
	if files := depsChange(trunkTree, candTree); len(files) > 0 {
		v = dependencyBuildChanged(v, files, q.Trunk)
	}
	run.Verdict = v.Verdict
	if handoff != "" && res.Baseline != nil {
		run.Baseline = "handoff unavailable: computed" // the job ahead left no result: the suite ran twice
	}
	run.NextBaseline = r.offerNext(q, raw, trunkTree, candTree)
	return v, nil
}

// DependencyBuildChanged is fleetd's reason code for a candidate that changes what
// the dependency build reads (verifier/README.md).
const DependencyBuildChanged = "dependency_build_changed"

// dependencyBuildChanged makes a verdict that would land into a human step, as
// submodule changes are: the suite ran on the dependencies of trunk (the tree it
// was verified on), so nothing tested the ones the candidate asks for, and a
// change that breaks their build would land and then stop every later
// verification (review adversarial-0.1.0 L6). A fail or an error stays as it is: it
// does not land anyway, and a flaky fail keeps its retry.
func dependencyBuildChanged(v queue.Verdict, files []string, trunk string) queue.Verdict {
	if v.Verdict != queue.VerdictPass && v.Verdict != queue.VerdictNeedsHuman {
		return v
	}
	note := DependencyBuildChanged + ": " + strings.Join(files, ", ") + ": the candidate changes what the dependency build reads; " +
		"this verification ran on the dependencies of " + trunk + ", and the ones the candidate asks for were not built or tested. " +
		"A human decides: approving lands it, and the next verification builds /deps from the new files"
	v.Verdict, v.Codes = queue.VerdictNeedsHuman, append(v.Codes, DependencyBuildChanged)
	v.Summary = strings.TrimPrefix(v.Summary+"; "+note, "; ")
	for _, f := range files {
		v.Failing = append(v.Failing, queue.FailingTest{ID: f, Message: "dependency input changed: built and tested only after a human approves"})
	}
	return v
}

// handOff writes the baseline of q.Trunk, a commit verifying ahead of q, into dest
// once that verification's pass is on record: its result, pending or promoted by a
// landing in the meantime, or a note that it left none (the checker then runs the
// baseline itself). Reading only after the pass is logged means the result handed
// off is the very one that becomes trunk's baseline if both land.
func (r *Runner) handOff(ctx context.Context, q Request, dest string) {
	if q.HandOff == nil || q.HandOff(ctx) != nil {
		return // invalidated or stopping: the container is being removed
	}
	if err := writeAtomic(dest, r.handedOff(ctx, q.Trunk)); err != nil {
		r.log.Warn("hand off baseline", "job", q.Job, "err", err)
	}
}

// handedOff is the baseline sha gets if it lands: its pending result through the
// store's guard, or its stored baseline if a landing promoted it in the meantime.
// Under r.store, pending first: PromoteBaseline writes the stored file before it
// removes the pending one, so one of the two is always there to read.
func (r *Runner) handedOff(ctx context.Context, sha string) []byte {
	r.store.Lock()
	defer r.store.Unlock()
	if b, err := os.ReadFile(filepath.Join(r.pendingDir(), sha+".json")); err == nil {
		g, err := r.guarded(ctx, sha, b, false)
		if err == nil {
			return g
		}
		r.log.Warn("hand off baseline: the store's guard failed; the checker computes the baseline itself", "sha", sha, "err", err)
	} else if b, err := os.ReadFile(filepath.Join(r.baselineDir(), sha+".json")); err == nil {
		return b
	}
	return []byte(`{"unavailable": "the verification of ` + sha + ` left no full-suite result"}`)
}

// The baseline cache holds one full-suite result per trunk SHA, as the checker's
// `baseline` object. A landing adds one; the oldest beyond maxBaselines go.
const maxBaselines = 16

func (r *Runner) baselineDir() string { return filepath.Join(r.dir, "cache", "baseline") }
func (r *Runner) pendingDir() string  { return filepath.Join(r.dir, "cache", "baseline-pending") }

// offerNext keeps the candidate's own full-suite result aside, under the
// candidate's SHA, for PromoteBaseline to install if and only if it lands. The
// checker composes it from runs it already made (tree A plus the new tests on the
// candidate, verifier/README.md) and leaves it out when it cannot. It is also left
// out when the candidate changes what /deps is built from: the next trunk's
// verification would run on other dependencies. It returns what it did, for the
// slot record.
func (r *Runner) offerNext(q Request, raw []byte, trunkTree, candTree string) string {
	var res struct {
		Verdict string          `json:"verdict"`
		Next    json.RawMessage `json:"next_baseline"`
		Skipped string          `json:"next_baseline_skipped"`
	}
	if err := json.Unmarshal(raw, &res); err != nil {
		return "skipped: " + err.Error()
	}
	if res.Verdict != queue.VerdictPass && res.Verdict != queue.VerdictNeedsHuman {
		return "skipped: verdict " + res.Verdict // cannot land
	}
	var doc struct {
		Outcomes map[string]string `json:"outcomes"`
		Finished bool              `json:"finished"`
	}
	if res.Skipped != "" || json.Unmarshal(res.Next, &doc) != nil || len(doc.Outcomes) == 0 || !doc.Finished {
		return "skipped: " + cmp.Or(res.Skipped, "no complete result")
	}
	if len(depsChange(trunkTree, candTree)) > 0 {
		return "skipped: the candidate changes the dependency build"
	}
	if err := writeAtomic(filepath.Join(r.pendingDir(), q.Candidate+".json"), res.Next); err != nil {
		r.log.Warn("keep next baseline", "err", err)
		return "skipped: " + err.Error()
	}
	return "pending"
}

// PromoteBaseline is called once sha is trunk (after the compare-and-swap). If the
// verification that passed sha left its own full-suite result, that result becomes
// the baseline of sha, so the next verification runs the suite once instead of
// twice. That is safe only now: the code that produced it is trunk's own code, the
// same a baseline container on sha would run. A result from a candidate that does
// not land is never cached (see ensureBaseline). With nothing pending it does
// nothing, so a recovered landing can call it again.
func (r *Runner) PromoteBaseline(ctx context.Context, sha string) error {
	src := filepath.Join(r.pendingDir(), sha+".json")
	doc, err := os.ReadFile(src)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	if _, err := r.storeBaseline(ctx, sha, doc); err != nil {
		return err
	}
	if err := os.Remove(src); err != nil {
		return err
	}
	return r.pruneBaselines()
}

// baselineDoc is the part of a stored baseline the store guard reads.
type baselineDoc struct {
	Outcomes      map[string]string     `json:"outcomes"`
	CollectErrors map[string]string     `json:"collect_errors"`
	Carried       map[string]carriedRun `json:"carried,omitempty"`
}

// carriedRun is what really happened to a test a baseline keeps as required.
type carriedRun struct {
	Outcome string `json:"outcome"` // failed, skipped, error, missing, ...
	Since   string `json:"since"`   // the first trunk commit whose baseline it did not pass in
}

// storeBaseline writes doc as the baseline of sha and returns what it wrote. A
// baseline is the list of tests every later candidate must pass, so it never loses a
// passing test silently (review A, F6). It is compared with the newest baseline of a
// first-parent ancestor of sha; a test that passed there and does not pass in doc is
//   - removed when sha's tree no longer has it (pytest collected its file without an
//     error and did not find it there, or the file is gone, or has no `def` of that
//     name): logged by name and dropped;
//   - otherwise kept as required: written back with the outcome it had, what really
//     happened under "carried" (since the first commit it failed on), and logged.
//     Every candidate then fails it as trunk_regression, by name, until a change
//     makes it pass again or a person removes the test from trunk.
//
// With nothing lost, doc is written byte for byte as it came.
func (r *Runner) storeBaseline(ctx context.Context, sha string, doc []byte) ([]byte, error) {
	r.store.Lock()
	defer r.store.Unlock()
	doc, err := r.guarded(ctx, sha, doc, true)
	if err != nil {
		return nil, err
	}
	return doc, writeAtomic(filepath.Join(r.baselineDir(), sha+".json"), doc)
}

// guarded is the document storeBaseline would write as sha's baseline: doc after the
// never-shrink comparison above. The hand-off passes a pending result through it,
// so a job verifying behind sha is held to the very baseline sha gets if it lands
// (review adversarial-0.1.0 L5). logged: say what it drops and carries (the store does;
// a hand-off would say it twice). The caller holds r.store.
func (r *Runner) guarded(ctx context.Context, sha string, doc []byte, logged bool) ([]byte, error) {
	prevSHA, prev := r.previousBaseline(ctx, sha)
	if prev == nil {
		return doc, nil
	}
	var p, cur baselineDoc
	if err := errors.Join(json.Unmarshal(prev, &p), json.Unmarshal(doc, &cur)); err != nil {
		return nil, fmt.Errorf("compare baseline of %s with %s: %w", sha, prevSHA, err)
	}
	removed, lost, err := r.losses(ctx, sha, p, cur)
	if err != nil {
		return nil, fmt.Errorf("compare baseline of %s with %s: %w", sha, prevSHA, err)
	}
	if len(removed) > 0 && logged {
		r.log.Warn("baseline drops tests that trunk no longer has", "sha", sha, "previous", prevSHA, "tests", removed)
	}
	if len(lost) > 0 {
		if doc, err = carry(doc, sha, p, cur, lost); err != nil {
			return nil, err
		}
		if logged {
			r.log.Warn("baseline would lose passing tests: kept as required, candidates fail them as trunk_regression until they pass",
				"sha", sha, "previous", prevSHA, "tests", lost)
		}
	}
	return doc, nil
}

// previousBaseline is the newest stored baseline of a first-parent ancestor of sha,
// or nil when there is none (the first baseline after init) or git cannot say.
func (r *Runner) previousBaseline(ctx context.Context, sha string) (string, []byte) {
	out, err := r.trunk.Run(ctx, "rev-list", "--first-parent", fmt.Sprintf("--max-count=%d", maxBaselines+1), sha)
	if err != nil {
		r.log.Warn("baseline stored without comparing it to an earlier one", "sha", sha, "err", err)
		return "", nil
	}
	for _, c := range strings.Fields(out)[1:] {
		if b, err := os.ReadFile(filepath.Join(r.baselineDir(), c+".json")); err == nil {
			return c, b
		}
	}
	return "", nil
}

func passed(o string) bool { return o == "passed" || o == "xpassed" }

// losses splits the tests that passed in prev and do not pass in cur into removed
// (gone from sha's tree) and lost (everything else), each sorted.
func (r *Runner) losses(ctx context.Context, sha string, prev, cur baselineDoc) (removed, lost []string, err error) {
	for id, o := range prev.Outcomes {
		if !passed(o) || passed(cur.Outcomes[id]) {
			continue
		}
		gone, err := r.goneFromTree(ctx, sha, id, cur)
		if err != nil {
			return nil, nil, err
		}
		if gone {
			removed = append(removed, id)
		} else {
			lost = append(lost, id)
		}
	}
	slices.Sort(removed)
	slices.Sort(lost)
	return removed, lost, nil
}

// goneFromTree: the test did not report, nothing about its file failed to collect,
// and the tree no longer has it. The evidence is pytest's own collection: when other
// tests of the same file reported, the file was collected and this id is not in it
// (deleted, renamed, moved to another class, a parametrised case dropped). When the
// file reported nothing, it is gone if sha has no such file or no `def` of that name;
// a def that is still there (a module-level skip, a deselection) is not gone.
func (r *Runner) goneFromTree(ctx context.Context, sha, id string, cur baselineDoc) (bool, error) {
	if _, ran := cur.Outcomes[id]; ran {
		return false, nil
	}
	file, rest, _ := strings.Cut(id, "::")
	for k := range cur.CollectErrors {
		if k == "" || k == file || strings.HasPrefix(id, k+"::") || strings.HasPrefix(file, strings.TrimSuffix(k, "/")+"/") {
			return false, nil
		}
	}
	for other := range cur.Outcomes {
		if strings.HasPrefix(other, file+"::") {
			return true, nil
		}
	}
	if ls, err := r.trunk.Run(ctx, "ls-tree", sha, "--", file); err != nil || ls == "" {
		return ls == "" && err == nil, err
	}
	src, err := r.trunk.Run(ctx, "cat-file", "blob", sha+":"+file)
	if err != nil {
		return false, err
	}
	fn, _, _ := strings.Cut(rest, "[")
	name := fn
	if i := strings.LastIndex(fn, "::"); i >= 0 { // a method: Class::name
		name = fn[i+2:]
	}
	return !regexp.MustCompile(`(?m)^[ \t]*(?:async[ \t]+)?def[ \t]+` + regexp.QuoteMeta(name) + `[ \t]*\(`).MatchString(src), nil
}

// carry writes the lost tests back into doc with the outcome they had in prev and
// records what really happened under "carried". Other fields stay as they are.
func carry(doc []byte, sha string, prev, cur baselineDoc, lost []string) ([]byte, error) {
	var m map[string]json.RawMessage
	if err := json.Unmarshal(doc, &m); err != nil {
		return nil, err
	}
	carried := map[string]carriedRun{}
	for _, id := range lost {
		run := carriedRun{Outcome: cmp.Or(cur.Outcomes[id], "missing"), Since: sha}
		if was, ok := prev.Carried[id]; ok {
			run.Since = was.Since
		}
		carried[id] = run
		cur.Outcomes[id] = prev.Outcomes[id]
	}
	var err error
	if m["outcomes"], err = json.Marshal(cur.Outcomes); err != nil {
		return nil, err
	}
	if m["carried"], err = json.Marshal(carried); err != nil {
		return nil, err
	}
	return json.Marshal(m)
}

// pruneBaselines keeps the newest maxBaselines entries. Only trunk's tip is ever
// looked up, so an old one is dead weight unless a human moves trunk back.
func (r *Runner) pruneBaselines() error { return prune(r.baselineDir()) }

// prune keeps the newest maxBaselines entries of dir.
func prune(dir string) error {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return err
	}
	type kept struct {
		name string
		mod  time.Time
	}
	var all []kept
	for _, e := range entries {
		if info, err := e.Info(); err == nil && strings.HasSuffix(e.Name(), ".json") {
			all = append(all, kept{e.Name(), info.ModTime()})
		}
	}
	slices.SortFunc(all, func(a, b kept) int { return b.mod.Compare(a.mod) })
	var errs []error
	for _, k := range all[min(len(all), maxBaselines):] {
		errs = append(errs, os.Remove(filepath.Join(dir, k.name)))
	}
	return errors.Join(errs...)
}

// writeAtomic writes b to path through a rename, so a crash never leaves half a file.
func writeAtomic(path string, b []byte) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, b, 0o644); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

// slotRun is one verification as the test slot saw it: how long it waited, how
// long it ran, and the CPU its containers used. The benchmark reads
// verify/slots.jsonl to audit the slot and to report CPU like its own suite runs.
type slotRun struct {
	Job         string  `json:"job"`
	Attempt     int     `json:"attempt"`
	RequestedAt float64 `json:"requested_at"`
	StartedAt   float64 `json:"started_at"`
	EndedAt     float64 `json:"ended_at"`
	CPUSeconds  float64 `json:"cpu_s"`
	Containers  int     `json:"containers"`
	Verdict     string  `json:"verdict,omitempty"`
	Trunk       string  `json:"trunk,omitempty"` // the trunk commit verified on, or whose baseline a background run computed
	// Baseline is where trunk's baseline came from: "cached" (a landing left it,
	// an earlier verification of the same trunk ran it, or WarmBaseline did, maybe
	// while this one waited for it) or "computed" (its own container ran the suite,
	// so this verification ran it twice). WarmBaseline's own record says "computed: warm".
	Baseline string `json:"baseline,omitempty"`
	// NextBaseline is "pending" when this verification's full-suite result waits
	// to become the baseline if its candidate lands, else why not.
	NextBaseline string `json:"next_baseline,omitempty"`
}

func unixSeconds(t time.Time) float64 { return float64(t.UnixMicro()) / 1e6 }

// takeSlot flocks one of the Width test slots, polling so that a stopping daemon
// can give up; a blocking flock could not be cancelled. The kernel drops the lock
// when the file closes, however fleetd ends, and Go opens files close-on-exec, so a
// container client that outlives us cannot keep it. The first slot is SlotLock
// itself, so width 1 is the one lock it always was.
func (r *Runner) takeSlot(ctx context.Context) (release func(), err error) {
	if r.cfg.SlotLock == "" {
		return func() {}, nil
	}
	var files []*os.File
	closeAll := func() {
		for _, f := range files {
			_ = f.Close()
		}
	}
	for i := range max(r.cfg.Width, 1) {
		name := r.cfg.SlotLock
		if i > 0 {
			name = fmt.Sprintf("%s.%d", name, i)
		}
		f, err := os.OpenFile(name, os.O_RDONLY|os.O_CREATE, 0o644)
		if err != nil {
			closeAll()
			return nil, fmt.Errorf("test slot: %w", err)
		}
		files = append(files, f)
	}
	for {
		for i, f := range files {
			err := syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB)
			if err == nil {
				files = slices.Delete(files, i, i+1)
				closeAll()
				return func() { _ = f.Close() }, nil
			}
			if !errors.Is(err, syscall.EWOULDBLOCK) {
				closeAll()
				return nil, fmt.Errorf("test slot: %w", err)
			}
		}
		select {
		case <-ctx.Done():
			closeAll()
			return nil, ctx.Err()
		case <-time.After(200 * time.Millisecond):
		}
	}
}

func (r *Runner) recordSlot(run slotRun) {
	b, err := json.Marshal(run)
	if err == nil {
		err = os.MkdirAll(filepath.Join(r.dir, "verify"), 0o755)
	}
	if err != nil {
		r.log.Warn("record slot run", "err", err)
		return
	}
	f, err := os.OpenFile(filepath.Join(r.dir, "verify", "slots.jsonl"), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644)
	if err == nil {
		_, werr := f.Write(append(b, '\n'))
		err = errors.Join(werr, f.Close())
	}
	if err != nil {
		r.log.Warn("record slot run", "err", err)
	}
}

// export writes a commit's exact tree to dest, readable by the container's uid.
func (r *Runner) export(ctx context.Context, sha, dest, work string) error {
	if err := os.MkdirAll(dest, 0o755); err != nil {
		return err
	}
	tar := filepath.Join(work, "export.tar")
	if _, err := r.trunk.Run(ctx, "archive", "--format=tar", "-o", tar, sha); err != nil {
		return err
	}
	cmd := exec.CommandContext(ctx, "tar", "-xf", tar, "-C", dest)
	if out, err := cmd.CombinedOutput(); err != nil {
		return fmt.Errorf("unpack %s: %w: %s", sha, err, bytes.TrimSpace(out))
	}
	if err := os.Remove(tar); err != nil {
		return err
	}
	return readable(dest)
}

// readable is chmod -R a+rX: the container runs as another uid. It never
// follows symlinks, since candidate trees may hold any.
func readable(root string) error {
	return filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.Type()&fs.ModeSymlink != 0 {
			return nil
		}
		info, err := d.Info()
		if err != nil {
			return err
		}
		mode := info.Mode().Perm() | 0o444
		if d.IsDir() || info.Mode().Perm()&0o111 != 0 {
			mode |= 0o111
		}
		if mode == info.Mode().Perm() {
			return nil // already fine; under rootful Docker the deps files are root's and could not be changed
		}
		return os.Chmod(p, mode)
	})
}

// ErrDepsBuild marks a failure to build /deps from the tree a verification calls
// trunk. Nothing in it is the candidate's: the lander does not reject a job for it.
var ErrDepsBuild = errors.New("the dependency build failed")

// depsInputs are the files /deps is built from, as the dependency build reads them:
// a poetry-locked repo's two, and uv.lock for a uv-locked one (decisions row 25). uv.lock
// goes last, and a missing file hashes as nothing, so a tree without one keeps its key.
// A pyproject.toml in a working directory below the root is not read here: fleetd's
// config does not know the working directory (only the benchmark's overlay does).
var depsInputs = []string{"poetry.lock", "pyproject.toml", "uv.lock"}

// ensureDeps builds /deps once per set of dependency inputs (depsKey). Only this
// step has network, and candidate code never runs here. The tree is the one the
// verification calls trunk: trunk itself at the head, and behind the head (width
// above 1) the commit of the job ahead, which no gate has passed yet. So its files
// are read as an agent wrote them: a symlinked input is refused here, since the
// build would follow it (on the host, or inside the build's container, where a
// link to /dev/zero is read without end).
func (r *Runner) ensureDeps(ctx context.Context, trunkTree string) (string, error) {
	r.deps.Lock() // two verifications on a cold cache build it once
	defer r.deps.Unlock()
	key, err := depsKey(trunkTree)
	if err != nil {
		return "", fmt.Errorf("%w: %w", ErrDepsBuild, err)
	}
	for _, f := range depsInputs {
		if info, err := os.Lstat(filepath.Join(trunkTree, f)); err == nil && !info.Mode().IsRegular() {
			return "", fmt.Errorf("%w: %s is not a regular file (%s)", ErrDepsBuild, f, info.Mode().Type())
		}
	}
	cache := filepath.Join(r.dir, "cache", "deps")
	dest := filepath.Join(cache, key)
	if _, err := os.Stat(dest); err == nil {
		return dest, nil
	}
	if err := os.MkdirAll(cache, 0o755); err != nil {
		return "", err
	}
	tmp, err := os.MkdirTemp(cache, "building-")
	if err != nil {
		return "", err
	}
	defer func() { _ = os.RemoveAll(tmp) }() // after the rename this is a no-op
	r.log.Info("building verifier dependencies", "dest", dest)
	cmd := exec.CommandContext(ctx, filepath.Join(r.cfg.VerifierDir, "build-deps.sh"), trunkTree, tmp)
	cmd.Env = append(os.Environ(), "FLEET_VERIFIER_TAG="+r.cfg.Tag)
	if out, err := cmd.CombinedOutput(); err != nil {
		if ctx.Err() != nil {
			return "", ctx.Err()
		}
		// The error goes into a failing step's record, which keeps 500 runes: the last
		// lines (a traceback ends with the exception); the log keeps the tail.
		r.log.Warn("dependency build failed", "tree", trunkTree, "output", tail(out))
		return "", fmt.Errorf("%w: build-deps: %w: %s", ErrDepsBuild, err, lastLines(out, 2))
	}
	if err := readable(tmp); err != nil {
		return "", err
	}
	if err := os.Rename(tmp, dest); err != nil {
		return "", err
	}
	return dest, nil
}

// maxDepsInput bounds one dependency input read on the host. Real lockfiles are
// well under it (Rich's poetry.lock is about 150 KB); a larger file is refused.
const maxDepsInput = 16 << 20

// depsKey names the dependency build a tree needs: the files it is built from. A
// regular file counts as its bytes, exactly as before, so keys already in
// cache/deps stay valid.
func depsKey(tree string) (string, error) {
	h := sha256.New()
	for _, f := range depsInputs {
		if err := hashInput(h, tree, f); err != nil {
			return "", err
		}
	}
	return hex.EncodeToString(h.Sum(nil))[:16], nil
}

// hashInput writes one dependency input of tree to h. It runs on the host, on trees
// an agent wrote (review adversarial-0.1.0 L1), so it follows no link: a symlink counts
// as its target's text, anything else that is not a regular file (a directory, a
// gitlink) is refused, a read stops at maxDepsInput, and a missing file writes nothing.
func hashInput(h io.Writer, tree, f string) error {
	p := filepath.Join(tree, f)
	info, err := os.Lstat(p)
	switch {
	case errors.Is(err, fs.ErrNotExist):
		return nil
	case err != nil:
		return err
	case info.Mode()&fs.ModeSymlink != 0:
		target, err := os.Readlink(p)
		if err != nil {
			return err
		}
		_, err = fmt.Fprintf(h, "\x00symlink %s -> %s\x00", f, target)
		return err
	case !info.Mode().IsRegular():
		return fmt.Errorf("%s is not a regular file (%s)", f, info.Mode().Type())
	}
	file, err := os.OpenFile(p, os.O_RDONLY|syscall.O_NOFOLLOW, 0)
	if err != nil {
		return err
	}
	n, err := io.Copy(h, io.LimitReader(file, maxDepsInput+1))
	if err = errors.Join(err, file.Close()); err == nil && n > maxDepsInput {
		err = fmt.Errorf("%s is larger than %d bytes", f, maxDepsInput)
	}
	return err
}

// depsChange lists the dependency inputs the candidate changes (or makes
// unreadable): its suite ran on the dependencies of the tree it was verified on,
// and the ones it asks for were never built or tested (review adversarial-0.1.0 L6).
// File by file, so it never misses a change two concatenated inputs would hide.
func depsChange(trunkTree, candTree string) []string {
	var files []string
	for _, f := range depsInputs {
		a, b := sha256.New(), sha256.New()
		aerr, berr := hashInput(a, trunkTree, f), hashInput(b, candTree, f)
		if aerr != nil || berr != nil || !bytes.Equal(a.Sum(nil), b.Sum(nil)) {
			files = append(files, f)
		}
	}
	return files
}

// ensureBaseline returns trunk's baseline. Usually the landing that made this
// trunk left it (PromoteBaseline); otherwise (the first landing after init, a
// candidate whose test files or dependencies the checker could not compose, a
// trunk moved by a human) it runs once per trunk SHA in its own container that
// has only trunk mounted. A `check` container ran candidate code, which can forge
// output (README, known gaps), so what it prints is cached only once that
// candidate is trunk: before that it would let one candidate decide what later
// candidates must pass.
//
// A run already computing it (WarmBaseline, or another verification) is joined, never
// repeated: one suite per trunk commit. If that run ends without a stored baseline (it
// failed, or its commit stopped being trunk), this verification computes it itself, as
// it would have without the other.
func (r *Runner) ensureBaseline(ctx context.Context, q Request, trunkTree, deps, work string, run *slotRun) (json.RawMessage, error) {
	for {
		b, running, mine := r.runs.claim(filepath.Join(r.baselineDir(), q.Trunk+".json"), q.Trunk)
		switch {
		case b != nil:
			run.Baseline = "cached"
			return b, nil
		case !mine:
			r.log.Info("trunk's baseline is being computed: waiting for it", "job", q.Job, "trunk", q.Trunk)
			select {
			case <-running:
			case <-ctx.Done():
				return nil, ctx.Err()
			}
			continue
		}
		stored, err := r.computeBaseline(ctx, q, trunkTree, deps, work, run, nil)
		r.runs.end(q.Trunk, running)
		return stored, err
	}
}

// errNotTrunk ends a background baseline whose commit stopped being trunk: nothing is stored.
var errNotTrunk = errors.New("no longer trunk: the result is dropped")

// computeBaseline is the one way a trunk baseline is computed: one container with only
// trunk mounted, its result stored through the never-shrink guard. keep, when set, is
// asked just before the store; false drops the result (errNotTrunk).
func (r *Runner) computeBaseline(ctx context.Context, q Request, trunkTree, deps, work string, run *slotRun, keep func() bool) (json.RawMessage, error) {
	run.Baseline = "computed"
	spec := filepath.Join(work, "baseline-spec.json")
	if err := r.writeSpec(spec, nil, nil, false); err != nil {
		return nil, err
	}
	raw, err := r.runContainer(ctx, fmt.Sprintf("fleet-baseline-%s-%s-%d", r.label, q.Job, q.Attempt), q, "baseline", run,
		"-v", trunkTree+":/trunk:ro", "-v", deps+":/deps:ro", "-v", spec+":/spec.json:ro")
	if err != nil {
		return nil, fmt.Errorf("baseline of %s: %w", q.Trunk, err)
	}
	var res struct {
		Verdict  string          `json:"verdict"`
		Baseline json.RawMessage `json:"baseline"`
	}
	var done struct {
		Finished bool `json:"finished"`
	}
	if err := json.Unmarshal(raw, &res); err != nil {
		return nil, fmt.Errorf("baseline output: %w", err)
	}
	if err := json.Unmarshal(res.Baseline, &done); err != nil || res.Verdict != queue.VerdictPass || !done.Finished {
		return nil, fmt.Errorf("baseline of %s did not finish: %s", q.Trunk, tail(raw))
	}
	if keep != nil && !keep() {
		return nil, fmt.Errorf("baseline of %s: %w", q.Trunk, errNotTrunk)
	}
	stored, err := r.storeBaseline(ctx, q.Trunk, res.Baseline)
	if err != nil {
		return nil, err
	}
	if !bytes.Equal(stored, res.Baseline) {
		run.Baseline = "computed: kept tests trunk fails as required (carried)"
	}
	return stored, r.pruneBaselines()
}

func (r *Runner) writeSpec(path string, checks []lease.Check, baseline json.RawMessage, handoff bool) error {
	type declared struct {
		NodeID string `json:"node_id"`
		Kind   string `json:"kind"`
	}
	declaredChecks := make([]declared, 0, len(checks))
	for _, c := range checks {
		declaredChecks = append(declaredChecks, declared{NodeID: c.Node, Kind: string(c.Mode)})
	}
	spec := map[string]any{
		"test_paths":      r.cfg.TestPaths,
		"declared_checks": declaredChecks,
		"timeout_seconds": int(r.cfg.Timeout.Seconds()),
		"baseline":        baseline,
	}
	if handoff { // speculative: the checker runs its suites, then waits for the baseline (handOff)
		spec["baseline_file"], spec["baseline_wait_seconds"] = "/handoff/baseline.json", int(r.cfg.Timeout.Seconds())
	}
	b, err := json.Marshal(spec)
	if err != nil {
		return err
	}
	return os.WriteFile(path, b, 0o644)
}

// maxStdout bounds what is read of a container's stdout. A full-suite baseline of a
// few thousand tests is well under 1 MB; anything near this is not the checker's.
const maxStdout = 32 << 20

// runContainer runs one verifier container to completion and returns its
// result: the one JSON document on its stdout, accepted by accept. Anything
// else, a non-zero exit included, is an error and nothing of stdout is used
// (docs/design/0.0.3-verifier-isolation.md R3). On cancel or timeout the
// container is removed: killing the docker client alone leaves it running.
func (r *Runner) runContainer(ctx context.Context, name string, q Request, mode string, run *slotRun, mounts ...string) ([]byte, error) {
	nonce, err := newNonce()
	if err != nil {
		return nil, err
	}
	// The checker enforces Timeout itself and reports it as a verdict; this
	// outer limit only catches a checker that stopped responding.
	limit := r.cfg.Timeout + time.Minute
	if q.Speculative { // the wait for the job ahead is not this check's time (verifier/README.md)
		limit += r.cfg.Timeout
	}
	runCtx, cancel := context.WithTimeout(ctx, limit)
	defer cancel()
	cmd := exec.CommandContext(runCtx, "docker", r.containerArgs(name, q, mode, mounts)...)
	// The values reach the container through the docker client's environment
	// (`-e NAME` with no value), so the nonce is never on a command line.
	cmd.Env = append(os.Environ(), "FLEET_VERDICT_NONCE="+nonce, "FLEET_JOB="+q.Job, fmt.Sprintf("FLEET_ATTEMPT=%d", q.Attempt))
	cmd.WaitDelay = 5 * time.Second
	stdout := &capped{max: maxStdout}
	var stderr bytes.Buffer
	cmd.Stdout, cmd.Stderr = stdout, &stderr
	err = cmd.Run()
	run.Containers++
	if m := cpuUsage.FindSubmatch(stderr.Bytes()); m != nil {
		if usec, perr := strconv.ParseFloat(string(m[1]), 64); perr == nil {
			run.CPUSeconds += usec / 1e6
		}
	}
	if runCtx.Err() != nil {
		rmCtx, rmCancel := context.WithTimeout(context.WithoutCancel(ctx), 30*time.Second)
		defer rmCancel()
		if _, rmErr := r.docker(rmCtx, "rm", "-f", name); rmErr != nil {
			r.log.Warn("remove container", "name", name, "err", rmErr)
		}
		return nil, fmt.Errorf("container %s stopped: %w", name, runCtx.Err())
	}
	if err != nil {
		r.log.Warn("verifier container failed: its output is not read", "name", name, "err", err, "stdout_tail", tail(stdout.Bytes()))
		return nil, fmt.Errorf("container %s: %w: %s", name, err, tail(stderr.Bytes()))
	}
	doc, err := accept(stdout.Bytes(), stdout.over, nonce, mode, q)
	if err != nil {
		r.log.Warn("verifier output rejected", "name", name, "err", err, "stdout_tail", tail(stdout.Bytes()))
		return nil, fmt.Errorf("container %s: verifier output rejected: %w", name, err)
	}
	return doc, nil
}

// newNonce is 32 random bytes per container. Only the reporter sees it: it
// takes it out of its environment before it starts the code under test.
func newNonce() (string, error) {
	b := make([]byte, 32)
	if _, err := rand.Read(b); err != nil {
		return "", fmt.Errorf("verdict nonce: %w", err)
	}
	return hex.EncodeToString(b), nil
}

// accept is the whole rule for a container's stdout (the exit code was 0): it
// is exactly one JSON object, nothing before or after it but white space, and
// it names this attempt: the nonce minted for it, the mode, the job and the
// attempt number. It returns that object.
func accept(out []byte, truncated bool, nonce, mode string, q Request) ([]byte, error) {
	if truncated {
		return nil, fmt.Errorf("stdout is longer than %d bytes", maxStdout)
	}
	dec := json.NewDecoder(bytes.NewReader(out))
	var doc json.RawMessage
	if err := dec.Decode(&doc); err != nil {
		return nil, fmt.Errorf("stdout is not a JSON document: %w", err)
	}
	if _, err := dec.Token(); !errors.Is(err, io.EOF) {
		return nil, errors.New("stdout holds more than one JSON document")
	}
	var head struct {
		Nonce   string `json:"nonce"`
		Mode    string `json:"mode"`
		Job     string `json:"job"`
		Attempt *int   `json:"attempt"`
	}
	if err := json.Unmarshal(doc, &head); err != nil {
		return nil, fmt.Errorf("stdout is not a result object: %w", err)
	}
	switch {
	case subtle.ConstantTimeCompare([]byte(head.Nonce), []byte(nonce)) != 1:
		return nil, errors.New("the nonce is not the one minted for this attempt")
	case head.Mode != mode:
		return nil, fmt.Errorf("mode %q, want %q", head.Mode, mode)
	case head.Job != q.Job:
		return nil, fmt.Errorf("job %q, want %q", head.Job, q.Job)
	case head.Attempt == nil || *head.Attempt != q.Attempt:
		return nil, fmt.Errorf("attempt does not match %d", q.Attempt)
	}
	return doc, nil
}

// capped keeps the first max bytes written and notes whether more came.
type capped struct {
	buf  bytes.Buffer
	max  int
	over bool
}

func (c *capped) Write(p []byte) (int, error) {
	if room := c.max - c.buf.Len(); len(p) > room {
		c.over = true
		c.buf.Write(p[:max(room, 0)])
		return len(p), nil
	}
	return c.buf.Write(p)
}

func (c *capped) Bytes() []byte { return c.buf.Bytes() }

// containerArgs is the whole `docker run` line. Both tmpfs mounts allow execution:
// Docker's default is noexec, and tests that write a helper under tmp_path and run
// it, or run a script from their own tree in /work, fail there with exit 126 while
// they pass everywhere else. That costs the sandbox nothing, since the code under
// test is already running, as a non-root user with no network and a read-only root.
//
// The container starts as root with only SETUID, SETGID and KILL, under no-new-privileges:
// the checker (the reporter) drops to uid 10001 at once and runs the code under
// test as uid 10002, which has no capabilities and cannot reach the reporter's
// stdout, environment or process (verifier/fleet_verifier/isolation.py). --init
// makes PID 1 docker-init, so no shell holds the container's stdout; the reporter
// writes the CPU counter to stderr itself as it ends.
func (r *Runner) containerArgs(name string, q Request, mode string, mounts []string) []string {
	args := []string{"run", "--rm", "--pull", "never", "--oom-score-adj=500", "--name", name,
		"--label", "fleet.dir=" + r.label, "--label", "fleet.job=" + q.Job, "--label", fmt.Sprintf("fleet.attempt=%d", q.Attempt),
		"--init", "--user", "0:0", "--cap-drop", "ALL", "--cap-add", "SETUID", "--cap-add", "SETGID", "--cap-add", "KILL",
		"--security-opt", "no-new-privileges",
		"--network", "none", "--read-only", "--tmpfs", "/tmp:rw,exec", "--tmpfs", "/work:rw,exec,size=" + r.cfg.WorkTmpfs,
		"--cpus", r.cfg.CPUs, "--memory", r.cfg.Memory, "--pids-limit", fmt.Sprint(r.cfg.Pids),
		"-e", "FLEET_VERDICT_NONCE", "-e", "FLEET_JOB", "-e", "FLEET_ATTEMPT"}
	return append(append(args, mounts...), "fleet-verifier:"+r.cfg.Tag, mode)
}

var cpuUsage = regexp.MustCompile(`(?m)^usage_usec (\d+)$`)

func (r *Runner) docker(ctx context.Context, args ...string) (string, error) {
	cmd := exec.CommandContext(ctx, "docker", args...)
	var stdout, stderr bytes.Buffer
	cmd.Stdout, cmd.Stderr = &stdout, &stderr
	if err := cmd.Run(); err != nil {
		return "", fmt.Errorf("docker %s: %w: %s", args[0], err, tail(stderr.Bytes()))
	}
	return strings.TrimSpace(stdout.String()), nil
}

// keep saves the full result for a human; the log keeps only the summary.
func (r *Runner) keep(q Request, raw []byte) {
	d := filepath.Join(r.dir, "verify")
	err := os.MkdirAll(d, 0o755)
	if err == nil {
		err = os.WriteFile(filepath.Join(d, fmt.Sprintf("%s-%d.json", q.Job, q.Attempt)), raw, 0o644)
	}
	if err != nil {
		r.log.Warn("keep verifier result", "err", err)
	}
}

// lastLines is the last n non-empty lines of b, joined with " | ", at most 300 bytes.
func lastLines(b []byte, n int) string {
	lines := strings.FieldsFunc(string(b), func(r rune) bool { return r == '\n' })
	lines = slices.DeleteFunc(lines, func(l string) bool { return strings.TrimSpace(l) == "" })
	out := strings.Join(lines[max(len(lines)-n, 0):], " | ")
	if len(out) > 300 {
		out = strings.ToValidUTF8(out[len(out)-300:], "")
	}
	return out
}

func tail(b []byte) string {
	const n = 1500
	if len(b) > n {
		b = b[len(b)-n:]
	}
	return string(bytes.TrimSpace(b))
}
