// Package console serves fleet's web console: a read-only page, on the person's own
// machine, of what one fleet is doing (agents, the files they hold and share, the
// landing lane, the event log, what waits for a person). The page is plain HTML, CSS
// and JavaScript embedded in the binary; it loads nothing from anywhere else.
//
// The console is read-only by construction. Its HTTP server answers GET on a fixed
// table of paths and nothing else, and its data comes from a Source: Live calls a
// fixed set of fleetd's read routes with the human's token, Replay rebuilds the same
// views from a recorded event log. No path, query or header a browser sends reaches
// fleetd: the console makes its own requests.
package console

import (
	"context"
	"embed"
	"encoding/json"
	"errors"
	"io/fs"
	"net"
	"net/http"
	"net/url"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/rutts29/fleet/internal/api"
	"github.com/rutts29/fleet/internal/lease"
)

//go:embed assets
var assets embed.FS

// Snapshot is everything the page shows except the event log, in one reply. The five
// fleetd replies are kept as fleetd wrote them, so what the page reads is what
// `fleet board --json`, `fleet status --json` and `fleet land status --json` print.
type Snapshot struct {
	Mode   string `json:"mode"` // "live" or "replay"
	Repo   string `json:"repo"`
	Socket string `json:"socket,omitempty"`
	Up     bool   `json:"up"`
	Error  string `json:"error,omitempty"`

	Health json.RawMessage `json:"health,omitempty"` // GET /v1/health
	Status json.RawMessage `json:"status,omitempty"` // GET /v1/status
	Board  json.RawMessage `json:"board,omitempty"`  // GET /v1/board
	Queue  json.RawMessage `json:"queue,omitempty"`  // GET /v1/queue
	Land   json.RawMessage `json:"land,omitempty"`   // GET /v1/land

	// Overlaps maps each live lease to the other agents' live leases on the same
	// files (lease.Overlap, the rule fleetd itself uses), and Files is the same fact
	// per path pattern. Both are derived here from Board.
	Overlaps map[string][]string `json:"overlaps"`
	Files    []FileRow           `json:"files"`

	Replay *Position `json:"replay,omitempty"`
}

// FileRow is one leased path pattern and every lease or ticket overlapping it.
type FileRow struct {
	Pattern   string      `json:"pattern"`
	Agents    int         `json:"agents"` // distinct agents holding or waiting
	Contended bool        `json:"contended"`
	Holders   []FileEntry `json:"holders"`
	Waiting   []FileEntry `json:"waiting,omitempty"`
}

// FileEntry is one agent's lease (or ticket) in a FileRow, by the pattern it leased.
type FileEntry struct {
	Agent   string `json:"agent"`
	LeaseID string `json:"lease_id,omitempty"`
	Ticket  uint64 `json:"ticket,omitempty"`
	Pattern string `json:"pattern"`
	Shared  bool   `json:"shared"`
	Status  string `json:"status,omitempty"`
}

// Position is where a replay stands in its log.
type Position struct {
	At        int64     `json:"at"` // the last event applied
	First     int64     `json:"first"`
	Last      int64     `json:"last"`
	Count     int       `json:"count"`
	AtTime    time.Time `json:"at_time"`
	FirstTime time.Time `json:"first_time"`
	LastTime  time.Time `json:"last_time"`
	Source    string    `json:"source"` // the directory the log was read from
}

// Source is where the console's data comes from.
type Source interface {
	// Snapshot is the state now (live) or after event at (replay; 0 means the end).
	Snapshot(ctx context.Context, at int64) (Snapshot, error)
	// Events returns up to limit events after since, oldest first, as fleetd's
	// GET /v1/events does; a replay stops at event at (0: the end).
	Events(ctx context.Context, since int64, limit int, at int64) (json.RawMessage, error)
}

