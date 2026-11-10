package workspace

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"time"

	"github.com/rutts29/fleet/internal/gitx"
)

// Overlay is the copy-on-write provider: a workspace is a merged view of one
// immutable base (a checkout of one trunk commit) and its own upper layer, so
// a new workspace costs a mount and a small git directory, not a checkout.
//
//	<root>/base/<sha>/        the checkout of exactly that commit, sealed read-only
//	<root>/base/<sha>.index   its git index; the file's presence says the base is finished
//	<root>/mnt/<name>         the merged view (Info.Path); agents work here
//	<root>/layer/<name>/upper what this workspace changed
//	<root>/layer/<name>/work  the mechanism's scratch space
//	<root>/layer/<name>/git   the workspace's git directory, outside the overlay
//
// A base never changes while mounted (overlayfs lower-layer mutation is
// undefined behaviour, adversarial finding A14): a new trunk commit gets a new
// base, new workspaces mount the newest, and an old base is deleted only when
// no record pins it. Sync moves the branch, not the mount: the files that
// differ land in the upper layer.
//
// The git directory has the guarantees of Local's: its own HEAD, refs and index,
// objects shared by alternates with trunk's store (which is outside every
// overlay), and only a fetch-only trunk remote. It lives outside the overlay so
// that git's own writes do not cross a FUSE mount and a commit survives the loss
// of the mount.
//
// The embedded Local provides records, Exec's environment, and the tar copies.
type Overlay struct {
	Local
	Mech Mounter
}

var _ Provider = (*Overlay)(nil)

const overlayIndex = "workspaces-overlay"

// overlayRecord is a workspace's record. Lower, not Info.Base, is what pins a
// base: Sync moves Base to trunk's new tip while the mount stays on the old base.
type overlayRecord struct {
	Info
	Lower string `json:"lower"`
}

// NewOverlay builds the provider for the .fleet directory fleetDir. Records go
// in their own directory, so Local never measures or lists a merged view. One
// root per fleet: base and layers must share a filesystem. root "" means
// workspace_root from config.json, else a directory beside Local's default.
// mech nil means DetectMounter.
func NewOverlay(fleetDir, root string, mech Mounter) (*Overlay, error) {
	fleetDir, err := filepath.Abs(fleetDir)
	if err != nil {
		return nil, err
	}
	o := &Overlay{Local: Local{
		Trunk:    filepath.Join(fleetDir, "trunk.git"),
		Index:    filepath.Join(fleetDir, overlayIndex),
		CacheDir: filepath.Join(StateDir(), "uv-cache"),
	}, Mech: mech}
	if root == "" {
		if root, err = configuredRoot(fleetDir); err != nil {
			return nil, err
		}
	}
	if root == "" {
		root = DefaultRoot(o.Trunk) + ".overlay"
	}
	if o.Root, err = filepath.Abs(root); err != nil {
		return nil, err
	}
	if o.Mech == nil {
		if o.Mech, err = DetectMounter(o.Root); err != nil {
			return nil, err
		}
	}
	return o, nil
}

func (o *Overlay) Name() string { return "overlay/" + o.Mech.Name() }

func (o *Overlay) baseRoot() string            { return filepath.Join(o.Root, "base") }
func (o *Overlay) baseDir(sha string) string   { return filepath.Join(o.baseRoot(), sha) }
func (o *Overlay) baseIndex(sha string) string { return filepath.Join(o.baseRoot(), sha+".index") }
func (o *Overlay) mergedDir(name string) string {
	return filepath.Join(o.Root, "mnt", name)
}
func (o *Overlay) layerDir(name string) string { return filepath.Join(o.Root, "layer", name) }

func (o *Overlay) trunkTip(ctx context.Context) (string, error) {
	return gitx.Hermetic(o.Trunk).Run(ctx, "rev-parse", "--verify", "refs/heads/"+o.branch())
}

