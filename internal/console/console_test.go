package console

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/api"
	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/eventlog"
	"github.com/rutts29/fleet/internal/lease"
)

const hostile = `<img src=x onerror="alert(document.cookie)">`

// fakeFleetd stands in for fleetd on a unix socket and records every request it gets.
type fakeFleetd struct {
	mu   sync.Mutex
	seen []string
	auth []string
}

func (f *fakeFleetd) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	f.seen = append(f.seen, r.Method+" "+r.URL.Path)
	f.auth = append(f.auth, r.Header.Get("Authorization"))
	f.mu.Unlock()
	w.Header().Set("Content-Type", "application/json")
	switch r.URL.Path {
	case "/v1/board":
		b := api.Board{Leases: []lease.Lease{
			{ID: "L1", Agent: "a", Goal: hostile, Paths: []string{"calc.py"}, Epoch: 1, Shared: true, Status: lease.Active, ExpiresAt: time.Now().Add(time.Hour)},
			{ID: "L2", Agent: "b", Goal: "add mul", Paths: []string{"calc.py", "lib/**"}, Epoch: 2, Shared: true, Status: lease.Active, ExpiresAt: time.Now().Add(time.Hour)},
			{ID: "L3", Agent: "c", Goal: "docs", Paths: []string{"README.md"}, Epoch: 3, Status: lease.Active, ExpiresAt: time.Now().Add(time.Hour)},
		}, Waits: []api.WaitView{}}
		_ = json.NewEncoder(w).Encode(b)
	case "/v1/events":
		_, _ = io.WriteString(w, `[{"id":1,"type":"lease_granted","actor":"a","payload":{"lease":{"goal":"`+strings.ReplaceAll(hostile, `"`, `\"`)+`"}}}]`)
	case "/v1/land":
		_, _ = io.WriteString(w, `{"jobs":[]}`)
	case "/v1/queue":
		_, _ = io.WriteString(w, `{"paused":false,"trunk":"abc","lane":[]}`)
	default:
		_, _ = io.WriteString(w, `{"ok":true}`)
	}
}

func (f *fakeFleetd) requests() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return slices.Clone(f.seen)
}

// console starts the console on a loopback port against a fake fleetd.
func console(t *testing.T) (*fakeFleetd, string, *httptest.Server) {
	t.Helper()
	dir, err := os.MkdirTemp("", "fc") // short: a unix socket path has a length limit
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	sock := filepath.Join(dir, "s")
	ln, err := net.Listen("unix", sock)
	if err != nil {
		t.Fatal(err)
	}
	f := &fakeFleetd{}
	fs := &http.Server{Handler: f}
	go func() { _ = fs.Serve(ln) }()
	t.Cleanup(func() { _ = fs.Close() })
	live := &Live{Client: api.NewClient(sock, "human-secret-token"), Repo: "/repo", Socket: sock}
	srv := httptest.NewUnstartedServer(nil)
	srv.Config.Handler = Handler(live, LoopbackAccess)
	srv.Start()
	t.Cleanup(srv.Close)
	return f, srv.URL, srv
}

func get(t *testing.T, method, url string, hdr map[string]string) (int, http.Header, string) {
	t.Helper()
	req, err := http.NewRequest(method, url, strings.NewReader(`{"message":"x"}`))
	if err != nil {
		t.Fatal(err)
	}
	for k, v := range hdr {
		if k == "Host" {
			req.Host = v
			continue
		}
		req.Header.Set(k, v)
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = resp.Body.Close() }()
	b, _ := io.ReadAll(resp.Body)
	return resp.StatusCode, resp.Header, string(b)
}

// Whatever a browser sends, the console only ever makes fleetd's read calls: no write
// route is reachable through it, by any method or path.
func TestOnlyReadRoutesReachFleetd(t *testing.T) {
	f, url, _ := console(t)
	paths := []string{"/", "/api/snapshot", "/api/events", "/v1/land/J1/approve", "/v1/agents", "/v1/drain", "/v1/board",
		"/api/snapshot/../../v1/reload", "/api/events?since=0&limit=10", "/api/../v1/queue/pause", "/app.js", "/nope"}
	for _, p := range paths {
		for _, m := range []string{"POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"} {
			if code, _, _ := get(t, m, url+p, nil); code != http.StatusMethodNotAllowed {
				t.Errorf("%s %s: %d, want 405", m, p, code)
			}
		}
	}
	for _, p := range []string{"/v1/land/J1/approve", "/v1/agents", "/v1/board", "/nope", "/api/snapshot/x", "/app.js/x"} {
		if code, _, _ := get(t, "GET", url+p, nil); code != http.StatusNotFound {
			t.Errorf("GET %s: %d, want 404", p, code)
		}
	}
	for _, p := range []string{"/", "/app.js", "/app.css", "/api/snapshot", "/api/events?since=3&limit=10"} {
		if code, _, body := get(t, "GET", url+p, nil); code != http.StatusOK {
			t.Errorf("GET %s: %d %s", p, code, body)
		}
	}
	allowed := map[string]bool{"GET /v1/events": true}
	for _, r := range liveRoutes {
		allowed["GET "+r] = true
	}
	got := f.requests()
	if len(got) == 0 {
		t.Fatal("fleetd saw no request")
	}
	for _, r := range got {
		if !allowed[r] {
			t.Errorf("fleetd got %q, which is not a read route of the console", r)
		}
	}
	for _, a := range f.auth {
		if a != "Bearer human-secret-token" {
			t.Errorf("fleetd got Authorization %q, want the human's token", a)
		}
	}
}

