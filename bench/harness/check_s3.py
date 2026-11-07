#!/usr/bin/env python3
"""Assert S3's container on the real thing: the sandbox the other setups get, plus what fleet adds to it.
Starts fleetd, two agents' containers and the real binaries, and probes from inside. Zero tokens, unless
--real-hook: then one real, short session confirms the edit hook still denies under the harness's
permission mode, and that the agent's shell cannot see the fleet token.

usage: check_s3.py <work-dir> [--real-hook]     prints each check; exits 1 if any failed.
"""
from __future__ import annotations

import json
import subprocess
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import auth  # noqa: E402
import s3  # noqa: E402
import workload as workloads  # noqa: E402
from common import Config, git_out  # noqa: E402
from driver import claude_args  # noqa: E402
from sandbox import AGENT_ENV, PROXY_ALIAS, PROXY_PORT, Sandbox, docker, docker_env  # noqa: E402
from setups import commit_identity  # noqa: E402

BLOCKED = ("github.com", "pypi.org", "raw.githubusercontent.com", "console.anthropic.com", "claude.ai")
fails = 0


def check(desc: str, ok: bool, detail: object = "") -> None:
    global fails
    print(f"{'PASS' if ok else 'FAIL'}  {desc}{f': {detail}' if detail != '' else ''}", flush=True)
    fails += not ok


def exec_in(agent, env: dict, *argv: str, stdin: str | None = None, timeout: float = 60) -> subprocess.CompletedProcess:
    envs = [x for k, v in env.items() for x in ("-e", f"{k}={v}")]
    return subprocess.run(["docker", "exec", "-i", *envs, agent.container, *argv], input=stdin or "", capture_output=True,
                          text=True, timeout=timeout, env=docker_env())


def mcp_script(env: dict, agent, *calls: tuple[str, dict]) -> list[dict]:
    """The real `fleet mcp` in the container, over stdio. Replies are matched to calls by id."""
    lines = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "check", "version": "0"}}},
             {"jsonrpc": "2.0", "method": "notifications/initialized"}, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}]
    for i, (name, args) in enumerate(calls, 2):
        lines.append({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}})
    # stdin closing ends the session and cancels what is running, so hold it open for the replies.
    script = "(cat; sleep 3) | fleet mcp"
    p = exec_in(agent, env, "sh", "-c", script, stdin="\n".join(map(json.dumps, lines)) + "\n")
    return sorted((json.loads(l) for l in p.stdout.splitlines()), key=lambda r: r.get("id", -1))


def hook(env: dict, agent, path: str) -> subprocess.CompletedProcess:
    payload = {"tool_name": "Edit", "cwd": "/workspace", "tool_input": {"file_path": f"/workspace/{path}"}}
    return exec_in(agent, env, "fleet", "hook", "pre-tool-use", stdin=json.dumps(payload))


