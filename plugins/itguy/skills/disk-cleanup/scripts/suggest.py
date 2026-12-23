#!/usr/bin/env python3
"""Suggest things that look unused. Read-only: it only prints suggestions.

  suggest.py builds --load scan.json    build output in projects nobody has touched lately
  suggest.py builds ~/Development       ... scanning a folder first
  suggest.py apps [--load scan.json]    macOS apps with no sign of recent use
  suggest.py uninstall "Some App"       everything an installed app keeps outside its bundle
  suggest.py leftovers                  Library data whose app seems to be gone
  suggest.py duplicates [FOLDER ...]    identical files and old installers (default: Downloads, Desktop)
"""

import argparse
import json
import os
import plistlib
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import duplicates
import leftovers
from disk_common import human, parse_size, setup_output, show, strip_data_volume
from scan import HOME, PROJECT_KINDS, age, scan, undump

NOW = time.time()
DAY = 86400


# --- builds ----------------------------------------------------------------

def project_root(artifact):
    """The enclosing git checkout, or else the folder holding the build output."""
    parent = folder = os.path.dirname(artifact)
    while folder not in (HOME, os.path.dirname(folder)):
        if os.path.lexists(os.path.join(folder, ".git")):
            return folder
        folder = os.path.dirname(folder)
    return parent


def mtime(path):
    """Modification time, or 0 when missing or in the future (bogus)."""
    try:
        t = os.lstat(path).st_mtime
    except OSError:
        return 0
    return t if t <= NOW + DAY else 0


def last_git_activity(root):
    """When a commit, checkout, pull or similar last moved HEAD."""
    git = os.path.join(root, ".git")
    if os.path.isfile(git):  # a worktree or submodule points elsewhere
        try:
            with open(git) as f:
                git = os.path.join(root, f.read().split("gitdir:", 1)[1].strip())
        except (OSError, IndexError, UnicodeDecodeError):
            return 0
    return mtime(os.path.join(git, "logs", "HEAD"))


def last_activity(root, artifacts, cutoff):
    """(time, evidence) of the latest sign of work. Stops early once newer than cutoff."""
    best = (last_git_activity(root), "git")
    for a in artifacts:  # a recent build means someone is using it
        newest = mtime(a)
        try:
            with os.scandir(a) as it:
                newest = max([newest] + [mtime(e.path) for e in it])
        except OSError:
            pass
        best = max(best, (newest, "build"))
    skip, stack = set(artifacts), [root]
    while stack and best[0] < cutoff:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        if e.name != ".git" and e.path not in skip:
                            stack.append(e.path)
                    elif e.name != ".DS_Store":
                        best = max(best, (mtime(e.path), "file edit"))
        except OSError:
            continue
    return best


def tracked(root, path):
    """True when git holds files in this folder, so it is not just build output."""
    if not os.path.lexists(os.path.join(root, ".git")):
        return False
    r = subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", root, "ls-files", "-z", "--", path],
                       capture_output=True)
    return r.returncode != 0 or bool(r.stdout)


def builds(result, args):
    projects = {}
    for size, path, kind in result["artifacts"]:
        path = strip_data_volume(path)
        if kind in PROJECT_KINDS and os.path.isdir(path):
            projects.setdefault(project_root(path), []).append((size, path, kind))
    cutoff = NOW - args.idle * DAY
    with ThreadPoolExecutor(8) as pool:
        seen = list(pool.map(lambda kv: last_activity(kv[0], [a[1] for a in kv[1]], cutoff),
                             projects.items()))
    idle, active = [], 0
    for (root, arts), (when, why) in zip(projects.items(), seen):
        size = sum(a[0] for a in arts)
        if when >= cutoff:
            active += size
        elif size >= args.min_size:
            idle.append((size, root, when, why, arts))
    idle.sort(reverse=True)

    print(f"Build output in projects with no activity for {args.idle}+ days: "
          f"{human(sum(i[0] for i in idle))} in {len(idle)} projects")
    print("(activity = commits, checkouts, edited files or builds)\n")
    for size, root, when, why, arts in idle[:args.top]:
        print(f"{human(size):>9}  idle {age(when) if when else 'unknown':>7} (last: {why})  {show(root)}")
        for asize, path, kind in arts:
            if asize >= 10**6:
                flag = "  ! HAS FILES TRACKED IN GIT, keep" if tracked(root, path) else ""
                print(f"{'':>11}{human(asize):>9}  {kind}: {show(path)}{flag}")
    if len(idle) > args.top:
        print(f"... {len(idle) - args.top} more projects (raise --top)")
    print(f"\nLeft out: {human(active)} in projects with recent activity.")


