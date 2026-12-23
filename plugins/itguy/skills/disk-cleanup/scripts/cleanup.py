#!/usr/bin/env python3
"""Remove exactly the files and folders named in a list, after confirmation.

  cleanup.py preview LIST               check the list, show before/after, freeze a plan
  cleanup.py apply PLAN --mode MODE --confirm ID
                                        carry out a previewed plan (MODE: trash or delete)
  cleanup.py run LIST                   preview, ask at the terminal, then apply

LIST has one absolute path per line (~ is allowed). Blank lines and # comments are ignored.
Globs are not expanded: only what is written there can be removed.
"""

import argparse
import hashlib
import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import time

from disk_common import (DATA_VOLUME, allocated, clone_info, human, is_dataless, is_real_dir, setup_output, show,
                         strip_data_volume, usage)

HOME = os.path.realpath(os.path.expanduser("~"))

# Never removable, and neither is any folder containing one. Their contents may be.
PROTECTED = ["/", "/Applications", "/Library", "/Users", "/Users/Shared", "/Volumes", "/opt",
             "/opt/homebrew", "/usr/local", "/home", "/root", "/var", "/var/lib", "/var/log",
             "/private", "/private/var", "/private/var/folders", "/private/tmp", "/tmp",
             "/srv", "/mnt", "/media", "/Library/Application Support",
             "/Library/Caches", "/Library/Developer", "/Library/LaunchAgents", "/Library/LaunchDaemons",
             "/opt/homebrew/Cellar", "/opt/homebrew/Caskroom", "/usr/local/Cellar", "/nix/store"]
PROTECTED += [os.path.join(HOME, d) for d in (
    "", "Applications", "Desktop", "Documents", "Downloads", "Library", "Movies", "Music",
    "Pictures", "Public", "Developer", "Development", "Projects", "src", ".Trash", ".config",
    ".local", ".local/share", ".local/share/Trash", ".cache", ".claude", "Library/Application Support",
    "Library/Caches", "Library/Containers", "Library/Group Containers", "Library/Preferences",
    "Library/Developer", "Library/CloudStorage")]

# Never removable, nor is anything inside.
PROTECTED_TREES = ["/System", "/bin", "/sbin", "/usr/bin", "/usr/lib", "/usr/libexec", "/usr/sbin",
                   "/usr/share", "/etc", "/private/etc", "/private/var/db", "/private/var/vm",
                   "/boot", "/dev", "/proc", "/sys", "/lib", "/lib64", "/run"]
PROTECTED_TREES += [os.path.join(HOME, d) for d in (
    ".ssh", ".gnupg", ".aws", ".kube", "Library/Keychains", "Library/Mail", "Library/Messages",
    "Pictures/Photos Library.photoslibrary")]

CLOUD_TREES = [os.path.join(HOME, d) for d in ("Library/Mobile Documents", "Library/CloudStorage")]
TRASH_DIRS = [os.path.join(HOME, ".Trash"), os.path.join(HOME, ".local/share/Trash")]


def ident(path):
    st = os.lstat(path)
    return st.st_dev, st.st_ino


def idents(paths):
    """Compare by inode, not text, so case differences and aliases cannot slip past."""
    found = {}
    for p in paths:
        try:
            found[ident(os.path.realpath(p))] = p
        except OSError:
            pass
    return found


def ancestors(path):
    while True:
        yield path
        parent = os.path.dirname(path)
        if parent == path:
            return
        path = parent


def ancestor_idents(paths):
    found = {}
    for p in paths:
        for a in ancestors(os.path.realpath(p)):
            try:
                found.setdefault(ident(a), p)
            except OSError:
                pass
    return found


def inside(path, trees):
    ids = idents(trees)
    return any(ident(a) in ids for a in ancestors(path))


def refusal(path):
    """Why this path must not be removed, or None."""
    if ident(path) in ancestor_idents(PROTECTED):
        return "protected folder; list specific items inside it instead"
    if ident(path) in ancestor_idents(PROTECTED_TREES) or inside(path, PROTECTED_TREES):
        return "protected system or personal data"
    if ident(path) in ancestor_idents([os.getcwd(), __file__]):
        return "contains the current folder or this script"
    if os.path.ismount(path):
        return "is a mounted volume"
    parent, me = os.path.dirname(path), os.geteuid()
    pst = os.stat(parent)
    sticky = pst.st_mode & stat.S_ISVTX and me not in (0, pst.st_uid, os.lstat(path).st_uid)
    if sticky or not os.access(parent, os.W_OK):
        return "needs administrator rights"
    return None


