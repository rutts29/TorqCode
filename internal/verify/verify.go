// Package verify drives the verifier container (verifier/README.md). It turns
// "does this commit pass the gate on this trunk?" into exports of two trees, a
// spec file and one `docker run`, and gives back a verdict. The container gets
// no network, read-only mounts, and nothing of fleetd's: no event log, no trunk
// repo, no credentials. Its stdout is the only thing that comes back.
package verify

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"log/slog"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"github.com/rutts29/fleet/internal/gitx"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
)

// Config is the verifier's share of .fleet/config.json.
type Config struct {
	Tag         string        // image tag: fleet-verifier:<tag>
	CPUs        string        // docker --cpus
	Memory      string        // docker --memory
	Pids        int           // docker --pids-limit
	WorkTmpfs   string        // size of /work, about three copies of the project
	Timeout     time.Duration // one container's whole run
	TestPaths   []string
	VerifierDir string // holds build-deps.sh
}

// Request names exactly what to verify.
type Request struct {
	Job       string
	Attempt   int
	Trunk     string // the trunk commit Candidate was rebased onto
	Candidate string // the exact commit that will land
	Checks    []lease.Check
}

// Runner verifies commits from a trunk repo in containers, one at a time.
type Runner struct {
	cfg   Config
	dir   string // the .fleet directory: cache/, tmp/, verify/
	trunk gitx.Repo
	log   *slog.Logger
	label string // scopes containers to this .fleet, so two fleets never kill each other's
}

// New returns a runner for the fleet in dir.
func New(cfg Config, dir string, trunk gitx.Repo, log *slog.Logger) *Runner {
	sum := sha256.Sum256([]byte(dir))
	return &Runner{cfg: cfg, dir: dir, trunk: trunk, log: log, label: hex.EncodeToString(sum[:])[:12]}
}

// Label is the value of the fleet.dir container label and part of container names.
func (r *Runner) Label() string { return r.label }

// KillOrphans removes every container this fleet left running, and the
// per-attempt trees they used. A kill -9 of fleetd kills the docker client
// only; the container runs on and must not be mistaken for a live attempt.
func (r *Runner) KillOrphans(ctx context.Context) error {
	out, err := r.docker(ctx, "ps", "-aq", "--filter", "label=fleet.dir="+r.label)
	if err != nil {
		return err
	}
	if ids := strings.Fields(out); len(ids) > 0 {
		r.log.Warn("removing orphan verifier containers", "count", len(ids))
		if _, err := r.docker(ctx, append([]string{"rm", "-f"}, ids...)...); err != nil {
			return err
		}
	}
	partial, err := filepath.Glob(filepath.Join(r.dir, "cache", "deps", "building-*"))
	if err != nil {
		return err
	}
	for _, p := range append(partial, filepath.Join(r.dir, "tmp")) {
		if err := os.RemoveAll(p); err != nil {
			return err
		}
	}
	return nil
}

// Verify runs the gate. A verdict of `error` is a verdict the checker gave; a
// Go error means the run could not happen. Cancelling ctx kills the container.
func (r *Runner) Verify(ctx context.Context, q Request) (queue.Verdict, error) {
	work := filepath.Join(r.dir, "tmp", fmt.Sprintf("%s-%d", q.Job, q.Attempt))
	if err := os.RemoveAll(work); err != nil {
		return queue.Verdict{}, err
	}
	defer func() {
		if err := os.RemoveAll(work); err != nil {
			r.log.Warn("remove attempt dir", "err", err)
		}
	}()
	trunkTree, candTree := filepath.Join(work, "trunk"), filepath.Join(work, "cand")
	for _, x := range []struct{ tree, sha string }{{trunkTree, q.Trunk}, {candTree, q.Candidate}} {
		if err := r.export(ctx, x.sha, x.tree, work); err != nil {
			return queue.Verdict{}, err
		}
	}
	deps, err := r.ensureDeps(ctx, trunkTree)
	if err != nil {
		return queue.Verdict{}, err
	}
	baseline, err := r.ensureBaseline(ctx, q, trunkTree, deps, work)
	if err != nil {
		return queue.Verdict{}, err
	}
	specPath := filepath.Join(work, "spec.json")
	if err := r.writeSpec(specPath, q.Checks, baseline); err != nil {
		return queue.Verdict{}, err
	}
	raw, err := r.runContainer(ctx, fmt.Sprintf("fleet-verify-%s-%s-%d", r.label, q.Job, q.Attempt), q, "check",
		"-v", trunkTree+":/trunk:ro", "-v", candTree+":/cand:ro", "-v", deps+":/deps:ro", "-v", specPath+":/spec.json:ro")
	if ctx.Err() != nil {
		return queue.Verdict{}, ctx.Err()
	}
	if err != nil && raw == nil {
		return queue.Verdict{}, err
	}
	var res result
	if jerr := json.Unmarshal(raw, &res); jerr != nil || res.Verdict == "" {
		return queue.Verdict{}, errors.Join(fmt.Errorf("verifier output is not a result: %w", jerr), err)
	}
	r.keep(q, raw)
	return res.summary(), nil
}

