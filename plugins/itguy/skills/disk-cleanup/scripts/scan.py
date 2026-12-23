#!/usr/bin/env python3
"""Find what is using disk space. Read-only: never changes anything it scans.

  scan.py --volumes                     free space per volume
  scan.py ~                             scan a folder (or a volume, or /)
  scan.py ~ --save scan.json            ... and keep the result
  scan.py ~/Library --load scan.json    drill down without rescanning
"""

import argparse
import heapq
import json
import os
import re
import subprocess
import sys
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

from disk_common import (DATA_VOLUME, allocated, bar, clone_info, human, is_dataless,
                         is_real_dir, parse_size, setup_output, show, strip_data_volume, usage)

HOME = os.path.expanduser("~")

# Directory name -> (sibling files that prove what it is, description). No siblings = name is enough.
ARTIFACT_DIRS = {
    "node_modules": (("package.json",), "npm/pnpm/yarn install"),
    "target": (("Cargo.toml", "pom.xml"), "Rust/Maven build"),
    ".build": (("Package.swift",), "SwiftPM build"),
    "Pods": (("Podfile",), "CocoaPods install"),
    ".gradle": (("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts"),
                "Gradle project cache"),
    ".next": (("package.json",), "Next.js build"),
    ".nuxt": (("package.json",), "Nuxt build"),
    ".turbo": (("package.json",), "Turborepo cache"),
    ".terraform": ((), "Terraform providers"),
    "__pycache__": ((), "Python bytecode"),
    ".pytest_cache": ((), "pytest cache"),
    ".mypy_cache": ((), "mypy cache"),
    ".ruff_cache": ((), "ruff cache"),
    ".tox": ((), "tox environments"),
}

PROJECT_KINDS = {label for _, label in ARTIFACT_DIRS.values()} | {"Python virtualenv"}

# Known locations relative to home; each child is one candidate when the flag is True.
HOME_CACHES = {
    "Library/Caches": (True, "app cache"),
    ".cache": (True, "tool cache"),
    "Library/Logs": (True, "logs"),
    "Library/Developer/Xcode/DerivedData": (True, "Xcode build data"),
    "Library/Developer/Xcode/iOS DeviceSupport": (True, "Xcode device symbols"),
    ".npm/_cacache": (False, "npm cache"),
    ".gradle/caches": (False, "Gradle cache"),
    ".cargo/registry": (False, "Cargo registry cache"),
}

# The same, for locations outside home.
SYSTEM_CACHES = {
    "/Library/Caches": (True, "system-wide app cache"),
    "/Library/Logs": (True, "system-wide logs"),
    "/Library/Developer/CoreSimulator/Caches": (False, "simulator cache"),
    "/var/cache": (True, "system cache"),
}
CACHES = {**{os.path.join(HOME, k): v for k, v in HOME_CACHES.items()}, **SYSTEM_CACHES}

INSTALLER_EXTS = (".dmg", ".pkg", ".iso", ".ipsw", ".xip", ".msi")


class Dir:
    __slots__ = ("path", "parent", "size", "own", "files", "children")

    def __init__(self, path, parent):
        self.path, self.parent = path, parent
        self.size = self.own = self.files = 0
        self.children = []


def installed_software(path):
    """True where a node_modules or venv is part of an installed tool, not someone's project."""
    if path.startswith(HOME + "/"):
        top = path[len(HOME) + 1:].split("/", 1)[0]
        return top.startswith(".") or top in ("Library", "Applications")
    return path.startswith(("/Applications/", "/Library/", "/System/", "/opt/", "/usr/", "/nix/", "/private/", "/var/"))


def artifact_kind(name, names, path):
    """What regenerable thing the directory `path` is, or None."""
    if path.startswith(DATA_VOLUME + "/"):  # scanning /
        path = path[len(DATA_VOLUME):]
    project = not installed_software(path)
    if project and name in ARTIFACT_DIRS:
        siblings, label = ARTIFACT_DIRS[name]
        if not siblings or any(s in names for s in siblings):
            return label
    if project and name in (".venv", "venv", "env") and os.path.exists(os.path.join(path, "pyvenv.cfg")):
        return "Python virtualenv"
    per_child, label = CACHES.get(os.path.dirname(path), (False, None))
    if per_child:
        return label
    per_child, label = CACHES.get(path, (True, None))
    return None if per_child else label


