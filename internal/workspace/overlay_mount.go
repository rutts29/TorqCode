package workspace

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// Mounter is the one swappable piece of the overlay provider: how a base is
// protected and how a merged view is mounted over it. Everything else (bases,
// git state, records, garbage collection) does not know which one is in use.
type Mounter interface {
	Name() string
	// Seal makes a finished base read-only in the way this mechanism's merged
	// view tolerates. It may be called again on a sealed base.
	Seal(ctx context.Context, base string) error
	// Release undoes whatever Seal holds, so the base can be deleted.
	Release(ctx context.Context, base string) error
	// Mount makes target the merged view of lower and upper. It returns once
	// the mount is usable, and the mount outlives the calling process.
	Mount(ctx context.Context, lower, upper, work, target string) error
	// Unmount takes target down, also when its helper process is dead. The
	// caller has checked that target is mounted and verifies afterwards.
	Unmount(ctx context.Context, target string) error
}

// DetectMounter prefers the kernel's overlay, which needs privilege over the
// current mount namespace (root, or a container with CAP_SYS_ADMIN), and falls
// back to fuse-overlayfs. It proves the kernel path with a real mount in a
// scratch directory under root.
func DetectMounter(root string) (Mounter, error) {
	if err := os.MkdirAll(root, 0o755); err != nil {
		return nil, err
	}
	scratch, err := os.MkdirTemp(root, ".probe-")
	if err != nil {
		return nil, err
	}
	defer func() { _ = removeTree(scratch) }()
	dirs := map[string]string{}
	for _, d := range []string{"lower", "upper", "work", "merged"} {
		dirs[d] = filepath.Join(scratch, d)
		if err := os.Mkdir(dirs[d], 0o755); err != nil {
			return nil, err
		}
	}
	kerr := syscall.Mount("overlay", dirs["merged"], "overlay", 0, kernelOpts(dirs["lower"], dirs["upper"], dirs["work"]))
	if kerr == nil {
		_ = syscall.Unmount(dirs["merged"], 0)
		return KernelOverlay{}, nil
	}
	for _, bin := range []string{"fuse-overlayfs", "fusermount3"} {
		if _, err := exec.LookPath(bin); err != nil {
			return nil, fmt.Errorf("no overlay mechanism: kernel overlay refused (%v) and %w", kerr, err)
		}
	}
	return FuseOverlayfs{}, nil
}

// overrideStatXattr is the stat fuse-overlayfs presents for a lower-layer file
// when mounted with xattr_permissions=2: the disk says read-only, the merged
// view says what git checked out, and a copy-up gets the presented mode.
const overrideStatXattr = "user.fuseoverlayfs.override_stat"

// FuseOverlayfs mounts through fuse-overlayfs and fusermount3: no privilege,
// one helper process per mount, every merged-view syscall crossing to it.
type FuseOverlayfs struct {
	// Options are extra fuse-overlayfs options, comma separated, for tuning runs.
	Options string
}

func (FuseOverlayfs) Name() string { return "fuse-overlayfs" }

// Seal removes write permission from every file and directory. A plain chmod
// would make the merged view unwritable too (the overlay shows the lower's
// mode and copy-up keeps it), so the real mode goes in an xattr first: user
// xattrs need write permission on the inode. It stops ordinary writes to the
// base; the same uid can chmod it back (brief section 6), and an agent in a
// container sees only the merged view.
func (FuseOverlayfs) Seal(ctx context.Context, base string) error {
	uid, gid := os.Getuid(), os.Getgid()
	return filepath.WalkDir(base, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if err := ctx.Err(); err != nil {
			return err
		}
		if !d.IsDir() && !d.Type().IsRegular() {
			return nil // a symlink has no user xattrs and its mode means nothing
		}
		fi, err := d.Info()
		if err != nil {
			return err
		}
		mode := fi.Mode().Perm()
		if mode&0o222 == 0 {
			return nil // already sealed
		}
		v := fmt.Sprintf("%d:%d:%04o", uid, gid, mode)
		if err := syscall.Setxattr(p, overrideStatXattr, []byte(v), 0); err != nil {
			return fmt.Errorf("seal %s: %w", p, err)
		}
		return os.Chmod(p, mode&^0o222)
	})
}

