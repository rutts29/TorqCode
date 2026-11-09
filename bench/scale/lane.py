"""The landing lane's invariants, from the event log, for the lane's configured width.

check.py asks `lane_checks(events, width)`. At width 1 (the serial lane) that is exactly what it
always asserted: every job's lander events form one contiguous block, and each `job_landing`
names the trunk the log has at that point. At width W > 1 (config `verify_width`) jobs interleave
by design and a job behind the head writes `job_landing` before the head lands (its `old` is the
head's commit, not yet trunk), so those two checks would fail on a correct run. What holds
instead (docs/design/0.1.0-batched-verification.md, docs/proof/batched-lane/):

  lane_in_flight_at_most_width          never more than W jobs verifying at once
  landing_chain_cas                     at every `job_landed`, the landing's old ref equals the trunk
                                        the log has, which is the previous landing's new ref
  speculation_lands_on_its_head_or_is_reverified
                                        every job that landed did so on the exact commit it was
                                        verified on: its last verification began after its last
                                        rebase or invalidation, its commit's base is the ref it
                                        landed on, and it landed the commit it was rebased to
  landings_in_queue_order               jobs land in the order they were submitted

Events are dicts with "id", "type" and "p" (the payload). Each check returns (ok, detail).
"""

from __future__ import annotations

import json
from pathlib import Path

LANDER_JOB = {"job_checked", "job_rebased", "job_verify_started", "job_verify_result", "job_parked", "job_landing",
              "job_landed", "job_rejected", "job_restarted", "job_verify_invalidated"}
# Events after which a job's attempt is no longer running.
ENDS_ATTEMPT = {"job_verify_result", "job_rejected", "job_restarted", "job_verify_invalidated", "job_rebased"}


def _trunk_start(e, trunk):
    if e["type"] == "trunk_initialized":
        return e["p"]["tip"]
    if e["type"] == "queue_resumed" and e["p"].get("tip"):
        return e["p"]["tip"]  # a human accepted a move outside fleetd
    return trunk


def serial_lane(evs):
    """Width 1: one job at a time, in contiguous blocks, each landing on the trunk the log has."""
    seq = [e["p"]["job"] for e in evs if e["type"] in LANDER_JOB and e["type"] != "job_verify_invalidated"]
    done, cur, interleaved = set(), None, []
    for j in seq:
        if j != cur:
            if j in done:
                interleaved.append(j)
            if cur is not None:
                done.add(cur)
            cur = j
    out = {"lane_serial": (not interleaved, f"{len(set(seq))} jobs worked; interleaved: {interleaved[:5]}")}
    trunk, bad, new_of = None, [], {}
    for e in evs:
        trunk = _trunk_start(e, trunk)
        if e["type"] == "job_landing":
            new_of[e["p"]["job"]] = e["p"]["new"]
            if e["p"]["old"] != trunk:
                bad.append((e["p"]["job"], e["p"]["old"], trunk))
        elif e["type"] == "job_landed":
            trunk = new_of[e["p"]["job"]]
    out["landing_chain_cas"] = (not bad, f"bad: {bad[:3]}")
    return out


def batched_lane(evs, width):
    """Width W > 1: at most W verifying, a chain of CAS landings, no landing on a stale verification."""
    trunk, running, peak = None, set(), 0
    landing, rebased = {}, {}  # job -> (old, new) / (base, rebased commit)
    last_start, last_break = {}, {}
    chain_bad, stale, wrong_base, order = [], [], [], []
    landed = speculative = invalidated = 0
    for e in evs:
        t, p = e["type"], e["p"]
        trunk = _trunk_start(e, trunk)
        j = p.get("job")
        if t == "job_verify_started":
            running.add(j)
            last_start[j] = e["id"]
            peak = max(peak, len(running))
        elif t in ENDS_ATTEMPT:
            running.discard(j)
        if t == "job_rebased":
            rebased[j] = (p.get("base"), p.get("rebased"), bool(p.get("speculative_on")))
            last_break[j] = e["id"]
        elif t == "job_verify_invalidated":
            invalidated += 1
            last_break[j] = e["id"]
        elif t == "job_landing":
            landing[j] = (p["old"], p["new"])
        elif t == "job_landed":
            old, new = landing[j]
            if old != trunk:
                chain_bad.append((j, old, trunk))
            base, commit, spec = rebased.get(j, (None, None, False))
            if last_start.get(j, -1) < last_break.get(j, 0):
                stale.append((j, "verified before its last rebase or invalidation"))
            if base != old or commit != new:
                wrong_base.append((j, f"verified {commit} on {base}, landed {new} on {old}"))
            trunk = new
            landed += 1
            speculative += spec
            order.append(int(j[1:]))
    return {
        "lane_in_flight_at_most_width": (peak <= width, f"width {width}; peak in flight {peak}"),
        "landing_chain_cas": (not chain_bad, f"{landed} landings; old != trunk at job_landed: {chain_bad[:3]}"),
        "speculation_lands_on_its_head_or_is_reverified": (
            not stale and not wrong_base,
            f"{speculative} of {landed} landings were verified behind the head; {invalidated} invalidations; stale {stale[:3]}; wrong base {wrong_base[:3]}"),
        "landings_in_queue_order": (order == sorted(order), f"landed order {order[:12]}"),
    }


def lane_checks(evs, width):
    return serial_lane(evs) if width <= 1 else batched_lane(evs, width)


def configured_width(fleet_dir) -> int:
    """verify_width from the run's .fleet/config.json; the file or the key absent is the serial lane."""
    path = Path(fleet_dir) / "config.json"
    if not path.exists():
        return 1
    return max(1, int(json.loads(path.read_text()).get("verify_width") or 1))
