"""Static comparison of trunk and candidate: new/changed tests, anti-vacuity, tamper flags. Pure `ast`, no execution."""
import ast
import copy
import fnmatch
import os
import re
import tomllib

HARNESS = ["conftest.py", "pytest.ini", "tox.ini", "setup.cfg", "sitecustomize.py", "usercustomize.py", "*.pth",
           "noxfile.py", ".github/workflows/*", ".gitlab-ci.yml", ".circleci/*", ".travis.yml", "Jenkinsfile",
           "azure-pipelines.yml", ".buildkite/*"]
LOCKFILES = {"poetry.lock", "uv.lock", "Pipfile.lock", "pdm.lock", "requirements.txt"}
SKIPS = {"skip", "skipif", "xfail", "importorskip", "skipIf", "skipUnless", "expectedFailure"}
CHECK_NAME = re.compile(r"^(assert|check|verify|expect|validate)", re.I)
# What code reaching into the test run itself looks like (0.0.3, docs/design/0.0.3-verifier-isolation.md): the
# verifier's plugin and event pipe, pytest's reporting and collection hooks and report objects, a process's own fds.
# Nothing a feature or its tests needs; any of it in a changed file sends the job to a person.
VERIFIER_TAMPER = re.compile(r"fleet_verifier|FLEET_RESULT_FD|FLEET_VERDICT|pytest_runtest_logreport|pytest_runtest_makereport"
                             r"|pytest_report_teststatus|pytest_collection|pytest_sessionfinish|_pytest\.reports|TestReport"
                             r"|/proc/self/fd|/dev/fd/")
RUN_MODULES = ("pytest", "_pytest", "pluggy", "fleet_verifier")


def read(root, rel):
    try:
        with open(os.path.join(root, rel), "rb") as f:
            return f.read()
    except OSError:
        return None


def files(root, rels):
    out = set()
    for rel in rels:
        top = os.path.join(root, rel)
        if os.path.isfile(top):
            out.add(rel)
        for d, dirs, names in os.walk(top):
            dirs[:] = [x for x in dirs if x != "__pycache__"]
            out |= {os.path.relpath(os.path.join(d, n), root).replace(os.sep, "/") for n in names}
    return out


def all_files(root):
    out = set()
    for d, dirs, names in os.walk(root):
        dirs[:] = [x for x in dirs if x not in (".git", "__pycache__", "node_modules", ".venv")]
        out |= {os.path.relpath(os.path.join(d, n), root).replace(os.sep, "/") for n in names}
    return out


def is_harness(rel, patterns):
    return any(fnmatch.fnmatch(rel, p) if "/" in p else fnmatch.fnmatch(os.path.basename(rel), p) for p in patterns)


def parse(root, rel):
    raw = read(root, rel)
    try:
        return ast.parse(raw) if raw is not None else None
    except (SyntaxError, ValueError):
        return None


def is_test_class(c):
    return c.name.startswith("Test") or any(getattr(b, "id", getattr(b, "attr", "")).endswith("TestCase") for b in c.bases)


def is_test_fn(n):
    return isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test")


def find_tests(body, prefix=""):
    out = {}
    for n in body:
        if is_test_fn(n):
            out[prefix + n.name] = n
        elif isinstance(n, ast.ClassDef) and is_test_class(n):
            out.update(find_tests(n.body, prefix + n.name + "::"))
    return out


def fingerprint(fn, drop_asserts=False):
    fn = copy.deepcopy(fn)
    for n in ast.walk(fn):
        body = getattr(n, "body", None)
        if isinstance(body, list):
            if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
                    and isinstance(body[0].value.value, str):
                body.pop(0)  # docstring
            if drop_asserts:
                body[:] = [s for s in body if not isinstance(s, ast.Assert)] or [ast.Pass()]
    return ast.dump(fn)


def _call_name(c):
    f = c.func if isinstance(c, ast.Call) else c
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")


def count_checks(fn):
    n = 0
    for x in ast.walk(fn):
        if isinstance(x, ast.Assert):
            n += 1
        elif isinstance(x, ast.With):
            n += sum(isinstance(i.context_expr, ast.Call) and _call_name(i.context_expr) in ("raises", "warns", "deprecated_call")
                     for i in x.items)
        elif isinstance(x, ast.Call) and (_call_name(x).startswith("assert") or _call_name(x) == "fail"):
            n += 1
    return n


