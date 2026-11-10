package verify

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"maps"
	"os"
	"path/filepath"
	"sync"
	"testing"
	"time"
)

const (
	acceptX = "tests/test_a.py::test_x" // skipped on purpose on the second commit
	acceptM = "tests/test_d.py::test_m" // stops reporting there (module-level skip): carried as missing
	acceptZ = "tests/test_a.py::test_z"
)

// carriedRepo stores a baseline of shas[0] where all three pass, then one of shas[1]
// where test_x is skipped and test_m does not report: both are carried.
func carriedRepo(t *testing.T) (*Runner, []string) {
	t.Helper()
	repo, shas := shrinkRepo(t)
	r := New(Config{}, t.TempDir(), repo, slog.New(slog.NewTextHandler(io.Discard, nil)))
	ctx := context.Background()
	if _, err := r.storeBaseline(ctx, shas[0], []byte(`{"outcomes":{"`+acceptX+`":"passed","`+acceptM+`":"passed","`+acceptZ+`":"passed"},"collect_errors":{},"finished":true}`)); err != nil {
		t.Fatal(err)
	}
	got, err := r.storeBaseline(ctx, shas[1], []byte(`{"outcomes":{"`+acceptX+`":"skipped","`+acceptZ+`":"passed"},"collect_errors":{},"seconds":3.5,"finished":true,"source":"landed_candidate"}`))
	var doc baselineDoc
	if err != nil || json.Unmarshal(got, &doc) != nil || len(doc.Carried) != 2 {
		t.Fatalf("setup: %s %v", got, err)
	}
	return r, shas
}

func fields(t *testing.T, b []byte) map[string]json.RawMessage {
	t.Helper()
	var m map[string]json.RawMessage
	if err := json.Unmarshal(b, &m); err != nil {
		t.Fatal(err)
	}
	return m
}

func TestAcceptStopsRequiringCarriedTests(t *testing.T) {
	r, shas := carriedRepo(t)
	ctx := context.Background()
	trunk := func() string { return shas[1] }
	path := filepath.Join(r.baselineDir(), shas[1]+".json")
	before, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	if got, err := r.Carried(shas[1]); err != nil || len(got) != 2 || got[0] != (CarriedTest{acceptX, "skipped", shas[1]}) || got[1] != (CarriedTest{acceptM, "missing", shas[1]}) {
		t.Fatalf("carried: %+v %v", got, err)
	}
	var recorded [][]string
	record := func(sha string, tests []string) error {
		if sha != shas[1] {
			t.Errorf("recorded on %s", sha)
		}
		recorded = append(recorded, tests)
		return nil
	}
	// Not carried (it passes on trunk): refused, nothing recorded, the file untouched.
	if _, _, err := r.Accept(ctx, trunk, []string{acceptX, acceptZ}, false, record); !errors.Is(err, ErrNotCarried) || len(recorded) != 0 {
		t.Fatalf("accepting %s: %v, recorded %v", acceptZ, err, recorded)
	}
	if b, _ := os.ReadFile(path); !bytes.Equal(b, before) {
		t.Fatal("a refused accept changed the baseline")
	}
	// A record that fails leaves the file as it was: the tests stay required.
	if _, _, err := r.Accept(ctx, trunk, []string{acceptX}, false, func(string, []string) error { return errors.New("log down") }); err == nil {
		t.Fatal("accept went on without its record")
	}
	if b, _ := os.ReadFile(path); !bytes.Equal(b, before) {
		t.Fatal("an unrecorded accept changed the baseline")
	}
	sha, acc, err := r.Accept(ctx, trunk, []string{acceptX}, false, record)
	if err != nil || sha != shas[1] || len(acc) != 1 || acc[0] != (CarriedTest{acceptX, "skipped", shas[1]}) {
		t.Fatalf("accept: %s %+v %v", sha, acc, err)
	}
	after, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	b, a := fields(t, before), fields(t, after)
	var bo, ao map[string]string
	var bc, ac map[string]carriedRun
	if json.Unmarshal(b["outcomes"], &bo) != nil || json.Unmarshal(a["outcomes"], &ao) != nil || json.Unmarshal(b["carried"], &bc) != nil || json.Unmarshal(a["carried"], &ac) != nil {
		t.Fatalf("%s\n%s", before, after)
	}
	if ao[acceptX] != "skipped" || bo[acceptX] != "passed" {
		t.Fatalf("test_x: before %q after %q, want its real outcome back", bo[acceptX], ao[acceptX])
	}
	delete(ao, acceptX)
	delete(bo, acceptX)
	delete(bc, acceptX)
	if !maps.Equal(ao, bo) || !maps.Equal(ac, bc) || len(a) != len(b) {
		t.Fatalf("more changed than test_x:\n%s\n%s", before, after)
	}
	for k := range b {
		if k != "outcomes" && k != "carried" && !bytes.Equal(a[k], b[k]) {
			t.Fatalf("field %s changed: %s -> %s", k, b[k], a[k])
		}
	}
	// Accepted already: not carried any more.
	if _, _, err := r.Accept(ctx, trunk, []string{acceptX}, false, record); !errors.Is(err, ErrNotCarried) {
		t.Fatalf("accepted twice: %v", err)
	}
	// --all takes the rest: test_m did not report, so it leaves the outcomes, and "carried" goes.
	if _, acc, err := r.Accept(ctx, trunk, nil, true, record); err != nil || len(acc) != 1 || acc[0].Test != acceptM {
		t.Fatalf("all: %+v %v", acc, err)
	}
	final := fields(t, mustRead(t, path))
	if _, has := final["carried"]; has || bytes.Contains(final["outcomes"], []byte(acceptM)) {
		t.Fatalf("after all: %s", mustRead(t, path))
	}
	if len(recorded) != 2 || recorded[0][0] != acceptX || recorded[1][0] != acceptM {
		t.Fatalf("recorded %v", recorded)
	}
	if _, _, err := r.Accept(ctx, trunk, nil, true, record); !errors.Is(err, ErrNotCarried) {
		t.Fatalf("all, with nothing carried: %v", err)
	}
	// Not resurrected: the next baseline still has test_x skipped and test_m silent, and carries nothing.
	next := []byte(`{"outcomes":{"` + acceptX + `":"skipped","` + acceptZ + `":"passed"},"collect_errors":{},"finished":true}`)
	if got, err := r.storeBaseline(ctx, shas[2], next); err != nil || !bytes.Equal(got, next) {
		t.Fatalf("the next baseline carried an accepted test: %s %v", got, err)
	}
	if _, err := r.Carried(shas[0][:7]); !errors.Is(err, ErrNoBaseline) {
		t.Fatalf("no baseline: %v", err)
	}
}

