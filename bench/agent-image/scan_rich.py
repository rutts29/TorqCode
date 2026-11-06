#!/usr/bin/env python3
"""Fail if a copy of Rich is readable under the given root: as files, or inside an archive.

usage: scan_rich.py <root> [--exclude PATH ...]
Exit 0 and one summary line when clean; exit 1 and every hit when not. Runs at image build time and
again in every agent container before an agent starts. The workspace is excluded at run time: it is
the one legitimate copy, the task trunk, which has the solutions reverted.
"""
from __future__ import annotations

import os
import sys
import tarfile
import zipfile

ARCHIVE_SUFFIXES = (".whl", ".zip", ".pyz", ".egg", ".jar", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")
PSEUDO = ("/proc", "/sys", "/dev")


def is_rich_path(path: str) -> bool:
    """True for a path that marks a packaged Rich: a rich/ package module or its dist-info."""
    parts = path.replace("\\", "/").split("/")
    if len(parts) >= 2 and parts[-2] == "rich" and parts[-1] in ("console.py", "prompt.py", "__init__.py"):
        return True
    return any(p.startswith("rich-") and p.endswith((".dist-info", ".egg-info")) for p in parts)


def archive_names(path: str) -> list[str]:
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            return z.namelist()
    if tarfile.is_tarfile(path):
        with tarfile.open(path) as t:
            return t.getnames()
    return []


def scan(root: str, exclude: tuple[str, ...]) -> tuple[list[str], int, int]:
    hits: list[str] = []
    files = archives = 0
    skip = tuple(p.rstrip("/") for p in exclude) + (PSEUDO if root == "/" else ())
    for d, dirs, names in os.walk(root):
        dirs[:] = [x for x in dirs if os.path.join(d, x) not in skip]
        for name in names:
            path = os.path.join(d, name)
            files += 1
            if is_rich_path(path):
                hits.append(path)
            if not name.endswith(ARCHIVE_SUFFIXES) or not os.path.isfile(path):
                continue
            archives += 1
            try:
                hits += [f"{path}!{n}" for n in archive_names(path) if is_rich_path(n)]
            except OSError as exc:  # an archive we cannot read is a hit: we cannot call it clean
                hits.append(f"{path}!unreadable: {exc}")
            except (tarfile.TarError, zipfile.BadZipFile) as exc:
                hits.append(f"{path}!unreadable: {exc}")
    return hits, files, archives


def main(argv: list[str]) -> int:
    root = argv[1]
    exclude = tuple(argv[i + 1] for i, a in enumerate(argv) if a == "--exclude")
    hits, files, archives = scan(root, exclude)
    for h in hits:
        print(f"RICH COPY: {h}")
    print(f"scan_rich: root={root} files={files} archives={archives} hits={len(hits)}")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
