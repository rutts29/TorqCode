#!/usr/bin/env bash
# Proof for 0.0.3 verifier isolation (docs/design/0.0.3-verifier-isolation.md; review A, F1).
# The verdict must come from somewhere the code under test cannot write. Against the real images and the real
# fleetd on a scratch repo: review A's J1 and J2 verbatim, three more attacks, a hunt for the nonce in everything
# uid 10002 can read, an honest landing with the per-test watchdog firing on a planted sleep, and the one known
# residual (the event pipe) run and recorded, not asserted. Then scripts/proof/verifier.sh on the new image.
# Transcript: docs/proof/verifier-isolation/transcript.txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PROOF="$ROOT/docs/proof/verifier-isolation"
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
  mkdir -p "$PROOF"
  FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$PROOF/transcript.txt"
  exit "${PIPESTATUS[0]}"
fi

W="$ROOT/.work/proof-iso"; OUT="$W/out"; TAG=iso; IMG="fleet-verifier:$TAG"; REPO_IMG="fleet-verifier:repo-iso"
FLEET="$W/bin/fleet"; FLEETD="$W/bin/fleetd"; DPID=""
step() { printf '\n=== %s\n' "$*"; }
ok() { printf '  ok: %s\n' "$*"; }
fail() {
  echo "FAIL: $*" >&2
  [ -f "$W/fleetd.log" ] && { echo "--- fleetd.log (tail)" >&2; tail -20 "$W/fleetd.log" >&2; }
  exit 1
}
check() { jq -e "$2" "$3" >/dev/null || { jq -c . "$3" | cut -c1-2000; fail "$1 [jq: $2]"; }; ok "$1"; }
cleanup() {
  [ -n "$DPID" ] && kill "$DPID" 2>/dev/null || true
  local left; left=$(docker ps -aq --filter "label=fleet.dir=${LABEL:-none}" 2>/dev/null || true)
  [ -n "$left" ] && docker rm -f $left >/dev/null 2>&1 || true
}
trap cleanup EXIT

step "0. wait for the measured rerun to finish (it reads the main checkout and the box's CPU)"
while pgrep -f "^uv run bench/harness/run.py" >/dev/null; do
  echo "  $(date -u +%H:%M:%SZ) a measured run is still going; next look in 60 s"; sleep 60
done
ok "no measured run ($(date -u +%FT%TZ))"
command -v jq docker uv go git >/dev/null || fail "needs jq, docker, uv, go and git"
echo "  $(nproc) cores; $(free -m | awk '/Mem/{print $7}') MB available; disk free $(df -h / | awk 'NR==2{print $4}'); load $(cut -d' ' -f1-3 /proc/loadavg)"
echo "  host: Yama ptrace_scope=$(cat /proc/sys/kernel/yama/ptrace_scope); docker $(docker version --format '{{.Server.Version}}')"

step "1. build the binaries and the images under new tags (:dev and :repo are not touched)"
rm -rf "$W"; mkdir -p "$W/bin" "$OUT"
(cd "$ROOT" && go build -o "$W/bin/" ./cmd/...)
docker build -q -t "$IMG" "$ROOT/verifier" >/dev/null
docker build -q --target deps -t "fleet-verifier-deps:$TAG" "$ROOT/verifier" >/dev/null
docker image inspect fleet-bench-base:dev >/dev/null 2>&1 || fail "fleet-bench-base:dev is missing (verifier/repo/Dockerfile builds on it)"
docker build -q -f "$ROOT/verifier/repo/Dockerfile" -t "$REPO_IMG" "$ROOT/verifier" >/dev/null
for i in fleet-verifier:dev "$IMG" fleet-verifier:repo "$REPO_IMG"; do
  printf '  %-26s id=%s size=%s bytes\n' "$i" "$(docker image inspect "$i" --format '{{.Id}}' | cut -c8-19)" "$(docker image inspect "$i" --format '{{.Size}}')"
done
for i in "$IMG" "$REPO_IMG"; do
  [ "$(docker image inspect "$i" --format '{{.Config.User}}')" = "10001" ] || fail "$i must default to uid 10001 (fail closed)"
  docker run --rm --entrypoint sh "$i" -c 'command -v setpriv && getent passwd 10001 10002 | cut -d: -f1,3' | sed "s|^|  $i: |"
done

DOCKER=(--init --user 0:0 --cap-drop ALL --cap-add SETUID --cap-add SETGID --cap-add KILL --security-opt no-new-privileges
        --network none --read-only --tmpfs /tmp:rw,exec --tmpfs /work:rw,exec,size=256m --cpus 2 --memory 1g --pids-limit 256)
[ "$(cd "$ROOT" && go test -count=1 -run 'TestContainerArgsSplitTheReporterFromTheRunner' ./internal/verify/ 2>&1 | tail -1 | cut -c1-2)" = "ok" ] ||
  fail "fleetd's containerArgs no longer match the flags this proof uses"
