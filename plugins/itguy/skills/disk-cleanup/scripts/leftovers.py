"""What apps leave in the Library folders, for suggest.py. Read-only, macOS only."""

import os
import plistlib
import re
import subprocess
import time

from disk_common import human, show
from scan import DATA_VOLUME, HOME, age, scan

LSREGISTER = ("/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework"
              "/Support/lsregister")
# Folders whose entries are named after a bundle ID, and what follows the ID in each name
ID_FOLDERS = {
    "Containers": "", "Application Scripts": "", "Application Support": "", "Caches": "", "HTTPStorages": "",
    "WebKit": "", "Logs": "", "Preferences": ".plist", "Saved Application State": ".savedState",
}
NAME_FOLDERS = ("Application Support", "Caches", "Logs")
STARTUP_FOLDERS = (os.path.join(HOME, "Library/LaunchAgents"), "/Library/LaunchAgents", "/Library/LaunchDaemons")
BUNDLE_ID = re.compile(r"^[A-Za-z][\w-]*(\.[\w-]+){2,}$")
SYSTEM_IDS = ("com.apple.", "group.com.apple.", "systemgroup.")
LIB = os.path.join(HOME, "Library")


def listdir(path):
    try:
        return sorted(os.listdir(path))
    except OSError:
        return []


def info_plist(bundle):
    for rel in ("Contents/Info.plist", "Info.plist"):
        try:
            with open(os.path.join(bundle, rel), "rb") as f:
                return plistlib.load(f)
        except Exception:  # malformed plists raise many types
            continue
    return {}


def size_of(path):
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            return scan(path, 1, quiet=True, workers=2)["size"]
        return os.lstat(path).st_blocks * 512
    except OSError:
        return 0


def registered():
    """Launch Services' list of everything with a bundle ID, including extensions and apps kept in
    odd places: (installed {id: path}, gone {id: path}, team IDs of installed software)."""
    out = subprocess.run([LSREGISTER, "-dump"], capture_output=True).stdout.decode("utf-8", "replace")
    installed, gone, teams = {}, {}, set()
    for record in out.split("-" * 80 + "\n"):
        path = re.search(r"^path: +(.+?)(?: \(0x[0-9a-f]+\))?$", record, re.M)
        ident = re.search(r"^identifier: +(\S+)", record, re.M)
        if not path or not ident:
            continue
        real = path[1]
        if real.startswith(DATA_VOLUME + "/"):
            real = real[len(DATA_VOLUME):]
        if os.path.exists(real) and not real.startswith(os.path.join(HOME, ".Trash")):
            installed[ident[1].lower()] = real
            team = re.search(r"^teamID: +(\w{10})$", record, re.M)
            if team:
                teams.add(team[1])
        else:
            gone[ident[1].lower()] = real
    return installed, gone, teams


def related(a, b):
    """Same ID, or one extends the other (com.x.app and com.x.app.helper)."""
    return a == b or a.startswith(b + ".") or b.startswith(a + ".")


# --- uninstall -------------------------------------------------------------

def bundle_ids(app):
    """IDs of the app and of the extensions and helpers inside it."""
    ids = set()
    for folder, dirs, _ in os.walk(app):
        if folder.endswith((".app", ".appex", ".xpc", ".systemextension")):
            ident = info_plist(folder).get("CFBundleIdentifier")
            if isinstance(ident, str) and BUNDLE_ID.match(ident) and not ident.startswith(SYSTEM_IDS):
                ids.add(ident)
        dirs[:] = [d for d in dirs if d not in ("Resources", "_CodeSignature")]
    return ids


def app_groups(app):
    """Shared containers the app is entitled to use."""
    out = subprocess.run(["codesign", "-d", "--entitlements", "-", "--xml", app], capture_output=True).stdout
    try:
        groups = plistlib.loads(out).get("com.apple.security.application-groups", [])
    except Exception:
        return []
    return [g for g in groups if isinstance(g, str) and "/" not in g]


def app_files(app, installed):
    """[(path, why)] of what the app keeps outside its bundle."""
    main = info_plist(app)
    main_id = main.get("CFBundleIdentifier") or ""
    ids = {i.lower() for i in bundle_ids(app)}
    # IDs of other installed software, so com.x.app does not claim com.x.app.beta's data
    others = {i for i, p in installed.items() if p != app and not p.startswith(app + "/")}

    def mine(name):
        name = name.lower()
        best = max((i for i in ids if name == i or name.startswith(i + ".")), key=len, default=None)
        return best and not any(len(o) > len(best) and (name == o or name.startswith(o + ".")) for o in others)

    found = {}
    for lib, folders in ((LIB, ID_FOLDERS), ("/Library", ("Application Support", "Caches", "Logs", "Preferences",
                                                          "PrivilegedHelperTools"))):
        for folder in folders:
            for name in listdir(os.path.join(lib, folder)):
                if mine(name):
                    found[os.path.join(lib, folder, name)] = "bundle ID"
    for name in listdir(os.path.join(LIB, "Preferences/ByHost")):
        if mine(name):
            found[os.path.join(LIB, "Preferences/ByHost", name)] = "bundle ID"
    for group in app_groups(app):
        path = os.path.join(LIB, "Group Containers", group)
        if os.path.isdir(path):
            found[path] = "app group, other apps by the same developer may use it"
    names = {n for n in (os.path.basename(app)[:-4], main.get("CFBundleName")) if isinstance(n, str) and "/" not in n}
    names = {n.lower() for n in names if len(n) > 2}
    for lib in (LIB, "/Library"):
        for folder in NAME_FOLDERS:
            for name in listdir(os.path.join(lib, folder)):
                if name.lower() in names:
                    found.setdefault(os.path.join(lib, folder, name), "name only, check it is this app's")
                elif name.lower() in main_id.lower().split("."):  # Google/Chrome for com.google.Chrome
                    for child in listdir(os.path.join(lib, folder, name)):
                        if child.lower() in names or f"{name} {child}".lower() in names:
                            found[os.path.join(lib, folder, name, child)] = "name only, check it is this app's"
    startup = [os.path.join(f, n) for f in STARTUP_FOLDERS for n in listdir(f) if mine(n)]
    return main_id, sorted(found.items()), startup