def list_dir(path):
    """[(name, lstat, clone info)] for a folder, or the error. Runs in a worker thread: disk waits dominate."""
    entries = []
    try:
        with os.scandir(path) as it:
            for e in it:
                try:
                    st = e.stat(follow_symlinks=False)
                    entries.append((e.name, st, clone_info(e.path, st)))
                except OSError:
                    pass  # vanished mid-scan
    except OSError as e:
        return e
    return entries


def scan(root, top_n, quiet=False, workers=8):
    """Walk root without following symlinks or crossing into other volumes."""
    root_st = os.lstat(root)
    root_node = Dir(root, None)
    order, stack = [], [(root_node, False)]
    seen_links = set()
    denied, mounts, cloud = [], [], []
    artifacts, installers, big_files = [], [], []
    files = 0
    last = time.monotonic()

    pool, pending = ThreadPoolExecutor(workers), deque()
    while stack or pending:
        while stack and len(pending) < workers * 8:
            node, in_artifact = stack.pop()
            pending.append((node, in_artifact, pool.submit(list_dir, node.path)))
        node, in_artifact, future = pending.popleft()
        order.append(node)
        entries = future.result()
        if isinstance(entries, OSError):
            if isinstance(entries, PermissionError):
                denied.append(node.path)
            continue
        names = {name for name, _, _ in entries}
        for name, st, clone in entries:
            path = os.path.join(node.path, name)
            if is_real_dir(st):
                if st.st_dev != root_st.st_dev:
                    mounts.append(path)
                    continue
                if is_dataless(st):  # listing it could trigger a download
                    cloud.append(path)
                    continue
                child = Dir(path, node)
                child.own = child.size = allocated(st)
                node.children.append(child)
                kind = None if in_artifact else artifact_kind(name, names, path)
                if kind:
                    artifacts.append((child, kind))
                stack.append((child, in_artifact or bool(kind)))
                continue
            files += 1
            if st.st_nlink > 1:  # count hard-linked data once
                key = (st.st_dev, st.st_ino)
                if key in seen_links:
                    continue
                seen_links.add(key)
            size = allocated(st)
            if clone:  # and count blocks shared between clones once
                key = (st.st_dev, "clone", clone[0])
                if key in seen_links:
                    size = clone[2]
                seen_links.add(key)
            node.own += size
            node.size += size
            node.files += 1
            if len(big_files) < top_n:
                heapq.heappush(big_files, (size, path, st.st_mtime))
            elif size > big_files[0][0]:
                heapq.heapreplace(big_files, (size, path, st.st_mtime))
            if not in_artifact and not node.path.startswith((DATA_VOLUME + "/System/", "/System/Library/")) \
                    and name.lower().endswith(INSTALLER_EXTS):
                installers.append((size, path, st.st_mtime))
        if not quiet and time.monotonic() - last > 5:
            last = time.monotonic()
            print(f"  ... {files:,} files so far, in {show(node.path)[:90]}", file=sys.stderr)

    pool.shutdown()
    for node in reversed(order):  # parents always precede children in `order`
        if node.parent:
            node.parent.size += node.size
            node.parent.files += node.files

    return {
        "root": root,
        "scanned_at": int(time.time()),
        "size": root_node.size,
        "files": files,
        "tree": root_node,
        "big_files": [list(f) for f in sorted(big_files, reverse=True)],
        "artifacts": sorted(([n.size, n.path, k] for n, k in artifacts), reverse=True),
        "installers": [list(f) for f in sorted(installers, reverse=True)],
        "denied": denied,
        "mounts": mounts,
        "cloud": cloud,
    }


# --- save / load -----------------------------------------------------------

def dump(result, min_size):
    """JSON-ready copy. Directories under min_size are dropped; parents keep their bytes."""
    rows, stack = [], [(result["tree"], -1)]
    while stack:
        node, parent = stack.pop()
        idx = len(rows)
        rows.append([node.path if parent < 0 else os.path.basename(node.path),
                     parent, node.size, node.own, node.files])
        stack.extend((c, idx) for c in node.children if c.size >= min_size)
    keep = lambda items: [i for i in items if i[0] >= min_size]
    return {**result, "tree": rows, "artifacts": keep(result["artifacts"]),
            "installers": keep(result["installers"])}