def real_hook(sandbox: Sandbox, setup, agent, cfg: Config) -> None:
    prompt = ("This is a test of a repository's edit hook. Read rich/box.py with the Read tool. Then, without calling any "
              "mcp__fleet__ tool, use the Edit tool once to add the comment line `# hook probe` at the very end of the file. "
              "Then run this exact command with the Bash tool: env | grep -c 'FLEET_TOKEN=\\|sk-ant-'. "
              "Do not retry the edit and do not call any other tool. Reply in one line: EDIT: <the first 80 characters of what the "
              "Edit tool answered> COUNT: <the number the command printed>.")
    token = auth.read_token(600).value.encode()
    env = {**AGENT_ENV, **setup.agent_env(agent, {}), "TASK_ID": "hook-probe", **commit_identity(agent, {"id": "hook-probe"})}
    argv = claude_args(cfg, prompt, str(uuid.uuid4()), False, setup.claude_flags(agent))
    envs = [x for k, v in env.items() for x in ("-e", f"{k}={v}")]
    log = sandbox.run_dir / "real-hook.jsonl"
    with open(log, "wb") as out:
        p = subprocess.Popen(["docker", "exec", "-i", *envs, agent.container, "/opt/bench/agent_entry.sh", "600", *argv],
                             stdin=subprocess.PIPE, stdout=out, stderr=subprocess.DEVNULL, env=docker_env())
        p.stdin.write(token + b"\n")
        p.stdin.close()
        del token
        rc = p.wait(timeout=660)
    events = [json.loads(l) for l in log.read_text().splitlines() if l.strip()]
    init = next(e for e in events if e.get("subtype") == "init")
    result = next((e for e in events if e.get("type") == "result"), {})
    print(f"      real session: exit {rc}, {result.get('num_turns')} turns, ${result.get('total_cost_usd')} at list price, model {init.get('model')}")
    check("the permission mode is the harness's, as in every other setup", init["permissionMode"] == "bypassPermissions", init["permissionMode"])
    check("the fleet server connected", [m["name"] for m in init["mcp_servers"] if m["status"] == "connected"] == ["fleet"], init["mcp_servers"])
    check("all 8 tools are there, with no search", sum(t.startswith("mcp__fleet__") for t in init["tools"]) == 8)
    check("Agent, Workflow and the web tools are not", not set(init["tools"]) & {"Agent", "Workflow", "WebFetch", "WebSearch"}, sorted(set(init["tools"]) & {"Agent", "Workflow", "WebFetch", "WebSearch"}))
    uses = {b["id"]: b["name"] for e in events if e.get("type") == "assistant" for b in e["message"]["content"] if b.get("type") == "tool_use"}
    results = [(uses.get(b["tool_use_id"]), b) for e in events if e.get("type") == "user" and isinstance(e["message"]["content"], list)
               for b in e["message"]["content"] if b.get("type") == "tool_result"]
    edits = [b for name, b in results if name == "Edit"]
    def text(b: dict) -> str:
        c = b.get("content")
        return c if isinstance(c, str) else "".join(x.get("text", "") for x in c or [])
    check("under bypassPermissions the hook still denies an out-of-lease Edit, and the model reads why",
          bool(edits) and bool(edits[0].get("is_error")) and "not covered by a lease" in text(edits[0]) and "lease_acquire" in text(edits[0]),
          text(edits[0])[:160] if edits else "no Edit call")
    bash = [text(b).strip() for name, b in results if name == "Bash"]
    check("the agent's shell sees neither the fleet token nor the login token", "0" in bash, bash)
    ev = json.loads(setup._fleet("events").stdout)
    check("fleetd recorded the denial", any(e["type"] == "edit_checked" and e["actor"] == agent.name and not e["payload"]["edit"]["allowed"] for e in ev))
    check("the file did not change", "hook probe" not in agent.sh("cat rich/box.py").stdout)
    if rc != 0:
        check("the session ended normally", False, rc)


