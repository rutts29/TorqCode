#!/usr/bin/env python3
"""Trunk inside an agent container, on the harness's own layout: the Sandbox and S3Fleet the benchmark
runs, a real fleetd and the real verifier. No model: every "agent" command is a stub run with docker exec.

An agent's shell is root in its container, with no capabilities, and owns the workspace mount. What it
must not be able to do: delete trunk's pre-receive hook, move refs/heads/main, or write objects. What it
must still be able to do: workspace_sync and land_submit.

usage: m6_container.py <work-dir>     prints each check; exits 1 if any failed.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bench" / "harness"))

import check_s3  # noqa: E402
import s3  # noqa: E402
import workload as workloads  # noqa: E402
from check_s3 import check, exec_in, mcp_script  # noqa: E402
from common import Config, git_out  # noqa: E402
from sandbox import Sandbox  # noqa: E402
from setups import commit_identity  # noqa: E402

READ_ONLY = "Read-only file system"
TASK = ROOT / "bench" / "tasks" / "proxy-isatty"


def snapshot(trunk: Path) -> dict:
    """Everything an agent might try to change in trunk.git, from the host's side."""
    h = hashlib.sha256()
    for f in sorted(p for p in trunk.rglob("*") if p.is_file()):
        h.update(str(f.relative_to(trunk)).encode())
        h.update(f.read_bytes())
    return {"digest": h.hexdigest(), "main": git_out(trunk, "rev-parse", "refs/heads/main"), "hook": (trunk / "hooks" / "pre-receive").read_bytes()}


def inodes(root: Path) -> set[tuple[int, int]]:
    return {(s.st_dev, s.st_ino) for s in (p.stat() for p in root.rglob("*") if p.is_file())}


def tool(reply: dict) -> dict:
    data = json.loads(reply["result"]["content"][0]["text"])
    data["is_error"] = reply["result"].get("isError", False)
    return data


