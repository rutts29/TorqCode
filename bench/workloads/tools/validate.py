#!/usr/bin/env python3
"""Validate a workload. Every check is an assertion; any failure exits 1.

  1. trunk builds reproducibly and equals TRUNK_SHA
  2. trunk's full verifier suite is green, with quarantine.txt deselected
  3. no feature token from any task is on trunk
  4. every hidden test is real (check_tests) and relies on nothing unstated (check_interface)
  5. on trunk every hidden test fails, for its stated reason, and an import failure is accepted only for
     a name the prompt tells the agent to build
  6. each solution alone: its own hidden tests pass, every other task's still fail, the full suite is green
  7. all solutions in forward, reverse and a seeded shuffled order: all apply, same tree, full suite green
  8. the overlap structure holds (overlap --check), and each solution is 60-400 lines

A check that failed on test failures gets one full rerun, from a fresh tree, as a landing does in
every setup: both runs are in the transcript, a second failure is a real failure, and the checks that
passed on a rerun are listed at the end. Checks that do not depend on a test run are never rerun.

usage: validate.py <repo> [--quick] [--neighbours] [--only id,id]
--quick runs hidden tests only (steps 6-7 without the full suite) and is for authoring; a transcript
for the record comes from a run without it. Run with one suite at a time on the box.
--neighbours adds to quick mode's step 6 the existing test files that import a module the solution
changes, or are named after one, so a reference that breaks its neighbours is caught while authoring.
"""
import argparse
import ast
import json
import pathlib
import random
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import gate

WRONG_REASON = re.compile(r"ImportError|ModuleNotFoundError|NameError|fixture '.*' not found|SyntaxError|IndentationError")
fails = 0


def check(desc: str, ok: bool, detail: str = "") -> bool:
    global fails
    print(f"{'PASS' if ok else 'FAIL'}  {desc}", flush=True)
    if detail and not ok:
        print(detail)
    if not ok:
        fails += 1
    return ok


def missing_feature_ok(task: dict, detail: str) -> bool:
    allowed = " ".join(task["interface_stated_in_prompt"]) + " " + " ".join(task["missing_modules_allowed_on_trunk"])
    names = re.findall(r"No module named '([\w.]+)'", detail) + re.findall(r"cannot import name '(\w+)' from", detail)
    return bool(names) and all(re.search(rf"\b{re.escape(n)}\b", allowed) for n in names)


def apply_patch(ws: pathlib.Path, patch: pathlib.Path) -> bool:
    return subprocess.run(["git", "apply", "--whitespace=nowarn", str(patch)], cwd=ws, capture_output=True).returncode == 0


def tree_hash(ws: pathlib.Path) -> str:
    subprocess.run(["git", "add", "-A", "-f"], cwd=ws, check=True)
    return subprocess.run(["git", "write-tree"], cwd=ws, check=True, capture_output=True, text=True).stdout.strip()


def neighbour_tests(cfg: dict, ws: pathlib.Path, changed: list[str]) -> list[str]:
    """Existing test files, relative to the workdir, that import a changed module or are named after one."""
    roots = cfg.get("package_roots", ["."])
    modules, stems = set(), set()
    for path in changed:
        if path.endswith(".py"):
            stems.add(pathlib.Path(path).stem)
            for root in roots:
                prefix = "" if root in ("", ".") else root.rstrip("/") + "/"
                if path.startswith(prefix):
                    mod = path[len(prefix) : -3].replace("/", ".")
                    if mod.endswith(".__init__"):
                        continue  # importing a package says nothing about what uses this change
                    modules.add(mod)
    workdir = ws / cfg["workdir"]
    found = []
    for test in sorted((workdir / cfg.get("test_path", "tests")).rglob("test_*.py")):
        if test.name.startswith("test_hidden_"):
            continue
        named = any(test.stem == f"test_{stem}" or test.stem.startswith(f"test_{stem}_") for stem in stems if stem != "__init__")
        imported = False
        if not named:
            try:
                tree = ast.parse(test.read_text())
            except (SyntaxError, UnicodeDecodeError):
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                    imported = imported or node.module in modules or any(f"{node.module}.{a.name}" in modules for a in node.names)
                elif isinstance(node, ast.Import):
                    imported = imported or any(a.name in modules for a in node.names)
        if named or imported:
            found.append(str(test.relative_to(workdir)))
    return found


