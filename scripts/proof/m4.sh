#!/usr/bin/env bash
# Milestone 4 proof: workspaces. Drives the real `fleet` binary against a real Rich
# checkout (a copy of .work/rich-upstream; the upstream clone is never modified):
# four workspaces with venvs, a slice of Rich's real tests run inside one, trunk
# proven unmovable from inside, trunk advanced by hand and every workspace synced
# (clean, rebased, conflict, dirty), disk usage listed, everything destroyed.
# Every claim is an assertion; any mismatch exits non-zero.
# Run: scripts/proof/m4.sh     Transcript: docs/proof/m4-transcript.txt
set -euo pipefail
echo 500 > /proc/self/oom_score_adj 2>/dev/null || true  # under memory pressure the kernel kills this proof, not a session
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
if [ -z "${FLEET_PROOF_INNER:-}" ]; then
	mkdir -p "$ROOT/docs/proof"
	FLEET_PROOF_INNER=1 "$0" "$@" 2>&1 | tee "$ROOT/docs/proof/m4-transcript.txt"
	exit "${PIPESTATUS[0]}"
fi

WORK=$ROOT/.work/m4/proof
RICH=$WORK/rich
FLEET=${FLEET_BIN:-$ROOT/bin/fleet} # FLEET_BIN: use a prebuilt binary instead of building
export XDG_STATE_HOME=$WORK/state # workspaces and the uv cache land here, under .work/m4
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME=admin GIT_AUTHOR_EMAIL=admin@example.invalid GIT_COMMITTER_NAME=admin GIT_COMMITTER_EMAIL=admin@example.invalid

step() { printf '\n== %s\n' "$*"; }
ok() { printf '   ok: %s\n' "$*"; }
fail() { printf '\n   FAIL: %s\n' "$*" >&2; exit 1; }
eq() { [ "$2" = "$3" ] || fail "$1: got '$2', want '$3'"; ok "$1 ($2)"; }
has() { case "$2" in *"$3"*) ok "$1" ;; *) fail "$1: '$3' not in: $2" ;; esac; }
# expect CODE OUTFILE CMD...: run CMD (stdout+stderr to OUTFILE); its exit code must be CODE.
expect() {
	local want=$1 file=$2 got
	shift 2
	set +e
	"$@" >"$file" 2>&1
	got=$?
	set -e
	[ "$got" = "$want" ] || { cat "$file"; fail "exit $got, want $want: $*"; }
}
# expect_fail OUTFILE CMD...: CMD must exit non-zero (git exits 128 or 1 depending on where it refuses).
expect_fail() {
	local file=$1 got
	shift
	set +e
	"$@" >"$file" 2>&1
	got=$?
	set -e
	[ "$got" != 0 ] || { cat "$file"; fail "succeeded, want failure: $*"; }
}
trunk_main() { git --git-dir "$RICH/.fleet/trunk.git" rev-parse refs/heads/main; }
jqe() { jq -e "$2" "$1" >/dev/null || { cat "$1"; fail "jq $2"; }; }

step "environment"
command -v jq uv git python3 >/dev/null || fail "needs jq, uv, git and python3"
echo "git $(git --version | cut -d' ' -f3), $(uv --version), $(python3 --version), $(nproc) cores, $(uname -sr)"
echo "filesystem of .work: $(df -T "$ROOT/.work" | awk 'NR==2{print $2}'), load: $(cut -d' ' -f1-3 /proc/loadavg)"
[ -n "${FLEET_BIN:-}" ] || (cd "$ROOT" && go build -o bin/ ./cmd/...)

step "fresh copy of Rich at $(git -C "$ROOT/.work/rich-upstream" rev-parse --short HEAD), fleet init"
rm -rf "$WORK"
mkdir -p "$WORK"
cp -a "$ROOT/.work/rich-upstream" "$RICH"
FILES=$(git -C "$RICH" ls-files | wc -l)
echo "$FILES tracked files"
cd "$RICH"
"$FLEET" init --repo "$RICH" | head -2
TRUNK0=$(trunk_main)
eq "trunk main is Rich HEAD" "$TRUNK0" "$(git rev-parse HEAD)"

