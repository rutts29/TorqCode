"""The static pass and the run plan before (fd6b349) and after (this tree) on real trunk/candidate pairs of measured runs:
the same analysis (but the new trunk_imports key), the same plan, the same import set, and each one's time. Used by
scripts/proof/check-cost.sh (part `equiv`).

  python3 -I scripts/proof/check_cost_equiv.py ROOT RUN_DIR... : one line per job, exit 1 on any difference"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = sys.argv[1]
sys.path.insert(0, os.path.join(ROOT, "verifier"))
from fleet_verifier import testdiff as new  # noqa: E402
from fleet_verifier.__main__ import _differing  # noqa: E402  (unchanged by this work)


def old_module():
    src = subprocess.run(["git", "-C", ROOT, "show", "fd6b349:verifier/fleet_verifier/testdiff.py"], check=True,
                         capture_output=True, text=True).stdout
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("testdiff_fd6b349", loader=None))
    exec(compile(src, "testdiff_fd6b349.py", "exec"), mod.__dict__)
    return mod


def export(git_dir, sha, dst):
    os.makedirs(dst)
    archive = subprocess.Popen(["git", "-C", git_dir, "archive", sha], stdout=subprocess.PIPE)
    subprocess.run(["tar", "-x", "-C", dst], stdin=archive.stdout, check=True)
    if archive.wait():
        raise SystemExit(f"git archive {sha} failed")


def timed(fn, *a):
    t = time.monotonic()
    r = fn(*a)
    return r, time.monotonic() - t


old, bad, n = old_module(), 0, 0
for run_dir in sys.argv[2:]:
    repo = os.path.join(run_dir, "fleet-repo", ".fleet")
    cfg = json.load(open(os.path.join(repo, "config.json")))
    tp = cfg["test_paths"]
    for job in json.load(open(os.path.join(run_dir, "fleet-jobs.json"))):
        if not job.get("rebased") or not job.get("base"):
            continue
        tmp = tempfile.mkdtemp(prefix="cc-equiv-", dir=os.path.join(ROOT, ".work"))
        try:
            t, c = os.path.join(tmp, "t"), os.path.join(tmp, "c")
            export(os.path.join(repo, "trunk.git"), job["base"], t)
            export(os.path.join(repo, "trunk.git"), job["rebased"], c)
            a, _ = timed(old.analyse, t, c, tp)
            b, ts = timed(new.analyse, t, c, tp)
            imports = b.pop("trunk_imports")
            differing = _differing(t, c, tp)
            pa, tpa = timed(old.additive, t, c, tp, a, differing)
            pb, tpb = timed(new.additive, t, c, tp, {**b, "trunk_imports": imports}, differing)
            ia, tia = timed(old.test_imports, t, tp)
            ib, tib = timed(new.test_imports, t, tp, imports)
            same = a == b and pa == pb and ia == ib
            bad += not same
            n += 1
            print(f"  {os.path.basename(os.path.dirname(run_dir))}/{os.path.basename(run_dir)} {job['id']:3} plan={pb[0]!s:5} "
                  f"imports={len(ib):3} analysis {'same' if a == b else 'DIFFERENT'}, plan {'same' if pa == pb else 'DIFFERENT'}, "
                  f"import set {'same' if ia == ib else 'DIFFERENT'}; plan {tpa:5.2f} s -> {tpb:5.2f} s, "
                  f"test_imports {tia:5.2f} s -> {tib:5.2f} s (static after {ts:5.2f} s)", flush=True)
        finally:
            subprocess.run(["chmod", "-R", "u+rwX", tmp], check=False)
            shutil.rmtree(tmp, ignore_errors=True)
print(f"  {n} job pairs, {bad} with a different answer")
sys.exit(1 if bad or not n else 0)