// Release has nothing to undo: removeTree restores write permission as it goes.
func (FuseOverlayfs) Release(context.Context, string) error { return nil }

func (f FuseOverlayfs) Mount(ctx context.Context, lower, upper, work, target string) error {
	if err := checkMountPaths(lower, upper, work); err != nil {
		return err
	}
	opts := fmt.Sprintf("xattr_permissions=2,lowerdir=%s,upperdir=%s,workdir=%s", lower, upper, work)
	if f.Options != "" {
		opts = f.Options + "," + opts
	}
	cmd := exec.CommandContext(ctx, "fuse-overlayfs", "-o", opts, target)
	cmd.WaitDelay = 5 * time.Second
	if out, err := cmd.CombinedOutput(); err != nil {
		return fmt.Errorf("fuse-overlayfs %s: %w: %s", target, err, strings.TrimSpace(string(out)))
	}
	return nil
}

// Unmount: -u works on a healthy mount and on one whose helper was killed. A
// process with its working directory inside makes it busy; the lazy form then
// detaches the mount now and the helper exits when that process lets go.
func (FuseOverlayfs) Unmount(ctx context.Context, target string) error {
	out, err := exec.CommandContext(ctx, "fusermount3", "-u", target).CombinedOutput()
	if err == nil {
		return nil
	}
	if lazy, lerr := exec.CommandContext(ctx, "fusermount3", "-uz", target).CombinedOutput(); lerr != nil {
		return fmt.Errorf("fusermount3 -u %s: %w: %s; -uz: %s", target, err, strings.TrimSpace(string(out)), strings.TrimSpace(string(lazy)))
	}
	return nil
}

// KernelOverlay mounts with the kernel's overlayfs: no helper process and no
// crossing to user space. It needs CAP_SYS_ADMIN over the mount namespace, and
// the mount exists only in that namespace.
type KernelOverlay struct{}

func (KernelOverlay) Name() string { return "kernel-overlay" }

// Seal bind-mounts the base read-only over itself: enforced by the kernel for
// anyone in this mount namespace, and file modes stay as git wrote them. That
// is why this mechanism needs no xattr.
func (KernelOverlay) Seal(_ context.Context, base string) error {
	mounted, err := isMountPoint(base)
	if err != nil || mounted {
		return err
	}
	if err := syscall.Mount(base, base, "", syscall.MS_BIND, ""); err != nil {
		return fmt.Errorf("bind %s: %w", base, err)
	}
	if err := syscall.Mount("", base, "", syscall.MS_REMOUNT|syscall.MS_BIND|syscall.MS_RDONLY, ""); err != nil {
		return errors.Join(fmt.Errorf("remount %s read-only: %w", base, err), syscall.Unmount(base, 0))
	}
	return nil
}

func (KernelOverlay) Release(_ context.Context, base string) error {
	for {
		mounted, err := isMountPoint(base)
		if err != nil || !mounted {
			return err
		}
		if err := syscall.Unmount(base, 0); err != nil {
			return fmt.Errorf("unmount %s: %w", base, err)
		}
	}
}

func (k KernelOverlay) Mount(ctx context.Context, lower, upper, work, target string) error {
	if err := checkMountPaths(lower, upper, work); err != nil {
		return err
	}
	// A new mount namespace (a restarted container) has lost the bind.
	if err := k.Seal(ctx, lower); err != nil {
		return err
	}
	if err := syscall.Mount("overlay", target, "overlay", 0, kernelOpts(lower, upper, work)); err != nil {
		return fmt.Errorf("mount overlay %s: %w", target, err)
	}
	return nil
}

func (KernelOverlay) Unmount(_ context.Context, target string) error {
	if err := syscall.Unmount(target, 0); err == nil || !errors.Is(err, syscall.EBUSY) {
		return err
	}
	return syscall.Unmount(target, syscall.MNT_DETACH)
}

// kernelOpts: userxattr is what lets overlayfs keep its metadata in a user
// namespace, where trusted.* xattrs are not writable.
func kernelOpts(lower, upper, work string) string {
	return fmt.Sprintf("userxattr,lowerdir=%s,upperdir=%s,workdir=%s", lower, upper, work)
}

