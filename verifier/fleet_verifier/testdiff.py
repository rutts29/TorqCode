"""Static comparison of trunk and candidate: new/changed tests, anti-vacuity, tamper flags. Pure `ast`, no execution."""
import ast
import builtins
import collections
import copy
import fnmatch
import os
import re
import time
import tomllib

HARNESS = ["conftest.py", "pytest.ini", "tox.ini", "setup.cfg", "sitecustomize.py", "usercustomize.py", "*.pth",
           "noxfile.py", ".github/workflows/*", ".gitlab-ci.yml", ".circleci/*", ".travis.yml", "Jenkinsfile",
           "azure-pipelines.yml", ".buildkite/*"]
LOCKFILES = {"poetry.lock", "uv.lock", "Pipfile.lock", "pdm.lock", "requirements.txt"}
SKIPS = {"skip", "skipif", "xfail", "importorskip", "skipIf", "skipUnless", "expectedFailure"}
CHECK_NAME = re.compile(r"^(assert|check|verify|expect|validate)", re.I)
RAISES = ("raises", "warns", "deprecated_call")
# What code reaching into the test run itself looks like (0.0.3, docs/design/0.0.3-verifier-isolation.md): the
# verifier's plugin and event pipe, pytest's reporting and collection hooks and report objects, a process's own fds.
# Nothing a feature or its tests needs; any of it on a line the candidate adds sends the job to a person.
VERIFIER_TAMPER = re.compile(r"fleet_verifier|FLEET_RESULT_FD|FLEET_VERDICT|pytest_runtest_logreport|pytest_runtest_makereport"
                             r"|pytest_report_teststatus|pytest_collection|pytest_sessionfinish|_pytest\.reports|(?<!\w)TestReport(?!\w)"
                             r"|/proc/self/fd|/dev/fd/")
RUN_MODULES = ("pytest", "_pytest", "pluggy", "fleet_verifier")
# What code added to an existing test file may not bind or touch (review adversarial-0.1.0, finding 1): pytest's module-level
# names and hooks, the xunit setup family, builtins, and anything that reaches a module's own namespace.
SPECIAL = {"pytestmark", "pytest_plugins", "__test__", "collect_ignore", "collect_ignore_glob"}
XUNIT = {"setup_module", "teardown_module", "setUpModule", "tearDownModule", "setup_function", "teardown_function", "setup", "teardown"}
BUILTIN_FIXTURES = {"request", "tmp_path", "tmp_path_factory", "tmpdir", "tmpdir_factory", "monkeypatch", "capsys", "capsysbinary",
                    "capfd", "capfdbinary", "caplog", "recwarn", "pytestconfig", "record_property", "record_xml_attribute",
                    "record_testsuite_property", "cache", "doctest_namespace", "testdir", "pytester"}
UNSAFE_NAMES = {"globals", "vars", "locals", "exec", "eval", "setattr", "delattr", "__import__", "compile", "__builtins__", "builtins"}
UNSAFE_ATTRS = {"__dict__", "__globals__", "f_globals", "f_locals", "f_back", "_getframe", "currentframe", "modules", "__builtins__"}
BUILTIN_NAMES = frozenset(dir(builtins))
COMPILED = (".so", ".pyd", ".pyc")
SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


class StaticTimeout(Exception):
    """The static pass ran past the check's deadline (finding 14): the verdict is an error naming the file."""

    def __init__(self, rel):
        super().__init__(f"the static pass ran out of time in {rel}")
        self.rel = rel


def _tick(deadline, rel):
    if deadline is not None and time.monotonic() > deadline:
        raise StaticTimeout(rel)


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


def under(rel, test_paths):
    return any(rel == p or rel.startswith(p.rstrip("/") + "/") for p in test_paths)


def parse(root, rel):
    raw = read(root, rel)
    try:
        return ast.parse(raw) if raw is not None else None
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


# ---------------------------------------------------------------- tests, fixtures, fingerprints

def _deco_name(d):
    f = d.func if isinstance(d, ast.Call) else d
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")


def is_fixture(n):
    return any(_deco_name(d) == "fixture" for d in getattr(n, "decorator_list", []))


def is_test_class(c):
    return c.name.startswith("Test") or any(getattr(b, "id", getattr(b, "attr", "")).endswith("TestCase") for b in c.bases)


def is_test_fn(n):
    """A function pytest may run as a test: named test*, and not a fixture (pytest never collects a fixture, finding 9)."""
    return isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test") and not is_fixture(n)


def find_tests(body, prefix=""):
    """Every test function, also the methods of a class not named Test* (a base class whose tests run through a
    subclass): changing or removing one is a change to a test. Keys pytest never collected leave fail-to-pass later."""
    out = {}
    for n in body:
        if is_test_fn(n):
            out[prefix + n.name] = n
        elif isinstance(n, ast.ClassDef):
            out.update(find_tests(n.body, prefix + n.name + "::"))
    return out