// derive fills Overlaps and Files from the board.
func derive(s *Snapshot) {
	s.Overlaps, s.Files = map[string][]string{}, []FileRow{}
	if len(s.Board) == 0 {
		return
	}
	var b api.Board
	if json.Unmarshal(s.Board, &b) != nil {
		return
	}
	overlaps := func(p, q []string) bool {
		for _, a := range p {
			for _, c := range q {
				if lease.Overlap(a, c) {
					return true
				}
			}
		}
		return false
	}
	for _, l := range b.Leases {
		for _, m := range b.Leases {
			if l.Agent != m.Agent && overlaps(l.Patterns(), m.Patterns()) {
				s.Overlaps[l.ID] = append(s.Overlaps[l.ID], m.ID)
			}
		}
	}
	seen := map[string]bool{}
	var pats []string
	for _, l := range b.Leases {
		for _, p := range l.Patterns() {
			if !seen[p] {
				seen[p] = true
				pats = append(pats, p)
			}
		}
	}
	for _, w := range b.Waits {
		for _, p := range w.Patterns {
			if !seen[p] {
				seen[p] = true
				pats = append(pats, p)
			}
		}
	}
	for _, p := range pats {
		row := FileRow{Pattern: p, Holders: []FileEntry{}}
		agents := map[string]bool{}
		for _, l := range b.Leases {
			for _, q := range l.Patterns() {
				if lease.Overlap(p, q) {
					row.Holders = append(row.Holders, FileEntry{Agent: l.Agent, LeaseID: l.ID, Pattern: q, Shared: l.Shared, Status: string(l.Status)})
					agents[l.Agent] = true
					break
				}
			}
		}
		for _, w := range b.Waits {
			for _, q := range w.Patterns {
				if lease.Overlap(p, q) {
					row.Waiting = append(row.Waiting, FileEntry{Agent: w.Agent, Ticket: w.Ticket, Pattern: q})
					agents[w.Agent] = true
					break
				}
			}
		}
		row.Agents = len(agents)
		row.Contended = row.Agents > 1
		s.Files = append(s.Files, row)
	}
	slices.SortStableFunc(s.Files, func(a, b FileRow) int {
		if a.Agents != b.Agents {
			return b.Agents - a.Agents
		}
		return strings.Compare(a.Pattern, b.Pattern)
	})
}

// MinInterval is the shortest time between two snapshots fleetd is asked for, however
// many pages are open: a page polls every two seconds, and more tabs add no load.
const MinInterval = time.Second

// Access says which Host names the console answers to. A page reached through any
// other name (a DNS rebinding page, whose name resolves to this machine) is refused;
// the port is not checked, so an ssh or IDE port forward still works. Names are the
// loopback names unless --allow-remote adds this machine's name and any IP literal
// (an IP literal cannot be rebound).
type Access struct {
	Names []string
	AnyIP bool
}

// LoopbackAccess is the console on 127.0.0.1, the default.
var LoopbackAccess = Access{Names: []string{"127.0.0.1", "localhost", "::1"}}

// Handler serves the console from src to the names in access.
func Handler(src Source, access Access) http.Handler {
	static, err := fs.Sub(assets, "assets")
	if err != nil {
		panic(err) // the embed pattern above guarantees the directory
	}
	_, live := src.(*Live)
	return &handler{src: src, access: access, static: static, live: live}
}

type handler struct {
	src    Source
	access Access
	static fs.FS
	live   bool // a live source: snapshots are cached for MinInterval

	mu     sync.Mutex
	cached []byte
	at     time.Time
}

// files is the whole set of paths the console answers, with their types.
var files = map[string]string{
	"/":            "index.html",
	"/index.html":  "index.html",
	"/app.js":      "app.js",
	"/app.css":     "app.css",
	"/favicon.svg": "favicon.svg",
}

// CSP allows the page's own script, style and data calls and nothing else: no inline
// script or style, no other origin, no frames, no forms, no plugins.
const CSP = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; " +
	"base-uri 'none'; form-action 'none'; frame-ancestors 'none'"

func (h *handler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	hd := w.Header()
	hd.Set("Content-Security-Policy", CSP)
	hd.Set("X-Content-Type-Options", "nosniff")
	hd.Set("Referrer-Policy", "no-referrer")
	hd.Set("X-Frame-Options", "DENY")
	hd.Set("Cross-Origin-Resource-Policy", "same-origin")
	hd.Set("Cross-Origin-Opener-Policy", "same-origin")
	hd.Set("Cache-Control", "no-store")
	if why := h.foreign(r); why != "" {
		http.Error(w, "fleet console: "+why, http.StatusForbidden)
		return
	}
	if r.Method != http.MethodGet {
		hd.Set("Allow", "GET")
		http.Error(w, "fleet console is read-only: GET only", http.StatusMethodNotAllowed)
		return
	}
	switch r.URL.Path {
	case "/api/snapshot":
		h.snapshot(w, r)
		return
	case "/api/events":
		h.events(w, r)
		return
	}
	name, ok := files[r.URL.Path]
	if !ok {
		http.NotFound(w, r)
		return
	}
	b, err := fs.ReadFile(h.static, name)
	if err != nil {
		http.Error(w, "missing asset", http.StatusInternalServerError)
		return
	}
	hd.Set("Content-Type", contentType(name))
	_, _ = w.Write(b)
}

