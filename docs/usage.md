# Using fleet

Setting up a session, watching the fleet, and handing trunk to your pull-request flow. The [walkthrough](walkthrough.md) shows a whole run with its real output.

## Setting up an interactive session

The same setup serves a terminal session, an IDE or another harness; nothing here is specific to `claude -p`.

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

## See your fleet: `fleet console`

    fleet console            # prints http://127.0.0.1:7474/?key=...
    fleet console --open     # and open the browser

A live, read-only console for one fleet, served from the fleet binary itself: no install, nothing fetched from the network. It shows each agent's goal and files, who else is in the same files, the landing lane with every verdict and the reason for any rejection, the event log as a filterable timeline, and what waits for you, with the exact command to run. It never runs a command for you.

It listens on 127.0.0.1 only, refuses requests from other sites, and needs the key in the URL it prints at start (the browser keeps it as a cookie), so another user on the same machine cannot read your fleet through it. On a remote box, forward the port: `ssh -L 7474:127.0.0.1:7474 host`. Everything an agent wrote is shown as text, never as markup.

    fleet console --replay path/to/run    # serve a recorded fleet from its event log

Replay rebuilds the fleet from its event log with fleetd's own code, and a slider moves it to any moment in the run ([proof](proof/console/README.md)).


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
- Importing is manual: when `main` moves, fetch it and rebase as you would any branch. [Proof](proof/export/transcript.txt) (`scripts/proof/export.sh`).