def _drop_docstrings(node):
    for n in ast.walk(node):
        body = getattr(n, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
                and isinstance(body[0].value.value, str):
            body.pop(0)
            if not body and not isinstance(n, ast.Module):
                body.append(ast.Pass())
    return node


def fingerprint(fn, drop_asserts=False):
    fn = _drop_docstrings(copy.deepcopy(fn))
    if drop_asserts:
        for n in ast.walk(fn):
            body = getattr(n, "body", None)
            if isinstance(body, list):
                body[:] = [s for s in body if not isinstance(s, ast.Assert)] or [ast.Pass()]
    return ast.dump(fn)


def _asserts(fn):
    return [ast.dump(x) for x in ast.walk(fn) if isinstance(x, ast.Assert)]


def _strip_cases(fn):
    """fn with the argvalues of every @...parametrize(names, [literal]) emptied, and those lists' element dumps."""
    fn = copy.deepcopy(fn)
    lists = []
    for d in fn.decorator_list:
        if isinstance(d, ast.Call) and _deco_name(d) == "parametrize" and len(d.args) >= 2 \
                and isinstance(d.args[1], (ast.List, ast.Tuple)) and not any(k.arg == "ids" for k in d.keywords):
            lists.append([ast.dump(e) for e in d.args[1].elts])
            d.args[1] = ast.List(elts=[], ctx=ast.Load())
        else:
            lists.append(None)
    return fn, lists


def cases_added(old, new):
    """The only change to a test is more cases on its parametrize lists: every old case is still there, in order, so
    every old id still runs the same code (finding 13a)."""
    (o, ol), (n, nl) = _strip_cases(old), _strip_cases(new)
    if fingerprint(o) != fingerprint(n) or len(ol) != len(nl):
        return False
    return any(a != b for a, b in zip(ol, nl)) and all(a == b or (a is not None and b is not None and is_subsequence(a, b))
                                                       for a, b in zip(ol, nl))


def _call_name(c):
    f = c.func if isinstance(c, ast.Call) else c
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")


def count_checks(fn):
    n = 0
    for x in ast.walk(fn):
        if isinstance(x, ast.Assert):
            n += 1
        elif isinstance(x, ast.With):
            n += sum(isinstance(i.context_expr, ast.Call) and _call_name(i.context_expr) in RAISES for i in x.items)
        elif isinstance(x, ast.Call) and (_call_name(x).startswith("assert") or _call_name(x) == "fail"
                                          or (_call_name(x) in RAISES and len(x.args) >= 2)):
            n += 1
    return n


def _skip_count(node):
    n = 0
    for x in ast.walk(node):
        name = x.attr if isinstance(x, ast.Attribute) else (x.func.id if isinstance(x, ast.Call) and isinstance(x.func, ast.Name) else "")
        n += name in SKIPS
    return n


def module_skips(tree):
    """Skip/skipif/xfail constructs at module level: outside every function and class (finding 13b)."""
    return sum(_skip_count(n) for n in tree.body if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))


def _strip_class_tests(node):
    for n in ast.walk(node):
        if isinstance(n, ast.ClassDef):
            n.body = [m for m in n.body if not is_test_fn(m)] or [ast.Pass()]
    return node


def split_support(tree):
    """(imports, dumps of the other top-level statements, those statements) with the tests taken out: test functions,
    test methods of every class at any depth (finding 13c), docstrings everywhere (13d)."""
    imports, rest, nodes = set(), [], []
    for n in tree.body:
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            imports |= {(getattr(n, "module", None), a.name, a.asname) for a in n.names}
        elif is_test_fn(n):
            continue
        elif isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
            continue  # a docstring or a bare string: inert
        else:
            rest.append(ast.dump(_drop_docstrings(_strip_class_tests(copy.deepcopy(n)))))
            nodes.append(n)
    return imports, rest, nodes


def is_subsequence(small, big):
    it = iter(big)
    return all(x in it for x in small)


def imported_names(tree):
    names = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            names |= {(a.asname or a.name).split(".")[0] for a in n.names}
    return names


def _walk_scope(node):
    """node and what runs with it, without entering nested function, class, lambda or comprehension bodies."""
    todo = [node]
    while todo:
        n = todo.pop()
        yield n
        if isinstance(n, SCOPES):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                todo.extend(n.decorator_list)
            continue
        todo.extend(ast.iter_child_nodes(n))


def _bound(stmts, imports=True):
    """Names a module's top-level statements bind."""
    out = set()
    for stmt in stmts:
        for x in _walk_scope(stmt):
            if isinstance(x, ast.Name) and isinstance(x.ctx, (ast.Store, ast.Del)):
                out.add(x.id)
            elif isinstance(x, (ast.Import, ast.ImportFrom)) and imports:
                out |= {(a.asname or a.name).split(".")[0] if isinstance(x, ast.Import) else (a.asname or a.name) for a in x.names}
            elif isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                out.add(x.name)
    return out


