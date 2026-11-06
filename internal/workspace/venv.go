package workspace

import (
	"bytes"
	"context"
	_ "embed"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
)

//go:embed lock2req.py
var lock2req string

// ErrNoLockfile: v0 reads poetry.lock, which is what the benchmark repo (Rich) uses.
var ErrNoLockfile = errors.New("no poetry.lock in the checkout: v0 builds venvs from it")

// buildVenv makes <ws>/.venv with uv from the trunk lockfile. Package files
// come out of fleet's own uv cache (CacheDir) by hardlink where the
// filesystem allows it (uv's default on Linux), so N venvs cost directories
// and inodes, not N copies of the packages. The project itself is put on the
// path with a .pth file that names the workspace: an editable install would
// need the build backend from the network.
//
// Isolation, stated honestly. The cache is fleet's, not the human's
// ~/.cache/uv, and its files are made read-only after each install. A
// hardlinked venv file IS the cache file: a write through one would change
// every workspace that links it. Read-only mode makes that fail for any
// ordinary write, but the agent runs as the same uid, so it can chmod and
// write anyway: that is a speed bump, not a boundary. The verifier does not
// depend on this cache: it builds /deps from the lockfile into a fresh
// directory with --link-mode=copy. Set UV_LINK_MODE=copy to give a workspace
// its own copies at the cost of disk.
func (l *Local) buildVenv(ctx context.Context, ws, python string) error {
	if _, err := os.Stat(filepath.Join(ws, "poetry.lock")); errors.Is(err, fs.ErrNotExist) {
		return ErrNoLockfile
	}
	if python == "" {
		python = l.Python
	}
	if python == "" {
		python = DefaultPython
	}
	venv := filepath.Join(ws, ".venv")
	env := append(os.Environ(), "UV_CACHE_DIR="+l.CacheDir)

	req, err := run(ctx, ws, env, nil, "python3", "-I", "-c", lock2req, ws)
	if err != nil {
		return fmt.Errorf("read lockfile: %w", err)
	}
	if _, err := run(ctx, ws, env, nil, "uv", "venv", "--quiet", "--python", python, venv); err != nil {
		return err
	}
	if _, err := run(ctx, ws, env, strings.NewReader(req), "uv", "pip", "install", "--quiet",
		"--python", filepath.Join(venv, "bin", "python"), "--no-deps", "--require-hashes", "--only-binary", ":all:", "-r", "-"); err != nil {
		return err
	}
	site, err := filepath.Glob(filepath.Join(venv, "lib", "python*", "site-packages"))
	if err != nil || len(site) != 1 {
		return fmt.Errorf("find site-packages in %s: %v", venv, err)
	}
	if err := os.WriteFile(filepath.Join(site[0], "fleet-workspace.pth"), []byte(ws+"\n"), 0o644); err != nil {
		return err
	}
	return readOnlyCache(l.CacheDir)
}

// run runs a command and returns stdout; failure carries stderr.
func run(ctx context.Context, dir string, env []string, stdin *strings.Reader, argv ...string) (string, error) {
	cmd := exec.CommandContext(ctx, argv[0], argv[1:]...)
	cmd.Dir, cmd.Env = dir, env
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	if stdin != nil {
		cmd.Stdin = stdin
	}
	if err := cmd.Run(); err != nil {
		return "", fmt.Errorf("%s: %w: %s", strings.Join(argv[:min(len(argv), 3)], " "), err, strings.TrimSpace(errb.String()))
	}
	return out.String(), nil
}

// readOnlyCache removes write permission from the extracted wheels in uv's
// cache (archive-v0): the code and data an agent could be tempted to patch.
// Directories stay writable so uv can add and prune, and *.dist-info files
// stay as they are because uv rewrites RECORD through its hardlink on every
// install (measured: a read-only RECORD fails the next install with EACCES).
func readOnlyCache(cache string) error {
	return filepath.WalkDir(filepath.Join(cache, "archive-v0"), func(p string, d fs.DirEntry, err error) error {
		if err != nil || !d.Type().IsRegular() || strings.HasSuffix(filepath.Dir(p), ".dist-info") {
			return err
		}
		fi, err := d.Info()
		if err != nil || fi.Mode().Perm()&0o222 == 0 {
			return err
		}
		return os.Chmod(p, fi.Mode().Perm()&^0o222)
	})
}

// LinkMode reports how a venv's package files were placed: "hardlink" when
// they share an inode with another path (the cache), "copy" otherwise
// (copy, or a clone/reflink, which ext4 does not have).
func LinkMode(venv string) (string, error) {
	site, err := filepath.Glob(filepath.Join(venv, "lib", "python*", "site-packages"))
	if err != nil || len(site) != 1 {
		return "", fmt.Errorf("find site-packages in %s: %v", venv, err)
	}
	mode := ""
	err = filepath.WalkDir(site[0], func(p string, d fs.DirEntry, err error) error {
		if err != nil || !d.Type().IsRegular() || !strings.HasSuffix(p, ".py") || strings.HasSuffix(p, ".pth") {
			return err
		}
		fi, err := d.Info()
		if err != nil {
			return err
		}
		mode = "copy"
		if st, ok := fi.Sys().(*syscall.Stat_t); ok && st.Nlink > 1 {
			mode = "hardlink"
		}
		return fs.SkipAll
	})
	if err == nil && mode == "" {
		err = errors.New("no .py file in " + site[0])
	}
	return mode, err
}
