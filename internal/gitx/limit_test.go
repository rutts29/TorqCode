package gitx

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// Output past Limit.Out kills the run and fails it: nothing past the cap is kept in memory.
func TestLimitOutKillsTheRun(t *testing.T) {
	r := repo(t)
	write(t, r, "big.txt", strings.Repeat("0123456789abcdef\n", 64<<10)) // 1 MiB
	commitAll(t, r, "big")
	lim := r
	lim.Limit = Limit{Out: 64 << 10}
	t0 := time.Now()
	out, err := lim.Run(context.Background(), "cat-file", "blob", "HEAD:big.txt")
	if !errors.Is(err, ErrLimit) || out != "" {
		t.Fatalf("1 MiB of output under a 64 KiB cap: err %v, %d bytes kept", err, len(out))
	}
	if d := time.Since(t0); d > 3*time.Second {
		t.Fatalf("the run was not killed at the cap: %v", d)
	}
	if got := must(t, r, "cat-file", "-s", "HEAD:big.txt"); got != "1114112" {
		t.Fatalf("an unbounded run reads it whole: %s", got)
	}
}

// A file written past Limit.File kills git (SIGXFSZ) and fails the run with ErrLimit.
func TestLimitFileStopsALargeWrite(t *testing.T) {
	r := repo(t)
	var b strings.Builder
	for i := range 200000 {
		b.WriteString(strings.Repeat("x", i%40) + "\n") // compresses poorly enough to pass 64 KiB
	}
	write(t, r, "big.txt", b.String()+strings.Repeat("y", 1)) // ~4 MB
	lim := r
	lim.Limit = Limit{File: 4 << 10}
	if _, err := lim.Run(context.Background(), "hash-object", "-w", "big.txt"); !errors.Is(err, ErrLimit) {
		t.Fatalf("a 4 KiB file limit on a write of a larger object: %v", err)
	}
	if _, err := r.Run(context.Background(), "hash-object", "-w", "big.txt"); err != nil {
		t.Fatalf("unbounded, it writes: %v", err)
	}
}

// Limit.Mem caps the address space: git cannot even start under a tiny one, and works under a sane one.
func TestLimitMem(t *testing.T) {
	r := repo(t)
	write(t, r, "a.txt", "a\n")
	commitAll(t, r, "a")
	tiny := r
	tiny.Limit = Limit{Mem: 1 << 20}
	if _, err := tiny.Run(context.Background(), "rev-parse", "HEAD"); err == nil {
		t.Fatal("git ran in 1 MiB of address space: the limit was not applied")
	}
	sane := r
	sane.Limit = Limit{Mem: 1 << 30, File: 64 << 20, Out: 1 << 20}
	if got, err := sane.Run(context.Background(), "rev-parse", "HEAD"); err != nil || len(got) != 40 {
		t.Fatalf("under sane limits git runs: %q %v", got, err)
	}
	// git is not looked up in the working directory: a planted ./git never runs.
	write(t, r, "git", "#!/bin/sh\ntouch planted-ran\n")
	if err := os.Chmod(filepath.Join(r.Dir, "git"), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", ".:"+os.Getenv("PATH"))
	if _, err := sane.Run(context.Background(), "rev-parse", "HEAD"); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(r.Dir, "planted-ran")); err == nil {
		t.Fatal("a git planted in the working directory ran")
	}
	// An argument the shell would expand stays an argument.
	if _, err := sane.Run(context.Background(), "rev-parse", "--verify", "$(touch pwned)"); err == nil {
		t.Fatal("a bogus revision resolved")
	}
	if _, err := sane.Run(context.Background(), "ls-files", "--error-unmatch", "pwned"); err == nil {
		t.Fatal("the shell ran an argument")
	}
}