def _unsafe_expr(e, local_defs):
    """Why an expression evaluated at import could reach the module's own namespace, or ''. A call into imported code
    is allowed: the candidate's source can run any code in this process anyway; what is closed is the test file
    editing its own tests' names (finding 1)."""
    if e is None:
        return ""
    for x in ast.walk(e):
        if isinstance(x, (ast.NamedExpr, ast.Await, ast.Yield, ast.YieldFrom)):
            return "an assignment expression or yield at import"
        if isinstance(x, ast.Name) and x.id in UNSAFE_NAMES:
            return f"uses {x.id}"
        if isinstance(x, ast.Attribute) and x.attr in UNSAFE_ATTRS:
            return f"uses .{x.attr}"
        if isinstance(x, ast.Call):
            f = x.func
            while isinstance(f, (ast.Attribute, ast.Call, ast.Subscript)):
                f = f.func if isinstance(f, ast.Call) else f.value
            if isinstance(f, ast.Name) and f.id in local_defs:
                return f"calls {f.id}, defined in this file, at import"
    return ""


def _name_problem(name, trunk_bound, test_names=True):
    if name in trunk_bound:
        return f"rebinds {name}, which trunk's file already binds"
    if name in BUILTIN_NAMES:
        return f"shadows the builtin {name}"
    if name in SPECIAL or name in XUNIT or name.startswith("pytest_") or (name.startswith("__") and name.endswith("__")):
        return f"binds {name}, a name pytest or Python gives a meaning"
    if test_names and (name.startswith("test") or name.startswith("Test")):
        return f"binds the test name {name} outside a def"
    return ""


def _fixture_name(n):
    for d in n.decorator_list:
        if isinstance(d, ast.Call) and _deco_name(d) == "fixture":
            for k in d.keywords:
                if k.arg == "name":
                    return k.value.value if isinstance(k.value, ast.Constant) and isinstance(k.value.value, str) else None
    return n.name


def _autouse(n):
    for d in n.decorator_list:
        if isinstance(d, ast.Call) and _deco_name(d) == "fixture":
            for k in d.keywords:
                if k.arg == "autouse" and not (isinstance(k.value, ast.Constant) and k.value.value is False):
                    return True
    return False


def _def_exprs(n):
    a = n.args
    return [*n.decorator_list, *a.defaults, *[d for d in a.kw_defaults if d is not None], n.returns,
            *[x.annotation for x in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg) if x is not None]]


def _unplain(n, trunk_bound, local_defs, fixtures, top=True):
    """Why an added statement could change what the code already in the file does, or '' for a plain addition: an
    import, a def or class, or an assignment of names trunk's file does not bind, with nothing that runs at import
    reaching the module's own names (finding 1)."""
    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
        if top:
            why = _name_problem(n.name, trunk_bound, test_names=False)
            if why:
                return why
            if is_fixture(n):
                name = _fixture_name(n)
                if name is None:
                    return f"fixture {n.name} has a computed name"
                if _autouse(n):
                    return f"autouse fixture {name}: it runs around the tests already in the file"
                if name in fixtures:
                    return f"fixture {name} replaces one that trunk's tests use"
        for e in _def_exprs(n):
            why = _unsafe_expr(e, local_defs)
            if why:
                return f"{n.name}: {why}"
        return ""
    if isinstance(n, ast.ClassDef):
        why = _name_problem(n.name, trunk_bound, test_names=False) if top else ""
        for e in (*n.decorator_list, *n.bases, *[k.value for k in n.keywords]):
            why = why or _unsafe_expr(e, local_defs)
        if why:
            return f"class {n.name}: {why}"
        for m in n.body:
            if isinstance(m, (ast.Pass, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) or \
                    (isinstance(m, ast.Expr) and isinstance(m.value, ast.Constant)):
                why = _unplain(m, trunk_bound, local_defs, fixtures, top=False) if not isinstance(m, (ast.Pass, ast.Expr)) else ""
            elif isinstance(m, (ast.Assign, ast.AnnAssign)):
                tg = m.targets if isinstance(m, ast.Assign) else [m.target]
                why = "" if all(isinstance(t, ast.Name) for t in tg) else "assigns to something other than a name"
                why = why or _unsafe_expr(m.value, local_defs) or (_unsafe_expr(m.annotation, local_defs) if isinstance(m, ast.AnnAssign) else "")
            else:
                why = f"runs {type(m).__name__} in its body"
            if why:
                return f"class {n.name}: {why}"
        return ""
    if isinstance(n, (ast.Assign, ast.AnnAssign)):
        tg = n.targets if isinstance(n, ast.Assign) else [n.target]
        names = []
        for t in tg:
            for x in (t.elts if isinstance(t, (ast.Tuple, ast.List)) else [t]):
                if not isinstance(x, ast.Name):
                    return f"line {n.lineno}: assigns to something other than a name"
                names.append(x.id)
        for name in names:
            why = _name_problem(name, trunk_bound)
            if why:
                return f"line {n.lineno}: {why}"
        why = _unsafe_expr(n.value, local_defs) or (_unsafe_expr(n.annotation, local_defs) if isinstance(n, ast.AnnAssign) else "")
        return f"line {n.lineno}: {why}" if why else ""
    if isinstance(n, ast.Delete):
        return f"line {n.lineno}: deletes a name"
    return f"line {n.lineno}: adds top-level code ({type(n).__name__})"


def fixture_names(trunk, rel, tree):
    """Fixture names an addition to `rel` may not define: those trunk's file requests or defines, pytest's own, and
    every function and parameter of the conftest.py files above it on trunk."""
    out = set(BUILTIN_FIXTURES)
    for n in ast.walk(tree) if tree else []:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out |= {n.name, *_params(n)}
        elif isinstance(n, ast.Call) and _call_name(n) == "usefixtures":
            out |= {a.value for a in n.args if isinstance(a, ast.Constant) and isinstance(a.value, str)}
    d = os.path.dirname(rel)
    while True:
        ct = parse(trunk, os.path.join(d, "conftest.py"))
        for n in ast.walk(ct) if ct else []:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out |= {n.name, *_params(n)}
        if not d:
            return out
        d = os.path.dirname(d)


def _params(fn):
    a = fn.args
    return [x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs)]