// checkMountPaths refuses what would change the meaning of a mount option string.
func checkMountPaths(paths ...string) error {
	for _, p := range paths {
		if strings.ContainsAny(p, ",:\n") {
			return fmt.Errorf("refusing a path with ',' or ':' in a mount option: %q", p)
		}
	}
	return nil
}

// mountsUnder lists mount points at or below dir, read from the kernel's own
// table for this process, so it also sees mounts whose helper is dead.
func mountsUnder(dir string) ([]string, error) {
	b, err := os.ReadFile("/proc/self/mountinfo")
	if err != nil {
		return nil, err
	}
	return parseMountsUnder(string(b), dir), nil
}

func parseMountsUnder(mountinfo, dir string) []string {
	var out []string
	for line := range strings.SplitSeq(mountinfo, "\n") {
		f := strings.Fields(line)
		if len(f) < 5 {
			continue
		}
		p := decodeMountPath(f[4])
		if p == dir || strings.HasPrefix(p, dir+"/") {
			out = append(out, p)
		}
	}
	return out
}

// decodeMountPath undoes mountinfo's octal escapes (\040 for a space, and so on).
func decodeMountPath(s string) string {
	if !strings.Contains(s, `\`) {
		return s
	}
	var b strings.Builder
	for i := 0; i < len(s); i++ {
		if s[i] == '\\' && i+3 < len(s) {
			if v, err := strconv.ParseUint(s[i+1:i+4], 8, 8); err == nil {
				b.WriteByte(byte(v))
				i += 3
				continue
			}
		}
		b.WriteByte(s[i])
	}
	return b.String()
}

func isMountPoint(p string) (bool, error) {
	ms, err := mountsUnder(p)
	if err != nil {
		return false, err
	}
	for _, m := range ms {
		if m == p {
			return true, nil
		}
	}
	return false, nil
}

// mountState says what is at target: nothing mounted, a healthy mount, or one
// whose helper died. Two stats and an open, cheap enough for every Exec, where
// reading mountinfo with a thousand mounts is not.
type mountState int

const (
	mountAbsent mountState = iota
	mountHealthy
	mountStale
)

func stateOf(target string) (mountState, error) {
	var st, parent syscall.Stat_t
	if err := syscall.Stat(target, &st); err != nil {
		switch {
		case errors.Is(err, syscall.ENOTCONN):
			return mountStale, nil
		case errors.Is(err, syscall.ENOENT):
			return mountAbsent, nil
		}
		return mountAbsent, fmt.Errorf("stat %s: %w", target, err)
	}
	if err := syscall.Stat(filepath.Dir(target), &parent); err != nil {
		return mountAbsent, fmt.Errorf("stat %s: %w", filepath.Dir(target), err)
	}
	if st.Dev == parent.Dev {
		return mountAbsent, nil
	}
	// The stat above proves nothing about the helper: fuse-overlayfs tells the
	// kernel to cache attributes for decades, so stat answers from the cache after
	// the helper is dead. Opening the directory has to go and ask.
	fd, err := syscall.Open(target, syscall.O_RDONLY|syscall.O_DIRECTORY, 0)
	if err != nil {
		if errors.Is(err, syscall.ENOTCONN) {
			return mountStale, nil
		}
		return mountAbsent, fmt.Errorf("open %s: %w", target, err)
	}
	if err := syscall.Close(fd); err != nil {
		return mountAbsent, fmt.Errorf("close %s: %w", target, err)
	}
	return mountHealthy, nil
}

// removeTree is RemoveAll for a tree with read-only directories: a sealed base,
// or the mode-0 directory kernel overlay leaves in its workdir. Go's RemoveAll
// does not chmod, and unlink needs write permission on the parent.
func removeTree(p string) error {
	err := filepath.WalkDir(p, func(q string, d fs.DirEntry, err error) error {
		if err != nil {
			return nil // RemoveAll below reports whatever is really in the way
		}
		if d.IsDir() {
			_ = os.Chmod(q, 0o700)
		}
		return nil
	})
	if err != nil {
		return err
	}
	return os.RemoveAll(p)
}