def uninstall_report(app, removal_hint):
    installed, _, _ = registered()
    main_id, files, startup = app_files(app, installed)
    print(f"{show(app)} ({show(main_id) or 'no bundle ID'}), {human(size_of(app))}\n  remove with: {removal_hint}\n")
    rows = sorted(((size_of(p), p, why) for p, why in files), reverse=True)
    print(f"Also belongs to it: {human(sum(r[0] for r in rows))} in {len(rows)} items")
    print("(may include documents, settings and sign-ins)\n")
    for size, path, why in rows:
        print(f"{human(size):>9}  {show(path)}" + (f"  ! {why}" if why != "bundle ID" else ""))
    if startup:
        print("\nStartup items, not handled by this skill:")
        for path in startup:
            print(f"  {show(path)}")


# --- orphans ---------------------------------------------------------------

def newest_change(path):
    """Latest change to the item or anything two levels down."""
    newest, level = 0, [path]
    for _ in range(3):
        below = []
        for p in level:
            try:
                newest = max(newest, os.lstat(p).st_mtime)
            except OSError:
                continue
            if os.path.isdir(p) and not os.path.islink(p):
                below += [os.path.join(p, n) for n in listdir(p) if n != ".DS_Store"
                          and not n.startswith(".com.apple.")]
        level = below[:2000]
    return newest


def find_orphans(installed, teams, idle_days):
    """{bundle ID: [(path, last change)]} for IDs matching nothing installed, plus skip counts.

    Skipped: IDs sharing a developer prefix with something installed (it may be a helper), and
    anything changed recently (something still writes to it)."""
    vendors = {".".join(i.split(".")[:2]) for i in installed}
    found, same_vendor = {}, 0
    for folder, suffix in {**ID_FOLDERS, "Group Containers": ""}.items():
        for name in listdir(os.path.join(LIB, folder)):
            if suffix and not name.endswith(suffix):
                continue
            if folder == "Logs" and not os.path.isdir(os.path.join(LIB, folder, name)):
                continue  # log files have dots in their names too
            ident = name[:len(name) - len(suffix)] if suffix else name
            team = re.match(r"^([A-Z0-9]{10})\.(.+)$", ident)
            if team:
                if team[1] in teams:
                    continue
                ident = team[2]
            if ident.lower().startswith(SYSTEM_IDS):
                continue
            ident = re.sub(r"^group\.", "", ident)
            if not BUNDLE_ID.match(ident) or ident.lower().startswith(SYSTEM_IDS):
                continue
            key = ident.lower()
            if any(related(key, i) for i in installed):
                continue
            if ".".join(key.split(".")[:2]) in vendors:
                same_vendor += 1
                continue
            found.setdefault(key, []).append(os.path.join(LIB, folder, name))
    cutoff, orphans, active = time.time() - idle_days * 86400, {}, 0
    for key, paths in found.items():
        dated = [(p, newest_change(p)) for p in paths]
        if max(d for _, d in dated) >= cutoff:
            active += 1
        else:
            orphans[key] = dated
    return orphans, same_vendor, active


def leftovers_report(idle_days, min_size, top):
    installed, gone, teams = registered()
    if len(installed) < 50:
        print("macOS did not provide a usable list of installed apps, so leftovers cannot be judged.")
        return
    orphans, same_vendor, active = find_orphans(installed, teams, idle_days)
    rows = []
    for key, dated in orphans.items():
        sized = sorted(((size_of(p), p) for p, _ in dated), reverse=True)
        total = sum(s for s, _ in sized)
        if total >= min_size:
            rows.append((total, key, max(d for _, d in dated), sized))
    rows.sort(reverse=True)
    print(f"Library data matching no installed app, unchanged for {idle_days}+ days: "
          f"{human(sum(r[0] for r in rows))} for {len(rows)} IDs\n")
    for total, key, changed, sized in rows[:top]:
        was = f", was {show(gone[key])}" if key in gone else ""
        print(f"{human(total):>9}  {show(key)}  (last change {age(changed)} ago{was})")
        for size, path in sized:
            print(f"{'':>11}{human(size):>9}  {show(path)}")
    if len(rows) > top:
        print(f"... {len(rows) - top} more (raise --top)")
    print(f"\nLeft out as uncertain: {same_vendor} items from developers with something else installed,"
          f" {active} IDs with recent changes, and folders not named by bundle ID.")