def suite(cfg: dict, ws: pathlib.Path, out: pathlib.Path, label: str, paths: list[str] | None, deselect: list[str], parallel: bool = False) -> dict:
    """Run the verifier command, or only `paths` of it. Returns node -> (state, detail)."""
    xml = out / f"{label}.xml"
    xml.unlink(missing_ok=True)
    args = f"{cfg['parallel_args']} -q -o junit_family=xunit1 --junitxml=/out/{label}.xml -p no:cacheprovider"
    cmd = cfg["verifier"]
    if paths is not None:
        # The verifier's own options, with its test path replaced by these files.
        cmd = cmd.replace(cfg.get("test_path", "tests"), " ".join(paths), 1)
        if not parallel:
            args = args.replace(cfg["parallel_args"], cfg["serial_args"])
    des = " ".join(f"--deselect '{d}'" for d in deselect)
    timeout = 15 * 60 if paths is not None else gate.RUN_TIMEOUT_S
    p = gate.exec_in(cfg, ws, f"{cmd} {args} {des} >/out/{label}.log 2>&1", out=out, timeout=timeout, report=f"/out/{label}.xml")
    if p.returncode == gate.EXIT_STALLED:
        print(f"  {label}: pytest wrote its report but did not exit; ended it after {gate.GRACE_S}s and used the report")
    elif p.returncode == gate.EXIT_TIMEOUT:
        print(f"  {label}: hit the {timeout}s hard timeout")
    if not xml.exists():
        print(f"  no report for {label}, rc={p.returncode}; see {out}/{label}.log")
        return {}
    return gate.outcomes_detail(xml)


def run_with_rerun(name, prepare, run, assess, rerun_passes: list[str]):
    """One suite, and one full rerun if it failed on test failures.

    prepare() builds the tree, run(label) returns the results, and assess(res) returns
    (test_failures, static_problems). Only test failures can be flaky, so only they earn a rerun.
    Returns (res, test_failures + static_problems) for the run that counts.
    """
    prepare()
    res = run(name)
    failures, static = assess(res)
    if not failures:
        return res, static
    print(f"  {name}: first run failed on tests; one full rerun follows")
    for line in failures[:15]:
        print(f"    first run: {line}")
    prepare()
    res = run(f"{name}-rerun")
    failures, static = assess(res)
    if not failures and not static:
        print(f"  {name}: passed on the rerun")
        rerun_passes.append(name)
    return res, failures + static


def red(res: dict) -> list[str]:
    return [f"{n}: {s}: {(d.strip().splitlines() or [''])[0][:140]}" for n, (s, d) in res.items() if s in ("failed", "error")]


def _prefer_oom_kill() -> None:
    """Under memory pressure the kernel kills this job (and its children), not a Claude session."""
    try:
        pathlib.Path("/proc/self/oom_score_adj").write_text("500")
    except OSError:
        pass