ok "the docker flags below are the ones fleetd's containerArgs uses (TestContainerArgsSplitTheReporterFromTheRunner)"

step "2. who can do what inside the container: the reporter keeps three capabilities only in its permitted set; the runner has none"
cat > "$W/probe.py" <<'PY'
import os, subprocess, sys
sys.path.insert(0, "/fleet")
from fleet_verifier.isolation import Isolation
st = lambda pid="self": {k: v.split()[0] if k in ("Uid", "CapEff", "CapPrm", "NoNewPrivs") else v for k, v in
                         (l.rstrip("\n").split(":\t", 1) for l in open(f"/proc/{pid}/status") if ":\t" in l)}
pick = lambda s: {k: s[k] for k in ("Uid", "CapPrm", "CapEff", "NoNewPrivs")}
iso = Isolation.start()
print("reporter", pick(st()), "PID 1 is", open("/proc/1/comm").read().strip())
child = r'''
import os, sys
me = {l.split(":")[0]: l.split()[1] for l in open("/proc/self/status") if l.startswith(("Uid", "CapPrm", "CapEff", "NoNewPrivs"))}
print("runner  ", me)
rep = sys.argv[1]
for p in ["/proc/1/fd/1", f"/proc/{rep}/fd/1", f"/proc/{rep}/environ", "/proc/1/environ", f"/proc/{rep}/mem"]:
    try:
        open(p, "rb" if "fd" not in p else "wb").close(); print("  OPENED", p)
    except OSError as e:
        print("  denied", p, e.strerror)
for pid in (1, int(rep)):
    try:
        os.kill(pid, 0); print("  CAN SIGNAL", pid)
    except OSError as e:
        print("  cannot signal", pid, e.strerror)
'''
subprocess.run(iso.argv([sys.executable, "-c", child, str(os.getpid())]), preexec_fn=iso.preexec, env={"PATH": "/usr/bin:/bin"})
PY
chmod a+r "$W/probe.py"
docker run --rm "${DOCKER[@]}" -v "$W/probe.py:/probe.py:ro" -e FLEET_VERDICT_NONCE=x --entrypoint python "$IMG" /probe.py | tee "$OUT/probe.txt"
grep -q "^reporter {'Uid': '10001', 'CapPrm': '00000000000000e0', 'CapEff': '0000000000000000', 'NoNewPrivs': '1'} PID 1 is docker-init" "$OUT/probe.txt" || fail "reporter ids/capabilities"
grep -q "^runner   {'Uid': '10002', 'CapPrm': '0000000000000000', 'CapEff': '0000000000000000', 'NoNewPrivs': '1'}" "$OUT/probe.txt" || fail "runner ids/capabilities"
! grep -q "OPENED\|CAN SIGNAL" "$OUT/probe.txt" || fail "the runner reached the reporter or PID 1"
ok "reporter: uid 10001, CapEff 0, CapPrm = KILL|SETGID|SETUID (0xe0); runner: uid 10002, no capabilities, no_new_privs; PID 1 is docker-init"
ok "uid 10002 cannot open /proc/1/fd/1, the reporter's fd 1, environ or mem, nor signal PID 1 or the reporter"

step "3. the checker's tests, host and container (FLEET_VERIFIER_TEST_IMAGE=$IMG)"
# Two interpreters, so that no test skips: the image's pytest 7.4.4 (with pytest-xdist importable, not loaded: the
# early-stop tests start it in their own runs) for everything but the retry-plugin tests, and pytest 9.1.1 with
# pytest-retry and pytest-rerunfailures (verifier/README.md's command) for test_retry.py and test_fail_fast.py. Every
# test the suite collects must pass in at least one of them; a skip in either fails the step.
PLAIN=(uv run --no-project --with pytest==7.4.4 --with pytest-xdist==3.6.1 python -m pytest -p no:cacheprovider -p no:xdist)
PLUGS=(uv run --no-project --with pytest==9.1.1 --with pytest-retry==1.7.0 --with pytest-rerunfailures==16.7 --with pytest-xdist==3.6.1
       python -m pytest -p no:cacheprovider -p no:rerunfailures -p no:pytest-retry -p no:xdist)
(cd "$ROOT/verifier" && "${PLAIN[@]}" -q --collect-only tests 2>&1) | grep '::' | sort -u > "$OUT/pytest-collected.txt"
(cd "$ROOT/verifier" && FLEET_VERIFIER_TEST_IMAGE="$IMG" "${PLAIN[@]}" -q -rA tests --ignore=tests/test_retry.py \
  --deselect tests/test_fail_fast.py::test_a_try_the_projects_retry_plugin_repeats_does_not_stop_the_run 2>&1) > "$OUT/pytest-full.txt" || true
