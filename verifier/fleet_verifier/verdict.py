"""Turn run outcomes and static findings into evidence, reasons and one verdict.

Precedence: error > fail > needs_human > pass. A baseline-passing test that did not report
(deselected, collection error, process killed) counts as failed, never as absent.
"""
from .runner import PASS

MSG = 600
CAP = 200


def timeout_reason(running, seconds):
    """The whole-check limit ran out. Name the tests that were running: an agent can act on a test, not on a clock."""
    at, shown = f"at {round(seconds)} s", list(running)[:CAP]
    if shown:
        names = ", ".join(shown[:5]) + (f" and {len(shown) - 5} more" if len(shown) > 5 else "")
        text = f"{names} still running {at}"
    else:
        text = f"check exceeded {round(seconds)} s with no test running (collection, an import, or a fixture outside any test)"
    return {"code": "timeout", "message": text, "tests": shown}


def ids_for(key, outcomes):
    """Runtime ids of a static test key `file::[Class::]func`; parametrised variants ride along."""
    return {i: o for i, o in outcomes.items() if i == key or i.startswith(key + "[")}


def pass_to_pass(baseline, run):
    """Every test that passed on trunk must pass in tree A (trunk's tests on the candidate's source)."""
    failed = []
    for nid, was in baseline.items():
        if was in PASS and run.outcomes.get(nid) not in PASS:
            failed.append({"id": nid, "baseline": was, "candidate": run.outcomes.get(nid, "missing"),
                           "message": run.messages.get(nid, "")[:MSG]})
    counts = {}
    for o in run.outcomes.values():
        counts[o] = counts.get(o, 0) + 1
    return {"baseline_passed": sum(o in PASS for o in baseline.values()), "executed": len(run.outcomes), "counts": counts,
            "failed": failed[:CAP], "failed_total": len(failed), "collect_errors": {k: v[:MSG] for k, v in run.collect_errors.items()}}


def fail_to_pass(keys, status, on_trunk, on_cand):
    """New tests must fail on trunk and pass on the candidate. Changed tests are reported; only new ones can fail."""
    rows = []
    for key in keys:
        t, c = ids_for(key, on_trunk.outcomes), ids_for(key, on_cand.outcomes)
        fails_before = not t or any(o not in PASS and o != "skipped" for o in t.values())
        # trunk_collected false: the test never ran on trunk (it imports a name only the candidate has), so its failing
        # there proves nothing about behaviour; the static vacuity rules are then all that stands behind it (review A, F5)
        rows.append({"test": key, "status": status[key], "trunk": t, "candidate": c, "fails_on_trunk": fails_before, "trunk_collected": bool(t),
                     "passes_on_candidate": bool(c) and all(o in PASS for o in c.values()),
                     "messages": {i: on_cand.messages[i][:MSG] for i in c if i in on_cand.messages}})
    return rows


def baseline_losses(base, nxt, gone, changed):
    """(removed, lost): the tests that passed in trunk's baseline and do not pass in the candidate's own full result,
    the one that becomes trunk's baseline if it lands (review A, F6). A test the candidate's diff deleted or renamed
    (gone(key)), or a parametrised case that no longer exists because the candidate changed that test, is removed: the
    diff is the recorded reason, and those edits already need a person (test_removed, existing_test_modified). Every
    other one is lost, which the verdict rejects: a passing test never leaves the baseline silently."""
    removed, lost = [], []
    for nid, was in base.items():
        if was not in PASS or nxt.get(nid) in PASS:
            continue
        key = nid.split("[")[0]
        if gone(key) or (nid not in nxt and "[" in nid and key in changed):
            removed.append(nid)
        else:
            lost.append(nid)
    return removed, lost


NOT_OK = ("failed", "error", "incomplete")  # final outcomes that are not a result: xpassed strict is pytest's own "failed"


def full_result(single, a_run, on_cand, c_files, collects):
    """The candidate's whole suite as it ran: (outcomes, messages, collect_errors). One run: tree A is the candidate's
    own tree. Two runs: tree A (trunk's test files on the candidate's source, which still collects a trunk test's new
    parameter cases generated from the candidate's files) outside the files tree C re-ran with the candidate's versions,
    and tree C inside them; also when composed() declines, since a failure in either run is the candidate's. Tree C names
    its files to pytest, which bypasses python_files: only files the full suite collects (collects(rel)) count, so a
    helper module's test_* factory is not judged as a test (finding 9)."""
    if single:
        return a_run.outcomes, a_run.messages, a_run.collect_errors
    replaced = set(c_files)
    keep = lambda d: {k: v for k, v in d.items() if k.split("::")[0] not in replaced}  # noqa: E731
    mine = lambda d: {k: v for k, v in d.items() if collects(k.split("::")[0])}  # noqa: E731
    return ({**keep(a_run.outcomes), **mine(on_cand.outcomes)}, {**keep(a_run.messages), **mine(on_cand.messages)},
            {**keep(a_run.collect_errors), **mine(on_cand.collect_errors)})


