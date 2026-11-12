#!/usr/bin/env python3
"""The 0.1.0 gate's per-run lines for one S3 run directory, without a paired S2 arm (a fake-agent or smoke run).

  uv run bench/harness/analysis/run_gate.py <S3 run dir> [--wait-s=N]

Prints the run's lease mode, its conflicts block and the same lines pilot_rules.py prints per S3 run (gate_lines, conflict
lines, nothing landed outside a lease). The comparison lines need S2 runs and pooled mode; they are not here.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import conflicts  # noqa: E402
import friendliness  # noqa: E402
import pilot_rules  # noqa: E402


def main(argv: list[str]) -> int:
    d = Path(argv[0])
    wait_s = next((float(a.split("=", 1)[1]) for a in argv[1:] if a.startswith("--wait-s=")), None)
    run = json.loads((d / "run.json").read_text())
    c = conflicts.of(run, d)
    print(f"{d}: setup {run['setup']}, lease_mode {c['lease_mode']}, fake_agent {run.get('fake_agent')}, complete {run.get('complete')}")
    print(conflicts.summary_line(c))
    for r in c["rounds"]:
        print(f"  round: {r['task']} {r['kind']} ({r['seen']}) job={r['job']} resubmitted={r['resubmitted']} landed={r['resolved_and_landed']} "
              f"calls={r['calls_by_tool']} tokens={r['tokens_total']:,} ${r['cost_usd']:.4f} {r['wall_s']:.1f}s [{r['token_basis']}]")
    fails = 0
    for status, what, detail in pilot_rules.gate_lines(friendliness.of(run, d), wait_s, c) + [pilot_rules.lease_line(run)]:
        print(f"  {status:9s} {what}: {detail}")
        fails += status == "FAIL"
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