// export writes a commit's exact tree to dest, readable by the container's uid.
func (r *Runner) export(ctx context.Context, sha, dest, work string) error {
	if err := os.MkdirAll(dest, 0o755); err != nil {
		return err
	}
	tar := filepath.Join(work, "export.tar")
	if _, err := r.trunk.Run(ctx, "archive", "--format=tar", "-o", tar, sha); err != nil {
		return err
	}
	cmd := exec.CommandContext(ctx, "tar", "-xf", tar, "-C", dest)
	if out, err := cmd.CombinedOutput(); err != nil {
		return fmt.Errorf("unpack %s: %w: %s", sha, err, bytes.TrimSpace(out))
	}
	if err := os.Remove(tar); err != nil {
		return err
	}
	return readable(dest)
}

// readable is chmod -R a+rX: the container runs as another uid. It never
// follows symlinks, since candidate trees may hold any.
func readable(root string) error {
	return filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.Type()&fs.ModeSymlink != 0 {
			return nil
		}
		info, err := d.Info()
		if err != nil {
			return err
		}
		mode := info.Mode().Perm() | 0o444
		if d.IsDir() || info.Mode().Perm()&0o111 != 0 {
			mode |= 0o111
		}
		if mode == info.Mode().Perm() {
			return nil // already fine; under rootful Docker the deps files are root's and could not be changed
		}
		return os.Chmod(p, mode)
	})
}

// ensureDeps builds /deps once per trunk lockfile. Only this step has network;
// candidate code never runs here and only trunk's files are read.
func (r *Runner) ensureDeps(ctx context.Context, trunkTree string) (string, error) {
	h := sha256.New()
	for _, f := range []string{"poetry.lock", "pyproject.toml"} {
		b, err := os.ReadFile(filepath.Join(trunkTree, f))
		if err != nil && !errors.Is(err, fs.ErrNotExist) {
			return "", err
		}
		h.Write(b)
	}
	cache := filepath.Join(r.dir, "cache", "deps")
	dest := filepath.Join(cache, hex.EncodeToString(h.Sum(nil))[:16])
	if _, err := os.Stat(dest); err == nil {
		return dest, nil
	}
	if err := os.MkdirAll(cache, 0o755); err != nil {
		return "", err
	}
	tmp, err := os.MkdirTemp(cache, "building-")
	if err != nil {
		return "", err
	}
	defer func() { _ = os.RemoveAll(tmp) }() // after the rename this is a no-op
	r.log.Info("building verifier dependencies", "dest", dest)
	cmd := exec.CommandContext(ctx, filepath.Join(r.cfg.VerifierDir, "build-deps.sh"), trunkTree, tmp)
	cmd.Env = append(os.Environ(), "FLEET_VERIFIER_TAG="+r.cfg.Tag)
	if out, err := cmd.CombinedOutput(); err != nil {
		return "", fmt.Errorf("build-deps: %w: %s", err, tail(out))
	}
	if err := readable(tmp); err != nil {
		return "", err
	}
	if err := os.Rename(tmp, dest); err != nil {
		return "", err
	}
	return dest, nil
}

// ensureBaseline returns trunk's baseline, running it once per trunk SHA. It
// always runs in its own container that has only trunk mounted. The inline
// baseline a `check` can print comes from a container that also ran candidate
// code, which can forge output (README, known gaps), so it is never cached:
// that would let one candidate decide what later candidates must pass.
func (r *Runner) ensureBaseline(ctx context.Context, q Request, trunkTree, deps, work string) (json.RawMessage, error) {
	cache := filepath.Join(r.dir, "cache", "baseline")
	path := filepath.Join(cache, q.Trunk+".json")
	if b, err := os.ReadFile(path); err == nil {
		return b, nil
	}
	spec := filepath.Join(work, "baseline-spec.json")
	if err := r.writeSpec(spec, nil, nil); err != nil {
		return nil, err
	}
	raw, err := r.runContainer(ctx, fmt.Sprintf("fleet-baseline-%s-%s-%d", r.label, q.Job, q.Attempt), q, "baseline",
		"-v", trunkTree+":/trunk:ro", "-v", deps+":/deps:ro", "-v", spec+":/spec.json:ro")
	if err != nil {
		return nil, fmt.Errorf("baseline of %s: %w", q.Trunk, err)
	}
	var res struct {
		Verdict  string          `json:"verdict"`
		Baseline json.RawMessage `json:"baseline"`
	}
	var done struct {
		Finished bool `json:"finished"`
	}
	if err := json.Unmarshal(raw, &res); err != nil {
		return nil, fmt.Errorf("baseline output: %w", err)
	}
	if err := json.Unmarshal(res.Baseline, &done); err != nil || res.Verdict != queue.VerdictPass || !done.Finished {
		return nil, fmt.Errorf("baseline of %s did not finish: %s", q.Trunk, tail(raw))
	}
	if err := os.MkdirAll(cache, 0o755); err != nil {
		return nil, err
	}
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, res.Baseline, 0o644); err != nil {
		return nil, err
	}
	return res.Baseline, os.Rename(tmp, path) // a crash here must not leave half a baseline behind
}

