#!/usr/bin/env bash
# Which overlay mount mechanisms this user can use on this host, each shown by a tiny experiment.
# Output is the evidence: docs/proof/m4-overlay-mechanisms.txt. Exits non-zero if an expectation breaks.
set -uo pipefail
V=${BENCH_VOL:-/mnt/bench/fleet-bench/m4}
M=$V/mech
IMAGE=${BENCH_IMAGE:-fleet-bench-base:dev}
PY=$(command -v python3)
die() { echo "UNEXPECTED: $*"; exit 1; }
fresh() {
	if [ -e "${M:?}" ]; then chmod -R u+rwx "${M:?}" 2>/dev/null; rm -rf "${M:?}"; fi
	mkdir -p "$M"/lower/d "$M"/upper "$M"/work "$M"/mnt
	echo hello >"$M/lower/d/a"
}
FO() { fuse-overlayfs -o "$1lowerdir=$M/lower,upperdir=$M/upper,workdir=$M/work" "$M/mnt"; }

echo "== host"
echo "date $(date -Is); kernel $(uname -r); $(. /etc/os-release; echo "$PRETTY_NAME"); fs of volume: $(df -T "$V" | awk 'NR==2{print $2}'), uid $(id -u)"
echo "fuse-overlayfs: $(fuse-overlayfs --version 2>&1 | tr '\n' ' ')"; echo "bubblewrap: $(bwrap --version)"; echo "sudo -n: $(sudo -n true 2>&1 | head -1)"
echo "kernel.apparmor_restrict_unprivileged_userns = $(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns)"
echo "fs.mount-max = $(cat /proc/sys/fs/mount-max); mount_max in /etc/fuse.conf: $(grep -E '^ *mount_max' /etc/fuse.conf || echo 'not set (fusermount3 default 1000)')"

echo; echo "== 1. kernel overlay directly on the host: refused"
fresh
mount -t overlay overlay -o "lowerdir=$M/lower,upperdir=$M/upper,workdir=$M/work" "$M/mnt" 2>&1 | head -1
unshare -Urm true 2>&1 | head -1

echo; echo "== 2. fuse-overlayfs on the host: works, inode and mtime pass through (git's stat check depends on it)"
fresh
FO "" || die "mount"
grep "$M/mnt" /proc/self/mountinfo | cut -d' ' -f5,7-
stat -c '%n dev=%d ino=%i mtime=%Y mode=%a' "$M/lower/d/a" "$M/mnt/d/a"
[ "$(stat -c %i "$M/lower/d/a")" = "$(stat -c %i "$M/mnt/d/a")" ] || die "inode differs"
echo world >>"$M/mnt/d/a"; echo "merged: $(cat "$M/mnt/d/a" | tr '\n' ' '); lower: $(cat "$M/lower/d/a")"
ps -o rss=,nlwp= -p "$(pgrep -n -f "fuse-overlayfs .*$M/mnt")" | awk '{print "helper: RSS " $1 " KB, " $2 " thread"}'
fusermount3 -u "$M/mnt" || die "unmount"

echo; echo "== 3. a plain read-only lower (chmod a-w) makes the merged view read-only too"
fresh
chmod -R a-w "$M/lower"
FO "" || die "mount"
echo x >>"$M/mnt/d/a" 2>&1 && die "append succeeded" ; echo x >"$M/mnt/d/new" 2>&1 && die "create succeeded"
fusermount3 -u "$M/mnt"

echo; echo "== 4. the same, with the real mode in user.fuseoverlayfs.override_stat and xattr_permissions=2: disk read-only, merged view writable"
fresh
"$PY" -c "
import os,sys
os.chdir('$M')
u,g=os.getuid(),os.getgid()
for p,m in [('lower','0755'),('lower/d','0755'),('lower/d/a','0644')]:
    os.setxattr(p,'user.fuseoverlayfs.override_stat',f'{u}:{g}:{m}'.encode())
