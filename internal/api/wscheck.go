package api

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"maps"
	"net/http"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/gitx"
	"github.com/rutts29/fleet/internal/lease"
)

// The early warning. The guarantee is isolation plus the lease check at landing;
// this only tells an agent sooner, and it needs nothing from the agent's harness:
// fleetd looks at the workspace itself on every call that carries a token.
//
// An agent controls its workspace's .git: its config can set core.fsmonitor and
// filter drivers, and its hooks are its own, and a plain `git status` on the host
// would run all of them as the user fleetd runs as. So git here gets a GIT_DIR that
// fleetd owns, with the agent's index and objects passed by path. The agent's config
// and hooks are then never read at all, which is the fix; the settings in checkConfig
// only keep the human's defaults from coming back. HEAD comes from `git ls-remote`,
// through upload-pack, the one command built to serve untrusted repositories, as the
// lander's fetch does. The proof plants all of these and asserts none fired.
//
// The index is read from a private copy. An agent in a container writes its index
// with its own uid, 0 there and fleetd's own out here, and a file's stat data can
// differ from it for reasons that change nothing, such as a touch. Git settles a
// stat mismatch by comparing content and writing the result back to the index, and
// the copy is what takes that write: the agent's index is never written or locked,
// and its next `git add` cannot fail because fleetd happened to be looking.

const (
	// WarningHeader carries a Warning on any reply. A header, so that every reply
	// can have one without every reply type growing a field.
	WarningHeader = "X-Fleet-Warning"

	// maxWarned caps what one warning repeats into a model's context.
	maxWarned = 20

	// maxIndexBytes bounds the copy of an index, which an agent can make any size.
	maxIndexBytes = 256 << 20

	// checkTimeout bounds one look at a workspace: this is advice and must not
	// hold a call up for long. Past it the call goes on with no warning.
	checkTimeout = 5 * time.Second

	// burstWindow is how long one look answers for. The index and HEAD alone cannot
	// be the cache key: a shell edit touches neither, and that is the very edit this
	// exists to catch. So a result is reused only inside a burst of calls.
	burstWindow = time.Second
)

// Warning says what changed outside the agent's leases, and the one thing to do.
type Warning struct {
	OutOfLease []string `json:"out_of_lease,omitempty"`
	More       int      `json:"more,omitempty"` // how many more paths the cap left out
	Next       string   `json:"next,omitempty"`
	// Evicted lists the caller's leases the human took back since its last grant (review E4).
	Evicted []lease.Lease `json:"evicted,omitempty"`
	// Overlaps are other agents' work that does not merge with the caller's (overlap.go),
	// on a reply to a request that asked for them (OverlapsHeader); OverlapsMore come next time.
	Overlaps     []OverlapWarning `json:"overlaps,omitempty"`
	OverlapsMore int              `json:"overlaps_more,omitempty"`
	// OverlapsUnchecked counts pairs with the caller the last pass did not merge (its cap).
	OverlapsUnchecked int `json:"overlap_pairs_unchecked,omitempty"`
}

// Lease says whether the warning is about the caller's leases, not only overlaps.
func (w *Warning) Lease() bool { return w != nil && (len(w.OutOfLease) > 0 || len(w.Evicted) > 0) }

// WorkspaceCheck is the reply of POST /v1/workspace/check.
type WorkspaceCheck struct {
	Warning *Warning `json:"warning,omitempty"`
}

// WarningSink receives the warning of the last reply on a context, and every overlap
// told on any reply under it: fleetd records an overlap as told when it sends it, so a
// later reply without one must not drop it.
type WarningSink struct {
	// Overlaps asks fleetd for overlap warnings ("call" or "hook"): set it only where
	// they reach the model, since each overlap is told once.
	Overlaps string

	mu       sync.Mutex
	w        *Warning
	overlaps []OverlapWarning
	more     int
}