// Create reserves the name, pins the newest base under the base lock (so the
// garbage collector cannot delete it first), then builds the git directory and
// mounts. No checkout happens: the index is a copy of the base's, one small file.
func (o *Overlay) Create(ctx context.Context, s Spec) (info Info, err error) {
	if s.Agent == "" {
		s.Agent = s.Name
	}
	if err := ValidName(s.Name); err != nil {
		return Info{}, err
	}
	if err := ValidName(s.Agent); err != nil {
		return Info{}, err
	}
	if s.Standalone {
		return Info{}, errors.New("overlay: a workspace shares objects through alternates; standalone is the clone provider's")
	}
	if s.WithVenv {
		return Info{}, errors.New("overlay: --with-venv is the clone provider's for now")
	}
	if err := os.MkdirAll(o.Index, 0o700); err != nil {
		return Info{}, fmt.Errorf("make index: %w", err)
	}
	f, err := os.OpenFile(o.recordPath(s.Name), os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
	if errors.Is(err, fs.ErrExist) {
		return Info{}, fmt.Errorf("%w: %s", ErrExists, s.Name)
	}
	if err != nil {
		return Info{}, fmt.Errorf("reserve %s: %w", s.Name, err)
	}
	if err := f.Close(); err != nil {
		return Info{}, err
	}
	defer func() {
		if err != nil {
			// A cancelled context must not leave a mount behind.
			_ = o.teardown(context.WithoutCancel(ctx), s.Name)
			_ = os.Remove(o.recordPath(s.Name))
		}
	}()
	if err := o.guardTrunk(); err != nil {
		return Info{}, err
	}
	tip, err := o.trunkTip(ctx)
	if err != nil {
		return Info{}, err
	}
	rec := overlayRecord{Lower: tip, Info: Info{
		Name: s.Name, Agent: s.Agent, Path: o.mergedDir(s.Name), Branch: "agent/" + s.Agent,
		Base: tip, Created: time.Now().UTC().Truncate(time.Second),
	}}
	if err := o.pinBase(ctx, rec); err != nil {
		return Info{}, err
	}
	if err := o.makeGitDir(ctx, rec.Info, tip, s.TrunkURL); err != nil {
		return Info{}, err
	}
	if err := o.mount(ctx, rec); err != nil {
		return Info{}, err
	}
	return o.measured(rec), nil
}

// Prepare builds the base for trunk's tip now, so the first Create after a
// landing does not pay for it. It returns the base's commit.
func (o *Overlay) Prepare(ctx context.Context) (string, error) {
	tip, err := o.trunkTip(ctx)
	if err != nil {
		return "", err
	}
	unlock, err := o.lockBases(ctx)
	if err != nil {
		return "", err
	}
	defer unlock()
	return tip, o.ensureBase(ctx, tip)
}

// pinBase ensures the base exists and records the workspace against it, in one
// critical section with the garbage collector.
func (o *Overlay) pinBase(ctx context.Context, rec overlayRecord) error {
	unlock, err := o.lockBases(ctx)
	if err != nil {
		return err
	}
	defer unlock()
	if err := o.ensureBase(ctx, rec.Lower); err != nil {
		return err
	}
	return o.saveRecord(rec)
}

// lockBases takes the lock that serialises building and deleting bases. flock
// is released by the kernel if the holder dies, so a crash cannot wedge it.
func (o *Overlay) lockBases(ctx context.Context) (func(), error) {
	if err := os.MkdirAll(o.baseRoot(), 0o755); err != nil {
		return nil, err
	}
	f, err := os.OpenFile(filepath.Join(o.baseRoot(), ".lock"), os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return nil, err
	}
	for {
		err := syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB)
		if err == nil {
			return func() { _ = f.Close() }, nil // closing the file drops the lock
		}
		if !errors.Is(err, syscall.EWOULDBLOCK) {
			_ = f.Close()
			return nil, fmt.Errorf("lock bases: %w", err)
		}
		select {
		case <-ctx.Done():
			_ = f.Close()
			return nil, ctx.Err()
		case <-time.After(20 * time.Millisecond):
		}
	}
}