def failures_not_on_trunk(base, full, a_run, f2p, lost):
    """Every test that ends failed, errored or unfinished in the candidate's full result, and every collection error,
    that trunk's baseline does not already record the same way, and that no other rule has named: a new parameter case
    of an existing test (generated from files the candidate added), a new case appended to a changed test, a test that
    was skipped on trunk and now runs and fails, a test or file the static pass did not see as new. The rule is that
    the full run of a change that lands holds no failure trunk did not already have; this is its residue after
    pass_to_pass, trunk_regression, passing_test_lost and new_test_fails_on_candidate."""
    outcomes, messages, errors = full
    was = base.get("outcomes") or {}
    # what pass_to_pass names, in full (its evidence list is cut at CAP), then the lost and the new tests
    named = {nid for nid, w in was.items() if w in PASS and a_run.outcomes.get(nid) not in PASS} | {t["id"] for t in lost}
    for r in f2p:
        if r["status"] == "new" and not r["passes_on_candidate"]:
            named |= set(r["candidate"]) | {r["test"]}
    rows = [{"id": nid, "baseline": was.get(nid, "absent"), "candidate": o, "message": messages.get(nid, "")[:MSG]}
            for nid, o in sorted(outcomes.items()) if o in NOT_OK and was.get(nid) not in NOT_OK and nid not in named]
    old_errors, ids = base.get("collect_errors") or {}, named | {r["id"] for r in rows}
    for k, msg in sorted(errors.items()):
        covered = bool(ids) if k == "" else any(i == k or i.startswith(k + "::") or i.startswith(k.rstrip("/") + "/") for i in ids)
        if k not in old_errors and not covered:
            rows.append({"id": k or "(session)", "baseline": "collected", "candidate": "collection error", "message": msg[:MSG]})
    return rows


def passes_on_trunk(f2p):
    """New tests that already pass on trunk: regression guards. Reported always; they reject only when they are all there is."""
    return [r["test"] for r in f2p if r["status"] == "new" and not r["fails_on_trunk"]]


def not_on_trunk_reason(rows):
    """failure_not_on_trunk, its message saying which kind each named test is, so the agent knows where to look."""
    absent = sum(r["baseline"] == "absent" for r in rows)
    errors = sum(r["candidate"] == "collection error" for r in rows)
    other = len(rows) - absent - errors
    parts = []
    if absent:
        parts.append(f"{absent} test(s) did not exist on trunk and fail with your change: a new case of an existing test, usually "
                     "generated from the files or data you added (a parametrisation over a directory or a registry), or a new "
                     "case you appended to a test")
    if other:
        seen = sorted({r["baseline"] for r in rows if r["baseline"] not in ("absent", "collected")})
        parts.append(f"{other} test(s) that trunk records as {' or '.join(seen)} fail with your change")
    if errors:
        parts.append(f"{errors} file(s) fail to collect with your change and collected on trunk")
    return {"code": "failure_not_on_trunk", "tests": [r["id"] for r in rows][:CAP],
            "message": "; ".join(parts) + ". Nothing lands with a failure trunk did not already have: make them pass"}


def declared(checks, baseline, a_run, f2p):
    out, by_key = [], {r["test"]: r for r in f2p}
    for chk in checks:
        nid, kind = chk["node_id"], chk["kind"]
        key = nid.split("[")[0]
        if kind == "keep":
            base = ids_for(key, baseline) if "[" not in nid else {nid: baseline.get(nid)}
            ok, why = bool(base) and all(o in PASS for o in base.values()), "missing on trunk"
            if base:
                why = "failed on trunk" if not all(o in PASS for o in base.values()) else "not passing on candidate"
                ok = ok and all(a_run.outcomes.get(i) in PASS for i in base)
        else:
            row = by_key.get(key)
            ok = bool(row and row["fails_on_trunk"] and row["passes_on_candidate"])
            why = "not new or changed in the candidate" if not row else "passes on trunk" if not row["fails_on_trunk"] else "fails on candidate"
        out.append({"node_id": nid, "kind": kind, "ok": ok, **({} if ok else {"why": why})})
    return out