// A page on another site, or one reached by DNS rebinding, cannot read the fleet.
func TestCrossOriginRefused(t *testing.T) {
	_, url, srv := console(t)
	host := srv.Listener.Addr().String()
	cases := []struct {
		name string
		hdr  map[string]string
		want int
	}{
		{"same origin", map[string]string{"Origin": "http://" + host}, 200},
		{"no origin (address bar, curl)", nil, 200},
		{"localhost name", map[string]string{"Host": strings.Replace(host, "127.0.0.1", "localhost", 1)}, 200},
		{"foreign origin", map[string]string{"Origin": "https://evil.example"}, 403},
		{"foreign origin on our port", map[string]string{"Origin": "http://evil.example:" + strings.Split(host, ":")[1]}, 403},
		{"null origin", map[string]string{"Origin": "null"}, 403},
		{"dns rebinding host", map[string]string{"Host": "evil.example:" + strings.Split(host, ":")[1]}, 403},
		{"forwarded port (ssh -L 8000:127.0.0.1:N)", map[string]string{"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:8000"}, 200},
		{"ipv6 loopback", map[string]string{"Host": "[::1]:8000"}, 200},
		{"forwarded port, page of another origin", map[string]string{"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:9000"}, 403},
		{"lan ip without --allow-remote", map[string]string{"Host": "10.0.0.5:" + strings.Split(host, ":")[1]}, 403},
		{"cross-site fetch", map[string]string{"Sec-Fetch-Site": "cross-site"}, 403},
		{"same-site fetch", map[string]string{"Sec-Fetch-Site": "same-site"}, 403},
	}
	for _, c := range cases {
		for _, p := range []string{"/api/snapshot", "/api/events", "/"} {
			code, _, body := get(t, "GET", url+p, c.hdr)
			if code != c.want {
				t.Errorf("%s %s: %d, want %d (%s)", c.name, p, code, c.want, body)
			}
			if c.want == 403 && strings.Contains(body, "calc.py") {
				t.Errorf("%s: a refused request still carried fleet data", c.name)
			}
		}
	}
}

// Agent text is data: the snapshot carries it JSON-escaped, the page never templates it,
// the script inserts it only as text, and the CSP refuses any script but app.js.
func TestHostileGoalRenderedInert(t *testing.T) {
	_, url, _ := console(t)
	code, hdr, body := get(t, "GET", url+"/api/snapshot", nil)
	if code != 200 {
		t.Fatalf("snapshot: %d %s", code, body)
	}
	if strings.Contains(body, "<img") || !strings.Contains(body, `\u003cimg src=x onerror=`) {
		t.Fatalf("the goal is not escaped in the snapshot: %s", body)
	}
	var s Snapshot
	if err := json.Unmarshal([]byte(body), &s); err != nil {
		t.Fatal(err)
	}
	var b api.Board
	if err := json.Unmarshal(s.Board, &b); err != nil || b.Leases[0].Goal != hostile {
		t.Fatalf("the goal does not come back intact as data: %v %q", err, b.Leases[0].Goal)
	}
	_, _, ev := get(t, "GET", url+"/api/events", nil)
	if strings.Contains(ev, "<img") {
		t.Fatalf("an event carries raw markup: %s", ev)
	}
	if got := hdr.Get("Content-Security-Policy"); got != CSP || !strings.Contains(got, "script-src 'self'") || strings.Contains(got, "unsafe") {
		t.Fatalf("CSP %q", got)
	}
	if hdr.Get("X-Content-Type-Options") != "nosniff" || hdr.Get("Content-Type") != "application/json" {
		t.Fatalf("headers %v", hdr)
	}
	_, _, page := get(t, "GET", url+"/", nil)
	if strings.Contains(page, "calc.py") || strings.Contains(page, "onerror") || strings.Contains(page, "<script>") || strings.Contains(page, " style=") {
		t.Fatal("index.html must be static: no data, no inline script or style")
	}
	js, err := assets.ReadFile("assets/app.js")
	if err != nil {
		t.Fatal(err)
	}
	if bad := regexp.MustCompile(`innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|setAttribute\('on|\.src\s*=|href\s*=`).Find(js); bad != nil {
		t.Fatalf("app.js uses %q: agent text must reach the page as text only", bad)
	}
}