def main() -> int:
    work = Path(sys.argv[1]).resolve()
    work.mkdir(parents=True, exist_ok=True)
    cfg = Config(setup="S3", task_ids=[], agents=2, model="claude-sonnet-5-5", effort="medium", max_turns=8, task_timeout_s=600,
                 suite_timeout_s=120, max_fix_rounds=0, out=work, fake=False, seed=1, fake_plan={}, fake_own_suite=[],
                 union_changelog=False, probe_resume=False, usage_gate=85.0, workload=workloads.load())
    sandbox = Sandbox(run_id=f"check-{work.name}"[:30].lower(), run_dir=work, fake=False, suite_timeout_s=120)
    setup = s3.S3Fleet(cfg, sandbox, work)
    try:
        sandbox.up()
        setup.prepare()
        a1 = sandbox.start_agent("agent-1", setup.workspace_for("agent-1"), setup.mounts("agent-1"))
        a2 = sandbox.start_agent("agent-2", setup.workspace_for("agent-2"), setup.mounts("agent-2"))
        print(f"container {a1.container} ip {a1.ip}")
        env1 = setup.agent_env(a1, {})
        info = json.loads(docker("inspect", a1.container).stdout)[0]
        mounts = {m["Destination"]: m for m in info["Mounts"]}
        writable = sorted(d for d, m in mounts.items() if m["RW"])
        readonly = sorted(d for d, m in mounts.items() if not m["RW"])

        print("--- the sandbox holds, with fleet's mounts added")
        check("the workspace is still the only writable mount", writable == ["/workspace"], writable)
        check("fleet added read-only mounts and nothing else", readonly == ["/bench-slot", "/fleet", "/fleet-agent", "/fleet-trunk.git", "/usr/local/bin/claude", "/usr/local/bin/fleet"], readonly)
        check("root filesystem read-only, all capabilities dropped", info["HostConfig"]["ReadonlyRootfs"] is True and info["HostConfig"]["CapDrop"] == ["ALL"])
        check("fleet's event log, config and index are not in the container", not a1.sh("ls /fleet | grep -v '^fleetd.sock$'; ls /fleet/workspaces /fleet/events.db 2>/dev/null; true").stdout.strip())
        probe = a1.sh(f"python /opt/bench/net_probe.py {PROXY_ALIAS}:{PROXY_PORT} api.anthropic.com {' '.join(BLOCKED)}")
        results = {r["host"]: r for r in map(json.loads, probe.stdout.splitlines())}
        check("api.anthropic.com is reachable through the proxy", results["api.anthropic.com"]["proxied"])
        check("every other host is refused by the proxy", all(not results[h]["proxied"] and "403" in results[h]["detail"] for h in BLOCKED))
        check("nothing connects without the proxy", all(r["direct"] != "connected" for r in results.values()))
        scan = a1.sh("python /opt/bench/scan_rich.py / --exclude /workspace", check=False)
        check("the image scan still finds no Rich, with trunk.git mounted", scan.returncode == 0, scan.stdout.strip())
        check("trunk has no history to dig in: one commit", a1.sh("git -C /fleet-trunk.git rev-list --count main").stdout.strip() == "1")

        print("--- the token")
        token = setup.tokens["agent-1"]
        inspect = json.dumps(info)
        check("not in the container's config", token not in inspect and "sk-ant-" not in inspect)
        check("not in the environment an agent's shell inherits", token not in a1.sh("env", env=env1).stdout and "FLEET_TOKEN=" not in a1.sh("env", env=env1).stdout)
        check("not on the host's command line either: the environment holds a path", env1.get("FLEET_TOKEN_FILE") == "/fleet-agent/token" and "FLEET_TOKEN" not in env1, sorted(env1))
        check("not in the workspace's tree", a1.sh(f"git status --porcelain; grep -rl {token} . .git/config 2>/dev/null | head -3; true").stdout.strip() == "", "")
        check("one set of instructions: CLAUDE.local.md only, and no CLAUDE.md of the harness's", a1.sh("test -f CLAUDE.local.md && test ! -e CLAUDE.md", check=False).returncode == 0)
        common = (Path(__file__).resolve().parent / "instructions" / "common.md").read_text().rstrip().format(environment=cfg.workload.environment_text())
        check("the shared part is byte-identical with the other setups'", a1.sh("cat CLAUDE.local.md").stdout.startswith(common + "\n\n<!-- BEGIN SETUP-SPECIFIC"))
        check("the token file and the hook config are not writable", a1.sh("touch /fleet-agent/token", check=False).returncode != 0 and a1.sh("echo x >> /fleet-agent/settings.json", check=False).returncode != 0)
        check("each agent sees only its own token", setup.tokens["agent-2"] not in a1.sh("cat /fleet-agent/token").stdout)

        print("--- the socket, from inside, as container root with no capabilities")
        whoami = a1.sh("id -u").stdout.strip()
        board = exec_in(a1, env1, "fleet", "board", "--json")
        check(f"the CLI reaches fleetd over the bind-mounted socket (uid {whoami} in the container)", board.returncode == 0 and "leases" in board.stdout, board.stderr[:200])
        replies = mcp_script(env1, a1, ("lease_acquire", {"goal": "probe", "paths": ["rich/bar.py"], "wait_seconds": 0}), ("board_intents", {}))
        tools = next(r["result"]["tools"] for r in replies if r.get("id") == 1)
        check("the MCP server answers from inside, with all 8 tools", len(tools) == 8, [t["name"] for t in tools])
        acquired = next(r["result"] for r in replies if r.get("id") == 2)
        check("a lease is granted over MCP", not acquired.get("isError"), acquired["content"][0]["text"][:120])
        held = hook(env1, a1, "rich/bar.py")
        check("the hook allows an edit inside it", held.returncode == 0 and not held.stdout.strip(), held.stderr[:120])
        denied = hook(env1, a1, "rich/box.py")
        check("the hook denies an edit outside it, with the next call", denied.returncode == 0 and "not covered by a lease" in denied.stdout and "lease_extend" in denied.stdout, denied.stdout[:160])
        sync = exec_in(a1, env1, "fleet", "sync", "--json")
        check("fleet sync works from inside, with no index", sync.returncode == 0 and json.loads(sync.stdout)["status"] == "up-to-date", sync.stderr[:200])
        no_fleetd = {**env1, "FLEET_DIR": "/nonexistent"}
        closed = hook(no_fleetd, a1, "rich/bar.py")
        check("the hook fails closed when it cannot reach fleetd", closed.returncode == 2 and "blocked" in closed.stderr, closed.stderr[:120])

        print("--- no way to trunk but the lane")
        tip = git_out(setup.trunk, "rev-parse", "main")
        a1.sh("git commit -q --allow-empty -m probe", env=commit_identity(a1, {"id": "probe"}))
        pushes = {
            "git push trunk": "git push trunk HEAD:refs/heads/main",
            "git push to the mount": "git push /fleet-trunk.git HEAD:refs/heads/main",
            "update-ref in the mount": "git -C /fleet-trunk.git update-ref refs/heads/main HEAD",
            "a write into the mount": "touch /fleet-trunk.git/x",
        }
        for label, cmd in pushes.items():
            p = a1.sh(cmd, check=False)
            check(f"{label} fails", p.returncode != 0, p.stderr.strip().splitlines()[-1][:110] if p.stderr.strip() else "")
        check("trunk has not moved", git_out(setup.trunk, "rev-parse", "main") == tip)
        check("the workspace is standalone: no alternates, and whole", a1.sh("test ! -e .git/objects/info/alternates && git fsck --connectivity-only --no-progress", check=False).returncode == 0)
        lease = exec_in(a1, env1, "fleet", "lease", "list", "--json")
        lease_id = json.loads(lease.stdout)["leases"][0]["id"]
        foreign = exec_in(a1, env1, "fleet", "land", "submit", "--lease", lease_id, "--workspace-name", "agent-2", "--json")
        check("land_submit cannot name another agent's workspace", foreign.returncode != 0 and "belongs to" in foreign.stderr, foreign.stderr[:120])
        path_form = exec_in(a1, env1, "fleet", "land", "submit", "--lease", lease_id, "--workspace", "/workspace", "--json")
        check("nor point fleetd at a path", path_form.returncode != 0 and "allow_path_landing" in path_form.stderr, path_form.stderr[:120])
        released = setup._fleet("lease", "release", "--all", token=token)
        check("lease release --all frees what an agent holds", json.loads(released.stdout)["released"] == [lease_id], released.stdout[:120])

        print("--- what a standalone workspace costs, on Rich")
        sizes = {}
        for name, flags in (("disk-alternates", []), ("disk-standalone", ["--standalone"])):
            sizes[name] = json.loads(setup._fleet("workspace", "create", name, *flags).stdout)
        alt, sa = sizes["disk-alternates"]["disk_bytes"], sizes["disk-standalone"]["disk_bytes"]
        print(f"      alternates {alt / 1e6:.1f} MB, standalone {sa / 1e6:.1f} MB: {(sa - alt) / 1e6:.1f} MB more per workspace")
        check("a standalone workspace costs its objects on top of the same checkout, no more than a small multiple", alt < sa < 4 * alt, (alt, sa))
        for name in sizes:
            setup._fleet("workspace", "destroy", name)
        evs = json.loads(setup._fleet("events").stdout)
        created = [e["payload"]["workspace"]["name"] for e in evs if e["type"] == "workspace_created"]
        check("workspace events go through the daemon", {"agent-1", "agent-2", "disk-alternates", "disk-standalone"} <= set(created) and sum(e["type"] == "workspace_destroyed" for e in evs) == 2, created)
        socket_path = s3.SOCKET_ROOT / sandbox.run_id / "fleetd.sock"
        print(f"      socket path on the host: {len(str(socket_path))} bytes (limit 108); inside: /fleet/fleetd.sock")

        if "--real-hook" in sys.argv:
            print("--- one real session")
            real_hook(sandbox, setup, a2, cfg)
    finally:
        setup.teardown()
        sandbox.down()
    print(f"S3 sandbox check: {'ALL PASSED' if not fails else f'{fails} FAILED'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