// ensureBase builds the base for sha unless it is finished. The caller holds the
// lock. A directory with no index file is a build that died; it is rebuilt. The
// index appearing is the commit point. The order is what makes `git status` cheap
// in a fresh workspace: seal first (it changes ctimes), wait out git's racy-entry
// window, then refresh, so the index holds the sealed files' real stat data.
// ctime is excluded, here and in every workspace: refreshing against it would
// re-hash every file (146 s on the Linux tree).
func (o *Overlay) ensureBase(ctx context.Context, sha string) error {
	idx := o.baseIndex(sha)
	if _, err := os.Stat(idx); err == nil {
		return nil
	}
	dir := o.baseDir(sha)
	if err := o.Mech.Release(ctx, dir); err != nil {
		return err
	}
	if err := removeTree(dir); err != nil {
		return fmt.Errorf("remove unfinished base: %w", err)
	}
	if err := os.Mkdir(dir, 0o755); err != nil {
		return fmt.Errorf("make base: %w", err)
	}
	tmpIdx := idx + ".tmp"
	_ = os.Remove(tmpIdx)
	repo := gitx.Hermetic(o.Trunk).With("GIT_WORK_TREE="+dir, "GIT_INDEX_FILE="+tmpIdx)
	if _, err := repo.Run(ctx, "read-tree", sha); err != nil {
		return err
	}
	if _, err := repo.Run(ctx, "checkout-index", "--all", "-u"); err != nil {
		return err
	}
	if err := o.Mech.Seal(ctx, dir); err != nil {
		return err
	}
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-time.After(1100 * time.Millisecond): // index mtime strictly newer than any file's
	}
	if _, err := repo.Run(ctx, "-c", "core.trustctime=false", "update-index", "-q", "--refresh"); err != nil {
		return err
	}
	if _, err := repo.Run(ctx, "-c", "core.trustctime=false", "diff-files", "--quiet"); err != nil {
		return fmt.Errorf("base %s does not match its index: %w", sha, err)
	}
	if err := os.Chmod(tmpIdx, 0o444); err != nil {
		return err
	}
	return os.Rename(tmpIdx, idx)
}

// makeGitDir is Local.checkout without the checkout: the same config, an
// exclude file, and alternates, on a directory outside the overlay. The .git
// file goes in the upper layer, written before the mount.
func (o *Overlay) makeGitDir(ctx context.Context, info Info, tip, trunkURL string) error {
	layer := o.layerDir(info.Name)
	upper, gitDir := filepath.Join(layer, "upper"), filepath.Join(layer, "git")
	if err := os.MkdirAll(upper, 0o755); err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Join(layer, "work"), 0o755); err != nil {
		return err
	}
	if _, err := gitx.Run(ctx, layer, "init", "--quiet", "--template=", "--initial-branch="+info.Branch, "--separate-git-dir="+gitDir, upper); err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Join(gitDir, "objects", "info"), 0o755); err != nil {
		return err
	}
	if err := os.WriteFile(filepath.Join(gitDir, "objects", "info", "alternates"), []byte(filepath.Join(o.Trunk, "objects")+"\n"), 0o644); err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Join(gitDir, "info"), 0o755); err != nil {
		return err
	}
	if err := os.WriteFile(filepath.Join(gitDir, "info", "exclude"), []byte("# fleet workspace\n.venv/\n__pycache__/\n.pytest_cache/\n"), 0o644); err != nil {
		return err
	}
	if trunkURL == "" {
		trunkURL = o.Trunk
	}
	fleetDir := filepath.Dir(o.Index)
	for _, v := range []string{trunkURL, info.Agent, info.Name, fleetDir} {
		if strings.ContainsAny(v, "\n\r") {
			return fmt.Errorf("refusing a path or name with a newline: %q", v)
		}
	}
	cfg := fmt.Sprintf(`[core]
	trustctime = false
[remote "trunk"]
	url = %s
	pushurl = %s
	fetch = +refs/heads/*:refs/remotes/trunk/*
[gc]
	auto = 0
[maintenance]
	auto = false
[user]
	name = %s
	email = %s@fleet.invalid
[fleet]
	workspace = %s
	dir = %s
`, cfgQuote(trunkURL), disabledPush, info.Agent, info.Agent, cfgQuote(info.Name), cfgQuote(fleetDir))
	f, err := os.OpenFile(filepath.Join(gitDir, "config"), os.O_APPEND|os.O_WRONLY, 0)
	if err != nil {
		return err
	}
	_, werr := f.WriteString(cfg)
	if err := errors.Join(werr, f.Close()); err != nil {
		return err
	}
	for _, ref := range []string{"refs/remotes/trunk/" + o.branch(), "refs/heads/" + info.Branch} {
		if _, err := gitx.Run(ctx, upper, "update-ref", ref, tip); err != nil {
			return err
		}
	}
	// A copy, not a hard link (surface review F3a): the git directory is the agent's to
	// write, so a shared inode would let one agent rewrite every workspace's index, and
	// every later workspace's too. The copy keeps the base index's mtime, so git still
	// trusts the stat data it holds for the sealed files.
	return copyIndex(o.baseIndex(tip), filepath.Join(gitDir, "index"))
}

