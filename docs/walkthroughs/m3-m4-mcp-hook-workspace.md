# Walkthrough 3: what an agent sees (MCP server, edit hook) and where it works (workspaces)

Milestones 3 and 4. The core to know cold is still the event log, leases and queue (walkthroughs 1 and 2). This one covers the edges an agent touches: `internal/mcp/protocol.go` and `hook.go` line by line, the two changes milestone 3 made to the core, and the shape of `internal/workspace`. Line numbers refer to commit `80991ff`.

## The path of one agent action

```
Claude Code session (headless, in its workspace)
  ├─ tool call mcp__fleet__lease_acquire ─► `fleet mcp` (stdio, one per session) ─► fleetd socket ─► engine
  ├─ Edit rich/console.py ─► PreToolUse hook `fleet hook pre-tool-use` ─► POST /v1/edits/check ─► allow | deny + reason
  └─ git commit; land_submit; land_wait ─► queue (walkthrough 2)
```

Identity is the `FLEET_TOKEN` in the environment of the MCP server and the hook. No tool takes an agent name as an argument, so a model cannot act as another agent.

---

## 1. `internal/mcp/protocol.go` (252 lines): MCP by hand

MCP over stdio is JSON-RPC 2.0, one JSON object per line. The server implements only what Claude Code uses: `initialize`, `ping`, `tools/list`, `tools/call`, and the `notifications/cancelled` notification. It is written on the standard library; the official SDK would add about 11 modules for these four methods.

**Lines 22–24, versions.** Claude Code 2.1.319 asks for protocol `2025-11-25`. The server echoes the client's version if it speaks it, else offers its newest (lines 153–169, `initialize`).

**Lines 34–50, `request`, `response`, `rpcError`.** `ID` is a `json.RawMessage` because an id may be a string or a number, and `0` is a real id. A missing id means the message is a notification and must never be answered.

**Lines 55–98, `Serve`.** One goroutine reads lines from stdin and feeds a channel; the main loop selects on that channel, a read error, and context cancellation. End of input is the normal end of a session. The deferred `calls.wg.Wait()` runs after `cancel`, so a tool call blocked in a wait gets cancelled and records its `wait_ended` before the process exits.

**Lines 101–150, `handle`.** One line in, at most one reply out:
- Not JSON → parse error. A batch → refused (Claude Code does not send them).
- No id → notification. The only one acted on is `notifications/cancelled`, which cancels the matching running call.
- `tools/call` → the tool runs **in its own goroutine** (lines 137–147). That is the important design point: `land_wait` can block for minutes, and the loop must still answer a `ping` or run another tool call meanwhile. A cancelled call writes nothing, because the client has stopped listening for that id.
- Anything else with an id → "method not found". Claude Code's first message is in fact an unknown method (`server/discover`), and answering it with that error is what the handshake expects.

**Lines 171–199, `output`.** A mutex around the writer. Tool goroutines finish in any order; two JSON lines must never interleave.

**Lines 201–243, `inflight`.** A map from request id to cancel function plus a wait group: start, done, cancel.

Two things learned from running it against the real CLI (they are in the proof, not just in comments):
- When a tool returns `structuredContent`, the model is shown that and not the text `content`. So the "what to do next" sentence lives in a `next` field inside the structured data.
- A schema containing `"required": null` makes Claude Code silently drop every tool from the server while still reporting it as connected. The proof asserts the tools are actually present.

The tools themselves (`tools.go`) are thin: validate arguments, call fleetd over the socket, shape the result. At this milestone the eight tool definitions together were about 693 tokens (there are ten since 0.0.2, not remeasured), paid on every request by every agent, which is why descriptions are short.

---

## 2. `internal/mcp/hook.go` (134 lines): the edit-time check

Claude Code runs this before every tool call (`PreToolUse`), passing JSON on stdin.

**Lines 22–30, `HookInput`.** Only what is needed: the tool name, the working directory, and the target path (`file_path` for Edit/Write, `notebook_path` for NotebookEdit).

**Lines 35–56, `EditTarget`.** Is this call an edit to a file inside the workspace? Only the file tools count. A path outside the workspace is not fleet's business. `filepath.IsLocal` rejects paths that escape with `..`. **Bash is deliberately not parsed**: guessing what a shell command writes is unreliable, and edits made through the shell are caught at landing, where the diff is the truth.

**Lines 67–90, `DenyReason`.** The sentence the model reads. It always names the exact next step: `lease_extend` with this lease id and path, or `lease_acquire`, or `land_wait` if the agent's own lease is frozen for a landing. If another agent holds the path it says who, until when, and quotes that agent's goal marked as written by that agent.