# --- apps ------------------------------------------------------------------

def find_apps():
    """App bundles in the Applications folders and one level of subfolders."""
    for base in ("/Applications", os.path.join(HOME, "Applications")):
        level = [base]
        for _ in range(2):
            folders = []
            for folder in level:
                try:
                    entries = sorted(os.scandir(folder), key=lambda e: e.name)
                except OSError:
                    continue
                for e in entries:
                    if e.is_dir(follow_symlinks=False):
                        if e.name.endswith(".app"):
                            yield e.path
                        else:
                            folders.append(e.path)
            level = folders


def last_opened(path):
    """Spotlight's record, or 0. Often missing: it is lost whenever the index is rebuilt."""
    out = subprocess.run(["mdls", "-raw", "-name", "kMDItemLastUsedDate", path],
                         capture_output=True, text=True).stdout
    try:
        return datetime.strptime(out.strip(), "%Y-%m-%d %H:%M:%S %z").timestamp()
    except ValueError:
        return 0


def last_run(executable):
    """When the program file was last read. Updates and scans also read it, so an app can look
    more recently used than it was, but not less."""
    try:
        return os.stat(executable).st_atime
    except OSError:
        return 0


def app_info(path, sizes):
    try:
        with open(os.path.join(path, "Contents/Info.plist"), "rb") as f:
            plist = plistlib.load(f)
        bundle, executable = plist.get("CFBundleIdentifier"), plist.get("CFBundleExecutable")
    except Exception:  # malformed plists raise many types; iPad apps have no such file
        bundle = executable = None
    signs = [(last_opened(path), "opened")]
    if executable:
        signs.append((last_run(os.path.join(path, "Contents/MacOS", executable)), "program file read"))
    if bundle and "/" not in bundle:
        lib = os.path.join(HOME, "Library")
        signs += [(mtime(f"{lib}/{p}"), "settings or data changed") for p in (
            f"Preferences/{bundle}.plist", f"Containers/{bundle}/Data/Library/Preferences/{bundle}.plist",
            f"Saved Application State/{bundle}.savedState", f"HTTPStorages/{bundle}", f"Caches/{bundle}")]
    used, sign = max(signs)
    size = sizes.get(path) or scan(path, 1, quiet=True, workers=2)["size"]
    return {"path": path, "used": used, "sign": sign, "size": size}


def cask_apps():
    """App name -> Homebrew cask that installed it."""
    found = {}
    for room in ("/opt/homebrew/Caskroom", "/usr/local/Caskroom"):
        try:
            casks = os.listdir(room)
        except OSError:
            continue
        for cask in casks:
            for folder, dirs, _ in os.walk(os.path.join(room, cask)):
                for d in dirs:
                    if d.endswith(".app"):
                        found[d] = cask
                if folder.count("/") - room.count("/") >= 2:
                    dirs[:] = []
                else:
                    dirs[:] = [d for d in dirs if not d.endswith(".app")]
    return found


def removal(app, casks):
    name = os.path.basename(app["path"])
    if name in casks:
        return f"brew uninstall --cask {casks[name]}"
    if os.stat(app["path"]).st_uid != os.geteuid():
        return "its uninstaller, or Finder (needs a password)"
    return "cleanup.py"


