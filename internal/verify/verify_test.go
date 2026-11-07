package verify

import (
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"slices"
	"testing"

	"github.com/rutts29/fleet/internal/gitx"
)

// Docker's default tmpfs is noexec, so a test that runs a helper it wrote gets exit
// 126 here and passes everywhere else. Both mounts must say exec, and the limits
// the sandbox relies on must still be there.
func TestContainerMountsAllowExecution(t *testing.T) {
	r := New(Config{Tag: "dev", CPUs: "2", Memory: "2g", Pids: 1024, WorkTmpfs: "1g"}, t.TempDir(), gitx.Repo{}, slog.New(slog.NewTextHandler(io.Discard, nil)))
	args := r.containerArgs("c", Request{Job: "J1", Attempt: 1}, "check", []string{"-v", "/x:/trunk:ro"})
	tmpfs := map[string]bool{}
	for i, a := range args {
		if a == "--tmpfs" {
			tmpfs[args[i+1]] = true
		}
	}
	if !tmpfs["/tmp:rw,exec"] || !tmpfs["/work:rw,exec,size=1g"] || len(tmpfs) != 2 {
		t.Errorf("tmpfs mounts: %v", tmpfs)
	}
	for _, want := range []string{"--read-only", "--network", "none", "--user", "10001:10001", "-v", "/x:/trunk:ro"} {
		if !slices.Contains(args, want) {
			t.Errorf("%q is gone from %v", want, args)
		}
	}
}

// The Go side must not undo what the dependency build compiled: without bytecode
// on a read-only mount, every subprocess of every test compiles from source.
func TestReadableKeepsBytecode(t *testing.T) {
	root := t.TempDir()
	pyc := filepath.Join(root, "pkg", "__pycache__", "m.cpython-312.pyc")
	if err := os.MkdirAll(filepath.Dir(pyc), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(pyc, []byte("bytecode"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := readable(root); err != nil {
		t.Fatal(err)
	}
	fi, err := os.Stat(pyc)
	if err != nil {
		t.Fatalf("readable removed the bytecode: %v", err)
	}
	if fi.Mode().Perm()&0o444 != 0o444 {
		t.Errorf("bytecode is not readable by the container's uid: %v", fi.Mode())
	}
}
