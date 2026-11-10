package eventlog

import (
	"context"
	"errors"
	"strconv"
	"testing"
	"time"
)

// Core review 0.1.0, F1 and F2: a caller may give up before a write starts, never
// during it. An append whose context ends at any moment is either wholly in the log
// and reported as success, or wholly absent and reported as an error; and it never
// leaves the log's one connection inside a transaction, so the next append works.
// Before the fix, the driver reported a committed batch as cancelled (F1) and left a
// BEGIN open (F2); the cut delays below hit both within a few hundred appends.
func TestCancelledAppendIsAllOrNothing(t *testing.T) {
	ctx := context.Background()
	l, _ := open(t)
	var last int64
	var failed, landed int
	for i := range 1500 {
		key := "r" + strconv.Itoa(i)
		cctx, cancel := context.WithCancel(ctx)
		if i%7 == 0 { // ended before the call: refused before anything is written
			cancel()
		}
		d := time.Duration(i%400) * 10 * time.Microsecond
		if i%2 == 0 { // BEGIN's window (F2) is a few microseconds wide
			d = time.Duration(i%60) * time.Microsecond
		}
		go func() { time.Sleep(d); cancel() }()
		out, err := l.Append(cctx, []Event{ev("x", Key(key, 0)), ev("y", Key(key, 1))})
		cancel()
		rows, qerr := l.ByIdempotencyKey(ctx, key)
		if qerr != nil {
			t.Fatalf("iteration %d: the log cannot be read after a cancelled append: %v", i, qerr)
		}
		switch {
		case err != nil && len(rows) > 0:
			t.Fatalf("iteration %d: Append returned %v, yet the log holds %d row(s) for its key", i, err, len(rows))
		case err == nil && len(rows) != 2:
			t.Fatalf("iteration %d: Append succeeded, yet the log holds %d row(s) for its key", i, len(rows))
		case err != nil:
			failed++
			if !errors.Is(err, context.Canceled) {
				t.Fatalf("iteration %d: a cancelled append failed for another reason: %v", i, err)
			}
		default:
			landed++
			if out[0].ID != last+1 { // the engine's gap check relies on this
				t.Fatalf("iteration %d: ids %d after %d: a healthy log has no gaps", i, out[0].ID, last)
			}
			last = out[1].ID
		}
		// F2: whatever happened, the next append with a live context works.
		k2 := "live" + strconv.Itoa(i)
		out2, err := l.Append(ctx, []Event{ev("z", Key(k2, 0))})
		if err != nil {
			t.Fatalf("iteration %d: the append after a cancelled one fails: %v", i, err)
		}
		if out2[0].ID != last+1 {
			t.Fatalf("iteration %d: id %d after %d", i, out2[0].ID, last)
		}
		last = out2[0].ID
	}
	t.Logf("1500 appends cut at 0 to 4 ms: %d refused before the write began, %d written and reported written; 0 reported failed and written", failed, landed)
	if failed == 0 || landed == 0 {
		t.Fatalf("the cut delays should produce both outcomes, got %d failed, %d landed", failed, landed)
	}
}

// A batch refused for a duplicate key rolls back whole, ids included: AUTOINCREMENT's
// counter is in the same transaction, so the next append takes the next id. This is the
// fact the engine's gap check rests on (a gap means rows memory never applied).
func TestRefusedBatchLeavesNoGap(t *testing.T) {
	ctx := context.Background()
	l, _ := open(t)
	if _, err := l.Append(ctx, []Event{ev("a", Key("r1", 0))}); err != nil {
		t.Fatal(err)
	}
	if _, err := l.Append(ctx, []Event{ev("b", Key("r2", 0)), ev("c", Key("r1", 0))}); !errors.Is(err, ErrDuplicateKey) {
		t.Fatalf("want ErrDuplicateKey, got %v", err)
	}
	out, err := l.Append(ctx, []Event{ev("d", Key("r3", 0))})
	if err != nil || out[0].ID != 2 {
		t.Fatalf("after a refused batch: %v %+v", err, out)
	}
}

// A context that has already ended refuses the append before anything is written.
func TestEndedContextWritesNothing(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	l, _ := open(t)
	if _, err := l.Append(ctx, []Event{ev("a", Key("r1", 0))}); !errors.Is(err, context.Canceled) {
		t.Fatalf("want context.Canceled, got %v", err)
	}
	if rows, err := l.Since(context.Background(), 0, 10); err != nil || len(rows) != 0 {
		t.Fatalf("nothing should be written: %v %v", rows, err)
	}
}
