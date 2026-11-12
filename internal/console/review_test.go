package console

// Tests for the findings of reviews/2026-11-12/console-review.md, one per finding.

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/api"
	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/eventlog"
	"github.com/rutts29/fleet/internal/lease"
)

// logFleetd is a fleetd with a log of n events that answers /v1/events and /v1/health
// as the real one does, records every read with its time, and can be slowed down.
type logFleetd struct {
	n     int64
	delay time.Duration

	mu    sync.Mutex
	reads []string
	at    []time.Time
}

func (f *logFleetd) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	f.reads = append(f.reads, r.URL.Path)
	f.at = append(f.at, time.Now())
	f.mu.Unlock()
	time.Sleep(f.delay)
	w.Header().Set("Content-Type", "application/json")
	switch r.URL.Path {
	case "/v1/events":
		since, _ := strconv.ParseInt(r.URL.Query().Get("since"), 10, 64)
		limit, _ := strconv.ParseInt(r.URL.Query().Get("limit"), 10, 64)
		rows := []string{}
		for id := since + 1; id <= f.n && int64(len(rows)) < limit; id++ {
			rows = append(rows, fmt.Sprintf(`{"id":%d,"type":"lease_renewed","actor":"a","payload":{"goal":"<b>%d</b>"}}`, id, id))
		}
		_, _ = io.WriteString(w, "["+strings.Join(rows, ",")+"]")
	case "/v1/health":
		_, _ = fmt.Fprintf(w, `{"ok":true,"last_event_id":%d}`, f.n)
	case "/v1/status":
		_, _ = fmt.Fprintf(w, `{"last_event_id":%d,"agents":[]}`, f.n)
	case "/v1/board":
		_, _ = io.WriteString(w, `{"leases":[],"waits":[]}`)
	case "/v1/queue":
		_, _ = io.WriteString(w, `{"lane":[]}`)
	default:
		_, _ = io.WriteString(w, `{"jobs":[]}`)
	}
}

func (f *logFleetd) count(path string) int {
	f.mu.Lock()
	defer f.mu.Unlock()
	n := 0
	for _, p := range f.reads {
		if p == path {
			n++
		}
	}
	return n
}

func serveFake(t *testing.T, h http.Handler, access Access) (*Live, string) {
	t.Helper()
	dir, err := os.MkdirTemp("", "fc")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	sock := filepath.Join(dir, "s")
	ln, err := net.Listen("unix", sock)
	if err != nil {
		t.Fatal(err)
	}
	fs := &http.Server{Handler: h}
	go func() { _ = fs.Serve(ln) }()
	t.Cleanup(func() { _ = fs.Close() })
	live := &Live{Client: api.NewClient(sock, "human-secret-token"), Repo: "/repo", Socket: sock}
	srv := httptest.NewServer(Handler(live, access))
	t.Cleanup(srv.Close)
	return live, srv.URL
}