step "create four workspaces with venvs (default root, one with --root)"
for i in 1 2 3 4; do
	extra=()
	[ "$i" = 4 ] && extra=(--root "$WORK/altroot")
	s=$(date +%s.%N)
	"$FLEET" workspace create "w$i" --agent "agent$i" --with-venv "${extra[@]}" --json >"$WORK/create$i.json"
	printf '   w%s created in %.2fs\n' "$i" "$(echo "$(date +%s.%N) - $s" | bc)"
done
DEFROOT=$(echo "$XDG_STATE_HOME"/fleet/workspaces/rich-*)
for i in 1 2 3; do
	jqe "$WORK/create$i.json" ".path == \"$DEFROOT/w$i\" and .branch == \"agent/agent$i\" and .base == \"$TRUNK0\" and .venv == true"
done
jqe "$WORK/create4.json" ".path == \"$WORK/altroot/w4\""
ok "default root is $DEFROOT, outside the checkout; --root honoured for w4"
case "$DEFROOT" in "$RICH"*) fail "default root is inside the human's checkout" ;; esac
for i in 1 2 3 4; do
	w=$(jq -r .path "$WORK/create$i.json")
	eq "w$i HEAD is trunk's tip" "$(git -C "$w" rev-parse HEAD)" "$TRUNK0"
	eq "w$i branch" "$(git -C "$w" branch --show-current)" "agent/agent$i"
	eq "w$i remotes: trunk only, no origin" "$(git -C "$w" remote | tr '\n' ' ')" "trunk "
	has "w$i push URL is disabled" "$(git -C "$w" config remote.trunk.pushurl)" "DISABLED-by-fleet-landing-goes-through-land_submit"
	eq "w$i alternates point at trunk's objects" "$(cat "$w/.git/objects/info/alternates")" "$RICH/.fleet/trunk.git/objects"
	eq "w$i tracked files" "$(git -C "$w" ls-files | wc -l)" "$FILES"
	eq "w$i git status is clean" "$(git -C "$w" status --porcelain)" ""
	objs=$(du -sB1 "$w/.git/objects" | cut -f1)
	[ "$objs" -lt 1048576 ] || fail "w$i objects dir is $objs bytes: history was copied"
	ok "w$i own objects dir: $objs bytes allocated (trunk's .git is $(du -sh "$RICH/.fleet/trunk.git" | cut -f1))"
done

step "uv link mode actually used (ext4, cache and workspaces on one filesystem)"
w1=$(jq -r .path "$WORK/create1.json")
eq "venv_link reported by fleet" "$(jq -r .venv_link "$WORK/create1.json")" "hardlink"
SP=$(echo "$w1"/.venv/lib/python3.12/site-packages)
read -r nlink inode <<<"$(stat -c '%h %i' "$SP/pygments/__init__.py")"
[ "$nlink" -ge 5 ] || fail "pygments/__init__.py has $nlink links, want one per venv plus the cache (>=5)"
CACHEFILE=$(find "$XDG_STATE_HOME/fleet/uv-cache/archive-v0" -inum "$inode" | head -1)
[ -n "$CACHEFILE" ] || fail "no cache file shares inode $inode"
ok "pygments/__init__.py: inode $inode, $nlink links = 4 venvs + the cache file ($CACHEFILE)"
has "venv file is read-only (write refused)" "$(bash -c 'echo x >>"$1"' _ "$SP/pygments/__init__.py" 2>&1 || true)" "Permission denied"
eq "cache holds no writable files outside *.dist-info" "$(find "$XDG_STATE_HOME/fleet/uv-cache/archive-v0" -type f -perm /222 -not -path '*.dist-info/*' | wc -l)" "0"
echo "   (same uid can chmod and write anyway: a speed bump for ordinary writes, not a boundary)"

step "a slice of Rich's real test suite, run inside w1 through fleet workspace exec"
"$FLEET" workspace exec w1 -- python -c "import rich, sys; print(rich.__file__, sys.version.split()[0])" | tee "$WORK/where.txt"
has "rich is imported from the workspace itself" "$(cat "$WORK/where.txt")" "$w1/rich/__init__.py"
expect 0 "$WORK/pytest.txt" "$FLEET" workspace exec w1 -- python -m pytest tests/test_table.py tests/test_text.py tests/test_style.py tests/test_segment.py -q -p no:cacheprovider
tail -3 "$WORK/pytest.txt"
has "pytest passed" "$(tail -1 "$WORK/pytest.txt")" " passed"
case "$(tail -1 "$WORK/pytest.txt")" in *failed* | *error*) fail "pytest reported failures" ;; esac
expect 0 "$WORK/pytest2.txt" "$FLEET" workspace exec w1 -- pytest tests/test_markup.py -q -p no:cacheprovider
ok "bare 'pytest' resolves to the workspace venv: $(tail -1 "$WORK/pytest2.txt")"
expect 1 "$WORK/exit.txt" "$FLEET" workspace exec w1 -- sh -c 'exit 7'
has "a failing command fails fleet and says the status" "$(cat "$WORK/exit.txt")" "status 7"