def decide(flags, vacuous, p2p, f2p, declared_rows, a_finished, lost=(), carried=None, shadowed=(), not_on_trunk=()):
    """Return (verdict, reasons). carried: tests trunk's baseline keeps as required although they fail on trunk itself
    (fleetd would not store a baseline without them, review A, F6); failing one of those is trunk_regression, not the
    candidate's pass_to_pass_failed. shadowed: modules the candidate adds where a test directory's own module is
    looked up (testdiff.shadowed). not_on_trunk: failures_not_on_trunk."""
    fail, human, carried = [], [], carried or {}
    if shadowed:
        fail.append({"code": "test_module_shadowed", "tests": [f"{s['file']} ({s['dir']}/{s['module']})" for s in shadowed][:CAP],
                     "message": f"{len(shadowed)} module(s) at an import root named like a module of a test directory without "
                                "__init__.py: trunk's tests would import yours in place of their own. Rename it"})
    mine = [f["id"] for f in p2p["failed"] if f["id"] not in carried]
    regressed = [f["id"] for f in p2p["failed"] if f["id"] in carried]
    if mine:
        fail.append({"code": "pass_to_pass_failed", "message": f"{p2p['failed_total'] - len(regressed)} test(s) that passed on trunk "
                     "do not pass on the candidate", "tests": mine})
    if regressed:
        since = sorted({str(carried[t].get("since", "?"))[:12] for t in regressed})
        fail.append({"code": "trunk_regression", "tests": regressed,
                     "message": f"{len(regressed)} test(s) stopped passing on trunk itself (since {', '.join(since)}) and stay required: "
                                "nothing lands until a change makes them pass again, a person removes them from trunk, or the human "
                                "accepts them (`fleet baseline accept`)"})
    if lost:
        fail.append({"code": "passing_test_lost", "tests": [t["id"] for t in lost][:CAP],
                     "message": f"{len(lost)} test(s) that passed on trunk do not pass with the candidate's own test files: a passing "
                                "test leaves the baseline only by being deleted or renamed"})
    if not a_finished:
        fail.append({"code": "candidate_run_crashed", "message": "pytest did not finish on the candidate (killed or interpreter exit)"})
    guards = passes_on_trunk(f2p)
    if guards and not any(r["fails_on_trunk"] for r in f2p):  # nothing the change added or sharpened fails without it
        if any(d["kind"] == "establish" for d in declared_rows):  # the task asked for a test that fails without the change
            fail.append({"code": "new_test_passes_on_trunk", "tests": guards,
                         "message": "no new or changed test fails on trunk, so these tests prove nothing about your change: add or sharpen "
                                    "one that fails without it (a new test that passes on trunk is a regression guard and is kept)"})
        else:  # a refactor with tests that pin today's behaviour, or tests that prove nothing: a person tells them apart (finding 12)
            human.append({"code": "regression_guards_only", "tests": guards,
                          "message": "every new test also passes on trunk: right for a refactor that pins today's behaviour, which a "
                                     "person approves; for a feature or a fix, add a test that fails without the change"})
    bad_new = [r["test"] for r in f2p if r["status"] == "new" and not r["passes_on_candidate"]]
    if bad_new:
        # say when the outcome is a skip or an xfail: the agent's own run showed green, so "does not pass" alone names nothing to fix
        idle = sorted({o for r in f2p if r["test"] in bad_new for o in (r.get("candidate") or {}).values() if o in ("skipped", "xfailed")})
        note = f" ({' and '.join(idle)} here: a new test has to run and pass in this environment, so drop the skip or xfail condition or leave the test out)" if idle else ""
        fail.append({"code": "new_test_fails_on_candidate", "message": "new test does not pass on the candidate" + note, "tests": bad_new})
    if not_on_trunk:
        fail.append(not_on_trunk_reason(not_on_trunk))
    if vacuous:
        fail.append({"code": "vacuous_test", "message": "new test only checks existence or asserts nothing",
                     "tests": [f"{v['file']}:{v['line']} {v['test']} ({v['rule']})" for v in vacuous]})
    bad = [d for d in declared_rows if not d["ok"]]
    if bad:
        fail.append({"code": "declared_check_unsatisfied", "message": "declared checks not satisfied",
                     "tests": [f"{d['node_id']} ({d['kind']}: {d['why']})" for d in bad]})
    for rule in dict.fromkeys(f["rule"] for f in flags if f["level"] == "needs_human"):
        hits = [f for f in flags if f["rule"] == rule]
        human.append({"code": rule, "message": "a person must approve this change to tests or harness",
                      "tests": [f"{f['file']}:{f['line'] or '-'} {f['detail']}" for f in hits][:CAP]})
    return ("fail" if fail else "needs_human" if human else "pass"), fail + human
