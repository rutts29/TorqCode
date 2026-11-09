#!/usr/bin/env python3
"""Stub verifier for the scale run: fleetd's verifier_command.

fleetd runs this once per verification attempt with FLEET_JOB, FLEET_ATTEMPT,
FLEET_TRUNK and FLEET_CANDIDATE set. It draws a verdict at the pilot's observed
rates and sleeps a duration drawn from the pilot's verification times of that
verdict, divided by the compression factor, then prints the checker's result
JSON exactly as the container would. A "timeout" verdict sleeps past fleetd's
verify_timeout, so fleetd kills it: that is the verifier-timeout fault.

The draw is seeded by (seed, job, attempt), so a rerun of the same attempt after
a fleetd restart gets a fresh attempt number and an independent draw.

Config: FLEET_SCALE_STUB names a JSON file the driver writes:
  {"compression": C, "seed": s, "verdict": {kind: rate}, "samples": {kind: [s...]},
   "retryable_rate": r, "timeout_s": t}
"""

import json
import os
import random
import sys
import time


def main():
    cfg = json.load(open(os.environ["FLEET_SCALE_STUB"]))
    job, attempt = os.environ["FLEET_JOB"], int(os.environ["FLEET_ATTEMPT"])
    rng = random.Random(f"{cfg['seed']}/{job}/{attempt}")
    kinds = sorted(cfg["verdict"])
    kind = rng.choices(kinds, weights=[cfg["verdict"][k] for k in kinds])[0]
    # injected, not from the pilot (which had none): a flaky first attempt, so the
    # one automatic rerun and the attempt numbers are exercised
    if attempt == 1 and rng.random() < cfg["retryable_rate"]:
        kind = "fail_retryable"
    samples = cfg["samples"].get(kind) or cfg["samples"]["pass"]
    secs = rng.choice(samples) / cfg["compression"]
    if kind == "timeout":
        secs = cfg["timeout_s"] * 3  # fleetd kills it at verify_timeout
    time.sleep(secs)
    if kind == "pass":
        res = {"verdict": "pass", "reasons": []}
    elif kind == "fail_retryable":
        res = {"verdict": "fail", "reasons": [{"code": "pass_to_pass_failed", "message": "stub: flaky failure",
                                                 "tests": ["tests/test_stub.py::test_flaky"]}]}
    else:
        res = {"verdict": "fail", "reasons": [{"code": "new_test_passes_on_trunk", "message": "stub: static failure",
                                                 "tests": [f"tests/test_stub.py::test_{job}"]}]}
    json.dump(res, sys.stdout)


if __name__ == "__main__":
    main()
