"""Build /deps and the checker's spec overlay for a project with its own test setup: `build_deps.py TREE OUT OVERLAY`.

/deps is the site-packages of the repo's venv, bytecode included, so a read-only mount does not compile on every
start. Beside it go two files the checker reads: the project's pytest configuration taken from TRUNK, never from a
candidate, and .fleet-spec.json with what the project's verifier command says.

Plugins are listed explicitly and autoload stays off, as everywhere in the checker: an entry point in a candidate's
tree must not be able to load anything. The list is what the venv's locked packages declare.
"""
import configparser
import glob
import json
import os
import re
import shutil
import stat
import subprocess
import sys

CONFIG_NAME = ".fleet-pytest.toml"
SPEC_NAME = ".fleet-spec.json"
VENV = ".fleet-venv"
IMAGE_PYTHON = "3.13"  # verifier/repo/Dockerfile's base image, and the venv the gate synced


def pytest_plugins(site):
    """The module of every pytest11 entry point, as pytest's autoload would have found them."""
    plugins = []
    for path in sorted(glob.glob(os.path.join(site, "*.dist-info", "entry_points.txt"))):
        cp = configparser.ConfigParser(interpolation=None, delimiters=("=",))
        cp.optionxform = str
        cp.read(path)
        if cp.has_section("pytest11"):
            # Entry-point names, not module paths: `-p xdist` registers the plugin under the
            # name other plugins look it up by (pytest-retry asks has_plugin("xdist") before it
            # sets up its xdist workers); `-p xdist.plugin` registers it as "xdist.plugin" and
            # that lookup fails, so every worker dies on start and the suite reports no tests.
            plugins += [key for key, _ in cp.items("pytest11")]
    return plugins


def editable_roots(site):
    """Where the venv's editable installs point, relative to /workspace, where the gate synced them."""
    roots = []
    for path in sorted(glob.glob(os.path.join(site, "*.pth"))):
        with open(path, errors="replace") as f:
            roots += [line.strip() for line in f if line.startswith("/workspace/")]
    for path in sorted(glob.glob(os.path.join(site, "__editable___*_finder.py"))):
        with open(path, errors="replace") as f:
            roots += [os.path.dirname(m) for m in re.findall(r"'(/workspace/[^']+)'", f.read())]
    rel = [os.path.relpath(r, "/workspace") for r in roots]
    return sorted({r for r in rel if r != "."}) + ["."]


def venv_shell(out, venv):
    """A venv whose site-packages is /deps itself. Tests start servers with sys.executable, and some clients scrub the
    child's environment, so what the gate's venv gives them has to come from the interpreter, not from a variable.
    Its bin/ holds the venv's own scripts and binaries, as the gate's PATH does (`uv run`): a project's code finds a
    tool there by PATH (pydantic-monty's `monty` worker binary) or starts a console script whose #! line names the
    gate's /opt/venv, which the image links to this shell (verifier/repo/Dockerfile)."""
    root = os.path.join(out, VENV)
    lib = os.path.join(root, "lib", "python" + IMAGE_PYTHON)
    os.makedirs(os.path.join(root, "bin"))
    os.makedirs(lib)
    src = os.path.join(venv, "bin")
    for name in sorted(os.listdir(src)):
        path = os.path.join(src, name)
        if name.startswith(("python", "activate", "deactivate")) or os.path.islink(path) or not os.path.isfile(path):
            continue  # the interpreter is linked below; activation scripts are for shells
        shutil.copy2(path, os.path.join(root, "bin", name))
    for name in ("python", "python3", f"python{IMAGE_PYTHON}"):
        os.symlink(f"/usr/local/bin/python{IMAGE_PYTHON}", os.path.join(root, "bin", name))
    os.symlink("/deps", os.path.join(lib, "site-packages"))
    with open(os.path.join(root, "pyvenv.cfg"), "w") as f:
        f.write(f"home = /usr/local/bin\ninclude-system-site-packages = false\nversion = {IMAGE_PYTHON}\n")


def tree_file(tree, rel):
    """The path of a regular file of TREE, refusing anything a link could point elsewhere. TREE is an export of a
    commit an agent wrote (behind the head, one no gate has passed yet), and this runs on the host: a symlink as the
    file or as any directory on its way would copy a host file into /deps (review adversarial-0.1.0 L2)."""
    path = os.path.join(tree, rel)
    parts = os.path.normpath(rel).split(os.sep)
    if os.path.isabs(rel) or ".." in parts:
        sys.exit(f"build_deps: {rel} is not a path inside the tree")
    for i in range(1, len(parts) + 1):
        st = os.lstat(os.path.join(tree, *parts[:i]))
        if stat.S_ISLNK(st.st_mode):
            sys.exit(f"build_deps: {os.path.join(*parts[:i])} is a symbolic link; refusing to read it from the tree")
    if not stat.S_ISREG(os.lstat(path).st_mode):
        sys.exit(f"build_deps: {rel} is not a regular file")
    return path


def main(tree, out, overlay_path):
    with open(overlay_path) as f:
        overlay = json.load(f)
    sites = glob.glob(os.path.join(overlay["venv"], "lib", "python*", "site-packages"))
    if len(sites) != 1:
        sys.exit(f"build_deps: want one site-packages under {overlay['venv']}, found {sites}")
    site = sites[0]
    print(f"fleet-deps: {overlay['slug']}: copying {site}", file=sys.stderr)
    subprocess.run(["cp", "-a", f"{site}/.", out], check=True)
    venv_shell(out, overlay["venv"])
    workdir = overlay.get("workdir", ".")
    shutil.copyfile(tree_file(tree, os.path.join(workdir, "pyproject.toml")), os.path.join(out, CONFIG_NAME))
    spec = {
        "workdir": workdir, "git_trees": True,
        "env": {**overlay["env"], "FLEET_CHILD_PYTHON": f"/deps/{VENV}/bin/python", "PATH": f"/deps/{VENV}/bin:/usr/local/bin:/usr/bin:/bin"},
        "pytest_config": f"/deps/{CONFIG_NAME}", "pytest_plugins": pytest_plugins(site), "pythonpath": editable_roots(site),
        # The project's own import mode, after the checker's --import-mode=append: its tests rely on it.
        "pytest_args": ["--import-mode=prepend", *overlay["pytest_args"]],
    }
    with open(os.path.join(out, SPEC_NAME), "w") as f:
        json.dump(spec, f, indent=1)
    print(f"fleet-deps: {len(spec['pytest_plugins'])} plugins, pythonpath {spec['pythonpath']}", file=sys.stderr)


if __name__ == "__main__":
    main(*sys.argv[1:4])
