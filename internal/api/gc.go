package api

import (
	"errors"
	"fmt"
	"io/fs"
	"maps"
	"net/http"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/lander"
)

// `fleet gc` (review E, B3): landing refs, verifier baselines and dependency caches grow
// with every landing and nothing removed them. Each class is removed only on positive
// evidence that nothing in the lane can use it, decided under the engine's lock:
//
//   - a ref refs/fleet/{cand,rebased}/<job> goes only when the log says <job> is landed or
//     rejected. Terminal is forever, so the decision cannot go stale.
//   - a baseline (cache/baseline, cache/baseline-pending) goes unless its commit is the log's
//     trunk, one of trunk's last keep first-parent commits, or a lane job's base or rebased commit.
//   - a dependency cache goes when it was built more than deps_age ago and the lane is empty.
//     A cache in use has no mark (the verifier only stats it), and docker turns a missing mount
//     source into an empty directory, so while any job is in the lane none is removed.
//
// The files are moved aside under the lock (a rename each) and deleted after it, so a
// verification can never start between the decision and the move. trunk.git's objects are
// never pruned: workspaces and the lander's scratch repositories borrow them.

type (
	GCRequest struct {
		Apply   bool   `json:"apply,omitempty"`    // false: a dry run that says what it would free
		Keep    int    `json:"keep,omitempty"`     // baselines of trunk's last Keep commits stay; default 20
		DepsAge string `json:"deps_age,omitempty"` // dependency caches built longer ago go; default 168h
	}
	GCReport struct {
		Applied       bool     `json:"applied"`
		Refs          []string `json:"refs"`      // of landed or rejected jobs
		RefsKept      []string `json:"refs_kept"` // of jobs still in the lane
		Baselines     []string `json:"baselines"`
		BaselineBytes int64    `json:"baseline_bytes"`
		BaselinesKept []string `json:"baselines_kept"`
		Deps          []string `json:"deps"`
		DepsBytes     int64    `json:"deps_bytes"`
		DepsKept      []string `json:"deps_kept"`
		DepsSkipped   string   `json:"deps_skipped,omitempty"` // why no dependency cache was looked at
	}
)

type gcFile struct {
	path, name string // name: the commit a baseline is for, or the dependency key
	bytes      int64
	built      time.Time
}

func (s *server) gc(w http.ResponseWriter, r *http.Request) {
	if !s.humanOnly(w, r) {
		return
	}
	var req GCRequest
	if _, ok := s.decode(w, r, &req); !ok {
		return
	}
	if s.opts.FleetDir == "" {
		s.fail(w, r, http.StatusNotImplemented, errors.New("this fleetd has no .fleet directory to collect"))
		return
	}
	keep, age := req.Keep, 7*24*time.Hour
	if keep <= 0 {
		keep = 20
	}
	if req.DepsAge != "" {
		d, err := time.ParseDuration(req.DepsAge)
		if err != nil || d < 0 {
			s.fail(w, r, http.StatusBadRequest, fmt.Errorf("deps_age %q: want a duration", req.DepsAge))
			return
		}
		age = d
	}
	rep, err := s.collect(r, req.Apply, keep, age)
	if err != nil {
		s.fail(w, r, http.StatusInternalServerError, err)
		return
	}
	s.log.Info("gc", "applied", rep.Applied, "refs", len(rep.Refs), "baselines", len(rep.Baselines), "baseline_bytes", rep.BaselineBytes,
		"deps", len(rep.Deps), "deps_bytes", rep.DepsBytes, "deps_skipped", rep.DepsSkipped)
	s.reply(w, r, http.StatusOK, rep)
}

