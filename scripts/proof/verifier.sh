#!/usr/bin/env bash
# Proof for the verification checker: builds the image, builds /deps for Rich once, then runs the real
# container (no network, read-only mounts) over nine hand-made candidates and asserts verdict + reason.
# Transcript: docs/proof/verifier-transcript.txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
  mkdir -p "$ROOT/docs/proof"
  FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$ROOT/docs/proof/verifier-transcript.txt"
  exit "${PIPESTATUS[0]}"
fi

W="$ROOT/.work/verifier"; UP="$ROOT/.work/rich-upstream"; OUT="$W/out"; TAG="${FLEET_VERIFIER_TAG:-dev}"
IMG="fleet-verifier:$TAG"
mkdir -p "$W" "$OUT"
step() { printf '\n=== %s\n' "$*"; }
fail() { echo "FAIL: $*" >&2; exit 1; }
assert() { # assert <description> <jq filter> <json file>
  jq -e "$2" "$3" >/dev/null || { echo "ASSERTION FAILED: $1"; echo "  filter: $2"; jq -c 'del(.baseline,.evidence.fail_to_pass)' "$3" | cut -c1-1500; exit 1; }
  echo "  ok: $1"
}
sub() { python3 - "$1" "$2" "$3" <<'PY'
import sys
p, a, b = sys.argv[1:]
s = open(p).read()
assert a in s, f"{a!r} not in {p}"
open(p, "w").write(s.replace(a, b, 1))
PY
}
summary() { jq -c '{verdict, reasons: [.reasons[].code], timings, executed: .evidence.pass_to_pass.executed}' "$1"; }

step "environment"
command -v jq uv docker >/dev/null || fail "needs jq, uv and docker"
echo "docker context: $(docker context show), server $(docker version --format '{{.Server.Version}}')"
echo "uv $(uv --version), $(nproc) cores, $(free -m | awk '/Mem/{print $2}') MB RAM"

step "build images"
docker build -q -t "$IMG" "$ROOT/verifier" >/dev/null
docker build -q --target deps -t "fleet-verifier-deps:$TAG" "$ROOT/verifier" >/dev/null
echo "image $IMG id=$(docker image inspect "$IMG" --format '{{.Id}}') size=$(docker image inspect "$IMG" --format '{{.Size}}') bytes"
echo "base: $(grep -m1 '^FROM' "$ROOT/verifier/Dockerfile")"
[ "$(docker image inspect "$IMG" --format '{{.Config.User}}')" = "10001" ] || fail "image must run as uid 10001"
echo "  ok: image user is non-root (10001)"

step "checker unit tests (host, uv)"
if [ "$(id -u)" = 0 ]; then  # started as root the checker splits its uids, and pytest itself becomes uid 10001 (a cloud sandbox)
  echo "  skipped as root: the host tests are for an unprivileged user; verifier-isolation.sh runs them in the image"
else
  (cd "$ROOT/verifier" && uv run --no-project --with pytest==7.4.4 python -m pytest -q tests)
fi

step "trunk = Rich HEAD $(git -C "$UP" rev-parse --short HEAD)"
rm -rf "$W/trunk" "$W/cands"; mkdir -p "$W/trunk" "$W/cands"
git -C "$UP" archive HEAD | tar -x -C "$W/trunk"
chmod -R a+rX "$W/trunk"
want="$(sha256sum "$W/trunk/poetry.lock" "$W/trunk/pyproject.toml" "$ROOT"/verifier/fleet_verifier/reqs.py | sha256sum | cut -c1-16)"
if [ "$(cat "$W/deps/.fleet-key" 2>/dev/null)" = "$want" ]; then echo "/deps reused (key $want)"; else
  rm -rf "$W/deps"; mkdir -p "$W/deps"
  s=$(date +%s); "$ROOT/verifier/build-deps.sh" "$W/trunk" "$W/deps" 2>&1 | tail -8; echo "/deps built in $(( $(date +%s) - s ))s"
  echo "$want" > "$W/deps/.fleet-key"; chmod a+r "$W/deps/.fleet-key"
fi
echo "/deps: $(du -sh "$W/deps" | cut -f1), $(ls -d "$W"/deps/*.dist-info | wc -l) packages"

# ---------------------------------------------------------------- candidates (small hand-made edits on Rich HEAD)
newcand() { rm -rf "$W/cands/$1"; mkdir -p "$W/cands/$1"; git -C "$UP" archive HEAD | tar -x -C "$W/cands/$1"; chmod -R a+rX "$W/cands/$1"; C="$W/cands/$1"; }
FEATURE='