**Lines 96–134, `RunHook`.** One socket round trip, no git calls:
- Not an edit → `POST /v1/activity`. Every tool call is a heartbeat that renews the agent's leases.
- An edit → `POST /v1/edits/check`. Allowed → exit quietly. Denied → print `permissionDecision: "deny"` with the reason. That form is what makes the reason reach the model; a hook that exits 0 with plain text is shown only to a human.
- Any error returns an error, and the caller exits non-zero with the settings marked `onFailure: block`. **The hook fails closed**: if fleetd stays down, edits are blocked, never silently allowed. Since 0.0.3 it first retries for `daemon_retry` (30 s by default), so a fleetd restart does not stop a session (section 6 of the 0.1.0 walkthrough).

Measured latency: 13–19.5 ms median per call on a loaded 4-core machine, dominated by process start.

**What the hook is and is not.** It is fast feedback at the moment an agent is about to do work that cannot land. It is not the control. In the proof runs some agents made every edit through shell commands and never triggered it. The control is the lease check at landing (`checkDone`, walkthrough 2), which no agent can bypass.

---

## 3. Two changes to the core

**`EditCheck` in `lease/decide.go`.** The hook's question, "may this agent edit this path now?", is answered by the pure core (`checkEdit`) and recorded as an `edit_checked` event with one of five outcomes: `covered`, `hot_file` (allowed), `no_lease`, `held`, `frozen` (denied). It uses `Covers`, not `Overlap`: the question is about one concrete path, and the model is told who holds it, so a glob that merely *might* overlap must not be named as the holder. The events are the data for the lease-compliance metric.

**One blocked request per agent.** While an agent has a lease request blocked in a wait, a second acquire or extend from the same agent is refused (`ErrAlreadyWaiting`, HTTP 409) instead of ending the first one's wait. Reads, edit checks, releases and `land_submit` pass through. Only the request that owns the wait may end it; the new `FinalAttempt` mode marks the owner's last try when its time runs out.

**A lost wake-up, fixed in `engine.Do`.** The milestone 1 wait loop did: try, then fetch the "something changed" channel, then sleep. A release landing between the try and the fetch was missed, and the waiter slept a full renew step (a minute) on a path that was already free. The fix is the standard order for a condition wait: **take the channel first, then try, then sleep**. Any change after the channel is taken closes it and wakes the sleeper. Before the fix this failed in 2 of 40 repeated runs under load; after it, 60 runs under the race detector are clean. This is worth being able to explain: it is the classic check-then-wait race.

---

## 3b. Early warning without the hook (`internal/api/wscheck.go`, 545 lines)

Added with the 2026-11-06 product decision: the guarantee is isolation plus the lease check at landing, and the edit hook is an optional adapter. So fleetd gives the same early warning to any agent, with nothing installed in its harness: on every call that carries an agent's token, fleetd looks at that agent's workspaces itself.

**Where it fires.** Three places, each recorded with a `via`: any fleet call (`warnOnReply`, line 467: the warning rides on the reply as the `X-Fleet-Warning` header and the MCP layer puts it in the tool result), the post-commit hook fleet writes into the workspace it made (`fleet lease check --commit`, best effort, never blocks a commit), and `land_submit` (`refuseOutOfLease`, line 511), where it is not advice: a candidate that touches paths outside the lease it names is refused before a job exists, with the fence's own rule, so the answer is what `checkDone` would have decided after the wait.

**Reading a workspace an agent controls (header comment, lines 25–43).** An agent owns its workspace's `.git`: its config can set `core.fsmonitor` and filter drivers, and its hooks are its own, and a plain `git status` on the host would run all of them as the user fleetd runs as. So git here gets a `GIT_DIR` fleetd owns (`checkConfig`, lines 118–131: hooks path `/dev/null`, fsmonitor off), with the agent's objects and a *private copy* of its index passed by path. The copy matters twice: an agent in a container writes its index as uid 0, and git settles a stat mismatch by writing the index back, so the agent's index is never written or locked by fleetd's look, and its next `git add` cannot fail because fleetd happened to be looking. HEAD is read through `git ls-remote`, that is upload-pack, the one command built to serve untrusted repositories. The proof plants all of these (a hook, a filter driver, fsmonitor) and asserts none fired.

**What counts as changed (`changed`, line 310; `base`, line 289).** Everything the agent touched since it left trunk: committed, staged, unstaged and untracked. The base is the merge base with trunk, or the agent's last landed candidate if that is on this branch, because a squash on trunk still looks unlanded to `merge-base` until the agent syncs. Results are reused only inside a one-second burst (`burstWindow`): the index and HEAD cannot be the cache key, since a shell edit touches neither and that is the very edit this exists to catch. One look is bounded by five seconds; past that the call goes on with no warning.