def mounted_images():
    """Disk image files that are mounted. lsof does not show these."""
    if sys.platform != "darwin":
        return []
    try:
        out = subprocess.run(["/usr/bin/hdiutil", "info", "-plist"], capture_output=True, timeout=30).stdout
        images = plistlib.loads(out).get("images", [])
    except Exception:  # malformed output raises many types
        return []
    return [os.path.realpath(i["image-path"]) for i in images if i.get("image-path")]


def open_files():
    """[(path, program, pid)] for everything programs have open: files, loaded libraries and
    working folders. None if that cannot be determined. Other users' programs may be missing."""
    lsof = shutil.which("lsof") or shutil.which("lsof", path="/usr/sbin:/usr/bin")
    if not lsof:
        return None
    try:
        # Exits 1 for minor warnings, so judge by the output
        out = subprocess.run([lsof, "-w", "-n", "-P", "-F", "pcn"], capture_output=True, timeout=60).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    found, pid, program = [], 0, ""
    for line in os.fsdecode(out).splitlines():
        kind, value = line[:1], line[1:]
        if kind == "p":
            pid = int(value)
        elif kind == "c":
            program = value
        elif kind == "n" and value.startswith("/") and pid != os.getpid():
            if value.startswith(DATA_VOLUME + "/"):
                value = value[len(DATA_VOLUME):]
            found.append((value, program, pid))
    return found + [(p, None, 0) for p in mounted_images()] if found else None


def in_use(path, opened):
    """Which programs have `path` or something inside it open, or None."""
    users = sorted({(program, pid) for p, program, pid in opened or ()
                    if p == path or p.startswith(path + "/")}, key=lambda u: (u[0] or "", u[1]))
    if not users:
        return None
    if any(program is None for program, _ in users):
        return "is, or contains, a mounted disk image; eject it first"
    names = ", ".join(f"{program} (pid {pid})" for program, pid in users[:3])
    more = f" and {len(users) - 3} more" if len(users) > 3 else ""
    return f"in use by {names}{more}; quit it first"


def resolve(raw):
    """Absolute path with parent symlinks resolved. A symlink itself stays a symlink."""
    path = os.path.expanduser(raw)
    if not os.path.isabs(path):
        raise ValueError("not an absolute path")
    if ".." in path.split("/"):
        raise ValueError("contains '..'")
    path = os.path.normpath(path)
    return strip_data_volume(os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path)))


def read_list(source):
    with open(source, encoding="utf-8", errors="surrogateescape") as f:
        for line in f:
            line = line.rstrip("\r\n")
            if line.strip() and not line.lstrip().startswith("#"):
                yield line.lstrip()


def measure(path, links):
    """Size, file count and warnings. Data that files outside `path` also use, through hard links
    or APFS clones, is left out of the size and tallied in `links`: removing it here alone frees
    nothing. `apparent` counts everything in full, so it does not change when others are removed."""
    own_links = {}
    info = _measure(path, own_links)
    for key, (seen, nlink, size) in own_links.items():
        if seen >= nlink:
            info["size"] += size
        else:
            links.setdefault(key, [0, nlink, size])[0] += seen
    return info


def _measure(path, links):
    st = os.lstat(path)
    info = {"size": 0, "apparent": 0, "files": 0, "notes": set(), "mount": None, "locked": None}

    def add(p, st):
        if is_dataless(st):
            info["notes"].add("has cloud-only files")
        if not is_real_dir(st):
            info["files"] += 1
            info["apparent"] += allocated(st)
            clone = clone_info(p, st)
            if clone:
                clone_id, refs, private = clone
                refs += st.st_nlink - 1  # every extra name must go too
                entry = links.setdefault((st.st_dev, f"clone {clone_id}"), [0, refs, allocated(st) - private])
                entry[0] += 1
                entry[1] = max(entry[1], refs)
                if st.st_nlink == 1:
                    info["size"] += private
                return
            if st.st_nlink > 1:
                entry = links.setdefault((st.st_dev, st.st_ino), [0, st.st_nlink, allocated(st)])
                entry[0] += 1
                return
        info["size"] += allocated(st)

    add(path, st)
    if not is_real_dir(st) or is_dataless(st):
        return info
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            info["notes"].add("partly unreadable, size may be low")
            continue
        if entries and not info["locked"] and not os.access(current, os.W_OK):
            info["locked"] = current
        for e in entries:
            try:
                est = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if e.name == ".git":
                info["notes"].add("contains a git repository")
            if is_real_dir(est) and est.st_dev != st.st_dev:
                info["mount"] = e.path
                continue
            add(e.path, est)
            if is_real_dir(est) and not is_dataless(est):
                stack.append(e.path)
    return info