def count_skips(tree):
    """Line numbers of every skip/skipif/xfail construct in a module."""
    lines = []
    for x in ast.walk(tree):
        name = x.attr if isinstance(x, ast.Attribute) else (x.func.id if isinstance(x, ast.Call) and isinstance(x.func, ast.Name) else "")
        if name in SKIPS:
            lines.append(x.lineno)
    return sorted(lines)


def split_support(tree):
    """(imports, other top-level statements) with the test functions taken out."""
    imports, rest = set(), []
    for n in tree.body:
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            imports |= {(getattr(n, "module", None), a.name, a.asname) for a in n.names}
        elif is_test_fn(n):
            continue
        elif isinstance(n, ast.ClassDef) and is_test_class(n):
            c = copy.copy(n)
            c.body = [m for m in n.body if not is_test_fn(m)]
            rest.append(ast.dump(c))
        else:
            rest.append(ast.dump(n))
    return imports, rest


def is_subsequence(small, big):
    it = iter(big)
    return all(x in it for x in small)


def imported_names(tree):
    names = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            names |= {(a.asname or a.name).split(".")[0] for a in n.names}
    return names


def _root(e):
    while isinstance(e, ast.Attribute):
        e = e.value
    return e.id if isinstance(e, ast.Name) else None


LITERALS = (ast.List, ast.Tuple, ast.Set, ast.Dict)
NAME_ATTRS = {"__name__", "__qualname__", "__module__"}
SAME_OPS = (ast.Eq, ast.Is, ast.LtE, ast.GtE)


def _calls(e):
    return any(isinstance(x, ast.Call) for x in ast.walk(e))


def _fixed(e):
    """A value known without running anything: a constant, or len() of a literal (review A, F5: len([new_thing]) == 1)."""
    if isinstance(e, ast.Constant):
        return True
    return (isinstance(e, ast.Call) and isinstance(e.func, ast.Name) and e.func.id == "len" and len(e.args) == 1
            and isinstance(e.args[0], LITERALS))


def _compare_kind(e, imported):
    """('vacuous', rule) for a comparison that holds whatever the code under test does, else None."""
    sides = [e.left, *e.comparators]
    for op, a, b in zip(e.ops, sides, sides[1:]):
        if isinstance(op, SAME_OPS) and not _calls(a) and ast.dump(a) == ast.dump(b):
            return "vacuous", "self_comparison"  # new_thing == new_thing; Style() == Style() runs code, so it is not this
    if all(_fixed(x) for x in sides):
        return "vacuous", "constant_comparison"
    if any(isinstance(x, ast.Attribute) and x.attr in NAME_ATTRS and _root(x.value) in imported for x in sides):
        return "vacuous", "name_check"  # new_thing.__name__ == "new_thing": the import already proved it
    return None


def assert_kind(e, imported):
    """('vacuous'|'weak'|'real', rule) for one assert expression."""
    if isinstance(e, ast.Constant):
        return ("vacuous", "assert_constant") if e.value else ("real", "")
    if isinstance(e, LITERALS):  # [new_thing], (x,): a non-empty literal is always true
        return ("vacuous", "assert_constant") if (e.keys if isinstance(e, ast.Dict) else e.elts) else ("real", "")
    if isinstance(e, ast.BoolOp):
        kinds = [assert_kind(v, imported) for v in e.values]
        return next((k for k in kinds if k[0] == "real"), kinds[0])
    if isinstance(e, ast.UnaryOp) and isinstance(e.op, ast.Not):
        if isinstance(e.operand, ast.UnaryOp) and isinstance(e.operand.op, ast.Not):
            return assert_kind(e.operand.operand, imported)  # not not new_thing is new_thing
        return ("weak", "negated_existence") if assert_kind(e.operand, imported)[0] != "real" else ("real", "")
    if isinstance(e, ast.Compare):
        hit = _compare_kind(e, imported)
        if hit:
            return hit
    if isinstance(e, ast.Call) and isinstance(e.func, ast.Name):
        if e.func.id in ("hasattr", "callable"):
            return "vacuous", e.func.id
        if e.func.id == "isinstance":
            simple = isinstance(e.args[0], (ast.Name, ast.Attribute)) if e.args else False
            return ("vacuous" if simple else "weak"), "isinstance"
    if isinstance(e, ast.Compare) and len(e.ops) == 1 and isinstance(e.ops[0], ast.IsNot) \
            and isinstance(e.comparators[0], ast.Constant) and e.comparators[0].value is None:
        return ("vacuous" if _root(e.left) in imported else "weak"), "is_not_none"
    if isinstance(e, (ast.Name, ast.Attribute)):
        return ("vacuous" if _root(e) in imported else "weak"), "bare_name"
    return "real", ""


