package gitx

import (
	"context"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

// A cancelled git must take its children with it: git runs fetch, rebase and gc
// through child processes, and a child that outlives the cancel keeps writing into
// the repository after the caller believes the command is over.
func TestCancelKillsGitsChildren(t *testing.T) {
	dir := t.TempDir()
	r := Repo{Dir: dir, Env: []string{"GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_NOSYSTEM=1"}}
	must(t, r, "init", "--quiet")
	pidFile := filepath.Join(dir, "child.pid")
	ctx, cancel := context.WithCancel(context.Background())
	go func() {
		for {
			if _, err := os.Stat(pidFile); err == nil {
				cancel()
				return
			}
			time.Sleep(5 * time.Millisecond)
		}
	}()
	start := time.Now()
	// The child detaches its output, as git's own background helpers do, and sleeps.
	_, err := r.Run(ctx, "-c", "alias.slow=!sh -c 'echo $$ > "+pidFile+"; exec sleep 20 >/dev/null 2>&1'", "slow")
	if err == nil {
		t.Fatal("the cancelled command reported success")
	}
	if d := time.Since(start); d > 5*time.Second {
		t.Errorf("the cancel took %s to return", d)
	}
	b, rerr := os.ReadFile(pidFile)
	if rerr != nil {
		t.Fatal(rerr)
	}
	pid, _ := strconv.Atoi(strings.TrimSpace(string(b)))
	for range 100 { // the kill is delivered, then the child is reaped by init
		if syscall.Kill(pid, 0) != nil {
			return
		}
		time.Sleep(20 * time.Millisecond)
	}
	_ = syscall.Kill(pid, syscall.SIGKILL)
	t.Errorf("git's child %d was still running 2 s after the cancel", pid)
}
