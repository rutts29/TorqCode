package lander

// verify_width changed live (config reload, Lander.SetWidth).

import (
	"context"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/queue"
	"github.com/rutts29/fleet/internal/verify"
)

// A lane started at width 1 lets the job behind the head verify once the width is
// raised. Lowering it again cancels the verification now outside the window, so the
// head never waits behind it (review adversarial-0.1.0 L4); that job runs again as a new
// attempt once it is the head.
func TestWidthChangesLive(t *testing.T) {
	e := newEnv(t)
	e.width = 1
	j1, j2 := twoJobs(t, e)
	started := make(chan string, 2)
	release := make(chan struct{})
	cancelled := make(chan string, 2)
	e.fake.answer = func(ctx context.Context, q verify.Request, _ int) (queue.Verdict, error) {
		started <- q.Job
		if q.Job == j1 {
			<-release
		} else if q.Speculative { // J2 behind J1 waits for J1's pass, as the real verifier does
			if err := q.HandOff(ctx); err != nil {
				cancelled <- q.Job
				return queue.Verdict{}, err
			}
		}
		if ctx.Err() != nil {
			cancelled <- q.Job
		}
		return queue.Verdict{Verdict: queue.VerdictPass}, nil
	}
	l := e.lander()
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- l.Run(ctx) }()
	defer func() {
		cancel()
		if err := <-done; err != nil {
			t.Error(err)
		}
	}()
	if got := <-started; got != j1 {
		t.Fatalf("first verification: %s", got)
	}
	select {
	case got := <-started:
		t.Fatalf("width 1: %s started beside the head", got)
	case <-time.After(500 * time.Millisecond):
	}
	l.SetWidth(2)
	select {
	case got := <-started:
		if got != j2 {
			t.Fatalf("after widening: %s", got)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("widened to 2: the job behind the head did not start")
	}
	l.SetWidth(1) // J2 is outside the window now: its verification is cancelled, the head's runs on
	select {
	case got := <-cancelled:
		if got != j2 {
			t.Fatalf("narrowing cancelled %s", got)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("narrowing did not cancel the verification outside the window")
	}
	close(release)
	if a, b := e.settled(j1), e.settled(j2); a.State != queue.Landed || b.State != queue.Landed || b.Attempt != 2 {
		t.Fatalf("%s %s, %s %s at attempt %d", j1, a.State, j2, b.State, b.Attempt)
	}
	select {
	case got := <-cancelled:
		t.Fatalf("%s was cancelled again", got)
	default:
	}
}

// Raised past the width Run started with, more verifications end at once than its
// result channel holds; stopping must still return (none blocks the WaitGroup).
func TestWidenedLaneStopsCleanly(t *testing.T) {
	e := newEnv(t)
	e.width = 1
	j1, _ := twoJobs(t, e)
	started := make(chan string, 2)
	e.fake.answer = func(ctx context.Context, q verify.Request, _ int) (queue.Verdict, error) {
		started <- q.Job
		<-ctx.Done()
		return queue.Verdict{}, ctx.Err()
	}
	l := e.lander()
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- l.Run(ctx) }()
	if got := <-started; got != j1 {
		t.Fatalf("first verification: %s", got)
	}
	l.SetWidth(2)
	select {
	case <-started:
	case <-time.After(10 * time.Second):
		t.Fatal("widened to 2: the second verification did not start")
	}
	cancel()
	select {
	case err := <-done:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("Run did not return: a finished verification blocked on its result")
	}
}
