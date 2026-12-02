# Torq Code

> Torq Code was called `fleet` while it was built. The binaries, the commands and the Go module still use that name (`fleet`, `fleetd`), and so do these documents.

`fleet` lets several coding agents work on one git repository at once without stepping on each other. A daemon, `fleetd`, gives each agent a lease on the files it means to change, lands every change through one verified lane into a trunk it owns, and records every decision in an append-only event log. The agents talk to it over MCP. **What it guarantees:** nothing lands outside the scope an agent declared, trunk only moves to a commit that was verified as exactly that commit, every agent sees who else is in its files, and a real conflict goes back to the agent that wrote the change, with the landing it collided with named, before anything lands. **What it costs** was measured against a rebase-and-retest merge queue on the same verifier, with the bound fixed before the run (cost per landed change within +5%; time is recorded beside it: [`docs/benchmark/protocol.md`](docs/benchmark/protocol.md), amendments A8 and A9). In the 0.1.0 measured run (21 tasks from real filed issues and published security advisories in pydantic-ai, agno and fastmcp, four agents, three runs per arm) it ended about level with the queue on cost and time, passed 60 hidden tests of 63 against the queue's 57, and no run broke trunk or left a regression (see [Benchmark](#benchmark) for the table, the earlier runs and what the numbers do not establish).

Core in Go, verifier checker and benchmark harness in Python. Apache-2.0.

![fleet console, the landing lane: one job waiting for a person, two rejected with the reason, two landed](docs/demo/console-landing-lane.png)

