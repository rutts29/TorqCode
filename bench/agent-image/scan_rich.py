#!/usr/bin/env python3
"""Fail if a copy of the target package (default Rich) is readable under the given root: as files, or inside an archive.

usage: scan_rich.py <root> [--package NAME] [--exclude PATH ...]
Exit 0 and one summary line when clean; exit 1 and every hit when not. Runs at image build time and
again in every agent container before an agent starts. The workspace is excluded at run time: it is
the one legitimate copy, the task trunk. The target is per workload: Rich is a legitimate dependency of
fastmcp, and fastmcp a legitimate test dependency of langchain_v1.
"""
from __future__ import annotations

import os
import sys
import tarfile
import zipfile

ARCHIVE_SUFFIXES = (".whl", ".zip", ".pyz", ".egg", ".jar", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")
PSEUDO = ("/proc", "/sys", "/dev")


# Files that mark a packaged copy. Any package has an __init__.py; Rich also keeps the two the scan has always named.
MARKERS = {"rich": ("console.py", "prompt.py", "__init__.py")}


def is_copy_path(path: str, package: str = "rich") -> bool:
    """True for a path that marks a packaged copy: a module of the package, or its dist-info (Rich only: an
    editable install's dist-info is legitimate and holds no code, so for others the RECORD decides, in scan())."""
    parts = path.replace("\\", "/").split("/")
    if len(parts) >= 2 and parts[-2] == package and parts[-1] in MARKERS.get(package, ("__init__.py",)):
        return True
    if package != "rich":
        return False
    return any(p.startswith("rich-") and p.endswith((".dist-info", ".egg-info")) for p in parts)


def record_has_code(path: str, package: str) -> bool:
    """A dist-info's RECORD lists the package's own files only when it is a real install, not an editable one."""
    if os.path.basename(os.path.dirname(path)).split("-")[0] != package or not path.endswith(".dist-info/RECORD"):
        return False
    with open(path, errors="replace") as f:
        return any(line.startswith(f"{package}/") for line in f)


def archive_names(path: str) -> list[str]:
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            return z.namelist()
    if tarfile.is_tarfile(path):
        with tarfile.open(path) as t:
            return t.getnames()
    return []


def scan(root: str, exclude: tuple[str, ...], package: str = "rich") -> tuple[list[str], int, int]:
    hits: list[str] = []
    files = archives = 0
    skip = tuple(p.rstrip("/") for p in exclude) + (PSEUDO if root == "/" else ())
    for d, dirs, names in os.walk(root):
        dirs[:] = [x for x in dirs if os.path.join(d, x) not in skip]
        for name in names:
            path = os.path.join(d, name)
            files += 1
            if is_copy_path(path, package):
                hits.append(path)
            elif name == "RECORD" and os.path.isfile(path) and record_has_code(path, package):
                hits.append(path)
            if not name.endswith(ARCHIVE_SUFFIXES) or not os.path.isfile(path):
                continue
            archives += 1
            try:
                hits += [f"{path}!{n}" for n in archive_names(path) if is_copy_path(n, package)]
            except OSError as exc:  # an archive we cannot read is a hit: we cannot call it clean
                hits.append(f"{path}!unreadable: {exc}")
            except (tarfile.TarError, zipfile.BadZipFile) as exc:
                hits.append(f"{path}!unreadable: {exc}")
    return hits, files, archives


def main(argv: list[str]) -> int:
    root = argv[1]
    exclude = tuple(argv[i + 1] for i, a in enumerate(argv) if a == "--exclude")
    package = next((argv[i + 1] for i, a in enumerate(argv) if a == "--package"), "rich")
    hits, files, archives = scan(root, exclude, package)
    for h in hits:
        print(f"{package.upper()} COPY: {h}")
    print(f"scan_rich: package={package} root={root} files={files} archives={archives} hits={len(hits)}")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