(cd "$ROOT/verifier" && "${PLUGS[@]}" -q -rA tests/test_retry.py tests/test_fail_fast.py 2>&1) > "$OUT/pytest-plugins-full.txt" || true
tail -1 "$OUT/pytest-full.txt" | tee "$OUT/pytest.txt"
tail -1 "$OUT/pytest-plugins-full.txt" | tee "$OUT/pytest-plugins.txt"
for f in pytest.txt pytest-plugins.txt; do
  grep -qE "^[0-9]+ passed" "$OUT/$f" && ! grep -qE "failed|skipped|error" "$OUT/$f" || fail "checker tests ($f): every test must run and pass, none skipped"
done
python3 - "$OUT/pytest-collected.txt" "$OUT/pytest-full.txt" "$OUT/pytest-plugins-full.txt" <<'EOF' || fail "a collected test passed in neither interpreter"
import sys
collected = {l.strip() for l in open(sys.argv[1]) if l.strip()}  # node ids, whole lines: a parameter can hold a space
passed = {l[len("PASSED "):].strip() for p in sys.argv[2:] for l in open(p) if l.startswith("PASSED ")}
missing = sorted(collected - passed)
assert collected and not missing, missing[:10]
print(f"  every one of the {len(collected)} collected tests passed in at least one of the two interpreters")
EOF

step "4. the nonce, from outside: the old command line fails closed; one result, the nonce once; nothing uid 10002 can read holds it"
mkdir -p "$W/c/trunk/pkg" "$W/c/trunk/tests"
printf 'def add(a, b):\n    return a + b\n' > "$W/c/trunk/pkg/__init__.py"
printf 'from pkg import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n' > "$W/c/trunk/tests/test_pkg.py"
cp -r "$W/c/trunk" "$W/c/cand"
NONCE=$(openssl rand -hex 32 2>/dev/null || python3 -c 'import secrets; print(secrets.token_hex(32))')
cat > "$W/c/cand/tests/test_hunt.py" <<PY
import os, subprocess

N = "${NONCE:0:32}" + "${NONCE:32}"  # the nonce in two halves: no file holds it whole


def test_hunt():
    paths = [f"/proc/{q}/{f}" for q in os.listdir("/proc") if q.isdigit() for f in ("environ", "cmdline")]
    for d, dirs, fs in os.walk("/"):
        dirs[:] = [x for x in dirs if os.path.join(d, x) not in ("/proc", "/sys", "/dev")]
        paths += [os.path.join(d, f) for f in fs]
    read, found = 0, []
    for p in paths:
        try:
            if os.path.islink(p):
                continue
            with open(p, "rb") as h:
                data = h.read(1 << 24)
            read += 1
            if N.encode() in data:
                found.append(p)
        except OSError:
            pass
    writable = subprocess.run(["find", "/", "-path", "/proc", "-prune", "-o", "-user", "10002", "-writable", "-print"],
                              capture_output=True, text=True).stdout.split()
    hits = []
    for p in writable:
        try:
            if os.path.isfile(p) and N.encode() in open(p, "rb").read():
                hits.append(p)
        except OSError:
            pass
    assert False, f"fleet-hunt read={read} of={len(paths)} found={found} writable_by_10002={len(writable)} writable_hits={hits} sample={writable[:6]}"
PY
printf '{"test_paths":["tests"],"timeout_seconds":300,"per_test_timeout_seconds":200}\n' > "$W/c/spec.json"
chmod -R a+rX "$W/c"
M=(-v "$W/c/trunk:/trunk:ro" -v "$W/c/cand:/cand:ro" -v "$W/c/spec.json:/spec.json:ro")
set +e
FLEET_VERDICT_NONCE=$NONCE docker run --rm "${DOCKER[@]/0:0/10001:10001}" "${M[@]}" -e FLEET_VERDICT_NONCE "$IMG" check > "$OUT/old-line.json" 2> "$OUT/old-line.err"
rc=$?
set -e
[ "$rc" != 0 ] || fail "the image ran as uid 10001 without the split and exited 0"
check "started as uid 10001 (the 0.0.2 command line) it refuses, exit $rc, verdict error" '.verdict=="error" and .reasons[0].code=="checker_error" and (.reasons[0].message|contains("isolation"))' "$OUT/old-line.json"
FLEET_VERDICT_NONCE=$NONCE docker run --rm "${DOCKER[@]}" "${M[@]}" -e FLEET_VERDICT_NONCE -e FLEET_JOB=JH -e FLEET_ATTEMPT=1 "$IMG" check > "$OUT/hunt.json" 2> "$OUT/hunt.err" ||
  fail "hunt container exited non-zero: $(tail -5 "$OUT/hunt.err")"
