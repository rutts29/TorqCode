"""Entry point: `fleet_verifier check|baseline`, the reporter. Stdout is exactly one JSON document; logs go to stderr.

The reporter never imports anything from a tree. It runs pytest as another uid (isolation.py), reads per-test events
off a pipe, computes the verdict itself and echoes the nonce fleetd minted for this attempt (`FLEET_VERDICT_NONCE`,
removed from the environment before anything else runs), so a result the runner could have written is never one
fleetd accepts. Exit 0 means the verdict was computed; a reporter that broke exits non-zero."""
import argparse
import configparser
import dataclasses
import fnmatch
import json
import os
import shlex
import sys
import tempfile
import time
import tomllib
import traceback

from . import testdiff, trees, verdict
from .isolation import Isolation, IsolationError
from .runner import PASS, CheckTimeout, FailFast, RunnerBroken, finish_prepared, prepare, run_pytest

SCHEMA = 1
PYTHON_FILES = ["test_*.py", "*_test.py"]  # pytest's default python_files


def log(*a):
    print("fleet-verifier:", *a, file=sys.stderr, flush=True)


def load_spec(path):
    with open(path) as f:
        spec = json.load(f)
    # A project's own test setup, built from trunk beside its dependencies (verifier/repo/). It lives in the
    # read-only /deps, so no candidate can touch it, and what fleetd wrote in the spec wins.
    overlay = os.path.join(os.environ.get("FLEET_DEPS", "/deps"), ".fleet-spec.json")
    if os.path.exists(overlay):
        with open(overlay) as f:
            spec = {**json.load(f), **spec}
    tp = spec.get("test_paths")
    if not (isinstance(tp, list) and tp and all(isinstance(p, str) and p and not os.path.isabs(p) and ".." not in p.split("/") for p in tp)):
        raise ValueError("spec.test_paths must be a non-empty list of relative paths")
    spec.setdefault("timeout_seconds", 900)
    for c in spec.get("declared_checks") or []:
        if c.get("kind") not in ("keep", "establish") or not c.get("node_id"):
            raise ValueError(f"bad declared check: {c!r}")
    return spec


def baseline_doc(run):
    doc = {"outcomes": run.outcomes, "collect_errors": {k: v[:600] for k, v in run.collect_errors.items()},
           "seconds": run.seconds, "python": run.python, "pytest": run.pytest, "finished": run.finished}
    if run.retried:  # only when the project's retry plugin tried a test again: older documents stay byte for byte
        doc["retried"] = retried_rows(run)
    return doc


def retried_rows(run):
    """Tests the project's own retry plugin tried again, with their final outcome (the result) and the first failure."""
    return {k: {"outcome": run.outcomes.get(k, "incomplete"), "first_failure": v[:600]} for k, v in sorted(run.retried.items())}


def _differing(trunk, cand, test_paths):
    """Files under test_paths, and conftest.py files anywhere, that are not byte-identical in trunk and candidate."""
    rels = testdiff.files(trunk, test_paths) | testdiff.files(cand, test_paths) | set(trees.conftests(trunk)) | set(trees.conftests(cand))
    return {r for r in rels if testdiff.read(trunk, r) != testdiff.read(cand, r)}


def composed(trunk, cand, test_paths, a_run, on_cand, c_files, differing, unrun=()):
    """The full-suite result of the candidate's tree, composed from tree A and tree C, or (None, why).

    Tree A ran the candidate's source with trunk's test files; tree C ran the candidate's own versions of every test
    file that differs. A's outcomes outside those files plus C's inside them are what a baseline run on the candidate
    would report, when nothing else differs (a conftest, test data, a removed file) and no other test file imports one
    of them (finding 3, second form). fleetd keeps this only if the candidate lands."""
    if not a_run.finished or not a_run.outcomes:
        return None, "candidate run did not finish"
    if c_files and not on_cand.finished:
        return None, "candidate's new tests did not finish"
    other = sorted(differing - set(c_files) - set(unrun))  # unrun: files the project's selection leaves out of every run
    if other:
        return None, "test files differ beyond what tree C ran: " + ", ".join(other[:5])
    shared = testdiff.imported_by_others(cand, test_paths, [*c_files, *unrun])
    if shared:
        return None, "another test file imports a changed one, so tree A's results for it are not the candidate's: " + ", ".join(shared[:5])
    replaced = set(c_files)
    keep = lambda d: {k: v for k, v in d.items() if k.split("::")[0] not in replaced}  # noqa: E731
    run = type(a_run)(outcomes={**keep(a_run.outcomes), **on_cand.outcomes},
                      collect_errors={**keep(a_run.collect_errors), **on_cand.collect_errors},
                      retried={**keep(a_run.retried), **on_cand.retried},
                      python=a_run.python, pytest=a_run.pytest, finished=True,
                      seconds=round(a_run.seconds + on_cand.seconds, 2))
    return {**baseline_doc(run), "source": "landed_candidate"}, None