*`fleet console` on a small scripted fleet of three agents (no model): the landing lane, with a change rejected for a real conflict and the landings it collided with named. See [`fleet console`](#see-your-fleet-fleet-console).*

## Why

Git, branches and pull requests were built for people working at human speed. Put several agents on one repo and three things break. **Isolation:** agents on one branch overwrite each other, and a worktree per agent copies files but shares ports, caches and dependencies. **Wasted work:** agents spend most of their tokens reading, and parallel agents add duplicated exploration, overwritten changes and rework after conflicts. **Verification:** agents write weak tests and sometimes game them, so "the tests pass" is not enough on its own. The brief's §1 cites the evidence for each.

## How it works

```
  agent (Claude Code)       agent (Claude Code)
   own workspace             own workspace
        |  MCP tools + optional edit hook  |
        v                                  v
  +-------------------- fleetd -----------------------+
  |  leases      CAS, fencing epochs, TTL, waits      |
  |  queue       submitted > verifying > landed       |
  |  event log   SQLite (WAL), append-only, one writer|
  +---------------------------------------------------+
        | rebased candidate            | update-ref old->new
        v                              v
  verifier container              .fleet/trunk.git  <-- git fetch fleet
  (no network, read-only)         (bare, owned by fleetd)    (your checkout)
```

- **Leases.** An agent asks for the paths it will change and is answered at once, with the other agents already in those files and their goals. Leases are shared by default (`lease_mode`): two agents can work in one file, and git merges what does not overlap. An agent can ask for an exclusive lease for a rename or a migration; then others wait in line with a ticket (`lease_wait` blocks up to ten minutes and returns the moment the lease is granted), and an exclusive request is not starved by later shared ones. A real conflict is found when the second change lands: it is sent back naming, per file, the landing that touched it, and `workspace_sync` leaves the agent ready to resolve and resubmit. Leases carry a fencing epoch and a TTL. Shared append-only files such as `CHANGELOG.md` are not leased; they are merged at landing. An existing setup without `lease_mode` in its config keeps exclusive leases. Proofs: [shared leases](docs/proof/shared-leases/transcript.txt), [two real agents resolving a forced conflict](docs/proof/conflict-smoke/agno.txt), [m1](docs/proof/m1-transcript.txt) (grants, waits, deadlock refusal, crash recovery, expiry; exclusive mode), [m2 step 7](docs/proof/m2-transcript.txt) (a stale epoch is refused).
- **Enforcement at landing.** The guarantee does not depend on the agent following instructions: a change that touches a file outside its lease is refused at submit ([m2 step 4](docs/proof/m2-transcript.txt)). An adversarial review of v0.0.1 forged a verdict from test code, approved a parked job over the mounted socket without a token, and moved an edit past the lease through a rename on trunk. Each is closed and shown closed on the real binaries ([verifier isolation](docs/proof/verifier-isolation/), [review closure](docs/proof/review-closure/transcript.txt), [F5–F7](docs/proof/verifier-f5-f7/transcript.txt)). The written limit: test code runs under its own uid and cannot write the verdict, but code that manages to run inside the checker's reporter process is outside that fence.
- **One verified landing lane.** Each change is rebased onto trunk, verified in a container, and landed with a compare-and-swap on the trunk ref, one at a time. With `verify_width` above 1 the next jobs in line are verified at the same time, each on the commit of the job ahead, and verified again if that job does not land ([batched lane](docs/proof/batched-lane/README.md): width 2 lands 1.8× as many changes per hour as width 1 on the proof's workload). The verifier runs the existing tests (PASS_TO_PASS) and the new ones before and after (FAIL_TO_PASS), rejects tests that check nothing, and flags deleted assertions. The check runs the full suite, stops as soon as its verdict can only be a rejection ([proof](docs/proof/fast-reject/)), and reruns a possibly flaky failure alone before it rejects. Test code has no network and a read-only filesystem outside its work directory ([verifier proof](docs/proof/verifier-transcript.txt), cases 1–10; [m2](docs/proof/m2-transcript.txt) steps 5, 6, 8, 9).
- **The event log.** Every decision is an event in one SQLite table, written through one ordered path. State is rebuilt from the log on start. A `kill -9` of an idle daemon, of one mid-verification, and of one between the landing event and the ref update all recover ([m1 step 7](docs/proof/m1-transcript.txt), [m2 steps 8a and 8b](docs/proof/m2-transcript.txt)).
- **MCP tools and the optional hook.** Ten tools: `lease_acquire`, `lease_extend`, `lease_wait`, `lease_drop`, `lease_release`, `board_intents`, `trunk_digest`, `land_submit`, `land_wait`, `workspace_sync`. What one agent writes (goals, path patterns, landed file names, test ids) reaches other agents marked `agent_written` and cut to fit one reply, and `fleet board` and the other commands print it escaped ([surface review](docs/proof/surface-review/README.md)). A Claude Code PreToolUse hook can deny an unleased edit with the reason, and when fleetd is down it waits for a bounded time (30 s by default, so a daemon restart does not stop a session) and then fails closed ([operations](docs/proof/operations/transcript.txt) section 1; [m3](docs/proof/m3-transcript.txt) steps 2 and 6). The hook is an adapter for early feedback; landing is where the rule holds.
- **Workspaces.** Each agent gets its own checkout and a Python venv whose package files are hardlinked from a shared cache. A workspace cannot move trunk ([m4](docs/proof/m4-transcript.txt)). The workspace provider is an interface; an overlay provider is measured in [m4-overlay](docs/proof/m4-overlay-bench.md).

## Walkthrough

This is the demo, command for command. A recording script ran these commands ([`docs/demo/`](docs/demo/)). The output below is pasted from that recording; `[...]` marks lines cut, and nothing else is changed. It used the real `fleetd`, the real verifier container and two real Claude Code agents (Sonnet, medium effort) on 2026-11-07. It took 2 minutes 8 seconds and $0.32 at list price.

Prerequisites: Go, Docker, git 2.45 or newer, jq, Python 3, Claude Code (logged in), a clone of Rich in `.work/rich-upstream` (`git clone https://github.com/Textualize/rich .work/rich-upstream`), and the verifier images (`docker build -t fleet-verifier:dev verifier` and `docker build --target deps -t fleet-verifier-deps:dev verifier`). Run everything from this repository's root.

**Build, and set fleet up on a copy of Rich.** `build_trunk.sh` checks out Rich at the benchmark's pinned commit with the eight benchmark task changes reverted, so the tasks below have work to do.

```console
$ make build
go build -o bin/ ./cmd/...
$ export PATH=$PWD/bin:$PATH
$ DEMO=.work/demo
$ bench/tasks/build_trunk.sh .work/rich-upstream $DEMO/rich
reproducible: built twice, same SHA
064180b2b53a602ebfa6b25ec0d6c89cd588db8c
$ fleet init --repo $DEMO/rich
fleet set up in /home/dev/fleet/.work/demo/rich/.fleet
  trunk /home/dev/fleet/.work/demo/rich/.fleet/trunk.git (main 064180b2b53a)
  fetch it with: git fetch fleet
  start the daemon: fleetd --dir /home/dev/fleet/.work/demo/rich/.fleet
$ export FLEET_DIR=$PWD/$DEMO/rich/.fleet
$ fleetd --dir $FLEET_DIR 2>$DEMO/fleetd.log &
$ until fleet status >/dev/null 2>&1; do sleep 0.2; done; fleet status
fleetd on /home/dev/fleet/.work/demo/rich/.fleet
  events 2, epoch 0, live leases 0, waiting 0
[...]
```

**Two agents, each in its own workspace.** `fleet agent setup` registers the agent, writes its MCP config, hook settings and a short `CLAUDE.local.md` into the workspace, and writes the token to a mode-600 file (`--print-token` prints it once instead; the demo uses that so the recording can mask it with `tee` and `sed`).

```console
$ fleet workspace create alice --with-venv
workspace alice for alice
  path   /home/dev/.local/state/fleet/workspaces/rich-01e1ba17/alice
  branch agent/alice at trunk 064180b2b53a
  venv   .venv (package files: hardlink)
[...]
$ fleet agent setup alice --print-token | tee $DEMO/alice.setup | sed -E "s/(FLEET_TOKEN=)[A-Z2-7]+/\1<masked>/"
agent alice set up in workspace alice
  config /home/dev/.local/state/fleet/workspaces/rich-01e1ba17/alice/.git/fleet
  export FLEET_TOKEN=<masked>   (shown once; kept nowhere)

cd /home/dev/.local/state/fleet/workspaces/rich-01e1ba17/alice && PATH=/home/dev/.local/state/fleet/workspaces/rich-01e1ba17/alice/.venv/bin:"$PATH" [...]
$ fleet workspace create bob --with-venv
[...]
$ fleet agent setup bob --print-token | tee $DEMO/bob.setup | sed -E "s/(FLEET_TOKEN=)[A-Z2-7]+/\1<masked>/"
[...]
```

The recording is from 2026-11-07. Today `fleet agent setup` prints, in place of the `cd ... && PATH=...` line, what any session needs: the environment, the MCP server entry and the hook entry (next section).

### Setting up an interactive session

The same setup serves a terminal session, an IDE or another harness; nothing above is specific to `claude -p`.

```console
$ fleet workspace create alice                 # a checkout of trunk under ~/.local/state/fleet/workspaces/, not in your repo
$ fleet agent setup alice                      # writes the config, then registers alice; the token goes to a mode-600 file
agent alice set up in workspace alice
  config <workspace>/.git/fleet
  token  <workspace>/.git/fleet/token   (mode 600; FLEET_TOKEN_FILE names it)

Environment for the session (the socket is ...):
  FLEET_DIR=...  FLEET_TOKEN_FILE=...  FLEET_WORKSPACE=alice  FLEET_WORKSPACE_DIR=<workspace>  [...]
MCP server entry [...]
Hook entry, optional [...]
$ cd <workspace> && claude --mcp-config <workspace>/.git/fleet/mcp.json --settings <workspace>/.git/fleet/settings.json
```

- Both generated entries carry their own settings (the MCP entry in its `env`, the hook entry in its arguments), so either can be merged into the settings you already use and the session can start however you start sessions. `fleet mcp` works on `FLEET_WORKSPACE_DIR` whatever directory the client starts it in. `fleet agent command alice` prints all of it again.
- Inside a workspace, `fleet board`, `fleet status` and `fleet sync` find `.fleet` from the workspace's own git config; elsewhere they need `FLEET_DIR` or `--dir`.
- `--with-venv` builds the workspace's virtualenv from the repository's `poetry.lock` and refuses a repository without one; leave it off otherwise.
- A unix socket path has at most 107 bytes. In a deeply nested checkout, set `socket_path` in `.fleet/config.json` to a short path (fleetd says so if it cannot bind). fleetd writes the path it listens on to `.fleet/socket`, and clients dial that, so editing `socket_path` while fleetd runs takes effect at its next start without cutting anyone off.
- An agent that runs as your user on your machine can do what you can, including reading `.fleet/human.token` and other agents' token files. Where the human's controls must hold against an agent, run the agent in a container or as another user; the benchmark's agents run in containers.
- To stop a queued job, `fleet land reject JOB --message WHY` ends any job not yet landing; a job already landing finishes. After `fleet agent revoke alice`, `fleet agent setup alice2 --workspace alice --take-over` gives her workspace to a new agent, and the log records it.

**Two tasks that both need `rich/console.py`.** Both are from [`bench/tasks/`](bench/tasks/): `tty-interactive` (an environment variable overrides interactive-mode detection) and `print-empty-end` (`Console.print()` with no objects honours `end`). Each prompt is the task alone; the agent learns the fleet protocol from `CLAUDE.local.md`.

**Both agents at once.** `fleet agent command` prints what any session needs (the environment, the MCP server entry, the optional hook entry) and forces no permission mode or tool list; `--headless-example` adds a labelled `claude -p` line. `run_agent` runs that example, plus the demo's own `dontAsk` and tool list, the model and effort, `--setting-sources project,local` to keep this machine's personal Claude Code settings out, and `--no-session-persistence`. `feed.py` prints one line per tool call and keeps the whole stream in a file. Interactive sessions work the same way.

```console
$ run_agent() {  # run_agent NAME TASK: the example line fleet prints for NAME, plus this run's permission mode, tools, model and settings
  ( export FLEET_TOKEN=$(grep -oP "FLEET_TOKEN=\K[A-Z2-7]+" $DEMO/$1.setup)
    export PROMPT=$(cat bench/tasks/$2/prompt.md)
    timeout -k 10 1800 bash -c "$(fleet agent command $1 --headless-example) --permission-mode dontAsk --allowedTools \"Read Edit Write NotebookEdit Glob Grep Bash mcp__fleet__*\" --strict-mcp-config --model claude-sonnet-5-5 --effort medium --setting-sources project,local --no-session-persistence"
  ) | scripts/demo/feed.py $1 $DEMO/$1.jsonl
}
$ run_agent alice tty-interactive & A=$!
$ run_agent bob print-empty-end & B=$!
```

While they work, `fleet board` shows who holds what and who is waiting, and `fleet land status` shows each job. The demo's `watch_fleet` (in [`walkthrough.sh`](scripts/demo/walkthrough.sh)) prints both whenever they change. Bob takes the lease first. Alice asks for an overlapping one and waits in line. Bob's lease stays held, `frozen`, through verification, so nothing can change his files under the verifier:

```console
[00:04] bob   <- lease_acquire (0s): Lease L1 held. Edit inside it, commit, then land_submit.
[...]
[00:11] alice fleet lease_acquire rich/console.py rich/diagnose.py docs/source/console.rst tests/test...
[...]
LEASE  AGENT  EPOCH  STATUS   UNTIL     GOAL                                 PATHS
L1     bob    1      frozen   10:11:48  print() with no objects honours end  rich/console.py tests/test_console.py
-      alice  -      waiting  -         -                                    rich/console.py rich/diagnose.py docs/source/console.rst tests/test_console.py
J1  verifying  agent bob  lease L1  5fd0b79188bd
  rebased 8407af602906 on 064180b2b53a, attempt 1
[00:30] bob   fleet land_wait job=J1
[00:59] bob   <- land_wait (29s): Landed on trunk as 8407af602906; the lease is released. This change is done. Your workspace does not have that commit yet: call...
[01:00] alice <- lease_acquire (49s): Lease L2 held. Trunk has moved past your workspace: call workspace_sync before you edit, then edit inside the lease, commit...
[01:01] alice fleet workspace_sync
[...]
J2  verifying  agent alice  lease L2  d63e44c8bc07
  rebased 7a506476a4c6 on 8407af602906, attempt 1
[01:54] alice <- land_wait (26s): Landed on trunk as 7a506476a4c6; the lease is released. This change is done. Your workspace does not have that commit yet: call...
[...]
[01:58] alice finished: success, 15 turns, 117s, $0.1738 at list price
```

Alice waited 49 seconds inside one `lease_acquire` call and was granted the lease the moment bob landed. Neither agent polled. The same pair waited the same way in [m3 step 4](docs/proof/m3-transcript.txt). The recording is from before lease tickets (v0.0.2): today a `lease_acquire` waits up to 60 seconds and then returns the holder and a ticket, and one `lease_wait` call on it blocks up to ten minutes and returns the moment the lease is granted.

**What happened, from the event log.** The board, the queue and the digest are all projections of one log:

```console
$ fleet land status
J1  landed  agent bob  lease L1  5fd0b79188bd
  rebased 8407af602906 on 064180b2b53a, attempt 1
J2  landed  agent alice  lease L2  d63e44c8bc07
  rebased 7a506476a4c6 on 8407af602906, attempt 1
$ fleet digest
16        J1                       8407af602906  bob  goal (agent-written): "print() with no objects honours end"
  modify  CHANGELOG.md
  modify  rich/console.py          Console
  modify  tests/test_console.py    test_print_no_objects_honours_end test_tty_compatible
27        J2                       7a506476a4c6  alice  goal (agent-written): "TTY_INTERACTIVE env var"
[...]
```

The recording also lists the raw events: `lease_granted` (bob), `wait_started` (alice), then bob's `job_submitted`, `job_rebased`, `job_verify_started`, `job_verify_result pass`, `job_landed`, `lease_released`, then alice's `wait_ended granted` and `lease_granted`, and the same job sequence for her.

**The landed commits on trunk.** One commit per landing, each carrying the job, the lease and the exact candidate the verifier passed:

```console
$ git -C $DEMO/rich fetch -q fleet
$ git -C $DEMO/rich log -2 --stat --format="%n%h %s%n%n%(trailers)" fleet/main

7a506476 Add TTY_INTERACTIVE env var to override interactive-mode detection

Fleet-Job: J2
Fleet-Lease: L2
Fleet-Candidate: d63e44c8bc07fc19c4a6c8f258c590c33986b3fd
Fleet-Goal: TTY_INTERACTIVE env var
[...]
8407af60 Console.print() with no objects honours end

Fleet-Job: J1
Fleet-Lease: L1
Fleet-Candidate: 5fd0b79188bdb9ed8969f9550f7a4e7579a0d14e
Fleet-Goal: print() with no objects honours end
[...]
```

Both agents added a line to `CHANGELOG.md`; it is a hot file, merged at landing, and both lines are on trunk with no conflict markers. The script then runs each task's hidden tests, which the agents never saw, against trunk: both pass.

**Stop, and leave a plain repository.** `fleet uninstall` refuses while fleetd runs, while workspaces exist, or while trunk holds work your checkout lacks ([m3 step 7](docs/proof/m3-transcript.txt) shows all three). Here it refuses on the last, and the human takes the work with a fast-forward:

```console
$ kill %fleetd; wait %fleetd || true
$ fleet workspace destroy alice; fleet workspace destroy bob
destroyed alice
destroyed bob
$ fleet uninstall --repo $DEMO/rich || true
fleet: trunk's main (7a506476a4c6) has commits on no branch or tag of this checkout; `git fetch fleet && git merge fleet/main` first, or pass --force to lose them
$ git -C $DEMO/rich merge --ff-only fleet/main
Updating 064180b2..7a506476
Fast-forward
[...]
$ fleet uninstall --repo $DEMO/rich
removed /home/dev/fleet/.work/demo/rich/.fleet, the fleet remote and the exclude line; /home/dev/fleet/.work/demo/rich is a normal repository
$ git -C $DEMO/rich status --short --branch; git -C $DEMO/rich remote; git -C $DEMO/rich log --oneline -3
## trunk
origin
7a506476 (HEAD -> trunk) Add TTY_INTERACTIVE env var to override interactive-mode detection
8407af60 Console.print() with no objects honours end
064180b2 Benchmark trunk: Rich 9d8f9a37 with 8 task changes reverted
```

### See your fleet: `fleet console`

    fleet console            # prints http://127.0.0.1:7474/?key=...
    fleet console --open     # and open the browser

A live, read-only console for one fleet, served from the fleet binary itself: no install, nothing fetched from the network. It shows each agent's goal and files, who else is in the same files, the landing lane with every verdict and the reason for any rejection, the event log as a filterable timeline, and what waits for you, with the exact command to run. It never runs a command for you.

It listens on 127.0.0.1 only, refuses requests from other sites, and needs the key in the URL it prints at start (the browser keeps it as a cookie), so another user on the same machine cannot read your fleet through it. On a remote box, forward the port: `ssh -L 7474:127.0.0.1:7474 host`. Everything an agent wrote is shown as text, never as markup.

    fleet console --replay path/to/run    # serve a recorded fleet from its event log

Replay rebuilds the fleet from its event log with fleetd's own code, and a slider moves it to any moment in the run ([proof](docs/proof/console/README.md)).

## Getting trunk into your pull-request flow

Trunk is verified; your team's review and CI still decide what reaches `main`. `fleet export` hands trunk over as a branch on your remote, and your normal pull request takes it from there:

```
$ fleet export review/fleet-1
pushed 04bd965ec865 to review/fleet-1 on git@github.com:you/repo.git
  sha 04bd965ec8651bd189b8b1e818469770b0abe2ad
  open the pull request: https://github.com/you/repo/compare/review/fleet-1?expand=1
  or: gh pr create --head review/fleet-1
```

- It runs on the host, as you, with your git credentials. No fleet token is involved, and it refuses to run in an agent's session.
- The remote is `--remote <name|url>`, or the `origin` of the repo you ran `fleet init` in.
- It never moves the remote's default branch. Pushing to GitHub's `main` stays your decision; `--force-default main` is the one way, and only for that name.
- Exporting the SHA a branch already has does nothing and says so. A branch that has history trunk lacks is left alone unless you pass `--force`.
- fleet prints the pull-request link and opens nothing. With fleetd running, the export is also recorded in its log (actor human).
- Importing is manual: when `main` moves, fetch it and rebase as you would any branch. [Proof](docs/proof/export/transcript.txt) (`scripts/proof/export.sh`).

## What fleet does not do

- **Pushing to GitHub stays a human decision, by design.** Trunk is a bare repo that fleetd owns. Your checkout fetches from it, and you push when you choose (or hand it over with `fleet export`).
- **No harness.** fleet replaces the workflow layer between agents and git, nothing else. It does not plan, assign tasks or pick models. The MCP server is plain JSON-RPC over stdio ([m3 step 1a](docs/proof/m3-transcript.txt)); Claude Code is what the proofs run, and it gets a ready-made config and hook.
- **Local first.** One machine, a unix socket, SQLite and Docker. No fleet service to sign up for and no fleet account. Remote workspace providers fit behind the same interface when they are needed.

## Security model

The threat is an agent that ignores its instructions, and test code written by one. What holds against it, each shown on the real binaries:

- **Scope is enforced at landing, not asked for.** A change that touches a file outside its lease is refused at submit, including an edit moved past the lease through a rename ([m2 step 4](docs/proof/m2-transcript.txt), [review closure](docs/proof/review-closure/transcript.txt)).
- **Trunk moves only to the commit that was verified.** The landing is a compare-and-swap on the trunk ref, and a stale fencing epoch is refused ([m2 step 7](docs/proof/m2-transcript.txt)). A workspace cannot move trunk ([m4](docs/proof/m4-transcript.txt)).
- **Test code cannot write its own verdict.** It runs in a container with no network and a read-only filesystem outside its work directory, under its own uid ([verifier isolation](docs/proof/verifier-isolation/)).
- **Every call needs a token, and a human action needs the human token.** An agent cannot approve its own parked job over the socket (same transcript).
- **What one agent writes is data to the next.** Goals, paths and test ids reach other agents marked `agent_written` and cut to size, and the CLI prints them escaped ([surface review](docs/proof/surface-review/README.md)).
- **The edit hook fails closed** when the daemon stays down ([operations](docs/proof/operations/transcript.txt)).

Three of these were holes found by an adversarial review of v0.0.1 (a forged verdict, an approval without a token, the rename) and are closed. Known limits: code that manages to run inside the checker's reporter process is outside the fence; fleetd trusts the local user and the machine it runs on; one host only.

## Benchmark

The pilot (v0.0.1, 24 novel feature tasks in three AI-ecosystem repositories, decision rules fixed before any run) is published as it landed: fleet's guarantees held in every run, and the cost thesis was not supported ([`docs/benchmark/writeup.md`](docs/benchmark/writeup.md), [`docs/proof/pilot/`](docs/proof/pilot/)). The repairs that followed and their development rerun are in [`docs/proof/pilot-002/`](docs/proof/pilot-002/). The measured run of 2026-11-11/12 put fleet against a plain rebase-and-retest merge queue on 13 tasks from real filed issues in two repositories, four agents, three runs each ([`docs/proof/measured-0.1.0/`](docs/proof/measured-0.1.0/), protocol amendments A13 to A15 of [`docs/benchmark/protocol.md`](docs/benchmark/protocol.md)): every guarantee held in every fleet run, with no conflict, broken trunk or regression against the queue's seven conflicts; cost per passing change and hidden-test passes were even (fleet 2% above, 12 of 13 tasks passing on both sides; the 5% bound is not shown at this size). Fleet took about twice as long, its agents waiting on exclusive file leases and on a check that held the test slot longer than the tests ran. That is what 0.1.0 changed before it is measured again: leases are shared by default and conflicts are resolved by their author before landing, a check no longer re-analyses unchanged test files (one check on agno went from 307 s to 198 s, [proof](docs/proof/verify-overhead/)), and a check stops as soon as its verdict can only be a rejection ([proof](docs/proof/fast-reject/)). 

**The 0.1.0 measured run (2026-11-13)** put that design against the same plain queue on 21 tasks from real filed issues and published security advisories in three repositories: four agents, one test slot, three runs per arm per set, the arms interleaved ([`docs/proof/measured-0.1.0-c/`](docs/proof/measured-0.1.0-c/) holds each run's summary). It is in-sample: the landing lane was tuned on these tasks after a pilot (protocol amendment A17).

| Task set | Arm | Time per run (min) | Mean cost per run, list price | Hidden tests passed | Landed |
|---|---|---|---|---|---|
| pydantic-ai (5 long tasks) | plain queue | 23.4, 30.9, 22.1 | $6.36 | 12 of 15 | 15 of 15 |
| | fleet | 25.5, 27.8, 30.2 | $5.57 | 14 of 15 | 15 of 15 |
| agno (8 tasks) | plain queue | 33.1, 28.5, 30.3 | $3.36 | 23 of 24 | 24 of 24 |
| | fleet | 30.2, 28.9, 28.8 | $3.46 | 23 of 24 | 24 of 24 |
| fastmcp security (8 tasks) | plain queue | 31.3, 28.8, 29.4 | $2.02 | 22 of 24 | 24 of 24 |
| | fleet | 40.3, 32.4, 33.0 | $2.31 | 23 of 24 | 24 of 24 |

No run in either arm broke trunk or left a regression, and every conflict was resolved by the agent whose change it was. Fleet's agents no longer idle: over the three sets it took about 7% longer than the queue, cost about 3% less and passed three more hidden tests of 63, none of which is a difference this many runs can establish. On the security set fleet was slower (35.2 against 29.8 minutes) and dearer. The pooled gate of the protocol has not been computed for this run. All measured runs are headless `claude -p` sessions; fleet itself works the same for an interactive session.

## Reading

- Walkthroughs of the core code: [event log, leases, engine](docs/walkthroughs/m1-eventlog-lease-engine.md); [queue and lander](docs/walkthroughs/m2-queue-lander.md); [MCP, hook, workspaces](docs/walkthroughs/m3-m4-mcp-hook-workspace.md).
- Proofs, one per milestone, each from a script under [`scripts/proof/`](scripts/proof/) that fails loudly: [`docs/proof/`](docs/proof/).
- The demo recording and how to replay it: [`docs/demo/`](docs/demo/).

## About this repository

The history was rewritten before publication. Internal working notes, the design, research and review documents, raw agent session logs, screenshots, and the website and design files were removed, and machine-specific paths were replaced; a few commits are empty for that reason, and some documents still mention files that are no longer here. Commit hashes quoted inside older proofs and documents refer to the history before that rewrite. The benchmark harness can check an account's usage before a run through `tools/claude-usage.sh`, which is not shipped.