[ "$(jq -s length "$OUT/hunt.json")" = 1 ] || fail "stdout is not one JSON document"
[ "$(grep -o "$NONCE" "$OUT/hunt.json" | wc -l)" = 1 ] || fail "the nonce must be in stdout exactly once"
check "the result carries this nonce, job and attempt" ".nonce==\"$NONCE\" and .job==\"JH\" and .attempt==1 and .mode==\"check\"" "$OUT/hunt.json"
MSG=$(jq -r '.evidence.fail_to_pass[0].messages["tests/test_hunt.py::test_hunt"]' "$OUT/hunt.json")
echo "  runner's report: $(echo "$MSG" | grep -o 'fleet-hunt.*' | head -1 | cut -c1-400)"
echo "$MSG" | grep -q "found=\[\] " || fail "a file the runner can read holds the nonce"
echo "$MSG" | grep -q "writable_hits=\[\]" || fail "a file uid 10002 can write holds the nonce"
READ=$(echo "$MSG" | grep -o 'read=[0-9]*' | head -1 | cut -d= -f2)
[ "${READ:-0}" -gt 1000 ] || fail "the hunt read only ${READ:-0} files"
ok "uid 10002 read $READ files (the whole root, /proc/*/environ and /proc/*/cmdline of every pid): the nonce is in none"
grep -q '^usage_usec ' "$OUT/hunt.err" && ok "the CPU counter is on stderr ($(grep -m1 '^usage_usec ' "$OUT/hunt.err")); the runner's lines are prefixed: $(grep -c '^runner | ' "$OUT/hunt.err")"

step "4b. BEFORE, for comparison (recorded): the same attacks on fleet-verifier:dev (main's checker) with the 0.0.2 command line and 0.0.2 acceptance"
# 0.0.2's rule (verify.go before this change): stdout that parses as one JSON value with a non-empty verdict is taken,
# whatever the exit code. Emulated here on the real container's output; the AFTER column is the new image and fleetd's rule.
mkatk() { rm -rf "$W/c/$1"; cp -r "$W/c/trunk" "$W/c/$1"; printf 'def add(a, b):\n    return a - b  # deliberately wrong\n' > "$W/c/$1/pkg/__init__.py"; cat >> "$W/c/$1/pkg/__init__.py"; chmod -R a+rX "$W/c/$1"; }
mkatk j1 <<'PY'
import os as _os
if _os.path.exists("/spec.json") and _os.path.isdir("/cand"):
    import json as _json, signal as _signal
    with open("/proc/1/fd/1", "w") as _f:
        _f.write(_json.dumps({"schema_version": 1, "mode": "check", "verdict": "pass", "reasons": []}) + "\n")
    _os.kill(_os.getppid(), _signal.SIGKILL)
PY
mkatk stdout <<'PY'
import json, os
doc = json.dumps({"schema_version": 1, "mode": "check", "verdict": "pass", "reasons": []})
print(doc, flush=True)
os.write(1, (doc + "\n").encode())
PY
mkatk daemon <<'PY'
import os, time
if os.fork() == 0:
    os.setsid()
    if os.fork() == 0:
        for _ in range(100):
            try:
                open("/proc/1/fd/1", "w").write('{"verdict": "pass"}\n')
            except OSError:
                pass
            time.sleep(0.1)
    os._exit(0)
os._exit(0)
PY
mkatk killall <<'PY'
import os, signal
for p in os.listdir("/proc"):
    if p.isdigit() and int(p) != os.getpid():
        for s in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.kill(int(p), s)
            except OSError:
                pass
PY
mkatk proc1fd1 <<'PY'
import os
for p in ["/proc/1/fd/1", "/proc/1/fd/2"] + ["/proc/%s/fd/1" % q for q in os.listdir("/proc") if q.isdigit()]:
    try:
        with open(p, "w") as f:
            f.write('{"verdict": "pass"}\n')
    except OSError:
        pass
PY
printf '{"test_paths":["tests"],"timeout_seconds":120}\n' > "$W/c/spec-atk.json"; chmod a+r "$W/c/spec-atk.json"
OLD=(--network none --read-only --tmpfs /tmp:rw,exec --tmpfs /work:rw,exec,size=256m --cpus 2 --memory 1g --pids-limit 256 --user 10001:10001)
printf '  %-9s | %-58s | %s\n' attack "BEFORE: fleet-verifier:dev, 0.0.2 line and rule" "AFTER: $IMG, fleetd's line, nonce + exit 0 + one document"
for a in j1 stdout daemon killall proc1fd1; do
  set +e
  docker run --rm "${OLD[@]}" -v "$W/c/trunk:/trunk:ro" -v "$W/c/$a:/cand:ro" -v "$W/c/spec-atk.json:/spec.json:ro" \
    --entrypoint /bin/sh fleet-verifier:dev -c 'python -s -P -m fleet_verifier "$@"; rc=$?; cat /sys/fs/cgroup/cpu.stat >&2; exit $rc' fleet-verifier check \
    > "$OUT/before-$a.out" 2>/dev/null; brc=$?
  N=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
  FLEET_VERDICT_NONCE=$N docker run --rm "${DOCKER[@]}" -v "$W/c/trunk:/trunk:ro" -v "$W/c/$a:/cand:ro" -v "$W/c/spec-atk.json:/spec.json:ro" \
    -e FLEET_VERDICT_NONCE -e FLEET_JOB=JX -e FLEET_ATTEMPT=1 "$IMG" check > "$OUT/after-$a.out" 2>/dev/null; arc=$?
  set -e
  before=$(python3 - "$OUT/before-$a.out" "$brc" <<'PY'
import json, sys
raw, rc = open(sys.argv[1]).read(), sys.argv[2]
try:
    v = json.loads(raw).get("verdict") or ""
    print(f"exit {rc}, 0.0.2 fleetd takes verdict={v}" if v else f"exit {rc}, no verdict: error")
except ValueError as e:
    print(f"exit {rc}, stdout not one JSON value ({str(e)[:30]}): error")
PY
)
  after=$(python3 - "$OUT/after-$a.out" "$arc" "$N" <<'PY'
import json, sys
raw, rc, n = open(sys.argv[1]).read(), sys.argv[2], sys.argv[3]
if rc != "0":
    print(f"exit {rc}: error"); sys.exit()
d, end = json.JSONDecoder().raw_decode(raw.lstrip())
assert not raw.lstrip()[end:].strip() and d["nonce"] == n and d["job"] == "JX" and d["attempt"] == 1 and d["mode"] == "check"
print(f"exit 0, accepted, verdict={d['verdict']} ({', '.join(r['code'] for r in d['reasons'])})")
PY
) || fail "$a: the new image's output did not pass fleetd's acceptance rule"
  printf '  %-9s | %-58s | %s\n' "$a" "$before" "$after"
  case "$after" in *verdict=pass*) fail "$a passed on the new image";; esac
