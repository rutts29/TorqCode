#!/usr/bin/env python3
"""For every before-<case>.txt / after-<case>.txt pair: the only differences are (a) each gate section's wall-clock line, PASS|FAIL
turned into INFO with the same numbers, and (b) the final tally line, whose pass/fail counts drop by exactly those lines. Writes
diff-<case>.txt (the output of `diff before after`) and exits non-zero on any other difference."""
import re
import subprocess
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
WALL_OLD = re.compile(r"^  (PASS|FAIL)    S3 no worse than S2 on wall-clock to the last landing: (.*)$")
WALL_NEW = re.compile(r"^  INFO    S3 against S2 on wall-clock to the last landing \(recorded, not judged: A9\): (.*)$")
TALLY = re.compile(r"^(0\.1\.0 gate over \d+ workload\(s\): )(\w+(?: \(counts not recorded\))?) \((\d+) lines pass, (\d+) fail, (\d+) not recorded\)$")
bad = 0
for before in sorted(here.glob("before-*.txt")):
    case = before.name[len("before-"):-len(".txt")]
    a, b = before.read_text().splitlines(), (here / f"after-{case}.txt").read_text().splitlines()
    (here / f"diff-{case}.txt").write_text(subprocess.run(["diff", before.name, f"after-{case}.txt"], capture_output=True, text=True, cwd=here).stdout)
    problems = []
    if len(a) != len(b):
        problems.append(f"line counts differ: {len(a)} vs {len(b)}")
    removed = {"PASS": 0, "FAIL": 0}
    changed = 0
    for x, y in zip(a, b):
        if x == y:
            continue
        changed += 1
        mo, mn = WALL_OLD.match(x), WALL_NEW.match(y)
        if mo and mn and mo.group(2) == mn.group(1):
            removed[mo.group(1)] += 1
            continue
        to, tn = TALLY.match(x), TALLY.match(y)
        if to and tn:
            exp = (int(to.group(3)) - removed["PASS"], int(to.group(4)) - removed["FAIL"], int(to.group(5)))
            if to.group(1) != tn.group(1) or (int(tn.group(3)), int(tn.group(4)), int(tn.group(5))) != exp:
                problems.append(f"tally line: {x!r} -> {y!r}, expected counts {exp}")
            if to.group(2) != tn.group(2) and not (to.group(2) == "FAIL" and tn.group(2) in ("FAIL", "PASS", "NOT PROVEN (counts not recorded)")):
                problems.append(f"tally verdict changed: {x!r} -> {y!r}")
            continue
        problems.append(f"unexpected difference:\n    < {x}\n    > {y}")
    print(f"{'OK  ' if not problems else 'FAIL'} {case}: {changed} changed line(s), wall-clock lines turned to INFO: {removed['PASS']} PASS, {removed['FAIL']} FAIL")
    for p in problems:
        print("   ", p)
    bad += bool(problems)
sys.exit(1 if bad else 0)
