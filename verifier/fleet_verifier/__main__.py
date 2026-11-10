"""Entry point: `fleet_verifier check|baseline`, the reporter. Stdout is exactly one JSON document; logs go to stderr.

The reporter never imports anything from a tree. It runs pytest as another uid (isolation.py), reads per-test events
off a pipe, computes the verdict itself and echoes the nonce fleetd minted for this attempt (`FLEET_VERDICT_NONCE`,
removed from the environment before anything else runs), so a result the runner could have written is never one
fleetd accepts. Exit 0 means the verdict was computed; a reporter that broke exits non-zero."""
import argparse
import json
import os
import sys
import tempfile
import time
import traceback

from . import testdiff, trees, verdict
from .isolation import Isolation, IsolationError
from .runner import PASS, CheckTimeout, RunnerBroken, run_pytest

SCHEMA = 1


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
    return {"outcomes": run.outcomes, "collect_errors": {k: v[:600] for k, v in run.collect_errors.items()},
            "seconds": run.seconds, "python": run.python, "pytest": run.pytest, "finished": run.finished}


def _differing(trunk, cand, test_paths):
    """Files under test_paths, and conftest.py files anywhere, that are not byte-identical in trunk and candidate."""
    rels = testdiff.files(trunk, test_paths) | testdiff.files(cand, test_paths) | set(trees.conftests(trunk)) | set(trees.conftests(cand))
    return {r for r in rels if testdiff.read(trunk, r) != testdiff.read(cand, r)}


def next_baseline(trunk, cand, test_paths, a_run, on_cand, cand_files):
    """The full-suite result of the candidate's tree, composed from runs that already happened, or (None, why).

    Tree A ran the candidate's source with trunk's test files; tree C ran the candidate's own versions of the files that
    hold new or changed tests. Where those are the only test files that differ, A's outcomes outside those files plus
    C's outcomes inside them are what a baseline run on the candidate would report. fleetd keeps this only if the
    candidate lands, so the code that produced it is then trunk's own."""
    if not a_run.finished or not a_run.outcomes:
        return None, "candidate run did not finish"
    if cand_files and not on_cand.finished:
        return None, "candidate's new tests did not finish"
    other = sorted(_differing(trunk, cand, test_paths) - set(cand_files))
    if other:
        return None, "test files differ beyond the new and changed tests: " + ", ".join(other[:5])
    replaced = set(cand_files)
    keep = lambda d: {k: v for k, v in d.items() if k.split("::")[0] not in replaced}  # noqa: E731
    run = type(a_run)(outcomes={**keep(a_run.outcomes), **on_cand.outcomes},
                      collect_errors={**keep(a_run.collect_errors), **on_cand.collect_errors},
                      python=a_run.python, pytest=a_run.pytest, finished=True,
                      seconds=round(a_run.seconds + on_cand.seconds, 2))
    return {**baseline_doc(run), "source": "landed_candidate"}, None


def checked(run):
    """A run whose runner died, was killed or wrote what the plugin never writes decides nothing: the verdict is
    `error`, naming the test it was in."""
    if run.broken or run.forged:
        raise RunnerBroken(run)
    return run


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