func copyIndex(from, to string) error {
	src, err := os.Open(from)
	if err != nil {
		return err
	}
	defer func() { _ = src.Close() }()
	st, err := src.Stat()
	if err != nil {
		return err
	}
	dst, err := os.OpenFile(to, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o644)
	if err != nil {
		return err
	}
	_, cerr := io.Copy(dst, src)
	if err := errors.Join(cerr, dst.Close()); err != nil {
		return err
	}
	return os.Chtimes(to, st.ModTime(), st.ModTime())
}

func (o *Overlay) mount(ctx context.Context, rec overlayRecord) error {
	layer := o.layerDir(rec.Name)
	if err := os.MkdirAll(rec.Path, 0o755); err != nil {
		return err
	}
	if err := o.Mech.Mount(ctx, o.baseDir(rec.Lower), filepath.Join(layer, "upper"), filepath.Join(layer, "work"), rec.Path); err != nil {
		return err
	}
	// fuse-overlayfs can exit 0 with nothing mounted (seen where fusermount3
	// loses its setuid, under a nosuid namespace): trust the kernel, not the exit.
	state, err := stateOf(rec.Path)
	if err != nil {
		return err
	}
	if state != mountHealthy {
		return fmt.Errorf("%s: %s reported success but nothing is mounted", rec.Path, o.Mech.Name())
	}
	return nil
}

// attach makes sure the workspace's mount is alive: a helper that died, or a
// reboot, leaves the layers intact, and this puts the merged view back on them.
func (o *Overlay) attach(ctx context.Context, name string) error {
	rec, err := o.loadRecord(name)
	if err != nil {
		return err
	}
	state, err := stateOf(rec.Path)
	if err != nil {
		return err
	}
	switch state {
	case mountHealthy:
		return nil
	case mountStale:
		if err := o.unmount(ctx, rec.Path); err != nil {
			return err
		}
	case mountAbsent:
	}
	return o.mount(ctx, rec)
}

// unmount takes the mount down if the kernel says it is there, and checks that
// the kernel agrees afterwards.
func (o *Overlay) unmount(ctx context.Context, target string) error {
	mounted, err := isMountPoint(target)
	if err != nil || !mounted {
		return err
	}
	if err := o.Mech.Unmount(ctx, target); err != nil {
		return err
	}
	if mounted, err = isMountPoint(target); err != nil {
		return err
	} else if mounted {
		return fmt.Errorf("%s is still mounted after unmount", target)
	}
	return nil
}

// teardown removes a workspace's mount and layers. The merged directory is
// removed only once the kernel confirms nothing is mounted there.
func (o *Overlay) teardown(ctx context.Context, name string) error {
	target := o.mergedDir(name)
	if err := o.unmount(ctx, target); err != nil {
		return err
	}
	if err := removeTree(o.layerDir(name)); err != nil {
		return fmt.Errorf("remove layers: %w", err)
	}
	if err := os.Remove(target); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return fmt.Errorf("remove mount point: %w", err)
	}
	return nil
}

// Destroy unmounts (a dead helper is no obstacle), removes the layers, then the
// record, so a crash in between leaves a record that a repeat finishes. If this
// workspace was the last on an old base, that base goes too. A name with no
// record is a no-op, like Local's.
func (o *Overlay) Destroy(ctx context.Context, name string) error {
	if err := ValidName(name); err != nil {
		return err
	}
	b, err := os.ReadFile(o.recordPath(name))
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	var rec overlayRecord
	if len(b) > 0 { // empty: a create that died before pinning a base
		if err := json.Unmarshal(b, &rec); err != nil {
			return fmt.Errorf("parse record %s: %w", name, err)
		}
	}
	if err := o.teardown(ctx, name); err != nil {
		return err
	}
	if err := os.Remove(o.recordPath(name)); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	if rec.Lower == "" {
		return nil
	}
	// Scanning every record on each destroy would be quadratic; a workspace on
	// the newest base cannot free anything, since the newest base stays.
	if tip, err := o.trunkTip(ctx); err != nil || tip == rec.Lower {
		return err
	}
	_, err = o.GC(ctx)
	return err
}

