#!/usr/bin/env python3
"""Compare two run.json files for what a run *measured*, leaving out what differs between any two runs of the same thing.

  runjson_diff.py BEFORE/run.json AFTER/run.json [--allow-added PATH ...] [--allow-changed PATH ...]

Paths are generalised (list indices become []). A value is volatile, and not compared, when its key is a duration or a
clock reading (ends in _s or _ms, or is a start time; CPU-seconds and load included), an id that is new every run (run id, session
id, commit SHAs, which follow from commit times), a CPU-seconds figure per agent, or the bytes of a lease_acquire result (its text carries wait seconds).
Everything else must be equal: tokens, costs, counts, statuses, rejections, landings, the slot audit's counts, the config.
Key presence is always compared. Exit 0 when the only differences are the allowed ones, 1 otherwise; every difference is
printed either way. scripts/proof/harness-slots.sh validates it on two runs of the same tree before trusting it.
"""
from __future__ import annotations

import argparse
import json
import re
import sys

VOLATILE_KEYS = {"run_id", "session_id", "started_at", "load_start", "load_end", "sha", "old", "final_sha", "landed_sha"}
VOLATILE_PARTS = (".cpu.per_agent_s.", ".result_bytes.lease_acquire")  # the rest of .cpu (run counts, exits) is compared


def flat(o, p=""):
    if isinstance(o, dict):
        for k, v in o.items():
            yield from flat(v, f"{p}.{k}")
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from flat(v, f"{p}[{i}]")
    else:
        yield p, o


def general(path: str) -> str:
    return re.sub(r"\[\d+\]", "[]", path)


def volatile(path: str) -> bool:
    key = path.rsplit(".", 1)[-1]
    return key.endswith(("_s", "_ms")) or key in VOLATILE_KEYS or any(part in path for part in VOLATILE_PARTS)


def prefixed(path: str, allowed: list[str]) -> bool:
    return any(path == a or path.startswith(a + ".") or path.startswith(a + "[") for a in allowed)


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("before")
    p.add_argument("after")
    p.add_argument("--allow-added", nargs="*", default=[], help="generalised paths (and everything under them) the after run may add")
    p.add_argument("--allow-changed", nargs="*", default=[], help="generalised paths whose value may differ")
    a = p.parse_args(argv)
    before, after = dict(flat(json.load(open(a.before)))), dict(flat(json.load(open(a.after))))
    added = sorted({general(k) for k in after.keys() - before.keys()})
    removed = sorted({general(k) for k in before.keys() - after.keys()})
    changed = sorted({general(k) for k in before.keys() & after.keys() if before[k] != after[k] and not volatile(k)})
    bad_added = [k for k in added if not prefixed(k, a.allow_added)]
    bad_changed = [k for k in changed if not prefixed(k, a.allow_changed)]
    for title, keys, bad in (("added", added, bad_added), ("removed", removed, removed), ("changed (not volatile)", changed, bad_changed)):
        print(f"{title}: {len(keys)} path(s){'' if not keys else ', not allowed: ' + str(len(bad))}")
        for k in keys:
            print(f"  {'NOT ALLOWED ' if k in bad else ''}{k}")
    for k in sorted({k for k in before.keys() & after.keys() if before[k] != after[k] and not volatile(k)}):
        print(f"    {k}: {before[k]!r} -> {after[k]!r}")
    return 1 if bad_added or removed or bad_changed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
