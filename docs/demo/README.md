# The v0 demo recording

`fleet-v0.cast` is a terminal recording of the [README walkthrough](../../README.md#walkthrough), run for real: the real `fleetd`, the real verifier container and two real Claude Code agents on a copy of Rich. `fleet-v0.txt` is the same run as plain text. `run.json` holds the run's facts.

## Replay

```
asciinema play docs/demo/fleet-v0.cast
```

(`uv tool install asciinema` if it is missing.) Press space to pause. The recording is 150x45; widen the terminal if lines wrap.

## What it shows, and when

| At | What |
|---|---|
| 0:00 | `make build`, Rich at the benchmark's pinned commit, `fleet init` |
| 0:04 | `fleetd` starts; workspaces and agent setup for `alice` and `bob` |
| 0:05 | The two task prompts; both agents start at once |
| 0:17 | `fleet board`: bob holds `rich/console.py`; alice is `waiting` behind him |
| 0:35 to 1:05 | Bob commits and submits; his lease is `frozen` while job J1 is `verifying`; J1 lands |
| 1:05 | Alice's single `lease_acquire` call returns after 49 s: lease granted, and fleet tells her trunk moved, so she syncs first |
| 1:59 | Alice's job J2 is verified and lands on top of bob's |
| 2:05 | `fleet land status`, the event log, `fleet digest`, the two trunk commits with their `Fleet-*` trailers, and the script's checks (hidden tests pass on trunk) |
| 2:07 | fleetd stopped, workspaces destroyed, `fleet uninstall` refuses until the human merges trunk, then leaves a plain repository |

The timings come from the cast's own event times (`run.json`, `sections`).

The recording is of v0.0.1's protocol, before lease tickets. Alice's one `lease_acquire` call waited 49 s for the grant. Today a `lease_acquire` waits up to 60 s and then returns the holder and a ticket, and one `lease_wait` call on that ticket blocks up to ten minutes and returns the moment the lease is granted. Leases are exclusive in the recording and still are; shared leases are planned, not built.

## The run

| | |
|---|---|
| Recorded | 2026-11-07, 09:41 UTC |
| fleet commit | `4ee74ee`. That commit changes only `docs/benchmark/writeup.md`, so the product code is the same as at `d86ddd6`. `scripts/demo/` itself was not yet committed. |
| Agents | Claude Code 2.1.319, `claude-sonnet-5-5`, effort medium, headless (`-p`) |
| alice, `tty-interactive` | 15 turns, 117 s, $0.1738 |
| bob, `print-empty-end` | 10 turns, 62 s, $0.1412 |
| Total | $0.315 at list price, as Claude Code reports it (`costBasis: list`); not a bill |
| Length | 2:08 of wall clock, and 2:08 of playback |

## How it was made

`scripts/demo/record.sh` builds, cleans up any earlier run, checks the 5-hour usage gate, and records `scripts/demo/walkthrough.sh` with `asciinema rec --idle-time-limit 2`. A pause longer than 2 s plays back as 2 s; in this run playback and wall clock agree to the second, since the agents' feed rarely went quiet that long. The walkthrough prints each command with `$ ` and then runs that same string, so what you see is what ran. Lines that print nothing (saving process IDs, writing the exit status for `record.sh`) are the only ones not shown.

Things to know when you read it:

- **The token is masked.** `fleet agent setup` prints the agent's token once. The command is piped through `tee` and `sed`, visibly, so the token goes to a file under `.work/` and the screen shows `<masked>`. `record.sh` deletes those files afterwards and fails if any saved file holds an agent token, a login token or the account's identity.
- **A clean environment.** The recording runs under `env -i` with only `HOME`, `USER`, `LANG`, `TERM`, `SHELL`, `PATH`, `XDG_RUNTIME_DIR` and `DOCKER_CONTEXT`, as a fresh terminal has them. Without it, a recording started from inside another Claude Code session would hand that session's variables to the agents.
- **`feed.py` is a filter.** The agents' stream-json is long. `scripts/demo/feed.py` prints one line per tool call, fleet's reply to each fleet call, and the session's result line. The full streams stay in `.work/demo/`.
- **The checks section is not a README step.** It is the script asserting, from fleetd's event log and git, that both jobs landed, alice waited on `rich/console.py` while bob held it, trunk moved by exactly two commits with the trailers, `CHANGELOG.md` has both agents' lines and no conflict markers, the hidden tests pass, and fleetd logged no error. After the recording, `record.sh` checks the plain checkout again (both commits, trailers, hidden tests) and checks that every line in the README's walkthrough blocks is a line of `fleet-v0.txt`.

## Rerun

```
scripts/demo/record.sh
```

It overwrites the three files here. It needs `.work/rich-upstream` (a Rich clone), `.work/tasks/venv` (the hidden tests' venv), Docker, and Claude Code logged in. A rerun is two real agent sessions, about $0.30 at list price. Which agent gets `rich/console.py` first can differ between runs; the script fails if neither waits on the other. `DEMO_REHEARSAL_BIN=scripts/demo/rehearsal scripts/demo/record.sh` runs everything with a stand-in `claude` that takes the lease, applies the task's reference solution and lands it through the fleet CLI, for zero tokens, and writes to `.work/demo-rehearsal/`. It proves the plumbing, not the agents.
