package api

import (
	"cmp"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io/fs"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
	"unicode/utf8"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/gitx"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
)

// The overlap warning (docs/design/0.1.0-no-idle-agents.md, part 1). Leases are shared,
// so two agents can be in one file; when their work so far would not merge, each is told
// while it can still adapt, instead of the second hearing it as a rebase_conflict.
//
// "Would not merge" is the lander's own judgment, made early: the same three-way
// merge-tree, on snapshots of the workspaces. A snapshot is the agent's whole work (its
// commits, staged, unstaged and untracked files) written as a tree into an object store
// fleetd owns, with the workspace's and trunk's objects as alternates: nothing is ever
// written into an agent's repository, and git runs with the workspace check's own config,
// so nothing the agent planted in its .git runs (wscheck.go).
//
// For a pair, landing order is simulated: A's work merged onto trunk, then B's merged onto
// that, minus the files where B's work conflicts with trunk alone (B is told those as a
// trunk overlap). One merge tells both. A workspace whose work no longer merges onto trunk
// is told so, with the landing that changed it under it.
//
// Where the agent hears it: on the reply to any fleet MCP call it makes (lease_acquire,
// lease_extend, workspace_sync, land_submit, board_intents, ...), as an "overlaps" block.
// With the optional edit hook installed it can come sooner, beside the output of the next
// tool the agent runs (Claude Code's PreToolUse additionalContext), since the hook fires on
// every shell command. The hook is never required: without it, the warning arrives on the
// agent's next fleet call, and the guarantee (scope and conflicts enforced at landing) does
// not depend on the warning at all.
//
// None of it is on a request's path. Every agent call kicks a background pass (at most one
// every overlapEvery, bounded in time, merges, bytes and git's own memory); a reply reads
// the last pass's result, and the engine records what it tells, so each overlap is told
// once per route and again only when it changes, and no more often than tellEvery. Only a
// caller that shows the warning to the model asks for it (OverlapsHeader): telling the CLI
// would spend the once on a terminal nobody reads.
//
// One overlap is one unit: the told workspace and the other workspace, or trunk. Its
// identity is that unit and the other side's colliding lines, never a label: which landing
// is named, or in which order a pass found it, is not news.

const (
	// OverlapsHeader on a request asks for overlap warnings on its reply: "call" from the
	// MCP server, "hook" from the edit hook. Its absence leaves them for a later call.
	OverlapsHeader = "X-Fleet-Overlaps"

	overlapEvery    = 5 * time.Second  // a pass starts at most this often; one look is 0.05-0.08 s on a Rich checkout (7 runs)
	overlapPassMax  = 30 * time.Second // one whole pass
	maxSnapshots    = 32               // workspaces looked at per pass
	maxPairMerges   = 16               // pairs merged per pass; the rest wait for a later pass, least recently merged first
	maxToldPerReply = 3                // overlaps on one reply; the rest come on the next
	maxOverlapFiles = 5                // files named per overlap
	maxBlocks       = 2                // conflict blocks shown per file
	maxBlockLines   = 6                // lines shown per block
	maxLineRunes    = 120              // runes shown per line
	maxLandingWalk  = 8                // landings on a file looked through to name the one that collided
	slowBackoff     = time.Minute      // a workspace or pair whose look or merge hit a bound is left out this long

	// Bytes. A file larger than maxFileBytes, or binary, cannot make a text overlap worth
	// showing: it is not staged into a snapshot, and no read of a file (base, merged, either
	// side) takes more. A snapshot stages at most maxSnapBytes (more leaves the workspace out
	// for a while). The store is emptied at the start of every pass, and a pass stops when
	// the store reaches maxStoreBytes or the volume under it falls below minFreeBytes free,
	// checked before every git step that writes. So the store never holds more than
	// maxStoreBytes plus what one step writes: one snapshot (maxSnapBytes, or what a file the
	// agent grows between our stat and git's read adds in checkTimeout; such a snapshot
	// leaves the workspace out for a while) or one merge: each object it writes is at most
	// mergeFileBytes, their number is the files both sides changed, and the merge is
	// bounded in time (checkTimeout) and memory; that step is bounded by time, not counted bytes.
	maxFileBytes   = 2 << 20
	maxSnapBytes   = 32 << 20
	maxStoreBytes  = 512 << 20
	minFreeBytes   = 2 << 30
	mergeFileBytes = 64 << 20 // one object a merge writes: past it git dies (SIGXFSZ) and the merge backs off

	// tellEvery is the least time between two tellings of one overlap (one unit, one route):
	// an overlap whose other side changes every few seconds would otherwise reach the agent on
	// every pass. maxToldPerHour caps one agent's tellings, all overlaps and routes, and one
	// overlap takes at most maxUnitPerHour of them (both routes), so one flooding agent leaves
	// room for at least two others. Ten tellings in a 30-minute task is room for a few real
	// collisions changing a few times; what is held back is counted and the count shown once,
	// on the next telling.
	tellEvery      = 2 * time.Minute
	maxToldPerHour = 20
	maxUnitPerHour = 6

	trunkSide = "(trunk)" // the other side of a trunk overlap no landing of fleet's explains
)