def build_plan(source):
    items, refused, links = [], [], {}
    candidates = {}
    opened = open_files()
    for raw in read_list(source):
        try:
            path = resolve(raw)
            candidates[path] = ident(path)
            reason = refusal(path) or in_use(path, opened)
        except FileNotFoundError:
            reason, path = "not found", raw
        except (OSError, ValueError) as e:
            reason, path = str(e), raw
        if reason:
            candidates.pop(path, None)
            refused.append([path, reason])
    ids = {}
    for path in sorted(candidates, key=lambda p: (p.count("/"), p)):
        parents = [os.path.dirname(path)] if path != "/" else []
        if candidates[path] in ids and os.path.isdir(path):
            continue  # same folder spelled differently
        if any(ident(a) in ids for p in parents for a in ancestors(p)):
            continue  # already covered by a listed parent
        info = measure(path, links)
        if info["mount"]:
            refused.append([path, f"another volume is mounted inside: {info['mount']}"])
            continue
        if info["locked"]:  # deleting would stop halfway
            refused.append([path, "has contents that need administrator rights or are read-only: "
                                  + info["locked"]])
            continue
        ids[candidates[path]] = path
        if inside(path, CLOUD_TREES):
            info["notes"].add("synced: removing it here removes it from the cloud too")
        st = os.lstat(path)
        items.append({"path": path, "dev": st.st_dev, "ino": st.st_ino, "dir": is_real_dir(st),
                      "size": info["size"], "apparent": info["apparent"], "files": info["files"], "notes": sorted(info["notes"]),
                      "in_trash": inside(path, TRASH_DIRS)})
    shared = {}
    for (dev, _), (seen, nlink, size) in links.items():
        bucket = shared.setdefault(str(dev), {"freed": 0, "kept": 0})
        bucket["freed" if seen >= nlink else "kept"] += size
    plan = {"items": items, "refused": refused, "shared": shared,
            "use_checked": opened is not None}
    plan["id"] = plan_id(plan)
    return plan


