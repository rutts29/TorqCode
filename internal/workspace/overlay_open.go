package workspace

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
)

// Backend is what fleet and fleetd use of a provider, on top of the Provider
// surface: where a workspace is, an agent's checkouts, and sync.
type Backend interface {
	Provider
	Lookup(name string) (path, agent string, err error)
	PathsOf(agent string) ([]string, error)
	Sync(ctx context.Context, name string) (SyncResult, error)
	// Assign gives the workspace to another agent: the human's step after revoking the
	// agent it was made for (`fleet agent setup NEW --workspace W --take-over`).
	Assign(name, agent string) error
}

var (
	_ Backend = (*Local)(nil)
	_ Backend = (*Overlay)(nil)
)

// Open returns the provider .fleet/config.json asks for in workspace_provider:
// "overlay", or "local" (the default, also when the key or the file is absent).
// A fleet uses one provider: each keeps its own records.
func Open(fleetDir, root string) (Backend, error) {
	name, err := configuredProvider(fleetDir)
	if err != nil {
		return nil, err
	}
	switch name {
	case "", "local":
		return NewLocal(fleetDir, root)
	case "overlay":
		return NewOverlay(fleetDir, root, nil)
	default:
		return nil, fmt.Errorf("config workspace_provider %q: want \"local\" or \"overlay\"", name)
	}
}

// IndexDir is where the configured provider keeps its records. Where config.json
// cannot be read it answers Local's, the same answer as before this file existed.
func IndexDir(fleetDir string) string {
	if name, err := configuredProvider(fleetDir); err == nil && name == "overlay" {
		return filepath.Join(fleetDir, overlayIndex)
	}
	return filepath.Join(fleetDir, "workspaces")
}

// configuredProvider reads its own key from config.json, as configuredRoot does.
func configuredProvider(fleetDir string) (string, error) {
	b, err := os.ReadFile(filepath.Join(fleetDir, "config.json"))
	if errors.Is(err, fs.ErrNotExist) {
		return "", nil
	}
	if err != nil {
		return "", fmt.Errorf("read config: %w", err)
	}
	var c struct {
		WorkspaceProvider string `json:"workspace_provider"`
	}
	if err := json.Unmarshal(b, &c); err != nil {
		return "", fmt.Errorf("parse config: %w", err)
	}
	return c.WorkspaceProvider, nil
}