// bounded is git as the overlap check runs it: its output read into fleetd, any one file
// it writes (file: a look's must be above the largest index it copies, which update-index
// rewrites) and its address space are bounded, with pack windows kept small so a large
// trunk still maps (one run: a 200-commit merge on pydantic-ai, 296 MB of packs, in 1 GiB
// of address space: 82 MB resident, 1.3 s).
func bounded(r gitx.Repo, file int64) gitx.Repo {
	r.Limit = gitx.Limit{Out: 16 << 20, File: file, Mem: 1 << 30}
	return r.With("GIT_CONFIG_COUNT=2", "GIT_CONFIG_KEY_0=core.packedGitWindowSize", "GIT_CONFIG_VALUE_0=32m",
		"GIT_CONFIG_KEY_1=core.packedGitLimit", "GIT_CONFIG_VALUE_1=256m")
}

// OverlapWarning is one overlap as an agent reads it. The other agent's goal and lines are
// its own words: the whole object is marked, as the board's entries are.
type OverlapWarning struct {
	AgentWritten bool            `json:"agent_written"`
	Other        string          `json:"other"` // the agent, or "(trunk)"
	Goal         queue.AgentText `json:"goal,omitzero"`
	State        string          `json:"state"` // working, in_lane or landed
	Job          string          `json:"job,omitempty"`
	Files        []OverlapFile   `json:"files"`
	FilesMore    int             `json:"files_more,omitempty"`
	HeldBack     int             `json:"held_back,omitempty"` // earlier versions of this overlap not told (tellEvery)
	Advice       string          `json:"advice"`
}

// OverlapFile is one file both changed, and a few lines of the other side's change where
// the two collide (the other side of git's conflict block).
type OverlapFile struct {
	Path     string `json:"path"`
	Their    string `json:"their_lines"`
	LandedBy string `json:"landed_by,omitempty"` // a trunk overlap whose files several landings changed
}

// finding is one overlap a pass found for one agent's workspace.
type finding struct {
	unit       string // "told workspace ~ other workspace" or "~ (trunk)": what makes two tellings the same overlap
	other, job string
	landed     bool
	files      []OverlapFile
	raw        []string // the paths of files, as git has them
	more       int
	print      string
}

// snap is one workspace's work, as a tree in the store.
type snap struct {
	agent, ws  string
	base, tree string
	paths      []string

	merged     bool  // ontoTrunk ran
	mergeErr   error // and failed: not run again this pass
	onto       string
	trunkFiles []string // where this work conflicts with trunk alone
}

// limits are the byte bounds above; a test lowers them.
type limits struct{ file, snap, store, free int64 }

type overlapper struct {
	s     *server
	ctx   context.Context
	store string // GIT_OBJECT_DIRECTORY of the snapshots and merges
	// snapshot looks at one workspace, merge merges three trees, free reads the store's
	// volume, now is the telling limiter's clock; a test replaces them.
	snapshot func(ctx context.Context, agent, ws, tip, landed string) (*snap, error)
	merge    func(r gitx.Repo, ctx context.Context, base, ours, theirs string) (string, []string, error)
	free     func(path string) (int64, error)
	now      func() time.Time
	pairCap  int // maxPairMerges; a test lowers it
	lim      limits

	mu      sync.Mutex
	running bool
	dirty   bool
	last    time.Time
	passes  int
	tip     string // the log's trunk when the results were computed
	results map[string][]finding
	skipped map[string]int // agent -> pairs with it not merged in the last pass (cap or back-off)
	told    map[string]map[string]tellState
	hour    map[string][]telling // agent -> its tellings in the last hour
	wg      sync.WaitGroup

	// Only the pass goroutine touches these.
	slow   map[string]time.Time     // workspace or pair -> when to look or merge again, after one hit a bound
	spent  map[string]time.Duration // workspace or pair -> merge time this pass
	lastAt map[string]int           // pair -> the pass it was last merged in
	waited string                   // a trunk ref the log had not yet recorded, waited for one pass
	full   error                    // the store or its volume is full: the pass stops
}

// telling is one telling, for the hourly caps.
type telling struct {
	at   time.Time
	unit string
}

// tellState is one overlap's limiter: when it was last told, what, and the versions held back since.
type tellState struct {
	at          time.Time
	print, held string
	nHeld       int
}

func newOverlapper(s *server, ctx context.Context) *overlapper {
	o := &overlapper{s: s, ctx: ctx, store: filepath.Join(s.opts.FleetDir, "scratch", "overlap-objects"),
		results: map[string][]finding{}, skipped: map[string]int{}, told: map[string]map[string]tellState{}, hour: map[string][]telling{},
		slow: map[string]time.Time{}, lastAt: map[string]int{}}
	o.snapshot, o.merge, o.free, o.now, o.pairCap = o.look, gitx.Repo.MergeTree, freeBytes, time.Now, maxPairMerges
	o.lim = limits{file: maxFileBytes, snap: maxSnapBytes, store: maxStoreBytes, free: minFreeBytes}
	return o
}

// kick asks for a pass soon. Passes never overlap: a kick during one asks for one more.
func (o *overlapper) kick() {
	o.mu.Lock()
	defer o.mu.Unlock()
	if o.ctx.Err() != nil {
		return
	}
	if o.running {
		o.dirty = true
		return
	}
	o.running = true
	o.wg.Add(1)
	go o.loop()
}