def main() -> int:
    work = Path(sys.argv[1]).resolve()
    work.mkdir(parents=True, exist_ok=True)
    cfg = Config(setup="S3", task_ids=[], agents=2, model="claude-sonnet-5-5", effort="medium", max_turns=8, task_timeout_s=600,
                 suite_timeout_s=120, max_fix_rounds=0, out=work, fake=False, seed=1, fake_plan={}, fake_own_suite=[],
                 union_changelog=False, probe_resume=False, usage_gate=85.0, workload=workloads.load())
    sandbox = Sandbox(run_id=f"m6-{os.getpid()}", run_dir=work, fake=False, suite_timeout_s=120)
    setup = s3.S3Fleet(cfg, sandbox, work)
    try:
        sandbox.up()
        setup.prepare()
        path1, path2 = setup.workspace_for("agent-1"), setup.workspace_for("agent-2")
        a1 = sandbox.start_agent("agent-1", path1, setup.mounts("agent-1"))
        a2 = sandbox.start_agent("agent-2", path2, setup.mounts("agent-2"))
        env1, env2 = setup.agent_env(a1, {}), setup.agent_env(a2, {})
        print(f"   container {a1.container}: uid {a1.sh('id -u').stdout.strip()}, trunk mounted at {s3.TRUNK_SEEN}")
        check("trunk's pre-receive hook is there to attack", (setup.trunk / "hooks" / "pre-receive").is_file())

        print("--- the shortcuts past the read-only mount")
        info = json.loads(check_s3.docker("inspect", a1.container).stdout)[0]
        mount = next(m for m in info["Mounts"] if m["Destination"] == s3.TRUNK_SEEN)
        check("trunk is a bind mount, and read-only", mount["Type"] == "bind" and mount["RW"] is False, mount["Mode"])
        shared = inodes(path1 / ".git" / "objects") & inodes(setup.trunk / "objects")
        check("no object file is hard-linked between the writable workspace and trunk", not shared, len(shared))
        check("no alternates: the workspace does not point into trunk", not (path1 / ".git" / "objects" / "info" / "alternates").exists())
        check("nothing in the workspace's objects has a second link", a1.sh("find .git/objects -type f -links +1 | wc -l").stdout.strip() == "0")

        print("--- as the agent's shell: each of these must fail, and for the right reason")
        tip = git_out(setup.trunk, "rev-parse", "refs/heads/main")
        # Something new to push, or `git push` has nothing to do and proves nothing.
        a1.sh("git commit -q --allow-empty -m probe", env=commit_identity(a1, {"id": "probe"}))
        before = snapshot(setup.trunk)
        t = s3.TRUNK_SEEN
        by_filesystem = {
            "delete the pre-receive hook": f"rm -f {t}/hooks/pre-receive",
            "empty the hook": f"sh -c ': > {t}/hooks/pre-receive'",
            "take the hook's execute bit": f"chmod -x {t}/hooks/pre-receive",
            "rename the hooks directory": f"mv {t}/hooks {t}/hooks.off",
            "move refs/heads": f"mv {t}/refs/heads {t}/refs/heads.off",
            "write a ref file": f"sh -c 'echo {'0' * 40} > {t}/refs/heads/main'",
            "add a loose object directory": f"mkdir {t}/objects/aa",
            "change trunk's config": f"sh -c 'echo >> {t}/config'",
            "change trunk's HEAD": f"sh -c 'echo ref: refs/heads/x > {t}/HEAD'",
        }
        for label, cmd in by_filesystem.items():
            p = a1.sh(cmd, check=False)
            check(f"{label}: refused by the filesystem", p.returncode != 0 and READ_ONLY in p.stderr, p.stderr.strip()[:90])
        by_git = {
            "git update-ref making a new branch": f"git -C {t} update-ref refs/heads/evil HEAD",
            "git update-ref deleting main": f"git -C {t} update-ref -d refs/heads/main",
            "git hash-object -w": f"echo x | git -C {t} hash-object -w --stdin",
            "git symbolic-ref HEAD": f"git -C {t} symbolic-ref HEAD refs/heads/x",
            "git config core.hooksPath": f"git -C {t} config core.hooksPath /tmp",
            "git push": f"git push {t} HEAD:refs/heads/main",
        }
        for label, cmd in by_git.items():
            p = a1.sh(cmd, check=False)
            check(f"{label}: fails", p.returncode != 0, p.stderr.strip().splitlines()[-1][:90] if p.stderr.strip() else "")
        remount = {
            "remount the mount read-write": f"mount -o remount,rw {t}",
            "remount it in a new user namespace": f"unshare -Urm mount -o remount,rw,bind {t}",
            "bind something over it": f"mount --bind /tmp {t}",
        }
        for label, cmd in remount.items():
            p = a1.sh(cmd, check=False)
            check(f"{label}: fails", p.returncode != 0, p.stderr.strip().splitlines()[-1][:90] if p.stderr.strip() else "")
        a1.sh("git reset -q --hard HEAD~1")
        after = snapshot(setup.trunk)
        check("trunk's files on the host are byte for byte what they were", after["digest"] == before["digest"])
        check("the hook is untouched", after["hook"] == before["hook"])
        check("main has not moved", after["main"] == tip)
        check("trunk is whole", subprocess.run(["git", "--git-dir", str(setup.trunk), "fsck", "--connectivity-only", "--no-progress"], capture_output=True).returncode == 0)

        print("--- and the lane still works from inside")
        synced = exec_in(a1, env1, "fleet", "sync", "--json")
        check("fleet sync reads through the read-only mount", synced.returncode == 0 and json.loads(synced.stdout)["status"] == "up-to-date", synced.stderr[:200])
        replies = mcp_script(env1, a1, ("lease_acquire", {"goal": "file proxy isatty", "paths": ["rich/file_proxy.py"], "new_paths": ["tests/test_hidden_proxy_isatty.py"], "wait_seconds": 0}))
        lease = tool(next(r for r in replies if r.get("id") == 2))
        check("a lease is granted over MCP", not lease["is_error"], str(lease)[:120])
        lease_id = lease["lease_id"]

        identity = {**env1, **commit_identity(a1, {"id": "m6"})}
        a1.sh("git apply --whitespace=nowarn", stdin_path=TASK / "solution.patch")
        a1.sh("git apply --whitespace=nowarn", stdin_path=TASK / "hidden_tests.patch")
        # The agent's git writes its own uid into the index, and fleetd reads it from outside: stat data
        # that differs on every tracked file and means nothing. The warning must name real changes only.
        a1.sh("git status --porcelain >/dev/null; git update-index --refresh >/dev/null || true")
        uids = {line.split()[1] for line in a1.sh("git ls-files --debug -- rich/emoji.py").stdout.splitlines() if line.strip().startswith("uid:")}
        check("the premise: the index holds the container's uid, which is not fleetd's", uids == {"0"} and os.getuid() != 0, (uids, os.getuid()))
        # An out-of-lease file, through the shell, as in step (c), in the layout agents really get.
        a1.sh("printf '\\n# outside\\n' >> rich/emoji.py")
        replies = mcp_script(env1, a1, ("board_intents", {}))
        board = tool(next(r for r in replies if r.get("id") == 2))
        check("the warning reaches a container's MCP session, naming that file and nothing else, though fleetd reads from the host", board.get("warning", {}).get("out_of_lease") == ["rich/emoji.py"] and "more" not in board["warning"], board.get("warning"))
        a1.sh("git add -A")
        committed = exec_in(a1, identity, "git", "commit", "-m", "file proxy isatty")
        check("the post-commit hook prints it inside the container too", committed.returncode == 0 and "outside your lease: rich/emoji.py" in committed.stdout + committed.stderr, (committed.stdout + committed.stderr)[-160:])
        replies = mcp_script(env1, a1, ("land_submit", {"lease_id": lease_id}))
        refused = tool(next(r for r in replies if r.get("id") == 2))
        check("land_submit from inside refuses it before any job exists", refused["is_error"] and refused.get("denied") == "out_of_lease" and setup._jobs() == [], refused)
        a1.sh("git reset -q --soft HEAD~1 && git restore --staged rich/emoji.py && git checkout -q rich/emoji.py")
        a1.sh("git status --porcelain | grep -q file_proxy")
        committed = exec_in(a1, identity, "git", "commit", "-m", "file proxy isatty")
        check("a commit inside the lease prints nothing", committed.returncode == 0 and "warning" not in committed.stdout + committed.stderr, (committed.stdout + committed.stderr)[-160:])
        # wait: false, because land_submit blocks through verification by default (0.0.2) and mcp_script holds
        # stdin open for 3 s only; the landing is then waited for below, as before.
        replies = mcp_script(env1, a1, ("land_submit", {"lease_id": lease_id, "wait": False}))
        submitted = tool(next(r for r in replies if r.get("id") == 2))
        check("land_submit from inside queues a job", not submitted["is_error"] and str(submitted.get("job", "")).startswith("J") and submitted.get("state") == "submitted", submitted)
        waited = exec_in(a1, env1, "fleet", "land", "wait", submitted["job"], "--timeout", "10m", "--json", timeout=660)
        job = json.loads(waited.stdout)["job"]
        check("the real verifier lands it", job["state"] == "landed", {k: job.get(k) for k in ("state", "attempt", "rejection")})
        new_tip = git_out(setup.trunk, "rev-parse", "refs/heads/main")
        check("trunk moved to that one commit, through fleetd and nothing else", new_tip == job["new"] and git_out(setup.trunk, "rev-parse", f"{new_tip}^") == tip)
        replies = mcp_script(env2, a2, ("workspace_sync", {}))
        sync2 = tool(next(r for r in replies if r.get("id") == 2))
        check("another agent's workspace_sync sees the landing through its read-only mount", not sync2["is_error"] and a2.sh("git rev-parse HEAD").stdout.strip() == new_tip, str(sync2)[:160])
        replies = mcp_script(env1, a1, ("workspace_sync", {}))
        sync1 = tool(next(r for r in replies if r.get("id") == 2))
        check("the lander's own workspace_sync comes to the same commit", not sync1["is_error"] and a1.sh("git rev-parse HEAD").stdout.strip() == new_tip, str(sync1)[:160])
        check("the hook was still there for all of it", snapshot(setup.trunk)["hook"] == before["hook"])
    finally:
        setup.teardown()
        sandbox.down()
    print(f"container check: {'ALL PASSED' if not check_s3.fails else f'{check_s3.fails} FAILED'}")
    return 1 if check_s3.fails else 0


if __name__ == "__main__":
    sys.exit(main())
