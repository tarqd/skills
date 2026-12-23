#!/usr/bin/env python3
"""Disable exactly the startup items named in a list, after confirmation, and undo it later.

  disable.py preview LIST           check the list, show what would change, freeze a plan
  disable.py apply PLAN --mode MODE --confirm ID
                                    carry out a previewed plan (MODE: now or next-login)
  disable.py history                changes made so far, and how each item stands today
  disable.py restore RECORD         show what undoing a change would do
  disable.py restore RECORD --confirm ID
                                    undo it
  disable.py run LIST               preview, ask at the terminal, then apply

LIST has one item per line: the path of its .plist file, or its label. Blank lines and # comments
are ignored, and wildcards are not expanded. Files are never edited, moved or deleted. Commands
that need administrator rights are printed for you to run, never run from here.
"""

import argparse
import hashlib
import json
import os
import shlex
import sys
import time

import startup_common as sc
from startup_common import HOME, LAUNCHCTL, SETTINGS, UID, run, setup_output, show, tilde

RECORDS = os.path.join(HOME, "Library/Application Support/itguy/startup-items")
STOP_WAIT = 25  # seconds; launchd gives a job 20 to quit unless its file says otherwise


def commands(item, action):
    """The launchctl commands for one item, each as an argument list."""
    target = f"{item['domain']}/{item['label']}"
    return {"disable": [LAUNCHCTL, "disable", target], "stop": [LAUNCHCTL, "bootout", target],
            "enable": [LAUNCHCTL, "enable", target],
            "start": [LAUNCHCTL, "bootstrap", item["domain"], item["path"]]}[action]


def printable(item, action):
    return ("sudo " if item["admin"] else "") + " ".join(shlex.quote(a) for a in commands(item, action))


def read_list(source):
    with open(source, encoding="utf-8", errors="surrogateescape") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                yield line


def find(entry, items):
    """The one item an entry names. Raises ValueError with the reason if there is not exactly one."""
    path = os.path.expanduser(entry)
    if os.path.isabs(path):
        found = [i for i in items if i.get("path") and os.path.normpath(path) == i["path"]]
    else:
        found = [i for i in items if i.get("label") == entry]
    if not found:
        raise ValueError("no such startup item")
    if len(found) > 1:
        raise ValueError("more than one item has this label; use the path instead")
    return found[0]


def refusal(item, items, system):
    """Why this item must not be disabled from here, or None."""
    label = item.get("label")
    if not label:
        return f"{item['problem']}, so there is nothing to disable"
    if label.startswith("com.apple.") or label in system:
        # Checked by label, because launchd would act on Apple's job of that name
        return "belongs to macOS, or uses the name of something that does"
    if item["kind"] not in ("agent", "shared agent", "daemon"):
        return f"switch it off in the app's own settings, or in {SETTINGS}"
    if "/" in label or not label.isprintable():
        return "its label cannot be used safely in a command"
    if not item["domain"]:
        return "runs only at the login window, which this script does not handle"
    if item["state"] == "disabled":
        return "already disabled" + ("; it stops at the next login or restart" if item.get("loaded") else "")
    if item["state"].startswith("switched off"):
        return "already switched off in System Settings"
    if item["state"] == "unknown":
        return "could not tell whether it is enabled"
    if sum(i.get("label") == label and i.get("domain") == item["domain"] for i in items) > 1:
        return "another item uses the same label, so launchd cannot tell them apart"
    loaded = sc.service(f"{item['domain']}/{label}")
    if loaded["path"] and os.path.realpath(loaded["path"]) != os.path.realpath(item["path"]):
        return f"launchd loaded this label from another file: {loaded['path']}"
    return None


def warnings(item):
    notes = []
    if item.get("managed"):
        notes.append("managed by your organization: ask IT first. It may be required and may come back")
    for what in item.get("sensitive") or ():
        notes.append(f"may be {what}: disabling it can leave this Mac or your data unprotected, "
                     "or break work access")
    if item["kind"] == "shared agent":
        notes.append("installed for every user; this disables it for your account only")
    if item["label"].startswith("homebrew.mxcl."):
        notes.append(f"a Homebrew service: 'brew services stop {item['label'][14:]}' is the usual way")
    return notes


