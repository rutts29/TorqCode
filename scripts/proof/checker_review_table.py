"""The review's 28 host cases (reviews/adversarial-0.1.0/checker/repro/host_cases.py, kept in verifier/tests/review_cases.py)
against this checker: one line per case with the verdict it must get and the one it got. Exit 1 on any mismatch.
    cd verifier && uv run --no-project --with pytest==7.4.4 python ../scripts/proof/checker_review_table.py"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS = os.path.join(HERE, "..", "..", "verifier", "tests")
sys.path[:0] = [os.path.abspath(os.path.join(TESTS, "..")), os.path.abspath(TESTS)]
import review_cases as rc  # noqa: E402
from test_review_cases import EXPECT, EXTRA  # noqa: E402

bad = 0
for name, (want, codes) in EXPECT.items():
    with tempfile.TemporaryDirectory(prefix="checker-review-") as tmp:
        os.environ["FLEET_DEPS"] = os.path.join(tmp, "nodeps")
        res = rc.CASES[name][0](tmp)
    got = [r["code"] for r in res["reasons"]]
    ok = res["verdict"] == want and set(codes) <= set(got) and (want != "pass" or got == [])
    if ok and name in EXTRA:
        try:
            EXTRA[name](res)
        except AssertionError as e:
            ok = False
            print("   extra check failed:", e)
    bad += not ok
    runs = " ".join(f"{r['run']}{'*' if r['full'] else ''}" for r in res.get("evidence", {}).get("runs", []))
    print(f"{'ok  ' if ok else 'FAIL'} {name:46} want {want:11} got {res['verdict']:11} {got}  runs: {runs or '-'}")
print(f"{len(EXPECT) - bad} of {len(EXPECT)} review cases have the verdict this checker must give")
sys.exit(1 if bad else 0)