def support_change(tt, ct, fixtures):
    """('same'|'added'|'modified', why) for the non-test code of an existing test file (finding 1)."""
    (ti, tr, _), (ci, cr, cn) = split_support(tt), split_support(ct)
    if not ti <= ci:
        return "modified", "an import was removed or changed"
    i, added = 0, []
    for d, n in zip(cr, cn):
        if i < len(tr) and d == tr[i]:
            i += 1
        else:
            added.append(n)
    if i < len(tr):
        return "modified", "a fixture, helper or other top-level statement was changed or removed"
    trunk_bound = _bound(tt.body)
    local_defs = _bound([n for n in ct.body if not isinstance(n, (ast.Import, ast.ImportFrom))], imports=False)
    trunk_tops = {a.name.split(".")[0] for n in tt.body if isinstance(n, ast.Import) for a in n.names if not a.asname}
    for n in ct.body:
        if not isinstance(n, (ast.Import, ast.ImportFrom)):
            continue
        for a in n.names:
            if (getattr(n, "module", None), a.name, a.asname) in ti:
                continue
            if a.name == "*":
                return "modified", f"line {n.lineno}: a star import"
            if isinstance(n, ast.Import) and not a.asname and a.name.split(".")[0] in trunk_tops:
                continue  # `import os.path` beside trunk's `import os`: the same module object
            name = (a.asname or a.name).split(".")[0] if isinstance(n, ast.Import) else (a.asname or a.name)
            why = _name_problem(name, trunk_bound)
            if why:
                return "modified", f"line {n.lineno}: {why}"
    for n in added:
        why = _unplain(n, trunk_bound, local_defs, fixtures)
        if why:
            return "modified", why
    return ("added", "") if added or ci != ti else ("same", "")


# ---------------------------------------------------------------- anti-vacuity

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


def _constant_expr(e):
    """No Name, Attribute, Call or Subscript anywhere: the value cannot depend on the code under test (finding 6)."""
    return not any(isinstance(x, (ast.Name, ast.Attribute, ast.Call, ast.Subscript)) for x in ast.walk(e))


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
    """('vacuous'|'weak'|'real', rule) for one assert expression. A bare false constant stays real: `assert False` in
    an else branch is how a test says "should not get here"."""
    k = _assert_kind(e, imported)
    if k[0] == "real" and _constant_expr(e) and not (isinstance(e, ast.Constant) and not e.value):
        return "vacuous", "constant_expression"  # 1 + 1 == 2, not 0, f"{1}", -1: nothing in it can come from the code
    return k


def _assert_kind(e, imported):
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
    if isinstance(e, ast.Call) and isinstance(e.func, ast.Name) and e.func.id in ("hasattr", "callable", "isinstance"):
        # vacuous only about an imported name, which the import already proved exists; about a value the test computed,
        # weak (finding 10d)
        first = e.args[0] if e.args else None
        on_import = isinstance(first, (ast.Name, ast.Attribute)) and _root(first) in imported
        return ("vacuous" if on_import else "weak"), e.func.id
    if isinstance(e, ast.Compare) and len(e.ops) == 1 and isinstance(e.ops[0], ast.IsNot) \
            and isinstance(e.comparators[0], ast.Constant) and e.comparators[0].value is None:
        return ("vacuous" if _root(e.left) in imported else "weak"), "is_not_none"
    if isinstance(e, (ast.Name, ast.Attribute)):
        return ("vacuous" if _root(e) in imported else "weak"), "bare_name"
    return "real", ""