func (r *Runner) writeSpec(path string, checks []lease.Check, baseline json.RawMessage) error {
	type declared struct {
		NodeID string `json:"node_id"`
		Kind   string `json:"kind"`
	}
	declaredChecks := make([]declared, 0, len(checks))
	for _, c := range checks {
		declaredChecks = append(declaredChecks, declared{NodeID: c.Node, Kind: string(c.Mode)})
	}
	b, err := json.Marshal(map[string]any{
		"test_paths":      r.cfg.TestPaths,
		"declared_checks": declaredChecks,
		"timeout_seconds": int(r.cfg.Timeout.Seconds()),
		"baseline":        baseline,
	})
	if err != nil {
		return err
	}
	return os.WriteFile(path, b, 0o644)
}

// runContainer runs one verifier container to completion and returns its
// stdout. Non-nil stdout with an error means it exited non-zero after printing.
// On cancel or timeout the container is removed: killing the docker client
// alone leaves it running.
func (r *Runner) runContainer(ctx context.Context, name string, q Request, mode string, mounts ...string) ([]byte, error) {
	// The checker enforces Timeout itself and reports it as a verdict; this
	// outer limit only catches a checker that stopped responding.
	runCtx, cancel := context.WithTimeout(ctx, r.cfg.Timeout+time.Minute)
	defer cancel()
	args := []string{"run", "--rm", "--pull", "never", "--name", name,
		"--label", "fleet.dir=" + r.label, "--label", "fleet.job=" + q.Job, "--label", fmt.Sprintf("fleet.attempt=%d", q.Attempt),
		"--network", "none", "--read-only", "--tmpfs", "/tmp", "--tmpfs", "/work:size=" + r.cfg.WorkTmpfs,
		"--cpus", r.cfg.CPUs, "--memory", r.cfg.Memory, "--pids-limit", fmt.Sprint(r.cfg.Pids), "--user", "10001:10001"}
	args = append(append(args, mounts...), "fleet-verifier:"+r.cfg.Tag, mode)
	cmd := exec.CommandContext(runCtx, "docker", args...)
	cmd.WaitDelay = 5 * time.Second
	var stdout, stderr bytes.Buffer
	cmd.Stdout, cmd.Stderr = &stdout, &stderr
	err := cmd.Run()
	if runCtx.Err() != nil {
		rmCtx, rmCancel := context.WithTimeout(context.WithoutCancel(ctx), 30*time.Second)
		defer rmCancel()
		if _, rmErr := r.docker(rmCtx, "rm", "-f", name); rmErr != nil {
			r.log.Warn("remove container", "name", name, "err", rmErr)
		}
		return nil, fmt.Errorf("container %s stopped: %w", name, runCtx.Err())
	}
	if err != nil {
		err = fmt.Errorf("container %s: %w: %s", name, err, tail(stderr.Bytes()))
		if stdout.Len() == 0 {
			return nil, err
		}
	}
	return stdout.Bytes(), err
}

func (r *Runner) docker(ctx context.Context, args ...string) (string, error) {
	cmd := exec.CommandContext(ctx, "docker", args...)
	var stdout, stderr bytes.Buffer
	cmd.Stdout, cmd.Stderr = &stdout, &stderr
	if err := cmd.Run(); err != nil {
		return "", fmt.Errorf("docker %s: %w: %s", args[0], err, tail(stderr.Bytes()))
	}
	return strings.TrimSpace(stdout.String()), nil
}

// keep saves the full result for a human; the log keeps only the summary.
func (r *Runner) keep(q Request, raw []byte) {
	d := filepath.Join(r.dir, "verify")
	err := os.MkdirAll(d, 0o755)
	if err == nil {
		err = os.WriteFile(filepath.Join(d, fmt.Sprintf("%s-%d.json", q.Job, q.Attempt)), raw, 0o644)
	}
	if err != nil {
		r.log.Warn("keep verifier result", "err", err)
	}
}

func tail(b []byte) string {
	const n = 1500
	if len(b) > n {
		b = b[len(b)-n:]
	}
	return string(bytes.TrimSpace(b))
}
