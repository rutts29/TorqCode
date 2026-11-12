"""What the harness needs to know about one benchmark workload: its repo, its trunk, its test environment and
its tasks. Everything repo-specific lives here; the driver, the setups and the scorer ask, and do not know.

Two kinds, one interface:

    rich   bench/tasks and bench/tasks-heavy: a TRUNK_SHA built from the pin with the features cut out, the
           Rich agent image with its test dependencies baked in, the tree mounted at /repo for a suite.
    repo   bench/workloads/<slug>: a repo.json, trunk is the pin, one base image with the repo's venv mounted
           read-only from the volume (the layout of bench/workloads/tools/gate.py), the tree at /workspace.

Per-workload defaults the workload's own files do not carry are in bench/harness/workloads.json.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from common import CACHE_DIR, GIT_ENV, HARNESS_DIR, ROOT, git, git_out, log

DATA = Path(os.environ.get("FLEET_BENCH_DIR", "/mnt/bench/fleet-bench"))
BENCH_DIR = ROOT / "bench"
DEFAULT_DIR = BENCH_DIR / "tasks"
SETTINGS = HARNESS_DIR / "workloads.json"
RICH_IMAGE = "fleet-bench-agent:dev"
REPO_IMAGE = "fleet-bench-agent-uv:dev"
BASE_DATE = "2026-06-23T00:00:00+0000"
SUITE_TIMEOUT_FACTOR = 3  # times the gate's median -n 2 wall, so a loaded box does not read as a hang
# The tests that must not reach an agent as a proxied request: loopback servers in the suites.
NO_PROXY = "localhost,127.0.0.1,::1"

RICH_ENVIRONMENT = """\
- The environment is ready: Python 3.13, `pytest` and `black` are installed, and `rich` imports from this checkout. Nothing else is available: there is no network and no package installer, so do not try to download or install anything.
- Run tests from the repository root with `python -m pytest tests` (or a narrower path while you iterate). When you hand in, the full suite runs for you."""

REPO_ENVIRONMENT = """\
- The environment is ready: Python 3.13 and this project's locked dependencies are in `/opt/venv`, already on `PATH` and read-only. `uv` is on `PATH` and offline, so `uv run --no-sync <command>` uses that environment. There is no network and no package installer, so do not try to download, install or upgrade anything.
- Run tests from `{workdir_shown}` with `uv run --no-sync pytest <test files>`, and run the tests near your change. When you hand in, the full suite runs for you: `{verifier}`. It takes minutes, so you do not need to run all of it yourself.
- If this repository has its own instruction files (`CLAUDE.md`, `AGENTS.md`), follow their code conventions. Where they describe CI, pull requests, releases or services this environment does not have, this file wins."""


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _quarantine_file(path: Path) -> list[str]:
    return [l.strip() for l in path.read_text().splitlines() if l.strip()] if path.exists() else []


@dataclass
class Workload:
    name: str
    kind: str  # rich | repo
    dir: Path
    repo: dict
    settings: dict
    tasks_all: list[dict] = field(default_factory=list)

    # ---- identity and settings ---------------------------------------------------------------------

    @property
    def workdir(self) -> str:
        return self.repo.get("workdir", ".")

    @property
    def test_path(self) -> str:
        return self.repo.get("test_path", "tests")

    @property
    def image(self) -> str:
        return self.settings.get("image") or (RICH_IMAGE if self.kind == "rich" else REPO_IMAGE)

    @property
    def leak_target(self) -> str:
        return self.repo.get("leak_target") or self.settings["leak_target"]

    @property
    def task_timeout_s(self) -> int:
        return int(self.repo.get("task_timeout_s") or self.settings["task_timeout_s"])

    @property
    def max_turns(self) -> int:
        return int(self.repo.get("max_turns") or self.settings["max_turns"])

    @property
    def gate(self) -> dict:
        path = self.dir / "gate.json"
        return json.loads(path.read_text()) if path.exists() else {}

    @property
    def suite_timeout_s(self) -> int:
        """Read from the gate's current report when there is one: its wall times are re-measured over time."""
        median = self.gate.get("parallel_wall_median_s")
        if median:
            return max(int(self.settings.get("suite_timeout_s", 300)), math.ceil(median * SUITE_TIMEOUT_FACTOR))
        return int(self.settings.get("suite_timeout_s", 120 if self.kind == "rich" else 1200))

    @property
    def full_suite_min_items(self) -> int:
        """How many collected tests make an agent's own pytest run a full-suite run, for the test slot."""
        seen = self.gate.get("tests_seen")
        return max(200, seen // 2) if seen else int(self.settings.get("full_suite_min_items", 500))

    def quarantine(self) -> list[str]:
        """Test ids never run in landing, scoring or S3's verifier, relative to the workdir: what the gate found not
        5/5, and repo.json's quarantine_extra, tests that measure the machine. Otherwise correct landings get
        rejected at random and the setups are compared on noise."""
        extra = self.repo.get("quarantine_extra", [])
        ids = [e["node"] if isinstance(e, dict) else e for e in extra]
        return list(dict.fromkeys([*_quarantine_file(self.dir / "quarantine.txt"), *ids]))

    def describe(self) -> dict:
        """The workload's line in run.json."""
        return {"name": self.name, "kind": self.kind, "dir": str(self.dir.relative_to(ROOT) if self.dir.is_relative_to(ROOT) else self.dir),
                "url": self.repo.get("url"), "pin": self.repo.get("pin"), "workdir": self.workdir, "verifier": self.verifier_command(),
                "image": self.image, "leak_target": self.leak_target, "hubs": self.repo.get("hubs", []),
                "gate_median_wall_s": self.gate.get("parallel_wall_median_s"), "gate_tests_seen": self.gate.get("tests_seen")}

    # ---- tasks ---------------------------------------------------------------------------------------

    def load_tasks(self, ids: list[str] | None = None) -> list[dict]:
        """Task records in their fixed benchmark order."""
        tasks = [json.loads(p.read_text()) for p in self.dir.glob("*/task.json")]
        order_file = self.dir / "task_order.txt"
        if order_file.exists():  # the file is authoritative; a task.json's `order` can lag behind it
            order = order_file.read_text().split()
            tasks = [t for t in tasks if t["id"] in order]
            tasks.sort(key=lambda t: order.index(t["id"]))
        else:
            tasks.sort(key=lambda t: t["order"])
        if ids:
            known = {t["id"] for t in tasks}
            unknown = set(ids) - known
            if unknown:
                sys.exit(f"unknown task ids for {self.name}: {sorted(unknown)}; known: {sorted(known)}")
            tasks = [t for t in tasks if t["id"] in ids]
        return tasks

    def task_dir(self, task_id: str) -> Path:
        return self.dir / task_id

    def hidden_target(self, task: dict) -> str:
        """The hidden test file, relative to the repo root. task.json's path is relative to the workdir."""
        rel = task["hidden_tests"]["file"]
        return rel if self.workdir == "." else f"{self.workdir}/{rel}"

    def extra_targets(self, tasks: list[dict]) -> list[str]:
        """Hidden test files the verifier command's own test path would not collect, relative to the workdir."""
        files = sorted({t["hidden_tests"]["file"] for t in tasks})
        root = self.test_path.rstrip("/") + "/"
        return [f for f in files if not f.startswith(root)] if self.kind == "repo" else []

    def probe_labels(self) -> dict:
        """Memorisation verdict per task, where a probe has run: the covariate the plan asks for."""
        candidates = [self.dir / "memorisation" / "summary.json", ROOT / "docs" / "proof" / f"memorisation-{self.name}" / "summary.json"]
        if self.settings.get("probe_summary"):
            candidates.insert(0, ROOT / self.settings["probe_summary"])
        for path in candidates:
            if path.exists():
                results = json.loads(path.read_text()).get("results", [])
                return {"source": str(path.relative_to(ROOT)), "labels": {r["id"]: r.get("verdict") for r in results}}
        return {"source": None, "labels": {}}

    # ---- trunk ---------------------------------------------------------------------------------------

    def _trunk_cache(self) -> Path:
        return CACHE_DIR / ("trunk" if self.name == "tasks" else f"trunk-{self.name}")

    def trunk_sha(self) -> str:
        path = self.dir / "TRUNK_SHA"
        return path.read_text().strip() if path.exists() else self.repo["pin"]

    def _build_trunk(self, cache: Path) -> None:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        log(f"trunk: building {self.name} from its pin (first run only)")
        if self.kind == "rich":
            cmd = [str(self.dir / "build_trunk.sh"), str(ROOT / ".work" / "rich-upstream"), str(cache)]
        else:
            cmd = [str(BENCH_DIR / "workloads" / "tools" / "build_trunk.sh"), self.name, str(cache)]
        subprocess.run(cmd, check=True, capture_output=True, env={**os.environ, "FLEET_BENCH_DIR": str(DATA)})

    def base_commit(self) -> tuple[Path, str]:
        """The commit agents start from: the workload's trunk tree as a commit with no parents.

        Rich's TRUNK_SHA has a parent, the upstream pin, whose tree contains all the solutions, and a new
        workload's pin has upstream's whole history: `git show HEAD~1` must have nothing to give. So agents get
        the same tree with no history behind it, under a neutral message. The result is deterministic.
        """
        cache = self._trunk_cache()
        sha = self.trunk_sha()
        if not cache.exists():
            self._build_trunk(cache)
        if git_out(cache, "rev-parse", "HEAD") != sha:
            raise RuntimeError(f"{cache} is not at the trunk commit {sha}")
        tree = git_out(cache, "rev-parse", f"{sha}^{{tree}}")
        base = git(cache, "commit-tree", tree, "-m", "Initial commit",
                   env={"GIT_AUTHOR_DATE": BASE_DATE, "GIT_COMMITTER_DATE": BASE_DATE}).stdout.strip()
        return cache, base

    def tracked_files(self, repo: Path, sha: str) -> set[str]:
        return set(git_out(repo, "ls-tree", "-r", "--name-only", sha).splitlines())

    # ---- instructions --------------------------------------------------------------------------------

    def environment_text(self) -> str:
        if self.kind == "rich":
            return RICH_ENVIRONMENT
        shown = "the repository root" if self.workdir == "." else f"`{self.workdir}`"
        return REPO_ENVIRONMENT.format(workdir_shown=shown, verifier=self.verifier_command())

    # ---- agent containers ----------------------------------------------------------------------------

    def agent_mounts(self) -> list[tuple[str, str, str]]:
        """What a repo's agent gets besides its workspace. The wheel cache is not mounted: uv takes a lock file
        in its cache directory and refuses a read-only one, and with the venv synced nothing needs a wheel."""
        return [] if self.kind == "rich" else [(str(self.venv_dir()), "/opt/venv", "ro")]

    def venv_dir(self) -> Path:
        return DATA / self.name / "venv"

    def agent_env(self) -> dict:
        if self.kind == "rich":
            return {}
        return {**self.repo_env(), "HOME": "/root", "NO_PROXY": NO_PROXY, "no_proxy": NO_PROXY,
                "PYTHONPATH": "/opt/bench/py", "BENCH_FULL_SUITE_MIN_ITEMS": str(self.full_suite_min_items)}

    def repo_env(self) -> dict:
        """The gate's environment: no provider keys and no tracing variables, because nothing reaches a
        container unless it is listed here."""
        return {"TZ": "UTC", "LANG": "C.UTF-8", "PYTHONHASHSEED": "0", "TERM": "dumb",
                "UV_OFFLINE": "1", "UV_NO_SYNC": "1", "UV_CACHE_DIR": "/tmp/uv-cache",
                "UV_PROJECT_ENVIRONMENT": "/opt/venv", "VIRTUAL_ENV": "/opt/venv",
                "PATH": "/opt/venv/bin:/usr/local/bin:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin",
                **self.repo.get("env", {})}

    def scan_command(self, *excludes: str) -> str:
        """The leak scan of an agent container: no copy of the target package outside the workspace."""
        ex = " ".join(f"--exclude {shlex.quote(e)}" for e in excludes)
        return f"python /opt/bench/scan_rich.py / --package {shlex.quote(self.leak_target)} {ex}".strip()

    # ---- test suites ---------------------------------------------------------------------------------

    def verifier_command(self) -> str:
        return self.repo.get("verifier") or "python -m pytest tests"

    def own_suite_command(self) -> str:
        """An agent's own run of the whole suite, for the fake agent."""
        if self.kind == "rich":
            return "python -m pytest tests -q -p no:cacheprovider"
        return f"cd /workspace/{self.workdir} && {self.verifier_command()} {self.repo['parallel_args']} -q -p no:cacheprovider"

    def suite_env(self, fake_label: str | None) -> dict:
        if self.kind == "rich":
            env = {"TERM": "unknown", "PYTHONDONTWRITEBYTECODE": "1", "HOME": "/root"}
        else:
            env = {**self.repo_env(), "HOME": "/tmp/home", "PYTHONDONTWRITEBYTECODE": "1"}
        if fake_label is not None:  # fake runs only: lets an injected flaky test know which run it is in
            env["BENCH_SUITE_LABEL"] = fake_label
        return env

    def suite_mounts(self, tree: Path) -> list[str]:
        if self.kind == "rich":
            return ["-v", f"{tree}:/repo"]
        return ["-v", f"{tree}:/workspace", "-v", f"{self.venv_dir()}:/opt/venv:ro"]

    def suite_cwd(self) -> str:
        return "/repo" if self.kind == "rich" else f"/workspace/{self.workdir}".removesuffix("/.")

    def suite_script(self, timeout_s: int, nodes: tuple[str, ...], extra_targets: tuple[str, ...]) -> str:
        """The shell script of one test run. `nodes` narrows it to those test ids, serially."""
        des = "" if nodes else " ".join(f"--deselect {shlex.quote(q)}" for q in self.quarantine())
        if self.kind == "rich":
            flags = "-p no:cacheprovider --color=no -q --junitxml=/out/junit.xml"
            targets = " ".join(shlex.quote(n) for n in nodes) or "tests"
            cmd = " ".join(f"python -m pytest {flags} {des} {targets}".split())
            return (f"timeout --kill-after=5 {timeout_s} {cmd} </dev/null >/out/pytest.log 2>&1; rc=$?; "
                    "cp /sys/fs/cgroup/cpu.stat /out/cpu.stat; exit $rc")
        flags = "-q -o junit_family=xunit1 --junitxml=/out/junit.xml -p no:cacheprovider"
        cmd = self.verifier_command()
        if nodes:
            cmd = cmd.replace(self.test_path, " ".join(shlex.quote(n) for n in nodes), 1)
            flags = f"{self.repo['serial_args']} {flags}"
        else:
            extra = " ".join(shlex.quote(t) for t in extra_targets)
            flags = f"{self.repo['parallel_args']} {flags} {des} {extra}".strip()
        return (f"mkdir -p /tmp/home; timeout --kill-after=5 {timeout_s} {cmd} {flags} </dev/null >/out/pytest.log 2>&1; rc=$?; "
                "cat /sys/fs/cgroup/memory.peak >/out/memory.peak 2>/dev/null; cp /sys/fs/cgroup/cpu.stat /out/cpu.stat; exit $rc")

    def prepare_suite_tree(self, tree: Path, scratch: Path) -> Path:
        """The tree one suite runs in. Tests in the new repos call `git rev-parse`, and a worktree's `.git` is a
        file naming a host path, so they get what the gate gives them: a copy that is a one-commit repo."""
        if self.kind == "rich":
            return tree
        shutil.rmtree(scratch, ignore_errors=True)
        scratch.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(tree, scratch, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        env = {**os.environ, **GIT_ENV}
        for cmd in (["init", "-q", "-b", "main"], ["add", "-A", "-f"], ["commit", "-q", "--no-verify", "-m", "Suite tree"]):
            subprocess.run(["git", *cmd], cwd=scratch, check=True, capture_output=True, env=env)
        return scratch

    def parse_junit(self, junit: Path) -> dict:
        """node id -> (outcome, detail). Each kind's node ids are what its validation recorded in task.json."""
        if self.kind == "rich":
            return _load_module("check_junit", BENCH_DIR / "tasks" / "check_junit.py").load(str(junit))
        return _load_module("workload_gate", BENCH_DIR / "workloads" / "tools" / "gate.py").outcomes_detail(junit)

    # ---- the fake agent ------------------------------------------------------------------------------

    def fake_test_dir(self) -> str:
        return self.test_path if self.workdir == "." else f"{self.workdir}/{self.test_path}"

    def fake_conflict_file(self) -> str | None:
        """The file the fake agent's `conflict` kind prepends a line to: Rich's console.py, else the workload's first hub file."""
        if self.kind == "rich":
            return "rich/console.py"
        return (self.repo.get("hubs") or [None])[0]

    def fake_kinds(self) -> dict[str, str]:
        """The conflict and broken kinds edit Rich's own files, so the default plan exists only for bench/tasks."""
        if self.name == "tasks":
            return {"tty-interactive": "conflict", "print-empty-end": "conflict", "panel-title-bg": "broken"}
        return {}

    # ---- S3: the verifier ----------------------------------------------------------------------------

    def fleet_config(self) -> dict:
        """fleetd's configuration for this workload's verifier. A repo has its own image (Python 3.13, git, uv, no
        pytest of its own) and /deps built from its venv on the volume by verifier/repo/build-deps.sh."""
        if self.kind == "rich":
            return {}
        root = "" if self.workdir == "." else f"{self.workdir}/"
        return {"test_paths": [f"{root}{self.test_path}"], "verifier_tag": "repo", "verifier_dir": str(ROOT / "verifier" / "repo"),
                "verify_memory": "3g", "verify_timeout": f"{max(900, self.suite_timeout_s * 2)}s"}

    def verifier_overlay(self) -> dict:
        """What verifier/repo/build_deps.py needs: where the venv is and the verifier command's own options."""
        args = shlex.split(self.verifier_command())
        args = args[args.index("pytest") + 1:]  # `uv run --no-sync pytest tests ...`: the options after the program
        args = [a for a in args if a != self.test_path]
        env = {k: v for k, v in self.repo_env().items() if k not in ("PATH", "UV_CACHE_DIR", "VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT")}
        return {"slug": self.name, "venv": str(self.venv_dir()), "workdir": self.workdir, "env": env,
                "pytest_args": [*args, *shlex.split(self.repo.get("parallel_args", "")), *[x for q in self.quarantine() for x in ("--deselect", q)]]}

    def verifier_deps_name(self) -> str:
        """One shared /deps per workload and overlay, so a new quarantine list never meets an old /deps."""
        if self.kind == "rich":
            return "verifier-deps" if self.name == "tasks" else f"verifier-deps-{self.name}"
        h = hashlib.sha256(json.dumps(self.verifier_overlay(), sort_keys=True).encode())
        h.update((ROOT / "verifier" / "repo" / "build_deps.py").read_bytes())
        return f"verifier-deps-{self.name}-{h.hexdigest()[:12]}"

    def fleetd_env(self, run_dir: Path) -> dict:
        """fleetd runs build-deps.sh with its own environment, which is how the script learns the workload."""
        if self.kind == "rich":
            return {}
        path = run_dir / "verifier-overlay.json"
        path.write_text(json.dumps(self.verifier_overlay(), indent=1) + "\n")
        return {"FLEET_VERIFIER_OVERLAY": str(path)}


def _settings() -> dict:
    return json.loads(SETTINGS.read_text())


def load(path: Path | str | None = None) -> Workload:
    d = Path(path).resolve() if path else DEFAULT_DIR
    if not d.is_dir():
        sys.exit(f"--workload: no such directory: {d}")
    repo_json = d / "repo.json"
    name = d.name
    settings = _settings().get(name, {})
    if repo_json.exists():
        repo = json.loads(repo_json.read_text())
        name = repo.get("slug", name)
        settings = _settings().get(name, settings)
        kind = "repo"
        missing = [k for k in ("clone", "pin", "workdir", "verifier", "parallel_args", "serial_args") if k not in repo]
        if missing:
            sys.exit(f"{repo_json} lacks {missing}")
    elif (d / "TRUNK_SHA").exists():
        kind = "rich"
        pin = re.search(r"^PIN=(\w+)", (d / "build_trunk.sh").read_text(), re.M).group(1)
        repo = {"slug": name, "clone": str(ROOT / ".work" / "rich-upstream"), "pin": pin, "url": "https://github.com/Textualize/rich",
                "workdir": ".", "verifier": "python -m pytest tests", "hubs": ["rich/console.py"], "package_roots": ["."]}
    else:
        sys.exit(f"--workload {d}: neither repo.json nor TRUNK_SHA is there")
    missing = [k for k in ("leak_target", "task_timeout_s", "max_turns") if k not in settings and k not in repo]
    if missing:
        sys.exit(f"{SETTINGS} has no {missing} for workload {name!r}")
    return Workload(name=name, kind=kind, dir=d, repo=repo, settings=settings)