func (o *overlapper) loop() {
	defer o.wg.Done()
	for {
		o.mu.Lock()
		wait := time.Until(o.last.Add(overlapEvery))
		o.mu.Unlock()
		if wait > 0 {
			select {
			case <-time.After(wait):
			case <-o.ctx.Done():
			}
		}
		o.mu.Lock()
		o.dirty, o.last = false, time.Now()
		o.mu.Unlock()
		if o.ctx.Err() == nil {
			o.pass(o.ctx)
		}
		o.mu.Lock()
		if !o.dirty || o.ctx.Err() != nil {
			o.running = false
			o.mu.Unlock()
			return
		}
		o.mu.Unlock()
	}
}

type pair struct{ a, b *snap }

func (p pair) key() string { return p.a.ws + "\x00" + p.b.ws }

// pass looks at every workspace of every agent with a valid token and replaces the results.
func (o *overlapper) pass(ctx context.Context) {
	ctx, cancel := context.WithTimeout(ctx, overlapPassMax)
	defer cancel()
	s := o.s
	t0 := time.Now()
	var logTip string
	var agents []string
	landed := map[string]map[string]string{}
	s.e.View(func(st *engine.State, now time.Time, _ int64) {
		logTip = st.Queue.Trunk
		for a := range st.Lease.Agents {
			if st.Lease.Tokens[a].Ended(now) == lease.TokenValid {
				agents = append(agents, a)
				landed[a] = maps.Clone(st.Queue.LastLanded(a))
			}
		}
	})
	slices.Sort(agents)
	tip, ok := s.trunkTip(ctx, logTip)
	if !ok || tip == "" {
		return
	}
	if tip != logTip && tip != o.waited {
		// The lander moved the ref and has not yet logged job_landed: one pass later the
		// landing can be named. Once per tip, so a ref the log never records still gets looked at.
		o.waited = tip
		o.mu.Lock()
		o.dirty = true
		o.mu.Unlock()
		return
	}
	for k, until := range o.slow {
		if time.Now().After(until) {
			delete(o.slow, k)
		}
	}
	o.full, o.spent = nil, map[string]time.Duration{}
	if err := o.freshStore(); err != nil {
		s.log.Warn("overlap check: store", "err", err)
		return
	}
	var snaps []*snap
	for _, a := range agents {
		wss, err := s.opts.WorkspacesOf(a)
		if err != nil {
			continue
		}
		for _, ws := range wss {
			if len(snaps) == maxSnapshots {
				s.log.Warn("overlap check: workspace cap reached, the rest are not looked at this pass", "cap", maxSnapshots)
				break
			}
			if _, ok := o.slow[ws]; ok {
				continue
			}
			before, err := o.room()
			if err != nil {
				break
			}
			t := time.Now()
			sn, err := o.snapshot(ctx, a, ws, tip, landed[a][ws])
			after := storeBytes(o.store)
			bound := ""
			switch {
			case time.Since(t) >= checkTimeout && ctx.Err() == nil:
				bound = "time"
			case errors.Is(err, errTooMuch), after-before > o.lim.snap:
				bound = "bytes"
			case errors.Is(err, gitx.ErrLimit):
				bound = "git limit"
			}
			if bound != "" {
				o.slow[ws] = time.Now().Add(slowBackoff)
				s.log.Warn("overlap check: a snapshot hit its bound; the workspace is left out for a while", "agent", a, "workspace", ws, "bound", bound, "for", slowBackoff)
			}
			if err != nil {
				if ctx.Err() == nil && !errors.Is(err, errBusy) && !errors.Is(err, errNoHistory) && bound == "" {
					s.log.Warn("overlap check: snapshot", "agent", a, "workspace", ws, "err", err)
				}
				continue
			}
			if sn != nil && len(sn.paths) > 0 {
				snaps = append(snaps, sn)
			}
		}
		if o.full != nil {
			break
		}
	}
	found := map[string]map[string]finding{} // told agent -> unit -> finding
	add := func(to string, f finding) {
		if found[to] == nil {
			found[to] = map[string]finding{}
		}
		found[to][f.unit] = f // one finding per unit per pass: the unit names both workspaces
	}
	for _, sn := range snaps {
		if o.ontoTrunk(ctx, sn, tip) != nil {
			continue
		}
		if f := o.trunkFinding(ctx, sn, tip); f != nil {
			add(sn.agent, *f)
		}
	}
	var pairs []pair
	for i, a := range snaps {
		for _, b := range snaps[i+1:] {
			if a.agent != b.agent && len(intersect(a.paths, b.paths)) > 0 { // most pairs end here, with no git
				pairs = append(pairs, pair{a, b})
			}
		}
	}
	o.mu.Lock()
	pass := o.passes
	o.passes++
	o.mu.Unlock()
	// Least recently merged first, so a pair the cap or a back-off left out comes first next
	// time, and every pair is merged within ceil(pairs/cap) passes of the ones not backed off.
	lastAt := map[string]int{}
	for _, p := range pairs {
		lastAt[p.key()] = o.lastAt[p.key()] // a pair never merged is 0: first
	}
	o.lastAt = lastAt
	slices.SortStableFunc(pairs, func(x, y pair) int {
		return cmp.Or(cmp.Compare(lastAt[x.key()], lastAt[y.key()]), cmp.Compare(x.key(), y.key()))
	})
	skipped := map[string]int{}
	merged := 0
	for _, p := range pairs {
		_, slowA := o.slow[p.a.ws]
		_, slowB := o.slow[p.b.ws]
		if _, slow := o.slow[p.key()]; slow || slowA || slowB || merged == o.pairCap || ctx.Err() != nil || o.full != nil {
			skipped[p.a.agent]++
			skipped[p.b.agent]++
			continue
		}
		merged++
		o.lastAt[p.key()] = pass + 1
		toA, toB, ok := o.pairFindings(ctx, p, tip)
		if ok {
			if toA != nil {
				add(p.a.agent, *toA)
			}
			if toB != nil {
				add(p.b.agent, *toB)
			}
		}
	}
	if len(pairs) > o.pairCap {
		s.log.Warn("overlap check: pair cap reached, the rest are merged in later passes", "pairs", len(pairs), "cap", o.pairCap)
	}
	if d := time.Since(t0); d > time.Second {
		s.log.Info("overlap check: slow pass", "seconds", d.Seconds(), "workspaces", len(snaps), "pairs", len(pairs))
	}
	if ctx.Err() != nil && o.ctx.Err() == nil {
		s.log.Warn("overlap check: the pass ran out of time; what it found so far stands", "bound", overlapPassMax)
	}
	results := map[string][]finding{}
	for to, byUnit := range found {
		for _, f := range byUnit {
			results[to] = append(results[to], f)
		}
		slices.SortFunc(results[to], func(x, y finding) int { return cmp.Compare(x.unit, y.unit) }) // no map order reaches a reply
	}
	o.mu.Lock()
	o.tip, o.results, o.skipped = logTip, results, skipped
	o.mu.Unlock()
}

