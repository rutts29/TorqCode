package verify

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/queue"
)

// Decisions row 25: a uv-locked repo (fastmcp) changes its dependencies through uv.lock,
// which the dependency-change rule did not read. A candidate that changes only uv.lock is
// a human step naming it, its result is not kept as the next baseline, and a uv.lock
// symlink is refused before the build as poetry.lock's is. A tree with no uv.lock keys
// exactly as before.
func TestUVLockChangeNeedsAHuman(t *testing.T) {
	fakeDocker(t)
	repo, shas := shrinkRepo(t)
	ctx := context.Background()
	stub := t.TempDir()
	if err := os.WriteFile(filepath.Join(stub, "build-deps.sh"), []byte("#!/bin/sh\nmkdir -p \"$2\"\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	r := New(Config{VerifierDir: stub, Timeout: time.Minute, Tag: "fake"}, t.TempDir(), repo, slog.New(slog.NewTextHandler(io.Discard, nil)))
	if err := os.WriteFile(filepath.Join(repo.Dir, "uv.lock"), []byte("version = 1\n[[package]]\nname = \"httpx\"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	for _, a := range [][]string{{"add", "-A"}, {"commit", "-qm", "add a uv lock"}} {
		if _, err := repo.Run(ctx, a...); err != nil {
			t.Fatal(err)
		}
	}
	cand, err := repo.Run(ctx, "rev-parse", "HEAD")
	if err != nil {
		t.Fatal(err)
	}
	v, err := r.Verify(ctx, Request{Job: "J1", Attempt: 1, Trunk: shas[2], Candidate: cand})
	if err != nil || v.Verdict != queue.VerdictNeedsHuman || len(v.Codes) != 1 || v.Codes[0] != DependencyBuildChanged ||
		len(v.Failing) != 1 || v.Failing[0].ID != "uv.lock" {
		t.Fatalf("a uv.lock change: %+v %v", v, err)
	}
	if _, err := os.Stat(filepath.Join(r.pendingDir(), cand+".json")); err == nil {
		t.Fatal("a result on other dependencies was kept as the next baseline")
	}

	// Keys: no uv.lock is the old key, byte for byte; a uv.lock changes it; a symlinked one is refused.
	trunk, _ := trees(t, "[project]\nname = \"x\"\n", "")
	if err := os.WriteFile(filepath.Join(trunk, "poetry.lock"), []byte("lock"), 0o644); err != nil {
		t.Fatal(err)
	}
	sum := sha256.Sum256([]byte("lock[project]\nname = \"x\"\n"))
	k1, err := depsKey(trunk)
	if err != nil || k1 != hex.EncodeToString(sum[:])[:16] {
		t.Fatalf("the key of a tree without uv.lock changed: %s %v", k1, err)
	}
	if err := os.WriteFile(filepath.Join(trunk, "uv.lock"), []byte("version = 1\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if k2, err := depsKey(trunk); err != nil || k2 == k1 {
		t.Fatalf("uv.lock does not change the key: %s %v", k2, err)
	}
	link, _ := trees(t, "[project]\nname = \"x\"\n", "")
	if err := os.Symlink("/dev/zero", filepath.Join(link, "uv.lock")); err != nil {
		t.Fatal(err)
	}
	if _, err := r.ensureDeps(ctx, link); err == nil || !strings.Contains(err.Error(), "uv.lock is not a regular file") {
		t.Fatalf("a symlinked uv.lock reached the build: %v", err)
	}
}