// Warning returns what the last reply said, with every overlap told on any reply; nil
// means nothing was said.
func (s *WarningSink) Warning() *Warning {
	s.mu.Lock()
	defer s.mu.Unlock()
	if len(s.overlaps) == 0 {
		return s.w
	}
	w := Warning{}
	if s.w != nil {
		w = *s.w
	}
	w.Overlaps, w.OverlapsMore = s.overlaps, s.more
	return &w
}

func (s *WarningSink) set(w *Warning) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.w = w
	if w != nil {
		s.overlaps = append(s.overlaps, w.Overlaps...)
		s.more = max(s.more, w.OverlapsMore)
	}
}

func overlapsAsked(ctx context.Context) string {
	if s, ok := ctx.Value(sinkKey{}).(*WarningSink); ok {
		return s.Overlaps
	}
	return ""
}

type sinkKey struct{}

// WithWarningSink makes Client.Call report warnings to s for calls under ctx. By
// context, because an MCP session runs tools concurrently and each result must
// carry its own call's warning.
func WithWarningSink(ctx context.Context, s *WarningSink) context.Context {
	return context.WithValue(ctx, sinkKey{}, s)
}

func readWarning(ctx context.Context, h http.Header) {
	s, ok := ctx.Value(sinkKey{}).(*WarningSink)
	if !ok {
		return
	}
	var w *Warning
	if v := h.Get(WarningHeader); v != "" {
		w = &Warning{}
		if json.Unmarshal([]byte(v), w) != nil {
			w = nil
		}
	}
	s.set(w)
}

const checkConfig = `[core]
	repositoryformatversion = 0
	bare = false
	fsmonitor = false
	hooksPath = /dev/null
	untrackedCache = false
	quotePath = false
	checkStat = minimal
	trustCtime = false
[diff]
	autoRefreshIndex = true
	ignoreSubmodules = all
`

// wsChecker finds what changed in workspaces, by paths only.
type wsChecker struct {
	gitDir   string // fleetd's own, holding nothing but checkConfig
	indexDir string // the private copies of the agents' indexes, one per look
	trunk    string // trunk.git/objects: the merge base needs both sides

	mu      sync.Mutex
	entries map[string]*wsEntry
}

// wsEntry is one workspace's last look. Its lock is held across the git work, so a
// burst of parallel calls does the work once and shares the answer.
type wsEntry struct {
	mu    sync.Mutex
	key   wsKey
	at    time.Time
	paths []string
}

type wsKey struct {
	index, head time.Time
	size        int64
	tip, landed string
}

func newWsChecker(fleetDir string) (*wsChecker, error) {
	c := &wsChecker{gitDir: filepath.Join(fleetDir, "scratch", "wscheck.git"), indexDir: filepath.Join(fleetDir, "scratch", "wscheck-index"), trunk: filepath.Join(fleetDir, "trunk.git", "objects"), entries: map[string]*wsEntry{}}
	if err := os.RemoveAll(c.indexDir); err != nil { // what a killed fleetd left
		return nil, err
	}
	if err := os.MkdirAll(c.indexDir, 0o700); err != nil {
		return nil, err
	}
	for _, d := range []string{"objects", "refs", "info"} {
		if err := os.MkdirAll(filepath.Join(c.gitDir, d), 0o755); err != nil {
			return nil, err
		}
	}
	// HEAD only has to make this directory a repository. Nothing here reads it:
	// every comparison names a commit.
	if err := os.WriteFile(filepath.Join(c.gitDir, "HEAD"), []byte("ref: refs/heads/none\n"), 0o644); err != nil {
		return nil, err
	}
	return c, os.WriteFile(filepath.Join(c.gitDir, "config"), []byte(checkConfig), 0o644)
}

