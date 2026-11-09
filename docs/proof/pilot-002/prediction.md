# Development rerun of 0.0.2: prediction, written before the run (2026-11-09)

Protocol A7 item 7: this rerun is in-sample (every 0.0.2 fix came from the pilot's 24 tasks) and is never pooled with the pilot. It runs S3 (fleet) and S2 (GitHub-style) on the same 24 tasks, same box, tag `v0.0.2`, random task order with a recorded seed, active-time session budgets, against the pilot's S0 and S4 where a comparison needs them.

**Prediction from review F's calibrated model** (`reviews/adversarial-v0.0.1/F-thesis.md`, ±20%): S3's wall-clock to the last settled task at 0.94–1.11× S2's; per-task cost at 1.00–1.04× S2's. In the pilot S3 was 2.0×, 1.6× and 2.1× S2 on wall-clock to the last landing and 24% dearer per landed passing change.

**What the 0.1.0 gate must show** (`pilot_rules.py`, CLAUDE.md): no blocked lease call longer than the configured 60 s; zero sessions timed out after a lease wait; zero rejections naming nothing; full-suite runs per verification attempt ≤ 1.1; MCP calls per task ≤ 4; zero conflicts, broken-trunk events and regressions; S3 no worse than S2 on cost per landed passing change and wall-clock to the last settled task, hidden-pass counts shown beside.

**What would falsify the repairs:** a blocked call over 60 s (the cap failed), a session that times out waiting (the ticket did not serve), two suites per verification (the baseline was not reused), a rejection naming nothing (the watchdog or the verdict text failed), or S3 outside F's band on either measure.
