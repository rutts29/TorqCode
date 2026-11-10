#!/usr/bin/env bash
# usage: run-legacy.sh before|after|determinism   (any directory)
#   before      : the script as on main (b633b2c) -> before-<case>.txt
#   after       : the working tree's script       -> after-<case>.txt
#   determinism : "before" again into a scratch dir, diffed against before-*.txt (the diff must be empty)
# Cases are the inputs the script accepted before pooled mode; workload order is the published rules.txt's.
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true
root=$(cd "$(dirname "$0")/../../.." && pwd); cd "$root"
mode=${1:?before|after|determinism}
out=docs/proof/analysis-pooled
script=bench/harness/analysis/pilot_rules.py
if [ "$mode" != after ]; then
  script=bench/harness/analysis/.main_pilot_rules.py   # beside the real one: it finds friendliness.py by its own path
  trap 'rm -f "$script"' EXIT
  git show b633b2c:bench/harness/analysis/pilot_rules.py > "$script"
fi
dest=$out; prefix=$mode
if [ "$mode" = determinism ]; then dest=$(mktemp -d); prefix=before; fi

LC=docs/proof/pilot/langchain_v1:S0,S2,S4,S3
DS=docs/proof/pilot/dspy:S0,S2-rerun,S4,S3-rerun
FM=docs/proof/pilot/fastmcp-v2:S0,S2,S4,S3
run() { name=$1; shift; python3 "$script" "$@" > "$dest/$prefix-$name.txt"; }

run pilot            langchain_v1=$LC dspy=$DS fastmcp-v2=$FM
run pilot-16tasks    langchain_v1=$LC dspy=$DS
run pilot-drop       --drop=dspy/stream-cancel langchain_v1=$LC dspy=$DS fastmcp-v2=$FM
run pilot-scoreaspass --score-as-pass=dspy/stream-cancel langchain_v1=$LC dspy=$DS fastmcp-v2=$FM
run pilot-wait60     --wait-s=60 langchain_v1=$LC dspy=$DS fastmcp-v2=$FM
# the development rerun (A7 item 7): its S3 replaces the pilot's (--s3); fastmcp's rerun is incomplete and is not given
run pilot-002        langchain_v1=$LC dspy=$DS --s3=langchain_v1=docs/proof/pilot-002/langchain_v1/S3 --s3=dspy=docs/proof/pilot-002/dspy/S3
run pilot-002-wait60 --wait-s=60 langchain_v1=$LC dspy=$DS --s3=langchain_v1=docs/proof/pilot-002/langchain_v1/S3 --s3=dspy=docs/proof/pilot-002/dspy/S3
# a bare --s3=<dir> with one workload
run pilot-002-bare   dspy=$DS --s3=docs/proof/pilot-002/dspy/S3

if [ "$mode" = determinism ]; then
  for f in "$dest"/before-*.txt; do cmp "$f" "$out/$(basename "$f")"; done && echo "determinism: $(ls "$dest" | wc -l) outputs identical to the committed before-*.txt"
else
  wc -l "$out/$mode"-*.txt
fi