// No token reaches the page: not in the snapshot, the events or the assets.
func TestNoTokenInPage(t *testing.T) {
	_, url, _ := console(t)
	for _, p := range []string{"/", "/app.js", "/app.css", "/api/snapshot", "/api/events"} {
		if _, _, body := get(t, "GET", url+p, nil); strings.Contains(body, "human-secret-token") {
			t.Fatalf("%s carries the human token", p)
		}
	}
}

func TestOverlapsAndFiles(t *testing.T) {
	_, url, _ := console(t)
	_, _, body := get(t, "GET", url+"/api/snapshot", nil)
	var s Snapshot
	if err := json.Unmarshal([]byte(body), &s); err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(s.Overlaps["L1"], []string{"L2"}) || !slices.Equal(s.Overlaps["L2"], []string{"L1"}) || len(s.Overlaps["L3"]) != 0 {
		t.Fatalf("overlaps %v", s.Overlaps)
	}
	if s.Files[0].Pattern != "calc.py" || !s.Files[0].Contended || s.Files[0].Agents != 2 {
		t.Fatalf("contended files come first: %+v", s.Files)
	}
	for _, f := range s.Files[1:] {
		if f.Contended {
			t.Fatalf("only calc.py is contended: %+v", f)
		}
	}
}

func TestLoopback(t *testing.T) {
	for addr, want := range map[string]bool{"127.0.0.1:0": true, "localhost:7474": true, "[::1]:80": true, "0.0.0.0:7474": false, ":7474": false, "10.0.0.2:1": false, "example.com:80": false} {
		if Loopback(addr) != want {
			t.Errorf("Loopback(%q) = %v", addr, !want)
		}
	}
}

