"""Docker: the internal network and its allowlisting proxy, agent containers, and test containers.

Every agent, in every setup, runs in a container whose only network exit is the proxy, with only its
workspace writable. Test containers have no network at all.
"""
from __future__ import annotations

import fcntl
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from common import ROOT, TASKS_DIR, log

AGENT_IMAGE = "fleet-bench-agent:dev"
PROXY_IMAGE = "fleet-bench-proxy:dev"
PROXY_ALIAS = "bench-proxy"
PROXY_PORT = 3128
ALLOWED_HOSTS = ("api.anthropic.com",)

# Claude Code is pinned to one binary: the host's install, mounted read-only.
CLAUDE_VERSION = "2.1.319"
CLAUDE_BINARY = Path.home() / ".local" / "share" / "claude" / "versions" / CLAUDE_VERSION

# The environment of every agent process, in every setup. Nothing from the host's environment
# reaches a container: docker exec passes only what is listed here.
AGENT_ENV = {
    "HOME": "/root",
    "HTTPS_PROXY": f"http://{PROXY_ALIAS}:{PROXY_PORT}",
    "HTTP_PROXY": f"http://{PROXY_ALIAS}:{PROXY_PORT}",
    "IS_SANDBOX": "1",  # container root is the operator's host uid; bypassPermissions requires this
    "DISABLE_AUTOUPDATER": "1",
    "DISABLE_TELEMETRY": "1",
    "DISABLE_ERROR_REPORTING": "1",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",

    "PYTEST_PLUGINS": "bench_slot",
}

# The reference test environment from bench/tasks/validate.sh.
SUITE_ENV = {"TERM": "unknown", "PYTHONDONTWRITEBYTECODE": "1", "HOME": "/root"}

def docker_env() -> dict:
    return {**os.environ, "DOCKER_CONTEXT": os.environ.get("DOCKER_CONTEXT", "rootless")}

def docker(*args: str, check: bool = True, timeout: float | None = 120, **kw) -> subprocess.CompletedProcess:
    kw.setdefault("capture_output", True)
    kw.setdefault("text", True)
    return subprocess.run(["docker", *args], check=check, timeout=timeout, env=docker_env(), **kw)