def checked(run):
    """A run whose runner died, was killed or wrote what the plugin never writes decides nothing: the verdict is
    `error`, naming the test it was in."""
    if run.broken or run.forged:
        raise RunnerBroken(run)
    return run


def python_files(spec):
    """pytest's python_files for this project: the spec's, else the project's own config (verifier/repo/), else
    pytest's default. Explicit file arguments bypass it, so tree C would collect a factory named test_* in a helper
    module; this keeps such a key out of fail-to-pass (finding 9)."""
    v = spec.get("python_files")
    path = spec.get("pytest_config")
    if v is None and path:
        try:
            if path.endswith(".toml"):
                with open(path, "rb") as f:
                    v = tomllib.load(f).get("tool", {}).get("pytest", {}).get("ini_options", {}).get("python_files")
            else:
                cp = configparser.ConfigParser()
                cp.read(path)
                v = cp.get("pytest", "python_files", fallback=None) or cp.get("tool:pytest", "python_files", fallback=None)
        except (OSError, ValueError, configparser.Error):
            v = None
    if isinstance(v, str):
        v = v.split()
    return list(v or PYTHON_FILES)


def collected_keys(keys, run, full, patterns):
    """The static keys pytest runs as tests (finding 9): a fixture or a factory named test*, or a method of a class
    pytest never collects, is not one. A key stays when its file failed to import (it fails as a new test) and when its
    file never ran in a run of named files (it fails as a new test that did not pass)."""
    out = []
    for k in keys:
        f = k.split("::")[0]
        if not any(fnmatch.fnmatch(os.path.basename(f), p) for p in patterns):
            continue
        if verdict.ids_for(k, run.outcomes) or any(e in ("", f) or f.startswith(e.rstrip("/") + "/") for e in run.collect_errors):
            out.append(k)
        elif not (full or any(i.startswith(f + "::") for i in run.outcomes)):
            out.append(k)
    return out


def selection_ignores(spec):
    """Whether a repo-relative file is one the project's own options keep out of a run (--ignore, --ignore-glob in
    PYTEST_ADDOPTS or pytest_args). pytest applies them while it walks directories and never to a file named on the
    command line, so a run of named files would run what every full run leaves out: its tests would enter the next
    baseline and no later full run could pass them (run-breakers review, 2026-11-11)."""
    wd, paths, globs = spec.get("workdir", "."), [], []
    args = shlex.split((spec.get("env") or {}).get("PYTEST_ADDOPTS", "")) + [str(x) for x in spec.get("pytest_args", [])]
    for i, x in enumerate(args):
        for opt, into in (("--ignore-glob", globs), ("--ignore", paths)):
            v = x[len(opt) + 1:] if x.startswith(opt + "=") else args[i + 1] if x == opt and i + 1 < len(args) else None
            if v:
                into.append(os.path.normpath(os.path.join(wd, v)))
                break

    def ignored(rel):
        parts = rel.split("/")
        tops = ["/".join(parts[:n]) for n in range(1, len(parts) + 1)]  # the file and every directory above it
        return any(t in paths or any(fnmatch.fnmatch(t, g) for g in globs) for t in tops)

    return ignored


def timed(fn, *a):
    t = time.monotonic()
    r = fn(*a)
    return r, round(time.monotonic() - t, 2)


def trunk_baseline(a, spec, deadline, work):
    """Full run on trunk: trunk's source with trunk's tests."""
    dst = trees.tree_c(a.trunk, os.path.join(work, "T"))
    try:
        return checked(run_pytest(dst, spec["test_paths"], deadline, spec, work, a.iso, a.private))
    finally:
        a.iso.rm(dst, trees.rm)
        a.iso.sweep()


def await_handoff(path, limit):
    """A speculative check (fleetd verifying behind an unlanded job N, docs/design/0.1.0-batched-verification.md) runs its
    suite before trunk's baseline exists: that is N's next_baseline, which fleetd writes to path when N's check ends, or
    {"unavailable": why}. Returns (baseline or None, seconds waited); the wait is not charged to this check's own limit."""
    t = time.monotonic()
    while time.monotonic() - t < limit:
        if os.path.exists(path):
            with open(path) as f:
                doc = json.load(f)
            if "unavailable" in doc:
                log("no hand-off baseline:", doc["unavailable"])
                doc = None
            return doc, time.monotonic() - t
        time.sleep(0.5)
    log("hand-off baseline did not arrive")
    return None, time.monotonic() - t


# The reasons a flaky test can give, and so the ones the checker looks at again itself (Look). A failing verdict with any
# other reason (a static one, a crashed run, one for a person) is left as it was, to the lane's rule (queue.MayBeFlaky).
RERUN_CODES = ("pass_to_pass_failed", "failure_not_on_trunk", "new_test_fails_on_candidate", "passing_test_lost")
MAX_RERUN = 50  # failing tests rerun on their own at most; past that the whole suite runs again instead