func (s *server) collect(r *http.Request, apply bool, keep int, age time.Duration) (GCReport, error) {
	ctx, dir := r.Context(), s.opts.FleetDir
	trunk := lander.TrunkRepo(dir)
	rep := GCReport{Applied: apply, Refs: []string{}, RefsKept: []string{}, Baselines: []string{}, BaselinesKept: []string{}, Deps: []string{}, DepsKept: []string{}}
	// Listed first, decided second: anything made after the listing is not a candidate at all.
	out, err := trunk.Run(ctx, "for-each-ref", "--format=%(refname)", "refs/fleet/")
	if err != nil {
		return rep, fmt.Errorf("list landing refs: %w", err)
	}
	refs := strings.Fields(out)
	var baselines []gcFile
	for _, sub := range []string{"baseline", "baseline-pending"} {
		got, err := listDir(filepath.Join(dir, "cache", sub), false)
		if err != nil {
			return rep, err
		}
		baselines = append(baselines, got...)
	}
	deps, err := listDir(filepath.Join(dir, "cache", "deps"), true)
	if err != nil {
		return rep, err
	}
	chain := map[string]bool{}
	if out, err := trunk.Run(ctx, "rev-list", "--first-parent", fmt.Sprintf("--max-count=%d", keep), "refs/heads/main"); err == nil {
		for _, c := range strings.Fields(out) {
			chain[c] = true
		}
	} else {
		return rep, fmt.Errorf("read trunk's chain: %w", err)
	}
	trash := filepath.Join(dir, "cache", fmt.Sprintf("gc-%d", time.Now().UnixNano()))
	var errs []error
	moved := 0
	move := func(path string) {
		if !apply {
			return
		}
		if err := os.MkdirAll(trash, 0o700); err != nil {
			errs = append(errs, err)
			return
		}
		if err := os.Rename(path, filepath.Join(trash, fmt.Sprintf("%d-%s", moved, filepath.Base(path)))); err != nil {
			errs = append(errs, err)
			return
		}
		moved++
	}
	now := time.Now()
	var dropRefs []string
	s.e.View(func(st *engine.State, _ time.Time, _ int64) {
		q := st.Queue
		for _, ref := range refs {
			job := ref[strings.LastIndex(ref, "/")+1:]
			if j, ok := q.Jobs[job]; ok && j.State.Terminal() && (strings.HasPrefix(ref, "refs/fleet/cand/") || strings.HasPrefix(ref, "refs/fleet/rebased/")) {
				dropRefs = append(dropRefs, ref)
			} else {
				rep.RefsKept = append(rep.RefsKept, ref)
			}
		}
		used := maps.Clone(chain)
		used[q.Trunk] = true
		for _, id := range q.Lane {
			j := q.Jobs[id]
			used[j.Base], used[j.Rebased] = true, true
		}
		for _, f := range baselines {
			if used[f.name] {
				rep.BaselinesKept = append(rep.BaselinesKept, f.name)
				continue
			}
			rep.Baselines, rep.BaselineBytes = append(rep.Baselines, f.name), rep.BaselineBytes+f.bytes
			move(f.path)
		}
		if len(q.Lane) > 0 {
			rep.DepsSkipped = fmt.Sprintf("%d job(s) in the lane: a dependency cache in use cannot be told apart, so none is removed until the lane is empty", len(q.Lane))
			return
		}
		for _, f := range deps {
			if now.Sub(f.built) <= age {
				rep.DepsKept = append(rep.DepsKept, f.name)
				continue
			}
			rep.Deps, rep.DepsBytes = append(rep.Deps, f.name), rep.DepsBytes+f.bytes
			move(f.path)
		}
	})
	rep.Refs = append(rep.Refs, dropRefs...)
	if apply {
		for _, ref := range dropRefs {
			if _, err := trunk.Run(ctx, "update-ref", "-d", ref); err != nil {
				errs = append(errs, err)
			}
		}
		errs = append(errs, os.RemoveAll(trash))
	}
	return rep, errors.Join(errs...)
}

// listDir lists a cache directory: *.json files (a baseline per commit), or directories
// (a dependency build per key). Half-written entries (*.tmp, building-*) are never listed.
func listDir(dir string, dirs bool) ([]gcFile, error) {
	entries, err := os.ReadDir(dir)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var out []gcFile
	for _, e := range entries {
		name := e.Name()
		if e.IsDir() != dirs || strings.HasPrefix(name, "building-") || (!dirs && !strings.HasSuffix(name, ".json")) {
			continue
		}
		info, err := e.Info()
		if err != nil {
			continue // removed while listing
		}
		f := gcFile{path: filepath.Join(dir, name), name: strings.TrimSuffix(name, ".json"), bytes: info.Size(), built: info.ModTime()}
		if dirs {
			f.bytes = du(f.path)
		}
		out = append(out, f)
	}
	slices.SortFunc(out, func(a, b gcFile) int { return strings.Compare(a.name, b.name) })
	return out, nil
}

func du(root string) int64 {
	var n int64
	_ = filepath.WalkDir(root, func(_ string, d fs.DirEntry, err error) error {
		if err == nil && d.Type().IsRegular() {
			if info, err := d.Info(); err == nil {
				n += info.Size()
			}
		}
		return nil
	})
	return n
}