def apps(result, args):
    sizes = {}
    if result:
        stack = [result["tree"]]
        while stack:
            node = stack.pop()
            path = strip_data_volume(node.path) if node.path.endswith(".app") else node.path
            if path.endswith(".app"):
                sizes[path] = node.size
            else:
                stack.extend(node.children)
    with ThreadPoolExecutor(8) as pool:
        found = list(pool.map(lambda p: app_info(p, sizes), find_apps()))
    running = subprocess.run(["ps", "-axo", "comm="], capture_output=True, text=True).stdout
    casks = cask_apps()
    cutoff = NOW - args.idle * DAY
    # An app nothing is known about is not evidence of an unused one.
    unused = [a for a in found if 0 < a["used"] < cutoff and a["size"] >= args.min_size
              and a["path"] + "/" not in running]
    unused.sort(key=lambda a: -a["size"])

    print(f"Apps with no sign of use for {args.idle}+ days: "
          f"{human(sum(a['size'] for a in unused))} in {len(unused)} of {len(found)} apps")
    print("(signs: opened, program file read, settings or data changed, running now)\n")
    for a in unused[:args.top]:
        print(f"{human(a['size']):>9}  {show(a['path'])}\n{'':>11}last sign of use: {age(a['used'])} ago,"
              f" {a['sign']}\n{'':>11}remove with: {removal(a, casks)}")
    if len(unused) > args.top:
        print(f"... {len(unused) - args.top} more (raise --top)")
    if unused:
        print("\nFor the data one of these keeps elsewhere: suggest.py uninstall NAME")
    if os.path.isdir("/Library/Managed Installs"):
        print("\nThis Mac is managed with Munki, so an organization may require or reinstall some apps.")


def uninstall(target):
    """target is a path or an app name."""
    path = os.path.expanduser(target).rstrip("/")
    if "/" in path:
        matches = [os.path.realpath(path)] if path.endswith(".app") and os.path.isdir(path) else []
    else:
        name = path.lower()[:-4] if path.lower().endswith(".app") else path.lower()
        matches = [p for p in find_apps() if os.path.basename(p)[:-4].lower() == name]
    if len(matches) != 1:
        sys.exit(f"Found {len(matches)} apps for {show(target)}. Give the full path to the .app."
                 + "".join(f"\n  {show(m)}" for m in matches))
    leftovers.uninstall_report(matches[0], removal({"path": matches[0]}, cask_apps()))


def main():
    setup_output()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("what", choices=("builds", "apps", "uninstall", "leftovers", "duplicates"))
    p.add_argument("target", nargs="*", help="folder(s) for builds and duplicates, app for uninstall")
    p.add_argument("--load", metavar="FILE", help="builds, apps: use a scan saved by scan.py --save")
    p.add_argument("--idle", type=int, metavar="DAYS",
                   help="days without use (default: builds 60, apps 180, leftovers 90)")
    p.add_argument("--min-size", type=parse_size, help="ignore smaller items (default 50M; leftovers, duplicates 1M)")
    p.add_argument("--top", type=int, default=20, help="most rows per list (default 20)")
    args = p.parse_args()
    if args.idle is None:
        args.idle = {"apps": 180, "leftovers": 90}.get(args.what, 60)
    if args.min_size is None:
        args.min_size = 10**6 if args.what in ("leftovers", "duplicates") else 50 * 10**6
    if sys.platform != "darwin" and args.what in ("apps", "uninstall", "leftovers"):
        sys.exit("App suggestions only work on macOS.")

    if args.what == "uninstall":
        if len(args.target) != 1:
            p.error("uninstall needs one app name or path")
        return uninstall(args.target[0])
    if args.what == "leftovers":
        return leftovers.leftovers_report(args.idle, args.min_size, args.top)

    folders = [strip_data_volume(os.path.realpath(os.path.expanduser(f))) for f in args.target]
    for f in folders:
        if not os.path.isdir(f):
            sys.exit(f"Not a folder: {show(f)}")
    if args.what == "duplicates":
        folders = folders or [f for f in (os.path.join(HOME, "Downloads"), os.path.join(HOME, "Desktop"))
                              if os.path.isdir(f)]
        return duplicates.report(folders, args.min_size, args.top)

    result = None
    if args.load:
        with open(args.load) as f:
            result = undump(json.load(f))
    elif args.what == "builds":
        if len(folders) != 1:
            p.error("builds needs one folder or --load")
        result = scan(folders[0], 1)
    builds(result, args) if args.what == "builds" else apps(result, args)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