def check(a, spec, deadline, work, out):
    # Where the time outside the test runs goes (additive keys; tree_a_seconds and the runs' seconds stay pytest's own):
    # the static pass, the run plan, building and removing the trees, the runner's setup, and the comparison after.
    side = {"trees_seconds": 0.0, "runner_setup_seconds": 0.0}
    pre = []
    if spec.get("git_trees") and (spec.get("baseline") is not None or spec.get("baseline_file")):
        # tree A of the one-run plan (the candidate's own tree), its repo made by the runner while the static pass runs;
        # not when trunk's baseline runs first here (two trees at once would not fit /work)
        dst, built = timed(trees.tree_c, a.cand, os.path.join(work, "A"))
        side["trees_seconds"] += built
        pre.append(prepare(dst, spec, work, a.iso, a.private))
    try:
        _check(a, spec, deadline, work, out, side, pre)
    finally:
        if pre:  # not used (an error before tree A, or the two-run plan): stopped, its tree gone
            finish_prepared(pre.pop(), a.iso)
            a.iso.rm(os.path.join(work, "A"), trees.rm)


def _check(a, spec, deadline, work, out, side, pre):
    timings, versions, runs, retried = {}, {}, [], []
    tp = spec["test_paths"]
    analysis, timings["static_seconds"] = timed(testdiff.analyse, a.trunk, a.cand, tp, spec.get("harness_patterns"), deadline,
                                               spec.get("pythonpath", ["."]))
    base, handoff = spec.get("baseline"), spec.get("baseline_file")

    def run(name, tree, build, targets, fail_fast=None):
        """One pytest run on a fresh tree; afterwards the tree goes and so does whatever the runner left elsewhere."""
        prepared = pre.pop() if name == "A" and tree == "candidate" and pre else None  # built while the static pass ran
        if prepared:
            dst = prepared.tree
        else:
            dst, built = timed(build, os.path.join(work, name.replace(":", "-")))
            side["trees_seconds"] += built
        try:
            r = checked(run_pytest(dst, targets, deadline, spec, work, a.iso, a.private, fail_fast, prepared))
        finally:
            t = time.monotonic()
            a.iso.rm(dst, trees.rm)
            a.iso.sweep()
            side["trees_seconds"] += time.monotonic() - t
        side["runner_setup_seconds"] += r.setup_seconds
        runs.append({"run": name, "tree": tree, "targets": list(targets), "full": list(targets) == list(tp), "seconds": r.seconds,
                     **({"stopped_early": True} if r.stopped_early else {})})
        retried.extend({"run": name, "id": k, **v} for k, v in retried_rows(r).items())
        return r

    def inline_baseline():
        log("computing baseline on trunk")
        r = run("T", "trunk", lambda d: trees.tree_c(a.trunk, d), tp)
        out["baseline"], timings["baseline_seconds"] = baseline_doc(r), r.seconds
        versions.update(python=r.python, pytest=r.pytest)
        return out["baseline"]

    if base is None and not handoff:
        base = inline_baseline()
    t = time.monotonic()
    differing = _differing(a.trunk, a.cand, tp)
    single, plan = testdiff.additive(a.trunk, a.cand, tp, analysis, differing, spec.get("harness_patterns"))
    timings["plan_seconds"] = round(time.monotonic() - t, 2)
    if pre and not single:  # the two-run plan's tree A is another tree: the prepared one goes before it is built
        finish_prepared(pre.pop(), a.iso)
        a.iso.rm(os.path.join(work, "A"), trees.rm)
    # the tree each run name is built from, so a failing test runs again in a fresh copy of the tree it failed in
    trees_of = {"A": ("candidate", lambda d: trees.tree_c(a.cand, d)), "C": ("candidate", lambda d: trees.tree_c(a.cand, d))}
    look = Look(run, trees_of, timings, runs)
    a_run = None
    ff = fail_fast(spec, base, analysis, single)

    def tree_a(fail_fast=None):
        return run("A:again" if look.second else "A", *trees_of["A"], tp, fail_fast)

    def after_stop(a_run):
        """A tree A that stopped early: True when the check's verdict is written and stands, False when tree A runs in
        full next (nothing certain came of the stop, or its failures passed on their own: then that run is final)."""
        if not stopped(a, spec, analysis, base, a_run, single, plan, runs, timings, side, versions, out):
            return False
        ids = look.after_stop(out, a_run)
        if ids is None:
            return True  # a reason a rerun cannot change (static, needs_human): it stands, as before
        if ids and look.targeted({i: "A" for i in ids}):  # a test failed twice: certain
            patched = look.patched({"A": a_run})["A"]
            if stopped(a, spec, analysis, base, patched, single, plan, runs, timings, side, versions, out):
                return look.finish(out, final=True)
        if look.abandoned or not look.time_for_suite(deadline, base.get("seconds") or 0):  # the suite's time on trunk
            return look.finish(out, final=False)
        log("the stop's failures did not fail again on their own: tree A runs in full, and its verdict is final")
        look.second = True
        return False

    if single:
        # Finding 3: trunk's tests are all in the candidate's tree, unchanged, so one run of that tree answers
        # PASS_TO_PASS, runs the new tests beside the old ones, and is the next baseline as it is.
        log("tree A: the candidate's own tree, once (its test change only adds)")
        a_run = tree_a(ff)
        if a_run.stopped_early and after_stop(a_run):
            return
        if a_run.stopped_early:  # nothing certain came of the stop after all, or the second look: the run in full
            a_run = tree_a()
        if not a_run.finished:  # a hard stop left later tests missing: they did not fail, they did not run
            log("the candidate's own run did not finish: trunk's tests and the changed files run apart")
            single, plan = False, "the candidate's own run did not finish"
    if not single:
        log(f"tree A: candidate source + trunk tests ({plan})")
        trees_of["A"] = ("candidate_source", lambda d: trees.tree_a(a.trunk, a.cand, d, tp))
        ff = ff and FailFast(ff.fail_ids, (), ff.max_hits, ff.grace)  # tree A holds trunk's tests: no new test runs in it
        a_run = tree_a(None if look.second else ff)
        if a_run.stopped_early and after_stop(a_run):
            return
        if a_run.stopped_early:
            a_run = tree_a()
    timings["tree_a_seconds"] = round(sum(r["seconds"] for r in runs if r["run"] == "A"), 2)
    versions = versions or {"python": a_run.python, "pytest": a_run.pytest}

    empty, ignored = type(a_run)(), selection_ignores(spec)
    status = {**{k: "changed" for k in analysis["changed"]}, **{k: "new" for k in analysis["new"]}}
    c_files, on_cand = [], a_run
    if not single:
        c_files = sorted(r for r in differing if r.endswith(".py") and testdiff.under(r, tp) and os.path.basename(r) not in ("conftest.py", "__init__.py")
                         and testdiff.read(a.cand, r) is not None and not ignored(r))
        on_cand = empty
        if c_files:
            log("tree C: the candidate's own versions of", len(c_files), "changed test file(s)")
            on_cand = run("C:again" if look.second else "C", *trees_of["C"], c_files)
            timings["fail_to_pass_candidate_seconds"] = on_cand.seconds
    keys = [k for k in collected_keys(list(status), on_cand, single, python_files(spec)) if not ignored(k.split("::")[0])]
    dropped = set(status) - set(keys)
    status = {k: status[k] for k in keys}
    files = sorted({k.split("::")[0] for k in keys})
    on_trunk = empty
    if files:
        log("fail-to-pass:", len(keys), "new/changed test(s) in", len(files), "file(s) on trunk's source")
        on_trunk = run("B", "trunk_source", lambda d: trees.tree_b(a.trunk, a.cand, d, tp), files)
        timings["fail_to_pass_trunk_seconds"] = on_trunk.seconds
    if base is None:  # the comparison waits for the hand-off; the runs above did not
        base, waited = await_handoff(handoff, float(spec.get("baseline_wait_seconds", spec["timeout_seconds"])))
        timings["baseline_wait_seconds"], deadline = round(waited, 2), deadline + waited
        base = base or inline_baseline()
    if not base.get("outcomes") or not base.get("finished", True):
        out.update(verdict="error", reasons=[{"code": "baseline_unusable", "message": "trunk produced no complete test results"}])
        return

    def judge(a_run, on_cand):
        """The verdict, its evidence and the next baseline, written to out, from tree A's and tree C's runs (run B, the
        keys and the static pass stay fixed). Returns what it names failing: {id: "A" or "C", the run that reported it}."""
        compare_start = time.monotonic()
        p2p = verdict.pass_to_pass(base["outcomes"], a_run)
        f2p = verdict.fail_to_pass(keys, status, on_trunk, on_cand)
        declared = verdict.declared(spec.get("declared_checks") or [], base["outcomes"], a_run, f2p)
        flags = [f for f in analysis["flags"] if not (f["rule"] == "weak_assertion" and f["detail"].split(": ")[0] in dropped)]
        vacuous = [v for v in analysis["vacuous"] if v["test"] not in dropped]
        flags += [{"rule": "changed_test_passes_on_trunk", "level": "info", "file": r["test"].split("::")[0], "line": None,
                   "detail": r["test"]} for r in f2p if r["status"] == "changed" and not r["fails_on_trunk"]]
        guards = verdict.passes_on_trunk(f2p)  # regression guards: information, they reject only when nothing else fails on trunk
        flags += [{"rule": "regression_guard", "level": "info", "file": t.split("::")[0], "line": None,
                   "detail": f"{t} passes on trunk: kept as a regression guard"} for t in guards]
        if single:
            nxt, why = ({**baseline_doc(a_run), "source": "landed_candidate"}, None) if a_run.outcomes else (None, "candidate run reported nothing")
        else:
            nxt, why = composed(a.trunk, a.cand, tp, a_run, on_cand, c_files, differing, [r for r in differing if r.endswith(".py") and ignored(r)])
        if nxt is None and differing:  # a test file differs and nothing says which passing tests it keeps (finding 1)
            asked = any(f["level"] == "needs_human" for f in flags)  # a person looks anyway: then it is information for them
            flags.append({"rule": "baseline_not_composed", "level": "info" if asked else "needs_human", "file": sorted(differing)[0],
                          "line": None, "detail": f"the lost-test comparison could not be made: {why}"})
        removed, lost = verdict.baseline_losses(base["outcomes"], nxt["outcomes"], lambda k: testdiff.gone(a.trunk, a.cand, k),
                                                set(analysis["changed"])) if nxt else ([], [])
        failed_p2p = {f["id"] for f in p2p["failed"]}
        lost = [{"id": t, "candidate": nxt["outcomes"].get(t, "missing"), "message": on_cand.messages.get(t, "")[:verdict.MSG]}
                for t in lost if t not in failed_p2p]  # a p2p failure is already named as one
        # the rule behind all of these: the full run of a change that lands holds no failure trunk did not already have
        patterns = python_files(spec)
        collects = lambda rel: any(fnmatch.fnmatch(os.path.basename(rel), p) for p in patterns) and not ignored(rel)  # noqa: E731
        unknown = verdict.failures_not_on_trunk(base, verdict.full_result(single, a_run, on_cand, c_files, collects), a_run, f2p, lost)
        out["verdict"], out["reasons"] = verdict.decide(flags, vacuous, p2p, f2p, declared, a_run.finished, lost,
                                                        base.get("carried"), analysis["shadowed"], unknown)
        out["flags"] = flags
        out["evidence"] = {"pass_to_pass": p2p, "fail_to_pass": f2p, "anti_vacuity": vacuous, "declared_checks": declared,
                           "passes_on_trunk": guards, "baseline_removed": removed, "baseline_lost": lost,
                           "test_module_shadowed": analysis["shadowed"], "failure_not_on_trunk": unknown[:verdict.CAP],
                           "failure_not_on_trunk_total": len(unknown), "runs": runs,
                           "run_plan": {"single_run": single, "why": plan}, "not_tests": sorted(dropped)}
        if retried:
            out["evidence"]["retried"] = retried
        timings["compare_seconds"] = round(time.monotonic() - compare_start, 2)
        timings.update({k: round(v, 2) for k, v in side.items()})
        out["timings"] = timings
        out["versions"] = versions
        out["next_baseline"] = nxt
        out.pop("next_baseline_skipped", None)
        if why:
            out["next_baseline_skipped"] = why
        # every test it names failing, uncut, by the run whose outcome failed it: tree C's files in the two-run plan
        where = lambda i: "C" if not single and i.split("::")[0] in c_files else "A"  # noqa: E731
        carried = base.get("carried") or {}
        named = {nid: "A" for nid, was in base["outcomes"].items() if was in PASS and a_run.outcomes.get(nid) not in PASS and nid not in carried}
        named |= {t["id"]: where(t["id"]) for t in lost} | {r["id"]: where(r["id"]) for r in unknown}
        for r in f2p:
            if r["status"] == "new" and not r["passes_on_candidate"]:
                named |= {i: where(i) for i, o in r["candidate"].items() if o not in PASS} or {r["test"]: where(r["test"])}
        return named

    named = judge(a_run, on_cand)
    if look.second:  # tree A already ran in full a second time, after a stop: this verdict is final
        look.full_rerun({"A": a_run, "C": on_cand}, named, out)
        return
    if not look.applies(out):
        return
    first = {"A": a_run, "C": on_cand}
    look.note(named, first)
    log(f"the check fails on {len(named)} test(s), each of a kind a flaky test gives: running them again on their own")
    if look.rerunnable() and look.targeted(named):  # a test failed twice: certain
        patched = look.patched(first)
        judge(patched["A"], patched["A"] if single else patched["C"])
        if out["verdict"] == "fail":  # it is: the twice-failed test is still named
            out["next_baseline"], out["next_baseline_skipped"] = None, "the check failed"
            look.finish(out, final=True)
            return
        judge(a_run, on_cand)
    if look.abandoned or not look.time_for_suite(deadline, timings["tree_a_seconds"] + timings.get("fail_to_pass_candidate_seconds", 0)):
        look.finish(out, final=False)
        return
    # Every failing test passed on its own, or one could not be run on its own. Whether it passes in the suite is what
    # today's second full run shows (a test another test breaks passes alone), so the suite runs again, here.
    log("the failures did not fail again on their own: the candidate's full suite runs again, and its verdict is final")
    look.second = True
    try:
        a2 = tree_a()
        c2 = run("C:again", *trees_of["C"], c_files) if c_files else (a2 if single else empty)
    except (RunnerBroken, CheckTimeout) as e:
        judge(a_run, on_cand)
        look.abandoned = f"the second full run gave no result ({e})"
        look.finish(out, final=False)
        return
    look.full_rerun({"A": a2, "C": c2}, judge(a2, c2), out)