def plan_id(plan):
    body = json.dumps({k: plan[k] for k in ("items", "refused", "shared", "use_checked")}, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()[:10]


def by_volume(items, shared):
    volumes = {}
    for i in items:
        v = volumes.setdefault(i["dev"], {"path": os.path.dirname(i["path"]), "size": 0})
        v["size"] += i["size"]
    for dev, v in volumes.items():
        v["size"] += shared.get(str(dev), {}).get("freed", 0)
        while not os.path.ismount(v["path"]):
            v["path"] = os.path.dirname(v["path"])
    return volumes


def usage_line(label, total, free):
    used = total - free
    print(f"  {label:<26} {human(used):>9} used  {human(free):>9} free  {used / (total or 1):>4.0%} full")


def print_plan(plan):
    items = plan["items"]
    if items:
        print(f"To remove ({len(items)} items):\n")
        for i in sorted(items, key=lambda i: -i["size"]):
            detail = f"{i['files']:,} files" if i["dir"] else "link only" if os.path.islink(i["path"]) else "file"
            print(f"{human(i['size']):>9}  {show(i['path'])}{'/' if i['dir'] else ''}  ({detail})")
            for note in i["notes"]:
                print(f"{'':>11}! {note}")
    if plan["refused"]:
        print("\nWill NOT be touched:")
        for path, reason in plan["refused"]:
            print(f"  {show(path)}: {show(reason)}")
    if not plan["use_checked"]:
        print("\n! Could not check which files are in use (lsof is missing or failed).")
    for dev, v in by_volume(items, plan["shared"]).items():
        total, _, free = usage(v["path"])
        print(f"\nVolume {show(v['path'])}")
        usage_line("Before", total, free)
        usage_line("After permanent delete", total, min(total, free + v["size"]))
        usage_line("After move to Trash", total, free)
        print(f"  Frees about {human(v['size'])}. Trashed items free it only once the Trash is emptied.")
        kept = plan["shared"].get(str(dev), {}).get("kept", 0)
        if kept:
            print(f"  Another {human(kept)} is shared with files elsewhere (clones or hard links) and stays in use.")


def trash_command():
    if sys.platform == "darwin":
        if os.path.exists("/usr/bin/trash"):  # macOS 15+
            return lambda p: ["/usr/bin/trash", "-s", p]
        script = ('on run argv\ntell application "Finder" to delete '
                  '(POSIX file (item 1 of argv) as alias)\nend run')
        return lambda p: ["/usr/bin/osascript", "-e", script, p]
    if shutil.which("gio"):
        return lambda p: ["gio", "trash", "--", p]
    if shutil.which("trash-put"):
        return lambda p: ["trash-put", "--", p]
    return None


def remove(item, mode, trash):
    """Returns None on success or an error message."""
    path = item["path"]
    if mode == "trash":
        r = subprocess.run(trash(path), capture_output=True, text=True)
        if r.returncode or os.path.lexists(path):
            return (r.stderr or r.stdout).strip() or "could not be moved to the Trash"
        return None
    if not item["dir"]:
        try:
            os.unlink(path)
        except OSError as e:
            return e.strerror
        return None
    errors = []
    shutil.rmtree(path, onerror=lambda _f, p, exc: errors.append((p, exc[1])))
    if os.path.lexists(path):
        first = f" (first: {errors[0][0]}: {errors[0][1].strerror})" if errors else ""
        return f"only partly deleted, {len(errors)} errors{first}"
    return None


def changed(item):
    """Why an item no longer matches what was approved, or None."""
    path = item["path"]
    try:
        if resolve(path) != path or ident(path) != (item["dev"], item["ino"]):
            return "replaced since the preview"
        reason = refusal(path)
        if reason:
            return reason
        info = measure(path, {})
    except FileNotFoundError:
        return "already gone"
    except (OSError, ValueError) as e:
        return str(e)
    if info["mount"]:
        return "a volume is now mounted inside"
    if info["locked"]:
        return "now has contents you cannot remove"
    if info["apparent"] > item["apparent"] * 1.1 + 50 * 10**6:
        return f"grew from {human(item['apparent'])} to {human(info['apparent'])} since the preview"
    return None


def apply(plan, mode):
    trash = trash_command() if mode == "trash" else None
    if mode == "trash" and not trash:
        sys.exit("No Trash tool found on this system. Nothing was removed.")
    volumes = by_volume(plan["items"], plan["shared"])
    before = {dev: usage(v["path"]) for dev, v in volumes.items()}
    verb = "Trashed" if mode == "trash" else "Deleted"
    done, problems = 0, 0
    opened, checked = None, 0
    for item in plan["items"]:
        reason = changed(item)
        if not reason:
            if time.monotonic() - checked > 2 or not checked:
                opened, checked = open_files(), time.monotonic()
            reason = in_use(item["path"], opened)
        if not reason and mode == "trash" and item["in_trash"]:
            reason = "already in the Trash; only a permanent delete frees it"
        if reason:
            problems += 1
            print(f"Skipped  {show(item['path'])}: {show(reason)}")
            continue
        error = remove(item, mode, trash)
        if error:
            problems += 1
            print(f"FAILED   {show(item['path'])}: {show(error)}")
        else:
            done += 1
            print(f"{verb}  {human(item['size']):>9}  {show(item['path'])}")
    print(f"\n{verb} {done} of {len(plan['items'])} items.")
    for dev, v in volumes.items():
        total, _, free = usage(v["path"])
        print(f"\nVolume {show(v['path'])}")
        usage_line("Before", before[dev][0], before[dev][2])
        usage_line("After (measured)", total, free)
    if mode == "trash" and done:
        print("\nSpace comes back when the Trash is emptied.")
    elif done and sys.platform == "darwin":
        print("\nIf less was freed than expected, local Time Machine snapshots may still"
              " hold the data; macOS can also take a moment to update the figure.")
    return 1 if problems else 0


def main():
    setup_output()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("preview")
    s.add_argument("list")
    s.add_argument("--plan", help="where to write the plan (default: LIST.plan.json)")
    s = sub.add_parser("apply")
    s.add_argument("plan")
    s.add_argument("--mode", choices=("trash", "delete"), required=True)
    s.add_argument("--confirm", metavar="ID", required=True, help="plan id printed by preview")
    s = sub.add_parser("run")
    s.add_argument("list")
    args = p.parse_args()

    if args.cmd == "apply":
        with open(args.plan) as f:
            plan = json.load(f)
        if not plan_id(plan) == plan["id"] == args.confirm:
            sys.exit("The plan does not match the confirmed id. Nothing was removed. Preview again.")
        return apply(plan, args.mode)

    if args.cmd == "run" and not sys.stdin.isatty():
        sys.exit("'run' asks questions, so it needs a terminal. Use preview, then apply.")
    plan = build_plan(args.list)
    print_plan(plan)
    if not plan["items"]:
        print("\nNothing to remove.")
        return 1
    if args.cmd == "preview":
        target = args.plan or args.list + ".plan.json"
        with open(target, "w") as f:
            json.dump(plan, f, indent=1)
        print(f"\nNothing has been removed yet.\nPlan: {target}\nID:   {plan['id']}")
        return 0
    answer = input("\nMove to [t]rash, [d]elete permanently, or [c]ancel? ").strip().lower()
    if answer in ("t", "trash"):
        return apply(plan, "trash")
    if answer in ("d", "delete"):
        if input("This cannot be undone. Type 'delete' to confirm: ").strip() == "delete":
            return apply(plan, "delete")
    print("Cancelled. Nothing was removed.")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. Anything not listed as removed above was left alone.")
        sys.exit(130)