// Finding 1: many tabs and many scripts asking for events, at the tip and from the
// start of a log longer than the console keeps, read fleetd at most about once a second.
func TestEventsBoundFleetd(t *testing.T) {
	f := &logFleetd{n: 3 * TailCap}
	_, url := serveFake(t, f, LoopbackAccess)
	start := time.Now()
	var wg sync.WaitGroup
	var ok, busy, wrong, older atomic.Int64
	for g := range 30 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for time.Since(start) < 2500*time.Millisecond {
				since := []int64{0, 100, f.n - 10, f.n - 600, f.n}[g%5]
				code, _, body := get(t, "GET", url+"/api/events?since="+strconv.FormatInt(since, 10)+"&limit=1000", nil)
				switch code {
				case 200:
					var rows []struct{ ID int64 }
					if err := json.Unmarshal([]byte(body), &rows); err != nil || strings.Contains(body, "<b>") {
						wrong.Add(1)
						continue
					}
					want := min(int64(1000), f.n-since)
					if int64(len(rows)) != want || (want > 0 && rows[0].ID != since+1) {
						wrong.Add(1)
						continue
					}
					ok.Add(1)
					if since < f.n-TailCap {
						older.Add(1)
					}
				case http.StatusServiceUnavailable:
					busy.Add(1)
				default:
					wrong.Add(1)
				}
			}
		}()
	}
	wg.Wait()
	elapsed := time.Since(start)
	reads := f.count("/v1/events") + f.count("/v1/health")
	limit := int(elapsed/MinInterval) + 2 // one refresh a second; the first also reads health
	if reads > limit {
		t.Fatalf("%d requests (%d busy) in %v made fleetd answer %d reads, want at most %d", ok.Load()+busy.Load(), busy.Load(), elapsed, reads, limit)
	}
	if wrong.Load() > 0 || ok.Load() < 100 || older.Load() == 0 {
		t.Fatalf("answers: %d right (%d older than the copy), %d wrong, %d busy", ok.Load(), older.Load(), wrong.Load(), busy.Load())
	}
	t.Logf("%d answers (%d busy) in %v; fleetd read %d times", ok.Load()+busy.Load(), busy.Load(), elapsed, reads)
}

// Finding 1: events older than the console's copy (the page's "Load earlier events")
// are still read from fleetd, in turn: the copy's own refreshes do not starve them.
func TestEventsOlderThanTheCopy(t *testing.T) {
	f := &logFleetd{n: 3 * TailCap}
	_, url := serveFake(t, f, LoopbackAccess)
	if code, _, body := get(t, "GET", url+"/api/events?since="+strconv.FormatInt(f.n-5, 10)+"&limit=500", nil); code != 200 {
		t.Fatalf("tip: %d %s", code, body)
	}
	for _, since := range []int64{0, 100} {
		code, _, body := get(t, "GET", url+"/api/events?since="+strconv.FormatInt(since, 10)+"&limit=10", nil)
		var rows []struct{ ID int64 }
		if err := json.Unmarshal([]byte(body), &rows); code != 200 || err != nil || len(rows) != 10 || rows[0].ID != since+1 || rows[9].ID != since+10 {
			t.Fatalf("since %d: %d %.200s", since, code, body)
		}
	}
}

// Finding 1, the page's own polling: new events reach the tail within about a second.
func TestEventsTailFollowsTheLog(t *testing.T) {
	f := &logFleetd{n: 10}
	_, url := serveFake(t, f, LoopbackAccess)
	_, _, body := get(t, "GET", url+"/api/events?since=0&limit=500", nil)
	var rows []struct{ ID int64 }
	if err := json.Unmarshal([]byte(body), &rows); err != nil || len(rows) != 10 {
		t.Fatalf("%s", body)
	}
	f.mu.Lock()
	f.n = 12
	f.mu.Unlock()
	time.Sleep(MinInterval + 50*time.Millisecond)
	_, _, body = get(t, "GET", url+"/api/events?since=10&limit=500", nil)
	if err := json.Unmarshal([]byte(body), &rows); err != nil || len(rows) != 2 || rows[1].ID != 12 {
		t.Fatalf("after the log grew: %s", body)
	}
}

