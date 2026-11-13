// Package gitx drives the git CLI. fleet never links a git library: what it
// does to a repository is exactly what a human could type.
package gitx

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"regexp"
	"slices"
	"strings"
	"syscall"
	"time"
)

// Run runs git with args in dir and returns trimmed stdout. A failure
// carries the command and git's stderr.
func Run(ctx context.Context, dir string, args ...string) (string, error) {
	return Repo{Dir: dir}.Run(ctx, args...)
}

// Repo runs git against one repository, with the human's global and system
// config kept out: their merge settings, hooks path or fsmonitor must not
// change what fleetd does to trunk, or the same log could give another tree.
type Repo struct {
	Dir   string   // the working directory for git
	Env   []string // extra environment
	Limit Limit    // bounds on each run; the zero Limit bounds nothing
}

// Limit bounds one git run, for a caller that runs git over content an agent controls
// (the overlap check). Zero fields are unbounded. File and Mem are the process's own
// limits, set by the shell that execs git, so they hold for every child git starts.
type Limit struct {
	Out  int   // bytes of stdout kept: past it the run is killed and fails with ErrLimit
	File int64 // bytes of any one file the run writes (RLIMIT_FSIZE): past it git dies of SIGXFSZ, ErrLimit
	Mem  int64 // bytes of address space (RLIMIT_AS): past it an allocation fails and git exits with an error
}

// ErrLimit is a run that hit its Limit's Out or File.
var ErrLimit = errors.New("git hit a limit set on the run")

// Run runs git and returns trimmed stdout.
func (r Repo) Run(ctx context.Context, args ...string) (string, error) {
	out, err := r.exec(ctx, nil, args...)
	return strings.TrimSpace(out), err
}

func (r Repo) exec(ctx context.Context, stdin []byte, args ...string) (string, error) {
	name, argv := "git", args
	if r.Limit.File > 0 || r.Limit.Mem > 0 {
		// git's path is resolved here, as exec.Command does (never from "." or an empty PATH
		// entry): the shell runs in Dir, which can be a directory an agent writes. The
		// arguments stay arguments: nothing is parsed by the shell. A limit that cannot be set
		// fails the run with 125, never a status a caller reads as git's own.
		bin, err := exec.LookPath("git")
		if err != nil {
			return "", err
		}
		script := `exec "$0" "$@"`
		if r.Limit.File > 0 {
			script = fmt.Sprintf("ulimit -f %d || exit 125; %s", (r.Limit.File+511)/512, script) // POSIX sh counts 512-byte blocks
		}
		if r.Limit.Mem > 0 {
			script = fmt.Sprintf("ulimit -v %d || exit 125; %s", r.Limit.Mem>>10, script) // KiB
		}
		name, argv = "/bin/sh", append([]string{"-c", script, bin}, args...)
	}
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	cmd := exec.CommandContext(ctx, name, argv...)
	// git does its work through children (fetch, rebase, gc). A cancel kills the whole
	// group, so none of them writes into the repository after the command is over.
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.Cancel = func() error { return syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL) }
	cmd.WaitDelay = 5 * time.Second
	cmd.Dir = r.Dir
	cmd.Env = append(os.Environ(), r.Env...)
	if stdin != nil {
		cmd.Stdin = bytes.NewReader(stdin)
	}
	var stdout, stderr bytes.Buffer
	out := &capped{buf: &stdout, max: r.Limit.Out, over: cancel}
	cmd.Stdout, cmd.Stderr = out, &capped{buf: &stderr, max: r.Limit.Out} // a bounded run keeps its stderr bounded too
	err := cmd.Run()
	if out.hit {
		return "", fmt.Errorf("git %s: output over %d bytes: %w", strings.Join(args, " "), r.Limit.Out, ErrLimit)
	}
	if err != nil {
		var ee *exec.ExitError
		if errors.As(err, &ee) {
			if ws, ok := ee.Sys().(syscall.WaitStatus); ok && ws.Signaled() && ws.Signal() == syscall.SIGXFSZ {
				err = fmt.Errorf("%w: a file over %d bytes: %w", err, r.Limit.File, ErrLimit)
			}
		}
		return stdout.String(), fmt.Errorf("git %s: %w: %s", strings.Join(args, " "), err, strings.TrimSpace(stderr.String()))
	}
	return stdout.String(), nil
}