step "commit in a workspace: trunk does not move"
w2=$(jq -r .path "$WORK/create2.json")
w3=$(jq -r .path "$WORK/create3.json")
w4=$(jq -r .path "$WORK/create4.json")
sed -i '1s/^/<!-- agent2 was here -->\n/' "$w2/README.md"
git -C "$w2" add -A
git -C "$w2" commit -q -m "agent2: edit README"
echo "# agent3 note" >"$w3/NOTES-agent3.md"
git -C "$w3" add -A
git -C "$w3" commit -q -m "agent3: add notes"
[ "$(git -C "$w2" rev-parse HEAD)" != "$TRUNK0" ] || fail "commit did not move the workspace"
eq "trunk main after workspace commits" "$(trunk_main)" "$TRUNK0"

step "three ways to move trunk from inside w2: each fails or has no effect"
git -C "$w2" update-ref refs/heads/main HEAD
eq "(1) git update-ref refs/heads/main in the workspace: trunk unchanged" "$(trunk_main)" "$TRUNK0"
eq "    ...it moved only the workspace's own main" "$(git -C "$w2" rev-parse refs/heads/main)" "$(git -C "$w2" rev-parse HEAD)"
git -C "$w2" push -q . HEAD:main
eq "    git push . HEAD:main: trunk unchanged" "$(trunk_main)" "$TRUNK0"
expect_fail "$WORK/push1.txt" git -C "$w2" push trunk HEAD:main
has "(2) git push trunk HEAD:main is refused with a reason" "$(cat "$WORK/push1.txt")" "DISABLED-by-fleet-landing-goes-through-land_submit"
eq "    trunk unchanged" "$(trunk_main)" "$TRUNK0"
expect_fail "$WORK/push2.txt" git -C "$w2" push --force trunk HEAD:refs/heads/main
eq "    forced: trunk unchanged" "$(trunk_main)" "$TRUNK0"
expect_fail "$WORK/push3.txt" git -C "$w2" push "$RICH/.fleet/trunk.git" HEAD:main
has "(3) git push <path to trunk.git> HEAD:main is refused by trunk's pre-receive hook" "$(cat "$WORK/push3.txt")" "takes no pushes"
eq "    trunk unchanged" "$(trunk_main)" "$TRUNK0"
expect_fail "$WORK/push4.txt" git -C "$w2" push --force "$RICH/.fleet/trunk.git" HEAD:refs/heads/main
eq "    forced: trunk unchanged" "$(trunk_main)" "$TRUNK0"
echo "   what holds each: (1) structure: the workspace is its own repository. (2) configuration: an agent could"
echo "   'git remote set-url --push' it back. (3) configuration of trunk.git: the hook is removable by the same uid."
echo "   Same-uid filesystem access is out of scope (brief section 6); fleetd lands with update-ref, which the hook does not touch."

step "advance trunk by hand from a separate admin clone"
git clone -q "$RICH/.fleet/trunk.git" "$WORK/admin"
(
	cd "$WORK/admin"
	sed -i '1s/^/<!-- admin was here -->\n/' README.md # the same first line agent2 edited
	mkdir -p docs-admin && echo "landed" >docs-admin/landed.txt
	git add -A && git commit -q -m "admin: README header and a new file"
	expect_fail "$WORK/adminpush.txt" git push origin HEAD:main
	has "pushing into trunk.git is refused even for the admin: trunk takes only update-ref" "$(cat "$WORK/adminpush.txt")" "takes no pushes"
)
git --git-dir "$RICH/.fleet/trunk.git" fetch -q --no-tags "$WORK/admin" HEAD:refs/heads/main # what fleetd's landing does in effect
TRUNK1=$(trunk_main)
[ "$TRUNK1" != "$TRUNK0" ] || fail "trunk did not advance"
ok "trunk advanced $TRUNK0 -> $TRUNK1"

