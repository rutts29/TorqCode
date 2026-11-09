#!/usr/bin/env python3
"""Accept or reject a benchmark repo: the verifier gate from docs/benchmark/plan.md.

  gate.py sync   <repo>            export the pin, install its lock into a venv and a per-repo wheel cache
  gate.py run    <repo> [--serial N] [--parallel N]   full-suite runs, no network, one at a time
  gate.py report <repo>            wall time, CPU, peak memory, quarantine list; exit 1 if the gate fails
  gate.py exec   <repo> --ws DIR -- CMD...   run a command in the verifier environment on a tree

Runs happen in fleet-bench-base:dev with --network none (loopback stays up). Each run gets a fresh copy
of the pin. Nothing from the host environment reaches the container except what the env below lists.
Data lives in $FLEET_BENCH_DIR (default the attached volume). Results go to <dir>/<slug>/gate/ and
report writes bench/workloads/<slug>/gate.json and quarantine.txt.
"""
from __future__ import annotations

import argparse
import atexit
import json
import os
import pathlib
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import time
import uuid
import xml.etree.ElementTree as ET

HERE = pathlib.Path(__file__).resolve().parent
WORKLOADS = HERE.parent
DATA = pathlib.Path(os.environ.get("FLEET_BENCH_DIR", "/mnt/bench/fleet-bench"))
IMAGE = "fleet-bench-base:dev"
ENV = {"TZ": "UTC", "LANG": "C.UTF-8", "PYTHONHASHSEED": "0", "HOME": "/tmp/home", "TERM": "dumb",
       "UV_OFFLINE": "1", "UV_NO_SYNC": "1"}
GATE_WALL_S = 5 * 60 * 1.1  # "at most about 5 minutes"
RUN_TIMEOUT_S = 40 * 60
# pytest can finish its report and then never exit: a non-daemon worker thread blocks interpreter
# shutdown. Once the report file exists, the run gets this long to exit, and then it is ended.
GRACE_S = 60
EXIT_TIMEOUT = 124
EXIT_STALLED = 125

# The container enforces its own limits, from PID 1, so they hold even if whatever started it is
# killed outright. Ending PID 1 ends the container and everything in it.
GUARD = r"""
mkdir -p /tmp/home
bash -c "$FLEET_GUARD_CMD" &
pid=$!
start=$SECONDS
seen=
while kill -0 "$pid" 2>/dev/null; do
  if (( SECONDS - start >= FLEET_GUARD_TIMEOUT )); then
    echo "gate: hard timeout after ${FLEET_GUARD_TIMEOUT}s" >&2
    exit 124
  fi
  if [[ -n $FLEET_GUARD_REPORT && -e $FLEET_GUARD_REPORT ]]; then
    seen=${seen:-$SECONDS}
    if (( SECONDS - seen >= FLEET_GUARD_GRACE )); then
      echo "gate: report written but the process did not exit within ${FLEET_GUARD_GRACE}s" >&2
      touch "$FLEET_GUARD_REPORT.stalled"
      exit 125
    fi
  fi
  sleep 1
done
wait "$pid"
"""

_active: set[str] = set()


def remove_active_containers() -> None:
    """Remove the containers this process started and has not seen finish."""
    for name in list(_active):
        subprocess.run(["docker", "rm", "-f", name], env=docker_env(), capture_output=True)
        _active.discard(name)


def install_cleanup() -> None:
    """Containers go away when this process exits, including on SIGTERM. SIGKILL cannot be caught:
    then the container's own deadline ends it."""
    atexit.register(remove_active_containers)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))


def docker_env() -> dict:
    return {**os.environ, "DOCKER_CONTEXT": os.environ.get("DOCKER_CONTEXT", "rootless")}


def load(slug: str) -> dict:
    return json.loads((WORKLOADS / slug / "repo.json").read_text())