// capped keeps at most max bytes (0: all) and drops the rest, calling over once when it
// first drops: the run is then killed, and draining keeps the child from blocking on a
// full pipe until it is.
type capped struct {
	buf  *bytes.Buffer
	max  int
	over func()
	hit  bool
}

func (c *capped) Write(p []byte) (int, error) {
	if c.max > 0 && c.buf.Len()+len(p) > c.max {
		if !c.hit && c.over != nil {
			c.hit = true
			c.over()
		}
		c.buf.Write(p[:max(0, c.max-c.buf.Len())])
		return len(p), nil
	}
	return c.buf.Write(p)
}

// RunInput runs git with stdin and returns trimmed stdout.
func (r Repo) RunInput(ctx context.Context, stdin []byte, args ...string) (string, error) {
	out, err := r.exec(ctx, stdin, args...)
	return strings.TrimSpace(out), err
}

// Hermetic returns a repo handle for a fleetd-owned git directory.
func Hermetic(gitDir string) Repo {
	return Repo{Dir: gitDir, Env: []string{"GIT_DIR=" + gitDir, "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null"}}
}

// With returns a copy of the repo with more environment.
func (r Repo) With(env ...string) Repo {
	r.Env = append(slices.Clone(r.Env), env...)
	return r
}

// CommitTree writes a commit with the message on stdin.
func (r Repo) CommitTree(ctx context.Context, tree, parent, message string) (string, error) {
	out, err := r.exec(ctx, []byte(message), "commit-tree", tree, "-p", parent)
	return strings.TrimSpace(out), err
}

// MergeTree three-way merges theirs onto ours with base as the merge base,
// writing no worktree and running no hooks. It returns the merged tree and, when
// the merge does not apply cleanly, the conflicting paths: the tree then holds
// those files with conflict markers (ours above =======, theirs below). Any of the
// three may be a tree instead of a commit.
func (r Repo) MergeTree(ctx context.Context, base, ours, theirs string) (tree string, conflicts []string, err error) {
	out, err := r.exec(ctx, nil, "merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", "--merge-base="+base, ours, theirs)
	var ee *exec.ExitError
	if err != nil && (!errors.As(err, &ee) || ee.ExitCode() != 1) {
		return "", nil, err
	}
	parts := strings.Split(strings.TrimRight(out, "\x00"), "\x00")
	if err != nil {
		return parts[0], slices.Compact(parts[1:]), nil // exit 1 means conflicts; a path can list once per stage
	}
	return parts[0], nil, nil
}

// Landing is a commit on trunk and the Fleet-Job trailer fleet wrote on it ("" for a
// commit fleet did not land, such as the seed or a move a human accepted).
type Landing struct{ SHA, Job string }

// LandingsOn lists, newest first, at most n commits in base..tip that touched file.
// A trailer is the commit's own claim: callers check it against the log's landed job.
func (r Repo) LandingsOn(ctx context.Context, base, tip, file string, n int) ([]Landing, error) {
	out, err := r.Run(ctx, "log", fmt.Sprintf("-%d", n), "--format=%H%x00%(trailers:key=Fleet-Job,valueonly,separator=)", base+".."+tip, "--", file)
	if err != nil || out == "" {
		return nil, err
	}
	var ls []Landing
	for line := range strings.SplitSeq(out, "\n") {
		sha, job, _ := strings.Cut(line, "\x00")
		ls = append(ls, Landing{SHA: sha, Job: strings.TrimSpace(job)})
	}
	return ls, nil
}

// Change is one file in a diff.
type Change struct {
	Status  string // A, M, D, R, C, T
	Path    string
	OldPath string // rename or copy source
}