// Finding 2: with a key, nothing is served without the cookie the key's URL sets.
func TestKeyRequired(t *testing.T) {
	f := &logFleetd{n: 3}
	const key = "k3y-0f-th1s-run"
	_, url := serveFake(t, f, Access{Names: LoopbackAccess.Names, Key: key})
	noFollow := &http.Client{CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	for _, p := range []string{"/", "/app.js", "/api/snapshot", "/api/events", "/fonts/inter-400.woff2", "/?key=wrong", "/api/snapshot?key=" + key[:5]} {
		code, _, body := get(t, "GET", url+p, nil)
		if code != http.StatusUnauthorized || strings.Contains(body, "lease") || !strings.Contains(body, "printed") {
			t.Errorf("GET %s without the cookie: %d %q", p, code, body)
		}
	}
	if n := len(f.reads); n != 0 {
		t.Fatalf("refused requests reached fleetd %d times", n)
	}
	resp, err := noFollow.Get(url + "/?key=" + key)
	if err != nil {
		t.Fatal(err)
	}
	_ = resp.Body.Close()
	if resp.StatusCode != http.StatusSeeOther || resp.Header.Get("Location") != "/" {
		t.Fatalf("login: %d to %q", resp.StatusCode, resp.Header.Get("Location"))
	}
	cookies := resp.Cookies()
	if len(cookies) != 1 || !cookies[0].HttpOnly || cookies[0].SameSite != http.SameSiteStrictMode || cookies[0].Value == "" ||
		strings.Contains(resp.Header.Get("Set-Cookie"), key) {
		t.Fatalf("cookie %q", resp.Header.Get("Set-Cookie"))
	}
	c := cookies[0]
	for _, p := range []string{"/", "/app.js", "/api/snapshot", "/api/events"} {
		req, _ := http.NewRequest("GET", url+p, nil)
		req.AddCookie(c)
		resp, err := http.DefaultClient.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		b, _ := io.ReadAll(resp.Body)
		_ = resp.Body.Close()
		if resp.StatusCode != 200 || strings.Contains(string(b), key) {
			t.Errorf("GET %s with the cookie: %d (key in body: %v)", p, resp.StatusCode, strings.Contains(string(b), key))
		}
	}
	// A cookie for another console (or a guessed one) does not do.
	req, _ := http.NewRequest("GET", url+"/api/snapshot", nil)
	req.AddCookie(&http.Cookie{Name: c.Name, Value: "x" + c.Value[1:]})
	if resp, err := http.DefaultClient.Do(req); err != nil || resp.StatusCode != http.StatusUnauthorized {
		t.Fatalf("a wrong cookie: %v %v", err, resp)
	}
	// The Host and Origin checks still come first.
	if code, _, _ := get(t, "GET", url+"/?key="+key, map[string]string{"Origin": "https://evil.example"}); code != http.StatusForbidden {
		t.Fatalf("a foreign origin with the key: %d", code)
	}
	for _, r := range f.reads {
		if strings.Contains(r, key) {
			t.Fatal("the key reached fleetd")
		}
	}
}

// Finding 2, --open: the browser is handed a local file that forwards to the keyed URL,
// so the login arrives as a cross-site top-level navigation. That one request, with the
// right key, is let in: it gets the cookie and a same-origin page that moves on to /
// (a redirect would keep the chain cross-site and be refused). Nothing else cross-site is.
func TestKeyLoginFromAnotherPage(t *testing.T) {
	f := &logFleetd{n: 3}
	const key = "k3y-0f-th1s-run"
	_, url := serveFake(t, f, Access{Names: LoopbackAccess.Names, Key: key})
	nav := map[string]string{"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
	code, hdr, body := get(t, "GET", url+"/?key="+key, nav)
	if code != 200 || !strings.Contains(hdr.Get("Set-Cookie"), "SameSite=Strict") || !strings.Contains(hdr.Get("Set-Cookie"), "HttpOnly") ||
		!strings.Contains(body, `http-equiv="refresh" content="0;url=/"`) || strings.Contains(body, key) || strings.Contains(hdr.Get("Set-Cookie"), key) {
		t.Fatalf("cross-site key navigation: %d %v %q", code, hdr, body)
	}
	for name, h := range map[string]map[string]string{
		"wrong key":        nav,
		"not a navigation": {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"},
		"framed":           {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "iframe"},
		"with an Origin":   {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document", "Origin": "https://evil.example"},
		"rebinding host":   {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document", "Host": "evil.example"},
	} {
		k := key
		if name == "wrong key" {
			k = "nope"
		}
		if code, _, body := get(t, "GET", url+"/?key="+k, h); code != http.StatusForbidden || strings.Contains(body, "Set-Cookie") {
			t.Errorf("%s: %d, want 403", name, code)
		}
	}
	if code, _, _ := get(t, "GET", url+"/api/snapshot?key="+key, nav); code != http.StatusForbidden {
		t.Errorf("a cross-site navigation to anything but the page: %d, want 403", code)
	}
	// A valid key is always taken out of the address bar, cookie or not.
	noFollow := &http.Client{CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	resp, err := noFollow.Get(url + "/?key=" + key)
	if err != nil {
		t.Fatal(err)
	}
	_ = resp.Body.Close()
	req, _ := http.NewRequest("GET", url+"/?key="+key, nil)
	req.AddCookie(resp.Cookies()[0])
	resp, err = noFollow.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	_ = resp.Body.Close()
	if resp.StatusCode != http.StatusSeeOther {
		t.Fatalf("a keyed URL with the cookie already set must still redirect: %d", resp.StatusCode)
	}
	if len(f.reads) != 0 {
		t.Fatalf("logins reached fleetd: %v", f.reads)
	}
}

// Finding 3: a page that gives up on its request does not make every other page see
// fleetd as down: the read finishes on its own context and the next page gets it.
func TestCancelledRequestNotCachedAsDown(t *testing.T) {
	f := &logFleetd{n: 3, delay: 150 * time.Millisecond}
	_, url := serveFake(t, f, LoopbackAccess)
	ctx, cancel := context.WithTimeout(context.Background(), 100*time.Millisecond)
	req, _ := http.NewRequestWithContext(ctx, "GET", url+"/api/snapshot", nil)
	if resp, err := http.DefaultClient.Do(req); err == nil {
		_ = resp.Body.Close()
	}
	cancel()
	code, _, body := get(t, "GET", url+"/api/snapshot", nil)
	var s Snapshot
	if err := json.Unmarshal([]byte(body), &s); err != nil || code != 200 || !s.Up {
		t.Fatalf("after another page gave up: %d %s", code, body)
	}
}

// Finding 4: a .fleet whose fleetd is running is refused (its log could be copied torn),
// and checking that writes nothing into the directory.
func TestReplayRefusesARunningFleet(t *testing.T) {
	ctx := context.Background()
	dir := t.TempDir()
	log, err := eventlog.Open(ctx, filepath.Join(dir, "events.db"))
	if err != nil {
		t.Fatal(err)
	}
	e, err := engine.Open(ctx, log, lease.DefaultPolicy(), time.Now)
	if err != nil {
		t.Fatal(err)
	}
	h := api.Handler(e, nilLogger(), api.Options{HumanToken: "human"})
	req := httptest.NewRequest("POST", "/v1/agents", strings.NewReader(`{"Name":"a"}`))
	req.Header.Set("Authorization", "Bearer human")
	h.ServeHTTP(httptest.NewRecorder(), req)
	if err := log.Close(); err != nil {
		t.Fatal(err)
	}
	if _, err := OpenReplay(ctx, dir, t.TempDir()); err != nil {
		t.Fatalf("a stopped fleet must replay: %v", err)
	}
	if _, err := os.Stat(filepath.Join(dir, "fleetd.lock")); err == nil {
		t.Fatal("checking for a running fleetd created its lock file")
	}
	lf, err := os.OpenFile(filepath.Join(dir, "fleetd.lock"), os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = lf.Close() }()
	if err := syscall.Flock(int(lf.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		t.Fatal(err)
	}
	_, err = OpenReplay(ctx, dir, t.TempDir())
	if err == nil || !strings.Contains(err.Error(), "running") {
		t.Fatalf("a running fleet must be refused, saying so: %v", err)
	}
	_ = syscall.Flock(int(lf.Fd()), syscall.LOCK_UN)
	if _, err := OpenReplay(ctx, dir, t.TempDir()); err != nil {
		t.Fatalf("once fleetd stops it replays: %v", err)
	}
}

// Finding 5: a replay says its lease mode is today's config.json, not the mode in force
// at each event (config reloads are not in the log).
func TestReplayModeIsMarkedAsCurrentConfig(t *testing.T) {
	ctx := context.Background()
	dir := t.TempDir()
	log, err := eventlog.Open(ctx, filepath.Join(dir, "events.db"))
	if err != nil {
		t.Fatal(err)
	}
	e, err := engine.Open(ctx, log, lease.DefaultPolicy(), time.Now)
	if err != nil {
		t.Fatal(err)
	}
	h := api.Handler(e, nilLogger(), api.Options{HumanToken: "human"})
	req := httptest.NewRequest("POST", "/v1/agents", strings.NewReader(`{"Name":"a"}`))
	req.Header.Set("Authorization", "Bearer human")
	h.ServeHTTP(httptest.NewRecorder(), req)
	_ = log.Close()
	if err := os.WriteFile(filepath.Join(dir, "config.json"), []byte(`{"lease_mode":"shared"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	r, err := OpenReplay(ctx, dir, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	s, err := r.Snapshot(ctx, 1)
	if err != nil {
		t.Fatal(err)
	}
	if s.Replay.ModeFrom != ModeFromConfigNow {
		t.Fatalf("the replay must mark its lease mode as config.json now: %+v", s.Replay)
	}
	b, _ := json.Marshal(s)
	if !strings.Contains(string(b), `"mode_from":"config_now"`) {
		t.Fatalf("snapshot JSON: %s", b)
	}
}

// Every embedded font is served from the allowlist as font/woff2 (with nosniff a wrong
// type would be refused by the browser), is a real woff2, and nothing else in
// assets/fonts is served.
func TestFontsServed(t *testing.T) {
	_, url, _ := console(t)
	embedded, err := assets.ReadDir("assets/fonts")
	if err != nil {
		t.Fatal(err)
	}
	n := 0
	for _, e := range embedded {
		path := "/fonts/" + e.Name()
		code, hdr, body := get(t, "GET", url+path, nil)
		if !strings.HasSuffix(e.Name(), ".woff2") {
			if code != http.StatusNotFound {
				t.Errorf("%s is not a font and must not be served: %d", path, code)
			}
			continue
		}
		n++
		if files[path] == "" || code != 200 || hdr.Get("Content-Type") != "font/woff2" || !strings.HasPrefix(body, "wOF2") {
			t.Errorf("%s: listed %v, %d, %q, starts %q", path, files[path] != "", code, hdr.Get("Content-Type"), body[:min(4, len(body))])
		}
	}
	if n != 5 {
		t.Fatalf("%d fonts embedded, want 5", n)
	}
	css, err := assets.ReadFile("assets/app.css")
	if err != nil {
		t.Fatal(err)
	}
	for path := range files {
		if strings.HasPrefix(path, "/fonts/") && !strings.Contains(string(css), "url(\""+path+"\")") {
			t.Errorf("app.css does not use %s", path)
		}
	}
	if regexp.MustCompile(`(?i)https?://|@import`).Match(css) {
		t.Fatal("app.css must load nothing from another origin")
	}
}

// The policy allows fonts from the console itself and from nowhere else.
func TestCSPFonts(t *testing.T) {
	_, url, _ := console(t)
	_, hdr, _ := get(t, "GET", url+"/fonts/inter-400.woff2", nil)
	csp := hdr.Get("Content-Security-Policy")
	if !strings.HasPrefix(csp, "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'") {
		t.Fatalf("the strict policy changed: %q", csp)
	}
	var font []string
	for _, d := range strings.Split(csp, ";") {
		if f := strings.Fields(d); len(f) > 0 && f[0] == "font-src" {
			font = f[1:]
		}
	}
	if len(font) != 1 || font[0] != "'self'" {
		t.Fatalf("font-src must be 'self' only: %q", csp)
	}
}