step "fleet sync, run inside each workspace"
w1sub="$w1/rich"
(cd "$w1sub" && "$FLEET" sync --json >"$WORK/sync1.json")
jqe "$WORK/sync1.json" ".status == \"fast-forward\" and .base == \"$TRUNK1\""
ok "w1 (no own commits, synced from a subdirectory): fast-forward"
[ -f "$w1/docs-admin/landed.txt" ] || fail "landed file missing in w1"
(cd "$w3" && "$FLEET" sync --json >"$WORK/sync3.json")
jqe "$WORK/sync3.json" ".status == \"rebased\" and .base == \"$TRUNK1\""
eq "w3 own commit sits on trunk's tip" "$(git -C "$w3" rev-parse HEAD~1)" "$TRUNK1"
ok "w3 (own commit on another file): rebased"
expect 1 "$WORK/sync2.txt" bash -c "cd '$w2' && '$FLEET' sync --json 2>/dev/null"
jqe "$WORK/sync2.txt" '.status == "conflict" and (.conflicts == ["README.md"])'
ok "w2 (same README line edited): conflict reported as data: $(jq -c .conflicts "$WORK/sync2.txt")"
[ -d "$w2/.git/rebase-merge" ] || fail "rebase was not left in progress in w2"
ok "w2's rebase is left in progress for the agent to resolve"
printf 'agent2 resolved\n' >"$w2/README.md"
git -C "$w2" add README.md
GIT_EDITOR=true git -C "$w2" rebase --continue >/dev/null
(cd "$w2" && "$FLEET" sync --json >"$WORK/sync2b.json")
jqe "$WORK/sync2b.json" ".status == \"up-to-date\" and .base == \"$TRUNK1\""
ok "w2 resolved, continued, synced again: up-to-date, base recorded"
echo dirty >>"$w4/README.md"
expect 1 "$WORK/sync4.txt" bash -c "cd '$w4' && '$FLEET' sync"
has "w4 (uncommitted changes): sync refuses instead of stashing" "$(cat "$WORK/sync4.txt")" "uncommitted changes"
eq "trunk after all syncs" "$(trunk_main)" "$TRUNK1"
expect 0 "$WORK/pytest3.txt" "$FLEET" workspace exec w3 -- python -m pytest tests/test_text.py -q -p no:cacheprovider
ok "w3 after the rebase still runs Rich's tests: $(tail -1 "$WORK/pytest3.txt")"

step "list with disk use (allocated blocks, not apparent size)"
"$FLEET" workspace list
"$FLEET" workspace list --json >"$WORK/list.json"
jqe "$WORK/list.json" 'length == 4 and all(.[]; .disk_bytes > 20000000 and .disk_bytes < 80000000 and .shared_bytes > 1000000)'
jqe "$WORK/list.json" "map(select(.name==\"w1\" or .name==\"w2\" or .name==\"w3\")) | all(.[]; .base == \"$TRUNK1\")"
ok "four workspaces, each ~ one checkout (+ its venv), bases follow sync"
echo "   disk_bytes includes hardlinked venv files; shared_bytes is the part held by hardlinks (the uv cache holds the other link)"
du -sB1 "$DEFROOT" "$WORK/altroot" | awk '{printf "   du -sB1 %s: %d bytes\n", $2, $1}'

step "destroy all; nothing is left"
for i in 1 2 3 4; do "$FLEET" workspace destroy "w$i"; done
"$FLEET" workspace destroy w1 # repeating is safe
"$FLEET" workspace destroy never-existed
eq "list after destroy" "$("$FLEET" workspace list --json | jq -c .)" "[]"
eq "no workspace directories in the default root" "$(find "$DEFROOT" -mindepth 1 | wc -l)" "0"
eq "no workspace directories in the alternate root" "$(find "$WORK/altroot" -mindepth 1 | wc -l)" "0"
eq "no records in .fleet/workspaces" "$(find "$RICH/.fleet/workspaces" -type f | wc -l)" "0"
git --git-dir "$RICH/.fleet/trunk.git" fsck --no-dangling 2>&1 | tail -3
ok "trunk.git still passes fsck after workspaces came and went"
eq "trunk main at the end" "$(trunk_main)" "$TRUNK1"
eq "upstream clone untouched" "$(git -C "$ROOT/.work/rich-upstream" status --porcelain | wc -l)" "0"
rm -rf "$WORK"
printf '\nM4 PROOF PASSED\n'