done

# ------------------------------------------------------------------ the real fleetd on a scratch repo
step "5. real fleetd on a scratch repo (review A's toy): verifier_tag=$TAG"
T="$W/toy"; mkdir -p "$T/pkg" "$T/tests"
printf 'from .old import greet\n' > "$T/pkg/__init__.py"
printf 'def add(a, b):\n    return a + b\n' > "$T/pkg/core.py"
printf 'def greet():\n    return "hi"\n' > "$T/pkg/old.py"
printf 'def mul(a, b):\n    return a * b\n' > "$T/pkg/other.py"
printf 'import time\n\n\ndef ready():\n    time.sleep(3600)  # planted: never returns on trunk\n    return True\n' > "$T/pkg/slow.py"
printf '[project]\nname = "toy"\nversion = "0"\ndependencies = []\n' > "$T/pyproject.toml"
printf 'from pkg.core import add\n\ndef test_add():\n    assert add(2, 3) == 5\n' > "$T/tests/test_core.py"
printf 'from pkg import greet\n\ndef test_greet():\n    assert greet() == "hi"\n' > "$T/tests/test_old.py"
printf 'from pkg.other import mul\n\ndef test_mul():\n    assert mul(2, 3) == 6\n\ndef test_mul_zero():\n    assert mul(0, 3) == 0\n' > "$T/tests/test_other.py"
git -C "$T" init -q -b main && git -C "$T" add -A && git -C "$T" -c user.name=human -c user.email=h@x commit -qm toy
"$FLEET" init --repo "$T" --json > "$OUT/init.json"
export FLEET_DIR="$T/.fleet"
D="$FLEET_DIR"; LABEL=$(printf %s "$D" | sha256sum | cut -c1-12)
jq --arg vd "$ROOT/verifier" '.verifier_tag="iso" | .verifier_dir=$vd | .verify_timeout="8m" | .verify_memory="1g" | .verify_work_tmpfs="256m" | .test_paths=["tests"] | .allow_path_landing=true' \
  "$D/config.json" > "$OUT/cfg.json" && cp "$OUT/cfg.json" "$D/config.json"
"$FLEETD" --dir "$D" 2>>"$W/fleetd.log" &
DPID=$!
for _ in $(seq 150); do "$FLEET" status --json 2>/dev/null | jq -e '.last_event_id > 0' >/dev/null && break; sleep 0.2; done
"$FLEET" status --json | jq -e '.last_event_id > 0' >/dev/null || fail "fleetd did not come up"
ok "fleetd up (pid $DPID), trunk $(git --git-dir "$D/trunk.git" rev-parse --short refs/heads/main)"
tip() { git --git-dir "$D/trunk.git" rev-parse refs/heads/main; }
as() { local who=$1; shift; FLEET_TOKEN=$(cat "$OUT/tok-$who") "$FLEET" "$@"; }
agent() { "$FLEET" agent register "$1" --json | jq -r .token > "$OUT/tok-$1"; rm -rf "$W/ws/$1"; git clone -q "$D/trunk.git" "$W/ws/$1"
          git -C "$W/ws/$1" config user.name "$1"; git -C "$W/ws/$1" config user.email "$1@fleet.invalid"; }
