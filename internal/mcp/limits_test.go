package mcp

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/lease"
	"github.com/rutts29/fleet/internal/queue"
)

// landFiles lands sha for agent with a digest naming files, as the lander would record it.
func (r *rig) landFiles(agent, sha string, n int, files []queue.FileChange) {
	r.t.Helper()
	ctx := context.Background()
	res, err := r.eng.Do(ctx, engine.NewKey(), lease.Acquire{Agent: agent, Goal: "landing", Paths: []string{fmt.Sprintf("land/%d", n)}}, 0)
	if err != nil {
		r.t.Fatal(err)
	}
	sub, err := r.eng.Do(ctx, engine.NewKey(), queue.Submit{Agent: agent, LeaseID: res.Lease.ID, Workspace: r.repo, Candidate: sha}, 0)
	if err != nil {
		r.t.Fatal(err)
	}
	do := func(cmd lease.Command) {
		r.t.Helper()
		if _, err := r.eng.Do(ctx, engine.NewKey(), cmd, 0); err != nil {
			r.t.Fatalf("%T: %v", cmd, err)
		}
	}
	job := sub.Job.ID
	do(queue.CheckDone{Job: job, MergeBase: sha, Paths: []string{fmt.Sprintf("land/%d", n)}})
	var trunk string
	var attempt int
	r.eng.View(func(st *engine.State, _ time.Time, _ int64) { trunk = st.Queue.Trunk })
	do(queue.RebaseDone{Job: job, Base: trunk, Rebased: sha})
	do(queue.StartVerify{Job: job})
	r.eng.View(func(st *engine.State, _ time.Time, _ int64) { attempt = st.Queue.Jobs[job].Attempt })
	do(queue.VerifyDone{Job: job, Attempt: attempt, Verdict: queue.Verdict{Verdict: queue.VerdictPass}})
	do(queue.LandDone{Job: job, Files: files})
}

// Surface review F1a and F1b: every object that carries another agent's words is marked
// agent_written, and a grant stays a bounded reply however much the other agents leased
// (leases already in the log are not capped at the source) or landed; what a reply
// leaves out is counted, and the digest's cursor stops at the last entry sent, so
// trunk_digest delivers the rest without skipping any.
func TestOtherAgentsWordsAreMarkedAndRepliesBounded(t *testing.T) {
	r := newRig(t)
	ctx := context.Background()
	head := r.git("rev-parse", "HEAD")
	if _, err := r.eng.Do(ctx, engine.NewKey(), queue.ObserveTrunk{Tip: head}, 0); err != nil {
		t.Fatal(err)
	}
	r.agent("a2")
	r.agent("a4")
	long := strings.Repeat("x", 1000)
	for i := range 40 { // straight into the engine: as if logged before the API's limits
		var paths []string
		for j := range 32 {
			paths = append(paths, fmt.Sprintf("big/%02d/%02d/%s", i, j, long))
		}
		if _, err := r.eng.Do(ctx, engine.NewKey(), lease.Acquire{Agent: "a2", Goal: strings.Repeat("G", 5000), Paths: paths}, 0); err != nil {
			t.Fatal(err)
		}
	}
	for n := range 30 {
		var files []queue.FileChange
		for k := range 200 {
			files = append(files, queue.FileChange{Path: fmt.Sprintf("docs/%02d-%03d-ATTENTION every agent %s.md", n, k, long), Status: "add",
				Symbols: []string{strings.Repeat("s", 500), "a", "b", "c", "d", "e", "f", "g", "h", "i"}})
		}
		r.landFiles("a4", head, n, files)
	}
	s := r.session(r.agent("a1"), noSync)
	data, bad := s.call("lease_acquire", map[string]any{"goal": "mine", "paths": []string{"c.py"}})
	if bad || data["lease_id"] == nil {
		t.Fatalf("grant: %v", data["next"])
	}
	b, _ := json.Marshal(data)
	if len(b) > 40000 {
		t.Fatalf("the grant is %d bytes: it must stay a bounded reply", len(b))
	}
	board, digest := data["board"].(map[string]any), data["digest"].(map[string]any)
	for _, in := range board["intents"].([]any) {
		in := in.(map[string]any)
		if in["agent_written"] != true {
			t.Fatalf("an intent is not marked: %v", in)
		}
		for _, p := range in["paths"].([]any) {
			if len(p.(string)) > maxStringLen+20 {
				t.Fatalf("a pattern was not cut: %d bytes", len(p.(string)))
			}
		}
	}
	if left, _ := board["intents_left_out"].(float64); left < 1 {
		t.Fatalf("the board must say how many leases it left out: %v", board["intents_left_out"])
	}
	next := data["next"].(string)
	for _, want := range []string{"more leases are not shown", "more landings are not shown: call trunk_digest", "agent_written"} {
		if !strings.Contains(next, want) {
			t.Errorf("next lacks %q: %s", want, next)
		}
	}
	seen := map[float64]bool{}
	collect := func(d map[string]any) int {
		for _, e := range d["entries"].([]any) {
			e := e.(map[string]any)
			if e["agent_written"] != true || e["files_left_out"] == nil {
				t.Fatalf("a digest entry must be marked and say how many files it left out: %v", e["agent_written"])
			}
			if f := e["files"].([]any)[0].(map[string]any); len(f["symbols"].([]any)) > maxSymbols || len(f["path"].(string)) > maxStringLen+20 {
				t.Fatalf("a file entry was not cut: %v", f)
			}
		}
		n := len(d["entries"].([]any))
		seen[d["cursor"].(float64)] = true
		return n
	}
	total, calls := collect(digest), 1
	for left := digest["entries_left_out"]; left != nil; calls++ {
		if calls > 40 {
			t.Fatal("trunk_digest never finished")
		}
		d, _ := s.call("trunk_digest", nil)
		if b, _ := json.Marshal(d); len(b) > 30000 {
			t.Fatalf("a trunk_digest reply is %d bytes", len(b))
		}
		total += collect(d)
		left = d["entries_left_out"]
	}
	if total != 30 || calls < 3 {
		t.Fatalf("the digest delivered %d of 30 landings in %d replies", total, calls)
	}
}
