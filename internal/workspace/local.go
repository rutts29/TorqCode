package workspace

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"time"

	"github.com/rutts29/fleet/internal/gitx"
)

// Local is the v0 provider: each workspace is its own git repository whose
// objects/info/alternates points at trunk.git's object store, so a checkout
// costs the working files, not the history (Spec.Standalone trades that for a
// repository that works from inside a container). It is not `git worktree add`
// against trunk: a worktree shares refs with trunk, so an agent could move
// main (adversarial finding A13). Here the only thing shared is the
// object store, and trunk is reachable only through a fetch-only remote.
type Local struct {
	Trunk    string // trunk.git, owned by fleetd
	Index    string // directory of one JSON record per workspace
	Root     string // where new workspaces are created
	CacheDir string // uv cache owned by fleet, never the human's ~/.cache/uv
	Python   string // venv interpreter; "" means DefaultPython
	Branch   string // trunk's branch; "" means main
}

const (
	// DefaultPython matches the verifier image, so a workspace venv and the
	// verifier run the same interpreter.
	DefaultPython = "3.12"
	// disabledPush is the push URL of the trunk remote: it is not a URL, so
	// any push through the remote fails with this text in front of the agent.
	disabledPush = "DISABLED-by-fleet-landing-goes-through-land_submit"
)

var _ Provider = (*Local)(nil)

// NewLocal builds the provider for the .fleet directory fleetDir. root
// overrides where workspaces are created; "" means workspace_root from
// config.json, else DefaultRoot.
func NewLocal(fleetDir, root string) (*Local, error) {
	fleetDir, err := filepath.Abs(fleetDir)
	if err != nil {
		return nil, err
	}
	l := &Local{
		Trunk:    filepath.Join(fleetDir, "trunk.git"),
		Index:    filepath.Join(fleetDir, "workspaces"),
		CacheDir: filepath.Join(StateDir(), "uv-cache"),
	}
	if root == "" {
		root, err = configuredRoot(fleetDir)
		if err != nil {
			return nil, err
		}
	}
	if root == "" {
		root = DefaultRoot(l.Trunk)
	}
	if l.Root, err = filepath.Abs(root); err != nil {
		return nil, err
	}
	return l, nil
}

// StateDir is $XDG_STATE_HOME/fleet, else ~/.local/state/fleet.
func StateDir() string {
	if d := os.Getenv("XDG_STATE_HOME"); d != "" {
		return filepath.Join(d, "fleet")
	}
	home, err := os.UserHomeDir()
	if err != nil {
		home = os.TempDir()
	}
	return filepath.Join(home, ".local", "state", "fleet")
}

// DefaultRoot is outside the human's checkout, so a workspace does not
// inherit the repository's CLAUDE.md through its parent directories. The
// repo id is the repo's directory name plus a hash of trunk.git's path.
func DefaultRoot(trunk string) string {
	abs, err := filepath.Abs(trunk)
	if err != nil {
		abs = trunk
	}
	sum := sha256.Sum256([]byte(abs))
	id := filepath.Base(filepath.Dir(filepath.Dir(abs))) + "-" + hex.EncodeToString(sum[:4])
	return filepath.Join(StateDir(), "workspaces", id)
}

// configuredRoot reads workspace_root from .fleet/config.json. The file
// belongs to the API package; this reads only its own key and ignores the rest.
func configuredRoot(fleetDir string) (string, error) {
	b, err := os.ReadFile(filepath.Join(fleetDir, "config.json"))
	if errors.Is(err, os.ErrNotExist) {
		return "", nil
	}
	if err != nil {
		return "", fmt.Errorf("read config: %w", err)
	}
	var c struct {
		WorkspaceRoot string `json:"workspace_root"`
	}
	if err := json.Unmarshal(b, &c); err != nil {
		return "", fmt.Errorf("parse config: %w", err)
	}
	if c.WorkspaceRoot != "" && !filepath.IsAbs(c.WorkspaceRoot) {
		return "", fmt.Errorf("config workspace_root %q must be an absolute path", c.WorkspaceRoot)
	}
	return c.WorkspaceRoot, nil
}

func (l *Local) Name() string { return "local-clone" }

// Caps: a plain directory has no snapshot, fork, pause or port mapping.
func (l *Local) Caps() Caps { return Caps{} }

func (l *Local) branch() string {
	if l.Branch == "" {
		return "main"
	}
	return l.Branch
}