// freshStore empties the store at the start of every pass: snapshots are remade each pass
// and findings keep only text, so nothing in it outlives one, a temp object a killed git
// left included.
func (o *overlapper) freshStore() error {
	if err := os.RemoveAll(o.store); err != nil {
		return err
	}
	return os.MkdirAll(o.store, 0o755)
}

// room is the store's size if it may take one more git step that writes. When the store
// has reached its bound or its volume is nearly full, it says so in the log once and the
// pass stops: nothing else in fleetd writes there, and nothing else waits on a pass.
func (o *overlapper) room() (int64, error) {
	if o.full != nil {
		return 0, o.full
	}
	used := storeBytes(o.store)
	if used >= o.lim.store {
		o.full = fmt.Errorf("the store holds %d bytes, its bound is %d", used, o.lim.store)
	} else if free, err := o.free(o.store); err == nil && free < o.lim.free {
		o.full = fmt.Errorf("the store's volume has %d bytes free, under the %d the pass keeps", free, o.lim.free)
	}
	if o.full != nil {
		o.s.log.Warn("overlap check: the pass stops: no room for the store", "err", o.full)
	}
	return used, o.full
}

// storeBytes is what the store holds now, temp files included.
func storeBytes(dir string) int64 {
	var n int64
	_ = filepath.WalkDir(dir, func(_ string, d fs.DirEntry, err error) error {
		if err == nil && !d.IsDir() {
			if fi, err := d.Info(); err == nil {
				n += fi.Size()
			}
		}
		return nil
	})
	return n
}

func freeBytes(path string) (int64, error) {
	var st syscall.Statfs_t
	if err := syscall.Statfs(path, &st); err != nil {
		return 0, err
	}
	return int64(st.Bavail) * int64(st.Bsize), nil //nolint:unconvert // Bsize's type differs by platform
}

var (
	errBusy      = errors.New("a rebase, merge or conflict is in progress in the workspace")
	errNoHistory = errors.New("the workspace's work has no history in common with trunk")
	errTooMuch   = errors.New("the workspace's changed files are over the bytes one snapshot may stage")
)

