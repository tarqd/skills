#!/usr/bin/env python3
"""Show which software on this Mac is out of date. Read-only: installs and changes nothing.

  check.py                    macOS, Homebrew, App Store, and apps that update themselves
  check.py --refresh          first fetch Homebrew's latest list of versions (runs `brew update`,
                              which also updates Homebrew itself, but no packages)
  check.py --vulnerabilities  also ask OSV.dev which outdated formulae have known vulnerabilities;
                              this sends their names and versions to that service

Asks Apple for macOS and App Store updates. Never contacts the update servers of other apps.
"""

import argparse
import datetime
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

import update_common as c

GROUPS = [
    ("held", "Pinned or held (left alone unless unpinned)"),
    ("security", "Security fixes (named as such by the source)"),
    ("restart", "Restart required"),
    ("major", "Major version jumps (first number went up)"),
    ("unknown", "Unclear version change (check before updating)"),
    ("routine", "Routine updates"),
]


def group(item):
    if item.get("pinned"):
        return "held"
    if item.get("security"):
        return "security"
    if item.get("restart"):
        return "restart"
    return {"major": "major", "unknown": "unknown", "older": "unknown"}.get(item["change"], "routine")


def annotate(item, programs):
    notes = item["notes"]
    if item["change"] == "major" and group(item) != "major":
        notes.append("major version jump")
    if item.get("restart") and group(item) != "restart":
        notes.append("restart required")
    if item["change"] == "older":
        notes.append("the offered version has a lower number; the project may have changed its numbering or been "
                     "rolled back")
    role = c.role_note(item["name"], item["change"]) if item["source"] == "Homebrew" else None
    if role:
        notes.append(role)
    if item.get("auto_updates"):
        notes.append("also updates itself")
    if item.get("password"):
        notes.append(f"run it yourself, needs a password: {item['password']}")
    if any(c.users_of(app, programs) for app in item.get("apps", ())):
        notes.append("running now, quit it first")
    item["group"] = group(item)


def check_macos():
    items = c.macos_updates()
    notes = []
    hidden = c.unlisted_macos(items)
    if hidden:
        notes.append(f"Offered to this Mac before, but not in Apple's list now: macOS {', '.join(hidden)}. "
                     f"An organisation may be delaying it. Look in {c.SETTINGS}.")
    return items, notes, "asked Apple just now"


def check_brew(refresh, vulnerabilities):
    brew = c.brew_path()
    if not brew:
        raise RuntimeError("Homebrew is not installed or not found")
    notes = []
    if refresh:
        code, _, err = c.run([brew, "update", "--quiet"], 600)
        if code != 0:
            notes.append("Could not refresh Homebrew's list: " + c.reason(code, err))
    items, casks, problems = c.brew_state(brew)
    notes += problems
    when = c.brew_metadata_time(brew)
    if when:
        hours = (datetime.datetime.now() - when).total_seconds() / 3600
        detail = f"list of versions from {when:%Y-%m-%d %H:%M}"
        if hours >= 24:
            notes.append(f"Homebrew's list is {hours:.0f} hours old, so newer versions may exist. "
                         "Use --refresh to fetch the current one.")
    else:
        detail = "age of its list unknown; use --refresh to fetch the current one"
    if vulnerabilities:
        code, out, err = c.run([brew, "outdated", "--vulnerable", "--json=v2"], 600)
        try:
            if code != 0:
                raise ValueError
            for row in json.loads(out)["formulae"]:
                item = items.get("brew:" + row["name"])
                if item:
                    item["security"] = True
                    item["notes"].append("known vulnerability in the installed version (OSV.dev); "
                                         "the update may not fix it")
        except (ValueError, KeyError, TypeError):
            notes.append("Known vulnerabilities not checked: " + c.reason(code, err))
    return list(items.values()), notes, detail, casks


def report(name, work):
    """Run one source. Any failure becomes "not checked", never "nothing to update"."""
    try:
        items, notes, detail, *rest = work()
        return {"name": name, "checked": True, "items": items, "notes": notes, "detail": detail}, rest
    except Exception as e:  # a bug in one source must not hide the others or look like good news
        text = str(e) if isinstance(e, RuntimeError) else f"unexpected problem: {type(e).__name__}: {e}"
        return {"name": name, "checked": False, "items": [], "notes": [], "detail": text}, []


