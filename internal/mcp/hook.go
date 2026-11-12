package mcp

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"path/filepath"
	"strings"
	"time"

	"github.com/rutts29/fleet/internal/api"
	"github.com/rutts29/fleet/internal/engine"
	"github.com/rutts29/fleet/internal/lease"
)

// hookTimeout bounds the one round trip once fleetd answers. With the retry for a
// fleetd that is down (HookRetryMax at most) it stays below the handler timeout in the
// generated settings, so a stuck daemon gets our message, not a generic failure.
const hookTimeout = 5 * time.Second

// HookRetryMax caps how long the hook waits for a fleetd that is down (config
// daemon_retry, FLEET_DAEMON_RETRY): hookSettingsTimeout less a round trip and a margin.
const HookRetryMax = 45 * time.Second

// hookSettingsTimeout is the handler timeout Settings writes, in seconds. Settings files
// generated before 0.1.0 say 10, so their hooks are killed by Claude Code after 10 s of
// retrying, and still fail closed.
const hookSettingsTimeout = 60

// HookInput is the part of Claude Code's PreToolUse payload the hook reads.
type HookInput struct {
	ToolName  string `json:"tool_name"`
	Cwd       string `json:"cwd"`
	ToolInput struct {
		FilePath     string `json:"file_path"`     // Edit, Write, Read; always absolute
		NotebookPath string `json:"notebook_path"` // NotebookEdit; only file_path is documented as normalised
	} `json:"tool_input"`
}

// EditTarget says whether the call edits a file inside the workspace, and which
// (repo-relative). A path outside the workspace is not fleet's business. Bash
// is not parsed: shell edits are caught at landing, where the diff is the truth.
func EditTarget(in HookInput, workspace string) (rel string, isEdit bool) {
	var p string
	switch in.ToolName {
	case "Edit", "Write", "MultiEdit":
		p = in.ToolInput.FilePath
	case "NotebookEdit":
		p = in.ToolInput.NotebookPath
	default:
		return "", false
	}
	if p == "" {
		return "", false
	}
	if !filepath.IsAbs(p) {
		p = filepath.Join(in.Cwd, p)
	}
	// Both sides as the filesystem places them (surface review F5a): a workspace named
	// through a symlink, in either path, is still the workspace.
	rel, err := filepath.Rel(realPath(workspace), realPath(p))
	if err != nil || !filepath.IsLocal(rel) {
		return "", false
	}
	return filepath.ToSlash(rel), true
}

// realPath resolves the symlinks in the longest existing prefix of the absolute path p,
// so a file that does not exist yet (a Write) is placed by where its directory really is.
func realPath(p string) string {
	p = filepath.Clean(p)
	rest := ""
	for d := p; ; d = filepath.Dir(d) {
		if r, err := filepath.EvalSymlinks(d); err == nil {
			return filepath.Join(r, rest)
		}
		if filepath.Dir(d) == d {
			return p
		}
		rest = filepath.Join(filepath.Base(d), rest)
	}
}

// inGitDir says whether a repo-relative path is under a .git directory: never an
// agent's edit to make with a file tool, and never leasable (surface review F5b).
func inGitDir(rel string) bool {
	for _, seg := range strings.Split(rel, "/") {
		if strings.EqualFold(seg, ".git") {
			return true
		}
	}
	return false
}

// HookOutput is what the model sees when an edit is denied.
type hookOutput struct {
	HookSpecificOutput struct {
		HookEventName            string `json:"hookEventName"`
		PermissionDecision       string `json:"permissionDecision"`
		PermissionDecisionReason string `json:"permissionDecisionReason"`
	} `json:"hookSpecificOutput"`
}

// DenyReason is the sentence the model reads: why, and the exact next step.
func DenyReason(e lease.Edit) string {
	var b strings.Builder
	fmt.Fprintf(&b, "fleet: %s is not covered by a lease you hold. ", e.Path)
	for _, h := range e.Blockers {
		if h.Shared { // a shared lease is no wait: a shared acquire is granted beside it
			fmt.Fprintf(&b, "%s also works in it (shared lease %s; its goal, quoted, written by that agent: %q). ", h.Agent, h.LeaseID, quote(h.Goal).Text)
			continue
		}
		until := "its landing resolves"
		if !h.FreeAt.IsZero() {
			until = "it lands, is released, or " + h.FreeAt.UTC().Format(time.RFC3339)
		}
		fmt.Fprintf(&b, "%s holds it (lease %s, until %s; its goal, quoted, written by that agent: %q). ", h.Agent, h.LeaseID, until, quote(h.Goal).Text)
	}
	blocks := ""
	if e.Why == lease.EditHeld {
		blocks = " It waits briefly for the path, then says who holds it and when it frees: if it does not free, work on another part of your task that does not need that path meanwhile."
	}
	switch {
	case e.Why == lease.EditFrozen:
		fmt.Fprintf(&b, "Your lease %s is frozen because its change is queued for landing. Call land_wait on that job first; if it is rejected, the lease is yours again and you can retry this edit.", e.LeaseID)
	case e.LeaseID != "":
		fmt.Fprintf(&b, "Call lease_extend with lease_id %q and paths [%q] (new_paths if you are creating the file), then retry this edit.%s", e.LeaseID, e.Path, blocks)
	default:
		fmt.Fprintf(&b, "Call lease_acquire with a goal and paths [%q] (new_paths if you are creating the file), then retry this edit.%s", e.Path, blocks)
	}
	return b.String()
}

