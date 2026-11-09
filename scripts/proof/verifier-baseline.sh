#!/usr/bin/env bash
# Proof: a landed candidate's own full-suite result becomes the next trunk's baseline, so from the second
# landing on each verification runs the suite once, not twice (langchain/dspy pilot README point 2).
#
#   scripts/proof/verifier-baseline.sh
#   VERIFIER_SRC=dir scripts/proof/verifier-baseline.sh   build the checker image from dir instead of verifier/
#
# Real fleetd, the real verifier container, Rich, the zero-token fake agent: S3, 2 agents, 4 tasks. It asserts:
#   1. the first verification computed trunk's baseline in its own container (2 containers);
#   2. every later one found its baseline in the cache, left there by the landing before it (1 container),
#      and its checker output has no baseline_seconds;
#   3. every landed SHA has a cache entry, and that entry equals what a baseline container run on that SHA
#      reports, test by test (the composed result is right, not only fast);
#   4. each later verification takes clearly less time than the first.
# Every step asserts; any mismatch exits non-zero.
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
cd "$(git rev-parse --show-toplevel)"
export DOCKER_CONTEXT=rootless
export FLEET_VERIFIER_TAG=baseline   # its own image tag: the shared :dev image is not touched
TASKS=panel-title-bg,progress-disabled,proxy-isatty,live-empty  # disjoint files, so the lane, not leases, orders them

stamp=$(date -u +%Y%m%dT%H%M%SZ)
work=$PWD/.work/bench/proof-baseline-$stamp
out=docs/proof/verifier-baseline
mkdir -p "$work" "$out"
transcript=$out/transcript.txt
exec > >(tee "$transcript") 2>&1
section() { printf '\n===== %s =====\n' "$*"; }
die() { echo "PROOF FAILED: $*"; exit 1; }

section "verifier baseline proof $stamp"
echo "commit: $(git rev-parse HEAD); load: $(uptime); cores: $(nproc)"
free -m
avail=$(free -m | awk '/^Mem:/ {print $7}')
(( avail > 4096 )) || die "under 4 GB available; the run needs about 3 GB"

section "1. build the checker image fleet-verifier:$FLEET_VERIFIER_TAG"
src=${VERIFIER_SRC:-verifier}
echo "checker source: $src"
grep -q "def next_baseline" "$src/fleet_verifier/__main__.py" || die "$src has no next_baseline"
docker build -q -t "fleet-verifier:$FLEET_VERIFIER_TAG" "$src" >/dev/null
docker build -q --target deps -t "fleet-verifier-deps:$FLEET_VERIFIER_TAG" "$src" >/dev/null
docker run --rm --entrypoint python "fleet-verifier:$FLEET_VERIFIER_TAG" -c \
  'import fleet_verifier.__main__ as m; assert hasattr(m, "next_baseline"); print("image has next_baseline")'

section "2. S3 fake run: 2 agents, 4 tasks"
uv run bench/harness/run.py --setup S3 --fake-agent --agents 2 --tasks "$TASKS" --fake-own-suite "" --out "$work/run"
fleet=$work/run/fleet-repo/.fleet
cp "$work/run/fleet-jobs.json" "$work/run/run.json" "$out/"
cp "$fleet/verify/slots.jsonl" "$out/slots.jsonl"
mkdir -p "$out/verify"
cp "$fleet"/verify/J*-*.json "$out/verify/"
ls -l "$fleet/cache/baseline"

section "3. one suite per verification from the second landing on"
python3 - "$work/run" <<'PY' || die "suite counts"
import json, sys
from pathlib import Path
run = Path(sys.argv[1]); fleet = run / "fleet-repo" / ".fleet"
jobs = json.loads((run / "fleet-jobs.json").read_text())
slots = {(s["job"], s["attempt"]): s for s in map(json.loads, (fleet / "verify" / "slots.jsonl").read_text().splitlines())}
landed = sorted((j for j in jobs if j["state"] == "landed"), key=lambda j: j["times"]["landing"])
assert len(landed) == 4, f"want 4 landings, got {[(j['id'], j['state']) for j in jobs]}"
cache = fleet / "cache" / "baseline"
print(f"{'job':4} {'trunk':8} {'landed':8} {'baseline':9} {'ctrs':4} {'verify_s':>8} {'tree_a_s':>8}  next_baseline")
first = None
for i, j in enumerate(landed):
    s = slots[(j["id"], j["attempt"])]
    dur = s["ended_at"] - s["started_at"]
    res = json.loads((fleet / "verify" / f"{j['id']}-{j['attempt']}.json").read_text())
    print(f"{j['id']:4} {j['base'][:8]} {j['new'][:8]} {s.get('baseline',''):9} {s['containers']:4} {dur:8.1f} {res['timings']['tree_a_seconds']:8.1f}  {s.get('next_baseline')}")
    assert j["new"] == j["rebased"], "the landed commit is the verified one"
    assert s.get("next_baseline") == "pending", f"{j['id']}: its result was not kept: {s.get('next_baseline')}"
    assert (cache / f"{j['new']}.json").exists(), f"{j['id']}: no baseline for landed {j['new']}"
    assert "baseline_seconds" not in res["timings"] and "baseline" not in res, "the checker never computes a baseline inline"
    if i == 0:
        assert s["baseline"] == "computed" and s["containers"] == 2, f"first landing: {s}"
        first = dur
    else:
        assert j["base"] == landed[i - 1]["new"], f"{j['id']} verified on {j['base']}, not the previous landing"
        assert s["baseline"] == "cached" and s["containers"] == 1, f"{j['id']} ran the suite twice: {s}"
        assert dur < 0.75 * first, f"{j['id']}: {dur:.1f} s is not clearly under the first verification's {first:.1f} s"