def gather(refresh=False, vulnerabilities=False):
    apps = c.installed_apps()
    store_apps = sum(a["method"] == "App Store" for a in apps)
    with ThreadPoolExecutor() as pool:
        jobs = [pool.submit(report, "macOS", check_macos),
                pool.submit(report, "Homebrew", lambda: check_brew(refresh, vulnerabilities)),
                pool.submit(report, "App Store", lambda: (*c.mas_updates(store_apps), "asked Apple just now"))]
        managed, programs = pool.submit(c.management), pool.submit(c.running)
        (macos, _), (brew, rest), (store, _) = (j.result() for j in jobs)
        managed, programs = managed.result(), programs.result()
    if not store["checked"] and store_apps:
        store["detail"] += f" ({store_apps} App Store apps installed)"
    sources = [macos, brew, store]
    items = [i for s in sources for i in s.pop("items")]
    for item in items:
        annotate(item, programs)

    casks = rest[0] if rest else {}
    # Apps that Homebrew alone keeps up to date are already covered by its results
    covered = {path: not info.get("auto_updates") for info in casks.values() for path in c.cask_apps(info)}
    own = [a for a in apps if a["method"] not in ("App Store", "macOS", "browser") and not covered.get(a["path"])]
    for a in own:
        a["cask"] = a["path"] in covered
        if a["cask"] and not a["method"]:
            a["method"], a["sure"] = "its own updater (says Homebrew)", True
        a["running"] = bool(c.users_of(a["path"], programs))
    if programs is None:
        managed.append("Could not tell which apps are running.")
    backup = c.last_backup() if any(i.get("system") for i in items) else None
    return {"sources": sources, "items": items, "apps": own, "machine": managed, "backup": backup}


def line(item):
    versions = f"{item['old']} -> {item['new']}" if item["old"] else item["new"]
    return f"  {c.show(item['id']):<34}  {c.show(versions)}" + (
        f"  ({c.show(item['name'])})" if not item["id"].endswith(item["name"]) else "")


def print_report(data, everything=False):
    print("Checked:")
    for s in data["sources"]:
        count = sum(i["source"] == s["name"] for i in data["items"])
        state = f"{count} to update" if count else "nothing to update found"
        print(f"  {s['name']:<10} {state if s['checked'] else 'NOT CHECKED'}: {c.show(s['detail'])}")
        for note in s["notes"]:
            print(f"  {'':<10} ! {c.show(note)}")
    print(f"  {'Other apps':<10} NOT CHECKED: they update themselves, see below")
    for text in data["machine"] + ([data["backup"]] if data["backup"] else []):
        print(f"! {text}")

    for key, title in GROUPS:
        rows = [i for i in data["items"] if i["group"] == key]
        if not rows:
            continue
        print(f"\n{title}: {len(rows)}")
        # Libraries that came along with something else are rarely chosen one by one
        quiet = [] if everything or key != "routine" else [i for i in rows if i.get("dependency") and not i["notes"]]
        for i in rows:
            if i in quiet:
                continue
            print(line(i) + ("  [dependency]" if i.get("dependency") else ""))
            for note in i["notes"]:
                print(f"      ! {c.show(note)}")
        if quiet:
            print(f"  and {len(quiet)} dependencies of other formulae (--all shows versions): "
                  + ", ".join(c.show(i["name"]) for i in quiet))

    methods = {}
    for a in data["apps"]:
        methods.setdefault((a["method"], a["sure"]), []).append(a)
    if methods:
        print("\nApps not checked. Update them in the app itself (often Check for Updates) or in the updater named here:")
    for (method, sure), apps in sorted(methods.items(), key=lambda kv: (kv[0][0] is None, not kv[0][1], str(kv[0][0]))):
        title = "No sign of how these update" if not method else ("Updated by " if sure else "Possibly updated by ") + method
        names = [f"{c.show(a['name'])} {c.show(a['version'])}" + (" (also a Homebrew cask)" if a["cask"] else "")
                 for a in apps]
        print(f"  {title}: {', '.join(names)}")


def main():
    c.setup_output()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--refresh", action="store_true", help="run `brew update` first")
    p.add_argument("--vulnerabilities", action="store_true", help="ask OSV.dev about outdated formulae")
    p.add_argument("--all", action="store_true", help="list every dependency with its versions")
    p.add_argument("--json", action="store_true", help="print the results as JSON")
    args = p.parse_args()
    data = gather(args.refresh, args.vulnerabilities)
    if args.json:
        print(json.dumps(data, indent=1))
    else:
        print_report(data, args.all)
    return 0


if __name__ == "__main__":
    try:
        code = main()
        sys.stdout.flush()
        sys.exit(code)
    except BrokenPipeError:  # the reader, such as `head`, closed the pipe early
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)
    except KeyboardInterrupt:
        sys.exit(130)
