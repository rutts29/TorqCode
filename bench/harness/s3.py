"""S3: fleet. Leases, the landing queue, the verifier gate, the intent board and digests, driven by a
real fleetd and real `fleet` tools, under the same sandbox, accounting and scorer as every other setup.

Agents stay in the harness's containers with their clone at /workspace, as in S0, S2 and S4: the working
directory is part of the prompt prefix. So what fleet needs crosses the container boundary as four
read-only mounts, none of them holding fleetd's log, config or workspace index:

    /usr/local/bin/fleet   a static build: the host's glibc is newer than the image's
    /fleet                 the socket's directory, nothing else
    /fleet-agent           this agent's token, MCP config and hook settings: read-only, so its hook stays
    /fleet-trunk.git       what `workspace_sync` fetches from; read-only, so a push cannot move trunk

fleetd runs on the host, fetches a candidate from the workspace's host path, which it looks up by name, and
runs the verifier. The harness's job is the same as elsewhere: hand out tasks, and when a session ends,
find out what became of its work and resume it through the same budget if that work did not land.
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path

import fleet_metrics
from common import CACHE_DIR, ROOT, git, git_out, log
from sandbox import Agent, SuiteResult, docker, docker_env
from setups import EXCLUDES, INSTRUCTIONS_FILE, SETUPS, Outcome, Setup

BIN_DIR = CACHE_DIR / "bin"
FLEET_BIN = BIN_DIR / "fleet"
FLEETD_BIN = BIN_DIR / "fleetd"
SOCKET_ROOT = ROOT / ".work" / "bench" / "sock"
SOCKET_MAX = 104  # sun_path is 108 bytes on Linux; leave room for the terminator

BIN_SEEN = "/usr/local/bin/fleet"
FLEET_SEEN = "/fleet"
CONFIG_SEEN = "/fleet-agent"
TRUNK_SEEN = "/fleet-trunk.git"
WORKSPACE_SEEN = "/workspace"

SETTLE_LIMIT_S = 3600  # a job that has not settled by then means fleetd is stuck: a harness failure

# What a resumed session is told. Part of the benchmark, like FEEDBACK in setups.py.
S3_FEEDBACK = {
    "no_landing": (
        "You ended your turn, but nothing has landed: no landing job was submitted. If the task is not finished, "
        "finish it. Commit your work, then call land_submit with your lease id: it returns the outcome. If you hold no lease, "
        "call lease_acquire first."
    ),
    "rejected": (
        "You ended your turn, but your work has not landed. Your last landing was rejected ({reason}): {message} "
        "Do what the result told you, then call land_submit again. If your lease is gone, "
        "call lease_acquire first."
    ),
}
PARKED_MESSAGE = ("No human is on duty in this benchmark, so a job that needs one is rejected automatically. "
                  "The verifier flagged this: {summary}. Keep the existing tests as they are, then submit again.")


def _when(stamp: str | None) -> float | None:
    return datetime.datetime.fromisoformat(stamp).timestamp() if stamp else None


def _share(src: Path, dst: Path) -> None:
    """Hard links when the two are on one filesystem; a run directory on the data volume gets a copy."""
    same_device = src.stat().st_dev == dst.parent.stat().st_dev
    subprocess.run(["cp", "-al" if same_device else "-a", str(src), str(dst)], check=True)


def build_binaries() -> None:
    """A static build for the containers (the host's glibc is newer than the image's), and fleetd beside it."""
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    subprocess.run(["go", "build", "-o", f"{BIN_DIR}/", "./cmd/fleet", "./cmd/fleetd"], cwd=ROOT, check=True,
                   capture_output=True, env={**os.environ, "CGO_ENABLED": "0"})


def build_verifier_image(tag: str) -> None:
    """The verifier image is built from this tree like the binaries are: a tag left over from an older checker is
    refused by fleetd on every verdict (the nonce), which cost a 28 min run of six verifier errors on 2026-11-09."""
    builds = {"dev": [["-t", "fleet-verifier:dev", "verifier"], ["--target", "deps", "-t", "fleet-verifier-deps:dev", "verifier"]],
              "repo": [["-f", "verifier/repo/Dockerfile", "-t", "fleet-verifier:repo", "verifier"]]}
    for args in builds.get(tag, []):
        subprocess.run(["docker", "build", "-q", *args], cwd=ROOT, check=True, capture_output=True, timeout=1800, env=docker_env())
    docker("image", "inspect", f"fleet-verifier:{tag}")  # any other tag is the caller's own image


class S3Fleet(Setup):
    name = "S3"

    def __init__(self, *a) -> None:
        super().__init__(*a)
        self.repo = self.run_dir / "fleet-repo"
        self.dir = self.repo / ".fleet"
        self.trunk = self.dir / "trunk.git"
        self.socket_dir = SOCKET_ROOT / self.sandbox.run_id
        self.agent_dirs = self.run_dir / "fleet-agents"
        self.daemon: subprocess.Popen | None = None
        self.tokens: dict[str, str] = {}
        self.envs: dict[str, dict] = {}
        self.claimed: dict[str, str] = {}  # job id -> task id; an agent runs one task at a time
        self.reported: set[str] = set()  # jobs already counted in an accept()
        self.parked: dict[str, dict] = {}  # job id -> what the verifier flagged; each is a human intervention
        self.releases: list[dict] = []
        self._stop = threading.Event()
        self._watcher: threading.Thread | None = None
        self._lock = threading.Lock()
        self.events: list[dict] = []
        self.jobs: list[dict] = []
        self.leases_live_at_end: list[dict] = []
        self.daemon_errors = 0

    # ---- talking to fleet, as the person at the CLI ------------------------------------------------

    def _fleet(self, *args: str, token: str | None = None, check: bool = True, timeout: float = 120) -> subprocess.CompletedProcess:
        # No agent token by default: this is the harness acting as the person at the CLI.
        env = {k: v for k, v in os.environ.items() if k not in ("FLEET_TOKEN", "FLEET_TOKEN_FILE")}
        env["FLEET_DIR"] = str(self.dir)
        if token:
            env["FLEET_TOKEN"] = token
        p = subprocess.run([str(FLEET_BIN), *args, "--json"], capture_output=True, text=True, env=env, timeout=timeout)
        if check and p.returncode != 0:
            raise RuntimeError(f"fleet {' '.join(args)}: exit {p.returncode}: {p.stderr.strip()[-500:]}")
        return p

    def _jobs(self) -> list[dict]:
        return json.loads(self._fleet("land", "status").stdout)["jobs"]

    # ---- the setup interface -----------------------------------------------------------------------

    def prepare(self) -> None:
        build_binaries()
        workload = self.cfg.workload
        fleet_config = workload.fleet_config()
        tag = fleet_config.pop("verifier_tag", os.environ.get("FLEET_VERIFIER_TAG", "dev"))
        build_verifier_image(tag)
        self.deps_cache = CACHE_DIR / workload.verifier_deps_name()
        cache, self.base_sha = workload.base_commit()
        # A checkout at the no-history base, for `fleet init`. Nothing of upstream comes with the fetch.
        git(self.run_dir, "init", "-q", "-b", "main", self.repo.name)
        git(self.repo, "fetch", "-q", str(cache), self.base_sha)
        git(self.repo, "reset", "-q", "--hard", "FETCH_HEAD")
        self._fleet("init", "--repo", str(self.repo))
        if git_out(self.trunk, "rev-list", "--count", "main") != "1":
            raise RuntimeError("the agents' trunk must have no history")

        self.socket_dir.mkdir(parents=True, mode=0o700)
        socket = self.socket_dir / "fleetd.sock"
        if len(str(socket)) > SOCKET_MAX:
            raise RuntimeError(f"socket path too long for a unix socket ({len(str(socket))} bytes): {socket}")
        cfg = json.loads((self.dir / "config.json").read_text())
        cfg.update(workspace_root=str(self.run_dir / "ws"), test_slot_lock=str(self.sandbox.slot_lock), socket_path=str(socket),
                   verifier_dir=fleet_config.pop("verifier_dir", str(ROOT / "verifier")), verifier_tag=tag, **fleet_config)
        # fleetd flocks test_slot_lock, test_slot_lock.1, ... for verify_width: the harness's own slot files, so the verifier,
        # the agents' suites and the scorer share the run's test slots. Width 1 is fleetd's default and is left unwritten, so
        # a one-slot run's config is the one it always was.
        if self.verify_width() > 1:
            cfg["verify_width"] = self.verify_width()
        if self.cfg.lease_mode:  # unset: what fleet init wrote (shared), recorded in fleet-repo/.fleet/config.json
            cfg["lease_mode"] = self.cfg.lease_mode
        (self.dir / "config.json").write_text(json.dumps(cfg, indent=2) + "\n")
        # The dependency build uses the network and has nothing to do with what S3 is compared on, so
        # one built copy is shared between runs. Same lockfile, same bytes: fleetd keys it by hash.
        if self.deps_cache.exists():
            (self.dir / "cache").mkdir(exist_ok=True)
            _share(self.deps_cache, self.dir / "cache" / "deps")

        self._daemon_log = open(self.run_dir / "fleetd.log", "ab")
        self.daemon = subprocess.Popen([str(FLEETD_BIN), "--dir", str(self.dir)], stderr=self._daemon_log,
                                       stdout=subprocess.DEVNULL, env={**docker_env(), **workload.fleetd_env(self.run_dir)})
        for _ in range(100):
            if self.daemon.poll() is not None:
                raise RuntimeError(f"fleetd exited {self.daemon.returncode}: see fleetd.log")
            if self._fleet("status", check=False).returncode == 0:
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("fleetd did not answer")
        self._watcher = threading.Thread(target=self._watch, name="s3-parked", daemon=True)
        self._watcher.start()
        log(f"fleet: fleetd up on {socket}; trunk {self.base_sha[:12]}")

    def lease_mode(self) -> str:
        """The lease mode fleetd ran with, from its config: a config without the key is exclusive (fleet's own rule for an existing
        config), which is also every run from before lease modes existed."""
        try:
            return json.loads((self.dir / "config.json").read_text()).get("lease_mode") or "exclusive"
        except (OSError, ValueError):
            return "unknown"

    def verify_width(self) -> int:
        w = self.cfg.verify_width or self.cfg.test_slots
        if not 1 <= w <= self.cfg.test_slots:
            raise SystemExit(f"verify_width {w} must be between 1 and the run's test slots ({self.cfg.test_slots})")
        return w

    def workspace_for(self, agent_name: str) -> Path:
        info = json.loads(self._fleet("workspace", "create", agent_name, "--standalone", "--trunk-url", TRUNK_SEEN).stdout)
        path = Path(info["path"])
        conf = self.agent_dirs / agent_name
        conf.mkdir(parents=True, mode=0o700)
        setup = json.loads(self._fleet(
            "agent", "setup", agent_name, "--bin", BIN_SEEN, "--workspace-path", WORKSPACE_SEEN, "--fleet-dir-path", FLEET_SEEN,
            "--config-dir", str(conf), "--config-dir-path", CONFIG_SEEN, "--token-file-path", f"{CONFIG_SEEN}/token",
            "--no-instructions").stdout)
        self.tokens[agent_name] = setup["token"]
        self.envs[agent_name] = setup["env"]
        token_file = conf / "token"
        token_file.touch(mode=0o600)
        token_file.write_text(setup["token"] + "\n")
        # Written while no agent has touched this repo yet, as in _new_workspace.
        (path / INSTRUCTIONS_FILE).write_text(self.instructions())
        with open(path / ".git" / "info" / "exclude", "a") as f:
            f.write(EXCLUDES)
        return path

    def mounts(self, agent_name: str) -> list[tuple[str, str, str]]:
        return [(str(FLEET_BIN), BIN_SEEN, "ro"), (str(self.socket_dir), FLEET_SEEN, "ro"),
                (str(self.agent_dirs / agent_name), CONFIG_SEEN, "ro"), (str(self.trunk), TRUNK_SEEN, "ro")]

    def claude_flags(self, agent: Agent) -> list[str]:
        # Claude Code takes one --settings, and a second replaces the first. The harness has no settings of
        # its own (its choices are flags and environment), so fleet's generated file is the merge.
        return ["--mcp-config", f"{CONFIG_SEEN}/mcp.json", "--settings", f"{CONFIG_SEEN}/settings.json"]

    def agent_env(self, agent: Agent, task: dict) -> dict:
        return self.envs[agent.name]

    def begin_task(self, agent: Agent, task: dict) -> None:
        # One workspace per agent and a fresh branch per task from the current trunk, as S2 does.
        agent.sh(f"git fetch -q --no-tags trunk && git checkout -q -f -B task/{task['id']} refs/remotes/trunk/main "
                 "&& git clean -fdq")

    # ---- what became of a task ---------------------------------------------------------------------

    def _settled_jobs(self, agent: Agent, task: dict) -> list[dict]:
        """This task's jobs, once none of them can still change. A session can end with a job in the lane."""
        deadline = time.monotonic() + SETTLE_LIMIT_S
        while True:
            jobs = [j for j in self._jobs() if j["agent"] == agent.name and self.claimed.setdefault(j["id"], task["id"]) == task["id"]]
            if all(j["state"] in ("landed", "rejected") for j in jobs):
                return jobs
            if time.monotonic() > deadline:
                raise RuntimeError(f"jobs of {agent.name} did not settle: {[(j['id'], j['state']) for j in jobs]}")
            time.sleep(1)

    @staticmethod
    def _rejection(job: dict) -> dict:
        r = job.get("rejection") or {}
        out = {"reason": r.get("reason", "unknown"), "job": job["id"], "message": (r.get("message") or "")[:500],
               "files": r.get("paths") or [], "failed": [t["id"] for t in r.get("tests") or []]}
        if r.get("conflicts"):  # rebase_conflict: per file, the landings that touched it since the agent's base (queue.Overlap)
            out["conflicts"] = [{k: o.get(k) for k in ("path", "sha", "job", "agent")} for o in r["conflicts"]]
        return out

    @staticmethod
    def _phases(jobs: list[dict]) -> dict:
        wait = verify = 0.0
        for j in jobs:
            t = j.get("times") or {}
            submitted, start = _when(t.get("submitted")), _when(t.get("verify_start"))
            end = _when(t.get("landing")) or _when(t.get("done"))
            if submitted and start:
                wait += start - submitted
            if start and end:
                verify += end - start
        return {"lane_wait_s": wait, "suite_s": verify}

    def accept(self, agent: Agent, task: dict) -> Outcome:
        """The agent lands in its session, with land_submit and land_wait, so a rejection normally reaches it
        there and it reacts there. This looks at what happened once the session is over."""
        jobs = self._settled_jobs(agent, task)
        new = [j for j in jobs if j["id"] not in self.reported]
        self.reported.update(j["id"] for j in new)
        rejected = [self._rejection(j) for j in new if j["state"] == "rejected"]
        phases = self._phases(new)
        landed = next((j for j in new if j["state"] == "landed"), None)
        if landed:
            return Outcome(landed=True, sha=landed["new"], phases=phases, in_session=rejected)
        if not rejected:
            return Outcome(reason="no_landing", phases=phases, feedback=S3_FEEDBACK["no_landing"])
        cause = rejected.pop()
        detail = {k: cause[k] for k in ("job", "message", "files", "failed", "conflicts") if k in cause}
        return Outcome(reason=cause["reason"], detail=detail, phases=phases, in_session=rejected,
                       feedback=S3_FEEDBACK["rejected"].format(reason=cause["reason"], message=cause["message"]))

    def after_failure(self, agent: Agent, task: dict) -> Outcome | None:
        """A session that died may have left a job in the lane, and that job can still land."""
        jobs = self._settled_jobs(agent, task)
        return self.accept(agent, task) if any(j["id"] not in self.reported for j in jobs) else None

    def end_task(self, agent: Agent, task: dict) -> None:
        """A lease must not outlive its agent: whatever this session still holds stays on the board for the rest of the TTL,
        naming files nobody is working on, and an exclusive lease (or any lease in exclusive mode) would block others that
        long. A frozen lease belongs to a job in the lane; the landing settles it."""
        p = self._fleet("lease", "release", "--all", token=self.tokens[agent.name])
        out = json.loads(p.stdout)
        if out["released"] or out["frozen"]:
            log(f"{agent.name} {task['id']}: released leases {out['released']}; frozen {out['frozen']}")
            self.releases.append({"agent": agent.name, "task": task["id"], "at": time.time(), **out})

    # ---- parked jobs: no human is here -------------------------------------------------------------

    def _settle_parked(self) -> None:
        with self._lock:
            for j in self._jobs():
                if j["state"] == "needs_human" and j["id"] not in self.parked:
                    summary = ((j.get("verdict") or {}).get("summary") or "")[:800]
                    self.parked[j["id"]] = {"job": j["id"], "agent": j["agent"], "summary": summary, "at": time.time()}
                    log(f"fleet: {j['id']} of {j['agent']} needs a human: rejecting it automatically, counted as an intervention")
                    self._fleet("land", "reject", j["id"], "--message", PARKED_MESSAGE.format(summary=summary[:400]))

    def _watch(self) -> None:
        # A parked job holds the whole lane, so it cannot wait for its agent's session to end.
        while not self._stop.wait(2.0):
            try:
                self._settle_parked()
            except (RuntimeError, subprocess.SubprocessError, ValueError) as exc:
                log(f"fleet: watcher: {exc}")

    # ---- the end of a run --------------------------------------------------------------------------

    def _all_events(self) -> list[dict]:
        events: list[dict] = []
        while True:
            page = json.loads(self._fleet("events", "--since", str(events[-1]["id"] if events else 0)).stdout)
            if not page:
                return events
            events += page

    def finish(self) -> str:
        self._stop.set()
        if self._watcher:
            self._watcher.join(timeout=10)
        self._settle_parked()
        self.leases_live_at_end = json.loads(self._fleet("board").stdout)["leases"]
        for name in self.tokens:
            self._fleet("workspace", "destroy", name)
        self.events, self.jobs = self._all_events(), self._jobs()
        (self.run_dir / "fleet-events.json").write_text(json.dumps(self.events, indent=1) + "\n")
        (self.run_dir / "fleet-jobs.json").write_text(json.dumps(self.jobs, indent=1) + "\n")
        by_id = {j["id"]: j for j in self.jobs}
        for e in self.events:
            if e["type"] == "job_landed":
                j = by_id[e["payload"]["job"]]
                self.trunk_commits.append({"sha": j["new"], "old": j["old"], "task": self.claimed.get(j["id"], "?"),
                                           "job": j["id"], "order": len(self.trunk_commits) + 1})
        self._import_verifier_runs()
        self._stop_daemon()
        if not self.deps_cache.exists() and (self.dir / "cache" / "deps").exists():
            self.deps_cache.parent.mkdir(parents=True, exist_ok=True)
            _share(self.dir / "cache" / "deps", self.deps_cache)
        tip = git_out(self.trunk, "rev-parse", "main")
        expected = self.trunk_commits[-1]["sha"] if self.trunk_commits else self.base_sha
        if tip != expected:
            raise RuntimeError(f"trunk is at {tip}, but the log's last landing is {expected}")
        return tip

    def _import_verifier_runs(self) -> None:
        """fleetd's verifier runs enter the same books as the harness's own suites, so the slot audit covers
        them and cpu.landing_suites_s means the same thing. One of these is a whole verification: the trunk
        baseline when this SHA has none yet, then the candidate's runs."""
        path = self.dir / "verify" / "slots.jsonl"
        for line in path.read_text().splitlines() if path.exists() else []:
            r = json.loads(line)
            self.sandbox.suites.append(SuiteResult(
                label=f"land-{r['job']}-{r['attempt']}", exit=0 if r.get("verdict") == "pass" else 1,
                wall_s=r["ended_at"] - r["started_at"], cpu_s=r["cpu_s"], slot_wait_s=r["started_at"] - r["requested_at"],
                outcomes={}, log_tail="", started_at=r["started_at"], ended_at=r["ended_at"]))

    def _stop_daemon(self) -> None:
        if self.daemon is None:
            return
        self.daemon.send_signal(signal.SIGTERM)
        try:
            self.daemon.wait(timeout=60)
        except subprocess.TimeoutExpired:
            self.daemon.kill()
            self.daemon.wait()
        self.daemon = None
        self._daemon_log.close()
        text = (self.run_dir / "fleetd.log").read_text(errors="replace")
        self.daemon_errors = text.count("level=ERROR")

    def teardown(self) -> None:
        self._stop.set()
        self._stop_daemon()
        # The tokens are done with. fleetd's log keeps only their hashes.
        shutil.rmtree(self.agent_dirs, ignore_errors=True)
        shutil.rmtree(self.socket_dir, ignore_errors=True)

    def secrets(self) -> list[bytes]:
        return [t.encode() for t in self.tokens.values()]

    def landing_flaky(self) -> list[dict]:
        """fleetd reruns a verification itself. Each job's record says which tests passed only on the rerun."""
        return [{"test": node, "at": j["id"], "stage": "landing", "failed_runs": 1, "passed_on_rerun": 1}
                for j in self.jobs for node in j.get("flaky") or []]

    def extras(self) -> dict:
        return {"fleet": fleet_metrics.compute(self.events, self.jobs, self.run_dir, claimed=self.claimed, parked=list(self.parked.values()),
                                               releases=self.releases, live_at_end=self.leases_live_at_end,
                                               daemon_errors=self.daemon_errors),
                "union_merge": "always on for CHANGELOG.md: it is fleet's hot-file rule"}


SETUPS["S3"] = S3Fleet
