"""The static pass before (96ee0db) and after the identical-file skip, on real trunk/candidate pairs of the measured
run: the same answer on every pair, and each one's time. Used by scripts/proof/verify-overhead.sh (part `equiv`).

  python3 -I scripts/proof/verify_overhead_equiv.py ROOT RUN_DIR... : one line per job, exit 1 on any difference"""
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


def old_module():
    src = subprocess.run(["git", "-C", ROOT, "show", "96ee0db:verifier/fleet_verifier/testdiff.py"], check=True,
                         capture_output=True, text=True).stdout
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("testdiff_96ee0db", loader=None))
    exec(compile(src, "testdiff_96ee0db.py", "exec"), mod.__dict__)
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
        tmp = tempfile.mkdtemp(prefix="equiv-", dir=os.path.join(ROOT, ".work"))
        try:
            t, c = os.path.join(tmp, "t"), os.path.join(tmp, "c")
            export(os.path.join(repo, "trunk.git"), job["base"], t)
            export(os.path.join(repo, "trunk.git"), job["rebased"], c)
            a, ta = timed(old.analyse, t, c, tp)
            b, tb = timed(new.analyse, t, c, tp)
            same = a == b
            bad += not same
            n += 1
            print(f"  {os.path.basename(os.path.dirname(run_dir))}/{os.path.basename(run_dir)} {job['id']:3} "
                  f"new={len(b['new']):3} changed={len(b['changed']):2} flags={len(b['flags']):2} "
                  f"before {ta:6.1f} s  after {tb:5.1f} s  {'same answer' if same else 'DIFFERENT ANSWER'}", flush=True)
        finally:
            shutil.rmtree(tmp)
print(f"  {n} pairs, {bad} with a different answer")
sys.exit(1 if bad or not n else 0)
