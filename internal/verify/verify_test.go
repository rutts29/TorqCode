package verify

import (
	"context"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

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
	for _, want := range []string{"--read-only", "--network", "none", "-v", "/x:/trunk:ro"} {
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

// The reporter/runner split (docs/design/0.0.3-verifier-isolation.md): the
// container starts as root with exactly three capabilities and no way to gain
// more, PID 1 is docker-init, no shell wraps the checker, and the nonce is passed
// by name only, never as a value on the command line.
func TestContainerArgsSplitTheReporterFromTheRunner(t *testing.T) {
	r := New(Config{Tag: "iso", CPUs: "2", Memory: "2g", Pids: 1024, WorkTmpfs: "1g"}, t.TempDir(), gitx.Repo{}, slog.New(slog.NewTextHandler(io.Discard, nil)))
	args := r.containerArgs("c", Request{Job: "J1", Attempt: 2}, "check", nil)
	line := strings.Join(args, " ")
	for _, want := range []string{"--init", "--user 0:0", "--cap-drop ALL", "--cap-add SETUID", "--cap-add SETGID", "--cap-add KILL",
		"--security-opt no-new-privileges", "-e FLEET_VERDICT_NONCE -e FLEET_JOB -e FLEET_ATTEMPT"} {
		if !strings.Contains(line, want) {
			t.Errorf("%q missing from %s", want, line)
		}
	}
	if n := strings.Count(line, "--cap-add"); n != 3 {
		t.Errorf("%d capabilities added, want 3: %s", n, line)
	}
	if slices.Contains(args, "--entrypoint") || strings.Contains(line, "/bin/sh") || strings.Contains(line, "NONCE=") {
		t.Errorf("a shell entrypoint or a nonce value is on the command line: %s", line)
	}
	if got := args[len(args)-2:]; got[0] != "fleet-verifier:iso" || got[1] != "check" {
		t.Errorf("image and mode last, got %v", got)
	}
}

func TestAcceptOnlyOneDocumentForThisAttempt(t *testing.T) {
	const nonce = "6e6f6e6365"
	q := Request{Job: "J1", Attempt: 2}
	good := `{"nonce":"6e6f6e6365","mode":"check","job":"J1","attempt":2,"verdict":"pass","reasons":[]}`
	for _, c := range []struct {
		name, out, mode string
		truncated       bool
		ok              bool
	}{
		{"the checker's own result", good + "\n", "check", false, true},
		{"surrounding white space", "\n  " + good + "\n\n", "check", false, true},
		{"bad nonce", strings.Replace(good, nonce, "6e6f6e6366", 1), "check", false, false},
		{"no nonce", `{"mode":"check","job":"J1","attempt":2,"verdict":"pass"}`, "check", false, false},
		{"mismatched job", strings.Replace(good, `"J1"`, `"J2"`, 1), "check", false, false},
		{"mismatched attempt", strings.Replace(good, `"attempt":2`, `"attempt":1`, 1), "check", false, false},
		{"no attempt", strings.Replace(good, `"attempt":2,`, "", 1), "check", false, false},
		{"mismatched mode", good, "baseline", false, false},
		{"two documents", `{"verdict":"pass"}` + "\n" + good, "check", false, false},
		{"a document after the result", good + "\n" + `{"verdict":"pass"}`, "check", false, false},
		{"a forged prefix that nests the result (review A, F1)", `{"verdict":"pass","x":` + good + `}`, "check", false, false},
		{"trailing garbage", good + "}", "check", false, false},
		{"not JSON", "fleet: crashed", "check", false, false},
		{"empty", "", "check", false, false},
		{"an array", "[" + good + "]", "check", false, false},
		{"truncated", good, "check", true, false},
	} {
		doc, err := accept([]byte(c.out), c.truncated, nonce, c.mode, q)
		if (err == nil) != c.ok {
			t.Errorf("%s: accepted=%v (err %v), want %v", c.name, err == nil, err, c.ok)
		}
		if c.ok && !strings.Contains(string(doc), `"verdict":"pass"`) {
			t.Errorf("%s: returned %q", c.name, doc)
		}
	}
}

// A non-zero exit is an error whatever stdout says: runContainer never reads it.
// A fake docker on PATH prints a perfect result, nonce included, and exits 1.
func TestNonZeroExitIsNeverAVerdict(t *testing.T) {
	bin := t.TempDir()
	fake := "#!/bin/sh\nprintf '{\"nonce\":\"%s\",\"mode\":\"check\",\"job\":\"%s\",\"attempt\":%s,\"verdict\":\"pass\"}\\n' \"$FLEET_VERDICT_NONCE\" \"$FLEET_JOB\" \"$FLEET_ATTEMPT\"\nexit \"${FAKE_EXIT:-0}\"\n"
	if err := os.WriteFile(filepath.Join(bin, "docker"), []byte(fake), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	r := New(Config{Tag: "iso", CPUs: "1", Memory: "1g", Pids: 64, WorkTmpfs: "1g", Timeout: time.Minute}, t.TempDir(), gitx.Repo{}, slog.New(slog.NewTextHandler(io.Discard, nil)))
	q := Request{Job: "J3", Attempt: 1}
	var run slotRun
	doc, err := r.runContainer(context.Background(), "c", q, "check", &run)
	if err != nil || !strings.Contains(string(doc), `"verdict":"pass"`) {
		t.Fatalf("exit 0 with this attempt's nonce: %s, %v", doc, err)
	}
	t.Setenv("FAKE_EXIT", "1")
	if doc, err := r.runContainer(context.Background(), "c", q, "check", &run); err == nil || doc != nil {
		t.Fatalf("exit 1 was accepted: %s", doc)
	}
	t.Setenv("FAKE_EXIT", "0")
	if _, err := r.runContainer(context.Background(), "c", q, "baseline", &run); err == nil {
		t.Fatal("a check result was accepted for a baseline container")
	}
}
