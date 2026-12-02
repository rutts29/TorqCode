# Walkthrough: two agents on Rich

This is the demo, command for command. A recording script ran these commands ([`docs/demo/`](demo/)). The output below is pasted from that recording; `[...]` marks lines cut, and nothing else is changed. It used the real `fleetd`, the real verifier container and two real Claude Code agents (Sonnet, medium effort) on 2026-11-07. It took 2 minutes 8 seconds and $0.32 at list price.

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

The recording is from 2026-11-07. Today `fleet agent setup` prints, in place of the `cd ... && PATH=...` line, what any session needs: the environment, the MCP server entry and the hook entry ([using fleet](usage.md)).

**Two tasks that both need `rich/console.py`.** Both are from [`bench/tasks/`](../bench/tasks/): `tty-interactive` (an environment variable overrides interactive-mode detection) and `print-empty-end` (`Console.print()` with no objects honours `end`). Each prompt is the task alone; the agent learns the fleet protocol from `CLAUDE.local.md`.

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

While they work, `fleet board` shows who holds what and who is waiting, and `fleet land status` shows each job. The demo's `watch_fleet` (in [`walkthrough.sh`](../scripts/demo/walkthrough.sh)) prints both whenever they change. Bob takes the lease first. Alice asks for an overlapping one and waits in line. Bob's lease stays held, `frozen`, through verification, so nothing can change his files under the verifier:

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

Alice waited 49 seconds inside one `lease_acquire` call and was granted the lease the moment bob landed. Neither agent polled. The same pair waited the same way in [m3 step 4](proof/m3-transcript.txt). The recording is from before lease tickets (v0.0.2): today a `lease_acquire` waits up to 60 seconds and then returns the holder and a ticket, and one `lease_wait` call on it blocks up to ten minutes and returns the moment the lease is granted.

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

**Stop, and leave a plain repository.** `fleet uninstall` refuses while fleetd runs, while workspaces exist, or while trunk holds work your checkout lacks ([m3 step 7](proof/m3-transcript.txt) shows all three). Here it refuses on the last, and the human takes the work with a fast-forward:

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
