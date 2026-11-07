"""The coordination setups. Each one answers the same small interface, so the driver, the accounting
and the scorer are identical everywhere and a setup can only differ in what it is meant to compare.

    prepare     create the trunk and whatever the setup shares between agents
    instructions / workspace_for / mounts / claude_flags   what an agent gets
    begin_task  put the agent's workspace at the task's starting point
    accept      take a finished task: land it, or return feedback for the same session
    finish      return the final trunk SHA when every agent has stopped
    teardown    release anything prepare created

S3 (fleet) implements the same methods, in s3.py.
"""
from __future__ import annotations

import abc
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from common import HARNESS_DIR, Config, git, git_out, log
from sandbox import Agent, Sandbox

ORIGIN_MAIN = "refs/remotes/origin/main"
FEEDBACK_TAIL_CHARS = 4000
MAX_FAILED_LISTED = 25
# Claude Code loads this beside whatever CLAUDE.md the repo ships, and upstream's own file stays verbatim.
INSTRUCTIONS_FILE = "CLAUDE.local.md"
EXCLUDES = f"/{INSTRUCTIONS_FILE}\n/.claude/\n"


class Fifo:
    """Strict first-come-first-served mutual exclusion. A plain Lock does not promise the order."""

    def __init__(self) -> None:
        self._mutex = threading.Lock()
        self._waiters: deque[threading.Event] = deque()

    def enter(self) -> None:
        me = threading.Event()
        with self._mutex:
            self._waiters.append(me)
            if self._waiters[0] is me:
                me.set()
        me.wait()

    def leave(self) -> None:
        with self._mutex:
            self._waiters.popleft()
            if self._waiters:
                self._waiters[0].set()


@dataclass
class Outcome:
    """What accept() decided. feedback=None means no more work for this session."""

    landed: bool = False
    sha: str | None = None
    reason: str | None = None  # why it was not landed: conflict, red_suite, no_commits, ...
    detail: dict = field(default_factory=dict)
    feedback: str | None = None
    phases: dict = field(default_factory=dict)
    in_session: list[dict] = field(default_factory=list)  # rejections the agent already dealt with in its session (S3)