def _load_check_junit():
    """bench/tasks/check_junit.py knows how to read a junit report into node ids. Reuse it."""
    spec = importlib.util.spec_from_file_location("check_junit", TASKS_DIR / "check_junit.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

check_junit = _load_check_junit()

def claude_binary_sha256() -> str:
    h = hashlib.sha256()
    with open(CLAUDE_BINARY, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

@dataclass
class SuiteResult:
    label: str
    exit: int
    wall_s: float
    cpu_s: float
    slot_wait_s: float
    outcomes: dict  # node -> (outcome, detail)
    log_tail: str
    started_at: float
    ended_at: float

    @property
    def passed(self) -> bool:
        return self.exit == 0

    def failed_nodes(self) -> list[str]:
        return sorted(n for n, (o, _) in self.outcomes.items() if o in ("failed", "error"))

    def summary(self) -> dict:
        counts: dict[str, int] = {}
        for outcome, _ in self.outcomes.values():
            counts[outcome] = counts.get(outcome, 0) + 1
        return {"label": self.label, "exit": self.exit, "wall_s": round(self.wall_s, 2),
                "cpu_s": round(self.cpu_s, 2), "slot_wait_s": round(self.slot_wait_s, 2), "counts": counts}

@dataclass
class Agent:
    """One long-lived container. Session state lives on its tmpfs home, so --resume works across execs."""

    name: str
    container: str
    workspace: Path
    ip: str = ""
    cpu_at_start: float = 0.0
    cpu_at_stop: float | None = None

    def sh(self, script: str, *, env: dict | None = None, check: bool = True, timeout: float = 300,
           stdin_path: Path | None = None, stdout_path: Path | None = None) -> subprocess.CompletedProcess:
        """A shell script in the container, with bytes moving over stdio so the host never reads or
        writes a path inside the agent-controlled workspace (a symlink there could redirect it)."""
        envs = [x for k, v in {"HOME": "/root", **(env or {})}.items() for x in ("-e", f"{k}={v}")]
        stdin = open(stdin_path, "rb") if stdin_path else subprocess.DEVNULL
        stdout = open(stdout_path, "wb") if stdout_path else subprocess.PIPE
        try:
            return subprocess.run(
                ["docker", "exec", *(["-i"] if stdin_path else []), *envs, self.container, "sh", "-c", script],
                stdin=stdin, stdout=stdout, stderr=subprocess.PIPE, text=not (stdin_path or stdout_path),
                check=check, timeout=timeout, env=docker_env(),
            )
        finally:
            if stdin_path:
                stdin.close()
            if stdout_path:
                stdout.close()

    def cpu_s(self) -> float:
        """CPU-seconds of everything that has run in this container, from its cgroup."""
        text = docker("exec", self.container, "cat", "/sys/fs/cgroup/cpu.stat").stdout
        return int(re.search(r"usage_usec (\d+)", text).group(1)) / 1e6

    def pytest_log(self) -> list[dict]:
        p = self.sh("cat ~/.bench-pytest.jsonl 2>/dev/null || true", check=False)
        return [json.loads(line) for line in p.stdout.splitlines() if line.strip()]

@dataclass
class Sandbox:
    run_id: str
    run_dir: Path
    fake: bool
    suite_timeout_s: int
    network: str = ""
    proxy: str = ""
    agents: list[Agent] = field(default_factory=list)
    suites: list[SuiteResult] = field(default_factory=list)
    _suite_seq: int = 0
    _suite_lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def slot_lock(self) -> Path:
        return self.run_dir / "slot" / "lock"

    def preflight(self) -> None:
        for image in (AGENT_IMAGE, PROXY_IMAGE):
            docker("image", "inspect", image)
        if not self.fake and not CLAUDE_BINARY.exists():
            raise SystemExit(f"pinned Claude Code binary not found: {CLAUDE_BINARY}")

    def up(self) -> None:
        self.preflight()
        self.slot_lock.parent.mkdir(parents=True, exist_ok=True)
        self.slot_lock.touch()
        proxy_dir = self.run_dir / "proxy"
        proxy_dir.mkdir(exist_ok=True)
        self.network = f"fleet-bench-{self.run_id}"
        self.proxy = f"{self.network}-proxy"
        docker("network", "create", "--internal", self.network)
        docker("run", "-d", "--name", self.proxy, "--network", "bridge", "--cap-drop", "ALL",
               "--security-opt", "no-new-privileges", "--read-only", "-v", f"{proxy_dir}:/log",
               PROXY_IMAGE, str(PROXY_PORT), "/log/proxy.jsonl", *ALLOWED_HOSTS)
        docker("network", "connect", "--alias", PROXY_ALIAS, self.network, self.proxy)
        for _ in range(50):
            if "listening" in docker("logs", self.proxy).stdout:
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("proxy did not start")
        log(f"sandbox: network {self.network} (internal), proxy allows {list(ALLOWED_HOSTS)}")

    def start_agent(self, name: str, workspace: Path, mounts: list[tuple[str, str, str]]) -> Agent:
        container = f"{self.network}-{name}"
        claude_src = HARNESS_FAKE if self.fake else CLAUDE_BINARY
        args = [
            "run", "-d", "--name", container, "--network", self.network, "--read-only",
            "--tmpfs", "/tmp:rw,exec", "--tmpfs", "/root:rw,exec,mode=700",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "2048",
            "-v", f"{workspace}:/workspace",
            "-v", f"{self.slot_lock.parent}:/bench-slot:ro",
            "-v", f"{claude_src}:/usr/local/bin/claude:ro",
        ]
        for host, inside, mode in mounts:
            args += ["-v", f"{host}:{inside}:{mode}"]
        if self.fake:  # the solutions are only ever visible to the fake agent
            args += ["-v", f"{TASKS_DIR}:/fake-tasks:ro"]
        docker(*args, AGENT_IMAGE)
        agent = Agent(name=name, container=container, workspace=workspace)
        agent.ip = docker("inspect", "-f", f'{{{{(index .NetworkSettings.Networks "{self.network}").IPAddress}}}}',
                          container).stdout.strip()
        self.scan_no_rich(agent)
        agent.cpu_at_start = agent.cpu_s()
        self.agents.append(agent)
        return agent

    def scan_no_rich(self, agent: Agent) -> None:
        """Refuse to start an agent where a copy of Rich is readable outside its workspace."""
        excl = "--exclude /workspace --exclude /fake-tasks"
        p = agent.sh(f"python /opt/bench/scan_rich.py / {excl}", check=False)
        if p.returncode != 0:
            raise RuntimeError(f"Rich copy readable in {agent.name}:\n{p.stdout}")

    def run_suite(self, tree: Path, label: str, *pytest_args: str) -> SuiteResult:
        """One test run in a clean, networkless container, inside the single test slot."""
        with self._suite_lock:
            self._suite_seq += 1
            seq = self._suite_seq
        out = self.run_dir / "suites" / f"{seq:03d}-{label}"
        out.mkdir(parents=True)
        requested = time.monotonic()
        fd = os.open(self.slot_lock, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            started_at, t0 = time.time(), time.monotonic()
            result = self._suite_container(tree, out, seq, pytest_args or ("tests",))
            wall = time.monotonic() - t0
            ended_at = time.time()
        finally:
            os.close(fd)
        junit = out / "junit.xml"
        outcomes = check_junit.load(str(junit)) if junit.exists() else {}
        cpu_text = (out / "cpu.stat").read_text() if (out / "cpu.stat").exists() else "usage_usec 0"
        logtxt = (out / "pytest.log").read_text(errors="replace") if (out / "pytest.log").exists() else ""
        res = SuiteResult(label=label, exit=result, wall_s=wall,
                          cpu_s=int(re.search(r"usage_usec (\d+)", cpu_text).group(1)) / 1e6,
                          slot_wait_s=t0 - requested, outcomes=outcomes, log_tail=logtxt[-6000:],
                          started_at=started_at, ended_at=ended_at)
        with self._suite_lock:
            self.suites.append(res)
        return res

    def _suite_container(self, tree: Path, out: Path, seq: int, pytest_args: tuple[str, ...]) -> int:
        junit_args = "-p no:cacheprovider --color=no -q --junitxml=/out/junit.xml"
        script = (
            f"timeout --kill-after=5 {self.suite_timeout_s} python -m pytest {junit_args} "
            + " ".join(pytest_args)
            + " </dev/null >/out/pytest.log 2>&1; rc=$?; cp /sys/fs/cgroup/cpu.stat /out/cpu.stat; exit $rc"
        )
        envs = [x for k, v in SUITE_ENV.items() for x in ("-e", f"{k}={v}")]
        return docker("run", "--rm", "--name", f"fleet-bench-{self.run_id}-suite-{seq}", "--network", "none",
                      "--read-only", "--tmpfs", "/tmp:rw,exec", "--tmpfs", "/root:rw", "--cap-drop", "ALL",
                      "--security-opt", "no-new-privileges", *envs, "-v", f"{tree}:/repo", "-v", f"{out}:/out",
                      "-w", "/repo", "--entrypoint", "sh", AGENT_IMAGE, "-c", script,
                      check=False, timeout=self.suite_timeout_s + 60).returncode

    def egress(self) -> dict:
        """What the proxy saw, per agent, read from its log."""
        by_ip = {a.ip: a.name for a in self.agents}
        path = self.run_dir / "proxy" / "proxy.jsonl"
        allowed: dict[str, int] = {}
        blocked_by_agent: dict[str, int] = {}
        blocked: list[dict] = []
        errors = 0
        if path.exists():
            for line in path.read_text().splitlines():
                ev = json.loads(line)
                agent = by_ip.get(ev.get("src"), ev.get("src"))
                if ev["verdict"] == "allowed":
                    allowed[ev["host"]] = allowed.get(ev["host"], 0) + 1
                elif ev["verdict"] == "blocked":
                    blocked_by_agent[agent] = blocked_by_agent.get(agent, 0) + 1
                    blocked.append({"agent": agent, "target": ev.get("target"), "host": ev.get("host"), "ts": ev["ts"]})
                else:
                    errors += 1
        return {"allowed_tunnels_by_host": allowed, "blocked_total": len(blocked),
                "blocked_by_agent": blocked_by_agent, "blocked": blocked, "upstream_errors": errors}

    def down(self) -> None:
        for agent in self.agents:
            if agent.cpu_at_stop is None:
                try:
                    agent.cpu_at_stop = agent.cpu_s()
                except (subprocess.SubprocessError, AttributeError):
                    agent.cpu_at_stop = None
            docker("rm", "-f", agent.container, check=False)
        if self.proxy:
            docker("rm", "-f", self.proxy, check=False)
        if self.network:
            docker("network", "rm", self.network, check=False)

HARNESS_FAKE = ROOT / "bench" / "harness" / "fake_agent.py"