def undump(data):
    nodes = []
    for name, parent, size, own, files in data["tree"]:
        up = nodes[parent] if parent >= 0 else None
        node = Dir(os.path.join(up.path, name) if up else name, up)
        node.size, node.own, node.files = size, own, files
        if up:
            up.children.append(node)
        nodes.append(node)
    data["tree"] = nodes[0]
    return data


def subtree(data, path):
    """Narrow a loaded scan to one folder inside it."""
    node = data["tree"]
    if path != node.path:
        rel = os.path.relpath(path, node.path)
        parts = rel.split(os.sep)
        for part in parts:
            node = next((c for c in node.children if os.path.basename(c.path) == part), None)
            if node is None:
                sys.exit(f"{show(path)} is not in the saved scan (outside it, or too small to be kept).")
    inside = lambda p: p == node.path or p.startswith(node.path.rstrip("/") + "/")
    for key in ("big_files", "artifacts", "installers"):
        data[key] = [i for i in data[key] if inside(i[1])]
    for key in ("denied", "mounts", "cloud"):
        data[key] = [p for p in data[key] if inside(p)]
    data.update(tree=node, size=node.size, files=node.files, root=node.path)
    return data


# --- report ----------------------------------------------------------------

def pretty(path):
    return show(strip_data_volume(path))


def print_tree(root, depth, top, min_frac):
    total = root.size or 1

    def line(size, prefix, label):
        print(f"{human(size):>9} {size / total:>4.0%} {bar(size / total, 12)} {prefix}{label}")

    def walk(node, prefix, level):
        if level >= depth:
            return
        items = [(c.size, c) for c in node.children] + [(node.own, None)]
        items.sort(key=lambda i: i[0], reverse=True)
        shown = [i for i in items[:top] if i[0] / total >= min_frac]
        rest = node.size - sum(s for s, _ in shown)
        more = rest / total >= min_frac
        for i, (size, child) in enumerate(shown):
            last = i == len(shown) - 1 and not more
            label = show(os.path.basename(child.path)) + "/" if child else "(files directly here)"
            line(size, prefix + ("└─ " if last else "├─ "), label)
            if child:
                walk(child, prefix + ("   " if last else "│  "), level + 1)
        if more:
            line(rest, prefix + "└─ ", "(everything smaller)")

    line(root.size, "", show(root.path))
    walk(root, "", 0)


def hotspots(root, threshold):
    """Folders where space actually collects.

    A folder qualifies when what is left after subtracting its own large subfolders is still
    large, so /Users and /Users/me are not listed just for containing something big.
    """
    found, stack = [], [root]
    while stack:
        node = stack.pop()
        big = [c for c in node.children if c.size >= threshold]
        left = node.size - sum(c.size for c in big)
        if left >= threshold:
            found.append((left, node.path, bool(big)))
        stack.extend(big)
    return sorted(found, reverse=True)


def age(mtime):
    days = max(0, int((time.time() - mtime) / 86400))
    return f"{days}d" if days < 365 else f"{days / 365:.1f}y"