class Setup(abc.ABC):
    name = "?"
    single_agent = False

    def __init__(self, cfg: Config, sandbox: Sandbox, run_dir: Path) -> None:
        self.cfg, self.sandbox, self.run_dir = cfg, sandbox, run_dir
        self.trunk = run_dir / "trunk.git"
        self.base_sha = ""
        self.trunk_commits: list[dict] = []  # sha, task, landing order
        self.landing_reruns: list[dict] = []  # each failed landing suite that got its second run

    def prepare(self) -> None:
        cache, self.base_sha = self.cfg.workload.base_commit()
        git(self.run_dir, "init", "-q", "--bare", "-b", "main", "trunk.git")
        git(self.trunk, "fetch", "-q", str(cache), f"{self.base_sha}:refs/heads/main")
        if git_out(self.trunk, "rev-list", "--count", "main") != "1":
            raise RuntimeError("the agents' trunk must have no history")
        if self.cfg.union_changelog:
            (self.trunk / "info").mkdir(exist_ok=True)
            (self.trunk / "info" / "attributes").write_text("CHANGELOG.md merge=union\n")

    def instructions(self) -> str:
        """The harness's instructions file: one common text, one delimited section that differs per setup."""
        common = (HARNESS_DIR / "instructions" / "common.md").read_text().rstrip().format(environment=self.cfg.workload.environment_text())
        section = (HARNESS_DIR / "instructions" / f"{self.name}.md").read_text().rstrip()
        return (f"{common}\n\n<!-- BEGIN SETUP-SPECIFIC: how to hand in work -->\n"
                f"## How to hand in work\n\n{section}\n<!-- END SETUP-SPECIFIC -->\n")

    def _new_workspace(self, path: Path) -> None:
        """A clone made by the harness before any agent has touched it: safe to use host git here."""
        path.parent.mkdir(parents=True, exist_ok=True)
        # --no-hardlinks: a local clone shares object files with trunk.git by default, and the agent is the
        # owner of those files inside its container.
        git(path.parent, "clone", "-q", "--no-hardlinks", "--branch", "main", str(self.trunk), path.name)
        git(path, "remote", "set-url", "origin", "/nonexistent/no-remote")
        (path / INSTRUCTIONS_FILE).write_text(self.instructions())
        (path / ".git" / "info" / "exclude").write_text(EXCLUDES)
        if self.cfg.union_changelog:
            (path / ".git" / "info" / "attributes").write_text("CHANGELOG.md merge=union\n")

    @abc.abstractmethod
    def workspace_for(self, agent_name: str) -> Path: ...

    def mounts(self, agent_name: str) -> list[tuple[str, str, str]]:
        return []

    def claude_flags(self, agent: Agent) -> list[str]:
        """Extra `claude -p` flags. S3 adds its MCP config and hook settings here."""
        return []

    def agent_env(self, agent: Agent, task: dict) -> dict:
        return {}

    def begin_task(self, agent: Agent, task: dict) -> None:
        pass

    @abc.abstractmethod
    def accept(self, agent: Agent, task: dict) -> Outcome: ...

    @abc.abstractmethod
    def finish(self) -> str: ...

    def invocation_timeout(self) -> int:
        """Seconds one agent invocation may run."""
        return self.cfg.task_timeout_s

    def after_failure(self, agent: Agent, task: dict) -> Outcome | None:
        """A session died. Did its work land anyway? Only S3 lands inside a session."""
        return None

    def end_task(self, agent: Agent, task: dict) -> None:
        """A task is over, however it ended."""

    def teardown(self) -> None:
        pass

    def extras(self) -> dict:
        return {}

    def landing_flaky(self) -> list[dict]:
        """Tests that failed one landing run and passed the next, in run.json's `flaky` shape."""
        return [{"test": node, "at": r["at"], "stage": "landing", "failed_runs": 1, "passed_on_rerun": 1}
                for r in self.landing_reruns if r["rerun_passed"] for node in r["failed"]]

    def secrets(self) -> list[bytes]:
        """Values besides the login token that must not appear in any output."""
        return []