// A replay steps the daemon's own Apply; at the end it equals what fleetd's own read
// routes answer on the same log, and seeking back and forth lands on the same state.
func TestReplayMatchesTheDaemon(t *testing.T) {
	ctx := context.Background()
	dir := t.TempDir()
	fleetDir := filepath.Join(dir, ".fleet")
	if err := os.Mkdir(fleetDir, 0o700); err != nil {
		t.Fatal(err)
	}
	log, err := eventlog.Open(ctx, filepath.Join(fleetDir, "events.db"))
	if err != nil {
		t.Fatal(err)
	}
	t0 := time.Date(2026, 11, 12, 10, 0, 0, 0, time.UTC)
	p := lease.DefaultPolicy()
	e, err := engine.Open(ctx, log, p, func() time.Time { return t0 })
	if err != nil {
		t.Fatal(err)
	}
	h := api.Handler(e, nilLogger(), api.Options{HumanToken: "human", LeaseMode: func() string { return api.LeaseShared }})
	call := func(method, path, token, body string) string {
		req := httptest.NewRequest(method, path, strings.NewReader(body))
		req.Header.Set("Authorization", "Bearer "+token)
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		if rec.Code >= 300 && rec.Code != 409 {
			t.Fatalf("%s %s: %d %s", method, path, rec.Code, rec.Body)
		}
		return rec.Body.String()
	}
	tok := map[string]string{}
	for _, a := range []string{"a", "b", "c"} {
		var r api.RegisterResponse
		_ = json.Unmarshal([]byte(call("POST", "/v1/agents", "human", `{"Name":"`+a+`"}`)), &r)
		tok[a] = r.Token
	}
	call("POST", "/v1/leases", tok["a"], `{"goal":"`+strings.ReplaceAll(hostile, `"`, `\"`)+`","paths":["calc.py"]}`)
	call("POST", "/v1/leases", tok["b"], `{"goal":"mul","paths":["calc.py"]}`)
	call("POST", "/v1/leases", tok["c"], `{"goal":"docs","paths":["docs/**"],"exclusive":true}`)
	call("POST", "/v1/leases", tok["a"], `{"goal":"docs too","paths":["docs/x.md"],"wait":"0s"}`)
	wantBoard := call("GET", "/v1/board", "human", "")
	wantStatus := call("GET", "/v1/status", "human", "")
	wantLand := call("GET", "/v1/land", "human", "")
	if err := log.Close(); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(fleetDir, "config.json"), []byte(`{"lease_mode":"shared"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	r, err := OpenReplay(ctx, dir, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	end, err := r.Snapshot(ctx, 0)
	if err != nil {
		t.Fatal(err)
	}
	same := func(name, want string, got json.RawMessage) {
		var a, b any
		_ = json.Unmarshal([]byte(want), &a)
		_ = json.Unmarshal(got, &b)
		wa, _ := json.Marshal(a)
		wb, _ := json.Marshal(b)
		if string(wa) != string(wb) {
			t.Errorf("%s differs from fleetd's:\n fleetd  %s\n replay  %s", name, wa, wb)
		}
	}
	var eb api.Board
	if err := json.Unmarshal(end.Board, &eb); err != nil || len(eb.Leases) != 3 || eb.Leases[0].Goal != hostile || !eb.Leases[0].Shared || eb.Leases[2].Shared {
		t.Fatalf("the replayed board should hold a's and b's shared leases on calc.py and c's exclusive one: %s", end.Board)
	}
	same("board", wantBoard, end.Board)
	same("land", wantLand, end.Land)
	var ws, gs api.Status
	_ = json.Unmarshal([]byte(wantStatus), &ws)
	_ = json.Unmarshal(end.Status, &gs)
	ws.DaemonRetry, gs.DaemonRetry = "", ""
	ws.Now, gs.Now = time.Time{}, time.Time{}
	if !reflectEqualJSON(ws, gs) {
		t.Errorf("status differs:\n fleetd %+v\n replay %+v", ws, gs)
	}
	// Back to the start and forward again: the same board at every point.
	mid, _ := r.Snapshot(ctx, 5)
	if _, err := r.Snapshot(ctx, 1); err != nil {
		t.Fatal(err)
	}
	mid2, _ := r.Snapshot(ctx, 5)
	if string(mid.Board) != string(mid2.Board) || mid.Replay.At != 5 {
		t.Fatalf("seeking is not deterministic: %s vs %s", mid.Board, mid2.Board)
	}
	evs, _ := r.Events(ctx, 0, 1000, 5)
	var rows []eventlog.Event
	_ = json.Unmarshal(evs, &rows)
	if len(rows) != 5 || rows[4].ID != 5 {
		t.Fatalf("events up to 5: %d", len(rows))
	}
}

func reflectEqualJSON(a, b any) bool {
	x, _ := json.Marshal(a)
	y, _ := json.Marshal(b)
	return string(x) == string(y)
}

func nilLogger() *slog.Logger { return slog.New(slog.NewTextHandler(io.Discard, nil)) }

// Under --allow-remote an IP literal and the machine's name are served; a DNS name that
// is not the machine's (what a rebinding page uses) still is not.
func TestRemoteAccess(t *testing.T) {
	h := &handler{access: Access{Names: []string{"127.0.0.1", "localhost", "::1", "devbox"}, AnyIP: true}}
	for host, want := range map[string]bool{"10.0.0.5:7474": true, "[fe80::1]:7474": true, "devbox:7474": true, "DEVBOX:1": true,
		"evil.example:7474": false, "devbox.evil.example:7474": false, "localhost:9": true} {
		if h.known(host) != want {
			t.Errorf("known(%q) = %v", host, !want)
		}
	}
}

// fleetd down: the snapshot is a 200 that says so and names the socket, never a hang or a 500.
func TestFleetdDown(t *testing.T) {
	sock := filepath.Join(t.TempDir(), "nothing-here")
	live := &Live{Client: api.NewClient(sock, "t"), Repo: "/repo", Socket: sock}
	srv := httptest.NewServer(Handler(live, LoopbackAccess))
	defer srv.Close()
	code, _, body := get(t, "GET", srv.URL+"/api/snapshot", nil)
	var s Snapshot
	if err := json.Unmarshal([]byte(body), &s); err != nil || code != 200 || s.Up || !strings.Contains(s.Error, sock) || !strings.Contains(s.Error, "not running") {
		t.Fatalf("%d %s", code, body)
	}
}

// However many pages ask at once, fleetd is read once per MinInterval, ?at= included.
func TestSnapshotCacheBoundsFleetd(t *testing.T) {
	f, url, _ := console(t)
	var wg sync.WaitGroup
	for i := range 20 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			q := ""
			if i%2 == 1 {
				q = "?at=" + strconv.Itoa(i)
			}
			if code, _, body := get(t, "GET", url+"/api/snapshot"+q, nil); code != 200 {
				t.Errorf("%d %s", code, body)
			}
		}()
	}
	wg.Wait()
	n := 0
	for _, r := range f.requests() {
		if r == "GET /v1/board" {
			n++
		}
	}
	if n != 1 {
		t.Fatalf("20 concurrent snapshots read fleetd's board %d times, want 1", n)
	}
}
