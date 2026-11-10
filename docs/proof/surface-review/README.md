# Surface review fixes: proof

This proves the findings of [`reviews/adversarial-0.1.0/surface/findings.md`](../../../reviews/adversarial-0.1.0/surface/findings.md) are fixed on the real binaries: F1a, F1b, F2, F3a to F3c, F4, F5, F6 and F7, plus N2 and the three first-time-user trip-ups. Each part reruns the review's reproduction and asserts the opposite outcome.

Rerun: `scripts/proof/surface-review.sh`. Its output is [`transcript.txt`](transcript.txt). The script builds `fleet` and `fleetd` from the tree and uses the stub verifier (`verifier_command`), so no containers run. The overlay part mounts with fuse-overlayfs and needs no root. Sockets go in a short `/tmp/fleet-surface.*` directory, so the script works from a checkout of any depth. The script stops its daemons and unmounts its workspaces on exit.

**Last run:** 99 assertions, all passed. It ran on `main` at a44d4b8 with this change applied, in about 3 minutes, peaking well under 1 GB.

| Part | The review's outcome | Now |
|---|---|---|
| F1a | A path pattern holding instructions was granted and reached other agents unmarked. An ESC/CR goal rewrote `fleet board`. | A pattern or check node with a control or format character, or longer than 300 bytes, is a 400. Intents, waiters, blockers and digest entries carry `agent_written: true` and stay lists of strings. Every CLI string with a control character prints escaped, and no forged row appears. |
| F1b | A 0.9 MB lease was granted, and bob's grant was 8,107,825 bytes. | Goals over 2,000 bytes are a 400. `max_leases_per_agent` (default 16) gives a 409 with what to do instead. Bob's grant stays under 50,000 bytes and says how many leases it left out. The digest cursor stops at the last entry it sent. |
| F2 | Reject, evict and pause did not stop a verifying job, and it landed. | `fleet land reject` ends a verifying job, and the lander kills its verification. The job built on it is invalidated, verified again on trunk and lands. Nothing of the rejected job reaches trunk. `revoke` says how to stop queued jobs. |
| F3a | Every workspace's index was one hard-linked inode. | Each index is its own copy. An in-place write in ov1 leaves ov2 clean. |
| F3b | `fleet agent setup` failed with ".git: not a directory". | Setup writes into the git directory that the `.git` file names, and the workspace lands. |
| F3c | Early warning was off silently. | Setup says it is off, and why, in `early_warning` and on stderr. |
| F4 | Editing `socket_path` cut every client off, and the hook failed closed. | fleetd writes `.fleet/socket`, and clients dial that path on every connection. `reload` reaches the daemon and lists `socket_path` under "needs restart". A restart moves to the new path. A hot-file rule v0 lacks is refused at reload. |
| F5 | An Edit through a symlinked workspace path went unchecked, and `.git/` was leasable. | Both paths are resolved, using the longest prefix that exists, before the inside/outside decision. `.git` in any segment is a 400 at the API and a denial in the hook itself. |
| F6 | A failed write burned the agent name, and a revoked agent's workspace was stranded. | Setup writes the files first and registers last. `--take-over` gives the workspace to a new agent and records `workspace_created` with that agent. A rerun never truncates a working token file. |
| F7 | Any check mode was granted. | The mode list comes from `api.CheckModes`, and a test keeps it equal to the checker's tuple. A bad mode or an empty node is a 400. |
| N2 | `fleet mcp` worked on its working directory. | It works on `FLEET_WORKSPACE_DIR` when that is set. |
| T1 | fleetd failed with a bare `bind: invalid argument`. | The error names `socket_path` and the config file. |
| T2 | The hook needed five variables in Claude Code's environment, and `fleet board` failed inside a workspace. | The generated hook entry carries `--dir`, `--workspace-dir` and `--token-file`. The CLI finds `.fleet` from the workspace's git config. |
| T3 | The README showed eight tools and a stale setup line. | The README shows ten tools, has an interactive-setup section, and a note on the 2026-11-07 recording. |

## Not proven here

- **Claude Code and symlinks.** The current [hooks reference](https://code.claude.com/docs/en/hooks), checked 2026-11-10, says `tool_input.file_path` is always absolute for Write, Edit and Read. It says nothing on whether Claude Code resolves symlinks first. The hook now resolves both sides itself, so the answer no longer matters for correctness. No real Claude Code session was started.
- **A real client and a large tool result.** The bound was chosen against Claude Code's documented limits: 25,000 tokens, and text over 50,000 characters moved to a file. No real client was given a 50 KB result.
- **A job in landing.** The stub lane never holds a job in `landing` long enough to try rejecting it. That a reject of a landing job is refused is shown by `TestInvalidation` in `internal/queue`.
