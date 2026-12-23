"""Duplicate files and old installers, for suggest.py. Read-only."""

import hashlib
import os
import re
import stat
from concurrent.futures import ThreadPoolExecutor

from disk_common import allocated, clone_info, human, is_dataless, is_real_dir, show
from scan import ARTIFACT_DIRS, HOME, INSTALLER_EXTS, age

# Folders that are one item to the user. Duplicates inside them are there on purpose.
PACKAGE_EXTS = (".app", ".bundle", ".framework", ".photoslibrary", ".musiclibrary", ".tvlibrary", ".fcpbundle",
                ".logicx", ".band", ".key", ".pages", ".numbers", ".rtfd", ".xcodeproj", ".xcarchive", ".pkg",
                ".sparsebundle", ".scriv", ".ulysses")
COPY_NAME = re.compile(r"( \(\d+\)| copy( \d+)?| \d)$", re.I)


def files_in(roots):
    """(path, lstat) of plain local files, leaving out packages, build output and git repositories."""
    seen, stack = set(), list(roots)
    while stack:
        folder = stack.pop()
        if folder in seen:
            continue
        seen.add(folder)
        try:
            with os.scandir(folder) as it:
                entries = list(it)
        except OSError:
            continue
        if folder not in roots and any(e.name == ".git" for e in entries):
            continue
        for e in entries:
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if is_dataless(st):  # reading it would download it
                continue
            if is_real_dir(st):
                if not e.name.lower().endswith(PACKAGE_EXTS) and e.name not in ARTIFACT_DIRS \
                        and not e.name.startswith("."):
                    stack.append(e.path)
            elif stat.S_ISREG(st.st_mode) and not e.name.startswith("."):
                yield e.path, st


def digest(path, limit=None):
    """SHA-256 of the file, or of its first `limit` bytes. None if unreadable."""
    h, left = hashlib.sha256(), limit
    try:
        with open(path, "rb") as f:
            while left is None or left > 0:
                block = f.read(1 << 20 if left is None else min(left, 1 << 20))
                if not block:
                    break
                h.update(block)
                left = None if left is None else left - len(block)
    except OSError:
        return None
    return h.hexdigest()


def keep_order(item):
    """Best copy to keep first: no "copy" or "(1)" in the name, then the oldest."""
    path, st = item
    stem = os.path.splitext(os.path.basename(path))[0]
    return bool(COPY_NAME.search(stem)), st.st_mtime, len(path), path


def find_duplicates(files, min_size):
    """Groups of files with identical contents that take up space separately, best copy first."""
    def split(groups, key):
        flat = [f for g in groups for f in g]
        with ThreadPoolExecutor(4) as pool:
            keys = list(pool.map(key, flat))
        out = {}
        for f, k in zip(flat, keys):
            if k is not None:
                out.setdefault((f[1].st_size, k), []).append(f)
        return [g for g in out.values() if len(g) > 1]

    unique = {}
    for path, st in files:
        if st.st_size < min_size:
            continue
        clone = clone_info(path, st)
        # Hard links and clones already share their space, so removing one frees nothing
        unique.setdefault((st.st_dev, "clone", clone[0]) if clone else (st.st_dev, st.st_ino), (path, st))
    by_size = {}
    for f in unique.values():
        by_size.setdefault(f[1].st_size, []).append(f)
    groups = [g for g in by_size.values() if len(g) > 1]
    groups = split(groups, lambda f: digest(f[0], 1 << 16))
    groups = split(groups, lambda f: digest(f[0]))
    return [sorted(g, key=keep_order) for g in groups]


def installed_names():
    names = {}
    for base in ("/Applications", os.path.join(HOME, "Applications")):
        try:
            for name in os.listdir(base):
                if name.endswith(".app"):
                    names[re.sub(r"[^a-z0-9]", "", name[:-4].lower())] = name
        except OSError:
            pass
    return names


def installed_app(filename, names):
    """The installed app an installer seems to be for, going by its name."""
    words = re.split(r"[^a-z0-9]+", os.path.splitext(filename)[0].lower())
    for n in range(len(words), 0, -1):
        guess = "".join(words[:n])
        if len(guess) >= 4 and guess in names:
            return names[guess]
    return None


def report(roots, min_size, top):
    files = list(files_in(roots))
    print(f"Looked at {len(files):,} files in {', '.join(map(show, roots))}\n")

    groups = find_duplicates(files, min_size)
    extra = lambda g: sum(allocated(st) for _, st in g[1:])
    groups.sort(key=extra, reverse=True)
    print(f"Duplicate files: {human(sum(map(extra, groups)))} in {len(groups)} groups"
          " (contents compared in full)\n")
    for g in groups[:top]:
        for i, (path, st) in enumerate(g):
            label = "keep?" if i == 0 else "extra"
            print(f"{human(allocated(st)):>9}  {label}  {age(st.st_mtime):>5}  {show(path)}")
        print()
    if len(groups) > top:
        print(f"... {len(groups) - top} more groups (raise --top)\n")

    names = installed_names()
    found = sorted(((allocated(st), p, st.st_mtime) for p, st in files
                    if p.lower().endswith(INSTALLER_EXTS)), reverse=True)
    print(f"Installers and disk images: {human(sum(f[0] for f in found))} in {len(found)} files\n")
    for size, path, mtime in found[:top]:
        app = installed_app(os.path.basename(path), names)
        print(f"{human(size):>9}  {age(mtime):>5}  {show(path)}" + (f"  ({show(app)} is installed)" if app else ""))
    if len(found) > top:
        print(f"... {len(found) - top} more (raise --top)")