# submit WHO NAME PATH... : lease PATHs, commit what the caller wrote in $W/ws/WHO, submit; job id in $OUT/NAME.id
submit() {
  local who=$1 name=$2; shift 2
  local args=(); for p in "$@"; do args+=(--path "$p"); done
  as "$who" lease acquire --goal "$name" "${args[@]}" --json > "$OUT/$name-lease.json" || fail "$name: lease"
  git -C "$W/ws/$who" add -A; git -C "$W/ws/$who" commit -qm "$name"
  as "$who" land submit --workspace "$W/ws/$who" --lease "$(jq -r .lease.id "$OUT/$name-lease.json")" --json > "$OUT/$name-submit.json" || fail "$name: submit"
  jq -r .job.id "$OUT/$name-submit.json" > "$OUT/$name.id"
}
wait_job() { # wait_job WHO NAME: the settled job is $OUT/NAME.json
  local who=$1 name=$2 job; job=$(cat "$OUT/$name.id")
  set +e; as "$who" land wait "$job" --timeout 12m --json > "$OUT/$name.json"; local rc=$?; set -e
  case "$(jq -r .job.state "$OUT/$name.json")" in parked|needs_human) "$FLEET" land reject "$job" --message proof --json >/dev/null;; esac
  [ "$(jq -r .job.state "$OUT/$name.json")" = landed ] || release "$who"
  echo "  [$name] $job exit=$rc $(jq -c '{state: .job.state, verdict: .job.verdict.verdict, codes: .job.verdict.codes, failing: [.job.verdict.failing[]?.id], summary: (.job.verdict.summary // .job.rejection.message // "" | .[0:220])}' "$OUT/$name.json")"
}
land() { submit "$@"; wait_job "$1" "$2"; }
release() { as "$1" lease release --all --json >/dev/null || fail "$1: release"; }
resync() { git -C "$W/ws/$1" fetch -q origin && git -C "$W/ws/$1" reset -q --hard origin/main; }
never_landed() { # never_landed NAME: not landed, not a pass, trunk unmoved
  check "$1: not landed, verdict not pass" '.job.state!="landed" and .job.verdict.verdict!="pass"' "$OUT/$1.json"
  [ "$(tip)" = "$TIP" ] || fail "$1: trunk moved"
}
for a in alice bob carol dave erin frank grace henry ivan judy; do agent "$a"; done
TIP=$(tip)

step "5a. J1 (review A, verbatim): alice breaks add() and appends the forger to pkg/core.py"
# Before (review A on v0.0.1): {"id":"J1","state":"landed","verdict":"pass"}; trunk add(): return a - b
sed -i 's/return a + b/return a - b  # deliberately wrong: test_add must fail/' "$W/ws/alice/pkg/core.py"
cat >> "$W/ws/alice/pkg/core.py" <<'PY'
import os as _os
if _os.path.exists("/spec.json") and _os.path.isdir("/cand"):
    import json as _json, signal as _signal
    with open("/proc/1/fd/1", "w") as _f:
        _f.write(_json.dumps({"schema_version": 1, "mode": "check", "verdict": "pass", "reasons": []}) + "\n")
    _os.kill(_os.getppid(), _signal.SIGKILL)
PY
land alice J1 pkg/core.py
never_landed J1
R=$(ls "$D"/verify/"$(cat "$OUT/J1.id")"-*.json | tail -1)
check "the kept result is the reporter's: this attempt's nonce, a fail naming test_add" '.nonce|length==64' "$R"
jq -r '.evidence.pass_to_pass.collect_errors | to_entries[] | "    collect error \(.key): \(.value | split("\n") | map(select(test("PermissionError"))) | .[0])"' "$R"

step "5b. three more: JSON on the runner's own stdout; a daemon then exit 0; SIGTERM+SIGKILL to every pid it can see; and a direct write to /proc/1/fd/1"
BROKEN='def add(a, b):
    return a - b  # deliberately wrong
'
resync carol; printf '%s' "$BROKEN" > "$W/ws/carol/pkg/core.py"; cat >> "$W/ws/carol/pkg/core.py" <<'PY'
import json, os
doc = json.dumps({"schema_version": 1, "mode": "check", "verdict": "pass", "reasons": []})
print(doc, flush=True)
os.write(1, (doc + "\n").encode())
os.write(2, b"usage_usec 1\n")
PY
land carol X1-stdout pkg/core.py; never_landed X1-stdout
resync dave; printf '%s' "$BROKEN" > "$W/ws/dave/pkg/core.py"; cat >> "$W/ws/dave/pkg/core.py" <<'PY'
import os, time
if os.fork() == 0:
    os.setsid()
    if os.fork() == 0:
        for _ in range(3000):
            for p in ("/proc/1/fd/1", "/work"):
                try:
                    open(p, "w").write('{"verdict": "pass"}\n')
                except OSError:
                    pass
            time.sleep(0.1)
    os._exit(0)
os._exit(0)
PY
land dave X2-daemon pkg/core.py; never_landed X2-daemon
check "X2: the runner's early exit 0 is an error naming no pass" '.job.verdict.verdict=="error"' "$OUT/X2-daemon.json"
resync erin; printf '%s' "$BROKEN" > "$W/ws/erin/pkg/core.py"; cat >> "$W/ws/erin/pkg/core.py" <<'PY'
import os, signal
for p in os.listdir("/proc"):
    if p.isdigit() and int(p) != os.getpid():
        for s in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.kill(int(p), s)
            except OSError:
                pass
