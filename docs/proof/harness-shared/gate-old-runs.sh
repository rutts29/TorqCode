#!/usr/bin/env bash
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true
cd "${1:-$(dirname "$0")/../../..}"
uv run bench/harness/analysis/pilot_rules.py pydantic-ai-long=/mnt/bench/fleet-bench/m010b/pydantic-ai-long:S2=S2-r1+S2-r2+S2-r3,S3=S3-r1+S3-r2+S3-r3 agno=/mnt/bench/fleet-bench/m010b/agno:S2=S2-r1+S2-r2+S2-r3,S3=S3-r1+S3-r2+S3-r3
echo "=== fastmcp-sec (one pair, descriptive) ==="
uv run bench/harness/analysis/pilot_rules.py --pooled fastmcp-sec=/mnt/bench/fleet-bench/m010b/fastmcp-sec:S2=S2-r1,S3=S3-r1
