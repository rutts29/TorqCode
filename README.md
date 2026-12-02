# Torq Code

> Torq Code was called `fleet` while it was built. The binaries, the commands and the Go module still use that name (`fleet`, `fleetd`), and so do these documents.

Torq Code lets several coding agents work on one git repository at once without stepping on each other. A daemon, `fleetd`, leases files to agents, lands every change through one verified lane into a trunk it owns, and records every decision in an append-only event log. Agents talk to it over MCP.

![fleet console, the landing lane: one job waiting for a person, two rejected with the reason, two landed](docs/demo/console-landing-lane.png)

*`fleet console` on a small scripted fleet of three agents (no model): a change rejected for a real conflict, with the landings it collided with named.*

## The problem

Git, branches and pull requests were built for people working at human speed. Put several agents on one repository and three things break:

- **Isolation.** Agents on one branch overwrite each other, and a worktree per agent copies files but still shares ports, caches and dependencies.
- **Wasted work.** Parallel agents explore the same code twice, overwrite each other's changes and redo work after conflicts.
- **Verification.** Agents write weak tests and sometimes game them, so "the tests pass" is not enough on its own.

## What it does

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

- **Leases.** An agent declares the files it will change and sees at once who else is in them. Leases are shared by default; an agent can ask for an exclusive one for a rename or a migration.
- **Enforcement at landing.** A change that touches a file outside its lease is refused. The rule does not depend on the agent following instructions.
- **One verified landing lane.** Each change is rebased onto trunk, verified in a container with no network, and landed with a compare-and-swap. The verifier runs the existing tests and the new ones, and rejects tests that check nothing.
- **Conflicts go back to their author.** A real conflict is returned to the agent that wrote the change, naming the landing it collided with, before anything lands.
- **One event log.** Every decision is an event in one SQLite table. State is rebuilt from it on start, and a `kill -9` of the daemon recovers, mid-verification and mid-landing included.
- **MCP tools, an optional edit hook, and a console.** Ten MCP tools, a Claude Code hook for early feedback, and `fleet console`, a read-only live view with replay.

More: [how it works](docs/how-it-works.md), [security model](docs/security.md).

## Results

Measured against a plain rebase-and-retest merge queue on the same verifier: 21 tasks from real filed issues and published security advisories in pydantic-ai, agno and fastmcp, four agents, three runs per arm.

| | Plain queue | Torq Code |
|---|---|---|
| Hidden tests passed | 57 of 63 | 60 of 63 |
| Changes landed | 63 of 63 | 63 of 63 |
| Runs that broke trunk | 0 | 0 |

Time and cost came out about level: Torq Code took about 7% longer and cost about 3% less. None of these differences is one this many runs can establish, and the run is in-sample (the landing lane was tuned on these tasks). An earlier pre-registered pilot tested a stronger claim, that leases would make four agents cheaper than a GitHub-style workflow, and did not support it. All measured runs are headless `claude -p` sessions; Torq Code itself works the same for an interactive session.

Full tables, the earlier runs and the protocol: [benchmark](docs/benchmark/README.md), [pilot write-up](docs/benchmark/writeup.md).

## Try it

You need Go, Docker, git 2.45 or newer, jq and Python 3. The default verifier is for Python projects tested with pytest.

```console
$ make build && export PATH=$PWD/bin:$PATH
$ docker build -t fleet-verifier:dev verifier
$ docker build --target deps -t fleet-verifier-deps:dev verifier
$ fleet init --repo path/to/repo
$ export FLEET_DIR=$PWD/path/to/repo/.fleet
$ fleetd --dir $FLEET_DIR &
$ fleet workspace create alice
$ fleet agent setup alice        # prints the environment, the MCP entry and the hook entry for the session
$ fleet console                  # a read-only view of the fleet in the browser
```

- [Walkthrough](docs/walkthrough.md): two real agents on a copy of Rich, command for command, with the real output.
- [Using fleet](docs/usage.md): interactive sessions, the console, and handing trunk to your pull-request flow.

## What it does not do

- **Pushing to GitHub stays a human decision, by design.** Trunk is a bare repository that fleetd owns; you fetch from it and push when you choose, or hand it over with `fleet export`.
- **No harness.** It replaces the workflow layer between agents and git, nothing else. It does not plan, assign tasks or pick models.
- **Local first.** One machine, a unix socket, SQLite and Docker. No service to sign up for and no account.

## Docs

- [How it works](docs/how-it-works.md) and the [security model](docs/security.md)
- [Walkthrough](docs/walkthrough.md) and [using fleet](docs/usage.md)
- [Benchmark](docs/benchmark/README.md): the runs, the [protocol](docs/benchmark/protocol.md) and the [pilot write-up](docs/benchmark/writeup.md)
- Walkthroughs of the core code: [event log, leases, engine](docs/walkthroughs/m1-eventlog-lease-engine.md); [queue and lander](docs/walkthroughs/m2-queue-lander.md); [MCP, hook, workspaces](docs/walkthroughs/m3-m4-mcp-hook-workspace.md)
- [Proofs](docs/proof/): one transcript per milestone, each from a script under [`scripts/proof/`](scripts/proof/) that fails loudly
- [Demo recording](docs/demo/)

Core in Go, verifier checker and benchmark harness in Python. Apache-2.0.

## About this repository

The history was rewritten before publication. Internal working notes, the design, research and review documents, raw agent session logs, screenshots, and the website and design files were removed, and machine-specific paths were replaced; a few commits are empty for that reason, and some documents still mention files that are no longer here. Commit hashes quoted inside older proofs and documents refer to the history before that rewrite. The benchmark harness can check an account's usage before a run through `tools/claude-usage.sh`, which is not shipped.