// GC deletes every base no record pins, except the one for trunk's tip, which
// the next Create wants, and returns the commits it removed. Holding the base
// lock excludes a Create between pinning and the scan. A record it cannot parse
// stops it: it never deletes on incomplete knowledge.
func (o *Overlay) GC(ctx context.Context) ([]string, error) {
	unlock, err := o.lockBases(ctx)
	if err != nil {
		return nil, err
	}
	defer unlock()
	tip, err := o.trunkTip(ctx)
	if err != nil {
		return nil, err
	}
	recs, err := o.records()
	if err != nil {
		return nil, err
	}
	keep := map[string]bool{tip: true}
	for _, r := range recs {
		keep[r.Lower] = true
	}
	ents, err := os.ReadDir(o.baseRoot())
	if err != nil {
		return nil, err
	}
	var removed []string
	for _, e := range ents {
		sha := strings.TrimSuffix(strings.TrimSuffix(e.Name(), ".tmp"), ".index")
		if !isHexSHA(sha) || keep[sha] {
			continue
		}
		p := filepath.Join(o.baseRoot(), e.Name())
		if e.IsDir() {
			if err := o.Mech.Release(ctx, p); err != nil {
				return removed, err
			}
			if err := removeTree(p); err != nil {
				return removed, fmt.Errorf("remove base: %w", err)
			}
			removed = append(removed, sha)
		} else if err := os.Remove(p); err != nil {
			return removed, err
		}
	}
	return removed, nil
}

func isHexSHA(s string) bool {
	if len(s) != 40 && len(s) != 64 {
		return false
	}
	return strings.IndexFunc(s, func(r rune) bool { return !strings.ContainsRune("0123456789abcdef", r) }) < 0
}

// CleanupReport says what Cleanup found.
type CleanupReport struct {
	StaleUnmounted []string `json:"stale_unmounted"` // record kept; the next use remounts
	OrphansRemoved []string `json:"orphans_removed"` // mounts or layers with no record
	BasesRemoved   []string `json:"bases_removed"`
}

// Cleanup is the recovery path after a crash, for fleetd to run at startup with
// no create in flight: it unmounts mounts whose helper died, removes mounts and
// layers no record claims, drops reservations from creates that died before
// pinning a base, and collects bases. It does not touch a healthy workspace.
func (o *Overlay) Cleanup(ctx context.Context) (CleanupReport, error) {
	var rep CleanupReport
	mnt := filepath.Join(o.Root, "mnt")
	mounts, err := mountsUnder(mnt)
	if err != nil {
		return rep, err
	}
	known := map[string]bool{}
	recs, err := o.records()
	if err != nil {
		return rep, err
	}
	for _, r := range recs {
		known[r.Name] = true
	}
	for _, m := range mounts {
		name := filepath.Base(m)
		state, err := stateOf(m)
		if err != nil {
			return rep, err
		}
		if known[name] && state == mountStale {
			if err := o.unmount(ctx, m); err != nil {
				return rep, err
			}
			rep.StaleUnmounted = append(rep.StaleUnmounted, name)
		}
	}
	for _, sub := range []string{"mnt", "layer"} {
		ents, err := os.ReadDir(filepath.Join(o.Root, sub))
		if errors.Is(err, fs.ErrNotExist) {
			continue
		}
		if err != nil {
			return rep, err
		}
		for _, e := range ents {
			name := e.Name()
			if known[name] {
				continue
			}
			if err := o.teardown(ctx, name); err != nil {
				return rep, err
			}
			if !slices.Contains(rep.OrphansRemoved, name) {
				rep.OrphansRemoved = append(rep.OrphansRemoved, name)
			}
		}
	}
	ents, err := os.ReadDir(o.Index)
	if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return rep, err
	}
	for _, e := range ents {
		fi, err := e.Info()
		if err == nil && fi.Size() == 0 && strings.HasSuffix(e.Name(), ".json") {
			if err := os.Remove(filepath.Join(o.Index, e.Name())); err != nil {
				return rep, err
			}
		}
	}
	if rep.BasesRemoved, err = o.GC(ctx); err != nil {
		return rep, err
	}
	return rep, nil
}

func (o *Overlay) loadRecord(name string) (overlayRecord, error) {
	if err := ValidName(name); err != nil {
		return overlayRecord{}, err
	}
	b, err := os.ReadFile(o.recordPath(name))
	if errors.Is(err, fs.ErrNotExist) || (err == nil && len(b) == 0) {
		return overlayRecord{}, fmt.Errorf("%w: %s", ErrNotFound, name)
	}
	if err != nil {
		return overlayRecord{}, err
	}
	var rec overlayRecord
	if err := json.Unmarshal(b, &rec); err != nil {
		return overlayRecord{}, fmt.Errorf("parse record %s: %w", name, err)
	}
	if rec.Name != name || rec.Path != o.mergedDir(name) {
		return overlayRecord{}, fmt.Errorf("record %s names %q at %q, not this provider's", name, rec.Name, rec.Path)
	}
	return rec, nil
}

