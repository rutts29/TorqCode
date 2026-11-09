package api

import (
	"context"
	"errors"
	"net"
	"net/http"
	"path/filepath"
	"sync/atomic"
	"testing"
	"time"
)

// Review E1: a call to a fleetd that is down is retried up to the bound and then fails as
// a DownError; a call fleetd answered is never retried, error or not; a daemon that comes
// back inside the bound gets the call.
func TestClientRetriesOnlyWhileFleetdIsDown(t *testing.T) {
	ctx := context.Background()
	sock := filepath.Join(t.TempDir(), "s.sock")
	start := time.Now()
	_, err := NewClient(sock, "").RetryDown(300*time.Millisecond, nil).Call(ctx, "GET", "/v1/health", "", nil, nil)
	var down *DownError
	if !errors.As(err, &down) || time.Since(start) < 300*time.Millisecond || !IsDown(err) {
		t.Fatalf("no socket: %v after %s", err, time.Since(start))
	}
	var hits atomic.Int32
	serve := func() {
		ln, err := net.Listen("unix", sock)
		if err != nil {
			t.Error(err)
			return
		}
		t.Cleanup(func() { _ = ln.Close() })
		go func() {
			_ = http.Serve(ln, http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
				hits.Add(1)
				w.WriteHeader(http.StatusInternalServerError)
				_, _ = w.Write([]byte(`{"error":"boom"}`))
			}))
		}()
	}
	time.AfterFunc(400*time.Millisecond, serve) // the daemon comes back inside the bound
	_, err = NewClient(sock, "").RetryDown(5*time.Second, nil).Call(ctx, "GET", "/v1/health", "", nil, nil)
	var answered *Error
	if !errors.As(err, &answered) || hits.Load() != 1 {
		t.Fatalf("an answered 500 must come back once, not be retried: %v, %d hits", err, hits.Load())
	}
}