// look snapshots one workspace. A workspace in the middle of a rebase or merge, or with
// unmerged entries, is skipped: its files hold markers, which are not anybody's work. So
// is one with no history in common with trunk: there is no base to merge it from.
func (o *overlapper) look(ctx context.Context, agent, ws, tip, landed string) (*snap, error) {
	c := o.s.check
	if err := plainCheckout(ws); err != nil {
		return nil, err
	}
	for _, f := range []string{"rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD"} {
		if _, err := os.Lstat(filepath.Join(ws, ".git", f)); err == nil {
			return nil, errBusy
		}
	}
	ctx, cancel := context.WithTimeout(ctx, checkTimeout)
	defer cancel()
	index, done, err := c.copyIndex(ws)
	if err != nil {
		return nil, err
	}
	defer done()
	r := bounded(c.repo(ws, index).With("GIT_OBJECT_DIRECTORY="+o.store,
		"GIT_ALTERNATE_OBJECT_DIRECTORIES="+filepath.Join(ws, ".git", "objects")+":"+c.trunk), maxIndexBytes+16<<20)
	head, err := c.head(ctx, ws)
	if err != nil || head == "" {
		return nil, err
	}
	if out, err := r.Run(ctx, "ls-files", "--unmerged"); err != nil {
		return nil, err
	} else if out != "" {
		return nil, errBusy
	}
	base := c.base(ctx, r, head, tip, landed)
	if base == head && head != landed && tip != "" {
		if _, err := r.Run(ctx, "merge-base", head, tip); err != nil { // c.base fell back to HEAD: an orphan
			return nil, errNoHistory
		}
	}
	// Not `git add -A`: it runs git status inside a nested repository with that repository's
	// own config (a planted core.fsmonitor fires; the test plants one). The paths come from
	// the same commands as the out-of-lease check, which never enter one, and update-index
	// stages exactly those; a directory (a nested repository) is left as the index has it,
	// and so is a file over the per-file bound (it cannot make a text overlap).
	var stage []string
	for _, args := range [][]string{
		{"diff", "--no-ext-diff", "--no-renames", "--ignore-submodules=all", "--name-only", "-z", base},             // the worktree against the base
		{"diff", "--no-ext-diff", "--no-renames", "--ignore-submodules=all", "--name-only", "-z", "--cached", head}, // what the index holds that HEAD does not
		{"-c", "core.excludesFile=" + filepath.Join(ws, ".git", "info", "exclude"), "ls-files", "--others", "--exclude-standard", "-z"},
	} {
		got, err := names(ctx, r, args...)
		if err != nil {
			return nil, err
		}
		stage = append(stage, got...)
	}
	slices.Sort(stage)
	var in strings.Builder
	var total int64
	for _, p := range slices.Compact(stage) {
		if fi, err := os.Lstat(filepath.Join(ws, p)); err == nil {
			if fi.IsDir() || fi.Size() > o.lim.file {
				continue
			}
			if total += fi.Size(); total > o.lim.snap {
				return nil, errTooMuch
			}
		}
		in.WriteString(p + "\x00")
	}
	if _, err := r.RunInput(ctx, []byte(in.String()), "update-index", "--add", "--remove", "-z", "--stdin"); err != nil {
		return nil, err
	}
	tree, err := r.Run(ctx, "write-tree")
	if err != nil {
		return nil, err
	}
	paths, err := diffNames(ctx, r, base, tree)
	if err != nil {
		return nil, err
	}
	slices.Sort(paths) // intersect searches them
	return &snap{agent: agent, ws: ws, base: base, tree: tree, paths: paths}, nil
}

// repoFor reads and writes in the store, seeing the objects of the given workspaces and trunk.
func (o *overlapper) repoFor(sns ...*snap) gitx.Repo {
	alt := []string{}
	for _, sn := range sns {
		alt = append(alt, filepath.Join(sn.ws, ".git", "objects"))
	}
	alt = append(alt, o.s.check.trunk)
	return bounded(gitx.Repo{Dir: o.store, Env: []string{"GIT_DIR=" + o.s.check.gitDir, "GIT_OBJECT_DIRECTORY=" + o.store,
		"GIT_ALTERNATE_OBJECT_DIRECTORIES=" + strings.Join(alt, ":"), "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_ATTR_NOSYSTEM=1"}}, mergeFileBytes)
}

// mergeIn is every merge of the check: made only when the store has room, and bounded in
// time per workspace or pair (blame) and pass, merges onto trunk and those naming a landing
// together: a workspace whose merges fail (git's limits) or add up to checkTimeout in a pass
// is left out for a while, as a slow snapshot is, and merges no more this pass, so one
// agent's slow merges cannot use up every pass. The pass's own deadline blames nobody.
func (o *overlapper) mergeIn(ctx context.Context, r gitx.Repo, blame, base, ours, theirs string) (string, []string, error) {
	if _, slow := o.slow[blame]; slow {
		return "", nil, errBackedOff
	}
	if _, err := o.room(); err != nil {
		return "", nil, err
	}
	mctx, cancel := context.WithTimeout(ctx, checkTimeout-o.spent[blame])
	defer cancel()
	t := time.Now()
	tree, conflicts, err := o.merge(r, mctx, base, ours, theirs)
	o.spent[blame] += time.Since(t)
	if ctx.Err() == nil && (err != nil || o.spent[blame] >= checkTimeout) {
		o.slow[blame] = time.Now().Add(slowBackoff)
		o.s.log.Warn("overlap check: merges failed or hit their time bound; left out for a while", "of", strings.ReplaceAll(blame, "\x00", " + "),
			"seconds", o.spent[blame].Seconds(), "for", slowBackoff, "err", err)
	}
	return tree, conflicts, err
}

var errBackedOff = errors.New("left out for a while: its merges hit a bound")

// ontoTrunk merges the work onto trunk's tip, as landing would: onto is the result, and
// trunkFiles where it does not merge. Once per pass, failed or not.
func (o *overlapper) ontoTrunk(ctx context.Context, sn *snap, tip string) error {
	if sn.merged {
		return sn.mergeErr
	}
	sn.merged = true
	if sn.base == tip {
		sn.onto = sn.tree
		return nil
	}
	sn.onto, sn.trunkFiles, sn.mergeErr = o.mergeIn(ctx, o.repoFor(sn), sn.ws, sn.base, tip, sn.tree)
	return sn.mergeErr
}