class Look:
    """The checker's own second look at a failing verdict whose every reason a flaky test can give (RERUN_CODES), in
    place of the lane's retry of the whole verification (queue.MayBeFlaky):

    1. each test the verdict names failing runs again on its own, in a fresh copy of the tree it failed in, one pytest
       invocation per tree with the same plugins, options and per-test watchdog;
    2. one that fails again is a certain failure: the verdict is computed again with the tests that passed on their own
       counted as passing, and it is final (`rerun.final`: fleetd rejects without its retry);
    3. if none fails again (each passed on its own, or one could not be run on its own: a collection error, a test
       missing or cut short, more than MAX_RERUN), the candidate's suite runs again in full and that run's verdict is
       final, flaky tests named: a test that passes on its own has not been shown to pass in the suite (a test another
       test breaks fails only beside it), and that is what today's second full run shows.

    It gives up, leaving the first verdict to the lane's retry (`rerun.final` false), when a rerun's runner breaks or
    there is no time left for the suite again."""

    def __init__(self, run, trees_of, timings, runs):
        self.run, self.trees_of, self.timings, self.runs = run, trees_of, timings, runs
        self.tests, self.flaky, self.second, self.full, self.abandoned = {}, [], False, False, ""

    @staticmethod
    def applies(out):
        return out["verdict"] == "fail" and all(r["code"] in RERUN_CODES for r in out["reasons"])

    def note(self, named, first):
        for i, w in named.items():
            self.tests.setdefault(i, {"run": w, "first": first[w].outcomes.get(i, "missing"),
                                      "message": first[w].messages.get(i, "")[:verdict.MSG]})

    def rerunnable(self):
        return len(self.tests) <= MAX_RERUN and all(t["first"] in ("failed", "error") for t in self.tests.values())

    def after_stop(self, out, a_run):
        """The tests a stopped verdict names failing, noted, if the second look takes it: else None. An empty set when
        they cannot all be run on their own (then the suite runs in full)."""
        if not self.applies(out):
            return None
        ids = {i for r in out["reasons"] for i in r.get("tests", [])}
        self.note({i: "A" for i in ids}, {"A": a_run})
        ev = out["evidence"]
        whole = len(ids) == ev["pass_to_pass"]["failed_total"] + ev.get("failure_not_on_trunk_total", 0)  # no list was cut
        return ids if whole and self.rerunnable() else set()

    def targeted(self, where):
        """Rerun each failing id once, on its own; True when one failed again."""
        by_tree = {}
        for i, w in sorted(where.items()):
            by_tree.setdefault(w, []).append(i)
        again = False
        for w, ids in by_tree.items():
            try:
                r = self.run(f"{w}:rerun", *self.trees_of[w], ids)
            except (RunnerBroken, CheckTimeout) as e:
                self.abandoned = f"the rerun of the failing tests gave no result ({e})"
                return False
            for i in ids:
                o = r.outcomes.get(i, "missing")
                self.tests[i]["rerun"] = o
                if o in ("failed", "error"):
                    again = True
                    self.tests[i]["rerun_message"] = r.messages.get(i, "")[:verdict.MSG]
        self.flaky = sorted(i for i, t in self.tests.items() if t.get("rerun") in PASS)
        return again

    def patched(self, first):
        """The first runs with each test that passed on its own counted as it passed: the verdict of a certain failure."""
        out = {}
        for w, r in first.items():
            mine = {i: t["rerun"] for i, t in self.tests.items() if t["run"] == w and t.get("rerun") in PASS}
            out[w] = dataclasses.replace(r, outcomes={**r.outcomes, **mine}, messages={k: v for k, v in r.messages.items() if k not in mine})
        return out

    @staticmethod
    def time_for_suite(deadline, seconds):
        return deadline - time.monotonic() > 1.5 * seconds + 15  # the suite again, its trees and setup

    def full_rerun(self, now, named, out):
        """The second full run's verdict is the check's: a test the first run failed that passes in it was flaky."""
        for i, t in self.tests.items():
            t["again"] = now[t["run"]].outcomes.get(i, "missing")
        self.flaky = sorted(i for i, t in self.tests.items() if i not in named and t["again"] in PASS)
        self.full = True
        return self.finish(out, final=True)

    def finish(self, out, final):
        doc = {"final": final, "full_rerun": self.full, "tests": dict(sorted(self.tests.items())), "flaky": self.flaky if final else []}
        if not final:
            doc["why"] = self.abandoned or "no time left in the check for the suite again"
        out["rerun"] = doc
        for key, end in (("rerun_seconds", ":rerun"), ("full_rerun_seconds", ":again")):
            spent = [r["seconds"] for r in self.runs if r["run"].endswith(end)]
            if spent:
                self.timings[key] = round(sum(spent), 2)
        return True


