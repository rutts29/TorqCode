#!/usr/bin/env bash
# Validate the heavy benchmark task set. Every check is an assertion; any failure exits 1.
# Adapted from bench/tasks/validate.sh; the assertions are the same, plus steps 3b, 3c and 7.
#
# usage: validate.sh [rich-upstream-clone] [venv-python] [work-dir]
#   defaults: .work/rich-upstream  .work/tasks-heavy/venv/bin/python  .work/tasks-heavy/validate
#
# Checks:
#   1. build_trunk.sh builds the trunk twice with the same SHA, equal to TRUNK_SHA
#   2. the trunk's own full suite passes with zero failures
#   3. no task's feature leaks into the trunk (feature tokens absent, incl. docs/CHANGELOG)
#   4. on trunk, every hidden FAIL_TO_PASS test fails for the stated reason (not an
#      ImportError/NameError/missing fixture); every PASS_TO_PASS hidden test passes
#   5. per task, trunk + that solution alone + all hidden tests: its hidden tests pass,
#      the full suite passes, and every other task's FAIL_TO_PASS still fails
#   6. all 8 solutions applied in forward, reverse and a seeded shuffled order, with all
#      hidden tests: every patch applies, the full suite passes, the trees are identical
#   3b. docs/ and examples/ on trunk: every rich.* reference resolves (or was already broken at the pin)
#   3c. every name a hidden test relies on is stated in its prompt or already exists on trunk
#   6b. rich/ with all solutions equals the pin, except for 5 lines changed on purpose
#   7. the pin's own full suite passes
#
# Test environment (the reference for the verifier): TERM=unknown, no TTY, COLUMNS,
# LINES, FORCE_COLOR, NO_COLOR, TTY_COMPATIBLE, TTY_INTERACTIVE unset, default order.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
up=$(realpath "${1:-$root/.work/rich-upstream}")
py=$(realpath -s "${2:-$root/.work/tasks-heavy/venv/bin/python}")
work=$(realpath -m "${3:-$root/.work/tasks-heavy/validate}")
expected_sha=$(cat "$here/TRUNK_SHA")
mapfile -t ids < <(python3 -c '
import json,pathlib,sys
ts=[json.loads(p.read_text()) for p in pathlib.Path(sys.argv[1]).glob("*/task.json")]
print("\n".join(t["id"] for t in sorted(ts,key=lambda t:t["order"])))' "$here")

fails=0
check() { # description, command...
	local desc=$1
	shift
	if "$@"; then echo "PASS  $desc"; else echo "FAIL  $desc"; fails=$((fails + 1)); fi
}
run_pytest() { # junit-path, pytest args...
	local junit=$1
	shift
	(cd "$T" && env -u COLUMNS -u LINES -u FORCE_COLOR -u NO_COLOR -u TTY_COMPATIBLE -u TTY_INTERACTIVE \
		TERM=unknown PYTHONDONTWRITEBYTECODE=1 \
		"$py" -m pytest -p no:cacheprovider --color=no -q --junitxml="$junit" "$@" </dev/null >"$junit.log" 2>&1) || true
}
reset_trunk() { git -C "$T" reset -q --hard "$SHA" && git -C "$T" clean -qfdx; }
apply_hidden_all() { local h; for h in "${ids[@]}"; do git -C "$T" apply "$here/$h/hidden_tests.patch" || return 1; done; }

echo "# validate.sh  $(date -u +%FT%TZ)"
echo "# upstream $(git -C "$up" rev-parse HEAD)  python $("$py" -c 'import sys;print(sys.version.split()[0])')  pytest $("$py" -c 'import pytest;print(pytest.__version__)')"
echo "# tasks: ${ids[*]}"
rm -rf "$work"
mkdir -p "$work"
T=$work/trunk

echo "## 1. trunk build"
SHA=$("$here/build_trunk.sh" "$up" "$T" 2>"$work/build.err" | tail -1) || { cat "$work/build.err"; exit 1; }
cat "$work/build.err"
echo "trunk $SHA"
check "trunk SHA equals TRUNK_SHA ($expected_sha)" test "$SHA" = "$expected_sha"
check "trunk parent is the pin" test "$(git -C "$T" rev-parse "$SHA^")" = 9d8f9a372cc5916fd4781fec207ced7ddac2f08f

echo "## 2. trunk full suite"
run_pytest "$work/trunk.xml" tests
check "trunk full suite: zero failures" python3 "$here/check_junit.py" clean "$work/trunk.xml"

echo "## 3. leak check on trunk"
leaks=$(python3 - "$here" <<'EOF'
import json, pathlib, sys
for p in sorted(pathlib.Path(sys.argv[1]).glob("*/task.json")):
    t = json.loads(p.read_text())
    for l in t["leak_check"]:
        print(f"{t['id']}\t{l['token']}\t{l['path'] or '.'}")
EOF
)
leak_ok=0
while IFS=$'\t' read -r id tok path; do
	hits=$(git -C "$T" grep -n -F -e "$tok" -- "$path" || true)
	[[ -e $T/$path ]] || { echo "  LEAK-CHECK PATH MISSING $id: $path"; leak_ok=1; continue; }
	if [[ -n $hits ]]; then
		echo "  LEAK $id: '$tok' found:"; echo "$hits" | sed 's/^/    /'; leak_ok=1
	else
		echo "  ok  $id: '$tok' absent from $path"
	fi
done <<<"$leaks"
check "no feature token from any task present in trunk" test $leak_ok = 0

echo "## 3b. docs and examples references"
git clone -q "$up" "$work/pin"
git -C "$work/pin" checkout -q --detach "$(git -C "$T" rev-parse "$SHA^")"
check "docs/ and examples/ references resolve on trunk, except those already broken at the pin" \
	"$py" "$here/check_refs.py" "$T" "$work/pin"

echo "## 3c. hidden tests against prompts"
check "every name a hidden test relies on is in the prompt or exists on trunk" \
	python3 "$here/check_interface.py" "$here" "$T"

echo "## 4. hidden tests on trunk"
reset_trunk
check "all hidden_tests.patch apply on trunk" apply_hidden_all
mapfile -t hidden_files < <(cd "$T" && ls tests/test_hidden_*.py)
run_pytest "$work/trunk-hidden.xml" "${hidden_files[@]}"
check "FAIL_TO_PASS fail for the right reason; PASS_TO_PASS pass" python3 "$here/check_junit.py" trunk-f2p "$work/trunk-hidden.xml" "$here"

echo "## 5. each solution alone"
for id in "${ids[@]}"; do
	reset_trunk
	if ! git -C "$T" apply "$here/$id/solution.patch"; then check "$id: solution.patch applies on trunk" false; continue; fi
	apply_hidden_all
	run_pytest "$work/solo-$id.xml" tests
	check "$id: own hidden tests pass, full suite passes, other tasks' F2P still fail" \
		python3 "$here/check_junit.py" only-own "$work/solo-$id.xml" "$here" "$id"
done

echo "## 6. all solutions, several orders"
shuffled=$(python3 -c 'import random,sys; x=sys.argv[1:]; random.Random(20261106).shuffle(x); print(" ".join(x))' "${ids[@]}")
reversed=$(printf '%s\n' "${ids[@]}" | tac | tr '\n' ' ')
declare -A trees
for label in forward reverse shuffle; do
	case $label in
	forward) order="${ids[*]}" ;;
	reverse) order=$reversed ;;
	shuffle) order=$shuffled ;;
	esac
	reset_trunk
	ok=0
	for id in $order; do git -C "$T" apply "$here/$id/solution.patch" || { echo "  $id failed to apply after: $order"; ok=1; break; }; done
	check "$label order ($order): all solution patches apply" test $ok = 0
	[[ $ok = 0 ]] || continue
	trees[$label]=$(git -C "$T" add -A && git -C "$T" write-tree)
	apply_hidden_all
	run_pytest "$work/all-$label.xml" tests
	check "$label order: full suite incl. all hidden tests passes" python3 "$here/check_junit.py" clean "$work/all-$label.xml"
