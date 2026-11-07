"""Start pytest in a clean interpreter: `python -s -P launch.py TREE RESULT_FD PYPATH_JSON PYTEST_ARGS...`.

sys.path is built here, after `site` ran: image site-packages first (its pytest always wins),
then /deps, then /fleet, then the tree. So no sitecustomize.py or .pth from /deps or the tree
is ever processed, and nothing in the tree can shadow the stdlib or pytest.
"""
import json
import os
import sys

sys.dont_write_bytecode = True
tree, fd, pypath = sys.argv[1], int(sys.argv[2]), json.loads(sys.argv[3])
os.set_inheritable(fd, False)  # subprocesses spawned by tests do not inherit the result pipe
os.environ["FLEET_RESULT_FD"] = str(fd)
here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
children = []
for p in (os.environ.get("FLEET_DEPS", "/deps"), here, *[os.path.join(tree, r) for r in pypath]):
    if os.path.isdir(p):
        sys.path.append(p)
        if p != here:
            children.append(p)
# A project whose tests start Python subprocesses (verifier/README.md): children need the dependencies and the
# tree too. Set here and not on our own command line, so this process's order above stands. Tests start children
# with sys.executable, and some scrub the environment first, so the interpreter itself has to find /deps: a venv.
child_python = os.environ.pop("FLEET_CHILD_PYTHON", "")
if child_python:
    os.environ["PYTHONPATH"] = os.pathsep.join(children)
    sys.executable = child_python
import pytest  # noqa: E402

sys.exit(pytest.main(sys.argv[4:]))