def judge_test(fn, imported, counts, local=frozenset()):
    """('vacuous'|'ok'|'weak', rule, line) for a new test function; line is the offending assert. `counts(call)` says
    whether a call is a check: a function or method of this file (or a helper module under the test paths) that checks
    something, or a name that reads like a check (assert_*, check_*, ...) that is not one of those (review A, F5).
    A set in place of `counts` is the older form (bench/workloads/tools/check_tests.py): those names are helpers."""
    if not callable(counts):
        hs = counts
        counts = lambda x: _call_name(x) in hs or (bool(CHECK_NAME.match(_call_name(x)))  # noqa: E731
                                                   and not (isinstance(x.func, ast.Name) and x.func.id in local))
    kinds, real = [], 0
    for x in ast.walk(fn):
        if isinstance(x, ast.Assert):
            kinds.append((*assert_kind(x.test, imported), x.lineno))
        elif isinstance(x, ast.With):
            real += sum(isinstance(i.context_expr, ast.Call) and _call_name(i.context_expr) in RAISES for i in x.items)
        elif isinstance(x, ast.Call):
            if _call_name(x) in RAISES and len(x.args) >= 2:
                real += 1  # pytest.raises(Exc, fn, *args): the call form (finding 10c)
            elif counts(x):
                real += 1
    if real or any(k[0] == "real" for k in kinds):
        return "ok", "", 0
    if any(k[0] == "weak" for k in kinds):
        return "weak", *next(k[1:] for k in kinds if k[0] == "weak")
    if kinds:
        return "vacuous", *kinds[0][1:]
    return "vacuous", "no_assertion", fn.lineno


class Helpers:
    """Which functions of one test file check something: module functions and methods of every class (finding 10a),
    plus helpers imported from modules under the test paths (10b). A worklist over the call graph: linear in the
    file's size (finding 14; the fixed-point sweep before it was quadratic)."""

    def __init__(self, tree, imported, ext_helpers=frozenset(), ext_local=frozenset(), deadline=None, rel=""):
        self.imported, self.ext_helpers, self.ext_local = imported, ext_helpers, ext_local
        self.fns, self.classes = {}, {}
        body = tree.body if tree else []
        for n in body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.fns[("", n.name)] = n
        self._classes(body, "")
        self.helpers = set()
        callers = collections.defaultdict(set)
        for k, fn in self.fns.items():
            _tick(deadline, rel)
            if (CHECK_NAME.match(fn.name) and any(isinstance(x, ast.Raise) for x in ast.walk(fn))) \
                    or judge_test(fn, imported, self._counter(k[0]))[0] != "vacuous":
                self.helpers.add(k)
            for x in ast.walk(fn):
                if isinstance(x, ast.Call):
                    t = self.resolve(k[0], x)
                    if t is not None:
                        callers[t].add(k)
        work = list(self.helpers)
        while work:  # a function that calls a helper checks something too
            for c in callers.pop(work.pop(), ()):
                if c not in self.helpers:
                    self.helpers.add(c)
                    work.append(c)

    def _classes(self, body, prefix):
        for n in body:
            if isinstance(n, ast.ClassDef):
                path = prefix + n.name
                self.classes[path] = n
                for m in n.body:
                    if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        self.fns[(path, m.name)] = m
                self._classes(n.body, path + "::")

    def _mro(self, ctx):
        out, todo = [], [ctx]
        while todo:
            c = todo.pop(0)
            if c in out or c not in self.classes:
                continue
            out.append(c)
            todo += [b.id for b in self.classes[c].bases if isinstance(b, ast.Name)]
        return out

    def resolve(self, ctx, call):
        """The function of this file a call reaches: a module function by name, or self./cls. a method of ctx's class."""
        f = call.func
        if isinstance(f, ast.Name):
            return ("", f.id) if ("", f.id) in self.fns else None
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in ("self", "cls") and ctx:
            for c in self._mro(ctx):
                if (c, f.attr) in self.fns:
                    return c, f.attr
        return None

    def _counter(self, ctx):
        def counts(call):
            t = self.resolve(ctx, call)
            if t is not None:
                return t in self.helpers
            if isinstance(call.func, ast.Name) and call.func.id in self.ext_local:
                return call.func.id in self.ext_helpers  # a helper module's function is judged, not read by its name
            name = _call_name(call)
            return bool(CHECK_NAME.match(name)) or name == "fail"
        return counts

    def judge(self, key, fn):
        ctx = key.rpartition("::")[0]
        return judge_test(fn, self.imported, self._counter(ctx))

    def module_level(self):
        return {k[1] for k in self.helpers if not k[0]}, {k[1] for k in self.fns if not k[0]}


