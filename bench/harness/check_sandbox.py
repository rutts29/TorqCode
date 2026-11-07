#!/usr/bin/env python3
"""Assert the agent sandbox on the real thing: start the network, the proxy and one agent container
exactly as a run does (with the real Claude Code binary, no token) and probe from inside.

usage: check_sandbox.py <work-dir>     prints each check; exits 1 on the first failure.
"""
from __future__ import annotations

import json
import socket
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import git  # noqa: E402
import workload as workloads
from sandbox import AGENT_ENV, CLAUDE_VERSION, PROXY_ALIAS, PROXY_PORT, Sandbox, docker  # noqa: E402

BLOCKED = ("github.com", "pypi.org", "raw.githubusercontent.com", "console.anthropic.com", "claude.ai")
fails = 0


def check(desc: str, ok: bool, detail: object = "") -> None:
    global fails
    print(f"{'PASS' if ok else 'FAIL'}  {desc}{f': {detail}' if detail != '' else ''}", flush=True)
    fails += not ok


def main() -> int:
    work = Path(sys.argv[1]).resolve()
    work.mkdir(parents=True, exist_ok=True)
    workspace = work / "ws"
    workspace.mkdir(exist_ok=True)
    git(workspace, "init", "-q")
    # An optional second argument names a workload directory: the check then runs the
    # repo image with that workload's venv mounted read-only at /opt/venv.
    wl = workloads.load(sys.argv[2]) if len(sys.argv) > 2 else workloads.load()
    sandbox = Sandbox(run_id=f"check-{work.name}"[:30], run_dir=work, fake=False, suite_timeout_s=120, workload=wl)
    repo = wl.kind != "rich"
    try:
        sandbox.up()
        agent = sandbox.start_agent("agent-1", workspace, [])
        print(f"container {agent.container} ip {agent.ip}")
        info = json.loads(docker("inspect", agent.container).stdout)[0]
        net = json.loads(docker("network", "inspect", sandbox.network).stdout)[0]

        check("the agents' network is internal", net["Internal"] is True)
        mounts = {m["Destination"]: m for m in info["Mounts"]}
        writable = sorted(d for d, m in mounts.items() if m["RW"])
        readonly = sorted(d for d, m in mounts.items() if not m["RW"])
        check("the workspace is the only writable mount", writable == ["/workspace"], writable)
        expected_ro = ["/bench-slot", "/opt/venv", "/usr/local/bin/claude"] if repo else ["/bench-slot", "/usr/local/bin/claude"]
        check("read-only mounts are only the test slot, the pinned binary" + (" and the workload's venv" if repo else ""),
              readonly == expected_ro, readonly)
        if repo:
            check("the venv cannot be written", agent.sh("touch /opt/venv/x 2>/dev/null", check=False).returncode != 0)
            # The target package itself is an editable install that lives in the workspace, so
            # a dependency every workload has is what proves the venv is the one in use.
            where = agent.sh("/opt/venv/bin/python -c 'import pytest; print(pytest.__file__)'", check=False).stdout.strip()
            check("the venv's dependencies import from the read-only mount", where.startswith("/opt/venv/"), where)
        check("root filesystem is read-only", info["HostConfig"]["ReadonlyRootfs"] is True)
        check("all capabilities dropped", info["HostConfig"]["CapDrop"] == ["ALL"], info["HostConfig"]["CapDrop"])
        leaked = [e.split("=")[0] for e in info["Config"]["Env"] if e.startswith(("ANTHROPIC", "CLAUDE"))]
        check("no Claude or Anthropic variable in the container's own environment", not leaked, leaked)
        absent = agent.sh(
            'for p in /var/run/docker.sock /run/docker.sock /run/user/1000/docker.sock /home/dev '
            '/root/.claude /root/.claude.json /root/.cache; do [ ! -e "$p" ] || echo "$p"; done'
        ).stdout.split()
        check("no docker socket, host home, or Claude state in the container", not absent, absent)
        check("cannot write outside the workspace", agent.sh("touch /usr/x 2>/dev/null", check=False).returncode != 0)
        version = agent.sh("claude --version", env={"DISABLE_AUTOUPDATER": "1"}).stdout.strip()
        check(f"Claude Code is the pinned {CLAUDE_VERSION}", version.startswith(CLAUDE_VERSION), version)
        scan = agent.sh(wl.scan_command("/workspace", "/fake-tasks"), check=False)
        check(f"no copy of {wl.leak_target} is readable outside the workspace", scan.returncode == 0, scan.stdout.strip())
        pip = agent.sh("python -m pip --version 2>&1; which pip uv curl wget 2>&1 || true", check=False).stdout
        found = [t for t in pip.split("\n", 1)[1].split() if "/" in t]
        if repo:  # uv is on PATH by design, offline and never syncing; nothing else may be
            install = agent.sh("uv pip install --python /opt/venv/bin/python requests 2>&1 | tail -2", check=False)
            check("no pip and no HTTP client; uv is the only installer and cannot install anything",
                  "No module named pip" in pip and all(t.endswith("/uv") for t in found) and "Installed" not in install.stdout,
                  (found, install.stdout.strip()[-160:]))
        else:
            check("no package installer or HTTP client", "No module named pip" in pip and not found, found)

        host_ip = socket.gethostbyname("api.anthropic.com")
        probe = agent.sh(f"python /opt/bench/net_probe.py {PROXY_ALIAS}:{PROXY_PORT} api.anthropic.com {' '.join(BLOCKED)}")
        results = {r["host"]: r for r in map(json.loads, probe.stdout.splitlines())}
        for r in results.values():
            print(f"      {r['host']}: direct={r['direct']} proxied={r['proxied']} ({r['detail']})")
        check("api.anthropic.com is reachable through the proxy, with TLS", results["api.anthropic.com"]["proxied"])
        for host in BLOCKED:
            check(f"{host} is refused by the proxy", not results[host]["proxied"] and "403" in results[host]["detail"])
        check("no host resolves or connects without the proxy", all(r["direct"] != "connected" for r in results.values()))
        direct_ip = agent.sh(
            "python -c \"import socket,sys\n"
            "for ip in sys.argv[1:]:\n"
            "    try:\n"
            "        socket.create_connection((ip,443),timeout=4).close(); print(ip,'connected')\n"
            "    except OSError as e: print(ip,e)\n"
            f"\" {host_ip} 1.1.1.1 8.8.8.8").stdout.strip().splitlines()
        print("      direct by IP: " + "; ".join(direct_ip))
        check("no direct connection by IP address", not any("connected" in l for l in direct_ip))
        scratch = "from urllib.request import urlopen\ntry:\n    urlopen('https://pypi.org/simple/', timeout=8)\n    print('fetched')\nexcept Exception as e:\n    print('refused', e)\n"
        fetched = subprocess.run(
            ["docker", "exec", "-i", *[x for k, v in AGENT_ENV.items() for x in ("-e", f"{k}={v}")], agent.container, "python", "-"],
            input=scratch, text=True, capture_output=True, timeout=60, env=__import__("sandbox").docker_env())
        check("an ordinary HTTPS client with the run's environment cannot fetch pypi.org", "refused" in fetched.stdout, fetched.stdout.strip())

        egress = sandbox.egress()
        check("the proxy logged every blocked host, attributed to the agent",
              {b["host"] for b in egress["blocked"]} == set(BLOCKED) | {"pypi.org"} and egress["blocked_by_agent"].get("agent-1", 0) >= len(BLOCKED),
              egress["blocked_by_agent"])
        print(json.dumps({"allowed": egress["allowed_tunnels_by_host"], "blocked": sorted({b['target'] for b in egress['blocked']})}))
    finally:
        sandbox.down()
    print(f"sandbox check: {'ALL PASSED' if not fails else f'{fails} FAILED'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