**What is recorded (`lease/decide.go`, `warnEdits`, line 368).** Changes only: a path first seen outside the leases is one `edit_warned` event with its `via` and first-seen time, and an agent that stays dirty across a hundred calls leaves one event, not a hundred. When a whole-workspace check no longer sees a path, `edit_warn_cleared` records it with how long it was out. A refused submit is a fact each time and is always written. These events, with `edit_checked` from the hook, are the data for the benchmark's "out-of-lease edits caught, and time from edit to detection".

**The sentence the model reads (`warnNext`, line 383)** names the one next step from the same state the decision read: extend the newest active lease with these paths, or, if the lease is frozen for a landing, `land_wait` first, or acquire. Paths are capped at twenty per warning with a count of the rest, so a warning cannot fill a context window.

## 4. Agent setup (`cmd/fleet/agent.go`, `internal/mcp/setup.go`)

`fleet agent setup NAME` registers the agent and writes, under the workspace's `.git/fleet/` (never in the tracked tree, so it cannot be committed): the MCP config with `${FLEET_TOKEN}` as a placeholder, the hook settings, and a short protocol in `CLAUDE.local.md`. `fleet agent command NAME` prints the environment, the MCP server entry and the optional hook entry, and forces no permission mode or tool list (`--headless-example` adds a labelled `claude -p` line). Since 0.1.0 setup writes the token to a mode-600 file in the config directory and the MCP config names that file (`--print-token` keeps the placeholder form above). The choices below are the ones the demo's and the benchmark's headless command line makes; fleet itself forces none of them.

- `--permission-mode dontAsk` with an explicit `--allowedTools` list: no prompts, and the file tools cannot rewrite `.git/` or `.claude/`, which `bypassPermissions` would allow.
- `--mcp-config ... --strict-mcp-config`: only fleet's server, no project or user servers leaking in.
- By default the token is in a mode-600 file that the MCP config names; `--print-token` passes it by environment only and writes it nowhere.

`fleet uninstall` removes `.fleet/`, the `fleet` remote and the exclude line, and refuses while the daemon runs or landed commits exist only on trunk.

---

## 4b. The protocol after 0.0.2 (`internal/mcp/tools.go`, `setup.go`)

What the pilot measured against the agent (write-up §3.6) changed the MCP surface, not the lease semantics:

- **Ten tools.** `lease_acquire`, `lease_extend`, `lease_release`, `lease_wait`, `lease_drop`, `board_intents`, `trunk_digest`, `land_submit`, `land_wait`, `workspace_sync`.
- **One call to start.** A `lease_acquire` grant carries `board` and `digest` (and `behind_trunk`), built by the same helpers the two standalone tools use; the session cursor moves with it.
- **The first wait is short, the chosen wait is long, both capped by the daemon.** `lease_acquire` and `lease_extend` wait at most 60 s (`lease.DefaultPolicy`, `fleet init` writes `lease_wait: "1m0s"`), so the agent soon learns who holds the path and can choose. A `lease_wait` on the ticket blocks up to `ticket_wait` (10 min by default, from `lease_wait` to 15 min, `Policy.TicketCap`) and returns the moment the ticket is granted: an agent that chose to wait does it in one call, not one turn per minute. `wait_seconds` can shorten either, never lengthen it, and the reply says `wait_capped_to_seconds` when it was asked to. The caps are enforced in `internal/api` for `/v1/leases` and for ticket waits, so a client that skips the MCP layer is capped too; both are in `GET /v1/status` and change live on `fleet reload`.
- **A denial is actionable.** It names each holder's agent and goal, whether it is frozen in a landing and which job, `ttl_left_seconds` and `free_by`, and, when the request took a ticket, `ticket`, `position` and the agents ahead. Its `next`: call `lease_wait` with the ticket (it blocks server-side up to `ticket_wait`, said in the reply, and returns the grant) or work on another part of the task and call `lease_wait` later; `lease_drop` gives the place back. Never loop on `lease_acquire`.
- **One call to land.** `land_submit` has `wait` (default true): it queues and blocks through verification, returning what `land_wait` returns; `land_wait` resumes a job whose wait ran out, and its reply says that calling it again is waiting, not polling.
- **Rejections give a way out.** One hint per verifier code (`codeHints`): a test that passes on trunk is a regression guard and is kept, the change needs one new test that fails without it; a vacuous test needs a real assertion; a timeout or a crash names the running test and says the check did not complete. No text suggests removing a test.
- **The instruction text** (`setup.go`, mirrored in `bench/harness/instructions/S3.md`, a test keeps them equal) is seven steps, says "work on another part of your task" rather than "another task" (an agent with one task cannot do otherwise), and forces no mode or tool set.