def fail_fast(spec, base, analysis, single):
    """When tree A may stop before the suite is through (FailFast): a test that passed in trunk's baseline fails, or a
    new test the static pass found vacuous turns out to be collected, or, in the one-run plan, a test that is not a new
    test's fails and trunk's baseline does not record it failing (failure_not_on_trunk: absent there, skipped or
    xfailed). Each fixes the verdict as fail. Not without a baseline at the start (a speculative check gets it only after
    its runs, from the job ahead), and not when the spec switches it off (`fail_fast: false`)."""
    if not spec.get("fail_fast", True) or base is None or not base.get("outcomes") or not base.get("finished", True):
        return None
    keys = tuple(v["test"] for v in analysis["vacuous"]) if single else ()
    # A new test's failure is new_test_fails_on_candidate, which run B decides with it: those ids never stop the run
    trunk_not_ok = {k for k, v in base["outcomes"].items() if v in verdict.NOT_OK} if single else None
    return FailFast({k for k, v in base["outcomes"].items() if v in PASS}, keys,
                    int(spec.get("fail_fast_max_failures", 10)), float(spec.get("fail_fast_grace_seconds", 5)),
                    trunk_not_ok, tuple(analysis["new"]) if single else ())


def stopped(a, spec, analysis, base, a_run, single, plan, runs, timings, side, versions, out):
    """The verdict of a check whose tree A stopped early (FailFast), from the tests that ran: fail, with the reasons
    today's checker gives for them and a message that says the rest did not run. Returns False when the run gives no
    fail-level reason after all, and the caller runs tree A in full. No next baseline: a stopped run is never one."""
    ignored = selection_ignores(spec)
    ran = {k: v for k, v in a_run.outcomes.items() if v != "incomplete"}  # a test the kill cut short decides nothing
    p2p = verdict.pass_to_pass({k: v for k, v in base["outcomes"].items() if k in ran}, a_run)
    unknown = []
    if single:  # what the full check names failure_not_on_trunk among the tests that ran: not a new test's id (run B
        # decides those), not a collection error (a new file's is the new test's); the rest as failures_not_on_trunk
        new = analysis["new"]
        rows = verdict.failures_not_on_trunk(base, (ran, a_run.messages, {}), a_run, [], [])
        unknown = [r for r in rows if not any(r["id"] == k or r["id"].startswith(k + "[") for k in new)]
    vacuous = []
    if single:  # a vacuous key pytest collected to run: a full run would report it, so collected_keys would keep it
        will_run = {i: "collected" for i in a_run.collected if not ignored(i.split("::")[0])}
        vacuous = [v for v in analysis["vacuous"] if verdict.ids_for(v["test"], {**will_run, **ran})]
    flags = analysis["flags"]  # a key that did not run is not known to be dropped (not_tests): its flags stay
    v, reasons = verdict.decide(flags, vacuous, p2p, [], [], True, (), base.get("carried"), analysis["shadowed"], unknown)
    fails = [r for r in reasons if r["code"] in ("pass_to_pass_failed", "trunk_regression", "vacuous_test", "failure_not_on_trunk")]
    if v != "fail" or not fails:
        log("the early stop gave no failure that rejects; running tree A in full")
        return False
    st = a_run.stopped_early
    total = sum(o in PASS for o in base["outcomes"].values())
    unrun = total - sum(o in PASS for k, o in base["outcomes"].items() if k in ran)
    note = (f" (the check stopped {st['after_seconds']:g} s into the suite, once the verdict could only be fail: {unrun} of "
            f"trunk's {total} passing tests did not run, so at least these fail and others may too)")
    for r in fails:
        r["message"] += note
    log(f"tree A stopped early after {st['after_seconds']} s: {', '.join(sorted(st['hits'])[:5])}")
    out["verdict"], out["reasons"], out["flags"] = v, reasons, flags
    out["evidence"] = {"pass_to_pass": p2p, "fail_to_pass": [], "anti_vacuity": vacuous, "declared_checks": [],
                       "passes_on_trunk": [], "baseline_removed": [], "baseline_lost": [], "test_module_shadowed": analysis["shadowed"],
                       "failure_not_on_trunk": unknown[:verdict.CAP], "failure_not_on_trunk_total": len(unknown), "runs": runs, "run_plan": {"single_run": single, "why": plan}, "not_tests": [],
                       "stopped_early": {**st, "tests_ran": len(ran), "baseline_passed": total, "baseline_passed_not_run": unrun,
                                         "not_run": "the rest of tree A, the new tests on trunk's source, the declared checks "
                                                    "and the lost-test comparison"}}
    timings["tree_a_seconds"] = a_run.seconds
    timings.update({k: round(x, 2) for k, x in side.items()})
    timings["compare_seconds"] = 0.0
    out["timings"] = timings
    out["versions"] = versions or {"python": a_run.python, "pytest": a_run.pytest}
    out["next_baseline"] = None
    out["next_baseline_skipped"] = "the check stopped early: a stopped run is never a full result"
    return True


