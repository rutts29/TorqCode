package engine

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/lease"
)

// BenchmarkCommandsAtHistory is review E's measurement made flat: the cost of one
// agent cycle (acquire, edit check, touch, reap, release) with 10k and with 50k events
// of history in the log, from E's workload (acquire+release over 500 paths). No
// command path scans or sorts history, so the two figures should be the same; v0.0.1
// measured 516 events/s at 10k against 89 at 50k. On tmpfs, as E ran it, so the
// figure is the core's and SQLite's, not the disk's fsync.
func BenchmarkCommandsAtHistory(b *testing.B) {
	for _, events := range []int{10_000, 50_000} {
		b.Run(fmt.Sprintf("events=%d", events), func(b *testing.B) {
			dir := b.TempDir()
			if st, err := os.Stat("/dev/shm"); err == nil && st.IsDir() {
				d, err := os.MkdirTemp("/dev/shm", "fleet-bench")
				if err != nil {
					b.Fatal(err)
				}
				b.Cleanup(func() { _ = os.RemoveAll(d) })
				dir = d
			}
			clock := &fakeClock{t: time.Date(2026, 11, 9, 12, 0, 0, 0, time.UTC)}
			e, log := openEngine(b, filepath.Join(dir, "e.db"), clock.Now)
			defer func() { _ = log.Close() }()
			register(b, e, "a1")
			ctx := context.Background()
			cycle := func(i int) {
				path := fmt.Sprintf("pkg%d/mod.py", i%500)
				res, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{path}}, 0)
				if err != nil || res.Lease == nil {
					b.Fatalf("acquire %d: %v %+v", i, err, res.Denial)
				}
				for _, cmd := range []lease.Command{lease.EditCheck{Agent: "a1", Path: path}, lease.Touch{Agent: "a1"}, lease.Reap{}} {
					if _, err := e.Do(ctx, NewKey(), cmd, 0); err != nil {
						b.Fatal(err)
					}
				}
				if _, err := e.Do(ctx, NewKey(), lease.Release{Agent: "a1", LeaseID: res.Lease.ID}, 0); err != nil {
					b.Fatal(err)
				}
			}
			for i := 0; eventCount(b, e) < int64(events); i++ { // history: E's acquire+release loop
				clock.Add(time.Second)
				res, err := e.Do(ctx, NewKey(), lease.Acquire{Agent: "a1", Goal: "g", Paths: []string{fmt.Sprintf("pkg%d/mod.py", i%500)}}, 0)
				if err != nil {
					b.Fatal(err)
				}
				if _, err := e.Do(ctx, NewKey(), lease.Release{Agent: "a1", LeaseID: res.Lease.ID}, 0); err != nil {
					b.Fatal(err)
				}
			}
			b.ResetTimer()
			for i := range b.N {
				cycle(i)
			}
		})
	}
}