// Changes lists a diff with rename detection, so both sides of a rename are seen.
func (r Repo) Changes(ctx context.Context, from, to string) ([]Change, error) {
	out, err := r.exec(ctx, nil, "diff", "--no-ext-diff", "--name-status", "-M", "-z", from, to)
	if err != nil {
		return nil, err
	}
	var cs []Change
	f := strings.Split(strings.TrimRight(out, "\x00"), "\x00")
	for i := 0; i < len(f) && f[i] != ""; i++ {
		c := Change{Status: f[i][:1]}
		switch c.Status {
		case "R", "C":
			if i+2 >= len(f) {
				return nil, fmt.Errorf("short name-status record: %q", out)
			}
			c.OldPath, c.Path = f[i+1], f[i+2]
			i += 2
		default:
			if i+1 >= len(f) {
				return nil, fmt.Errorf("short name-status record: %q", out)
			}
			c.Path = f[i+1]
			i++
		}
		cs = append(cs, c)
	}
	return cs, nil
}

// Submodules lists the paths a diff changes that are submodule pointers (a gitlink,
// mode 160000, on either side) or the root .gitmodules. The verifier exports trees
// with git archive, which leaves a gitlink as an empty directory: no gate ever sees
// what such a change brings in (review A, F7). --ignore-submodules=none, so a
// .gitmodules that says ignore = all cannot hide a pointer change.
func (r Repo) Submodules(ctx context.Context, from, to string) ([]string, error) {
	out, err := r.exec(ctx, nil, "diff", "--no-ext-diff", "--raw", "--no-renames", "--ignore-submodules=none", "-z", from, to)
	if err != nil {
		return nil, err
	}
	var paths []string
	f := strings.Split(strings.TrimRight(out, "\x00"), "\x00")
	for i := 0; i+1 < len(f); i += 2 { // ":oldmode newmode oldsha newsha status", then the path
		modes := strings.Fields(strings.TrimPrefix(f[i], ":"))
		if len(modes) < 2 {
			return nil, fmt.Errorf("short raw diff record: %q", f[i])
		}
		if modes[0] == "160000" || modes[1] == "160000" || f[i+1] == ".gitmodules" {
			paths = append(paths, f[i+1])
		}
	}
	return paths, nil
}

var topLevelSymbol = regexp.MustCompile(`^(?:async\s+def|def|class)\s+([A-Za-z_][A-Za-z0-9_]*)`)

// PythonSymbols maps each changed .py file to the top-level def and class
// names the diff touches. It is a cheap, deterministic heuristic, not a parse:
//   - a hunk header's context is the nearest earlier line starting at column 0
//     (git's default funcname rule), which inside a class or function body is
//     that class or function;
//   - a changed line that itself starts a top-level def or class counts too.
//
// So a change to a method reports its class, and module-level code reports
// nothing. It can over-report (code appended after a function names that
// function too); for a digest, a neighbour named is better than a change missed.
func (r Repo) PythonSymbols(ctx context.Context, from, to string) (map[string][]string, error) {
	out, err := r.exec(ctx, nil, "-c", "core.quotePath=false", "diff", "--no-ext-diff", "--no-color", "-U0", "-M", from, to, "--", "*.py")
	if err != nil {
		return nil, err
	}
	syms := map[string][]string{}
	var oldPath, path string
	inHunk := false // content lines can look like headers; only "diff --git" ends a file's hunks
	add := func(text string) {
		if m := topLevelSymbol.FindStringSubmatch(text); m != nil && path != "" && !slices.Contains(syms[path], m[1]) {
			syms[path] = append(syms[path], m[1])
		}
	}
	for line := range strings.SplitSeq(out, "\n") {
		switch {
		case strings.HasPrefix(line, "diff --git "):
			oldPath, path, inHunk = "", "", false
		case strings.HasPrefix(line, "@@ "):
			inHunk = true
			if _, ctxt, ok := strings.Cut(line[2:], " @@ "); ok {
				add(ctxt)
			}
		case !inHunk && strings.HasPrefix(line, "--- "):
			oldPath = strings.TrimPrefix(strings.TrimPrefix(line, "--- "), "a/")
		case !inHunk && strings.HasPrefix(line, "+++ "):
			path = strings.TrimPrefix(strings.TrimPrefix(line, "+++ "), "b/")
			if path == "/dev/null" {
				path = oldPath
			}
		case inHunk && (strings.HasPrefix(line, "+") || strings.HasPrefix(line, "-")):
			add(line[1:])
		}
	}
	for _, s := range syms {
		slices.Sort(s)
	}
	return syms, nil
}