func mustRead(t *testing.T, p string) []byte {
	t.Helper()
	b, err := os.ReadFile(p)
	if err != nil {
		t.Fatal(err)
	}
	return b
}

// The log's trunk already names shas[2] (as after --accept-trunk) while its baseline is
// still being written, here through PromoteBaseline with the test still skipped. The
// accept is refused (409, nothing written) until that baseline exists, then goes into
// it; the store lock means the stored file never carries the accepted test.
func TestAcceptRacesPromote(t *testing.T) {
	for range 20 {
		r, shas := carriedRepo(t)
		ctx := context.Background()
		if err := writeAtomic(filepath.Join(r.pendingDir(), shas[2]+".json"),
			[]byte(`{"outcomes":{"`+acceptX+`":"skipped","`+acceptZ+`":"passed"},"collect_errors":{},"finished":true}`)); err != nil {
			t.Fatal(err)
		}
		var wg sync.WaitGroup
		wg.Go(func() {
			if err := r.PromoteBaseline(ctx, shas[2]); err != nil {
				t.Error(err)
			}
		})
		wg.Go(func() {
			for {
				_, _, err := r.Accept(ctx, func() string { return shas[2] }, []string{acceptX}, false, func(string, []string) error { return nil })
				if !errors.Is(err, ErrNoBaseline) {
					if err != nil {
						t.Error(err)
					}
					return
				}
				time.Sleep(time.Millisecond)
			}
		})
		wg.Wait()
		var doc baselineDoc
		if err := json.Unmarshal(mustRead(t, filepath.Join(r.baselineDir(), shas[2]+".json")), &doc); err != nil {
			t.Fatal(err)
		}
		if _, carried := doc.Carried[acceptX]; carried || doc.Outcomes[acceptX] != "skipped" {
			t.Fatalf("trunk's baseline after the race: %+v", doc)
		}
	}
}

// SetLive under -race: a verification takes width and timeout once, as it starts, and
// keeps them; the next one gets the new values, with the added slot file created.
func TestLiveSettingsApplyToTheNextVerification(t *testing.T) {
	lock := filepath.Join(t.TempDir(), "slot.lock")
	r := New(Config{SlotLock: lock, Width: 1, Timeout: time.Minute}, t.TempDir(), newRunner(t).trunk, newRunner(t).log)
	old := r.started()
	var wg sync.WaitGroup
	for i := range 8 {
		wg.Go(func() { r.SetLive(1+i%2, time.Duration(1+i%2)*time.Minute) })
		wg.Go(func() { _ = r.started() })
	}
	wg.Wait()
	r.SetLive(2, 2*time.Minute)
	cur := r.started()
	if old.cfg.Width != 1 || old.cfg.Timeout != time.Minute || cur.cfg.Width != 2 || cur.cfg.Timeout != 2*time.Minute {
		t.Fatalf("started before: %d %v; after: %d %v", old.cfg.Width, old.cfg.Timeout, cur.cfg.Width, cur.cfg.Timeout)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	a, err := old.takeSlot(ctx)
	if err != nil {
		t.Fatal(err)
	}
	b, err := cur.takeSlot(ctx) // the second slot, which width 1 never made
	if err != nil {
		t.Fatalf("widened: %v", err)
	}
	if _, err := os.Stat(lock + ".1"); err != nil {
		t.Fatal(err)
	}
	a()
	b()
	r.SetLive(1, time.Minute)
	held, err := r.started().takeSlot(ctx)
	if err != nil {
		t.Fatal(err)
	}
	short, stop := context.WithTimeout(context.Background(), 300*time.Millisecond)
	defer stop()
	if _, err := r.started().takeSlot(short); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("narrowed to 1: a second verification got a slot: %v", err)
	}
	held()
}