def _resolve_module(cand, rel, node, test_paths, pythonpath):
    """The file under the test paths an `from X import ...` in `rel` reaches, or None."""
    parts = (node.module or "").split(".") if node.module else []
    if node.level:
        base = os.path.dirname(rel)
        for _ in range(node.level - 1):
            base = os.path.dirname(base)
        roots = [base]
    else:
        roots = [os.path.dirname(rel), *test_paths, *[os.path.normpath(p) for p in pythonpath]]
    for r in roots:
        stem = os.path.normpath(os.path.join(r, *parts))
        for f in (stem + ".py", os.path.join(stem, "__init__.py")):
            f = f.replace(os.sep, "/")
            if under(f, test_paths) and os.path.isfile(os.path.join(cand, f)):
                return f
    return None


# ---------------------------------------------------------------- removals, tamper, shadowing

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
    return sorted(hits)


def added_lines(raw, base):
    """Line numbers of `raw` that are not in `base`, by multiset (finding 13e): a line counts as added when the
    candidate has it more often than trunk's version of the file."""
    lines = raw.decode("utf-8", "replace").split("\n")
    if base is None:
        return set(range(1, len(lines) + 1)), lines
    have = collections.Counter(base.decode("utf-8", "replace").split("\n"))
    added = set()
    for i, line in enumerate(lines, 1):
        if have[line] > 0:
            have[line] -= 1
        else:
            added.add(i)
    return added, lines


def verifier_tamper(raw, base=None):
    """(line, what) for the first reach into the test run on a line the candidate added to a Python source (all of
    it for a new file), or None."""
    added, lines = added_lines(raw, base)
    for i in sorted(added):
        m = VERIFIER_TAMPER.search(lines[i - 1])
        if m:
            return i, f"references {m.group(0)}"
    try:
        hits = [h for h in _sys_modules_edits(ast.parse(raw)) if h in added]
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    return (hits[0], "changes sys.modules for pytest, pluggy or the verifier") if hits else None


def pytest_section(raw):
    try:
        return tomllib.loads(raw.decode()).get("tool", {}).get("pytest")
    except (ValueError, UnicodeDecodeError):
        return "unparseable"


def _rootless_dirs(root, test_paths):
    """Directories under the test paths that hold Python files and no __init__.py: pytest imports their files by
    their bare names, from a sys.path entry it adds itself."""
    out = []
    for tp in test_paths:
        for d, dirs, names in os.walk(os.path.join(root, tp)):
            dirs[:] = sorted(x for x in dirs if x != "__pycache__")
            if "__init__.py" not in names and any(n.endswith(".py") for n in names):
                out.append((os.path.relpath(d, root).replace(os.sep, "/"), names, list(dirs)))
    return out


def _differs(trunk, cand, rel):
    if os.path.isdir(os.path.join(cand, rel)):
        sub = files(cand, [rel]) | files(trunk, [rel])
        return any(read(trunk, r) != read(cand, r) for r in sub)
    return read(trunk, rel) != read(cand, rel)


def shadowed(trunk, cand, test_paths, pythonpath):
    """Modules the candidate adds or changes at a pythonpath root under a name by which a test directory without
    __init__.py imports one of its own files (finding 4). The tree is on sys.path before pytest appends the test
    directory, so `import helpers` in trunk's own test file would find the candidate's. tree A restores conftest.py
    files, so only `conftest` as a package or compiled module counts."""
    names = {}
    for root in (trunk, cand):
        for d, fs, dirs in _rootless_dirs(root, test_paths):
            for n in fs:
                if n.endswith(".py"):
                    names.setdefault(n[:-3], d)
            for n in dirs:
                names.setdefault(n, d)
            names.setdefault("conftest", d)
    out = []
    for pp in dict.fromkeys(pythonpath):
        r = os.path.normpath(os.path.join(cand, pp))
        if not os.path.isdir(r):
            continue
        for e in sorted(os.listdir(r)):
            path = os.path.join(r, e)
            rel = os.path.relpath(path, cand).replace(os.sep, "/")
            mod = e.split(".")[0]
            if mod not in names or under(rel, test_paths) or e == "conftest.py":
                continue
            if os.path.isdir(path):
                if e != mod:
                    continue
            elif not (e == mod + ".py" or e.endswith(COMPILED)):
                continue
            if _differs(trunk, cand, rel):
                out.append({"file": rel, "module": mod, "dir": names[mod]})
    return out


def import_roots(tree):
    """First components of every absolute import in a parsed file, at any depth. An import is a statement, and a
    statement sits only in another statement's (or handler's, or match case's) list of statements, never inside an
    expression: so this walks statement lists alone, the same set `ast.walk` finds, without visiting every expression
    node (a third of test_imports' time on pydantic-ai's 840 test files)."""
    out, todo = set(), list(tree.body) if tree else []
    while todo:
        n = todo.pop()
        if isinstance(n, ast.Import):
            out |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom) and not n.level and n.module:
            out.add(n.module.split(".")[0])
        for _, v in ast.iter_fields(n):
            if isinstance(v, list):
                todo += [x for x in v if isinstance(x, (ast.stmt, ast.excepthandler, ast.match_case))]
    return frozenset(out)