def main() -> int:
    _prefer_oom_kill()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("repo")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--neighbours", action="store_true", help="quick mode: also run existing tests near the changed modules")
    ap.add_argument("--only")
    a = ap.parse_args()
    cfg = gate.load(a.repo)
    gate.install_cleanup()
    root = gate.WORKLOADS / a.repo
    tasks = sorted((json.loads(p.read_text()) for p in root.glob("*/task.json")), key=lambda t: t["order"])
    if a.only:
        keep = set(a.only.split(","))
        tasks = [t for t in tasks if t["id"] in keep]
    ids = [t["id"] for t in tasks]
    by_id = {t["id"]: t for t in tasks}
    work = gate.DATA / a.repo / "validate"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    ws = work / "ws"
    quarantine = (root / "quarantine.txt").read_text().split("\n") if (root / "quarantine.txt").exists() else []
    quarantine = [q for q in quarantine if q]
    hidden_paths = [t["hidden_tests"]["file"] for t in tasks]
    rerun_passes: list[str] = []
    print(f"# validate {a.repo} {time.strftime('%FT%TZ', time.gmtime())}{' QUICK' if a.quick else ''}")
    print(f"# pin {cfg['pin']}; tasks: {' '.join(ids)}; quarantined tests deselected: {len(quarantine)}")

    def fresh() -> None:
        gate.export_pin(cfg, ws)

    def with_hidden() -> bool:
        return all(apply_patch(ws, root / i / "hidden_tests.patch") for i in ids)

    print("## 1. trunk")
    trunk_out = work / "trunk-build"
    p = subprocess.run([str(gate.HERE / "build_trunk.sh"), a.repo, str(trunk_out)], capture_output=True, text=True)
    sha = p.stdout.strip().splitlines()[-1] if p.stdout.strip() else ""
    check("trunk builds, twice, same SHA", p.returncode == 0, p.stderr[-400:])
    expected = (root / "TRUNK_SHA").read_text().strip() if (root / "TRUNK_SHA").exists() else cfg["pin"]
    check(f"trunk SHA equals TRUNK_SHA ({expected[:12]})", sha == expected, f"got {sha}")

    if not a.quick:
        print("## 2. trunk full suite")
        res, problems = run_with_rerun(
            "trunk", fresh, lambda label: suite(cfg, ws, work, label, None, quarantine),
            lambda r: ((red(r) if r else ["no report"]), []), rerun_passes,
        )
        print(f"  {len(res)} tests")
        check("trunk full suite: zero failures", not problems, "\n".join(problems[:20]))

    print("## 3. leak check")
    clone = gate.DATA / "clones" / cfg["clone"]
    ok = True
    for t in tasks:
        for l in t["leak_check"]:
            args = ["git", "-C", str(clone), "grep", "-n", "-F", "-e", l["token"], cfg["pin"], "--"] + ([l["path"]] if l["path"] else [])
            hits = subprocess.run(args, capture_output=True, text=True).stdout
            print(f"  {'LEAK' if hits else 'ok  '} {t['id']}: {l['token']!r}" + (f"\n{hits[:300]}" if hits else ""))
            ok = ok and not hits
    check("no feature token is on trunk", ok)

    print("## 4. hidden tests are real and fully stated")
    for tool in ("check_tests.py", "check_interface.py"):
        p = subprocess.run([sys.executable, str(gate.HERE / tool), a.repo], capture_output=True, text=True)
        print(p.stdout, end="")
        check(tool, p.returncode == 0, p.stderr[-300:])

    print("## 5. hidden tests on trunk")
    fresh()
    check("all hidden_tests.patch apply on trunk", with_hidden())
    res = suite(cfg, ws, work, "trunk-hidden", hidden_paths, [])
    declared = {f["node"]: t for t in tasks for f in t["hidden_tests"]["fail_to_pass"]}
    bad = []
    for t in tasks:
        for f in t["hidden_tests"]["fail_to_pass"]:
            state, detail = res.get(f["node"], ("missing", ""))
            if state not in ("failed", "error"):
                bad.append(f"{t['id']}: {f['node']} should fail on trunk but is {state}")
            elif WRONG_REASON.search(detail) and not missing_feature_ok(t, detail):
                bad.append(f"{t['id']}: {f['node']} fails for the WRONG reason: {detail.strip().splitlines()[0][:150]}")
            elif not re.search(f["expect_on_trunk"], detail, re.S):
                bad.append(f"{t['id']}: {f['node']} does not match {f['expect_on_trunk']!r}: {detail.strip().splitlines()[0][:150]}")
    extra = [n for n in res if n not in declared]
    check(f"all {len(declared)} hidden tests fail on trunk for the stated reason", not bad and not extra, "\n".join(bad + [f"undeclared: {n}" for n in extra]))

    print("## 6. each solution alone")
    for t in tasks:
        tid = t["id"]
        fresh()
        if not check(f"{tid}: solution.patch applies on trunk", apply_patch(ws, root / tid / "solution.patch")):
            continue
        scope_paths = None if not a.quick else hidden_paths
        if a.quick and a.neighbours:
            near = neighbour_tests(cfg, ws, t["solution_files"])
            print(f"  {tid}: {len(near)} neighbouring test files")
            scope_paths = hidden_paths + near
        own = [f["node"] for f in t["hidden_tests"]["fail_to_pass"]]
        others = [f["node"] for o in tasks if o["id"] != tid for f in o["hidden_tests"]["fail_to_pass"]]
        other_set = set(others)

        def prepare_solo(tid=tid) -> None:
            fresh()
            apply_patch(ws, root / tid / "solution.patch")
            with_hidden()

        def assess_solo(res, own=own, others=others, other_set=other_set):
            if not res:
                return ["no report"], []
            failures = [f"own {n} is {res.get(n, ('missing',))[0]}: {(res.get(n, ('', ''))[1].strip().splitlines() or [''])[0][:150]}"
                        for n in own if res.get(n, ("missing",))[0] != "passed"]
            failures += [f"unexpected {n}: {s}: {(d.strip().splitlines() or [''])[0][:120]}" for n, (s, d) in res.items()
                         if s in ("failed", "error") and n not in other_set and n not in own]
            static = [f"other task's {n} passes: tasks are not independent" for n in others if res.get(n, ("missing",))[0] == "passed"]
            return failures, static

        _, problems = run_with_rerun(
            f"solo-{tid}", prepare_solo,
            lambda label, paths=scope_paths: suite(cfg, ws, work, label, paths, quarantine, parallel=bool(a.quick and a.neighbours)),
            assess_solo, rerun_passes,
        )
        scope = ("hidden and neighbouring tests" if a.neighbours else "hidden tests") if a.quick else "full suite"
        check(f"{tid}: own hidden pass, others still fail, {scope} otherwise green", not problems, "\n".join("  " + x for x in problems[:15]))

    print("## 7. all solutions, several orders")
    shuffled = list(ids)
    random.Random(20261106).shuffle(shuffled)
    trees = {}
    for label, order in (("forward", ids), ("reverse", ids[::-1]), ("shuffle", shuffled)):
        fresh()
        ok = all(apply_patch(ws, root / i / "solution.patch") for i in order)
        check(f"{label} order ({' '.join(order)}): all apply", ok)
        if not ok:
            continue
        trees[label] = tree_hash(ws)

        def prepare_all(order=order) -> None:
            fresh()
            for i in order:
                apply_patch(ws, root / i / "solution.patch")
            with_hidden()

        res, problems = run_with_rerun(
            f"all-{label}", prepare_all,
            lambda name: suite(cfg, ws, work, name, None if not a.quick else hidden_paths, quarantine),
            lambda r: ((red(r) if r else ["no report"]), []), rerun_passes,
        )
        print(f"  {len(res)} tests")
        check(f"{label} order: suite incl. all hidden tests passes", not problems, "\n".join(problems[:15]))
    check("forward, reverse and shuffle give the same tree", len(set(trees.values())) == 1 and len(trees) == 3)

    print("## 8. structure")
    for t in tasks:
        lines = t["size"]["behavioural_source_lines"]
        print(f"  {t['id']}: {lines} lines, {len(t['solution_files'])} files")
    sized = all(60 <= t["size"]["behavioural_source_lines"] <= 400 for t in tasks)
    check("every solution is 60-400 lines", sized)
    if not a.only:
        p = subprocess.run([sys.executable, str(gate.HERE / "overlap.py"), a.repo, "--check"], capture_output=True, text=True)
        print(p.stdout[-400:], end="")
        check("overlap structure", p.returncode == 0)

    print("## result")
    print(f"checks that passed on a rerun: {', '.join(rerun_passes) if rerun_passes else 'none'}")
    print("ALL CHECKS PASSED" if not fails else f"{fails} CHECK(S) FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