def plan_id(plan):
    body = json.dumps({k: plan[k] for k in ("uid", "items", "refused")}, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()[:10]


def build_plan(source):
    result = sc.collect()
    items, system = result["items"], sc.system_labels()
    chosen, refused, seen = [], [], set()
    for entry in read_list(source):
        try:
            item = find(entry, items)
            reason = refusal(item, items, system)
            checksum = None if reason else sc.digest(item["path"])
        except (OSError, ValueError) as e:
            reason = str(e)
        if reason:
            refused.append([entry, reason])
            continue
        if item["path"] in seen:
            continue
        seen.add(item["path"])
        chosen.append({"label": item["label"], "path": item["path"], "domain": item["domain"],
                       "kind": item["kind"], "admin": item["domain"] == "system", "sha256": checksum,
                       "loaded": item.get("loaded"), "running": item.get("running"),
                       "when": item["when"], "program": item["program"], "notes": warnings(item)})
    plan = {"uid": UID, "items": chosen, "refused": refused}
    plan["id"] = plan_id(plan)
    return plan


def print_plan(plan):
    for admin, title in ((False, "To disable"), (True, "Needs administrator rights: YOU run these commands")):
        group = [i for i in plan["items"] if i["admin"] == admin]
        if not group:
            continue
        print(f"{title} ({len(group)} items):\n")
        for i in group:
            state = "running now" if i["running"] else "loaded, not running" if i["loaded"] else \
                "not loaded" if i["loaded"] is False else "running state unknown"
            print(f"  {show(i['label'])}  ({state}; starts: {i['when']})\n      file {tilde(i['path'])}")
            for note in i["notes"]:
                print(f"      ! {note}")
            print(f"      $ {show(printable(i, 'disable'))}")
            if i["loaded"] is not False:
                print(f"      $ {show(printable(i, 'stop'))}   (mode 'now' only)")
        print()
    if plan["refused"]:
        print("Will NOT be touched:")
        for entry, reason in plan["refused"]:
            print(f"  {show(entry)}: {show(reason)}")
        print()
    if plan["items"]:
        print("Mode 'next-login' keeps what is running until you next log in or restart.\n"
              "Mode 'now' also stops it. Both can be undone, and no file is changed or deleted.")


def save(record):
    """Written before each change, so an interrupted run can still be undone."""
    target = record["file"]
    os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
    with open(target + ".tmp", "w") as f:
        json.dump(record, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(target + ".tmp", target)


def changed(item):
    """Why an item no longer matches what was approved, or None."""
    try:
        if sc.digest(item["path"]) != item["sha256"]:
            return "its file changed since the preview"
    except OSError:
        return "its file is gone or unreadable"
    if item["label"].startswith("com.apple."):
        return "belongs to macOS"
    if item["domain"] == "system" and not item["admin"]:
        return "needs administrator rights"
    now = sc.service(f"{item['domain']}/{item['label']}")
    if now["path"] and os.path.realpath(now["path"]) != os.path.realpath(item["path"]):
        return "launchd now has another file loaded under this label"
    disabled = sc.overrides(item["domain"])
    if disabled is None:
        return "could not read launchd's list of disabled jobs"
    if disabled.get(item["label"]):
        return "already disabled"
    return None


def problem(result):
    code, out, err = result
    return None if code == 0 else (err or out).strip().replace("\n", " ") or f"exit code {code}"


def wait_until_gone(target):
    deadline = time.monotonic() + STOP_WAIT
    while True:
        state = sc.service(target)["loaded"]
        if state is not True or time.monotonic() >= deadline:
            return state is False
        time.sleep(0.5)


def apply(plan, mode):
    name = f"{time.strftime('%Y%m%d-%H%M%S')}-{plan['id']}"
    record = {"id": plan["id"], "uid": plan["uid"], "mode": mode, "when": time.strftime("%Y-%m-%d %H:%M:%S"),
              "file": os.path.join(RECORDS, name + ".json"), "items": []}
    done, problems, manual = 0, 0, []
    for item in plan["items"]:
        reason = changed(item)
        if reason:
            problems += 1
            print(f"Skipped   {show(item['label'])}: {show(reason)}")
            continue
        target = f"{item['domain']}/{item['label']}"
        entry = {**item, "disable_tried": True, "stop_tried": False, "restored": False}
        record["items"].append(entry)
        if item["admin"]:
            entry["stop_tried"] = mode == "now" and item["loaded"] is not False
            save(record)
            manual.append(entry)
            continue
        save(record)
        error = problem(run(commands(item, "disable")))
        if not error and not (sc.overrides(item["domain"]) or {}).get(item["label"]):
            error = "launchd did not record it as disabled"
        if error:
            problems += 1
            print(f"FAILED    {show(item['label'])}: {show(error)}")
            continue
        if mode == "now" and sc.service(target)["loaded"] is not False:
            entry["stop_tried"] = True
            save(record)
            error = problem(run(commands(item, "stop"), timeout=60))
            if not wait_until_gone(target):  # bootout can report an error and still finish
                problems += 1
                print(f"Disabled  {show(item['label'])}, but it did not stop: {show(error or 'still loaded')}. "
                      "It will not start at the next login.")
                continue
            print(f"Disabled  {show(item['label'])} and stopped it")
        else:
            print(f"Disabled  {show(item['label'])}" + ("" if mode == "now" else " from the next login"))
        done += 1
    print(f"\nDisabled {done} of {len(plan['items'])} items.")
    if manual:
        print(f"\n{len(manual)} need administrator rights. Run these yourself in a terminal:\n")
        for entry in manual:
            print(f"  {show(printable(entry, 'disable'))}")
            if entry["stop_tried"]:
                print(f"  {show(printable(entry, 'stop'))}")
    if record["items"]:
        print(f"\nRecord:  {record['file']}\nTo undo: {sys.executable} {shlex.quote(os.path.abspath(__file__))} "
              f"restore {shlex.quote(record['file'])}")
    return 1 if problems else 0


def load_record(path):
    with open(path) as f:
        record = json.load(f)
    record["file"] = os.path.abspath(path)
    if record["uid"] != UID:
        sys.exit("This record belongs to another user.")
    for item in record["items"]:
        # Records are plain files, so do not let an edited one reach further than a scan could
        folders = dict(sc.FOLDERS)
        if (item["label"].startswith("com.apple.") or "/" in item["label"]
                or os.path.dirname(item["path"]) != folders.get(item["kind"])
                or item["domain"] not in ({"system"} if item["kind"] == "daemon" else {f"gui/{UID}", f"user/{UID}"})):
            sys.exit(f"The record has an entry this script would not have written: {show(item['label'])}")
        item["admin"] = item["domain"] == "system"
    return record


def restore(record, confirm):
    items = [i for i in record["items"] if not i["restored"]]
    if not items:
        print("Everything in this record has already been restored.")
        return 0
    if confirm and confirm != record["id"]:
        sys.exit("The id does not match this record. Nothing was changed.")
    problems, manual = 0, []
    if not confirm:
        print(f"To restore ({len(items)} items):\n")
    for item in items:
        target, label = f"{item['domain']}/{item['label']}", show(item["label"])
        try:
            note = None if sc.digest(item["path"]) == item["sha256"] else \
                "its file changed since it was disabled, for example in an update"
            gone = False
        except OSError:
            note, gone = "its file is gone, so it can be enabled but not started", True
        steps = ["enable"]
        if item["stop_tried"] and not gone and sc.service(target)["loaded"] is not True:
            steps.append("start")
        if not confirm:
            print(f"  {label}" + (f"\n      ! {note}" if note else ""))
            for step in steps:
                print(f"      $ {show(printable(item, step))}")
            continue
        if item["admin"]:
            manual += [printable(item, s) for s in steps]
            continue
        error = problem(run(commands(item, "enable")))
        if not error:
            known = sc.overrides(item["domain"])
            if known is None or known.get(item["label"]):
                error = "could not confirm that launchd enabled it"
        if error:
            problems += 1
            print(f"FAILED    {label}: {show(error)}")
            continue
        item["restored"] = True
        save(record)
        if "start" in steps:
            error = problem(run(commands(item, "start")))
            if sc.service(target)["loaded"] is not True:
                problems += 1
                print(f"Enabled   {label}, but it did not start: {show(error or 'not loaded')}. "
                      "It should start at the next login.")
                continue
        print(f"Restored  {label}" + (f" ({note})" if note else ""))
    if manual:
        print("\nThese need administrator rights. Run them yourself in a terminal:\n")
        for line in manual:
            print(f"  {show(line)}")
    if not confirm:
        print(f"\nNothing has been changed yet.\nID:   {record['id']}")
    return 1 if problems else 0


def history():
    try:
        names = sorted(n for n in os.listdir(RECORDS) if n.endswith(".json"))
    except FileNotFoundError:
        names = []
    if not names:
        print("No changes recorded.")
    states = {}
    for name in names:
        record = load_record(os.path.join(RECORDS, name))
        print(f"{record['when']}  {record['file']}")
        for item in record["items"]:
            if item["domain"] not in states:
                states[item["domain"]] = sc.overrides(item["domain"])
            known = states[item["domain"]]
            now = "unknown" if known is None else "disabled" if known.get(item["label"]) else "enabled"
            print(f"  {show(item['label'])}: {now} today" + (", restored" if item["restored"] else ""))
    return 0


def main():
    setup_output()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("preview")
    s.add_argument("list")
    s.add_argument("--plan", help="where to write the plan (default: LIST.plan.json)")
    s = sub.add_parser("apply")
    s.add_argument("plan")
    s.add_argument("--mode", choices=("now", "next-login"), required=True)
    s.add_argument("--confirm", metavar="ID", required=True, help="plan id printed by preview")
    sub.add_parser("history")
    s = sub.add_parser("restore")
    s.add_argument("record")
    s.add_argument("--confirm", metavar="ID", help="record id printed by restore without --confirm")
    s = sub.add_parser("run")
    s.add_argument("list")
    args = p.parse_args()
    if sys.platform != "darwin":
        sys.exit("This only works on macOS.")
    if os.geteuid() == 0:
        sys.exit("Run this as yourself, without sudo. It prints any command that needs administrator rights.")

    if args.cmd == "history":
        return history()
    if args.cmd == "restore":
        return restore(load_record(args.record), args.confirm)
    if args.cmd == "apply":
        with open(args.plan) as f:
            plan = json.load(f)
        if not plan_id(plan) == plan["id"] == args.confirm or plan["uid"] != UID:
            sys.exit("The plan does not match the confirmed id. Nothing was changed. Preview again.")
        return apply(plan, args.mode)

    if args.cmd == "run" and not sys.stdin.isatty():
        sys.exit("'run' asks questions, so it needs a terminal. Use preview, then apply.")
    plan = build_plan(args.list)
    print_plan(plan)
    if not plan["items"]:
        print("Nothing to disable.")
        return 1
    if args.cmd == "preview":
        target = args.plan or args.list + ".plan.json"
        with open(target, "w") as f:
            json.dump(plan, f, indent=1)
        print(f"\nNothing has been changed yet.\nPlan: {target}\nID:   {plan['id']}")
        return 0
    answer = input("\nDisable and stop [n]ow, disable from next [l]ogin, or [c]ancel? ").strip().lower()
    if answer in ("n", "now"):
        return apply(plan, "now")
    if answer in ("l", "login", "next-login"):
        return apply(plan, "next-login")
    print("Cancelled. Nothing was changed.")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. 'disable.py history' lists anything already changed.")
        sys.exit(130)
