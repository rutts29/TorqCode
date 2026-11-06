package workspace

import (
	"archive/tar"
	"context"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"path"
	"path/filepath"
	"strings"
	"time"
)

// Exec runs a command with the workspace as its working directory. When the
// workspace has a venv, its bin directory leads PATH and VIRTUAL_ENV is set,
// so `python` and `pytest` mean the workspace's own. A command that exits
// non-zero is a Result; an error means it could not be run at all.
func (l *Local) Exec(ctx context.Context, name string, c Cmd) (Result, error) {
	info, err := l.load(name)
	if err != nil {
		return Result{}, err
	}
	if len(c.Argv) == 0 {
		return Result{}, errors.New("exec: empty command")
	}
	env := append(os.Environ(), "FLEET_WORKSPACE="+name, "UV_CACHE_DIR="+l.CacheDir)
	if info.Venv {
		venv := filepath.Join(info.Path, ".venv")
		env = append(env, "VIRTUAL_ENV="+venv, "PATH="+filepath.Join(venv, "bin")+string(os.PathListSeparator)+os.Getenv("PATH"))
	}
	prog := c.Argv[0]
	if info.Venv && !strings.ContainsRune(prog, '/') { // resolve against the venv before our own PATH
		if p := filepath.Join(info.Path, ".venv", "bin", prog); isExecutable(p) {
			prog = p
		}
	}
	cmd := exec.CommandContext(ctx, prog, c.Argv[1:]...)
	cmd.Dir, cmd.Env = info.Path, append(env, c.Env...)
	cmd.Stdin, cmd.Stdout, cmd.Stderr = c.Stdin, c.Stdout, c.Stderr
	cmd.WaitDelay = 5 * time.Second
	err = cmd.Run()
	var ee *exec.ExitError
	switch {
	case err == nil:
		return Result{}, nil
	case errors.As(err, &ee):
		return Result{ExitCode: ee.ExitCode()}, nil
	default:
		return Result{}, fmt.Errorf("exec %s: %w", c.Argv[0], err)
	}
}

// PutFiles extracts a tar stream under dir. Every path is resolved inside the
// workspace by os.Root, which refuses ".." and symlinks that leave it; only
// regular files and directories are accepted, and .git is off limits (code
// moves as git objects, not as files).
func (l *Local) PutFiles(_ context.Context, name, dir string, tarball io.Reader) error {
	info, err := l.load(name)
	if err != nil {
		return err
	}
	root, err := os.OpenRoot(info.Path)
	if err != nil {
		return err
	}
	defer func() { _ = root.Close() }()
	tr := tar.NewReader(tarball)
	for {
		h, err := tr.Next()
		if errors.Is(err, io.EOF) {
			return nil
		}
		if err != nil {
			return fmt.Errorf("read tar: %w", err)
		}
		rel := path.Join(dir, h.Name)
		if path.IsAbs(h.Name) || !fs.ValidPath(rel) || inDotGit(rel) {
			return fmt.Errorf("put: path %q is not allowed", h.Name)
		}
		switch h.Typeflag {
		case tar.TypeDir:
			if err := root.MkdirAll(rel, 0o755); err != nil {
				return err
			}
		case tar.TypeReg:
			if err := root.MkdirAll(path.Dir(rel), 0o755); err != nil {
				return err
			}
			f, err := root.OpenFile(rel, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, fs.FileMode(h.Mode).Perm()|0o600)
			if err != nil {
				return err
			}
			_, cerr := io.Copy(f, tr)
			if err := errors.Join(cerr, f.Close()); err != nil {
				return err
			}
		default:
			return fmt.Errorf("put: %q: only files and directories can be copied in", h.Name)
		}
	}
}

func inDotGit(rel string) bool { return rel == ".git" || strings.HasPrefix(rel, ".git/") }

// GetFiles returns a tar stream of a file or directory in the workspace.
// Symlinks are skipped, never followed.
func (l *Local) GetFiles(_ context.Context, name, p string) (io.ReadCloser, error) {
	info, err := l.load(name)
	if err != nil {
		return nil, err
	}
	p = path.Clean(p)
	if !fs.ValidPath(p) || inDotGit(p) {
		return nil, fmt.Errorf("get: path %q is not allowed", p)
	}
	root, err := os.OpenRoot(info.Path)
	if err != nil {
		return nil, err
	}
	if _, err := root.Lstat(p); err != nil {
		_ = root.Close()
		return nil, err
	}
	pr, pw := io.Pipe()
	go func() {
		defer func() { _ = root.Close() }()
		pw.CloseWithError(writeTar(root, p, pw))
	}()
	return pr, nil
}

func writeTar(root *os.Root, p string, w io.Writer) error {
	tw := tar.NewWriter(w)
	err := fs.WalkDir(root.FS(), p, func(fp string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if inDotGit(fp) || !(d.IsDir() || d.Type().IsRegular()) {
			if d.IsDir() {
				return fs.SkipDir
			}
			return nil
		}
		fi, err := d.Info()
		if err != nil {
			return err
		}
		h, err := tar.FileInfoHeader(fi, "")
		if err != nil {
			return err
		}
		h.Name = fp
		if d.IsDir() {
			h.Name += "/"
		}
		if err := tw.WriteHeader(h); err != nil || d.IsDir() {
			return err
		}
		f, err := root.Open(fp)
		if err != nil {
			return err
		}
		_, cerr := io.Copy(tw, f)
		return errors.Join(cerr, f.Close())
	})
	return errors.Join(err, tw.Close())
}

func isExecutable(p string) bool {
	fi, err := os.Stat(p)
	return err == nil && fi.Mode().IsRegular() && fi.Mode().Perm()&0o111 != 0
}
