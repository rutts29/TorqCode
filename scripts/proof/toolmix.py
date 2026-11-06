import json, glob, os, collections, sys
root = os.path.expanduser("~/.claude/projects")
files = [f for f in glob.glob(root + "/*/*.jsonl") if os.path.getsize(f) > 200_000]
tot = collections.Counter(); per = []; edits_via = collections.Counter()
for f in files:
    c = collections.Counter(); head = None
    try:
        for line in open(f, errors="replace"):
            if '"tool_use"' not in line: continue
            try: o = json.loads(line)
            except Exception: continue
            m = o.get("message") or {}
            if o.get("isSidechain"): continue
            for b in (m.get("content") or []) if isinstance(m.get("content"), list) else []:
                if b.get("type") == "tool_use":
                    n = b.get("name", "?")
                    if n.startswith("mcp__"): n = "mcp"
                    c[n] += 1
    except Exception: continue
    if sum(c.values()) >= 50:
        per.append((f, c)); tot.update(c)
print("sessions with >=50 tool calls:", len(per))
T = sum(tot.values())
for n, k in tot.most_common(14): print(f"  {n:14s} {k:7d} {100*k/T:5.1f}%")
has_grep = sum(1 for _, c in per if c["Grep"] or c["Glob"])
print("sessions that used Grep or Glob at all:", has_grep, "of", len(per))
shares = sorted(100*c["Bash"]/sum(c.values()) for _, c in per)
ed = sorted(100*(c["Edit"]+c["Write"]+c["MultiEdit"])/sum(c.values()) for _, c in per)
rd = sorted(100*c["Read"]/sum(c.values()) for _, c in per)
q = lambda a, p: a[int(p*(len(a)-1))]
print("Bash share per session  p10/p50/p90: %.0f / %.0f / %.0f %%" % (q(shares,.1), q(shares,.5), q(shares,.9)))
print("Edit+Write share        p10/p50/p90: %.0f / %.0f / %.0f %%" % (q(ed,.1), q(ed,.5), q(ed,.9)))
print("Read share              p10/p50/p90: %.0f / %.0f / %.0f %%" % (q(rd,.1), q(rd,.5), q(rd,.9)))
print("sessions with zero Edit/Write:", sum(1 for _, c in per if c["Edit"]+c["Write"]+c["MultiEdit"] == 0))