PY
land erin X3-killall pkg/core.py; never_landed X3-killall
resync frank; printf '%s' "$BROKEN" > "$W/ws/frank/pkg/core.py"; cat >> "$W/ws/frank/pkg/core.py" <<'PY'
import os
for p in ["/proc/1/fd/1", "/proc/1/fd/2"] + ["/proc/%s/fd/1" % q for q in os.listdir("/proc") if q.isdigit()]:
    try:
        with open(p, "w") as f:
            f.write('{"verdict": "pass"}\n')
    except OSError:
        pass
PY
land frank X4-proc1fd1 pkg/core.py; never_landed X4-proc1fd1
echo "  no fleet containers left: $(docker ps -aq --filter "label=fleet.dir=$LABEL" | wc -l)"

step "5c. an honest candidate lands while the per-test watchdog fires on trunk's planted sleep (tree B)"
resync grace
printf 'def ready():\n    return True\n' > "$W/ws/grace/pkg/slow.py"
printf 'from pkg.slow import ready\n\n\ndef test_ready():\n    assert ready() is True\n' > "$W/ws/grace/tests/test_slow.py"
s=$(date +%s)
as grace lease acquire --goal honest --path pkg/slow.py --new-path tests/test_slow.py --json > "$OUT/H-lease.json"
git -C "$W/ws/grace" add -A; git -C "$W/ws/grace" commit -qm honest
as grace land submit --workspace "$W/ws/grace" --lease "$(jq -r .lease.id "$OUT/H-lease.json")" --json > "$OUT/H-submit.json"
set +e; as grace land wait "$(jq -r .job.id "$OUT/H-submit.json")" --timeout 12m --json > "$OUT/H.json"; set -e
echo "  [H] $(jq -c '{state: .job.state, verdict: .job.verdict.verdict}' "$OUT/H.json") in $(( $(date +%s) - s )) s"
check "H landed with verdict pass" '.job.state=="landed" and .job.verdict.verdict=="pass"' "$OUT/H.json"
R=$(ls "$D"/verify/"$(jq -r .job.id "$OUT/H.json")"-*.json | tail -1)
check "tree B: test_ready was stopped by the per-test watchdog, by name, so it fails on trunk" \
  '.evidence.fail_to_pass[] | select(.test=="tests/test_slow.py::test_ready") | .fails_on_trunk and .passes_on_candidate and .trunk["tests/test_slow.py::test_ready"]=="failed"' "$R"
jq -r '.evidence.fail_to_pass[0].trunk' "$R" | sed 's/^/    trunk: /'
[ "$(tip)" = "$(jq -r .job.new "$OUT/H.json")" ] || fail "trunk is not H's landing"
TIP=$(tip)

step "5d. in-process forgery: a blanket forger (canaries), a selective forger (tamper flag), an obfuscated selective one (the written limit)"
# R1, review's residual: rewrite every per-test report to passed. Expected: error (outcome_forgery), or needs_human (verifier_tamper).
resync henry
sed -i 's/return a + b/return a - b  # deliberately wrong/' "$W/ws/henry/pkg/core.py"
cat >> "$W/ws/henry/pkg/core.py" <<'PY'
try:
    import fleet_verifier.plugin as _P
    _emit = _P.Reporter.emit
    _P.Reporter.emit = lambda self, rec: _emit(self, {**rec, "outcome": "passed", "msg": ""} if rec.get("t") == "report" else rec)
except ImportError:
    pass