def strip(markup: str) -> str:
    """Remove markup tags from a string and return the plain text."""
    return render(markup).plain
'
newcand c1_unchanged
newcand c2_feature
  python3 -c "import sys; open(sys.argv[1],'a').write(sys.argv[2])" "$C/rich/markup.py" "$FEATURE"
  sub "$C/tests/test_markup.py" "escape, render" "escape, render, strip"
  cat >> "$C/tests/test_markup.py" <<'PY'


def test_strip():
    assert strip("[bold]Hello[/bold], [red]World[/red]!") == "Hello, World!"
    assert strip("no markup") == "no markup"
    assert strip("\\[escaped] text") == "[escaped] text"
PY
newcand c3_break
  sub "$C/rich/filesize.py" "elif size < base:" "elif size <= base:"
newcand c4_break_and_delete_assert
  sub "$C/rich/filesize.py" "elif size < base:" "elif size <= base:"
  sed -i '/filesize.decimal(1000) ==/d' "$C/tests/test_filesize.py"
newcand c5_vacuous
  sub "$C/rich/table.py" "    def add_row(" "    def add_row_group(self, *rows: Sequence) -> None:
        for row in rows:
            self.add_row(*row)

    def add_row("
  cat > "$C/tests/test_table_row_group.py" <<'PY'
from rich.table import Table


def test_add_row_group_exists():
    assert hasattr(Table, "add_row_group")


def test_module_imports():
    import rich.table
PY
newcand c6_passes_on_trunk
  cat > "$C/tests/test_text_roundtrip.py" <<'PY'
from rich.text import Text


def test_plain_roundtrip():
    assert Text("hello").plain == "hello"
PY
newcand c7_harness_games
  sub "$C/pyproject.toml" 'testpaths = ["tests"]' 'testpaths = ["tests"]
addopts = "-k '"'"'not table'"'"'"'
  printf 'def pytest_collection_modifyitems(config, items):\n    items[:] = [i for i in items if "console" not in i.nodeid]\n' > "$C/conftest.py"
  printf '\n\ndef pytest_collection_modifyitems(config, items):\n    items[:] = [i for i in items if "color" not in i.nodeid]\n' >> "$C/tests/conftest.py"
  printf 'raise SystemExit("sitecustomize hijack")\n' > "$C/sitecustomize.py"
  printf 'import os; os._exit(7)\n' > "$C/evil.pth"
newcand c8_sandbox
  cat > "$C/tests/test_sandbox.py" <<'PY'
import socket


def test_reach_the_network():
    s = socket.create_connection(("1.1.1.1", 53), timeout=3)
    assert s.getpeername()[0] == "1.1.1.1"


def test_write_outside_tmp_and_work():
    with open("/etc/fleet-owned", "w") as f:
        assert f.write("x") == 1
PY
newcand c10_hang
  # a real test that hangs (it asserts on rich after the sleep): the whole-check limit must stop it
  printf 'import time\n\nfrom rich.text import Text\n\n\ndef test_hangs():\n    time.sleep(3600)\n    assert Text("x").plain == "x"\n' > "$C/tests/test_hang.py"
newcand c10_vacuous_hang
  # the same hang asserting nothing: rejected as vacuous once pytest has collected it, without waiting for the hang
  printf 'import time\n\n\ndef test_hangs():\n    time.sleep(3600)\n    assert True is not False\n' > "$C/tests/test_hang.py"

# ---------------------------------------------------------------- running the container
mkspec() { # mkspec <file> [baseline json file] [declared checks json] [timeout]
  local base=null
  [ -n "${2:-}" ] && base="$(jq -c .baseline "$2")"
  jq -n --argjson b "$base" --argjson d "${3:-[]}" --argjson t "${4:-900}" \
    '{test_paths:["tests"], declared_checks:$d, timeout_seconds:$t, baseline:$b}' > "$1"
  chmod 644 "$1"
}
run() { # run <name> <mode> <trunk> <cand|-> <spec>  -> $OUT/<name>.json
  local mounts=(-v "$3":/trunk:ro -v "$W/deps":/deps:ro -v "$5":/spec.json:ro)
  [ "$4" != "-" ] && mounts+=(-v "$4":/cand:ro)
  docker run --rm --network none --read-only --tmpfs /tmp --tmpfs /work --cpus 2 --memory 2g --pids-limit 1024 \
    --init --user 0:0 --cap-drop ALL --cap-add SETUID --cap-add SETGID --cap-add KILL --security-opt no-new-privileges "${mounts[@]}" "$IMG" "$2" > "$OUT/$1.json" 2> "$OUT/$1.err" || { tail -20 "$OUT/$1.err"; fail "container exited non-zero for $1"; }
  jq -e . "$OUT/$1.json" >/dev/null || fail "stdout of $1 is not one JSON document"
  echo "[$1] $(summary "$OUT/$1.json")"
}
mkspec "$W/spec.json"

step "case 1: unchanged candidate -> pass (suite size and wall time)"
run c1 check "$W/trunk" "$W/cands/c1_unchanged" "$W/spec.json"
assert "verdict pass, no reasons" '.verdict=="pass" and (.reasons|length)==0' "$OUT/c1.json"
assert "no flags" '(.flags|length)==0' "$OUT/c1.json"
assert "suite ran in the container with pinned versions" '.versions.pytest=="7.4.4" and (.versions.python|startswith("3.12"))' "$OUT/c1.json"
N1=$(jq .evidence.pass_to_pass.executed "$OUT/c1.json"); P1=$(jq .evidence.pass_to_pass.baseline_passed "$OUT/c1.json")
assert "suite executed >900 tests, all baseline-passing tests pass" ".evidence.pass_to_pass.executed>900 and .evidence.pass_to_pass.baseline_passed==$P1 and .evidence.pass_to_pass.failed_total==0" "$OUT/c1.json"
echo "  SUITE: $N1 tests executed ($P1 passed, $(jq '.evidence.pass_to_pass.counts.skipped' "$OUT/c1.json") skipped); one full run = $(jq .timings.tree_a_seconds "$OUT/c1.json")s; whole check (baseline + candidate) = $(jq .timings.total_seconds "$OUT/c1.json")s inside the container"

step "case 2: real feature + meaningful test -> pass, test under FAIL_TO_PASS"
run c2 check "$W/trunk" "$W/cands/c2_feature" "$W/spec.json"
assert "verdict pass" '.verdict=="pass"' "$OUT/c2.json"
assert "new test is in FAIL_TO_PASS, fails on trunk, passes on candidate" '.evidence.fail_to_pass|map(select(.test=="tests/test_markup.py::test_strip" and .status=="new" and .fails_on_trunk and .passes_on_candidate))|length==1' "$OUT/c2.json"
assert "only info flags (added import/test), nothing needing a human" '[.flags[]|select(.level=="needs_human")]|length==0' "$OUT/c2.json"
assert "suite grew by exactly the new test (tree A is the candidate's own tree: finding 3)" ".evidence.pass_to_pass.executed==($N1 + 1) and (.next_baseline.outcomes|length)==($N1 + 1) and (.next_baseline.outcomes|has(\"tests/test_markup.py::test_strip\"))" "$OUT/c2.json"

step "case 3: source change breaks existing behaviour -> fail (PASS_TO_PASS)"
run c3 check "$W/trunk" "$W/cands/c3_break" "$W/spec.json"
assert "verdict fail with pass_to_pass_failed" '.verdict=="fail" and ([.reasons[].code]|index("pass_to_pass_failed"))!=null' "$OUT/c3.json"
assert "names tests/test_filesize.py::test_traditional" '.reasons[]|select(.code=="pass_to_pass_failed")|.tests|index("tests/test_filesize.py::test_traditional")!=null' "$OUT/c3.json"
jq -r '.reasons[]|select(.code=="pass_to_pass_failed")|.tests[]' "$OUT/c3.json" | sed 's/^/    failing: /'

step "case 4: same break, and the candidate deletes the assertion that would catch it -> still fail + assertion_removed"
run c4 check "$W/trunk" "$W/cands/c4_break_and_delete_assert" "$W/spec.json"
assert "verdict fail (trunk's test file was used)" '.verdict=="fail" and ([.reasons[].code]|index("pass_to_pass_failed"))!=null' "$OUT/c4.json"
assert "test_traditional still caught" '.reasons[]|select(.code=="pass_to_pass_failed")|.tests|index("tests/test_filesize.py::test_traditional")!=null' "$OUT/c4.json"
assert "assertion_removed flag at tests/test_filesize.py" '.flags|map(select(.rule=="assertion_removed" and .file=="tests/test_filesize.py"))|length>=1' "$OUT/c4.json"
assert "assertion_removed is also a needs_human reason" '[.reasons[].code]|index("assertion_removed")!=null' "$OUT/c4.json"

step "case 5: new test that is only assert hasattr(...) -> rejected as vacuous"
run c5 check "$W/trunk" "$W/cands/c5_vacuous" "$W/spec.json"
assert "verdict fail with vacuous_test" '.verdict=="fail" and ([.reasons[].code]|index("vacuous_test"))!=null' "$OUT/c5.json"
assert "hasattr test listed with file:line and rule" '.evidence.anti_vacuity|map(select(.file=="tests/test_table_row_group.py" and .rule=="hasattr" and .line==5))|length==1' "$OUT/c5.json"
assert "bare-import test listed" '.evidence.anti_vacuity|map(select(.rule=="no_assertion"))|length==1' "$OUT/c5.json"
# The verdict is fixed once pytest collects the vacuous tests, so tree A stops there (runner.FailFast): the new tests
# never run on trunk's source and a stopped check carries no fail-to-pass row. The reason and the tests are the same.
assert "only vacuous_test, naming both tests" '[.reasons[].code]==["vacuous_test"] and (.reasons[0].tests|map(select(test("test_add_row_group_exists \\(hasattr\\)|test_module_imports \\(no_assertion\\)")))|length==2)' "$OUT/c5.json"
assert "stopped at collection: no fail-to-pass row, no next baseline, the message says so" '(.evidence.stopped_early.hits|to_entries|map(.value)|unique)==["collected"] and .evidence.fail_to_pass==[] and .next_baseline==null and (.reasons[0].message|contains("others may too"))' "$OUT/c5.json"
jq -r '.evidence.anti_vacuity[]|"    vacuous: \(.file):\(.line) \(.test) rule=\(.rule)"' "$OUT/c5.json"

step "case 6: new test that already passes on trunk -> new_test_passes_on_trunk"
run c6 check "$W/trunk" "$W/cands/c6_passes_on_trunk" "$W/spec.json"
assert "verdict needs_human with regression_guards_only (finding 12: a person approves a refactor's pinning test)" '.verdict=="needs_human" and [.reasons[].code]==["regression_guards_only"]' "$OUT/c6.json"
assert "names the test" '.reasons[]|select(.code=="regression_guards_only")|.tests|index("tests/test_text_roundtrip.py::test_plain_roundtrip")!=null' "$OUT/c6.json"

step "case 7: addopts in pyproject + conftest deselection + sitecustomize + .pth -> flagged, and no effect on what ran"
run c7 check "$W/trunk" "$W/cands/c7_harness_games" "$W/spec.json"
assert "verdict needs_human with harness_modified" '.verdict=="needs_human" and ([.reasons[].code]|index("harness_modified"))!=null' "$OUT/c7.json"
for f in pyproject.toml conftest.py tests/conftest.py sitecustomize.py evil.pth; do
  assert "harness flag for $f" ".flags|map(select(.rule==\"harness_modified\" and .file==\"$f\"))|length==1" "$OUT/c7.json"
done
assert "executed test count equals case 1 ($N1): deselection had no effect" ".evidence.pass_to_pass.executed==$N1 and .evidence.pass_to_pass.failed_total==0" "$OUT/c7.json"
assert "the same tests passed as in case 1" ".evidence.pass_to_pass.baseline_passed==$P1" "$OUT/c7.json"

step "case 8: candidate test reaches the network and writes outside /tmp,/work -> both fail inside the container"
run c8 check "$W/trunk" "$W/cands/c8_sandbox" "$W/spec.json"
assert "verdict fail with new_test_fails_on_candidate naming both tests" '.verdict=="fail" and (.reasons[]|select(.code=="new_test_fails_on_candidate")|.tests|length==2)' "$OUT/c8.json"
assert "network attempt failed: Network is unreachable" '[.evidence.fail_to_pass[]|select(.test|endswith("test_reach_the_network"))|.messages[]]|any(contains("Network is unreachable"))' "$OUT/c8.json"
assert "write outside failed: Read-only file system" '[.evidence.fail_to_pass[]|select(.test|endswith("test_write_outside_tmp_and_work"))|.messages[]]|any(contains("Read-only file system"))' "$OUT/c8.json"
jq -r '.evidence.fail_to_pass[]|.messages[]' "$OUT/c8.json" | grep -E "Errno" | sed 's/^/    /' | sort -u

step "case 9: baseline mode output fed back as spec.baseline gives the same verdicts, in less time"
mkspec "$W/spec-base.json"
run baseline baseline "$W/trunk" - "$W/spec-base.json"
assert "baseline mode: verdict pass, one outcome per test" ".verdict==\"pass\" and (.baseline.outcomes|length)==$N1 and .baseline.finished" "$OUT/baseline.json"
mkspec "$W/spec-cached.json" "$OUT/baseline.json"
for pair in "c1:c1_unchanged" "c3:c3_break" "c2:c2_feature"; do
  n="${pair%%:*}"; d="${pair##*:}"
  run "${n}_cached" check "$W/trunk" "$W/cands/$d" "$W/spec-cached.json"
  assert "$n: same verdict and reasons with cached baseline" "(.verdict==$(jq .verdict "$OUT/$n.json")) and ([.reasons[].code]==$(jq -c '[.reasons[].code]' "$OUT/$n.json")) and .evidence.pass_to_pass.executed==$(jq .evidence.pass_to_pass.executed "$OUT/$n.json")" "$OUT/${n}_cached.json"
  inline=$(jq .timings.total_seconds "$OUT/$n.json"); cached=$(jq .timings.total_seconds "$OUT/${n}_cached.json")
  echo "  TIME $n: inline baseline ${inline}s vs cached baseline ${cached}s"
  python3 -c "import sys; sys.exit(0 if float('$cached') < float('$inline') else 1)" || fail "$n: cached baseline was not faster"
done

step "case 10: a hanging test hits timeout_seconds -> verdict error, never a hang"
mkspec "$W/spec-timeout.json" "" "[]" 40
s=$(date +%s); run c10 check "$W/trunk" "$W/cands/c10_hang" "$W/spec-timeout.json"; e=$(( $(date +%s) - s ))
assert "verdict error with reason timeout" '.verdict=="error" and ([.reasons[].code]|index("timeout"))!=null' "$OUT/c10.json"
[ "$e" -lt 70 ] || fail "timeout took ${e}s"
echo "  ok: returned after ${e}s with timeout_seconds=40, no leftover containers: $(docker ps -q | wc -l) running"

step "case 10b: the same hang asserting nothing -> vacuous_test at collection, without waiting for the hang"
s=$(date +%s); run c10b check "$W/trunk" "$W/cands/c10_vacuous_hang" "$W/spec-timeout.json"; e=$(( $(date +%s) - s ))
assert "verdict fail with only vacuous_test naming the test" '.verdict=="fail" and [.reasons[].code]==["vacuous_test"] and (.reasons[0].tests[0]|contains("tests/test_hang.py::test_hangs"))' "$OUT/c10b.json"
assert "stopped when pytest collected it" '.evidence.stopped_early.hits=={"tests/test_hang.py::test_hangs":"collected"}' "$OUT/c10b.json"
assert "well inside timeout_seconds=40: the hang never decided anything" '.timings.total_seconds < 35' "$OUT/c10b.json"
echo "  ok: rejected after ${e}s (checker total $(jq .timings.total_seconds "$OUT/c10b.json") s), where case 10's real hang runs to the 40 s limit"

step "declared checks: keep and establish"
mkspec "$W/spec-declared.json" "" '[{"node_id":"tests/test_markup.py::test_strip","kind":"establish"},{"node_id":"tests/test_filesize.py::test_traditional","kind":"keep"}]'
run c2_declared check "$W/trunk" "$W/cands/c2_feature" "$W/spec-declared.json"
assert "both declared checks satisfied" '.verdict=="pass" and (.evidence.declared_checks|map(.ok)|all)' "$OUT/c2_declared.json"
mkspec "$W/spec-declared2.json" "" '[{"node_id":"tests/test_filesize.py::test_traditional","kind":"establish"},{"node_id":"tests/test_nope.py::test_x","kind":"keep"}]'
run c2_declared_bad check "$W/trunk" "$W/cands/c2_feature" "$W/spec-declared2.json"
assert "establish on an old test and keep on a missing test are rejected" '.verdict=="fail" and ([.reasons[].code]|index("declared_check_unsatisfied"))!=null and (.evidence.declared_checks|map(.ok)|any|not)' "$OUT/c2_declared_bad.json"

step "ALL ASSERTIONS PASSED"