class LaneSetup(Setup):
    """Per-agent clone + per-task branch + one FIFO landing lane: rebase, test the rebased commit,
    fast-forward trunk. S0, S2 and S4 share this code on purpose: the setups differ in concurrency
    and in instructions and leases, never in how a landing behaves."""

    def __init__(self, *a) -> None:
        super().__init__(*a)
        self.lane = Fifo()
        self.landing = self.run_dir / "landing"
        self.attempts = 0

    def prepare(self) -> None:
        super().prepare()
        git(self.trunk, "worktree", "add", "-q", "--detach", str(self.landing), "main")

    def workspace_for(self, agent_name: str) -> Path:
        path = self.run_dir / "ws" / agent_name
        self._new_workspace(path)
        return path

    def sync_origin(self, agent: Agent) -> str:
        """Bring the agent's origin/main up to date. Bytes go over stdin; no host git in its repo."""
        tip = git_out(self.trunk, "rev-parse", "main")
        if tip == self.base_sha:
            return tip
        bundle = self.run_dir / "tmp" / f"{agent.name}-trunk.bundle"
        bundle.parent.mkdir(exist_ok=True)
        git(self.trunk, "bundle", "create", "-q", str(bundle), "main", f"^{self.base_sha}")
        agent.sh(f"cat >/tmp/t.bundle && git fetch -q --force /tmp/t.bundle main:{ORIGIN_MAIN}; rc=$?; "
                 "rm -f /tmp/t.bundle; exit $rc", stdin_path=bundle)
        bundle.unlink()
        return tip

    def begin_task(self, agent: Agent, task: dict) -> None:
        self.sync_origin(agent)
        agent.sh(f"git checkout -q -f -B task/{task['id']} {ORIGIN_MAIN} && git clean -fdq")

    def _hand_over(self, agent: Agent, task: dict) -> tuple[str | None, str | None]:
        """Commit what the agent left uncommitted, then move its branch to the harness as a bundle.
        Returns (ref, None), or (None, reason) when there is nothing that can be landed."""
        env = {"TASK_ID": task["id"], **commit_identity(agent, task)}
        state = agent.sh(
            'if [ -d .git/rebase-merge ] || [ -d .git/rebase-apply ] || [ -f .git/MERGE_HEAD ]; then exit 3; fi\n'
            'git add -A && { git diff --cached --quiet || git commit -q -m "$TASK_ID: work left uncommitted"; }\n'
            f'git rev-list --count {ORIGIN_MAIN}..HEAD',
            env=env, check=False)
        if state.returncode == 3:
            return None, "unfinished_rebase"
        if state.returncode != 0:
            return None, "workspace_error"
        if state.stdout.strip() == "0":
            return None, "no_commits"
        bundle = self.run_dir / "tmp" / f"{agent.name}-{task['id']}.bundle"
        bundle.parent.mkdir(exist_ok=True)
        ok = agent.sh(f"git bundle create -q - HEAD ^{ORIGIN_MAIN}", stdout_path=bundle, check=False)
        if ok.returncode != 0:
            return None, "bundle_error"
        ref = f"refs/agents/{agent.name}/{task['id']}"
        fetched = git(self.trunk, "fetch", "-q", "--force", str(bundle), f"HEAD:{ref}", check=False)
        bundle.unlink()
        return (ref, None) if fetched.returncode == 0 else (None, "bundle_error")

    def accept(self, agent: Agent, task: dict) -> Outcome:
        t_hand = time.monotonic()
        ref, why = self._hand_over(agent, task)
        phases = {"hand_over_s": time.monotonic() - t_hand}
        if ref is None:
            self.sync_origin(agent)
            return Outcome(reason=why, phases=phases, feedback=FEEDBACK[why].format(tip=self._tip_short()))
        t_arrive = time.monotonic()
        self.lane.enter()
        try:
            phases["lane_wait_s"] = time.monotonic() - t_arrive
            self.attempts += 1
            outcome = self._land(ref, task, phases)
        finally:
            self.lane.leave()
        outcome.phases = phases
        if not outcome.landed:
            self.sync_origin(agent)
        return outcome

    def _land(self, ref: str, task: dict, phases: dict) -> Outcome:
        wt = self.landing
        old = git_out(self.trunk, "rev-parse", "main")
        t = time.monotonic()
        git(wt, "reset", "-q", "--hard")
        git(wt, "clean", "-qfdx")
        base = git(self.trunk, "merge-base", "main", ref, check=False)
        if base.returncode != 0:
            return Outcome(reason="no_merge_base", feedback=FEEDBACK["no_merge_base"].format(tip=old[:10]))
        # Squash first, as a squash merge would: one trunk commit per task, and an agent's messy
        # intermediate commits cannot cause conflicts its final state does not have.
        git(wt, "checkout", "-q", "--detach", ref)
        git(wt, "reset", "-q", "--soft", base.stdout.strip())
        git(wt, "rm", "-q", "--cached", "--ignore-unmatch", INSTRUCTIONS_FILE)
        if git(wt, "diff", "--cached", "--quiet", check=False).returncode == 0:
            return Outcome(reason="no_commits", feedback=FEEDBACK["no_commits"].format(tip=old[:10]))
        git(wt, "commit", "-q", "--no-verify", "-m", f"{task['id']}: {task['title']}")
        rebased = git(wt, "rebase", "-q", "main", check=False)
        phases["rebase_s"] = time.monotonic() - t
        if rebased.returncode != 0:
            files = git_out(wt, "diff", "--name-only", "--diff-filter=U").split()
            git(wt, "rebase", "--abort", check=False)
            return Outcome(reason="conflict", detail={"files": files},
                           feedback=FEEDBACK["conflict"].format(tip=old[:10], files=", ".join(files)))
        new = git_out(wt, "rev-parse", "HEAD")
        label = f"land-{task['id']}"
        suite = self.sandbox.run_suite(wt, label)
        phases["suite_wait_s"], phases["suite_s"] = suite.slot_wait_s, suite.wall_s
        phases["suite_cpu_s"] = suite.cpu_s
        git(wt, "reset", "-q", "--hard")
        git(wt, "clean", "-qfdx")
        if not suite.passed:
            # The same rule as fleet's queue: one full-suite rerun before a failure counts, so every setup pays
            # the same for a flaky test. These setups have no static checks, so every failure gets it. The lane
            # stays held, as fleet's does. A rejection counts only after the second failure.
            first = suite
            suite = self.sandbox.run_suite(wt, f"{label}-rerun")
            phases["suite_wait_s"] += suite.slot_wait_s
            phases["suite_s"] += suite.wall_s
            phases["suite_cpu_s"] += suite.cpu_s
            git(wt, "reset", "-q", "--hard")
            git(wt, "clean", "-qfdx")
            self.landing_reruns.append({"task": task["id"], "at": label, "first_exit": first.exit, "failed": first.failed_nodes()[:50],
                                        "failed_count": len(first.failed_nodes()), "rerun_exit": suite.exit, "rerun_passed": suite.passed})
        if not suite.passed:
            failed = suite.failed_nodes()
            listed = "\n".join(f"- {n}" for n in failed[:MAX_FAILED_LISTED])
            more = f"\n(and {len(failed) - MAX_FAILED_LISTED} more)" if len(failed) > MAX_FAILED_LISTED else ""
            return Outcome(reason="red_suite", detail={"failed": failed, "exit": suite.exit},
                           feedback=FEEDBACK["red_suite"].format(
                               tip=old[:10], listed=listed + more, tail=suite.log_tail[-FEEDBACK_TAIL_CHARS:]))
        # The compare-and-swap: trunk moves from the commit we rebased onto to the commit we tested.
        git(self.trunk, "update-ref", "refs/heads/main", new, old)
        self.trunk_commits.append({"sha": new, "task": task["id"], "order": len(self.trunk_commits) + 1})
        return Outcome(landed=True, sha=new)

    def _tip_short(self) -> str:
        return git_out(self.trunk, "rev-parse", "--short=10", "main")

    def finish(self) -> str:
        return git_out(self.trunk, "rev-parse", "main")


