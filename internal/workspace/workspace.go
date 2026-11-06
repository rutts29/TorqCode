// Package workspace is where one agent works: an isolated checkout of trunk
// that cannot write to trunk. Provider is the seam: the v0 provider (Local)
// is a clone sharing trunk's object store; overlay, microVM and hosted
// providers fit behind the same interface without changing callers.
//
// Code moves between a workspace and fleetd as git objects, not through this
// interface: for Local, fleetd fetches straight from Info.Path. PutFiles and
// GetFiles move everything else (configs, fixtures, logs) as tar streams.
package workspace

import (
	"context"
	"errors"
	"fmt"
	"io"
	"regexp"
	"strings"
	"time"
)

var (
	ErrNotFound = errors.New("workspace not found")
	ErrExists   = errors.New("workspace already exists")
	ErrBadName  = errors.New("invalid name: use letters, digits, '.', '_' or '-', starting with a letter or digit, at most 64 characters")
	ErrDirty    = errors.New("workspace has uncommitted changes: commit or stash them first")
)

var nameRE = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`)

// ValidName reports whether s is usable as a workspace or agent name. The
// same rule keeps names safe as directory names and as git branch names.
func ValidName(s string) error {
	if !nameRE.MatchString(s) || strings.Contains(s, "..") || strings.HasSuffix(s, ".") || strings.HasSuffix(s, ".lock") {
		return fmt.Errorf("%w: %q", ErrBadName, s)
	}
	return nil
}

// Spec asks a provider for a workspace.
type Spec struct {
	Name     string
	Agent    string // defaults to Name
	WithVenv bool   // also build a Python venv from the trunk lockfile
	Python   string // interpreter for the venv; "" means DefaultPython
	// Standalone makes a self-contained repository with no objects/info/alternates.
	// An alternates file holds a path, and a workspace bind-mounted into a
	// container has two: the host's breaks inside, the container's breaks outside.
	Standalone bool
	// TrunkURL is the trunk remote's fetch URL as the workspace's own git sees it,
	// for example a read-only mount in a container. "" means trunk.git's host path.
	TrunkURL string
}

// Info describes one workspace.
type Info struct {
	Name   string `json:"name"`
	Agent  string `json:"agent"`
	Path   string `json:"path"`   // the checkout; fleetd fetches from here
	Branch string `json:"branch"` // the agent's branch, never trunk's
	Base   string `json:"base"`   // the trunk commit the branch is based on
	Venv   bool   `json:"venv"`
	// VenvLink is how the venv's package files were placed: "hardlink" (shared
	// with fleet's uv cache) or "copy".
	VenvLink string `json:"venv_link,omitempty"`
	// Standalone: the repository holds its own objects (no alternates).
	Standalone bool      `json:"standalone,omitempty"`
	Created    time.Time `json:"created"`
	// Disk use is allocated blocks, not apparent size, each inode counted
	// once. SharedBytes is the part held by hardlinked files (a venv built
	// from uv's cache): it is real on disk but shared, so it is not the
	// marginal cost of this workspace.
	DiskBytes   int64 `json:"disk_bytes"`
	SharedBytes int64 `json:"shared_bytes"`
}

// Cmd is one command to run inside a workspace. Nil Stdout/Stderr discard.
type Cmd struct {
	Argv   []string
	Env    []string // extra KEY=VALUE, applied over the provider's own
	Stdin  io.Reader
	Stdout io.Writer
	Stderr io.Writer
}

// Result is how a command ended. A non-zero exit is a Result, not an error.
type Result struct {
	ExitCode int `json:"exit_code"`
}

// Caps says which optional interfaces a provider implements. Callers check
// the flag, then type-assert, so a provider without a capability carries no
// stub that returns "unsupported".
type Caps struct {
	Snapshot bool
	Fork     bool
	Pause    bool
	Ports    bool
}

// Provider is the mandatory surface.
type Provider interface {
	Name() string
	Caps() Caps
	Create(ctx context.Context, s Spec) (Info, error)
	Get(ctx context.Context, name string) (Info, error)
	List(ctx context.Context) ([]Info, error)
	Exec(ctx context.Context, name string, c Cmd) (Result, error)
	// PutFiles extracts a tar stream into dir (relative to the workspace root).
	PutFiles(ctx context.Context, name, dir string, tarball io.Reader) error
	// GetFiles returns a tar stream of the file or directory at path.
	GetFiles(ctx context.Context, name, path string) (io.ReadCloser, error)
	// Destroy removes the workspace. Destroying one that is gone is not an error.
	Destroy(ctx context.Context, name string) error
}

// Optional capabilities, gated by Caps.
type (
	Snapshotter interface {
		Snapshot(ctx context.Context, name, label string) (id string, err error)
	}
	Forker interface {
		Fork(ctx context.Context, name string, n int) ([]Info, error)
	}
	Pauser interface {
		Pause(ctx context.Context, name string) error
		Resume(ctx context.Context, name string) error
	}
	PortMapper interface {
		PortURL(ctx context.Context, name string, port int) (string, error)
	}
)
