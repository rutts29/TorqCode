"""The uid split between the reporter (this process) and the runner (pytest with the code under test).

docs/design/0.0.3-verifier-isolation.md. The container starts as root with only CAP_SETUID, CAP_SETGID and CAP_KILL
(`--cap-drop ALL`, `--security-opt no-new-privileges`, `--init` so PID 1 is docker-init, not a shell). `Isolation.start`
drops the reporter to uid/gid 10001 at once, keeping 0 as the *saved* id: effective capabilities go empty, the
process turns non-dumpable (its /proc entries become root's, so another uid cannot open its fds or environ), and the
three capabilities stay in the permitted set for the two things only the reporter may do:

- start the runner: the child sets its ids back to 0 just before exec (`_preexec`), and execs `setpriv` (util-linux,
  in the base image), which becomes uid/gid 10002 with no groups and no_new_privs, then execs Python. The runner has
  no capabilities and no way back;
- kill every runner process: `kill(-1, SIGKILL)` with euid 0 reaches all processes but PID 1 and the reporter,
  including daemons that left the runner's session, so nothing from one run survives into the next tree.

Started as any other uid (the host unit tests) there is no split. Inside the image `FLEET_REQUIRE_ISOLATION=1` makes
that a refusal: an old `--user 10001` command line fails closed instead of running the code under test beside the
reporter.
"""
import os
import shutil
import signal
import stat
import subprocess
import time

REPORTER = 10001
RUNNER = 10002


class IsolationError(Exception):
    pass


class Isolation:
    def __init__(self, active, setpriv=""):
        self.active, self.setpriv = active, setpriv

    @classmethod
    def start(cls):
        if os.getuid() == 0 and os.geteuid() == 0:
            setpriv = shutil.which("setpriv", path="/usr/bin:/bin")
            if not setpriv:
                raise IsolationError("setpriv is not in the image")
            os.setgroups([])
            os.setresgid(REPORTER, REPORTER, 0)
            os.setresuid(REPORTER, REPORTER, 0)
            return cls(True, setpriv)
        if os.environ.get("FLEET_REQUIRE_ISOLATION") == "1":
            raise IsolationError(f"started as uid {os.getuid()}: the image runs the checker only as root with "
                                 "--cap-add SETUID,SETGID,KILL, so it can split the reporter from the runner")
        return cls(False)

    def argv(self, cmd):
        """`cmd` as the runner's uid."""
        if not self.active:
            return list(cmd)
        return [self.setpriv, f"--reuid={RUNNER}", f"--regid={RUNNER}", "--clear-groups", "--no-new-privs", "--", *cmd]

    @property
    def preexec(self):
        return _preexec if self.active else None

    def run(self, cmd, **kw):
        """Run `cmd` to completion as the runner's uid."""
        return subprocess.run(self.argv(cmd), preexec_fn=self.preexec, stdin=subprocess.DEVNULL, **kw)

    def share(self, root):
        """chmod a+rwX under root (no symlinks followed): the runner writes in the trees the reporter built."""
        if not self.active:
            return
        for d, dirs, files in os.walk(root):
            for n in [*dirs, *files]:
                p = os.path.join(d, n)
                st = os.lstat(p)
                if stat.S_ISLNK(st.st_mode):
                    continue
                exe = stat.S_ISDIR(st.st_mode) or st.st_mode & 0o111
                os.chmod(p, st.st_mode | (0o777 if exe else 0o666))
        os.chmod(root, 0o777)

    def rm(self, path, rm_tree):
        """Remove a tree the runner wrote in: its own entries first, as its uid, then the rest."""
        if self.active and os.path.lexists(path):
            self.run(["rm", "-rf", "--", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        rm_tree(path)

    def kill_all(self, pgid=None, timeout=10.0):
        """Kill every runner process; True once none is left. Without the split, the run's process group."""
        if not self.active:
            if pgid is not None:
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            return True
        deadline = time.monotonic() + timeout
        while True:
            os.setresuid(0, 0, 0)  # effective capabilities return from the permitted set, CAP_KILL among them
            try:
                os.kill(-1, signal.SIGKILL)  # every process but PID 1 and this one
            except ProcessLookupError:
                pass
            finally:
                os.setresuid(REPORTER, REPORTER, 0)
            if not self.survivors() or time.monotonic() > deadline:
                return not self.survivors()
            time.sleep(0.05)

    @staticmethod
    def survivors():
        """Live (non-zombie) processes owned by the runner's uid. /proc/<pid>/status is world-readable."""
        left = []
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                with open(f"/proc/{pid}/status") as f:
                    fields = dict(line.split(":", 1) for line in f if ":" in line)
            except OSError:
                continue
            uids = fields.get("Uid", "").split()
            if str(RUNNER) in uids and not fields.get("State", "").strip().startswith("Z"):
                left.append(int(pid))
        return left


def _preexec():
    os.setresuid(0, 0, 0)  # the saved id; setpriv then gives up root for good
