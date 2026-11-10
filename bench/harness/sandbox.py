"""Docker: the internal network and its allowlisting proxy, agent containers, and test containers.

Every agent, in every setup, runs in a container whose only network exit is the proxy, with only its
workspace writable. Test containers have no network at all.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import workload as workloads
from common import ROOT, log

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

def docker_env() -> dict:
    return {**os.environ, "DOCKER_CONTEXT": os.environ.get("DOCKER_CONTEXT", "rootless")}

def docker(*args: str, check: bool = True, timeout: float | None = 120, **kw) -> subprocess.CompletedProcess:
    kw.setdefault("capture_output", True)
    kw.setdefault("text", True)
    return subprocess.run(["docker", *args], check=check, timeout=timeout, env=docker_env(), **kw)

# fleetd's verifier and every harness taker poll the slot files at this period when there are several (N > 1); see take_slot.
SLOT_POLL_S = 0.2


def slot_files(first: Path, n: int) -> list[Path]:
    """The N test-slot lock files, named as fleetd names them for verify_width (internal/verify takeSlot): the first is
    `first` itself, then first.1 ... first.<N-1>. One slot is the one lock file it always was."""
    return [first if i == 0 else first.with_name(f"{first.name}.{i}") for i in range(max(n, 1))]


def take_slot(files: list[Path], poll_s: float = SLOT_POLL_S) -> tuple[int, int]:
    """Hold one of the test slots; returns (fd, index). Closing fd releases it (the kernel drops an flock however the holder ends).

    One slot: a blocking flock on its file, exactly as before there were several. Several: fleetd's own scheme, the same in
    every taker (the harness's suite runs, the agents' pytest plugin, fleetd's verifier): try each file non-blocking, then
    sleep `poll_s` and try again. fleetd tries its first verify_width files from the first; the harness's takers try all N
    from the last, so with verify_width below the slots they leave the verifier's files for last instead of taking the one
    file the verifier can use while a slot it cannot use sits free. So no slot sits idle while anyone waits (a waiter never blocks on one busy file
    while another is free), and no taker is favoured by its code: a blocked flock would beat fleetd's 200 ms poller to every
    release and tilt the verifier's share against S3. It is not FIFO across processes; nothing shared by fleetd, the harness
    and read-only agent containers can queue them without changing fleetd. A waiter loses a release only to another poller of
    the same period, so the chance of losing m in a row shrinks geometrically: starvation has probability zero, but the
    wait is not bounded. A single blocking flock (one slot) has the same property: the kernel wakes every waiter to race."""
    if len(files) == 1:
        fd = os.open(files[0], os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        except BaseException:
            os.close(fd)
            raise
        return fd, 0
    fds = [os.open(f, os.O_RDONLY) for f in files]
    try:
        while True:
            for i in reversed(range(len(fds))):
                try:
                    fcntl.flock(fds[i], fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                fd, fds[i] = fds[i], -1
                return fd, i
            time.sleep(poll_s)
    finally:
        for fd in fds:
            if fd != -1:
                os.close(fd)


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
    timeout_s: int | None = None  # the limit this run had (None: recorded elsewhere, e.g. fleet's verifier)

    @property
    def timed_out(self) -> bool:
        """It hit its time limit: coreutils `timeout` in the container says 124 (137 once it had to SIGKILL), and the
        harness reports 124 when the container outlived the limit plus its grace and was removed (see _suite_container)."""
        return self.exit in (124, 137)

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
    test_slots: int = 1  # how many full-suite runs may execute at once across the whole setup (run.py --test-slots)
    network: str = ""
    proxy: str = ""
    agents: list[Agent] = field(default_factory=list)
    suites: list[SuiteResult] = field(default_factory=list)
    _suite_seq: int = 0
    _suite_lock: threading.Lock = field(default_factory=threading.Lock)
    workload: workloads.Workload | None = None

    def __post_init__(self) -> None:
        self.workload = self.workload or workloads.load()

    @property
    def slot_lock(self) -> Path:
        """The first test slot's lock file; fleetd's test_slot_lock, whose verify_width siblings are slot_files()."""
        return self.run_dir / "slot" / "lock"

    @property
    def slot_files(self) -> list[Path]:
        return slot_files(self.slot_lock, self.test_slots)

    def preflight(self) -> None:
        for image in (self.workload.image, PROXY_IMAGE):
            docker("image", "inspect", image)
        if self.test_slots > 1:
            # An image built before the plugin knew about several slots takes only the first lock: its agents' full suites
            # would queue on one slot while the others run the verifier's, and the run would not be the one asked for.
            probe = docker("run", "--rm", "--network", "none", "--entrypoint", "sh", self.workload.image, "-c",
                           f"grep -qs {SLOTS_AWARE_MARKER} {' '.join(PLUGIN_PATHS)}", check=False)
            if probe.returncode != 0:
                raise SystemExit(f"--test-slots {self.test_slots}: the test-slot plugin in {self.workload.image} takes one slot only; "
                                 "rebuild the agent image from this tree (bench/agent-image/Dockerfile or Dockerfile.uv)")
        if not self.fake and not CLAUDE_BINARY.exists():
            raise SystemExit(f"pinned Claude Code binary not found: {CLAUDE_BINARY}")

    def up(self) -> None:
        self.preflight()
        self.slot_lock.parent.mkdir(parents=True, exist_ok=True)
        for f in self.slot_files:
            f.touch()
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
            "run", "-d", "--oom-score-adj=500", "--name", container, "--network", self.network, "--read-only",
            "--tmpfs", "/tmp:rw,exec", "--tmpfs", "/root:rw,exec,mode=700",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "2048",
            "-v", f"{workspace}:/workspace",
            "-v", f"{self.slot_lock.parent}:/bench-slot:ro",
            "-v", f"{claude_src}:/usr/local/bin/claude:ro",
        ]
        for host, inside, mode in [*self.workload.agent_mounts(), *mounts]:
            args += ["-v", f"{host}:{inside}:{mode}"]
        if self.fake:  # the solutions are only ever visible to the fake agent
            args += ["-v", f"{self.workload.dir}:/fake-tasks:ro"]
        docker(*args, self.workload.image)
        agent = Agent(name=name, container=container, workspace=workspace)
        agent.ip = docker("inspect", "-f", f'{{{{(index .NetworkSettings.Networks "{self.network}").IPAddress}}}}',
                          container).stdout.strip()
        self.scan_no_copy(agent)
        agent.cpu_at_start = agent.cpu_s()
        self.agents.append(agent)
        return agent

    def scan_no_copy(self, agent: Agent) -> None:
        """Refuse to start an agent where a copy of the workload's target package is readable outside its workspace."""
        p = agent.sh(self.workload.scan_command("/workspace", "/fake-tasks"), check=False)
        if p.returncode != 0:
            raise RuntimeError(f"a copy of {self.workload.leak_target} is readable in {agent.name}:\n{p.stdout}")

    def run_suite(self, tree: Path, label: str, *nodes: str, extra_targets: tuple[str, ...] = (), timeout_s: int | None = None) -> SuiteResult:
        """One test run in a clean, networkless container, inside one of the test slots (take_slot). By default the
        workload's whole suite plus extra_targets, or only the given test ids. `timeout_s` overrides the run's suite timeout.
        It never raises on a timeout: the result has exit 124 and `timed_out`; the caller decides what a timeout means."""
        timeout_s = timeout_s or self.suite_timeout_s
        with self._suite_lock:
            self._suite_seq += 1
            seq = self._suite_seq
        out = self.run_dir / "suites" / f"{seq:03d}-{label}"
        out.mkdir(parents=True)
        requested = time.monotonic()
        fd, _ = take_slot(self.slot_files)
        try:
            started_at, t0 = time.time(), time.monotonic()
            result = self._suite_container(tree, out, seq, label, nodes, extra_targets, timeout_s)
            wall = time.monotonic() - t0
            ended_at = time.time()
        finally:
            os.close(fd)
        junit = out / "junit.xml"
        outcomes = self.workload.parse_junit(junit) if junit.exists() else {}
        cpu_text = (out / "cpu.stat").read_text() if (out / "cpu.stat").exists() else "usage_usec 0"
        logtxt = (out / "pytest.log").read_text(errors="replace") if (out / "pytest.log").exists() else ""
        res = SuiteResult(label=label, exit=result, wall_s=wall,
                          cpu_s=int(re.search(r"usage_usec (\d+)", cpu_text).group(1)) / 1e6,
                          slot_wait_s=t0 - requested, outcomes=outcomes, log_tail=logtxt[-6000:],
                          started_at=started_at, ended_at=ended_at, timeout_s=timeout_s)
        with self._suite_lock:
            self.suites.append(res)
        return res

    def _suite_container(self, tree: Path, out: Path, seq: int, label: str, nodes: tuple[str, ...], extra_targets: tuple[str, ...],
                         timeout_s: int) -> int:
        wl = self.workload
        scratch = self.run_dir / "scratch" / f"suite-{seq}"
        run_tree = wl.prepare_suite_tree(tree, scratch)
        script = wl.suite_script(timeout_s, nodes, extra_targets)
        envs = [x for k, v in wl.suite_env(label if self.fake else None).items() for x in ("-e", f"{k}={v}")]
        name = f"fleet-bench-{self.run_id}-suite-{seq}"
        try:
            return docker("run", "--rm", "--oom-score-adj=500", "--name", name, "--network", "none",
                          "--read-only", "--tmpfs", "/tmp:rw,exec", "--tmpfs", "/root:rw", "--cap-drop", "ALL",
                          "--security-opt", "no-new-privileges", *envs, *wl.suite_mounts(run_tree), "-v", f"{out}:/out",
                          "-w", wl.suite_cwd(), "--entrypoint", "sh", wl.image, "-c", script,
                          check=False, timeout=timeout_s + 60).returncode
        except subprocess.TimeoutExpired:
            # The container outlived its own `timeout` by the grace (seen under load, 2026-11-10: a fake S2 run on agno lost its
            # results to this). Killing the docker client leaves the container running, so remove it here, still inside the
            # test slot, and report what the container's `timeout` would have: 124.
            log(f"suite {label}: the container outlived {timeout_s}s + 60s; removing {name}")
            docker("rm", "-f", name, check=False, timeout=120)
            return 124
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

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
# Where the images put the pytest plugin (bench/agent-image/Dockerfile, Dockerfile.uv), and the name only an N-aware one defines.
PLUGIN_PATHS = ("/usr/local/lib/python3.13/site-packages/bench_slot.py", "/opt/bench/py/bench_slot.py")
SLOTS_AWARE_MARKER = "SLOT_FILES_AWARE"