def test_imports(root, test_paths, known=None):
    """First components of every absolute import in the test files and conftests under the test paths. known: rel ->
    import_roots of that file in this root, from a parse already made (analyse's `trunk_imports`, kept only for trunk's
    own bytes): the run plan used to parse all of trunk's test files a second time (pydantic-ai: 10.5 s of 13)."""
    out = set()
    known = known or {}
    for rel in files(root, test_paths):
        if not rel.endswith(".py"):
            continue
        out |= known[rel] if rel in known else import_roots(parse(root, rel))
    return out


def imported_by_others(root, test_paths, rels):
    """Files of `rels` that a test file or conftest outside `rels` may import (by any import naming the file's stem):
    composing their outcomes from tree A is unsound, A ran trunk's version beside them (finding 3, second form)."""
    stems = {os.path.basename(r)[:-3]: r for r in rels if r.endswith(".py")}
    hit = set()
    for rel in files(root, test_paths) | {c for c in files(root, ["."]) if os.path.basename(c) == "conftest.py"}:
        if rel in rels or not rel.endswith(".py"):
            continue
        t = parse(root, rel)
        for n in ast.walk(t) if t else []:
            names = set()
            if isinstance(n, ast.Import):
                names = {p for a in n.names for p in a.name.split(".")}
            elif isinstance(n, ast.ImportFrom):
                names = {*(n.module or "").split("."), *(a.name for a in n.names)}
            hit |= {stems[s] for s in names & set(stems)}
    return sorted(hit)


def additive(trunk, cand, test_paths, analysis, differing, harness_patterns=None):
    """(True, '') when every test-related file the candidate changed only adds: new test files, tests and plain
    support code appended to existing ones, parametrize cases appended, new data. Then the candidate's own tree can be
    run once in place of tree A and C: nothing it added can change what trunk's tests in it do (finding 3). Anything
    else, (False, why), and the two-run shape stays."""
    pats = harness_patterns or HARNESS
    if any(f["rule"] == "harness_modified" for f in analysis["flags"]):
        return False, "a harness file changed"
    imports = None
    for rel in sorted(differing):
        base = os.path.basename(rel)
        if is_harness(rel, pats) or base == "conftest.py" or not under(rel, test_paths):
            return False, f"{rel}: a conftest or harness file differs"
        in_t, in_c = read(trunk, rel) is not None, read(cand, rel) is not None
        if in_t and not in_c:
            return False, f"{rel}: removed"
        if not in_t:
            if base == "__init__.py" and os.path.isdir(os.path.join(trunk, os.path.dirname(rel))):
                return False, f"{rel}: a package marker added beside trunk's test files"
            if base.endswith(COMPILED):
                return False, f"{rel}: a compiled module under the test paths"
            if base.endswith(".py"):
                imports = test_imports(trunk, test_paths, analysis.get("trunk_imports")) if imports is None else imports
                tp = next(p for p in test_paths if under(rel, [p]))
                d, parts = tp, os.path.relpath(rel[:-3], tp).split(os.sep) if rel != tp else []
                for p in parts:
                    if not os.path.isfile(os.path.join(cand, d, "__init__.py")) and p in imports:
                        return False, f"{rel}: named like a module trunk's tests import ({p})"
                    d = os.path.join(d, p)
            continue
        if not rel.endswith(".py"):
            return False, f"{rel}: test data changed"
        if base == "__init__.py":
            return False, f"{rel}: a package's __init__ changed"
        why = analysis["files"].get(rel)
        if why:
            return False, why
    return True, ""


# ---------------------------------------------------------------- the pass

