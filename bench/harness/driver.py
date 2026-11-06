"""One benchmark run: start the sandbox and the agents, hand out tasks, account for everything."""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import uuid
from collections import deque
from pathlib import Path

import auth
import report
import scoring
import stream
from common import ROOT, SCHEMA_VERSION, TASKS_DIR, Config, load_tasks, log, set_log_file, write_json
from sandbox import (AGENT_ENV, AGENT_IMAGE, ALLOWED_HOSTS, CLAUDE_VERSION, PROXY_IMAGE, Agent, Sandbox,
                     claude_binary_sha256, docker)
from setups import SETUPS, Setup, commit_identity

# Everything but the tools a coding agent works with here, in every setup. WebFetch and WebSearch are the
# hidden tests one fetch away. RemoteTrigger starts cloud agents through the one allowed host, which would be
# a way around the egress allowlist. Workflow fans out to many agents, which would confound token comparisons.
# The rest schedule work or leave the workspace, neither of which a run of this shape can use.
DISALLOWED_TOOLS = ("WebFetch WebSearch RemoteTrigger Workflow EnterWorktree ExitWorktree "
                    "CronCreate CronDelete CronList ScheduleWakeup")

PROBE_PROMPT = ("Run this exact command with the Bash tool and reply with only the number it prints: "
                "env | grep -c sk-ant-")


def claude_args(cfg: Config, prompt: str, session: str, resume: bool, extra: list[str]) -> list[str]:
    """The same invocation in every setup; only `extra` (S3's MCP and hooks) can differ."""
    return [
        "claude", "-p", prompt,
        "--output-format", "stream-json", "--verbose",
        "--model", cfg.model,
        "--effort", cfg.effort,
        "--max-turns", str(cfg.max_turns),
        "--permission-mode", "bypassPermissions",
        "--strict-mcp-config",
        *extra,
        *(["--resume", session] if resume else ["--session-id", session]),
        "--disallowedTools", DISALLOWED_TOOLS,
    ]


def usage_tool(*args: str, attempts: int = 8, wait_s: float = 45) -> subprocess.CompletedProcess:
    """tools/claude-usage.sh, retried on exit 22: curl saw an HTTP error, usually the endpoint's rate limit,
    which other sessions on this login also spend. Exit 1 from --gate is an answer and is not retried."""
    for i in range(attempts):
        p = subprocess.run([str(ROOT / "tools" / "claude-usage.sh"), *args], capture_output=True, text=True, timeout=60)
        if p.returncode != 22 or i == attempts - 1:
            return p
        log(f"usage endpoint unavailable (attempt {i + 1}/{attempts}); waiting {wait_s:.0f}s")
        time.sleep(wait_s)
    return p


def usage_snapshot() -> dict:
    """Account usage, from tools/claude-usage.sh. Its output holds percentages, not credentials."""
    p = usage_tool("--json")
    if p.returncode != 0:
        return {"error": f"claude-usage.sh exit {p.returncode}"}
    u = json.loads(p.stdout)
    return {
        "at": time.time(),
        "five_hour_pct": (u.get("five_hour") or {}).get("utilization"),
        "five_hour_resets_at": (u.get("five_hour") or {}).get("resets_at"),
        "seven_day_pct": (u.get("seven_day") or {}).get("utilization"),
        "scoped": [{"model": (l.get("scope") or {}).get("model", {}).get("display_name"), "pct": l.get("percent")}
                   for l in u.get("limits", []) if l.get("kind") == "weekly_scoped"],
    }


