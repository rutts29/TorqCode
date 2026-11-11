"""For every lease_wait call of 100 s or more in the given S3 run directories: the session's own times (issued, start moved
by the call-start rule of friendliness.session_calls, timed) beside fleetd's log line for the same wait. Protocol A13 item 4.
  uv run python bench/harness/analysis/lease_wait_timing.py <run dir>..."""
import json, re, sys
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import friendliness
def ts(s): return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
for d in map(Path, sys.argv[1:]):
    done = {}  # agent -> completion times of its ticket waits, by fleetd's clock
    for line in (d / "fleetd.log").read_text().splitlines():
        m = re.match(r"time=(\S+) .*path=/v1/leases/tickets/\d+/wait status=(\d+) agent=(\S+)", line)
        if m: done.setdefault(m[3], []).append((ts(m[1]), m[2]))
    print(f"== {d.name}")
    for log in friendliness._all_logs(d):
        agent = log.parent.name
        raw = {}  # tool_use id -> when the session issued it
        for l in log.read_text(errors="replace").splitlines():
            try: ev = json.loads(l)
            except ValueError: continue
            c = (ev.get("message") or {}).get("content")
            for b in c if isinstance(c, list) else []:
                if isinstance(b, dict) and b.get("type") == "tool_use": raw[b.get("id")] = friendliness._when(ev.get("timestamp"))
        issued = sorted(t for t in raw.values() if t)
        for c in friendliness.session_calls(log):
            if c["name"] != "lease_wait" or c["t1"] is None or c["t1"] - c["t0"] < 100: continue
            near = min(done.get(agent, [(0, "?")]), key=lambda x: abs(x[0] - c["t1"]))
            first = max((t for t in issued if t <= c["t0"] + 0.001), default=c["t0"])
            shifted = c["t0"] - first
            print(f"  {agent} {log.name}: issued-to-result {c['t1'] - first:7.1f} s; start moved {shifted:6.1f} s later (an earlier call of the same step was still running); "
                  f"timed {c['t1'] - c['t0']:6.1f} s; fleetd answered {near[1]} {c['t1'] - near[0]:5.2f} s before the session saw the result")
