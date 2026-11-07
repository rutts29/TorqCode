"""Entry point: `fleet_verifier check|baseline`. Stdout is exactly one JSON document; logs go to stderr."""
import argparse
import json
import os
import sys
import tempfile
import time
import traceback

from . import testdiff, trees, verdict
from .runner import PASS, CheckTimeout, run_pytest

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


def timed(fn, *a):
    t = time.monotonic()
    r = fn(*a)
    return r, round(time.monotonic() - t, 2)


def trunk_baseline(a, spec, deadline, work):
    """Full run on trunk: trunk's source with trunk's tests."""
    dst = trees.tree_c(a.trunk, os.path.join(work, "T"))
    try:
        return run_pytest(dst, spec["test_paths"], deadline, spec, work)
    finally:
        trees.rm(dst)


def check(a, spec, deadline, work, out):
    t0, timings, versions = time.monotonic(), {}, {}
    analysis = testdiff.analyse(a.trunk, a.cand, spec["test_paths"], spec.get("harness_patterns"))
    base = spec.get("baseline")
    if base is None:
        log("computing baseline on trunk")
        run = trunk_baseline(a, spec, deadline, work)
        base = baseline_doc(run)
        out["baseline"], timings["baseline_seconds"] = base, run.seconds
        versions = {"python": run.python, "pytest": run.pytest}
    if not base.get("outcomes") or not base.get("finished", True):
        out.update(verdict="error", reasons=[{"code": "baseline_unusable", "message": "trunk produced no complete test results"}])
        return
    log("tree A: candidate source + trunk tests")
    dst = trees.tree_a(a.trunk, a.cand, os.path.join(work, "A"), spec["test_paths"])
    try:
        a_run = run_pytest(dst, spec["test_paths"], deadline, spec, work)
    finally:
        trees.rm(dst)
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
                r = run_pytest(dst, files, deadline, spec, work)
            finally:
                trees.rm(dst)
            timings[f"fail_to_pass_{key}_seconds"] = r.seconds
            if key == "trunk":
                on_trunk = r
            else:
                on_cand = r
    p2p = verdict.pass_to_pass(base["outcomes"], a_run)
    f2p = verdict.fail_to_pass(keys, status, on_trunk, on_cand)
    declared = verdict.declared(spec.get("declared_checks") or [], base["outcomes"], a_run, f2p)
    flags = list(analysis["flags"])
    flags += [{"rule": "changed_test_passes_on_trunk", "level": "info", "file": r["test"].split("::")[0], "line": None,
               "detail": r["test"]} for r in f2p if r["status"] == "changed" and not r["fails_on_trunk"]]
    out["verdict"], out["reasons"] = verdict.decide(flags, analysis["vacuous"], p2p, f2p, declared, a_run.finished)
    out["flags"] = flags
    out["evidence"] = {"pass_to_pass": p2p, "fail_to_pass": f2p, "anti_vacuity": analysis["vacuous"], "declared_checks": declared}
    out["timings"] = timings
    out["versions"] = versions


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
    a = p.parse_args(argv)
    start = time.monotonic()
    out = {"schema_version": SCHEMA, "mode": a.mode, "verdict": "error", "reasons": [], "flags": [], "evidence": {},
           "timings": {}, "versions": {}}
    code = 0
    try:
        spec = load_spec(a.spec)
        deadline = start + float(spec["timeout_seconds"])
        work = tempfile.mkdtemp(prefix="v-", dir=a.work)
        try:
            (check if a.mode == "check" else baseline)(a, spec, deadline, work, out)
        finally:
            trees.rm(work)
    except CheckTimeout:
        out.update(verdict="error", reasons=[{"code": "timeout", "message": "check exceeded timeout_seconds"}])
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


if __name__ == "__main__":
    sys.exit(main())