def commit_identity(agent: Agent, task: dict) -> dict:
    """Commits made during a task carry its id in the author email, which is how S1, with one shared
    branch and no landing step, can tell whose commit is whose."""
    who = f"{agent.name}"
    mail = f"{task['id']}@fleet.invalid"
    return {"GIT_AUTHOR_NAME": who, "GIT_AUTHOR_EMAIL": mail, "GIT_COMMITTER_NAME": who, "GIT_COMMITTER_EMAIL": mail}


# Identical wording in every setup that lands. These strings are part of the benchmark.
FEEDBACK = {
    "conflict": (
        "Your work could not be merged: rebasing it onto the latest trunk conflicts in these files: {files}. "
        "`origin/main` is now at {tip}. Rebase your branch onto `origin/main`, resolve the conflicts keeping "
        "both sides' intent, make sure the tests pass, commit, and end your turn."
    ),
    "red_suite": (
        "The full test suite failed on your work rebased onto the latest trunk. `origin/main` is now at {tip}. "
        "Failing tests:\n{listed}\n\nEnd of the pytest output:\n```\n{tail}\n```\n"
        "Rebase your branch onto `origin/main`, fix this, make sure the tests pass, commit, and end your turn."
    ),
    "no_commits": (
        "Your branch has no changes compared to trunk, so there was nothing to merge. `origin/main` is at {tip}. "
        "If the task is not finished, finish it; commit your work and end your turn."
    ),
    "unfinished_rebase": (
        "Your workspace is in the middle of a rebase or merge, so your work could not be handed in. `origin/main` "
        "is at {tip}. Finish or abort it, make sure your branch contains your work, commit, and end your turn."
    ),
    "no_merge_base": (
        "Your branch has no history in common with trunk, so it could not be merged. `origin/main` is at {tip}. "
        "Move your work onto a branch created from `origin/main`, commit, and end your turn."
    ),
    "bundle_error": (
        "Your branch could not be read from your workspace. `origin/main` is at {tip}. Make sure your branch "
        "descends from `origin/main` and `git status` is clean, commit, and end your turn."
    ),
    "workspace_error": (
        "Your work could not be committed from your workspace: `git add` or `git commit` failed. `origin/main` is "
        "at {tip}. Make sure `git status` is healthy, commit your work, and end your turn."
    ),
}