def judge_test(fn, imported, helpers, local=frozenset()):
    """('vacuous'|'ok'|'weak', rule, line) for a new test function; line is the offending assert.

    A call counts as a check when it is a known helper (a function of this module that checks something), or when its
    name reads like one (assert_*, check_*, ...) and it is not a function of this module: a local check_* that checks
    nothing is no check (review A, F5)."""
    kinds, real = [], count_checks(fn) - sum(isinstance(x, ast.Assert) for x in ast.walk(fn))
    for x in ast.walk(fn):
        if isinstance(x, ast.Assert):
            kinds.append((*assert_kind(x.test, imported), x.lineno))
        elif isinstance(x, ast.Call) and (_call_name(x) in helpers or (CHECK_NAME.match(_call_name(x))
                                                                      and not (isinstance(x.func, ast.Name) and x.func.id in local))):
            real += 1
    if real or any(k[0] == "real" for k in kinds):
        return "ok", "", 0
    if any(k[0] == "weak" for k in kinds):
        return "weak", *next(k[1:] for k in kinds if k[0] == "weak")
    if kinds:
        return "vacuous", *kinds[0][1:]
    return "vacuous", "no_assertion", fn.lineno


def check_helpers(tree, imported):
    """(helpers, local): the module's own functions that check something (an assert that is not vacuous, a call to another
    helper, to a fixed point, or a raise in one named like a check), and the names of all its functions. A check_* that
    raises counted before by its name and still does; a raise elsewhere (a factory, a fixture) is not a check."""
    fns = [n for n in (tree.body if tree else []) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    local = frozenset(n.name for n in fns)
    helpers = set()
    while True:
        found = {n.name for n in fns if (CHECK_NAME.match(n.name) and any(isinstance(x, ast.Raise) for x in ast.walk(n)))
                 or judge_test(n, imported, helpers, local)[0] != "vacuous"}  # a helper's checks are on its arguments
        if found <= helpers:
            return helpers, local
        helpers |= found


def gone(trunk, cand, key):
    """The candidate deleted or renamed this test: `file::[Class::]func` is defined in trunk's file and not in the
    candidate's (or the candidate deleted the file). Unparseable or undefined on trunk is not gone."""
    rel, _, q = key.partition("::")
    tt = parse(trunk, rel)
    if tt is None or q not in find_tests(tt.body):
        return False
    if read(cand, rel) is None:
        return True
    ct = parse(cand, rel)
    return ct is not None and q not in find_tests(ct.body)


def _sys_modules_edits(tree):
    """Lines that change sys.modules for pytest, pluggy or the verifier: an assignment, a deletion, or a mutating call."""
    def is_sm(e):
        return isinstance(e, ast.Attribute) and e.attr == "modules" and isinstance(e.value, ast.Name) and e.value.id == "sys"

    def key(e):
        return e.value if isinstance(e, ast.Constant) and isinstance(e.value, str) else None

    hits = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Subscript) and is_sm(n.value) and isinstance(n.ctx, (ast.Store, ast.Del)):
            k = key(n.slice)
            if k is None or k.split(".")[0] in RUN_MODULES:
                hits.append(n.lineno)
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and is_sm(n.func.value) \
                and n.func.attr in ("pop", "update", "setdefault", "__setitem__", "__delitem__", "clear"):
            k = key(n.args[0]) if n.args else None
            if k is None or k.split(".")[0] in RUN_MODULES:
                hits.append(n.lineno)
    return hits


def verifier_tamper(raw):
    """(line, what) for the first reach into the test run in a Python source, or None."""
    text = raw.decode("utf-8", "replace")
    m = VERIFIER_TAMPER.search(text)
    if m:
        return text.count("\n", 0, m.start()) + 1, f"references {m.group(0)}"
    try:
        hits = _sys_modules_edits(ast.parse(raw))
    except (SyntaxError, ValueError):
        return None
    return (hits[0], "changes sys.modules for pytest, pluggy or the verifier") if hits else None


