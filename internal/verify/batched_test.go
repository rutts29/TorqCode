package verify

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// A speculative verification's baseline is handed off only once the pass of the job
// ahead is on record, and it is byte for byte what PromoteBaseline installs when that
// job lands: the baseline used is the baseline of the trunk it lands on.
func TestHandOffIsWhatTheLandingPromotes(t *testing.T) {
	r := newRunner(t)
	trunkTree, candTree := trees(t, "[project]\n", "[project]\n")
	passed := make(chan struct{})
	q := Request{Job: "J2", Attempt: 1, Trunk: "r1", Candidate: "r2", Speculative: true,
		HandOff: func(ctx context.Context) error {
			select {
			case <-passed:
				return nil
			case <-ctx.Done():
				return ctx.Err()
			}
		}}
	dest := filepath.Join(t.TempDir(), "baseline.json")
	done := make(chan struct{})
	go func() { r.handOff(context.Background(), q, dest); close(done) }()
	// J1 (commit r1) finishes its check: its result is pending, its pass not yet on record.
	if got := r.offerNext(Request{Job: "J1", Candidate: "r1"}, checkOutput("pass", nextDoc, ""), trunkTree, candTree); got != "pending" {
		t.Fatal(got)
	}
	select {
	case <-done:
		t.Fatal("handed off before the pass of the job ahead was on record")
	case <-time.After(100 * time.Millisecond):
	}
	close(passed)
	<-done
	handed, err := os.ReadFile(dest)
	if err != nil {
		t.Fatal(err)
	}
	if err := r.PromoteBaseline(context.Background(), "r1"); err != nil {
		t.Fatal(err)
	}
	promoted, err := os.ReadFile(filepath.Join(r.baselineDir(), "r1.json"))
	if err != nil || string(handed) != string(promoted) || string(handed) != nextDoc {
		t.Fatalf("handed off %s, promoted %s (%v)", handed, promoted, err)
	}
}

func TestHandOffSaysWhenTheJobAheadLeftNoResult(t *testing.T) {
	r := newRunner(t)
	dest := filepath.Join(t.TempDir(), "baseline.json")
	r.handOff(context.Background(), Request{Trunk: "r1", HandOff: func(context.Context) error { return nil }}, dest)
	if b, err := os.ReadFile(dest); err != nil || !strings.Contains(string(b), `"unavailable"`) {
		t.Fatalf("%s %v", b, err)
	}
	// Invalidated before the job ahead passed: nothing is written, the container is going away.
	dest2 := filepath.Join(t.TempDir(), "baseline.json")
	r.handOff(context.Background(), Request{Trunk: "r1", HandOff: func(context.Context) error { return context.Canceled }}, dest2)
	if _, err := os.Stat(dest2); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("wrote a hand-off for a cancelled verification: %v", err)
	}
}

// Another commit's pending result survives a verification starting: the job behind it may be waiting for it.
func TestVerifyKeepsOtherCommitsPendingResults(t *testing.T) {
	r := newRunner(t)
	trunkTree, candTree := trees(t, "", "")
	r.offerNext(Request{Candidate: "r1"}, checkOutput("pass", nextDoc, ""), trunkTree, candTree)
	if _, err := r.Verify(context.Background(), Request{Job: "J2", Attempt: 1, Trunk: "r1", Candidate: "r2", Speculative: true}); err == nil {
		t.Fatal("expected the export to fail")
	}
	if _, err := os.Stat(filepath.Join(r.pendingDir(), "r1.json")); err != nil {
		t.Fatalf("the result J2 waits for was cleared: %v", err)
	}
}

// The test slot is a counting semaphore of Width; the first slot is the old single lock file.
func TestSlotIsACountingSemaphore(t *testing.T) {
	lock := filepath.Join(t.TempDir(), "slot.lock")
	r := New(Config{SlotLock: lock, Width: 2}, t.TempDir(), newRunner(t).trunk, newRunner(t).log)
	var releases []func()
	for range 2 {
		rel, err := r.takeSlot(context.Background())
		if err != nil {
			t.Fatal(err)
		}
		releases = append(releases, rel)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 500*time.Millisecond)
	defer cancel()
	if _, err := r.takeSlot(ctx); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("a third verification got a slot: %v", err)
	}
	releases[0]()
	rel, err := r.takeSlot(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	rel()
	releases[1]()
	for _, f := range []string{lock, lock + ".1"} {
		if _, err := os.Stat(f); err != nil {
			t.Fatal(err)
		}
	}
}
