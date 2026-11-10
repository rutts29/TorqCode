package verify

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"strconv"
	"time"

	"github.com/rutts29/fleet/internal/queue"
)

// Command is a verifier that runs one local command per attempt instead of the
// container. It exists for the LLM-free scale run (bench/scale), which stubs the
// test suite with a sampled sleep; a real fleet uses Runner. The command gets the
// request in its environment (FLEET_JOB, FLEET_ATTEMPT, FLEET_TRUNK,
// FLEET_CANDIDATE) and prints the checker's result JSON on stdout, exactly as the
// container does, so the verdict goes through the same summary.
type Command struct {
	Argv    []string
	Timeout time.Duration
}

// Verify runs the command. Past Timeout it is killed and the run is a Go error,
// which the lander records as verdict error, as it does for a stuck container.
func (c Command) Verify(ctx context.Context, q Request) (queue.Verdict, error) {
	if len(c.Argv) == 0 {
		return queue.Verdict{}, errors.New("verifier_command is empty")
	}
	runCtx, cancel := context.WithTimeout(ctx, c.Timeout)
	defer cancel()
	cmd := exec.CommandContext(runCtx, c.Argv[0], c.Argv[1:]...)
	cmd.Env = append(os.Environ(), "FLEET_JOB="+q.Job, "FLEET_ATTEMPT="+strconv.Itoa(q.Attempt),
		"FLEET_TRUNK="+q.Trunk, "FLEET_CANDIDATE="+q.Candidate)
	cmd.WaitDelay = time.Second
	var stdout, stderr bytes.Buffer
	cmd.Stdout, cmd.Stderr = &stdout, &stderr
	err := cmd.Run()
	if ctx.Err() != nil {
		return queue.Verdict{}, ctx.Err()
	}
	if runCtx.Err() != nil {
		return queue.Verdict{}, fmt.Errorf("verifier command stopped after %s: %w", c.Timeout, runCtx.Err())
	}
	var res result
	if jerr := json.Unmarshal(stdout.Bytes(), &res); jerr != nil || res.Verdict == "" {
		return queue.Verdict{}, errors.Join(fmt.Errorf("verifier command output is not a result: %w", jerr), err, errors.New(tail(stderr.Bytes())))
	}
	return res.summary(), nil
}

// KillOrphans has nothing to do: a command left behind by a killed fleetd writes
// to a closed pipe, and its attempt number can no longer match the job.
func (Command) KillOrphans(context.Context) error { return nil }

// PromoteBaseline has nothing to do: the stub suite keeps no baseline.
func (Command) PromoteBaseline(context.Context, string) error { return nil }