func (l *Local) recordPath(name string) string { return filepath.Join(l.Index, name+".json") }

// Create reserves the name by creating its record exclusively, so two
// concurrent creates of one name cannot both win, then builds the checkout.
// A failure removes everything it made.
func (l *Local) Create(ctx context.Context, s Spec) (info Info, err error) {
	if s.Agent == "" {
		s.Agent = s.Name
	}
	if err := ValidName(s.Name); err != nil {
		return Info{}, err
	}
	if err := ValidName(s.Agent); err != nil {
		return Info{}, err
	}
	if err := os.MkdirAll(l.Index, 0o700); err != nil {
		return Info{}, fmt.Errorf("make index: %w", err)
	}
	f, err := os.OpenFile(l.recordPath(s.Name), os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
	if errors.Is(err, fs.ErrExist) {
		return Info{}, fmt.Errorf("%w: %s", ErrExists, s.Name)
	}
	if err != nil {
		return Info{}, fmt.Errorf("reserve %s: %w", s.Name, err)
	}
	if err := f.Close(); err != nil {
		return Info{}, err
	}
	info = Info{Name: s.Name, Agent: s.Agent, Path: filepath.Join(l.Root, s.Name), Branch: "agent/" + s.Agent, Standalone: s.Standalone, Created: time.Now().UTC().Truncate(time.Second)}
	defer func() {
		if err != nil {
			// Not Destroy: it refuses a half-built directory (no alternates yet) on purpose.
			_ = os.RemoveAll(info.Path)
			_ = os.Remove(l.recordPath(s.Name))
		}
	}()
	if err := l.guardTrunk(); err != nil {
		return Info{}, err
	}
	if err := l.checkout(ctx, &info, s); err != nil {
		return Info{}, err
	}
	if s.WithVenv {
		if err := l.buildVenv(ctx, info.Path, s.Python); err != nil {
			return Info{}, err
		}
		info.Venv = true
		if info.VenvLink, err = LinkMode(filepath.Join(info.Path, ".venv")); err != nil {
			return Info{}, err
		}
	}
	if err := l.save(info); err != nil {
		return Info{}, err
	}
	return l.measure(info), nil
}

// guardTrunk makes trunk.git refuse pushes by a pre-receive hook, so that
// `git push /path/to/trunk.git` from a workspace fails loudly instead of
// moving main. fleetd lands with `git update-ref`, which runs no receive
// hooks, so it is unaffected. An existing hook is left alone. This is
// configuration, not a security boundary: same-uid access can delete the
// hook or call update-ref on trunk.git directly (out of scope, brief §6).
func (l *Local) guardTrunk() error {
	hook := filepath.Join(l.Trunk, "hooks", "pre-receive")
	if _, err := os.Stat(hook); err == nil {
		return nil
	}
	if err := os.MkdirAll(filepath.Dir(hook), 0o755); err != nil {
		return err
	}
	return os.WriteFile(hook, []byte(guardHook), 0o755)
}

const guardHook = "#!/bin/sh\necho 'fleet: trunk.git takes no pushes; landing goes through land_submit' >&2\nexit 1\n"

// checkout makes the repository: empty template (no sample hooks), alternates
// onto trunk's objects (or its own copy, when standalone), a fetch-only trunk
// remote and no origin, then the agent's branch at trunk's tip.
func (l *Local) checkout(ctx context.Context, info *Info, s Spec) error {
	if err := os.MkdirAll(l.Root, 0o755); err != nil {
		return fmt.Errorf("make root: %w", err)
	}
	if _, err := gitx.Run(ctx, l.Root, "init", "--quiet", "--template=", "--initial-branch="+info.Branch, info.Path); err != nil {
		return err
	}
	gitDir := filepath.Join(info.Path, ".git")
	trunkObjects, err := filepath.Abs(filepath.Join(l.Trunk, "objects"))
	if err != nil {
		return err
	}
	if !s.Standalone {
		if err := os.MkdirAll(filepath.Join(gitDir, "objects", "info"), 0o755); err != nil {
			return err
		}
		if err := os.WriteFile(filepath.Join(gitDir, "objects", "info", "alternates"), []byte(trunkObjects+"\n"), 0o644); err != nil {
			return err
		}
	}
	// No gc or repack here: a full repack would copy trunk's objects into the workspace.
	excludes := "# fleet workspace\n.venv/\n__pycache__/\n.pytest_cache/\n"
	if err := os.MkdirAll(filepath.Join(gitDir, "info"), 0o755); err != nil {
		return err
	}
	if err := os.WriteFile(filepath.Join(gitDir, "info", "exclude"), []byte(excludes), 0o644); err != nil {
		return err
	}
	// One write instead of nine `git config` spawns: process starts, not
	// git's own work, dominated create time on a small tree.
	trunkURL := s.TrunkURL
	if trunkURL == "" {
		trunkURL = l.Trunk
	}
	for _, v := range []string{trunkURL, info.Agent, info.Name, filepath.Dir(l.Index)} {
		if strings.ContainsAny(v, "\n\r") {
			return fmt.Errorf("refusing a path or name with a newline: %q", v)
		}
	}
	cfg := fmt.Sprintf(`[remote "trunk"]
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
`, cfgQuote(trunkURL), disabledPush, info.Agent, info.Agent, cfgQuote(info.Name), cfgQuote(filepath.Dir(l.Index)))
	f, err := os.OpenFile(filepath.Join(gitDir, "config"), os.O_APPEND|os.O_WRONLY, 0)
	if err != nil {
		return err
	}
	if _, err := f.WriteString(cfg); err != nil {
		_ = f.Close()
		return err
	}
	if err := f.Close(); err != nil {
		return err
	}
	// Trunk's tip, read from trunk.git itself. The objects are already visible
	// through alternates, so this records the remote-tracking ref directly:
	// a `git fetch` would walk the whole tree for its connectivity check,
	// which costs time proportional to the files (Sync does fetch, on demand).
	tip, err := gitx.Run(ctx, info.Path, "--git-dir", l.Trunk, "rev-parse", "--verify", "refs/heads/"+l.branch())
	if err != nil {
		return err
	}
	trackRef := "refs/remotes/trunk/" + l.branch()
	if s.Standalone {
		// A fetch by path, not a hardlinking clone: trunk's object files must not
		// share an inode with a tree an agent owns, since the owner can chmod and
		// rewrite them. It also brings only what main reaches, so nothing of
		// another agent's candidate comes along. The URL above is for the agent.
		if _, err := gitx.Run(ctx, info.Path, "fetch", "--quiet", "--no-tags", l.Trunk, "+refs/heads/"+l.branch()+":"+trackRef); err != nil {
			return err
		}
	} else if _, err := gitx.Run(ctx, info.Path, "update-ref", trackRef, tip); err != nil {
		return err
	}
	if _, err := gitx.Run(ctx, info.Path, "checkout", "--quiet", "-b", info.Branch, trackRef); err != nil {
		return err
	}
	info.Base = tip
	return nil
}

// cfgQuote quotes a git-config value: double quotes, with backslash and
// double quote escaped.
func cfgQuote(s string) string {
	return `"` + strings.NewReplacer(`\`, `\\`, `"`, `\"`).Replace(s) + `"`
}

// save writes the record by temp file and rename, so a reader never sees half of it.
func (l *Local) save(info Info) error {
	info.DiskBytes, info.SharedBytes = 0, 0
	b, err := json.MarshalIndent(info, "", "  ")
	if err != nil {
		return err
	}
	tmp, err := os.CreateTemp(l.Index, ".tmp-*")
	if err != nil {
		return err
	}
	_, werr := tmp.Write(append(b, '\n'))
	cerr := tmp.Close()
	if err := errors.Join(werr, cerr); err != nil {
		_ = os.Remove(tmp.Name())
		return err
	}
	if err := os.Rename(tmp.Name(), l.recordPath(info.Name)); err != nil {
		_ = os.Remove(tmp.Name())
		return err
	}
	return nil
}

// load reads one record. A reserved name whose creation has not finished
// (or died) has an empty record and counts as not found.
func (l *Local) load(name string) (Info, error) {
	if err := ValidName(name); err != nil {
		return Info{}, err
	}
	b, err := os.ReadFile(l.recordPath(name))
	if errors.Is(err, fs.ErrNotExist) || (err == nil && len(b) == 0) {
		return Info{}, fmt.Errorf("%w: %s", ErrNotFound, name)
	}
	if err != nil {
		return Info{}, err
	}
	var info Info
	if err := json.Unmarshal(b, &info); err != nil {
		return Info{}, fmt.Errorf("parse record %s: %w", name, err)
	}
	if info.Name != name {
		return Info{}, fmt.Errorf("record %s names %q", name, info.Name)
	}
	return info, nil
}

// Lookup says where a workspace is and whose it is, without measuring its disk
// use: fleetd asks on every land_submit, and the agent names the workspace, not
// the path.
func (l *Local) Lookup(name string) (path, agent string, err error) {
	info, err := l.load(name)
	if err != nil {
		return "", "", err
	}
	return info.Path, info.Agent, nil
}

// Assign records agent as the workspace's owner; fleetd reads the record on each landing.
func (l *Local) Assign(name, agent string) error {
	if err := ValidName(agent); err != nil {
		return err
	}
	info, err := l.load(name)
	if err != nil {
		return err
	}
	info.Agent = agent
	return l.save(info)
}

// PathsOf lists the checkouts of an agent's workspaces. fleetd asks on an agent's
// calls, for the early warning; the index is one small file per workspace.
func (l *Local) PathsOf(agent string) ([]string, error) {
	ents, err := os.ReadDir(l.Index)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var out []string
	for _, e := range ents {
		name, ok := strings.CutSuffix(e.Name(), ".json")
		if !ok {
			continue
		}
		info, err := l.load(name)
		if errors.Is(err, ErrNotFound) {
			continue
		}
		if err != nil {
			return nil, err
		}
		if info.Agent == agent {
			out = append(out, info.Path)
		}
	}
	return out, nil
}

func (l *Local) Get(_ context.Context, name string) (Info, error) {
	info, err := l.load(name)
	if err != nil {
		return Info{}, err
	}
	return l.measure(info), nil
}

func (l *Local) List(_ context.Context) ([]Info, error) {
	ents, err := os.ReadDir(l.Index)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var out []Info
	for _, e := range ents {
		name, ok := strings.CutSuffix(e.Name(), ".json")
		if !ok {
			continue
		}
		info, err := l.load(name)
		if errors.Is(err, ErrNotFound) {
			continue
		}
		if err != nil {
			return nil, err
		}
		out = append(out, l.measure(info))
	}
	slices.SortFunc(out, func(a, b Info) int { return strings.Compare(a.Name, b.Name) })
	return out, nil
}

// Destroy removes the checkout, then the record, so a crash in between
// leaves a record that a repeat finishes. A name with no record is a no-op.
func (l *Local) Destroy(_ context.Context, name string) error {
	if err := ValidName(name); err != nil {
		return err
	}
	b, err := os.ReadFile(l.recordPath(name))
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	var info Info
	path := filepath.Join(l.Root, name)
	if json.Unmarshal(b, &info) == nil && info.Path != "" {
		path = info.Path
	}
	// A record is data on disk, and workspaces can live under several roots
	// (--root), so do not trust it blindly: only delete a directory that is
	// named for the workspace and carries the file Create leaves there: the
	// alternates file, or for a standalone workspace a repository's HEAD.
	marker := filepath.Join(path, ".git", "objects", "info", "alternates")
	if info.Standalone {
		marker = filepath.Join(path, ".git", "HEAD")
	}
	if _, err := os.Lstat(path); err == nil {
		if _, err := os.Stat(marker); err != nil || filepath.Base(path) != name {
			return fmt.Errorf("record %s points at %s, which is not a fleet workspace: not deleting it", name, path)
		}
	}
	if err := os.RemoveAll(path); err != nil {
		return fmt.Errorf("remove %s: %w", path, err)
	}
	if err := os.Remove(l.recordPath(name)); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	return nil
}

// measure fills in disk use. Blocks are allocated 512-byte units, not file
// sizes, each (device, inode) counted once.
func (l *Local) measure(info Info) Info {
	type key struct{ dev, ino uint64 }
	seen := map[key]bool{}
	_ = filepath.WalkDir(info.Path, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return nil
		}
		fi, err := d.Info()
		if err != nil {
			return nil
		}
		st, ok := fi.Sys().(*syscall.Stat_t)
		if !ok {
			return nil
		}
		k := key{uint64(st.Dev), uint64(st.Ino)}
		if seen[k] {
			return nil
		}
		seen[k] = true
		bytes := st.Blocks * 512
		info.DiskBytes += bytes
		if !fi.IsDir() && st.Nlink > 1 {
			info.SharedBytes += bytes
		}
		return nil
	})
	return info
}