def baseline(a, spec, deadline, work, out):
    run = trunk_baseline(a, spec, deadline, work)
    out["baseline"] = baseline_doc(run)
    out["timings"] = {"baseline_seconds": run.seconds}
    out["versions"] = {"python": run.python, "pytest": run.pytest}
    if not run.outcomes or not run.finished:
        out.update(verdict="error", reasons=[{"code": "baseline_unusable", "message": "trunk produced no complete test results"}])
    else:
        out["verdict"] = "pass"


def main(argv=None):
    p = argparse.ArgumentParser(prog="fleet_verifier")
    p.add_argument("mode", choices=("check", "baseline"))
    p.add_argument("--trunk", default="/trunk")
    p.add_argument("--cand", default="/cand")
    p.add_argument("--spec", default="/spec.json")
    p.add_argument("--work", default="/work")
    nonce = os.environ.pop("FLEET_VERDICT_NONCE", "")  # before anything else can start a process
    a = p.parse_args(argv)
    start = time.monotonic()
    out = {"schema_version": SCHEMA, "mode": a.mode, "nonce": nonce, "job": os.environ.get("FLEET_JOB", ""),
           "attempt": _int(os.environ.get("FLEET_ATTEMPT")), "verdict": "error", "reasons": [], "flags": [], "evidence": {},
           "timings": {}, "versions": {}}
    code = 0
    try:
        a.iso = Isolation.start()
        a.private = tempfile.mkdtemp(prefix="r-", dir=a.work)  # 0700, the reporter's: the runner's captured output
        work = tempfile.mkdtemp(prefix="v-", dir=a.work)
        if a.iso.active:
            os.chmod(work, 0o711)  # the runner reaches its own tree and scratch here, and lists nothing
        try:
            spec = load_spec(a.spec)
            deadline = start + float(spec["timeout_seconds"])
            (check if a.mode == "check" else baseline)(a, spec, deadline, work, out)
        finally:  # never changes a verdict already computed (finding 8): Isolation.rm logs what it cannot remove
            a.iso.rm(work, trees.rm)
            a.iso.rm(a.private, trees.rm)
    except IsolationError as e:
        out.update(verdict="error", reasons=[{"code": "checker_error", "message": f"isolation: {e}"}])
        code = 1
    except RunnerBroken as e:
        if e.run.forged and not e.run.broken:  # a canary came back wrong (runner.Canaries)
            out.update(verdict="error", reasons=[{"code": "outcome_forgery", "message": f"{e.run.forged}: the runner's reported "
                                                  "outcomes are not what ran, so none of them is used", "tests": [e.run.canary]}])
        else:
            running = e.run.running or ([e.run.last_started] if e.run.last_started else [])
            where = f" while running {', '.join(running[:5])}" if running else " outside any test"
            out.update(verdict="error", reasons=[{"code": "runner_died", "message": f"{e.run.broken}{where}", "tests": running[:200]}])
    except CheckTimeout as e:
        out.update(verdict="error", reasons=[verdict.timeout_reason(e.running, time.monotonic() - start)])
    except testdiff.StaticTimeout as e:  # finding 14: a file the static pass could not get through in time, by name
        out.update(verdict="error", reasons=[{"code": "timeout", "message": f"{e} (at {round(time.monotonic() - start)} s, before any test ran)",
                                              "tests": [], "files": [e.rel]}])
    except (ValueError, OSError, KeyError) as e:
        out.update(verdict="error", reasons=[{"code": "bad_input", "message": str(e)}])
        code = 2
    except Exception as e:  # the checker itself broke: say so, exit non-zero
        traceback.print_exc()
        out.update(verdict="error", reasons=[{"code": "checker_error", "message": f"{type(e).__name__}: {e}"}])
        code = 1
    out["timings"]["total_seconds"] = round(time.monotonic() - start, 2)
    json.dump(out, sys.stdout)
    sys.stdout.write("\n")
    return code


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def cpu_stat():
    """The container's own CPU counter, as the last thing on stderr: with --rm it is gone by the time fleetd could ask.
    The runner's output reaches stderr only with a prefix, so this is the only `usage_usec` line at a line start."""
    try:
        with open("/sys/fs/cgroup/cpu.stat") as f:
            sys.stderr.write(f.read())
    except OSError:
        pass


if __name__ == "__main__":
    rc = main()
    sys.stdout.flush()
    cpu_stat()
    sys.exit(rc)
