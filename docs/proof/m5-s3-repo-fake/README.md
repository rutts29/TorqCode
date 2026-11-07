# Fake S3 on the repo workloads (dspy, fastmcp), 2026-11-07

The m5-multi proof runs S3 on langchain_v1 only. These two runs close the gap: fake agents through the real `fleetd`, the real per-repo verifier container (`fleet-verifier:repo`, `/deps` built from the repo's venv) and the real landing lane, two agents, two tasks each, zero tokens. Both runs: every task landed, hidden tests pass on final trunk, no regressions, no flaky reruns, the workload's quarantine deselected.

| workload | tasks | landed | hidden pass | verifier attempts | wall s |
|---|---|---|---|---|---|
| dspy | evaluate-latency, evaluate-partial | 2/2 | 2/2 | 2 | 612 |
| fastmcp | server-stop, trim-capabilities | 2/2 | 2/2 | 2 | 1302 |

The first fastmcp attempt failed every verification in about 15 s with `baseline_unusable` ("trunk produced no complete test results"). Cause: `verifier/repo/build_deps.py` listed pytest plugins by module path (`xdist.plugin`), so pytest registered xdist under that name; pytest-retry (a fastmcp test dependency) asks `has_plugin("xdist")` before it sets up its xdist workers, found nothing, and every worker died on start with `KeyError: 'server_port'`. The fix lists plugins by entry-point name (`xdist`), which is how autoload registers them. dspy and langchain_v1 have no plugin that looks another up by name, which is why they passed before the fix.

Commands:

```
uv run bench/harness/run.py --workload bench/workloads/dspy    --setup S3 --fake-agent --agents 2 --tasks evaluate-latency,evaluate-partial --fake-own-suite "" --out .work/bench/s3-dspy-fake
uv run bench/harness/run.py --workload bench/workloads/fastmcp --setup S3 --fake-agent --agents 2 --tasks server-stop,trim-capabilities      --fake-own-suite "" --out .work/bench/s3-fastmcp-fake
```