# Every verification of the run, landed or not: only the first ran a baseline container.
computed = [k for k, s in slots.items() if s.get("baseline") == "computed"]
assert computed == [(landed[0]["id"], landed[0]["attempt"])], f"baselines computed: {computed}"
print(f"verifications: {len(slots)}; baseline containers: {len(computed)} (the first, after fleet init)")
PY

section "4. each promoted baseline equals a baseline container run on that landed SHA"
python3 - "$work/run" "$out" <<'PY' || die "composed baseline differs from a real one"
import json, os, subprocess, sys, tempfile
from pathlib import Path
run, out = Path(sys.argv[1]), Path(sys.argv[2]); fleet = run / "fleet-repo" / ".fleet"
cfg = json.loads((fleet / "config.json").read_text())
jobs = sorted((j for j in json.loads((run / "fleet-jobs.json").read_text()) if j["state"] == "landed"), key=lambda j: j["times"]["landing"])
deps = [p for p in (fleet / "cache" / "deps").iterdir() if not p.name.startswith("building-")]
assert len(deps) == 1, deps
report = []
for j in jobs[1:] + jobs[:1]:  # the first landing's entry is promoted too; checking it last costs the same
    sha = j["new"]
    with tempfile.TemporaryDirectory(dir=run) as d:
        tree = Path(d) / "trunk"; tree.mkdir()
        subprocess.run(f"git --git-dir={fleet}/trunk.git archive {sha} | tar -x -C {tree}", shell=True, check=True)
        subprocess.run(["chmod", "-R", "a+rX", d], check=True)
        spec = Path(d) / "spec.json"
        spec.write_text(json.dumps({"test_paths": cfg["test_paths"], "declared_checks": [], "timeout_seconds": 900, "baseline": None}))
        os.chmod(spec, 0o644)
        p = subprocess.run(["docker", "run", "--rm", "--pull", "never", "--oom-score-adj=500", "--network", "none", "--read-only",
                            "--tmpfs", "/tmp:rw,exec", "--tmpfs", "/work:rw,exec,size=1g", "--cpus", cfg["verify_cpus"],
                            "--memory", cfg["verify_memory"], "--init", "--user", "0:0", "--cap-drop", "ALL", "--cap-add", "SETUID", "--cap-add", "SETGID", "--cap-add", "KILL", "--security-opt", "no-new-privileges",
                            "-v", f"{tree}:/trunk:ro", "-v", f"{deps[0]}:/deps:ro", "-v", f"{spec}:/spec.json:ro",
                            f"fleet-verifier:{os.environ['FLEET_VERIFIER_TAG']}", "baseline"], capture_output=True, text=True)
    real = json.loads(p.stdout)["baseline"]
    kept = json.loads((fleet / "cache" / "baseline" / f"{sha}.json").read_text())
    diff = sorted(k for k in set(real["outcomes"]) | set(kept["outcomes"]) if real["outcomes"].get(k) != kept["outcomes"].get(k))
    line = f"{j['id']} {sha[:8]}: real {len(real['outcomes'])} tests in {real['seconds']} s, kept {len(kept['outcomes'])} ({kept.get('source')}), differing {len(diff)} {diff[:5]}"
    print(line); report.append(line)
    assert real["finished"] and not diff and real["collect_errors"] == kept["collect_errors"], line
(out / "baseline-equality.txt").write_text("\n".join(report) + "\n")
PY

section "result"
echo "VERIFIER BASELINE PROOF PASSED; transcript at $transcript"