func contentType(name string) string {
	switch {
	case strings.HasSuffix(name, ".js"):
		return "text/javascript; charset=utf-8"
	case strings.HasSuffix(name, ".css"):
		return "text/css; charset=utf-8"
	case strings.HasSuffix(name, ".svg"):
		return "image/svg+xml"
	}
	return "text/html; charset=utf-8"
}

// foreign says why a request did not come from the console's own page: a Host that
// is not the console's (a DNS rebinding page), an Origin of another site, or a
// browser saying the request is cross-site. "" means it is the console's own.
func (h *handler) foreign(r *http.Request) string {
	if !h.known(r.Host) {
		return "unknown Host " + strconv.Quote(r.Host) + ": open the URL fleet console printed (127.0.0.1 or localhost, any forwarded port)"
	}
	if o := r.Header.Get("Origin"); o != "" {
		u, err := url.Parse(o)
		if err != nil || u.Scheme != "http" || !strings.EqualFold(u.Host, r.Host) {
			return "cross-origin request refused: another site cannot read your fleet"
		}
	}
	switch r.Header.Get("Sec-Fetch-Site") {
	case "", "same-origin", "none":
	default:
		return "cross-site request refused: another site cannot read your fleet"
	}
	return ""
}

// known says whether a Host header names this console (see Access).
func (h *handler) known(host string) bool {
	name := host
	if n, _, err := net.SplitHostPort(host); err == nil {
		name = n
	}
	name = strings.ToLower(strings.TrimSuffix(strings.TrimPrefix(name, "["), "]"))
	return slices.Contains(h.access.Names, name) || (h.access.AnyIP && net.ParseIP(name) != nil)
}

func (h *handler) snapshot(w http.ResponseWriter, r *http.Request) {
	at, err := intParam(r, "at", 0)
	if err != nil {
		http.Error(w, err.Error(), http.StatusBadRequest)
		return
	}
	// A live snapshot is cached for MinInterval, and the lock is held across the fetch:
	// however many pages are open and whatever they ask, fleetd is read at most once a
	// second. A replay is computed in memory, per position, and not cached.
	if h.live {
		h.mu.Lock()
		defer h.mu.Unlock()
		if h.cached != nil && time.Since(h.at) < MinInterval {
			writeJSON(w, h.cached)
			return
		}
	}
	ctx, cancel := context.WithTimeout(r.Context(), 10*time.Second)
	defer cancel()
	s, err := h.src.Snapshot(ctx, at)
	if err != nil {
		http.Error(w, err.Error(), http.StatusBadRequest)
		return
	}
	derive(&s)
	b, err := json.Marshal(s) // escapes <, > and & in every string: agent text stays data
	if err != nil {
		http.Error(w, err.Error(), http.StatusInternalServerError)
		return
	}
	if h.live {
		h.cached, h.at = b, time.Now()
	}
	writeJSON(w, b)
}

func (h *handler) events(w http.ResponseWriter, r *http.Request) {
	since, err1 := intParam(r, "since", 0)
	limit, err2 := intParam(r, "limit", 500)
	at, err3 := intParam(r, "at", 0)
	if err := errors.Join(err1, err2, err3); err != nil || limit < 1 || limit > 1000 {
		http.Error(w, "since, at: event ids; limit: 1 to 1000", http.StatusBadRequest)
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 10*time.Second)
	defer cancel()
	b, err := h.src.Events(ctx, since, int(limit), at)
	if err != nil {
		http.Error(w, err.Error(), http.StatusBadGateway)
		return
	}
	writeJSON(w, reencode(b))
}

// reencode rewrites a JSON reply with HTML-significant characters escaped, as
// json.Marshal does: fleetd's raw replies reach the page in the same form as the snapshot.
func reencode(b []byte) []byte {
	var v any
	if json.Unmarshal(b, &v) != nil {
		return b
	}
	out, err := json.Marshal(v)
	if err != nil {
		return b
	}
	return out
}

func writeJSON(w http.ResponseWriter, b []byte) {
	w.Header().Set("Content-Type", "application/json")
	_, _ = w.Write(b)
}

func intParam(r *http.Request, name string, def int64) (int64, error) {
	v := r.URL.Query().Get(name)
	if v == "" {
		return def, nil
	}
	n, err := strconv.ParseInt(v, 10, 64)
	if err != nil || n < 0 {
		return 0, errors.New(name + ": want a non-negative integer")
	}
	return n, nil
}

// Loopback says whether a listen address stays on this machine.
func Loopback(addr string) bool {
	host, _, err := net.SplitHostPort(addr)
	if err != nil {
		return false
	}
	if host == "localhost" {
		return true
	}
	ip := net.ParseIP(host)
	return ip != nil && ip.IsLoopback()
}