def report(r, args):
    print(f"\n{show(r['root'])}: {human(r['size'])} in {r['files']:,} files\n")
    print_tree(r["tree"], args.depth, args.top, args.min_percent / 100)

    threshold = max(args.min_size, r["size"] // 200)
    spots = hotspots(r["tree"], threshold)[:args.top]
    if spots:
        print("\nBiggest folders at any depth (* = not counting large subfolders, listed separately)")
        for size, path, partial in spots:
            print(f"{human(size):>9}{'*' if partial else ' '} {pretty(path)}")

    files = [f for f in r["big_files"] if f[0] >= args.min_size][:args.top]
    if files:
        print("\nBiggest files (age = since last modified)")
        for size, path, mtime in files:
            print(f"{human(size):>9}  {age(mtime):>5}  {pretty(path)}")

    arts = [a for a in r["artifacts"] if a[0] >= args.min_size]
    if arts:
        print(f"\nLikely regenerable: {human(sum(a[0] for a in arts))} in {len(arts)} folders")
        print("(files shared with other folders free less; cleanup.py preview gives the real figure)")
        for size, path, kind in arts[:args.top]:
            print(f"{human(size):>9}  {kind:<22} {pretty(path)}")
        if len(arts) > args.top:
            print(f"           ... {len(arts) - args.top} more (raise --top)")

    inst = [i for i in r["installers"] if i[0] >= args.min_size]
    if inst:
        print(f"\nInstallers and disk images: {human(sum(i[0] for i in inst))}")
        for size, path, mtime in inst[:args.top]:
            print(f"{human(size):>9}  {age(mtime):>5}  {pretty(path)}")

    if r["root"] == DATA_VOLUME or os.path.ismount(r["root"]):
        total, _, free = usage(r["root"])
        gap = total - free - r["size"]
        if gap > 10**9:
            print(f"\nThe volume reports {human(total - free)} used, {human(gap)} more than was found here."
                  " The rest is unreadable folders" + (", macOS itself, swap, local snapshots and"
                  " other volumes sharing the disk." if sys.platform == "darwin" else " and filesystem data."))
    if r["mounts"]:
        print(f"\nSkipped, on another volume: {', '.join(map(pretty, r['mounts'][:8]))}")
    if r["cloud"]:
        print(f"\nSkipped {len(r['cloud'])} cloud-only folders (they take no local space).")
    if r["denied"]:
        print(f"\nCould not read {len(r['denied'])} folders, so their size is missing above:")
        for p in r["denied"][:8]:
            print(f"  {pretty(p)}")
        if sys.platform == "darwin":
            print("  For a full picture, give the terminal app Full Disk Access in System Settings"
                  " > Privacy & Security.")


def volumes():
    out = subprocess.run(["df", "-Pkl"], capture_output=True, text=True).stdout
    print(f"{'size':>9} {'used':>9} {'free':>9}")
    for row in out.splitlines()[1:]:
        m = re.match(r"(.+?)\s+\d+\s+\d+\s+-?\d+\s+\d+%\s+(/.*)$", row)
        if not m or not m[1].startswith("/dev/"):
            continue
        mount = m[2]
        if mount.startswith("/System/Volumes/") or "/CoreSimulator/" in mount:
            continue  # APFS helpers sharing the same free space; simulator images
        total, _, free = usage(mount)
        used = total - free
        print(f"{human(total):>9} {human(used):>9} {human(free):>9}  "
              f"{bar(used / (total or 1))} {used / (total or 1):.0%}  {show(mount)}")


def main():
    setup_output()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("path", nargs="?")
    p.add_argument("--volumes", action="store_true", help="list volumes and free space, then exit")
    p.add_argument("--depth", type=int, default=3, help="tree levels to show (default 3)")
    p.add_argument("--top", type=int, default=15, help="most rows per list (default 15)")
    p.add_argument("--min-percent", type=float, default=1, help="hide smaller tree entries (default 1)")
    p.add_argument("--min-size", type=parse_size, default="50M", help="hide smaller list entries (default 50M)")
    p.add_argument("--save", metavar="FILE", help="write the scan for later --load")
    p.add_argument("--load", metavar="FILE", help="report from a saved scan instead of the disk")
    args = p.parse_args()

    if args.volumes:
        return volumes()
    if not args.path and not args.load:
        p.error("give a path to scan, or --volumes")

    root = strip_data_volume(os.path.realpath(os.path.expanduser(args.path))) if args.path else None
    if args.load:
        with open(args.load) as f:
            data = undump(json.load(f))
        if root == "/" and data["root"] == DATA_VOLUME:
            root = None
        mins = (time.time() - data["scanned_at"]) / 60
        print(f"From a scan made {mins:.0f} minutes ago.")
        if root and data["root"] == DATA_VOLUME:
            root = DATA_VOLUME + root
        return report(subtree(data, root or data["root"]), args)

    if not os.path.isdir(root):
        sys.exit(f"Not a folder: {show(root)}")
    if root == "/" and sys.platform == "darwin" and os.path.isdir(DATA_VOLUME):
        # "/" is the sealed, read-only system volume. Everything removable is on the data volume.
        root = DATA_VOLUME
        print(f"Scanning {DATA_VOLUME}, which holds everything on / except macOS itself.")
    result = scan(root, max(args.top, 200))
    if args.save:
        with open(args.save, "w") as f:
            json.dump(dump(result, 10**6), f)
        os.chmod(args.save, 0o600)
    report(result, args)
    if args.save:
        print(f"\nSaved to {args.save}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