def check(a, spec, deadline, work, out):
    t0, timings, versions = time.monotonic(), {}, {}
    analysis = testdiff.analyse(a.trunk, a.cand, spec["test_paths"], spec.get("harness_patterns"))
    base, handoff = spec.get("baseline"), spec.get("baseline_file")

    def inline_baseline():
        log("computing baseline on trunk")
        run = trunk_baseline(a, spec, deadline, work)
        out["baseline"], timings["baseline_seconds"] = baseline_doc(run), run.seconds
        versions.update(python=run.python, pytest=run.pytest)
        return out["baseline"]

    if base is None and not handoff:
        base = inline_baseline()
    log("tree A: candidate source + trunk tests")
    dst = trees.tree_a(a.trunk, a.cand, os.path.join(work, "A"), spec["test_paths"])
    try:
        a_run = checked(run_pytest(dst, spec["test_paths"], deadline, spec, work, a.iso, a.private))
    finally:
        a.iso.rm(dst, trees.rm)
    timings["tree_a_seconds"] = a_run.seconds
    versions = versions or {"python": a_run.python, "pytest": a_run.pytest}

    status = {**{k: "changed" for k in analysis["changed"]}, **{k: "new" for k in analysis["new"]}}
    keys = list(status)
    files = sorted({k.split("::")[0] for k in keys})
    empty = type(a_run)()
    on_trunk = on_cand = empty
    if keys:
        log("fail-to-pass:", len(keys), "new/changed test(s) in", len(files), "file(s)")
        for name, build, key in (("B", lambda d: trees.tree_b(a.trunk, a.cand, d, spec["test_paths"]), "trunk"),
                                 ("C", lambda d: trees.tree_c(a.cand, d), "cand")):
            dst = build(os.path.join(work, name))
            try:
                r = checked(run_pytest(dst, files, deadline, spec, work, a.iso, a.private))
            finally:
                a.iso.rm(dst, trees.rm)
            timings[f"fail_to_pass_{key}_seconds"] = r.seconds
            if key == "trunk":
                on_trunk = r
            else:
                on_cand = r
    if base is None:  # the comparison waits for the hand-off; the runs above did not
        base, waited = await_handoff(handoff, float(spec.get("baseline_wait_seconds", spec["timeout_seconds"])))
        timings["baseline_wait_seconds"], deadline = round(waited, 2), deadline + waited
        base = base or inline_baseline()
    if not base.get("outcomes") or not base.get("finished", True):
        out.update(verdict="error", reasons=[{"code": "baseline_unusable", "message": "trunk produced no complete test results"}])
        return
    p2p = verdict.pass_to_pass(base["outcomes"], a_run)
    f2p = verdict.fail_to_pass(keys, status, on_trunk, on_cand)
    declared = verdict.declared(spec.get("declared_checks") or [], base["outcomes"], a_run, f2p)
    flags = list(analysis["flags"])
    flags += [{"rule": "changed_test_passes_on_trunk", "level": "info", "file": r["test"].split("::")[0], "line": None,
               "detail": r["test"]} for r in f2p if r["status"] == "changed" and not r["fails_on_trunk"]]
    guards = verdict.passes_on_trunk(f2p)  # regression guards: information, they reject only when nothing else fails on trunk
    flags += [{"rule": "regression_guard", "level": "info", "file": t.split("::")[0], "line": None,
               "detail": f"{t} passes on trunk: kept as a regression guard"} for t in guards]
    nxt, why = next_baseline(a.trunk, a.cand, spec["test_paths"], a_run, on_cand, files)
    removed, lost = verdict.baseline_losses(base["outcomes"], nxt["outcomes"], lambda k: testdiff.gone(a.trunk, a.cand, k),
                                            set(analysis["changed"])) if nxt else ([], [])
    failed_p2p = {f["id"] for f in p2p["failed"]}
    lost = [{"id": t, "candidate": nxt["outcomes"].get(t, "missing"), "message": on_cand.messages.get(t, "")[:verdict.MSG]}
            for t in lost if t not in failed_p2p]  # a p2p failure is already named as one
    out["verdict"], out["reasons"] = verdict.decide(flags, analysis["vacuous"], p2p, f2p, declared, a_run.finished, lost,
                                                    base.get("carried"))
    out["flags"] = flags
    out["evidence"] = {"pass_to_pass": p2p, "fail_to_pass": f2p, "anti_vacuity": analysis["vacuous"], "declared_checks": declared,
                      "passes_on_trunk": guards, "baseline_removed": removed, "baseline_lost": lost}
    out["timings"] = timings
    out["versions"] = versions
    out["next_baseline"] = nxt
    if why:
        out["next_baseline_skipped"] = why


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
        finally:
            a.iso.rm(work, trees.rm)
            trees.rm(a.private)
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