class S0Serial(LaneSetup):
    name = "S0"
    single_agent = True


class S2GitHub(LaneSetup):
    name = "S2"


class S4FifoLeases(LaneSetup):
    name = "S4"

    @property
    def shared(self) -> Path:
        return self.run_dir / "shared"

    def prepare(self) -> None:
        super().prepare()
        self.shared.mkdir()
        (self.shared / "leases.txt").write_text("# advisory lease log: acquire|release <task> <path>\n")

    def mounts(self, agent_name: str) -> list[tuple[str, str, str]]:
        return [(str(self.shared), "/shared", "rw")]

    def extras(self) -> dict:
        lines = [l.split() for l in (self.shared / "leases.txt").read_text().splitlines() if l.strip() and l[0] != "#"]
        return {"lease_log_lines": len(lines),
                "acquired": sorted({(l[1], l[2]) for l in lines if len(l) >= 3 and l[0] == "acquire"})}


class S1SameBranch(Setup):
    """Four agents, one checkout, one branch, nothing else. A reference for what goes wrong."""

    name = "S1"

    def workspace_for(self, agent_name: str) -> Path:
        path = self.run_dir / "ws" / "shared"
        if not path.exists():
            self._new_workspace(path)
        return path

    def accept(self, agent: Agent, task: dict) -> Outcome:
        # No gate. Whether the task "landed" is decided from the branch after the run: see finish().
        return Outcome(landed=True, reason=None, detail={"provisional": True})

    def finish(self) -> str:
        """Commit what was left in the checkout and make the shared branch the trunk."""
        agent = self.sandbox.agents[0]
        agent.sh('git add -A && { git diff --cached --quiet || git commit -q -m "uncommitted leftovers"; }',
                 env={"GIT_AUTHOR_NAME": "harness", "GIT_AUTHOR_EMAIL": "leftovers@fleet.invalid",
                      "GIT_COMMITTER_NAME": "harness", "GIT_COMMITTER_EMAIL": "leftovers@fleet.invalid"},
                 check=False)
        tip = agent.sh("git rev-parse HEAD").stdout.strip()
        if tip != self.base_sha:
            bundle = self.run_dir / "tmp" / "s1-final.bundle"
            bundle.parent.mkdir(exist_ok=True)
            agent.sh(f"git bundle create -q - HEAD ^{self.base_sha}", stdout_path=bundle)
            git(self.trunk, "fetch", "-q", "--force", str(bundle), "HEAD:refs/heads/main")
            bundle.unlink()
        log_lines = git_out(self.trunk, "log", "--first-parent", "--reverse", "--format=%H %ae", "main",
                            f"^{self.base_sha}").splitlines()
        for i, line in enumerate(log_lines, 1):
            sha, mail = line.split()
            self.trunk_commits.append({"sha": sha, "task": mail.split("@")[0], "order": i})
        return git_out(self.trunk, "rev-parse", "main")

    def landed_tasks(self) -> set[str]:
        return {c["task"] for c in self.trunk_commits}


# S3 adds itself: bench/harness/s3.py.
SETUPS: dict[str, type[Setup]] = {"S0": S0Serial, "S1": S1SameBranch, "S2": S2GitHub, "S4": S4FifoLeases}