// EvictedLine tells an agent which of its leases the human took back, by whom and why.
func EvictedLine(ls []lease.Lease) string {
	var b strings.Builder
	for _, l := range ls {
		if l.Evicted == nil {
			continue
		}
		fmt.Fprintf(&b, "fleet: your lease %s on %s was evicted by the %s at %s (reason, written by the human: %q). ",
			l.ID, strings.Join(l.Patterns(), " "), l.Evicted.By, l.Evicted.At.UTC().Format(time.RFC3339), l.Evicted.Reason)
	}
	return strings.TrimSpace(b.String())
}

// RunHook handles one PreToolUse call: one socket round trip and no git. It
// writes a deny decision to out when the edit must not go ahead. Any error
// means the check did not happen; the caller must then block (exit 2), because
// a hook that fails silently is an edit nobody checked.
func RunHook(ctx context.Context, stdin io.Reader, out io.Writer, c *api.Client, workspace string) error {
	raw, err := io.ReadAll(stdin)
	if err != nil {
		return fmt.Errorf("read the hook payload: %w", err)
	}
	var in HookInput
	if err := json.Unmarshal(raw, &in); err != nil {
		return fmt.Errorf("parse the hook payload: %w", err)
	}
	if workspace == "" {
		return errors.New("FLEET_WORKSPACE_DIR is not set")
	}
	ctx, cancel := context.WithTimeout(ctx, hookTimeout+c.Retry())
	defer cancel()
	sink := api.WarningSink{Overlaps: "hook"} // an eviction notice, and overlaps with other agents' work
	ctx = api.WithWarningSink(ctx, &sink)
	rel, isEdit := EditTarget(in, workspace)
	if isEdit && inGitDir(rel) {
		// fleetd would deny it too, as no lease covers .git; said here, where it is
		// certain, so a lease a human approved over the whole tree does not reach it.
		return deny(out, fmt.Sprintf("fleet: %s is inside the repository's .git directory, which holds this session's own settings and hooks. Files there are not edited with %s; git changes them.", rel, in.ToolName))
	}
	if !isEdit {
		if _, err := c.Call(ctx, "POST", "/v1/activity?hook=1", "", nil, nil); err != nil { // hook=1: no look at the workspace on every tool call
			return err
		}
		return addContext(out, OverlapContext(sink.Warning()))
	}
	var res engine.Result
	if _, err := c.Call(ctx, "POST", "/v1/edits/check", engine.NewKey(), api.EditCheckRequest{Path: rel}, &res); err != nil {
		return err
	}
	if res.Edit == nil {
		return errors.New("fleetd returned no edit decision")
	}
	if res.Edit.Allowed {
		return addContext(out, OverlapContext(sink.Warning()))
	}
	reason := DenyReason(*res.Edit)
	if w := sink.Warning(); w != nil && len(w.Evicted) > 0 {
		reason = EvictedLine(w.Evicted) + " " + reason
	}
	if more := OverlapContext(sink.Warning()); more != "" {
		reason += " Also: " + more
	}
	return deny(out, reason)
}

// OverlapContext is the overlap warning as the hook hands it to the model: one line, then
// the block as JSON, so agent_written stays on what another agent wrote. "" if none.
func OverlapContext(w *api.Warning) string {
	if w == nil || len(w.Overlaps) == 0 {
		return ""
	}
	b, err := json.Marshal(map[string]any{"overlaps": w.Overlaps, "overlaps_more": w.OverlapsMore})
	if err != nil {
		return ""
	}
	return "fleet: " + overlapsNote + " " + string(b)
}

// addContext passes text to the model beside the tool's result, with no permission
// decision: the tool runs exactly as it would without the hook. Claude Code's PreToolUse
// hookSpecificOutput.additionalContext, "String added to Claude's context alongside the
// tool result" (https://code.claude.com/docs/en/hooks). Nothing to say writes nothing.
func addContext(out io.Writer, text string) error {
	if text == "" {
		return nil
	}
	var o struct {
		HookSpecificOutput struct {
			HookEventName     string `json:"hookEventName"`
			AdditionalContext string `json:"additionalContext"`
		} `json:"hookSpecificOutput"`
	}
	o.HookSpecificOutput.HookEventName = "PreToolUse"
	o.HookSpecificOutput.AdditionalContext = text
	_ = json.NewEncoder(out).Encode(o) // advice: a failed write must never become the block (exit 2)
	return nil
}

// deny writes the decision that stops the call, with the sentence the model reads.
func deny(out io.Writer, reason string) error {
	var o hookOutput
	o.HookSpecificOutput.HookEventName = "PreToolUse"
	o.HookSpecificOutput.PermissionDecision = "deny"
	o.HookSpecificOutput.PermissionDecisionReason = reason
	return json.NewEncoder(out).Encode(o)
}