"
chmod -R a-w "$M/lower"
FO "xattr_permissions=2," || die "mount"
stat -c '%n mode=%a' "$M/lower/d/a" "$M/mnt/d/a"
echo x >>"$M/mnt/d/a" || die "append refused"; echo y >"$M/mnt/d/new" || die "create refused"; sed -i s/hello/HI/ "$M/mnt/d/a" || die "sed -i refused"
echo no >>"$M/lower/d/a" 2>/dev/null && die "wrote to the lower"
echo no >"$M/lower/d/no" 2>/dev/null && die "created in the lower"
echo "writes through merged ok; lower still: $(cat "$M/lower/d/a"); merged: $(tr '\n' ' ' <"$M/mnt/d/a"); direct writes to the lower refused"
fusermount3 -u "$M/mnt"

echo; echo "== 5. a killed helper: stat lies (attributes are cached), a real request says ENOTCONN, fusermount3 -u cleans up"
fresh
FO "" || die "mount"
stat "$M/mnt" >/dev/null
kill -9 "$(pgrep -n -f "fuse-overlayfs .*$M/mnt")"; sleep 0.2
stat -c 'stat after kill: ok, mode %a' "$M/mnt" 2>&1
ls "$M/mnt" 2>&1 | head -1
echo "still in mountinfo: $(grep -c "$M/mnt" /proc/self/mountinfo)"
fusermount3 -u "$M/mnt" || die "unmount of stale"
echo "after fusermount3 -u: $(grep -c "$M/mnt" /proc/self/mountinfo)"

echo; echo "== 6. kernel overlay inside a rootless container (--cap-add SYS_ADMIN): works; the mount lives only in the container's namespace"
fresh
docker run --rm --cap-add SYS_ADMIN -v "$V:$V" "$IMAGE" sh -c "
cat /proc/self/uid_map | head -1
mount -t overlay overlay -o userxattr,lowerdir=$M/lower,upperdir=$M/upper,workdir=$M/work $M/mnt || exit 9
grep ' $M/mnt' /proc/self/mountinfo | cut -d' ' -f5,7-
echo w >>$M/mnt/d/a; echo merged: \$(cat $M/mnt/d/a) lower: \$(cat $M/lower/d/a)
sleep 0" || die "container mount"
echo "on the host: mnt holds $(find "$M/mnt" -mindepth 1 | wc -l) entries"

echo; echo "== 7. kernel overlay on the host through bubblewrap's own --overlay: works, because AppArmor's bwrap profile lets bwrap make a namespace"
ls /etc/apparmor.d | grep -E 'bwrap' | tr '\n' ' '; echo
fresh
bwrap --unshare-user --dev-bind / / --overlay-src "$M/lower" --overlay "$M/upper" "$M/work" "$M/mnt" bash -c "
id -u; grep ' $M/mnt' /proc/self/mountinfo | cut -d' ' -f5,7- | cut -c1-140
echo w >>$M/mnt/d/a; echo merged: \$(cat $M/mnt/d/a) lower: \$(cat $M/lower/d/a)
stat -c 'merged ino=%i' $M/mnt/d/a; stat -c 'lower  ino=%i' $M/lower/d/a" || die "bwrap overlay"
echo "on the host afterwards: mnt holds $(find "$M/mnt" -mindepth 1 | wc -l) entries, mounts $(grep -c "$M/mnt" /proc/self/mountinfo)"

echo; echo "== 8. ...but a process inside bwrap cannot mount: the profile denies its children capabilities, even with --cap-add"
fresh
bwrap --unshare-user --cap-add CAP_SYS_ADMIN --dev-bind / / --proc /proc bash -c "
grep CapEff /proc/self/status
$PY -c \"
import ctypes,os
libc=ctypes.CDLL(None,use_errno=True)
r=libc.mount(b'overlay',b'$M/mnt',b'overlay',0,b'userxattr,lowerdir=$M/lower,upperdir=$M/upper,workdir=$M/work')
print('mount() =',r,os.strerror(ctypes.get_errno()))
\"; cat /proc/self/attr/current" 2>&1

fresh
chmod -R u+rwx "$M"; rm -rf "${M:?}"
echo; echo "ALL EXPECTATIONS HELD"
