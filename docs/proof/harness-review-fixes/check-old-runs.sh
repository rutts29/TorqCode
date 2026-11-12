#!/usr/bin/env bash
# The gate over the fourteen old runs after the review fixes: every line not in an explained class is identical to the gate
# before them, and the "zero conflicts" lines and tallies equal the gate before a8fe713 (harness-shared/gate-before.txt).
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true
cd "$(dirname "$0")/../../.."
here=docs/proof/harness-review-fixes
bash docs/proof/harness-shared/gate-old-runs.sh > "$here/gate-after.txt" 2>&1
diff "$here/gate-before.txt" "$here/gate-after.txt" > "$here/gate.diff" || true
# Explained classes: the login-source header, the no-adjustment line, the conflict-round header/definitions/notes, the comparison
# INFO line, the two shared-mode conflict lines turning back into "zero conflicts", and the tallies.
unexplained=$(grep -E '^[<>]' "$here/gate.diff" | grep -vE \
  "; login source \['host'\]$|S3 lease_mode \['exclusive'\]$|no run held an agent start for the login|^. -- Conflict rounds, both arms|^.    S[23]: a \`|note, S[23]'s round|conflict rounds per run, S3 (against|beside) S2|no landed change carries conflict markers: 0 marker|no task ends on an unresolved conflict: 0$|PASS      zero conflicts: 0$|lines pass, [0-9]+ fail" || true)
if [ -n "$unexplained" ]; then echo "UNEXPLAINED DIFF LINES:"; echo "$unexplained"; exit 1; fi
want=$(grep -E "zero conflicts|lines pass" docs/proof/harness-shared/gate-before.txt)
got=$(grep -E "zero conflicts|lines pass" "$here/gate-after.txt")
[ "$want" = "$got" ] || { echo "zero-conflicts lines or tallies differ from the gate before a8fe713"; diff <(echo "$want") <(echo "$got"); exit 1; }
grep -q "no landed change carries conflict markers" "$here/gate-after.txt" && { echo "a shared-mode line printed for an exclusive run"; exit 1; }
echo "OK: $(grep -c '^[<>]' "$here/gate.diff") diff lines, all in explained classes; zero-conflicts lines and tallies as before a8fe713"
