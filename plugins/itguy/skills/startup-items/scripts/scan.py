#!/usr/bin/env python3
"""List what starts automatically on this Mac. Read-only.

  scan.py                    everything that can be read without a permission prompt
  scan.py WORD ...           only items whose name, label, vendor or program contains a WORD
  scan.py --flagged          only items with something worth asking about

Two sources can show a macOS dialog, so they are off by default:
  --sfltool                  asks for an administrator password (sfltool dumpbtm)
  --system-events            may ask to let the terminal control System Events
"""

import argparse
import json
import os
import re
import sys

from startup_common import SETTINGS, collect, setup_output, show, tilde

GROUPS = [
    ("agent", "Your launch agents (~/Library/LaunchAgents)"),
    ("shared agent", "Launch agents for every user (/Library/LaunchAgents)"),
    ("daemon", "Launch daemons, run by the system (/Library/LaunchDaemons)"),
    ("login app", f"Apps that open at login (change in {SETTINGS})"),
    ("login helper", f"Login helpers inside apps (change in the app, or {SETTINGS})"),
    ("app agent", f"Background agents inside apps (change in the app, or {SETTINGS})"),
    ("app daemon", f"Background daemons inside apps (change in the app, or {SETTINGS})"),
]
SECRET = re.compile(r"(token|secret|passw|api-?_?key|credential)", re.I)


def arguments(args):
    """Arguments, with values that look like secrets hidden."""
    out, hide = [], False
    for a in args:
        if hide and not a.startswith("-"):
            out.append("[hidden]")
        elif SECRET.search(a) and "=" in a:
            out.append(a.split("=", 1)[0] + "=[hidden]")
        else:
            out.append(a)
        hide = bool(SECRET.search(a)) and a.startswith("-") and "=" not in a
    text = show(" ".join(out))
    return text if len(text) <= 100 else text[:97] + "..."


def live(item):
    if item.get("running"):
        return f"running (pid {item['pid']})" if item.get("pid") else "running"
    if item.get("loaded"):
        return "loaded, not running" if item.get("running") is False else "loaded"
    if not item.get("domain") and item["kind"] != "login app":
        return "running state not checked"
    if item.get("loaded") is None and item["kind"] != "login app":
        return "running state unknown"
    return "not running" if item["kind"] == "login app" else "not loaded"


def print_item(item):
    if not item.get("label"):
        print(f"  {tilde(item['path'])}\n      {item['problem']}")
        return
    name = item.get("name")
    title = show(item["label"]) + (f'  "{show(name)}"' if name and name != item["label"] else "")
    print(f"  {title}")
    print(f"      {item['state']}, {live(item)}. Starts: {item.get('when') or 'unknown'}")
    if item.get("program"):
        line = tilde(item["program"])
        if item["args"]:
            line += " " + arguments(item["args"])
        print(f"      runs {line}")
    vendor = show(item.get("vendor") or "unknown")
    if vendor == "Unknown Developer":
        vendor = "unknown"
    if item["script"] and item["signature"] == "apple":
        vendor = "unknown"
    owner = f"      vendor {vendor}"
    if item.get("app") and item["app"] != item.get("program"):
        owner += f", part of {tilde(item['app'])}"
    print(owner)
    if item.get("managed"):
        print("      ! managed by your organization")
    if item["sensitive"]:
        print(f"      ! may be {' / '.join(item['sensitive'])}")
    for flag in item["flags"]:
        print(f"      ? {flag}")


def matches(item, words):
    text = " ".join(str(item.get(k) or "") for k in ("label", "name", "vendor", "program", "app", "path",
                                                     "script")).lower()
    return any(w.lower() in text for w in words)


def report(result, words=(), flagged=False):
    items = result["items"]
    shown = [i for i in items if (not words or matches(i, words)) and (not flagged or i.get("flags"))]
    counts = ", ".join(f"{n} {k}{'s' * (n > 1)}" for k, _ in GROUPS
                       for n in [sum(i["kind"] == k for i in items)] if n)
    print(f"{len(items)} items: {counts or 'none'}")
    print(f"{sum(bool(i.get('running')) for i in items)} running now, "
          f"{sum(i.get('presence') == 'missing' for i in items)} with a missing program")
    if len(shown) < len(items):
        print(f"Showing {len(shown)}.")
    if result["enrolled"]:
        print("This Mac is managed by an organization (MDM). It may require or restore some items.")
    if result["unread"]:
        print("\nNOT READ, so this list is incomplete:")
        for what in result["unread"]:
            print(f"  {what}")
    for kind, title in GROUPS:
        group = [i for i in shown if i["kind"] == kind]
        if group:
            print(f"\n{title}")
            for item in sorted(group, key=lambda i: (i.get("label") is None, str(i.get("label")).lower())):
                print_item(item)
    print("\nNot covered: macOS's own jobs, other users' items, cron, system and browser extensions.")


def main():
    setup_output()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("words", nargs="*", metavar="WORD")
    p.add_argument("--flagged", action="store_true", help="only items with something worth asking about")
    p.add_argument("--sfltool", action="store_true", help="if the database is unreadable, ask sfltool "
                                                          "(shows a password dialog)")
    p.add_argument("--system-events", action="store_true", help="also ask System Events for login items "
                                                                "(may show a permission dialog)")
    p.add_argument("--json", action="store_true", help="print the raw result instead; arguments are not masked")
    args = p.parse_args()
    if sys.platform != "darwin":
        sys.exit("This only works on macOS.")
    result = collect(args.sfltool, args.system_events)
    if args.json:
        json.dump(result, sys.stdout, indent=1, default=str)
        print()
    else:
        report(result, args.words, args.flagged)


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