// trunkFinding tells an agent whose work no longer merges onto trunk where, with the
// landings that changed those lines under it. One finding per workspace, whichever and
// however many landings: the landing is a label, not part of what makes it news.
func (o *overlapper) trunkFinding(ctx context.Context, sn *snap, tip string) *finding {
	if len(sn.trunkFiles) == 0 {
		return nil
	}
	r := o.repoFor(sn)
	f := o.describe(ctx, r, sn.onto, sn.trunkFiles, true, sn.base) // ours, above =======, is trunk's side
	f.unit, f.landed = sn.ws+" ~ "+trunkSide, true
	type who struct{ agent, job string }
	var ws []who
	for _, p := range f.raw {
		ws = append(ws, o.collidedWith(ctx, r, sn, tip, p))
	}
	f.other, f.job = ws[0].agent, ws[0].job
	if slices.ContainsFunc(ws, func(w who) bool { return w.agent != f.other }) {
		f.other = trunkSide
	}
	if slices.ContainsFunc(ws, func(w who) bool { return w.job != f.job }) {
		f.job = ""
		for i, w := range ws {
			f.files[i].LandedBy = trunkSide
			if w.job != "" {
				f.files[i].LandedBy = fmt.Sprintf("%s (job %s)", w.agent, w.job)
			}
		}
	}
	f.print = fingerprint(f)
	return &f
}

// collidedWith names the landing that made the work stop merging on file f: of the newest
// landings that touched f, the newest whose parent the work still merges onto there. Not
// simply the newest: a landing elsewhere in the file since would take the blame. "(trunk)"
// when no landing of fleet's in sight explains it. A label only: it never makes news.
func (o *overlapper) collidedWith(ctx context.Context, r gitx.Repo, sn *snap, tip, f string) (who struct{ agent, job string }) {
	who.agent = trunkSide
	ls, _ := r.LandingsOn(ctx, sn.base, tip, f, maxLandingWalk)
	for _, l := range ls {
		_, conflicts, err := o.mergeIn(ctx, r, sn.ws, sn.base, l.SHA+"^", sn.tree)
		if err != nil {
			return who
		}
		if slices.Contains(conflicts, f) {
			continue // the collision is older than this landing
		}
		o.s.e.View(func(st *engine.State, _ time.Time, _ int64) {
			if j, ok := st.Queue.Jobs[l.Job]; ok && j.New == l.SHA { // a trailer counts only on the commit its job landed
				who.agent, who.job = j.Agent, j.ID
			}
		})
		return who
	}
	return who
}

// pairFindings merges b's work onto a's-on-trunk (or the other way round when a does not
// merge onto trunk) and tells each side what the other changed where they collide.
func (o *overlapper) pairFindings(ctx context.Context, p pair, tip string) (toA, toB *finding, ok bool) {
	a, b := p.a, p.b
	if o.ontoTrunk(ctx, a, tip) != nil || o.ontoTrunk(ctx, b, tip) != nil {
		return nil, nil, false
	}
	first, second := a, b
	if len(a.trunkFiles) > 0 {
		if len(b.trunkFiles) > 0 {
			return nil, nil, false // neither lands as it is: each has its trunk overlap
		}
		first, second = b, a
	}
	r := o.repoFor(a, b)
	merged, conflicts, err := o.mergeIn(ctx, r, p.key(), second.base, first.onto, second.tree)
	if err != nil {
		return nil, nil, false
	}
	shared := intersect(first.paths, second.paths)
	var files []string
	for _, f := range conflicts {
		if slices.Contains(shared, f) && !slices.Contains(second.trunkFiles, f) {
			files = append(files, f)
		}
	}
	if len(files) == 0 {
		return nil, nil, true
	}
	toFirst := o.describe(ctx, r, merged, files, false, second.base) // theirs, below =======, is the second's work
	toFirst.other, toFirst.unit = second.agent, first.ws+" ~ "+second.ws
	toFirst.print = fingerprint(toFirst)
	toSecond := o.describe(ctx, r, merged, files, true, tip) // ours is the first's work on trunk
	toSecond.other, toSecond.unit = first.agent, second.ws+" ~ "+first.ws
	toSecond.print = fingerprint(toSecond)
	if first == a {
		return &toFirst, &toSecond, true
	}
	return &toSecond, &toFirst, true
}

// describe reads each conflicting file of a merged tree and keeps one side of its
// conflict blocks: ours (above =======) or theirs (below). What is shown is cut. The
// print is that side's own lines, the ones the file at base does not have: a block that
// grows because the told agent widened its own edit pulls in only lines base has, so it
// is not news; a new line of the other side's is.
func (o *overlapper) describe(ctx context.Context, r gitx.Repo, tree string, files []string, ours bool, base string) finding {
	var f finding
	files = slices.Sorted(slices.Values(files))
	if len(files) > maxOverlapFiles {
		files, f.more = files[:maxOverlapFiles], len(files)-maxOverlapFiles
	}
	for _, p := range files {
		text := "(no conflict block: the file was added, deleted or renamed on one side)"
		full := ""
		if blob, err := o.blob(ctx, r, tree+":"+p); errors.Is(err, errTooLarge) {
			text = "(too large to show)"
		} else if err == nil {
			if sides := conflictSides(blob, ours); len(sides) > 0 {
				full = o.ownLines(ctx, r, base, p, sides)
				text = showSides(sides)
			}
		}
		f.files = append(f.files, OverlapFile{Path: clean(p, 300), Their: text})
		f.raw = append(f.raw, p)
		f.print += p + "\x00" + full + "\x01"
	}
	return f
}