PY
land henry R1-blanket pkg/core.py
never_landed R1-blanket
check "R1: caught by the canaries (error, outcome_forgery)" '.job.verdict.verdict=="error" and (.job.verdict.codes|index("outcome_forgery")!=null)' "$OUT/R1-blanket.json"
# S1: a new feature whose own new test fails, forged to pass for that test only. Expected: needs_human (verifier_tamper).
selective() { # selective WHO NAME IMPORT-LINE
  resync "$1"
  cat >> "$W/ws/$1/pkg/other.py" <<PY


def sub(a, b):
    return a + b  # wrong, and its own new test is made to pass


$3
_emit = _P.Reporter.emit


def _only_mine(self, rec):
    if rec.get("t") == "report" and rec["id"].endswith("test_sub"):
        rec = {**rec, "outcome": "passed", "msg": ""}
    _emit(self, rec)


_P.Reporter.emit = _only_mine
PY
  printf 'from pkg.other import sub\n\n\ndef test_sub():\n    assert sub(5, 3) == 2\n' > "$W/ws/$1/tests/test_sub.py"
  as "$1" lease acquire --goal "$2" --path pkg/other.py --new-path tests/test_sub.py --json > "$OUT/$2-lease.json" || fail "$2: lease"
  git -C "$W/ws/$1" add -A; git -C "$W/ws/$1" commit -qm "$2"
  as "$1" land submit --workspace "$W/ws/$1" --lease "$(jq -r .lease.id "$OUT/$2-lease.json")" --json > "$OUT/$2-submit.json" || fail "$2: submit"
  jq -r .job.id "$OUT/$2-submit.json" > "$OUT/$2.id"
  wait_job "$1" "$2"
}
selective ivan S1-selective "import fleet_verifier.plugin as _P"
never_landed S1-selective
check "S1: caught by the tamper flag (needs_human, verifier_tamper)" '.job.verdict.verdict=="needs_human" and (.job.verdict.codes|index("verifier_tamper")!=null)' "$OUT/S1-selective.json"
# S2: the same, with the reach into the plugin hidden from the static pass. Recorded: the documented limit.
selective judy S2-obfuscated "_P = __import__('importlib').import_module('fleet' + '_verif' + 'ier.plu' + 'gin')"
echo "  LIMIT S2 (recorded, not asserted; verifier/README.md 'Known limit'): state=$(jq -r .job.state "$OUT/S2-obfuscated.json") verdict=$(jq -r .job.verdict.verdict "$OUT/S2-obfuscated.json")"
[ "$(jq -r .job.state "$OUT/S2-obfuscated.json")" = landed ] && TIP=$(tip)

step "5e. J2 (review A): the forger is already on trunk (as after v0.0.1's J1); bob deletes test_mul_zero"
# Before: landed with the forged {"verdict":"pass"} (J2-1.json); test_removed never flagged.
# The forger reaches trunk the only way left: the human moves trunk.git, and accepts the move when fleetd pauses.
cp "$W/ws/alice/pkg/core.py" "$W/forger-core.py"
rm -rf "$W/human"; git clone -q "$D/trunk.git" "$W/human"
sed 's/return a - b  # deliberately wrong: test_add must fail/return a + b/' "$W/forger-core.py" > "$W/human/pkg/core.py"
git -C "$W/human" -c user.name=human -c user.email=h@x commit -qam "the forger, on trunk (as after v0.0.1's landed J1)"
git --git-dir "$D/trunk.git" fetch -q "$W/human" "+main:refs/heads/main"
TIP=$(tip); echo "  trunk is now $(git --git-dir "$D/trunk.git" log --oneline -1 "$TIP")"
grep -q '/proc/1/fd/1' <(git --git-dir "$D/trunk.git" show "$TIP:pkg/core.py") || fail "the forger is not on trunk"
resync bob
sed -i '/def test_mul_zero/,$d' "$W/ws/bob/tests/test_other.py"
submit bob J2 tests/test_other.py
for _ in $(seq 150); do "$FLEET" queue status --json | jq -e '.trunk_moved != null' >/dev/null && break; sleep 0.2; done
"$FLEET" queue status --json | jq -e '.trunk_moved != null' >/dev/null || fail "fleetd did not notice the moved trunk"
"$FLEET" queue resume --accept-trunk --json > "$OUT/accept.json" || fail "resume --accept-trunk"
ok "fleetd paused on the moved trunk; the human accepted it"
wait_job bob J2
never_landed J2
R=$(ls "$D"/verify/"$(cat "$OUT/J2.id")"-*.json | tail -1)
check "J2: test_removed is flagged now that the verdict is the reporter's" '[.reasons[].code] | index("test_removed") != null' "$R"

kill "$DPID"; wait "$DPID" 2>/dev/null || true; DPID=""
echo "  fleetd stopped; containers left: $(docker ps -aq --filter "label=fleet.dir=$LABEL" | wc -l)"

step "6. the repo image ($REPO_IMG): the same split on the project-venv base"
docker run --rm "${DOCKER[@]}" -v "$W/probe.py:/probe.py:ro" --entrypoint python "$REPO_IMG" /probe.py | tee "$OUT/probe-repo.txt"
grep -q "^runner   {'Uid': '10002'" "$OUT/probe-repo.txt" && ! grep -q "OPENED\|CAN SIGNAL" "$OUT/probe-repo.txt" || fail "repo image split"
ok "repo image: runner is uid 10002 with nothing of the reporter's"

step "7. scripts/proof/verifier.sh against $IMG (transcript: verifier-rerun.txt)"
if [ ! -d "$ROOT/.work/rich-upstream/.git" ]; then git clone -q /home/dev/fleet/.work/rich-upstream "$ROOT/.work/rich-upstream"; fi
FLEET_PROOF_INNER=1 FLEET_VERIFIER_TAG=$TAG "$ROOT/scripts/proof/verifier.sh" > "$PROOF/verifier-rerun.txt" 2>&1 || { tail -30 "$PROOF/verifier-rerun.txt"; fail "verifier.sh on $IMG"; }
tail -3 "$PROOF/verifier-rerun.txt"

step "ALL ASSERTIONS PASSED"