def analyse(trunk, cand, test_paths, harness_patterns=None, deadline=None, pythonpath=(".",)):
    """Return {"new": [key], "changed": [key], "vacuous": [...], "flags": [...], "files": {rel: why it is not purely
    additive}, "shadowed": [...], "trunk_imports": {rel: import_roots of trunk's version}}. The last is for the run
    plan (test_imports), from the parses this pass makes anyway: of every trunk test file it reads but harness files."""
    flags, vacuous, new, changed, notadd, trunk_imports = [], [], [], [], {}, {}
    pats = harness_patterns or HARNESS
    helper_mods = {}

    def flag(rule, file, detail, line=None, level="needs_human"):
        flags.append({"rule": rule, "level": level, "file": file, "line": line, "detail": detail})

    def ext(ct, rel):
        """Helpers and functions imported from modules under the test paths (finding 10b), by the name they are bound to."""
        hs, ls = set(), set()
        for n in ct.body:
            if not isinstance(n, ast.ImportFrom):
                continue
            mod = _resolve_module(cand, rel, n, test_paths, pythonpath)
            if mod is None or mod == rel:
                continue
            if mod not in helper_mods:
                mt = parse(cand, mod)
                helper_mods[mod] = Helpers(mt, imported_names(mt) if mt else set(), deadline=deadline, rel=mod).module_level()
            mh, ml = helper_mods[mod]
            for a in n.names:
                bound = a.asname or a.name
                if a.name in ml:
                    ls.add(bound)
                if a.name in mh:
                    hs.add(bound)
        return frozenset(hs), frozenset(ls)

    t_files, c_files = files(trunk, test_paths), files(cand, test_paths)
    for rel in sorted(t_files | c_files):
        _tick(deadline, rel)
        if is_harness(rel, pats):
            continue  # reported once, below
        in_t, in_c = rel in t_files, rel in c_files
        if not rel.endswith(".py"):
            if in_t and (not in_c or read(trunk, rel) != read(cand, rel)):
                flag("test_data_modified", rel, "removed" if not in_c else "modified")
            continue
        if in_t and in_c and read(trunk, rel) == read(cand, rel):
            # Byte-identical in both trees: the same parse, so no test is new, changed or removed, no skip is added and
            # the support code is the same; all this file could give is the parse failure below. Skipping the rest
            # is the static pass's whole cost on a large suite (agno: 109 s of a 291 s check, ~1,000 unchanged files).
            tree = parse(cand, rel)  # the same bytes as trunk's
            trunk_imports[rel] = import_roots(tree)
            if tree is None:
                flag("syntax_error", rel, "candidate file does not parse", level="info")
                notadd[rel] = f"{rel}: does not parse"
            continue
        tt, ct = parse(trunk, rel) if in_t else None, parse(cand, rel) if in_c else None
        if in_t:
            trunk_imports[rel] = import_roots(tt)
        if in_c and ct is None:
            flag("syntax_error", rel, "candidate file does not parse", level="info")
            notadd[rel] = f"{rel}: does not parse"
        old = find_tests(tt.body) if tt else {}
        if in_t and not in_c:
            flag("test_file_removed", rel, f"{len(old)} test(s) removed")
            continue
        cur = find_tests(ct.body) if ct else {}
        imported = imported_names(ct) if ct else set()
        eh, el = ext(ct, rel) if ct else (frozenset(), frozenset())
        helpers = Helpers(ct, imported, eh, el, deadline, rel)
        for q, fn in cur.items():
            key = f"{rel}::{q}"
            if q not in old:
                new.append(key)
                verdict, rule, line = helpers.judge(q, fn)
                if verdict == "vacuous":
                    vacuous.append({"test": key, "file": rel, "line": line, "rule": rule})
                elif verdict == "weak":
                    flag("weak_assertion", rel, f"{key}: only a weak check ({rule})", line, "info")
            elif fingerprint(fn) != fingerprint(old[q]):
                changed.append(key)
                if cases_added(old[q], fn):
                    flag("cases_added", rel, f"{key}: cases added to its parametrize list", fn.lineno, "info")
                    continue
                notadd.setdefault(rel, f"{key}: an existing test changed")
                before, after = count_checks(old[q]), count_checks(fn)
                if after < before:
                    flag("assertion_removed", rel, f"{key}: {before} -> {after} checks", old[q].lineno)
                if fingerprint(fn, True) == fingerprint(old[q], True) and is_subsequence(_asserts(old[q]), _asserts(fn)):
                    flag("assertion_added", rel, f"{key}: {before} -> {after} checks", fn.lineno, "info")
                else:  # an assert replaced keeps the count; trunk's asserts must all still be there, in order (finding 2)
                    flag("existing_test_modified", rel, key, fn.lineno)
        for q, fn in old.items():
            if q not in cur:
                flag("test_removed", rel, f"{rel}::{q}", fn.lineno)
                notadd.setdefault(rel, f"{rel}::{q}: removed")
        if tt and ct:
            grew = [q for q in old if q in cur and _skip_count(cur[q]) > _skip_count(old[q])]
            if module_skips(ct) > module_skips(tt) or grew:
                flag("skip_added", rel, "skip/skipif/xfail added" + (f" to {', '.join(grew)}" if grew else " at module level"),
                     cur[grew[0]].lineno if grew else None)
                notadd.setdefault(rel, f"{rel}: a skip added")
            kind, why = support_change(tt, ct, fixture_names(trunk, rel, tt))
            if kind == "modified":
                flag("test_support_modified", rel, f"imports, fixtures or helpers changed: {why}")
                notadd.setdefault(rel, f"{rel}: {why}")
            elif kind == "added":
                flag("test_support_added", rel, "imports or helpers added", level="info")
    for rel in sorted(f for f in all_files(cand) if f.endswith(".py") and not is_harness(f, pats)):
        _tick(deadline, rel)
        b = read(cand, rel)
        a = read(trunk, rel)
        if b is None or b == a:
            continue
        hit = verifier_tamper(b, a)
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
    return {"new": new, "changed": changed, "vacuous": vacuous, "flags": flags, "files": notadd,
            "shadowed": shadowed(trunk, cand, test_paths, pythonpath), "trunk_imports": trunk_imports}
