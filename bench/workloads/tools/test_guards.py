#!/usr/bin/env python3
"""Prove gate.py's limits on the real container runtime. Exits 1 on any failed check.

usage: test_guards.py <repo>     (any synced workload; uses its venv, makes a throwaway tree)
"""
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import gate

fails = 0


def check(desc: str, ok: bool, detail: str = "") -> None:
    global fails
    print(f"{'PASS' if ok else 'FAIL'}  {desc}{'' if ok else '  :: ' + detail}", flush=True)
    fails += not ok




def mine() -> set[str]:
    out = subprocess.run(["docker", "ps", "--format", "{{.Names}}"], env=gate.docker_env(), capture_output=True, text=True).stdout
    return {n for n in out.split() if n.startswith("fleet-gate-")}


def main() -> int:
    cfg = dict(gate.load(sys.argv[1]), workdir=".")
    ws = pathlib.Path(tempfile.mkdtemp(prefix="guards-", dir=gate.DATA))
    out = ws / "out"
    out.mkdir()
    try:
        before = mine()

        p = gate.exec_in(cfg, ws, "exit 3", timeout=30)
        check("a command's exit code passes through", p.returncode == 3, str(p.returncode))

        p = gate.exec_in(cfg, ws, "touch /tmp/x && chmod +x /tmp/x && /tmp/x && git --version >/dev/null", timeout=30)
        check("/tmp allows execution", p.returncode == 0, p.stderr[-200:])

        t0 = time.time()
        p = gate.exec_in(cfg, ws, "sleep 300", timeout=4)
        wall = time.time() - t0
        check(f"hard timeout ends a hung command (rc {p.returncode}, {wall:.0f}s)", p.returncode == gate.EXIT_TIMEOUT and wall < 30)

        # The real hazard: pytest finishes its report and a non-daemon thread blocks interpreter exit.
        (ws / "test_stall.py").write_text(textwrap.dedent("""
            import threading, time

            def test_passes_and_leaves_a_non_daemon_thread():
                threading.Thread(target=time.sleep, args=(600,)).start()
                assert True
        """))
        cmd = "/opt/venv/bin/python -m pytest test_stall.py -q -n 0 -p no:cacheprovider -o junit_family=xunit1 --junitxml=/out/stall.xml >/out/stall.log 2>&1"
        t0 = time.time()
        p = gate.exec_in(cfg, ws, cmd, out=out, timeout=200, report="/out/stall.xml", grace=5)
        wall = time.time() - t0
        check(f"pytest that never exits is ended after the grace period (rc {p.returncode}, {wall:.0f}s)", p.returncode == gate.EXIT_STALLED and wall < 90, p.stderr[-300:])
        check("the stall is marked", (out / "stall.xml.stalled").exists())
        res = gate.outcomes(out / "stall.xml") if (out / "stall.xml").exists() else {}
        check("its report is still usable", list(res.values()) == ["passed"], str(res))
        (ws / "test_stall.py").unlink()

        (ws / "test_ok.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n")
        cmd = "/opt/venv/bin/python -m pytest test_ok.py -q -n 0 -p no:cacheprovider -o junit_family=xunit1 --junitxml=/out/ok.xml >/out/ok.log 2>&1"
        p = gate.exec_in(cfg, ws, cmd, out=out, timeout=100, report="/out/ok.xml", grace=30)
        check("a normal pytest run exits with its own code and is not marked", p.returncode == 0 and not (out / "ok.xml.stalled").exists(), str(p.returncode))

        here = str(pathlib.Path(__file__).parent)
        script = (
            f"import sys,pathlib; sys.path.insert(0,{here!r}); import gate; gate.install_cleanup();"
            f" gate.exec_in(gate.load({sys.argv[1]!r})|{{'workdir':'.'}}, pathlib.Path({str(ws)!r}), 'sleep 300', timeout=%d)"
        )
        for sig, label, limit, wait in ((signal.SIGTERM, "SIGTERM", 300, 15), (signal.SIGKILL, "SIGKILL", 12, 30)):
            parent = subprocess.Popen([sys.executable, "-c", script % limit])
            deadline = time.time() + 30
            while time.time() < deadline and not (mine() - before):
                time.sleep(0.5)
            started = mine() - before
            parent.send_signal(sig)
            parent.wait()
            deadline = time.time() + wait
            while time.time() < deadline and (mine() - before):
                time.sleep(0.5)
            check(f"parent killed with {label}: a container started ({len(started)}) and is gone", len(started) == 1 and not (mine() - before), str(mine() - before))
    finally:
        shutil.rmtree(ws, ignore_errors=True)
    print("ALL GUARD CHECKS PASSED" if not fails else f"{fails} CHECK(S) FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