Proof: `scripts/proof/mcp-turns.sh` on the real fleetd, MCP server and verifier, Rich trunk: a landing in 3 MCP calls against 6 before; the contending agent's denial at 60 s with the holder's job id; a 900 s wait capped at 60; its ticket granted at the instant of the holder's release, before it asked again (`docs/proof/mcp-turns/`).

## 5. Workspaces (`internal/workspace`, milestone 4)

This section is an overview with pointers, not line by line.

- **Interface** (`workspace.go`): `Create, Get, List, Exec, PutFiles, GetFiles, Destroy`, with optional `Snapshot, Fork, Pause, Resume, PortURL` behind a capabilities struct, so overlay or remote sandbox providers can be added without changing callers.
- **The v0 provider** (`local.go`): each workspace is its own repository whose `objects/info/alternates` points at `trunk.git`'s object store. It is **not** `git worktree add`: a worktree shares refs with trunk, so an agent could move `main`. Here `git update-ref` inside a workspace moves only that workspace's own ref; the `trunk` remote is fetch-only with a push URL that fails loudly; and a `pre-receive` hook in `trunk.git` refuses direct pushes. Honest limit: the same OS user can delete that hook, which is the "malicious local user" the threat model puts out of scope.
- **Sync** (`sync.go`): fetch trunk, rebase the workspace branch, return conflicting paths as data.
- **Shared dependency cache** (`venv.go`): a per-workspace venv built by `uv` from the trunk lockfile, hardlinked from one cache, so an extra venv costs about 0.5 MB instead of 7.4 MB.
- **The overlay provider** (`overlay.go`, `overlay_mount.go`, `overlay_open.go`; chosen by `workspace_provider: "overlay"` in `.fleet/config.json`, read by `workspace.Open`): one read-only base checkout per trunk SHA under `<root>/base/<sha>/`, and each workspace is a fuse-overlayfs mount of that base with its own upper layer. The base is immutable while mounted (the kernel's overlay rule), reference-counted from the workspace index and removed only when no workspace uses it; `.git` is a file in the upper layer pointing at the workspace's own git dir, with alternates to `trunk.git` outside any overlay, so trunk's objects are never under a mount. Measured on `torvalds/linux --depth 1` (`docs/proof/m4-overlay-bench.md`): 1,000 workspaces in 1,977 MB, 124 KB per extra workspace, 70 ms to create, against 1,856 MB and 27–35 s per full copy. The cost is cold reads through FUSE (the first `git status` in a fresh Linux workspace is 10–15 s; warm operations are 1–1.7× a clone) and one helper process per mount that grows to about 50 MB once the tree is walked. It refuses `--standalone` and `--with-venv` for now, so the sandboxed benchmark still uses the clone provider.
- **Measured** (`docs/proof/m4-workspace-bench.md`): disk and create time scale with the checkout, not the history (20 MB and about 230 ms per Rich workspace). Both this provider and plain worktrees hit the disk floor at about 740 Rich workspaces and at 10 workspaces of a 1.25 GB tree. That is the measured case for the copy-on-write provider added after v0 (the overlay bullet above).

---

## 6. How it was proven

`scripts/proof/m3.sh` (`docs/proof/m3-transcript.txt`, agent logs in `docs/proof/m3-agent-logs/`) uses real Claude Code agents against the real `fleetd` and verifier on the Rich benchmark trunk: a real agent is denied an edit, reads the reason, takes a lease and retries; one agent completes a task from prompt to landed commit with hidden tests passing; two agents on overlapping tasks take turns on `rich/console.py` and both land; a `land_wait` longer than two minutes still returns to the model; with fleetd stopped an edit is blocked; uninstall leaves a normal repo.

Two of the proof's assertions had to be corrected when the coordinator reran it, and both corrections say something about agents: one assumed an agent edits with the `Edit` tool (it may use the shell for everything), the other assumed a landing is one commit (an agent that fixes and recommits lands two).

## 7. What to be able to do closed-book

1. Say what MCP over stdio is on the wire and list the four methods the server implements.
2. Explain why each tool call runs in its own goroutine and why output needs a mutex.
3. Explain deny-with-reason versus exit-0 warning, and why the hook fails closed.
4. Explain why the hook is feedback and the landing check is the control.
5. Draw the lost wake-up race and the fix.
6. Explain why a workspace is a clone with alternates and not a worktree.
7. Explain how fleetd reads a workspace the agent controls without running the agent's hooks, and why the index is copied.
8. Say where the early warning fires and which of the three places refuses instead of warning.