done
check "forward/reverse/shuffle produce the same tree" test "${trees[forward]:-x}" = "${trees[reverse]:-y}" -a "${trees[forward]:-x}" = "${trees[shuffle]:-z}"

echo "## 6b. the removals are faithful: rich/ with all solutions equals the pin, except what was changed on purpose"
# highlighter.py: 3 demo lines that used print_json. progress.py: the 2 DownloadColumn defaults in
# wrap_file and open, which became TaskProgressColumn so progress-file-io stands alone.
pin_sha=$(git -C "$T" rev-parse "$SHA^")
actual=$(git -C "$T" diff --numstat "$pin_sha" "${trees[forward]:-HEAD}" -- rich | sort)
expected=$(printf '0\t3\trich/highlighter.py\n2\t2\trich/progress.py')
echo "$actual" | sed 's/^/  /'
check "rich/ differs from the pin only by the 3 demo lines and the 2 default columns" test "$actual" = "$expected"

echo "## 7. the pin itself"
T_SAVED=$T
T=$work/pin
run_pytest "$work/pin.xml" tests
check "pin full suite: zero failures" python3 "$here/check_junit.py" clean "$work/pin.xml"
T=$T_SAVED

echo "## result"
if [[ $fails -eq 0 ]]; then echo "ALL CHECKS PASSED"; else echo "$fails CHECK(S) FAILED"; exit 1; fi
