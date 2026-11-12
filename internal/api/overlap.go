package api

import (
	"cmp"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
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
// every overlapEvery, bounded in time and in merges); a reply reads the last pass's
// result, and the engine records what it tells, so each overlap is told once and again
// only when it changes. Only a caller that shows the warning to the model asks for it
// (OverlapsHeader): telling the CLI would spend the once on a terminal nobody reads.

const (
	// OverlapsHeader on a request asks for overlap warnings on its reply: "call" from the
	// MCP server, "hook" from the edit hook. Its absence leaves them for a later call.
	OverlapsHeader = "X-Fleet-Overlaps"

	overlapEvery    = 5 * time.Second  // a pass starts at most this often; one look is 0.05-0.08 s on a Rich checkout (7 runs)
	overlapPassMax  = 30 * time.Second // one whole pass
	maxSnapshots    = 32               // workspaces looked at per pass
	maxPairMerges   = 16               // pairs merged per pass; the rest wait for a later pass, in turn
	maxToldPerReply = 3                // overlaps on one reply; the rest come on the next
	maxOverlapFiles = 5                // files named per overlap
	maxBlocks       = 2                // conflict blocks shown per file
	maxBlockLines   = 6                // lines shown per block
	maxLineRunes    = 120              // runes shown per line
	maxMergedBytes  = 2 << 20          // a merged file larger than this is named, not read
	storePasses     = 200              // the snapshot store is emptied every this many passes
	slowBackoff     = time.Minute      // a workspace whose snapshot hit its bound is left out this long

	trunkSide = "(trunk)" // the other side of a trunk overlap no landing of fleet's explains
)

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
	Advice       string          `json:"advice"`
}

// OverlapFile is one file both changed, and a few lines of the other side's change where
// the two collide (the other side of git's conflict block).
type OverlapFile struct {
	Path  string `json:"path"`
	Their string `json:"their_lines"`
}

// finding is one overlap a pass found for one agent.
type finding struct {
	other, job string
	landed     bool
	files      []OverlapFile
	more       int
	print      string
}

// snap is one workspace's work, as a tree in the store.
type snap struct {
	agent, ws  string
	base, tree string
	paths      []string

	merged     bool // ontoTrunk was computed
	onto       string
	trunkFiles []string // where this work conflicts with trunk alone
}

type overlapper struct {
	s     *server
	ctx   context.Context
	store string // GIT_OBJECT_DIRECTORY of the snapshots and merges
	// snapshot looks at one workspace; a test replaces it with a slow one.
	snapshot func(ctx context.Context, agent, ws, tip, landed string) (*snap, error)
	pairCap  int // maxPairMerges; a test lowers it

	mu      sync.Mutex
	running bool
	dirty   bool
	last    time.Time
	passes  int
	tip     string // the log's trunk when the results were computed
	results map[string][]finding
	skipped map[string]int       // agent -> pairs with it not merged in the last pass (the cap)
	slow    map[string]time.Time // workspace -> when to look at it again, after a snapshot hit its bound
	wg      sync.WaitGroup
}

func newOverlapper(s *server, ctx context.Context) *overlapper {
	o := &overlapper{s: s, ctx: ctx, store: filepath.Join(s.opts.FleetDir, "scratch", "overlap-objects"), results: map[string][]finding{}, skipped: map[string]int{}, slow: map[string]time.Time{}}
	o.snapshot, o.pairCap = o.look, maxPairMerges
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
			if time.Now().Before(o.slow[ws]) { // only this goroutine touches slow
				continue
			}
			t := time.Now()
			sn, err := o.snapshot(ctx, a, ws, tip, landed[a][ws])
			if time.Since(t) >= checkTimeout && ctx.Err() == nil {
				o.slow[ws] = time.Now().Add(slowBackoff)
				s.log.Warn("overlap check: a snapshot hit its bound; the workspace is left out for a while", "agent", a, "workspace", ws, "bound", checkTimeout, "for", slowBackoff)
			}
			if err != nil {
				if ctx.Err() == nil && !errors.Is(err, errBusy) {
					s.log.Warn("overlap check: snapshot", "agent", a, "workspace", ws, "err", err)
				}
				continue
			}
			if sn != nil && len(sn.paths) > 0 {
				snaps = append(snaps, sn)
			}
		}
	}
	found := map[string]map[string]finding{} // told agent -> other side -> finding
	add := func(to string, f finding) {
		if found[to] == nil {
			found[to] = map[string]finding{}
		}
		if old, ok := found[to][f.other]; !ok || f.landed && !old.landed { // a landing says more than work in progress
			found[to][f.other] = f
		}
	}
	for _, sn := range snaps {
		if err := o.ontoTrunk(ctx, sn, tip); err != nil {
			continue
		}
		for _, f := range o.trunkFindings(ctx, sn, tip) {
			add(sn.agent, f)
		}
	}
	type pair struct{ a, b *snap }
	var pairs []pair
	for i, a := range snaps {
		for _, b := range snaps[i+1:] {
			if a.agent != b.agent && len(intersect(a.paths, b.paths)) > 0 { // most pairs end here, with no git
				pairs = append(pairs, pair{a, b})
			}
		}
	}
	skipped := map[string]int{}
	o.mu.Lock()
	start := o.passes * o.pairCap
	o.passes++
	o.mu.Unlock()
	for k := range pairs {
		p := pairs[(start+k)%len(pairs)] // in turn, so a capped pair is merged in a later pass
		if k >= o.pairCap {
			skipped[p.a.agent]++
			skipped[p.b.agent]++
			continue
		}
		toA, toB, ok := o.pairFindings(ctx, p.a, p.b, tip)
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
	for to, byOther := range found {
		for _, f := range byOther {
			results[to] = append(results[to], f)
		}
		slices.SortFunc(results[to], func(x, y finding) int { return cmp.Compare(x.other, y.other) })
	}
	o.mu.Lock()
	o.tip, o.results, o.skipped = logTip, results, skipped
	o.mu.Unlock()
}