// Assign records agent as the workspace's owner, as Local.Assign does.
func (o *Overlay) Assign(name, agent string) error {
	if err := ValidName(agent); err != nil {
		return err
	}
	rec, err := o.loadRecord(name)
	if err != nil {
		return err
	}
	rec.Agent = agent
	return o.saveRecord(rec)
}

func (o *Overlay) saveRecord(rec overlayRecord) error {
	rec.DiskBytes, rec.SharedBytes = 0, 0
	b, err := json.MarshalIndent(rec, "", "  ")
	if err != nil {
		return err
	}
	tmp, err := os.CreateTemp(o.Index, ".tmp-*")
	if err != nil {
		return err
	}
	_, werr := tmp.Write(append(b, '\n'))
	cerr := tmp.Close()
	if err := errors.Join(werr, cerr); err != nil {
		_ = os.Remove(tmp.Name())
		return err
	}
	if err := os.Rename(tmp.Name(), o.recordPath(rec.Name)); err != nil {
		_ = os.Remove(tmp.Name())
		return err
	}
	return nil
}

// records reads every finished record; an empty one is a reservation and is skipped.
func (o *Overlay) records() ([]overlayRecord, error) {
	ents, err := os.ReadDir(o.Index)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var out []overlayRecord
	for _, e := range ents {
		name, ok := strings.CutSuffix(e.Name(), ".json")
		if !ok {
			continue
		}
		rec, err := o.loadRecord(name)
		if errors.Is(err, ErrNotFound) {
			continue
		}
		if err != nil {
			return nil, err
		}
		out = append(out, rec)
	}
	return out, nil
}

// measured fills in disk use from the layers: walking the merged view would
// stat every base file through the mount.
func (o *Overlay) measured(rec overlayRecord) Info {
	m := o.measure(Info{Path: o.layerDir(rec.Name)})
	info := rec.Info
	info.DiskBytes, info.SharedBytes = m.DiskBytes, m.SharedBytes
	return info
}

func (o *Overlay) Get(_ context.Context, name string) (Info, error) {
	rec, err := o.loadRecord(name)
	if err != nil {
		return Info{}, err
	}
	return o.measured(rec), nil
}

func (o *Overlay) List(_ context.Context) ([]Info, error) {
	recs, err := o.records()
	if err != nil {
		return nil, err
	}
	out := make([]Info, 0, len(recs))
	for _, r := range recs {
		out = append(out, o.measured(r))
	}
	return out, nil
}

// Lower says which base a workspace is mounted on: its commit and directory.
func (o *Overlay) Lower(name string) (sha, dir string, err error) {
	rec, err := o.loadRecord(name)
	if err != nil {
		return "", "", err
	}
	return rec.Lower, o.baseDir(rec.Lower), nil
}

// Sync brings the branch up to trunk with SyncDir and records the new Base. The
// lower layer does not move: files that differ from the old base are written to
// the upper layer by the rebase.
func (o *Overlay) Sync(ctx context.Context, name string) (SyncResult, error) {
	if err := o.attach(ctx, name); err != nil {
		return SyncResult{}, err
	}
	rec, err := o.loadRecord(name)
	if err != nil {
		return SyncResult{}, err
	}
	res, err := SyncDir(ctx, rec.Path, o.branch(), rec.Base)
	if err != nil || res.Status == Conflict {
		return res, err
	}
	rec.Base = res.Base
	if err := o.saveRecord(rec); err != nil {
		return SyncResult{}, err
	}
	return res, nil
}

func (o *Overlay) Exec(ctx context.Context, name string, c Cmd) (Result, error) {
	if err := o.attach(ctx, name); err != nil {
		return Result{}, err
	}
	return o.Local.Exec(ctx, name, c)
}

func (o *Overlay) PutFiles(ctx context.Context, name, dir string, tarball io.Reader) error {
	if err := o.attach(ctx, name); err != nil {
		return err
	}
	return o.Local.PutFiles(ctx, name, dir, tarball)
}

func (o *Overlay) GetFiles(ctx context.Context, name, path string) (io.ReadCloser, error) {
	if err := o.attach(ctx, name); err != nil {
		return nil, err
	}
	return o.Local.GetFiles(ctx, name, path)
}