// repo is git pointed at a workspace it must not trust, reading the index at index,
// which is never the agent's own.
func (c *wsChecker) repo(ws, index string) gitx.Repo {
	gd := filepath.Join(ws, ".git")
	return gitx.Repo{Dir: ws, Env: []string{"GIT_DIR=" + c.gitDir, "GIT_WORK_TREE=" + ws, "GIT_INDEX_FILE=" + index,
		"GIT_OBJECT_DIRECTORY=" + filepath.Join(gd, "objects"), "GIT_ALTERNATE_OBJECT_DIRECTORIES=" + c.trunk,
		"GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_ATTR_NOSYSTEM=1", "GIT_OPTIONAL_LOCKS=0"}}
}

var errNotPlain = errors.New("not a plain checkout: .git is not a directory")

func plainCheckout(ws string) error {
	fi, err := os.Lstat(filepath.Join(ws, ".git"))
	if err != nil {
		return err
	}
	if !fi.IsDir() {
		return errNotPlain
	}
	return nil
}

// copyIndex makes the private copy for one look, and the function that removes it.
// The copy keeps the original's mtime: git trusts an entry's stat data only if the
// file is older than the index, so a fresh mtime would hide an edit made in the same
// second as the agent's last `git add`. No index yet is fine: the path stays empty.
// The agent can put anything at that path, so it must be a regular file, as it is.
func (c *wsChecker) copyIndex(ws string) (string, func(), error) {
	dir, err := os.MkdirTemp(c.indexDir, "look-")
	if err != nil {
		return "", nil, err
	}
	done := func() { _ = os.RemoveAll(dir) }
	path := filepath.Join(dir, "index")
	err = func() error {
		in, err := os.OpenFile(filepath.Join(ws, ".git", "index"), os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
		if errors.Is(err, fs.ErrNotExist) {
			return nil
		}
		if err != nil {
			return err
		}
		defer func() { _ = in.Close() }()
		fi, err := in.Stat()
		if err != nil {
			return err
		}
		if !fi.Mode().IsRegular() || fi.Size() > maxIndexBytes {
			return fmt.Errorf("the index is not a regular file of a sane size: %v, %d bytes", fi.Mode(), fi.Size())
		}
		out, err := os.Create(path)
		if err != nil {
			return err
		}
		if _, err := io.Copy(out, io.LimitReader(in, maxIndexBytes)); err != nil {
			return errors.Join(err, out.Close())
		}
		if err := out.Close(); err != nil {
			return err
		}
		return os.Chtimes(path, fi.ModTime(), fi.ModTime())
	}()
	if err != nil {
		done()
		return "", nil, err
	}
	return path, done, nil
}

// head reads the workspace's HEAD through upload-pack. "" means nothing is committed.
func (c *wsChecker) head(ctx context.Context, ws string) (string, error) {
	out, err := gitx.Repo{Dir: filepath.Dir(c.gitDir), Env: []string{"GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null"}}.Run(ctx, "ls-remote", ws, "HEAD")
	if err != nil {
		return "", err
	}
	for line := range strings.SplitSeq(out, "\n") {
		if sha, ref, ok := strings.Cut(line, "\t"); ok && ref == "HEAD" {
			return sha, nil
		}
	}
	return "", nil
}

// names runs a git command that prints NUL-separated paths.
func names(ctx context.Context, r gitx.Repo, args ...string) ([]string, error) {
	out, err := r.Run(ctx, args...)
	if err != nil {
		return nil, err
	}
	var paths []string
	for p := range strings.SplitSeq(out, "\x00") {
		if p = strings.TrimSuffix(p, "/"); p != "" { // a nested repository lists as dir/
			paths = append(paths, p)
		}
	}
	return paths, nil
}

// diffNames lists what differs from a commit, or between two. --no-renames lists
// both sides of a rename, which is the set landing checks.
func diffNames(ctx context.Context, r gitx.Repo, revs ...string) ([]string, error) {
	return names(ctx, r, append([]string{"diff", "--no-ext-diff", "--no-renames", "--ignore-submodules=all", "--name-only", "-z"}, revs...)...)
}

// base is what the workspace's work is measured from: where it left trunk, or the
// agent's last landed candidate if it is on this branch. Those commits are on trunk
// as a squash, so the merge base still sees them as unlanded until the agent syncs,
// and the lease that covered them is already released.
func (c *wsChecker) base(ctx context.Context, r gitx.Repo, head, tip, landed string) string {
	if landed != "" {
		if landed == head {
			return head
		}
		if _, err := r.Run(ctx, "merge-base", "--is-ancestor", landed, head); err == nil {
			return landed
		}
	}
	if tip != "" {
		if mb, err := r.Run(ctx, "merge-base", head, tip); err == nil && mb != "" {
			return mb
		}
	}
	return head // no common history in sight: at least the uncommitted work counts
}

// changed returns every path the agent has touched since it left trunk: committed,
// staged, unstaged and untracked. Excludes are the workspace's own (.venv, caches,
// the harness's instructions); hiding a file that way only hides it from this
// warning, since an untracked file never lands.
func (c *wsChecker) changed(ctx context.Context, ws, tip, landed string) ([]string, error) {
	if err := plainCheckout(ws); err != nil {
		return nil, err
	}
	key := wsKey{tip: tip, landed: landed}
	if fi, err := os.Stat(filepath.Join(ws, ".git", "index")); err == nil {
		key.index, key.size = fi.ModTime(), fi.Size()
	} else if !errors.Is(err, fs.ErrNotExist) {
		return nil, err
	}
	if fi, err := os.Stat(filepath.Join(ws, ".git", "HEAD")); err == nil {
		key.head = fi.ModTime()
	}
	c.mu.Lock()
	e := c.entries[ws]
	if e == nil {
		e = &wsEntry{}
		c.entries[ws] = e
	}
	c.mu.Unlock()
	e.mu.Lock()
	defer e.mu.Unlock()
	if e.key == key && !e.at.IsZero() && time.Since(e.at) < burstWindow {
		return e.paths, nil
	}
	ctx, cancel := context.WithTimeout(ctx, checkTimeout)
	defer cancel()
	index, done, err := c.copyIndex(ws)
	if err != nil {
		return nil, err
	}
	defer done()
	r := c.repo(ws, index)
	head, err := c.head(ctx, ws)
	if err != nil {
		return nil, err
	}
	var paths []string
	if head != "" {
		if paths, err = diffNames(ctx, r, c.base(ctx, r, head, tip, landed)); err != nil {
			return nil, err
		}
	}
	untracked, err := names(ctx, r, "-c", "core.excludesFile="+filepath.Join(ws, ".git", "info", "exclude"), "ls-files", "--others", "--exclude-standard", "-z")
	if err != nil {
		return nil, err
	}
	paths = append(paths, untracked...)
	slices.Sort(paths)
	paths = slices.Compact(paths)
	e.key, e.at, e.paths = key, time.Now(), paths
	return paths, nil
}

// candidatePaths is what a candidate touches against its merge base with trunk: the
// set the queue's fence will check. It reads the workspace's objects in place, so
// nothing of a candidate that is about to be refused reaches trunk.git.
func (c *wsChecker) candidatePaths(ctx context.Context, ws, candidate, tip string) ([]string, error) {
	if err := plainCheckout(ws); err != nil {
		return nil, err
	}
	ctx, cancel := context.WithTimeout(ctx, checkTimeout)
	defer cancel()
	// Two commits and no index: the path does not exist, and nothing reads it.
	r := c.repo(ws, filepath.Join(c.indexDir, "none"))
	base, err := r.Run(ctx, "merge-base", tip, candidate)
	if err != nil {
		return nil, err
	}
	return diffNames(ctx, r, base, candidate)
}

// warnNext is the one next step, from the same state the decision read.
func warnNext(leases []lease.Lease) string {
	const also = "or undo those changes. Landing refuses files outside your lease."
	var active, frozen string
	for _, l := range leases { // oldest first: the last active one is the newest
		switch l.Status {
		case lease.Active:
			active = l.ID
		case lease.Frozen:
			frozen = l.ID
		case lease.Released, lease.Expired, lease.Evicted:
		}
	}
	switch {
	case active != "":
		return fmt.Sprintf("Call lease_extend with lease_id %q and these paths (new_paths for files you created), %s", active, also)
	case frozen != "":
		return fmt.Sprintf("Your lease %s is frozen for a landing: call land_wait, then lease_extend or lease_acquire for these paths, %s", frozen, also)
	}
	return "Call lease_acquire with a goal and these paths (new_paths for files you created), " + also
}

// lookAtWorkspace is the whole check for an agent: find what changed, decide what is
// outside its leases, record it, and say so. A workspace fleetd cannot read leaves
// no warning: this is advice, and the call must still do what it was asked.
func (s *server) lookAtWorkspace(ctx context.Context, agent string, via lease.WarnVia) *Warning {
	if s.check == nil || s.opts.WorkspacesOf == nil {
		return nil
	}
	workspaces, err := s.opts.WorkspacesOf(agent)
	if err != nil {
		s.log.Warn("workspace check: list workspaces", "agent", agent, "err", err)
		return nil
	}
	if len(workspaces) == 0 {
		return nil
	}
	var tip string
	landed := map[string]string{}
	s.e.View(func(st *engine.State, _ time.Time, _ int64) {
		tip = st.Queue.Trunk
		maps.Copy(landed, st.Queue.LastLanded(agent))
	})
	tip, ok := s.trunkTip(ctx, tip)
	if !ok {
		return nil
	}
	var paths []string
	for _, ws := range workspaces {
		got, err := s.check.changed(ctx, ws, tip, landed[ws])
		if err != nil {
			if ctx.Err() == nil {
				s.log.Warn("workspace check", "agent", agent, "workspace", ws, "err", err)
			}
			return nil
		}
		paths = append(paths, got...)
	}
	var outside []string
	var next string
	var quiet bool
	s.e.View(func(st *engine.State, now time.Time, _ int64) {
		outside = st.Lease.OutOfLease(agent, paths, now)
		next = warnNext(st.Lease.LiveOf(agent, now))
		quiet = len(outside) == 0 && len(st.Lease.Warned[agent]) == 0
	})
	if !quiet { // nothing out of lease now or before: no write, and no lock on the log
		if _, err := s.e.Do(ctx, engine.NewKey(), lease.WarnEdits{Agent: agent, Via: via, Paths: outside}, 0); err != nil && ctx.Err() == nil {
			s.log.Warn("record workspace check", "agent", agent, "err", err)
		}
	}
	if len(outside) == 0 {
		return nil
	}
	w := &Warning{OutOfLease: outside, Next: next}
	if len(outside) > maxWarned {
		w.OutOfLease, w.More = outside[:maxWarned], len(outside)-maxWarned
	}
	return w
}

// warnOnReply puts the warning on a reply to an agent's call. The edit hook's routes
// are left out: the hook runs on every tool call in a few milliseconds, and it has
// its own answer.
// An eviction notice rides on every reply to the agent, the hook's included: it is one map read.
func (s *server) warnOnReply(w http.ResponseWriter, r *http.Request) {
	sl := slot(r) // set by auth: only an agent's call that authenticated gets warnings
	agent := sl.who
	if !sl.agent || r.Context().Err() != nil {
		return
	}
	warning := sl.evicted
	if s.check != nil && r.URL.Path != "/v1/edits/check" && r.URL.Path != "/v1/workspace/check" &&
		!(r.URL.Path == "/v1/activity" && r.URL.Query().Get("hook") != "") {
		if ws := s.lookAtWorkspace(r.Context(), agent, lease.WarnCall); ws != nil {
			if warning != nil {
				ws.Evicted = warning.Evicted
			}
			warning = ws
		}
	}
	if via := r.Header.Get(OverlapsHeader); s.ov != nil && (via == "call" || via == "hook") {
		if told, more := s.ov.overlapsFor(r.Context(), agent, via); len(told) > 0 {
			if warning == nil {
				warning = &Warning{}
			}
			warning.Overlaps, warning.OverlapsMore = told, more
			s.ov.mu.Lock()
			warning.OverlapsUnchecked = s.ov.skipped[agent]
			s.ov.mu.Unlock()
		}
	} else if s.ov != nil {
		s.ov.kick() // a caller that does not show overlaps still moves them along for the next that does
	}
	if warning == nil {
		return
	}
	b, err := json.Marshal(warning)
	if err != nil {
		s.log.Warn("encode warning", "err", err)
		return
	}
	w.Header().Set(WarningHeader, string(b))
}

// workspaceCheck is `fleet lease check`: the same look, asked for outright, as the
// post-commit hook does.
func (s *server) workspaceCheck(w http.ResponseWriter, r *http.Request) {
	agent, ok := s.auth(w, r, true)
	if !ok {
		return
	}
	via := lease.WarnCall
	if r.URL.Query().Get("via") == string(lease.WarnCommit) {
		via = lease.WarnCommit
	}
	if err := s.touch(r.Context(), agent); err != nil {
		s.fail(w, r, errStatus(err), err)
		return
	}
	s.reply(w, r, http.StatusOK, WorkspaceCheck{Warning: s.lookAtWorkspace(r.Context(), agent, via)})
}

// trunkTip is where both checks measure from: trunk's ref, which the landing fence
// reads. The log's trunk (logTip) lags the ref between the lander's update-ref and
// its job_landed; measured from there, an agent that synced in that window was
// handed another agent's just-landed paths. Not ok: it cannot tell, so no advice.
func (s *server) trunkTip(ctx context.Context, logTip string) (string, bool) {
	if s.opts.TrunkTip == nil {
		return logTip, true
	}
	ref, err := s.opts.TrunkTip(ctx)
	if err != nil {
		if ctx.Err() == nil {
			s.log.Warn("read trunk", "err", err)
		}
		return "", false
	}
	return cmpOr(ref, logTip), true // a stub that knows no ref: the log's trunk, as before
}

// refuseOutOfLease is the check at land_submit, before a job exists. It answers with
// the fence's own rule against the lease the agent named, so a refusal here is what
// checkDone would have decided after the wait. It stays advice in the other
// direction: if it cannot tell, or the lease is not live and active, Submit decides,
// and checkDone still checks whatever gets through.
func (s *server) refuseOutOfLease(ctx context.Context, agent, leaseID, ws, candidate string) *lease.Denial {
	if s.check == nil {
		return nil
	}
	var tip string
	var l lease.Lease
	var usable bool
	s.e.View(func(st *engine.State, now time.Time, _ int64) {
		tip = st.Queue.Trunk
		l = st.Lease.Leases[leaseID]
		usable = l.Agent == agent && l.Status == lease.Active && l.Live(now)
	})
	if !usable || tip == "" {
		return nil
	}
	tip, ok := s.trunkTip(ctx, tip)
	if !ok {
		return nil
	}
	paths, err := s.check.candidatePaths(ctx, ws, candidate, tip)
	if err != nil {
		if ctx.Err() == nil {
			s.log.Warn("submit check", "agent", agent, "workspace", ws, "err", err)
		}
		return nil
	}
	var outside []string
	s.e.View(func(st *engine.State, _ time.Time, _ int64) { outside = st.Lease.Policy.Outside(paths, l) })
	if len(outside) == 0 {
		return nil
	}
	if err := s.touch(ctx, agent); err != nil && ctx.Err() == nil {
		s.log.Warn("renew on refused submit", "agent", agent, "err", err)
	}
	if _, err := s.e.Do(ctx, engine.NewKey(), lease.WarnEdits{Agent: agent, Via: lease.WarnSubmit, Paths: outside}, 0); err != nil && ctx.Err() == nil {
		s.log.Warn("record refused submit", "agent", agent, "err", err)
	}
	return &lease.Denial{Reason: lease.OutOfLease, Agent: agent, LeaseID: leaseID, Paths: outside}
}
