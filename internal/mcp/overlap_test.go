package mcp

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"net"
	"net/http"
	"path/filepath"
	"strings"
	"sync"
	"testing"

	"github.com/rutts29/fleet/internal/api"
	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/lease"
)

// fakeFleetd answers every call, putting one overlap on the reply to a request that asks
// for overlaps ("only the first", like fleetd, which tells each once). It records how
// each request asked.
type fakeFleetd struct {
	mu    sync.Mutex
	asked []string
	given bool
}

var anOverlap = api.OverlapWarning{AgentWritten: true, Other: "a2", State: "working", Files: []api.OverlapFile{{Path: "calc.py", Their: "FIVE by a2"}}, Advice: "keep clear"}

func (f *fakeFleetd) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	via := r.Header.Get(api.OverlapsHeader)
	f.asked = append(f.asked, via)
	give := via != "" && !f.given
	f.given = f.given || give
	f.mu.Unlock()
	if give {
		b, _ := json.Marshal(api.Warning{Overlaps: []api.OverlapWarning{anOverlap}})
		w.Header().Set(api.WarningHeader, string(b))
	}
	if r.URL.Path == "/v1/edits/check" {
		_ = json.NewEncoder(w).Encode(engine.Result{Edit: &lease.Edit{Allowed: true}})
		return
	}
	_, _ = w.Write([]byte("{}"))
}

func startFake(t *testing.T) (*fakeFleetd, *api.Client) {
	t.Helper()
	sock := filepath.Join(t.TempDir(), "s")
	ln, err := net.Listen("unix", sock)
	if err != nil {
		t.Fatal(err)
	}
	f := &fakeFleetd{}
	srv := &http.Server{Handler: f}
	go func() { _ = srv.Serve(ln) }()
	t.Cleanup(func() { _ = srv.Close() })
	return f, api.NewClient(sock, "t")
}

// The hook passes an overlap to the model beside the tool's result, as Claude Code's
// PreToolUse additionalContext, and decides nothing: no permissionDecision at all.
func TestHookPassesOverlapsAsContextAndDecidesNothing(t *testing.T) {
	for _, tool := range []string{"Bash", "Edit"} {
		f, c := startFake(t)
		ws := t.TempDir()
		payload, _ := json.Marshal(map[string]any{"tool_name": tool, "cwd": ws, "tool_input": map[string]string{"file_path": filepath.Join(ws, "calc.py")}})
		var out bytes.Buffer
		if err := RunHook(context.Background(), bytes.NewReader(payload), &out, c, ws); err != nil {
			t.Fatal(err)
		}
		var o map[string]map[string]any
		if err := json.Unmarshal(out.Bytes(), &o); err != nil {
			t.Fatalf("%s: one JSON object on stdout: %q", tool, out.String())
		}
		h := o["hookSpecificOutput"]
		ctxText, _ := h["additionalContext"].(string)
		if h["hookEventName"] != "PreToolUse" || !strings.Contains(ctxText, `"their_lines":"FIVE by a2"`) || !strings.Contains(ctxText, `"agent_written":true`) {
			t.Fatalf("%s: %v", tool, h)
		}
		if _, ok := h["permissionDecision"]; ok {
			t.Fatalf("%s: the overlap warning must never decide a permission: %v", tool, h)
		}
		if f.asked[0] != "hook" {
			t.Fatalf("%s: the hook asks for overlaps as the hook: %q", tool, f.asked)
		}
		// Nothing more to tell: the hook is silent again.
		out.Reset()
		if err := RunHook(context.Background(), bytes.NewReader(payload), &out, c, ws); err != nil || out.Len() != 0 {
			t.Fatalf("%s: silent with nothing to tell: %q %v", tool, out.String(), err)
		}
	}
}

// A tool's answer carries what any of its calls was told, in its own overlaps block,
// even when a later call's reply had none, and even when the tool fails.
func TestToolResultCarriesOverlapsOnceTold(t *testing.T) {
	_, c := startFake(t)
	twoCalls := func(fail bool) func(context.Context, json.RawMessage) (answer, error) {
		return func(ctx context.Context, _ json.RawMessage) (answer, error) {
			for range 2 {
				if _, err := c.Call(ctx, "POST", "/v1/activity", "", nil, nil); err != nil {
					return answer{}, err
				}
			}
			if fail {
				return answer{}, errors.New("it failed")
			}
			return answer{next: "done"}, nil
		}
	}
	res := runTool(context.Background(), twoCalls(false), nil)
	data := res.StructuredContent.(map[string]any)
	if _, ok := data["warning"]; ok {
		t.Fatalf("an overlap alone is not a lease warning: %v", data)
	}
	ov, ok := data["overlaps"].([]api.OverlapWarning)
	if !ok || len(ov) != 1 || ov[0].Other != "a2" || data["overlaps_note"] == nil || data["next"] != "done" {
		t.Fatalf("got %v", data)
	}
	f2, c2 := startFake(t)
	c = c2
	res = runTool(context.Background(), twoCalls(true), nil)
	if !res.IsError || !strings.Contains(res.Content[0].Text, "Also, overlaps:") || !strings.Contains(res.Content[0].Text, "FIVE by a2") {
		t.Fatalf("a failed tool still delivers what was told: %+v", res)
	}
	if f2.asked[0] != "call" {
		t.Fatalf("a tool asks as a call: %q", f2.asked)
	}
}