// freshStore makes the store, emptying it every storePasses passes: snapshots are
// remade each pass, so nothing in it outlives one.
func (o *overlapper) freshStore() error {
	o.mu.Lock()
	wipe := o.passes%storePasses == 0
	o.mu.Unlock()
	if wipe {
		if err := os.RemoveAll(o.store); err != nil {
			return err
		}
	}
	return os.MkdirAll(o.store, 0o755)
}

var errBusy = errors.New("a rebase, merge or conflict is in progress in the workspace")

// look snapshots one workspace. A workspace in the middle of a rebase or merge, or with
// unmerged entries, is skipped: its files hold markers, which are not anybody's work.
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
	r := c.repo(ws, index).With("GIT_OBJECT_DIRECTORY="+o.store,
		"GIT_ALTERNATE_OBJECT_DIRECTORIES="+filepath.Join(ws, ".git", "objects")+":"+c.trunk)
	head, err := c.head(ctx, ws)
	if err != nil || head == "" {
		return nil, err
	}
	if out, err := r.Run(ctx, "ls-files", "--unmerged"); err != nil {
		return nil, err
	} else if out != "" {
		return nil, errBusy
	}
	// Not `git add -A`: it runs git status inside a nested repository with that repository's
	// own config (a planted core.fsmonitor fires; the test plants one). The paths come from
	// the same commands as the out-of-lease check, which never enter one, and update-index
	// stages exactly those; a directory (a nested repository) is left as the index has it.
	base := c.base(ctx, r, head, tip, landed)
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
	for _, p := range slices.Compact(stage) {
		if fi, err := os.Lstat(filepath.Join(ws, p)); err == nil && fi.IsDir() {
			continue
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
	return gitx.Repo{Dir: o.store, Env: []string{"GIT_DIR=" + o.s.check.gitDir, "GIT_OBJECT_DIRECTORY=" + o.store,
		"GIT_ALTERNATE_OBJECT_DIRECTORIES=" + strings.Join(alt, ":"), "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_ATTR_NOSYSTEM=1"}}
}

// ontoTrunk merges the work onto trunk's tip, as landing would: onto is the result, and
// trunkFiles where it does not merge.
func (o *overlapper) ontoTrunk(ctx context.Context, sn *snap, tip string) error {
	if sn.merged {
		return nil
	}
	if sn.base == tip {
		sn.merged, sn.onto = true, sn.tree
		return nil
	}
	mctx, cancel := context.WithTimeout(ctx, checkTimeout)
	defer cancel()
	onto, conflicts, err := o.repoFor(sn).MergeTree(mctx, sn.base, tip, sn.tree)
	if err != nil {
		return err
	}
	sn.merged, sn.onto, sn.trunkFiles = true, onto, conflicts
	return nil
}

// trunkFindings tells an agent whose work no longer merges onto trunk which landings
// changed those lines under it, grouped by the landing's agent.
func (o *overlapper) trunkFindings(ctx context.Context, sn *snap, tip string) []finding {
	if len(sn.trunkFiles) == 0 {
		return nil
	}
	r := o.repoFor(sn)
	byWho := map[struct{ agent, job string }][]string{}
	for i, f := range sn.trunkFiles {
		who := struct{ agent, job string }{agent: trunkSide}
		if i < maxOverlapFiles {
			who = o.collidedWith(ctx, r, sn, tip, f)
		}
		byWho[who] = append(byWho[who], f)
	}
	var out []finding
	for who, files := range byWho {
		f := o.describe(ctx, r, sn.onto, files, true, sn.base) // ours, above =======, is trunk's side
		f.other, f.job, f.landed = who.agent, who.job, true
		f.print = fingerprint(f)
		out = append(out, f)
	}
	return out
}

// collidedWith names the landing that made the work stop merging on file f: of the newest
// few landings that touched f, the newest whose parent the work still merges onto there.
// Not simply the newest: a landing elsewhere in the file since would take the blame, and
// the agent would be told again about the same collision. "(trunk)" when no landing of
// fleet's in sight explains it.
func (o *overlapper) collidedWith(ctx context.Context, r gitx.Repo, sn *snap, tip, f string) (who struct{ agent, job string }) {
	who.agent = trunkSide
	ls, _ := r.LandingsOn(ctx, sn.base, tip, f, 3)
	for _, l := range ls {
		mctx, cancel := context.WithTimeout(ctx, checkTimeout)
		_, conflicts, err := r.MergeTree(mctx, sn.base, l.SHA+"^", sn.tree)
		cancel()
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
func (o *overlapper) pairFindings(ctx context.Context, a, b *snap, tip string) (toA, toB *finding, ok bool) {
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
	mctx, cancel := context.WithTimeout(ctx, checkTimeout)
	defer cancel()
	r := o.repoFor(a, b)
	merged, conflicts, err := r.MergeTree(mctx, second.base, first.onto, second.tree)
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
	toFirst.other = second.agent
	toFirst.print = fingerprint(toFirst)
	toSecond := o.describe(ctx, r, merged, files, true, tip) // ours is the first's work on trunk
	toSecond.other = first.agent
	toSecond.print = fingerprint(toSecond)
	if first == a {
		return &toFirst, &toSecond, true
	}
	return &toSecond, &toFirst, true
}

// describe reads each conflicting file of a merged tree and keeps one side of its
// conflict blocks: ours (above =======) or theirs (below). What is shown is cut. The
// fingerprint is that side's own lines, the ones the file at base does not have: a block
// that grows because the told agent widened its own edit pulls in only lines base has,
// so it is not news; a new line of the other side's is.
func (o *overlapper) describe(ctx context.Context, r gitx.Repo, tree string, files []string, ours bool, base string) finding {
	var f finding
	slices.Sort(files)
	if len(files) > maxOverlapFiles {
		files, f.more = files[:maxOverlapFiles], len(files)-maxOverlapFiles
	}
	for _, p := range files {
		text := "(no conflict block: the file was added, deleted or renamed on one side)"
		full := ""
		if size, err := r.Run(ctx, "cat-file", "-s", tree+":"+p); err == nil {
			if n, _ := strconv.Atoi(size); n > maxMergedBytes {
				text = "(too large to show)"
			} else if blob, err := r.Run(ctx, "cat-file", "blob", tree+":"+p); err == nil {
				if sides := conflictSides(blob, ours); len(sides) > 0 {
					full = ownLines(ctx, r, base, p, sides)
					text = showSides(sides)
				}
			}
		}
		f.files = append(f.files, OverlapFile{Path: clean(p, 300), Their: text})
		f.print += p + "\x00" + full + "\x01"
	}
	return f
}

// ownLines is the lines of the sides that the file at base does not have.
func ownLines(ctx context.Context, r gitx.Repo, base, path string, sides []string) string {
	had := map[string]bool{}
	if blob, err := r.Run(ctx, "cat-file", "blob", base+":"+path); err == nil {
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

func fingerprint(f finding) string {
	h := sha256.New()
	_, _ = fmt.Fprintf(h, "%s\x00%s\x00%t\x00%s\x00%d", f.other, f.print, f.landed, f.job, f.more) // a hash never fails a write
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

// overlapsFor is what a reply to agent carries: the last pass's findings it has not been
// told, recorded as told. No git: a map read, a View, and an append per overlap told.
// Findings from before trunk last moved are dropped: a landing may have settled them.
func (o *overlapper) overlapsFor(ctx context.Context, agent, via string) ([]OverlapWarning, int) {
	o.kick()
	o.mu.Lock()
	tip, mine := o.tip, o.results[agent]
	o.mu.Unlock()
	if len(mine) == 0 {
		return nil, 0
	}
	type told struct {
		f finding
		w OverlapWarning
	}
	var fresh []told
	o.s.e.View(func(st *engine.State, now time.Time, _ int64) {
		if st.Queue.Trunk != tip {
			return
		}
		for _, f := range mine {
			if st.Lease.Overlaps[agent][f.other] == f.print {
				continue
			}
			fresh = append(fresh, told{f, o.warning(st, now, f)})
		}
	})
	var out []OverlapWarning
	more := 0
	for _, t := range fresh {
		if len(out) == maxToldPerReply {
			more++
			continue
		}
		var paths []string
		for _, f := range t.f.files {
			paths = append(paths, f.Path)
		}
		note := lease.OverlapNote{Other: t.f.other, Files: paths, Job: t.w.Job, Landed: t.f.landed, Via: via, Print: t.f.print}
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
		if f.other == trunkSide {
			who = "A change on trunk"
		} else {
			who = fmt.Sprintf("%s's change (job %s)", f.other, f.job)
		}
		w.Advice = who + " landed on these lines, so your work no longer merges onto trunk and land_submit would be rejected rebase_conflict. Commit, call workspace_sync now and resolve them so both changes hold."
	case "in_lane":
		w.Advice = fmt.Sprintf("%s's change to these lines is in the landing lane (job %s) and will likely land first. Keep your edit clear of their_lines if your task allows; otherwise expect to resolve a conflict when you land.", who, w.Job)
	default:
		w.Advice = fmt.Sprintf("%s is changing the same lines (their_lines). Keep your edit clear of them if your task allows; otherwise whichever of you lands second resolves a conflict.", who)
	}
	return w
}