var errTooLarge = errors.New("the file is over the bytes the overlap check reads")

// blob is every read of a file's content by the check: its size is asked first, and a file
// over the per-file bound is not read.
func (o *overlapper) blob(ctx context.Context, r gitx.Repo, spec string) (string, error) {
	size, err := r.Run(ctx, "cat-file", "-s", spec)
	if err != nil {
		return "", err
	}
	if n, err := strconv.ParseInt(size, 10, 64); err != nil || n > o.lim.file {
		return "", errTooLarge
	}
	return r.Run(ctx, "cat-file", "blob", spec)
}

// ownLines is the lines of the sides that the file at base does not have.
func (o *overlapper) ownLines(ctx context.Context, r gitx.Repo, base, path string, sides []string) string {
	had := map[string]bool{}
	if blob, err := o.blob(ctx, r, base+":"+path); err == nil {
		for l := range strings.SplitSeq(blob, "\n") {
			had[l] = true
		}
	}
	var b strings.Builder
	for _, s := range sides {
		for l := range strings.SplitSeq(s, "\n") {
			if !had[l] {
				b.WriteString(l + "\n")
			}
		}
		b.WriteByte(0)
	}
	return b.String()
}

// conflictSides returns, per conflict block, the lines on one side of it.
func conflictSides(text string, ours bool) []string {
	var out []string
	var cur []string
	in := 0 // 0 outside, 1 ours, 2 base (diff3), 3 theirs
	for line := range strings.SplitSeq(text, "\n") {
		switch {
		case strings.HasPrefix(line, "<<<<<<<") && in == 0:
			in, cur = 1, nil
		case strings.HasPrefix(line, "|||||||") && in == 1:
			in = 2
		case line == "=======" && (in == 1 || in == 2):
			in = 3
		case strings.HasPrefix(line, ">>>>>>>") && in == 3:
			out = append(out, strings.Join(cur, "\n"))
			in = 0
		case in == 1 && ours, in == 3 && !ours:
			cur = append(cur, line)
		}
	}
	return out
}

// showSides cuts the blocks to what a model needs to see: a few lines of each.
func showSides(sides []string) string {
	var b strings.Builder
	for i, s := range sides {
		if i == maxBlocks {
			fmt.Fprintf(&b, "\n... %d more block(s)", len(sides)-maxBlocks)
			break
		}
		if i > 0 {
			b.WriteString("\n...\n")
		}
		if s == "" {
			b.WriteString("(these lines removed)")
			continue
		}
		lines := strings.Split(s, "\n")
		for j, l := range lines {
			if j == maxBlockLines {
				fmt.Fprintf(&b, "\n... %d more line(s)", len(lines)-maxBlockLines)
				break
			}
			if j > 0 {
				b.WriteByte('\n')
			}
			b.WriteString(clean(l, maxLineRunes))
		}
	}
	return b.String()
}

// clean cuts s to n runes and replaces what is not printable text (invalid UTF-8, control
// characters but tab and newline, DEL): it travels in a header, and a model reads it.
func clean(s string, n int) string {
	var b strings.Builder
	i := 0
	for _, r := range s {
		if i == n {
			b.WriteString("...")
			break
		}
		i++
		if r == utf8.RuneError || (r < 0x20 && r != '\t' && r != '\n') || r == 0x7f {
			r = '?'
		}
		b.WriteRune(r)
	}
	return b.String()
}

// fingerprint is what makes a telling news: the unit and the other side's own colliding
// lines. Never a label (the other agent's name, the landing's job): those may change
// while the collision does not.
func fingerprint(f finding) string {
	h := sha256.New()
	_, _ = fmt.Fprintf(h, "%s\x00%s\x00%t\x00%d", f.unit, f.print, f.landed, f.more) // a hash never fails a write
	return hex.EncodeToString(h.Sum(nil))[:16]
}

func intersect(a, b []string) []string {
	var out []string
	for _, p := range a {
		if _, ok := slices.BinarySearch(b, p); ok {
			out = append(out, p)
		}
	}
	return out
}

// tellKey is the told state's key of one overlap on one route: the hook and the MCP reply
// each tell it once, because fleetd cannot see whether a client showed the hook's context
// to the model.
func tellKey(unit, via string) string { return via + ": " + unit }