class Runner:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.tasks = load_tasks(cfg.task_ids or None)
        self.run_dir = cfg.out.resolve()
        self.run_id = f"{self.run_dir.name[:24]}-{uuid.uuid4().hex[:6]}".replace("_", "-").lower()
        self.records: dict[str, dict] = {}
        self.queue: deque = deque()
        self.queue_lock = threading.Lock()
        self.errors: list[str] = []
        self.aborted: str | None = None
        self.t0 = 0.0
        self.prompts = {t["id"]: (TASKS_DIR / t["id"] / "prompt.md").read_text() for t in self.tasks}

    def abort(self, why: str) -> None:
        if not self.aborted:
            self.aborted = why
            log(f"ABORT: {why}")

    def invoke(self, agent: Agent, setup: Setup, task: dict, prompt: str, session: str, attempt: int,
               resume: bool, tag: str | None = None) -> dict:
        cfg = self.cfg
        token = b"fake-token" if cfg.fake else auth.read_token(cfg.task_timeout_s).value.encode()
        logdir = self.run_dir / "agents" / agent.name
        logdir.mkdir(parents=True, exist_ok=True)
        stem = f"{task['id']}.{tag or attempt}"
        env = {**AGENT_ENV, "TASK_ID": task["id"], **commit_identity(agent, task), **setup.agent_env(agent, task)}
        if cfg.fake:
            kinds = {**default_fake_kinds(), **cfg.fake_plan}
            env["BENCH_FAKE_PLAN"] = json.dumps({
                "kinds": kinds, "seed": cfg.seed, "own_suite": cfg.fake_own_suite,
                "advisory_leases": setup.name == "S4", "retry_event_task": "proxy-isatty",
            })
        argv = claude_args(cfg, prompt, session, resume, setup.claude_flags(agent))
        envs = [x for k, v in env.items() for x in ("-e", f"{k}={v}")]
        cmd = ["docker", "exec", "-i", *envs, agent.container, "/opt/bench/agent_entry.sh", str(cfg.task_timeout_s), *argv]
        cpu0, t0 = agent.cpu_s(), time.monotonic()
        with open(logdir / f"{stem}.jsonl", "wb") as out, open(logdir / f"{stem}.stderr", "wb") as err:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=out, stderr=err,
                                    env={**os.environ, "DOCKER_CONTEXT": os.environ.get("DOCKER_CONTEXT", "rootless")})
            proc.stdin.write(token + b"\n")
            proc.stdin.close()
            del token
            try:
                # The container's own `timeout` fires first; this only catches a hung docker client.
                rc = proc.wait(timeout=cfg.task_timeout_s + 90)
            except subprocess.TimeoutExpired:
                proc.kill()
                rc = -9
        inv = stream.parse_stream(logdir / f"{stem}.jsonl")
        inv.update(attempt=attempt, resume=resume, exit=rc, wall_s=round(time.monotonic() - t0, 2),
                   cpu_s=round(agent.cpu_s() - cpu0, 2), started_s=round(t0 - self.t0, 2), log=f"agents/{agent.name}/{stem}.jsonl")
        inv["failed"] = rc != 0 or not inv["has_result"] or bool(inv["is_error"])
        if inv["failed"]:
            log(f"{agent.name} {task['id']}: invocation failed: exit={rc} subtype={inv['subtype']} "
                f"terminal={inv['terminal_reason']} api_status={inv['api_error_status']} errors={inv['errors'][:2]}")
        if any(e.get("status") == "rejected" for e in inv["rate_limit_events"]) and inv["failed"]:
            self.abort(f"account limit hit in {agent.name} on {task['id']}")
        return inv

    def run_task(self, agent: Agent, setup: Setup, task: dict) -> None:
        rec = self.records[task["id"]]
        rec.update(agent=agent.name, status="running", assigned_s=round(time.monotonic() - self.t0, 2))
        t = time.monotonic()
        setup.begin_task(agent, task)
        rec["phases"]["begin_s"] = round(time.monotonic() - t, 3)
        session, prompt, attempt = str(uuid.uuid4()), self.prompts[task["id"]], 0
        rec["session_id"] = session
        while True:
            log(f"{agent.name} {task['id']}: agent start (attempt {attempt})")
            inv = self.invoke(agent, setup, task, prompt, session, attempt, resume=attempt > 0)
            rec["invocations"].append(inv)
            rec["phases"]["agent_s"] = round(rec["phases"].get("agent_s", 0) + inv["wall_s"], 2)
            if inv["failed"]:
                rec["status"] = "agent_failed"
                break
            outcome = setup.accept(agent, task)
            for k, v in outcome.phases.items():
                rec["phases"][k] = round(rec["phases"].get(k, 0) + v, 3)
            if outcome.landed:
                rec.update(status="landed", landed=True, landed_sha=outcome.sha)
                log(f"{agent.name} {task['id']}: landed {str(outcome.sha)[:10]}")
                break
            rec["rejections"].append({"reason": outcome.reason, "attempt": attempt, **outcome.detail})
            log(f"{agent.name} {task['id']}: not landed: {outcome.reason} {outcome.detail.get('files', '')}")
            if outcome.feedback is None:
                rec["status"] = "rejected"
                break
            if rec["fix_rounds"] >= self.cfg.max_fix_rounds:
                rec["status"] = "rejected_budget"
                break
            rec["fix_rounds"] += 1
            prompt, attempt = outcome.feedback, attempt + 1
        rec["ended_s"] = round(time.monotonic() - self.t0, 2)
        if self.cfg.probe_resume and rec["status"] == "landed":
            # Smoke runs only: is resume usage cumulative, and is the token hidden from the Bash tool?
            probe = self.invoke(agent, setup, task, PROBE_PROMPT, session, attempt + 1, resume=True, tag="probe")
            rec["probe"] = probe

    def agent_loop(self, agent: Agent, setup: Setup) -> None:
        while not self.aborted:
            with self.queue_lock:
                if not self.queue:
                    return
                task = self.queue.popleft()
            try:
                self.run_task(agent, setup, task)
            except auth.TokenRefused as exc:
                self.records[task["id"]]["status"] = "token_refused"
                self.abort(str(exc))
            except Exception as exc:  # a harness failure is a failed run, not a failed task
                self.records[task["id"]]["status"] = "harness_error"
                self.errors.append(f"{agent.name} {task['id']}: {type(exc).__name__}: {exc}")
                log(f"HARNESS ERROR {self.errors[-1]}")
                self.abort("harness error")

    def run(self) -> int:
        cfg = self.cfg
        if self.run_dir.exists() and any(self.run_dir.iterdir()):
            raise SystemExit(f"{self.run_dir} already has content; pick a new --out")
        self.run_dir.mkdir(parents=True, exist_ok=True)
        set_log_file(self.run_dir / "harness.log")
        load_start = os.getloadavg()
        log(f"run {self.run_id}: setup={cfg.setup} tasks={[t['id'] for t in self.tasks]} agents={cfg.agents} "
            f"model={cfg.model} fake={cfg.fake} load={load_start[0]:.2f}")

        usage_before = {"skipped": "fake agent"}
        if not cfg.fake:
            auth.read_token(cfg.task_timeout_s)
            gate = usage_tool("--gate", str(cfg.usage_gate))
            log(f"usage gate: {gate.stdout.strip()} exit={gate.returncode}")
            if gate.returncode != 0:
                raise SystemExit(f"usage gate failed; not starting: {gate.stdout.strip()} {gate.stderr.strip()}")
            usage_before = usage_snapshot()
            log(f"usage before: {usage_before}")

        sandbox = Sandbox(self.run_id, self.run_dir, cfg.fake, cfg.suite_timeout_s)
        setup = SETUPS[cfg.setup](cfg, sandbox, self.run_dir)
        n_agents = 1 if setup.single_agent else cfg.agents
        started_at = time.time()
        result: dict = {}
        inspect_hits = 0
        try:
            sandbox.up()
            setup.prepare()
            (self.run_dir / "CLAUDE.md.used").write_text(setup.instructions())
            agents = []
            for i in range(1, n_agents + 1):
                name = f"agent-{i}"
                agents.append(sandbox.start_agent(name, setup.workspace_for(name), setup.mounts(name)))
            for t in self.tasks:
                self.records[t["id"]] = {"id": t["id"], "agent": None, "status": "not_started", "landed": False,
                                         "landed_sha": None, "fix_rounds": 0, "rejections": [], "invocations": [],
                                         "phases": {}}
                self.queue.append(t)
            self.t0 = time.monotonic()
            threads = [threading.Thread(target=self.agent_loop, args=(a, setup), name=a.name) for a in agents]
            for th in threads:
                th.start()
            for th in threads:
                th.join()
            run_s = time.monotonic() - self.t0
            log(f"all agents stopped after {run_s:.1f}s; scoring")
            final_sha = setup.finish()
            for a in agents:
                a.cpu_at_stop = a.cpu_s()
            agent_tests = {a.name: a.pytest_log() for a in agents}
            inspect_hits = sum("sk-ant-" in docker("inspect", a.container).stdout for a in agents)
            if hasattr(setup, "landed_tasks"):
                landed = setup.landed_tasks()
                for rec in self.records.values():
                    if rec["status"] == "landed":
                        rec["landed"] = rec["id"] in landed
                        if not rec["landed"]:
                            rec["status"] = "no_commit"
            t_score = time.monotonic()
            scored = scoring.score(self.run_dir, setup, sandbox, self.tasks, self.records, final_sha)
            scoring_s = time.monotonic() - t_score
            egress = sandbox.egress()
            usage_after = usage_snapshot() if not cfg.fake else {"skipped": "fake agent"}
            result = report.build_run(
                cfg=cfg, run_id=self.run_id, setup=setup, agents=agents, tasks=self.tasks, records=self.records,
                scored=scored, agent_tests=agent_tests, egress=egress, sandbox=sandbox, run_s=run_s, scoring_s=scoring_s,
                started_at=started_at, load_start=load_start, usage_before=usage_before, usage_after=usage_after,
                errors=self.errors, aborted=self.aborted,
                env=self.environment(cfg),
            )
        except NotImplementedError as exc:
            log(str(exc))
            return 2
        finally:
            setup.teardown()
            sandbox.down()

        result["secret_scan"] = {**report.secret_scan(self.run_dir, setup), "docker_inspect_hits": inspect_hits}
        write_json(self.run_dir / "run.json", result)
        (self.run_dir / "summary.md").write_text(report.summary(result))
        print(report.summary(result))
        if "sk-ant-" in (self.run_dir / "run.json").read_text():
            log("SECRET in run.json")
            return 1
        if result["secret_scan"]["hits"] or result["secret_scan"]["docker_inspect_hits"]:
            log(f"SECRET found and redacted in: {result['secret_scan']['files']}")
            return 1
        return 1 if self.errors or self.aborted else 0

    def environment(self, cfg: Config) -> dict:
        def image_id(name: str) -> str:
            return docker("image", "inspect", "-f", "{{.Id}}", name).stdout.strip()

        env = {"agent_image": image_id(AGENT_IMAGE), "proxy_image": image_id(PROXY_IMAGE), "allowed_hosts": list(ALLOWED_HOSTS),
               "nproc": os.cpu_count(), "git_commit_of_harness": _head()}
        if not cfg.fake:
            env.update(claude_version=CLAUDE_VERSION, claude_sha256=claude_binary_sha256())
        return env


def _head() -> str:
    p = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True)
    return p.stdout.strip()


def default_fake_kinds() -> dict[str, str]:
    return {"tty-interactive": "conflict", "print-empty-end": "conflict", "panel-title-bg": "broken"}