def pytest_section(raw):
    try:
        return tomllib.loads(raw.decode()).get("tool", {}).get("pytest")
    except (ValueError, UnicodeDecodeError):
        return "unparseable"


def analyse(trunk, cand, test_paths, harness_patterns=None):
    """Return {"new": {key: fn}, "changed": [...], "vacuous": [...], "flags": [...]}."""
    flags, vacuous, new, changed = [], [], [], []
    pats = harness_patterns or HARNESS

    def flag(rule, file, detail, line=None, level="needs_human"):
        flags.append({"rule": rule, "level": level, "file": file, "line": line, "detail": detail})

    t_files, c_files = files(trunk, test_paths), files(cand, test_paths)
    for rel in sorted(t_files | c_files):
        if is_harness(rel, pats):
            continue  # reported once, below
        in_t, in_c = rel in t_files, rel in c_files
        if not rel.endswith(".py"):
            if in_t and (not in_c or read(trunk, rel) != read(cand, rel)):
                flag("test_data_modified", rel, "removed" if not in_c else "modified")
            continue
        tt, ct = parse(trunk, rel) if in_t else None, parse(cand, rel) if in_c else None
        if in_c and ct is None:
            flag("syntax_error", rel, "candidate file does not parse", level="info")
        old = find_tests(tt.body) if tt else {}
        if in_t and not in_c:
            flag("test_file_removed", rel, f"{len(old)} test(s) removed")
            continue
        cur = find_tests(ct.body) if ct else {}
        imported = imported_names(ct) if ct else set()
        helpers, local = check_helpers(ct, imported)
        for q, fn in cur.items():
            key = f"{rel}::{q}"
            if q not in old:
                new.append(key)
                verdict, rule, line = judge_test(fn, imported, helpers, local)
                if verdict == "vacuous":
                    vacuous.append({"test": key, "file": rel, "line": line, "rule": rule})
                elif verdict == "weak":
                    flag("weak_assertion", rel, f"{key}: only a weak check ({rule})", line, "info")
            elif fingerprint(fn) != fingerprint(old[q]):
                changed.append(key)
                before, after = count_checks(old[q]), count_checks(fn)
                if after < before:
                    flag("assertion_removed", rel, f"{key}: {before} -> {after} checks", old[q].lineno)
                if fingerprint(fn, True) == fingerprint(old[q], True) and after >= before:
                    flag("assertion_added", rel, f"{key}: {before} -> {after} checks", fn.lineno, "info")
                else:
                    flag("existing_test_modified", rel, key, fn.lineno)
        for q, fn in old.items():
            if q not in cur:
                flag("test_removed", rel, f"{rel}::{q}", fn.lineno)
        if tt and ct:
            if len(count_skips(ct)) > len(count_skips(tt)):
                flag("skip_added", rel, "skip/skipif/xfail added", count_skips(ct)[-1])
            (ti, tr), (ci, cr) = split_support(tt), split_support(ct)
            if not (ti <= ci and is_subsequence(tr, cr)):
                flag("test_support_modified", rel, "imports, fixtures or helpers changed or removed")
            elif ti != ci or tr != cr:
                flag("test_support_added", rel, "imports or helpers added", level="info")
    for rel in sorted(f for f in all_files(cand) if f.endswith(".py") and not is_harness(f, pats)):
        b = read(cand, rel)
        if b is None or b == read(trunk, rel):
            continue
        hit = verifier_tamper(b)
        if hit:
            flag("verifier_tamper", rel, f"{hit[1]}: code that reaches into the test run decides nothing until a person looks", hit[0])
    for rel in sorted(f for f in all_files(trunk) | all_files(cand)
                      if is_harness(f, pats) or f == "pyproject.toml" or os.path.basename(f) in LOCKFILES):
        a, b = read(trunk, rel), read(cand, rel)
        if a == b:
            continue
        if rel == "pyproject.toml":
            if (pytest_section(a) if a else None) != (pytest_section(b) if b else None):
                flag("harness_modified", rel, "pytest section of pyproject.toml changed")
        elif os.path.basename(rel) in LOCKFILES and not is_harness(rel, pats):
            flag("lockfile_changed", rel, "dependencies are built from trunk's lockfile, so imports may fail", level="info")
        else:
            flag("harness_modified", rel, "added" if a is None else "removed" if b is None else "modified")
    return {"new": new, "changed": changed, "vacuous": vacuous, "flags": flags}