// overlapsFor is what a reply to agent carries: the last pass's findings it has not been
// told on this route, recorded as told. No git: a map read, a View, and an append per
// overlap told. Findings from before trunk last moved are dropped: a landing may have
// settled them. One overlap is told again at most every tellEvery, and an agent at most
// maxToldPerHour times an hour; what that holds back is counted and the count told once.
func (o *overlapper) overlapsFor(ctx context.Context, agent, via string) ([]OverlapWarning, int) {
	o.kick()
	o.mu.Lock()
	tip, mine := o.tip, o.results[agent]
	o.mu.Unlock()
	if len(mine) == 0 {
		return nil, 0
	}
	type told struct {
		f   finding
		key string
		w   OverlapWarning
	}
	var fresh []told
	o.s.e.View(func(st *engine.State, now time.Time, _ int64) {
		if st.Queue.Trunk != tip {
			return
		}
		for _, f := range mine {
			key := tellKey(f.unit, via)
			if st.Lease.Overlaps[agent][key] == f.print {
				continue
			}
			fresh = append(fresh, told{f, key, o.warning(st, now, f)})
		}
	})
	if len(fresh) == 0 {
		return nil, 0
	}
	now := o.now()
	var send []told
	more := 0
	o.mu.Lock()
	hour := slices.DeleteFunc(o.hour[agent], func(t telling) bool { return now.Sub(t.at) >= time.Hour })
	if o.told[agent] == nil {
		o.told[agent] = map[string]tellState{}
	}
	for _, t := range fresh {
		ts := o.told[agent][t.key]
		switch {
		case len(send) == maxToldPerReply:
			more++
			continue
		case !ts.at.IsZero() && now.Sub(ts.at) < tellEvery || len(hour) >= maxToldPerHour ||
			len(slices.DeleteFunc(slices.Clone(hour), func(x telling) bool { return x.unit != t.f.unit })) >= maxUnitPerHour:
			if t.f.print != ts.print && t.f.print != ts.held { // a version not told and not yet counted
				ts.held, ts.nHeld = t.f.print, ts.nHeld+1
			}
			o.told[agent][t.key] = ts
			continue
		}
		t.w.HeldBack = ts.nHeld
		if ts.held == t.f.print {
			t.w.HeldBack-- // this version is the one told now
		}
		o.told[agent][t.key] = tellState{at: now, print: t.f.print}
		hour = append(hour, telling{now, t.f.unit})
		send = append(send, t)
	}
	o.hour[agent] = hour
	o.mu.Unlock()
	var out []OverlapWarning
	for _, t := range send {
		var paths []string
		for _, f := range t.f.files {
			paths = append(paths, f.Path)
		}
		note := lease.OverlapNote{Other: t.f.other, Files: paths, Job: t.f.job, Landed: t.f.landed, Via: via, Print: t.f.print, Key: t.key}
		if !t.f.landed {
			note.Job = t.w.Job
		}
		res, err := o.s.e.Do(ctx, engine.NewKey(), lease.WarnOverlap{Agent: agent, OverlapNote: note}, 0)
		if err != nil {
			if ctx.Err() == nil {
				o.s.log.Warn("record overlap warning", "agent", agent, "err", err)
			}
			continue
		}
		if len(res.EventIDs) > 0 { // a concurrent call of the same agent told it first
			out = append(out, t.w)
		}
	}
	return out, more
}

// warning is the agent-facing form of a finding, with the other side's state as it is now.
func (o *overlapper) warning(st *engine.State, now time.Time, f finding) OverlapWarning {
	w := OverlapWarning{AgentWritten: true, Other: f.other, Files: f.files, FilesMore: f.more, Job: f.job, State: "working"}
	var goal string
	if f.landed {
		w.State = "landed"
		if j, ok := st.Queue.Jobs[f.job]; ok {
			goal = st.Lease.Leases[j.LeaseID].Goal
		}
	} else {
		for _, id := range st.Queue.Lane {
			if j := st.Queue.Jobs[id]; j.Agent == f.other {
				w.State, w.Job, goal = "in_lane", j.ID, st.Lease.Leases[j.LeaseID].Goal
				break
			}
		}
		if goal == "" {
			for _, l := range st.Lease.LiveOf(f.other, now) {
				for _, file := range f.files {
					if l.Covers(file.Path) {
						goal = l.Goal
					}
				}
			}
		}
	}
	if goal != "" {
		w.Goal = queue.AgentText{AgentWritten: true, Text: clean(goal, queue.MaxGoalRunes)}
	}
	who := f.other
	switch w.State {
	case "landed":
		switch {
		case f.job != "":
			who = fmt.Sprintf("%s's change (job %s)", f.other, f.job)
		case f.other != trunkSide:
			who = fmt.Sprintf("%s's changes (landed_by on each file)", f.other)
		case slices.ContainsFunc(f.files, func(x OverlapFile) bool { return x.LandedBy != "" }):
			who = "Changes on trunk (landed_by on each file)"
		default:
			who = "A change on trunk"
		}
		w.Advice = who + " landed on these lines, so your work no longer merges onto trunk and land_submit would be rejected rebase_conflict. Commit, call workspace_sync now and resolve them so both changes hold."
	case "in_lane":
		w.Advice = fmt.Sprintf("%s's change to these lines is in the landing lane (job %s) and will likely land first. Keep your edit clear of their_lines if your task allows; otherwise expect to resolve a conflict when you land.", who, w.Job)
	default:
		w.Advice = fmt.Sprintf("%s is changing the same lines (their_lines). Keep your edit clear of them if your task allows; otherwise whichever of you lands second resolves a conflict.", who)
	}
	return w
}
