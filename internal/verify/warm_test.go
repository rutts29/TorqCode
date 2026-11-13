package verify

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/queue"
)

// warmEnv is a runner on a real repository with a fake docker that counts the
// baseline containers it runs. A baseline container waits while the file named by
// FAKE_GATE is absent (it touches FAKE_GATE.started first), and fails once if the
// file named by FAKE_FAIL exists.
type warmEnv struct {
	r     *Runner
	shas  []string
	count string
	gate  string
	fail  string
}

func newWarmEnv(t *testing.T, width int) *warmEnv {
	t.Helper()
	bin, scratch := t.TempDir(), t.TempDir()
	script := `#!/bin/sh
[ "$1" = run ] || exit 0
for a; do mode=$a; done
if [ "$mode" = baseline ]; then
  echo "$FLEET_JOB-$FLEET_ATTEMPT" >> "$FAKE_COUNT"
  : > "$FAKE_GATE.started"
  while [ ! -e "$FAKE_GATE" ]; do sleep 0.02; done
  if [ -e "$FAKE_FAIL" ]; then rm -f "$FAKE_FAIL"; exit 3; fi
  printf '{"nonce":"%s","mode":"baseline","job":"%s","attempt":%s,"verdict":"pass","baseline":{"outcomes":{"tests/test_a.py::test_x":"passed"},"collect_errors":{},"finished":true}}\n' "$FLEET_VERDICT_NONCE" "$FLEET_JOB" "$FLEET_ATTEMPT"
else
  printf '{"nonce":"%s","mode":"check","job":"%s","attempt":%s,"verdict":"pass","reasons":[],"next_baseline":{"outcomes":{"tests/test_a.py::test_x":"passed"},"collect_errors":{},"finished":true}}\n' "$FLEET_VERDICT_NONCE" "$FLEET_JOB" "$FLEET_ATTEMPT"
fi
`
	if err := os.WriteFile(filepath.Join(bin, "docker"), []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	e := &warmEnv{count: filepath.Join(scratch, "count"), gate: filepath.Join(scratch, "gate"), fail: filepath.Join(scratch, "fail")}
	t.Setenv("FAKE_COUNT", e.count)
	t.Setenv("FAKE_GATE", e.gate)
	t.Setenv("FAKE_FAIL", e.fail)
	e.open()
	stub := t.TempDir()
	if err := os.WriteFile(filepath.Join(stub, "build-deps.sh"), []byte("#!/bin/sh\nmkdir -p \"$2\"\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	repo, shas := shrinkRepo(t)
	e.shas = shas
	e.r = New(Config{VerifierDir: stub, Timeout: time.Minute, Tag: "fake", SlotLock: filepath.Join(t.TempDir(), "slot"), Width: width},
		t.TempDir(), repo, slog.New(slog.NewTextHandler(io.Discard, nil)))
	return e
}

func (e *warmEnv) open()  { _ = os.WriteFile(e.gate, nil, 0o644) }
func (e *warmEnv) close() { _ = os.Remove(e.gate); _ = os.Remove(e.gate + ".started") }

// started waits until a baseline container is running (and holding at the gate).
func (e *warmEnv) started(t *testing.T) {
	t.Helper()
	for deadline := time.Now().Add(10 * time.Second); time.Now().Before(deadline); time.Sleep(10 * time.Millisecond) {
		if _, err := os.Stat(e.gate + ".started"); err == nil {
			return
		}
	}
	t.Fatal("no baseline container started")
}

// baselines is the baseline containers run so far, by job-attempt.
func (e *warmEnv) baselines() []string {
	b, _ := os.ReadFile(e.count)
	return strings.Fields(string(b))
}

func (e *warmEnv) slots(t *testing.T) []slotRun {
	t.Helper()
	b, err := os.ReadFile(filepath.Join(e.r.dir, "verify", "slots.jsonl"))
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		t.Fatal(err)
	}
	var out []slotRun
	for _, l := range strings.Split(strings.TrimSpace(string(b)), "\n") {
		var s slotRun
		if err := json.Unmarshal([]byte(l), &s); err != nil {
			t.Fatal(err)
		}
		out = append(out, s)
	}
	return out
}

func (e *warmEnv) verify(ctx context.Context) (queue.Verdict, error) {
	return e.r.Verify(ctx, Request{Job: "J1", Attempt: 1, Trunk: e.shas[0], Candidate: e.shas[1]})
}

func keepAll() bool { return true }

// The background baseline is the first check's: it runs trunk's suite once, in a slot,
// on record; the check then finds it stored and runs one container.
func TestWarmBaselineIsTheFirstChecksBaseline(t *testing.T) {
	e := newWarmEnv(t, 1)
	ctx := context.Background()
	if err := e.r.WarmBaseline(ctx, e.shas[0], keepAll); err != nil {
		t.Fatal(err)
	}
	if !e.r.HasBaseline(e.shas[0]) {
		t.Fatal("no stored baseline after the background run")
	}
	if err := e.r.WarmBaseline(ctx, e.shas[0], keepAll); err != nil { // stored: nothing runs
		t.Fatal(err)
	}
	if v, err := e.verify(ctx); err != nil || v.Verdict != queue.VerdictPass {
		t.Fatalf("verify: %+v %v", v, err)
	}
	if got := e.baselines(); len(got) != 1 || !strings.HasPrefix(got[0], "warm-"+e.shas[0][:12]+"-1") {
		t.Fatalf("baseline containers: %v", got)
	}
	s := e.slots(t)
	if len(s) != 2 || s[0].Job != "warm-"+e.shas[0][:12] || s[0].Baseline != "computed: warm" || s[0].Verdict != "pass" ||
		s[0].Containers != 1 || s[0].Trunk != e.shas[0] || s[1].Job != "J1" || s[1].Baseline != "cached" || s[1].Containers != 1 || s[1].Trunk != e.shas[0] {
		t.Fatalf("slot records: %+v", s)
	}
}

// A submission that arrives while the background baseline runs waits for it and
// runs no baseline of its own; it waits outside the slots, so at width 2 the second
// slot stays free for anyone else meanwhile.
func TestVerifyDuringWarmJoinsIt(t *testing.T) {
	for _, width := range []int{1, 2} {
		e := newWarmEnv(t, width)
		e.close()
		ctx := context.Background()
		warmed := make(chan error, 1)
		go func() { warmed <- e.r.WarmBaseline(ctx, e.shas[0], keepAll) }()
		e.started(t)
		verified := make(chan error, 1)
		go func() {
			v, err := e.verify(ctx)
			if err == nil && v.Verdict != queue.VerdictPass {
				err = errors.New(v.Summary)
			}
			verified <- err
		}()
		time.Sleep(300 * time.Millisecond) // the check has reached its wait
		if width == 2 {
			tctx, cancel := context.WithTimeout(ctx, 2*time.Second)
			rel, err := e.r.takeSlot(tctx)
			cancel()
			if err != nil {
				t.Fatalf("width 2: the waiting check holds the second slot: %v", err)
			}
			rel()
		}
		select {
		case err := <-verified:
			t.Fatalf("width %d: the check did not wait for the baseline: %v", width, err)
		default:
		}
		e.open()
		if err := <-warmed; err != nil {
			t.Fatal(err)
		}
		if err := <-verified; err != nil {
			t.Fatal(err)
		}
		if got := e.baselines(); len(got) != 1 {
			t.Fatalf("width %d: baseline containers %v: the suite ran more than once for one commit", width, got)
		}
		s := e.slots(t)
		if len(s) != 2 || s[1].Job != "J1" || s[1].Baseline != "cached" || s[1].Containers != 1 || s[1].StartedAt < s[0].EndedAt {
			t.Fatalf("width %d: slot records: %+v", width, s)
		}
	}
}

// A check that started first computes the baseline in its own container; a background
// run that comes after joins nothing and runs nothing.
func TestWarmAfterTheCheckRunsNothing(t *testing.T) {
	for _, width := range []int{1, 2} {
		e := newWarmEnv(t, width)
		e.close()
		ctx := context.Background()
		verified := make(chan error, 1)
		go func() { _, err := e.verify(ctx); verified <- err }()
		e.started(t)
		warmed := make(chan error, 1)
		go func() { warmed <- e.r.WarmBaseline(ctx, e.shas[0], keepAll) }()
		if width == 2 { // it has the second slot, finds the check's run, and returns while it is still going
			if err := <-warmed; err != nil {
				t.Fatal(err)
			}
		}
		e.open()
		if err := <-verified; err != nil {
			t.Fatal(err)
		}
		if width == 1 {
			if err := <-warmed; err != nil {
				t.Fatal(err)
			}
		}
		if got := e.baselines(); len(got) != 1 || !strings.HasPrefix(got[0], "J1-1") {
			t.Fatalf("width %d: baseline containers %v", width, got)
		}
		if s := e.slots(t); len(s) != 1 || s[0].Job != "J1" || s[0].Baseline != "computed" || s[0].Containers != 2 {
			t.Fatalf("width %d: slot records %+v: a background run that ran nothing is not on record", width, s)
		}
	}
}

// A background run whose commit is no longer trunk when it ends stores nothing; the
// next check on that commit, if any, computes it as without the background run.
func TestWarmDropsAResultThatIsNoLongerTrunk(t *testing.T) {
	e := newWarmEnv(t, 1)
	ctx := context.Background()
	if err := e.r.WarmBaseline(ctx, e.shas[0], func() bool { return false }); !errors.Is(err, errNotTrunk) {
		t.Fatalf("want errNotTrunk, got %v", err)
	}
	if e.r.HasBaseline(e.shas[0]) {
		t.Fatal("a baseline of a commit that is no longer trunk was stored")
	}
	if s := e.slots(t); len(s) != 1 || s[0].Verdict != "dropped" || s[0].Baseline != "computed: warm" {
		t.Fatalf("slot records: %+v", s)
	}
}

// A failed background run is on record, leaves nothing, and blocks nothing: a check
// waiting for it computes the baseline itself, exactly as it would have without it.
func TestFailedWarmIsComputedOnDemand(t *testing.T) {
	e := newWarmEnv(t, 1)
	e.close()
	if err := os.WriteFile(e.fail, nil, 0o644); err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	warmed := make(chan error, 1)
	go func() { warmed <- e.r.WarmBaseline(ctx, e.shas[0], keepAll) }()
	e.started(t)
	verified := make(chan error, 1)
	go func() {
		v, err := e.verify(ctx)
		if err == nil && v.Verdict != queue.VerdictPass {
			err = errors.New(v.Summary)
		}
		verified <- err
	}()
	time.Sleep(300 * time.Millisecond)
	e.open()
	if err := <-warmed; err == nil {
		t.Fatal("the failed background run reported no error")
	}
	if err := <-verified; err != nil {
		t.Fatalf("the check after a failed background run: %v", err)
	}
	got := e.baselines()
	if len(got) != 2 || !strings.HasPrefix(got[0], "warm-") || !strings.HasPrefix(got[1], "J1-1") {
		t.Fatalf("baseline containers: %v", got)
	}
	s := e.slots(t)
	if len(s) != 2 || s[0].Verdict != "error" || s[1].Baseline != "computed" || s[1].Containers != 2 {
		t.Fatalf("slot records: %+v", s)
	}
}

// fleetd stopping mid-run cancels the container and leaves no baseline and no run in
// progress: the next background run starts again from the beginning.
func TestCancelledWarmStartsAgainCleanly(t *testing.T) {
	e := newWarmEnv(t, 1)
	e.close()
	ctx, cancel := context.WithCancel(context.Background())
	warmed := make(chan error, 1)
	go func() { warmed <- e.r.WarmBaseline(ctx, e.shas[0], keepAll) }()
	e.started(t)
	cancel()
	if err := <-warmed; !errors.Is(err, context.Canceled) {
		t.Fatalf("cancelled run: %v", err)
	}
	if e.r.HasBaseline(e.shas[0]) {
		t.Fatal("a cancelled run stored a baseline")
	}
	if entries, _ := os.ReadDir(filepath.Join(e.r.dir, "tmp")); len(entries) != 0 {
		t.Fatalf("the cancelled run left its tree: %v", entries)
	}
	e.open()
	if err := e.r.WarmBaseline(context.Background(), e.shas[0], keepAll); err != nil {
		t.Fatal(err)
	}
	if got := e.baselines(); len(got) != 2 || got[1] != "warm-"+e.shas[0][:12]+"-2" || !e.r.HasBaseline(e.shas[0]) {
		t.Fatalf("baseline containers %v", got)
	}
	if s := e.slots(t); len(s) != 2 || s[0].Verdict != "cancelled" || s[1].Verdict != "pass" {
		t.Fatalf("slot records: %+v", s)
	}
}