def export_pin(cfg: dict, dest: pathlib.Path) -> None:
    """The pin's tree with no history, as one commit: the way agents get it. Tests may call git."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    clone = DATA / "clones" / cfg["clone"]
    git = subprocess.Popen(["git", "-C", str(clone), "archive", cfg["pin"]], stdout=subprocess.PIPE)
    with tarfile.open(fileobj=git.stdout, mode="r|") as tar:
        tar.extractall(dest, filter="data")
    if git.wait() != 0:
        sys.exit(f"git archive failed for {cfg['pin']}")
    identity = ["-c", "user.name=fleet-bench", "-c", "user.email=bench@fleet.invalid", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=dest, check=True)
    subprocess.run(["git", "add", "-A", "-f"], cwd=dest, check=True)
    subprocess.run(["git", *identity, "commit", "-q", "--no-verify", "-m", "Initial commit"], cwd=dest, check=True)


def refuse_symlinks(root: pathlib.Path) -> None:
    """sync rewrites the venv, the wheel cache and the exported checkout in place. The held-out sets share their
    parent set's venv by symlink, so a sync through that link would rewrite the measured set's environment.
    Nothing is touched before this has looked at every directory sync would write."""
    linked = [f"{p} -> {os.readlink(p)}" for p in (root, root / "venv", root / "uv-cache", root / "base") if p.is_symlink()]
    if linked:
        sys.exit("gate: refusing to sync, a directory it would rewrite is a symlink (the set shares its environment with another):\n  "
                 + "\n  ".join(linked) + "\nsync the set that owns the directory, not the one that links to it")


def sync(cfg: dict) -> None:
    root = DATA / cfg["slug"]
    base = root / "base"
    refuse_symlinks(root)
    export_pin(cfg, base)
    for sub in ("venv", "uv-cache"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    subprocess.run(
        ["docker", "run", "--rm", "-v", f"{base}:/workspace", "-v", f"{root}/venv:/opt/venv",
         "-v", f"{root}/uv-cache:/opt/uv-cache", "-w", f"/workspace/{cfg['workdir']}", "-e", "HOME=/tmp/home",
         # The venv is mounted read-only afterwards, so bytecode has to exist now. Without it every
         # process compiles its imports from source, and subprocess tests hit their timeouts.
         "-e", "UV_COMPILE_BYTECODE=1",
         IMAGE, "sh", "-c", cfg["sync"]],
        check=True, env=docker_env(),
    )
    print(f"sync: {time.time() - t0:.0f}s, venv {du(root / 'venv')}, cache {du(root / 'uv-cache')}")


def du(path: pathlib.Path) -> str:
    return subprocess.run(["du", "-sh", str(path)], capture_output=True, text=True).stdout.split()[0]


def exec_in(
    cfg: dict,
    ws: pathlib.Path,
    shell_cmd: str,
    out: pathlib.Path | None = None,
    timeout: int = RUN_TIMEOUT_S,
    report: str | None = None,
    grace: int = GRACE_S,
) -> subprocess.CompletedProcess:
    """A shell command on the tree at `ws`, in the verifier's environment: no network, the repo's venv.

    Exits EXIT_TIMEOUT after `timeout` seconds. If `report` is a path in the container, exits
    EXIT_STALLED when that file has existed for `grace` seconds and the command is still running.
    """
    root = DATA / cfg["slug"]
    name = f"fleet-gate-{cfg['slug'].replace('_', '-')}-{uuid.uuid4().hex[:10]}"
    guard = {"FLEET_GUARD_CMD": shell_cmd, "FLEET_GUARD_TIMEOUT": str(timeout),
             "FLEET_GUARD_REPORT": report or "", "FLEET_GUARD_GRACE": str(grace)}
    envs = [x for k, v in {**ENV, **cfg.get("env", {}), **guard}.items() for x in ("-e", f"{k}={v}")]
    mounts = ["-v", f"{ws}:/workspace", "-v", f"{root}/venv:/opt/venv:ro", "-v", f"{root}/uv-cache:/opt/uv-cache"]
    if out is not None:
        mounts += ["-v", f"{out}:/out"]
    command = ["docker", "run", "--rm", "--oom-score-adj=500", "--name", name, "--network", "none", "--tmpfs", "/tmp:rw,exec", *envs, *mounts,
               "-w", f"/workspace/{cfg['workdir']}", IMAGE, "bash", "-c", GUARD]
    _active.add(name)
    try:
        # The host's limit is only a backstop: the container should already have ended itself.
        return subprocess.run(command, env=docker_env(), timeout=timeout + 60, capture_output=True, text=True)
    except subprocess.TimeoutExpired as exc:
        return subprocess.CompletedProcess(command, EXIT_TIMEOUT, exc.stdout or "", exc.stderr or "")
    finally:
        subprocess.run(["docker", "rm", "-f", name], env=docker_env(), capture_output=True)
        _active.discard(name)


def one_run(cfg: dict, label: str, args: str) -> dict:
    root = DATA / cfg["slug"]
    out = root / "gate"
    out.mkdir(parents=True, exist_ok=True)
    ws = root / "run-ws"
    export_pin(cfg, ws)
    # The venv's editable installs point at /workspace, which is the fresh copy.
    cmd = f"{cfg['verifier']} {args} -q -o junit_family=xunit1 --junitxml=/out/{label}.xml -p no:cacheprovider"
    script = (
        f"{cmd} >/out/{label}.log 2>&1; rc=$?; "
        f"cat /sys/fs/cgroup/memory.peak >/out/{label}.peak 2>/dev/null; "
        f"cat /sys/fs/cgroup/cpu.stat >/out/{label}.cpu 2>/dev/null; exit $rc"
    )
    (out / f"{label}.xml").unlink(missing_ok=True)
    load_start = os.getloadavg()[0]
    t0 = time.time()
    rc = exec_in(cfg, ws, script, out=out, report=f"/out/{label}.xml").returncode
    wall = time.time() - t0
    rec = {"label": label, "rc": rc, "stalled_after_report": rc == EXIT_STALLED, "wall_s": round(wall, 1), "load_start": round(load_start, 2),
           "load_end": round(os.getloadavg()[0], 2), "at": time.strftime("%FT%TZ", time.gmtime(t0))}
    (out / f"{label}.json").write_text(json.dumps(rec) + "\n")
    tail = ""
    log = out / f"{label}.log"
    if log.exists():
        lines = [l for l in log.read_text(errors="replace").splitlines() if l.strip()]
        tail = lines[-1][:140] if lines else ""
    print(f"{label}: rc={rc} wall={wall:.0f}s load={load_start:.1f} :: {tail}", flush=True)
    return rec


def run(cfg: dict, serial: int, parallel: int) -> None:
    out = DATA / cfg["slug"] / "gate"
    def next_index(mode: str) -> int:
        return len(list(out.glob(f"{mode}-*.json"))) + 1 if out.exists() else 1
    for i in range(parallel):
        one_run(cfg, f"parallel-{next_index('parallel')}", cfg["parallel_args"])
    for i in range(serial):
        one_run(cfg, f"serial-{next_index('serial')}", cfg["serial_args"])


def outcomes(junit: pathlib.Path) -> dict[str, str]:
    return {node: state for node, (state, _) in outcomes_detail(junit).items()}


def outcomes_detail(junit: pathlib.Path) -> dict[str, tuple[str, str]]:
    """node id -> (state, failure message and text)."""
    res: dict[str, tuple[str, str]] = {}
    for tc in ET.parse(junit).getroot().iter("testcase"):
        path = tc.get("file") or ""
        cls = tc.get("classname") or ""
        mod = path[:-3].replace("/", ".") if path.endswith(".py") else ""
        inner = cls[len(mod) + 1 :] if mod and cls.startswith(mod) else ""
        node = "::".join(x for x in (path or cls, inner.replace(".", "::"), tc.get("name")) if x)
        state, detail = "passed", ""
        for tag, name in (("failure", "failed"), ("error", "error"), ("skipped", "skipped")):
            el = tc.find(tag)
            if el is not None:
                state, detail = name, (el.get("message") or "") + "\n" + (el.text or "")
                break
        res[node] = (state, detail)
    return res


def report(cfg: dict) -> int:
    out = DATA / cfg["slug"] / "gate"
    modes: dict[str, dict] = {}
    per_test: dict[str, dict[str, list[str]]] = {}
    for mode in ("parallel", "serial"):
        runs = []
        for rec_file in sorted(out.glob(f"{mode}-*.json"), key=lambda p: int(p.stem.split("-")[1])):
            rec = json.loads(rec_file.read_text())
            label = rec["label"]
            xml = out / f"{label}.xml"
            if xml.exists():
                res = outcomes(xml)
                counts: dict[str, int] = {}
                for node, state in res.items():
                    counts[state] = counts.get(state, 0) + 1
                    per_test.setdefault(node, {}).setdefault(mode, []).append(state)
                rec["counts"] = counts
            peak = out / f"{label}.peak"
            if peak.exists() and peak.read_text().strip().isdigit():
                rec["peak_rss_mb"] = round(int(peak.read_text()) / 1e6)
            cpu = out / f"{label}.cpu"
            if cpu.exists():
                stats = dict(l.split() for l in cpu.read_text().splitlines())
                rec["cpu_s"] = round(int(stats.get("usage_usec", 0)) / 1e6, 1)
            runs.append(rec)
        modes[mode] = {"runs": runs}
    quarantine = []
    for node, by_mode in sorted(per_test.items()):
        all_states = [s for states in by_mode.values() for s in states]
        if any(s in ("failed", "error") for s in all_states):
            quarantine.append({"node": node, "outcomes": by_mode})
    # A test the runs did not catch but evidence shows is not reliable here. The reason is kept with it.
    for extra in cfg.get("quarantine_extra", []):
        if not any(q["node"] == extra["node"] for q in quarantine):
            quarantine.append({"node": extra["node"], "outcomes": per_test.get(extra["node"], {}), "reason": extra["reason"]})
    n_runs = {m: len(modes[m]["runs"]) for m in modes}
    # A test absent from some run is not 5/5 either (a crash can lose it).
    for node, by_mode in sorted(per_test.items()):
        for m, n in n_runs.items():
            if len(by_mode.get(m, [])) != n and not any(q["node"] == node for q in quarantine):
                quarantine.append({"node": node, "outcomes": by_mode, "missing_runs": True})
    walls = [r["wall_s"] for r in modes["parallel"]["runs"]]
    verdict = {
        "repo": cfg["url"], "pin": cfg["pin"], "pin_evidence": cfg["pin_evidence"],
        "verifier": cfg["verifier"], "parallel_args": cfg["parallel_args"], "serial_args": cfg["serial_args"],
        "verifier_departures": cfg.get("verifier_departures", []),
        "env": {**ENV, **cfg.get("env", {})}, "modes": modes, "tests_seen": len(per_test),
        "quarantine_count": len(quarantine), "quarantine": quarantine,
        "parallel_wall_median_s": sorted(walls)[len(walls) // 2] if walls else None,
        "gate_wall_limit_s": GATE_WALL_S,
        "five_serial_five_parallel": n_runs == {"parallel": 5, "serial": 5},
    }
    dest = WORKLOADS / cfg["slug"]
    (dest / "gate.json").write_text(json.dumps(verdict, indent=1) + "\n")
    (dest / "quarantine.txt").write_text("".join(f"{q['node']}\n" for q in quarantine))
    for m, v in modes.items():
        for r in v["runs"]:
            print(f"{r['label']:12} rc={r['rc']} wall={r['wall_s']:>6}s cpu={r.get('cpu_s')} peak={r.get('peak_rss_mb')}MB load={r['load_start']} {r.get('counts')}")
    print(f"tests seen {len(per_test)}; quarantined {len(quarantine)}; median -n 2 wall {verdict['parallel_wall_median_s']}s (limit about {GATE_WALL_S:.0f}s)")
    for q in quarantine[:25]:
        print(f"  Q {q['node'][:110]} {q['outcomes']}")
    ok = verdict["five_serial_five_parallel"] and walls and verdict["parallel_wall_median_s"] <= GATE_WALL_S
    print("GATE PASS" if ok else "GATE NOT MET")
    return 0 if ok else 1


def _prefer_oom_kill() -> None:
    """Under memory pressure the kernel kills this job (and its children), not a Claude session."""
    try:
        pathlib.Path("/proc/self/oom_score_adj").write_text("500")
    except OSError:
        pass


def main() -> int:
    _prefer_oom_kill()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["sync", "run", "report", "exec"])
    ap.add_argument("repo")
    ap.add_argument("--ws", help="exec: the tree to mount as /workspace")
    ap.add_argument("--timeout", type=int, default=RUN_TIMEOUT_S, help="exec: hard limit in seconds; exit 124 after it")
    ap.add_argument("cmd", nargs="*", help="exec: the command")
    ap.add_argument("--serial", type=int, default=5)
    ap.add_argument("--parallel", type=int, default=5)
    a = ap.parse_args()
    cfg = load(a.repo)
    install_cleanup()
    if a.command == "exec":
        p = exec_in(cfg, pathlib.Path(a.ws).resolve(), " ".join(shlex.quote(c) for c in a.cmd), timeout=a.timeout)
        print(p.stdout, end="")
        print(p.stderr, end="", file=sys.stderr)
        return p.returncode
    if a.command == "sync":
        sync(cfg)
    elif a.command == "run":
        run(cfg, a.serial, a.parallel)
    else:
        return report(cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
