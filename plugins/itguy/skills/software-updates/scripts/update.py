#!/usr/bin/env python3
"""Update exactly the items named in a list, after confirmation.

  update.py preview LIST               check the list, show the commands and their effects, freeze a plan
  update.py apply PLAN --confirm ID    carry out a previewed plan, then check what happened
  update.py run LIST                   preview, ask at the terminal, then apply

LIST has one id per line as printed by check.py, such as brew:ripgrep, cask:raycast, macos:LABEL or
mas:ID. Blank lines and # comments are ignored. There is no way to say "everything".

Only Homebrew updates are run from here. For macOS, the App Store, and anything needing a password or a
restart, the command or place to click is printed for the user.
"""

import argparse
import hashlib
import json
import re
import shlex
import signal
import subprocess
import sys

import update_common as c

LABELS = {"brew": "--formula", "cask": "--cask"}
NAME = re.compile(r"[a-z0-9][a-z0-9@+._-]*(/[a-z0-9@+._-]+){0,2}", re.I)


def upgrade_command(brew, kind, names, *flags):
    """Always names the packages: `brew upgrade` alone would upgrade everything."""
    if not names or not all(NAME.fullmatch(n) for n in names):
        raise ValueError("refusing to run brew upgrade without valid package names")
    return [brew, "upgrade", *flags, LABELS[kind], *names]


def read_list(source):
    seen = {}
    with open(source, encoding="utf-8") as f:
        for line in f:
            line = re.sub(r"(^|\s)#.*", "", line).strip()
            if line:
                seen[line] = None
    return list(seen)


# What Homebrew says it would do

def parse_dry_run(text):
    """([[role, name, old, new]], notes). Role: requested, dependency or dependent; old is "" for a new
    install. Raises ValueError if a section does not hold as many packages as its heading says."""
    effects, notes, section = [], [], None

    def close():
        if section and section["left"]:
            raise ValueError(f"could not read all of: {section['title']}")

    for line in text.splitlines():
        heading = re.match(r"==> (.*)", line)
        if heading:
            close()
            title, section = heading[1], None
            m = re.match(r"Would (?:upgrade|install|reinstall) (\d+) (.*)", title)
            if m:
                role = next((r for w, r in (("dependenc", "dependency"), ("dependent", "dependent")) if w in m[2]),
                            "requested")
                section = {"title": title, "role": role, "left": int(m[1])}
            elif not re.match(r"Downloading|Fetching", title):
                notes.append(title)
                section = {"title": title, "role": None, "left": 0}
            continue
        if not section or not line.strip():
            continue
        if section["role"] is None:
            notes.append("  " + line.strip())
            continue
        m = re.match(r"(\S+)\s+(\S.*?)\s+->\s+(\S+)", line)
        words = line.split()
        if m:
            rows = [[section["role"], m[1], m[2], m[3]]]
        elif not section["left"]:
            continue
        elif len(words) == 2 and words[1][0].isdigit():
            rows = [[section["role"], words[0], "", words[1]]]
        else:  # what a cask depends on: just names, all on one line
            rows = [[section["role"], w, "", "?"] for w in words]
        section["left"] = max(0, section["left"] - len(rows))
        effects += rows
    close()
    return effects, notes


def dry_run(brew, kind, names):
    """(effects, notes, error)"""
    code, out, err = c.run(upgrade_command(brew, kind, names, "--dry-run"), 600)
    if code != 0:
        return [], [], "Homebrew's dry run failed: " + c.reason(code, err or out)
    try:
        effects, notes = parse_dry_run(out)
    except ValueError as e:
        return [], [], f"Homebrew's dry run was not understood ({e})"
    unnamed = {c.short(n) for n in names} - {c.short(e[1]) for e in effects}
    if unnamed:
        return [], [], "Homebrew's dry run does not mention " + ", ".join(sorted(unnamed))
    return effects, notes, None


# Preview

def blocked(item, programs):
    """Why this Homebrew item must not be updated now, or None."""
    if item["pinned"]:
        return "pinned; the user can release it with brew unpin"
    for app in item.get("apps", ()):
        pids = c.users_of(app, programs)
        if pids:
            return f"the app is running (pid {pids[0]}); quit it first"
    return None


def in_use_notes(name, programs):
    """Command-line tools and services can be replaced while running, but keep running the old version."""
    folders = [f"{prefix}/{d}/{c.short(name)}" for prefix in ("/opt/homebrew", "/usr/local")
               for d in ("Cellar", "Caskroom")]
    pids = [pid for f in folders for pid in c.users_of(f, programs)]
    if not pids:
        return []
    return [f"{c.short(name)} is running (pid {', '.join(map(str, pids[:3]))}); restart it afterwards"]


def build_plan(source):
    plan = {"items": [], "manual": [], "refused": [], "steps": []}
    wanted = {}
    for raw in read_list(source):
        kind, _, name = raw.partition(":")
        if kind not in ("brew", "cask", "macos", "mas") or not name:
            plan["refused"].append([raw, "not an id from check.py; apps that update themselves are updated in the app"])
        else:
            wanted.setdefault("homebrew" if kind in LABELS else kind, []).append(raw)
    if "homebrew" in wanted:
        preview_brew(plan, wanted["homebrew"])
    if "macos" in wanted:
        preview_macos(plan, wanted["macos"])
    if "mas" in wanted:
        preview_mas(plan, wanted["mas"])
    plan["id"] = plan_id(plan)
    return plan


def preview_brew(plan, ids):
    brew = c.brew_path()
    try:
        if not brew:
            raise RuntimeError("Homebrew not found")
        outdated, _, _ = c.brew_state(brew)
    except RuntimeError as e:
        plan["refused"] += [[i, str(e)] for i in ids]
        return
    programs = c.running()
    plan["running_checked"] = programs is not None
    chosen = {"brew": [], "cask": []}
    for raw in ids:
        item = outdated.get(raw)
        if not item:
            plan["refused"].append([raw, "Homebrew does not list it as installed and outdated"])
            continue
        reason = blocked(item, programs)
        if reason:
            plan["refused"].append([raw, reason])
        elif item.get("password"):
            plan["manual"].append({
                "id": raw, "why": f"{item['old']} -> {item['new']}; needs a password: {item['password']}",
                "how": [shlex.join(["brew", *upgrade_command(brew, "cask", [item["name"]])[1:]])]})
        else:
            chosen[raw.split(":")[0]].append(item)

    for kind, items in chosen.items():
        if not items:
            continue
        names = [i["name"] for i in items]
        effects, notes, error = dry_run(brew, kind, names)
        if error:
            plan["refused"] += [[i["id"], error] for i in items]
            continue
        for i in items:
            i["notes"] = [n for n in (c.role_note(i["name"], i["change"]),
                                      "major version jump" if i["change"] == "major" else None,
                                      "unclear version change" if i["change"] in ("unknown", "older") else None,
                                      "also updates itself" if i.get("auto_updates") else None) if n]
            plan["items"].append({k: i[k] for k in ("id", "name", "old", "new", "notes")})
        for _, name, _, _ in effects:
            notes += in_use_notes(name, programs)
        plan["steps"].append({"kind": kind, "names": names, "effects": effects, "notes": notes,
                              "command": upgrade_command(brew, kind, names)})


def preview_macos(plan, ids):
    try:
        offered = {i["id"]: i for i in c.macos_updates()}
    except RuntimeError as e:
        plan["refused"] += [[i, str(e)] for i in ids]
        return
    for raw in ids:
        item = offered.get(raw)
        if not item:
            plan["refused"].append([raw, "Apple's list does not offer it"])
            continue
        why = f"{item['name']} {item['new']}; needs a password" + (" and a restart" if item["restart"] else "")
        how = [c.SETTINGS]
        if not item["restart"]:  # with a restart, the Settings app handles sign-in and timing better
            how.append(shlex.join(["sudo", "softwareupdate", "--install", item["id"].split(":", 1)[1]]))
        if item["system"]:
            how.append("First: " + c.last_backup() + " Make sure there is a recent backup.")
        plan["manual"].append({"id": raw, "why": why, "how": how})


def preview_mas(plan, ids):
    try:
        offered = {i["id"]: i for i in c.mas_updates(0)[0]}
    except RuntimeError as e:
        plan["refused"] += [[i, str(e)] for i in ids]
        return
    for raw in ids:
        item = offered.get(raw)
        if item:
            plan["manual"].append({"id": raw, "why": f"{item['name']} {item['old']} -> {item['new']}; may need a password",
                                   "how": ["App Store app > Updates", f"mas upgrade {raw[4:]}"]})
        else:
            plan["refused"].append([raw, "mas does not list it as outdated"])


def plan_id(plan):
    body = json.dumps({k: v for k, v in plan.items() if k != "id"}, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()[:10]


def versions(old, new):
    text = f"{old} -> {new}" if old else "new install" if new == "?" else f"{new} (new install)"
    return c.show(text) + ("  ! major version jump" if old and c.change(old, new) == "major" else "")


def print_plan(plan):
    if plan["items"]:
        print(f"To update ({len(plan['items'])} items):\n")
        for i in plan["items"]:
            print(f"  {c.show(i['id']):<34}  {c.show(i['old'])} -> {c.show(i['new'])}")
            for note in i["notes"]:
                print(f"      ! {c.show(note)}")
    for step in plan["steps"]:
        for role, title in (("dependency", "They need these, which change too"),
                            ("dependent", "These use them, and change too")):
            rows = [e for e in step["effects"] if e[0] == role]
            if rows:
                print(f"\n{title} ({len(rows)}):")
                for _, name, old, new in rows:
                    print(f"  {c.show(name):<34}  {versions(old, new)}")
        if step["notes"]:
            print("\nNotes:")
            for note in step["notes"]:
                print(f"  {c.show(note)}")
    if plan["steps"]:
        print("\nCommands that will run, in this order:\n")
        settings = " ".join(f"{k}={v}" for k, v in c.BREW_ENV.items())
        for step in plan["steps"]:
            print(f"  env {settings} \\\n    {shlex.join(step['command'])}")
        print("\nHomebrew may also reinstall packages that the update breaks; it cannot say so in advance.")
        if not plan.get("running_checked"):
            print("! Could not check which programs are running (lsof is missing or failed).")
    if plan["manual"]:
        print("\nFor the user to do; nothing here will run these:")
        for m in plan["manual"]:
            print(f"  {c.show(m['id'])}: {c.show(m['why'])}")
            for how in m["how"]:
                print(f"      {c.show(how)}")
    if plan["refused"]:
        print("\nWill NOT be updated:")
        for name, why in plan["refused"]:
            print(f"  {c.show(name)}: {c.show(why)}")


# Apply

def stream(argv):
    """Run a command, passing its output on. It gets no terminal, so it cannot ask for a password."""
    print("$ " + shlex.join(argv))
    try:
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             env=c.child_env(), start_new_session=True)
    except OSError as e:
        print(e)
        return None
    try:
        for line in p.stdout:
            print("  " + c.show(line.decode("utf-8", "replace").rstrip("\n")))
    except KeyboardInterrupt:  # let Homebrew stop tidily; its own session did not get the signal
        p.send_signal(signal.SIGINT)
        p.wait()
        raise
    finally:
        p.stdout.close()
    return p.wait()


def installed_versions(brew, kind, names):
    """{name: [versions]}, by short name."""
    _, out, _ = c.run([brew, "list", "--versions", LABELS[kind], *names])  # exits 1 if any is missing
    return {c.short(words[0]): words[1:] for words in map(str.split, out.splitlines()) if words}


def apply_step(brew, step, items):
    """[(status, name, detail)] for one brew command and everything it was expected to change."""
    kind, results = step["kind"], []
    try:
        outdated, _, _ = c.brew_state(brew)
    except RuntimeError as e:
        return [("Skipped", n, str(e)) for n in step["names"]]
    programs, names = c.running(), []
    for name in step["names"]:
        now, planned = outdated.get(f"{kind}:{name}"), items[f"{kind}:{name}"]
        if not now:
            why = "no longer listed as outdated"
        elif now["new"] != planned["new"]:
            why = f"the new version is now {now['new']}, not {planned['new']}; preview again"
        elif now.get("password"):
            why = "now needs a password"
        else:
            why = blocked(now, programs)
        results.append(("Skipped", name, why)) if why else names.append(name)
    if not names:
        return results
    effects, _, error = dry_run(brew, kind, names)
    planned = {tuple(e[1:]) for e in step["effects"]}
    extra = sorted({e[1] for e in effects if tuple(e[1:]) not in planned})
    if error or extra:
        why = error or f"it would now also change {', '.join(extra)}; preview again"
        return results + [("Skipped", n, why) for n in names]

    code = stream(upgrade_command(brew, kind, names))
    # Judge by what is installed now, not by the exit code: one failure does not undo the others
    formulae = [e for e in effects if not (kind == "cask" and e[0] == "requested")]
    now = {"formula": installed_versions(brew, "brew", [e[1] for e in formulae]) if formulae else {},
           "cask": installed_versions(brew, "cask", names) if kind == "cask" else {}}
    seen = set()
    for role, name, old, new in effects:
        if name in seen:
            continue
        seen.add(name)
        have = now["formula" if [role, name, old, new] in formulae else "cask"].get(c.short(name), [])
        label = name if role == "requested" else f"{name} ({role})"
        if new in ("latest", "HEAD"):
            results.append(("Unclear", label, f"has no version number to compare; brew exit code {code}"))
        elif new in have or (new == "?" and have):
            results.append(("Updated", label, f"{old or 'not installed'} -> {new}"))
        else:
            results.append(("FAILED", label, f"has {', '.join(have) or 'no version'}, expected {new}"))
    if code != 0:
        results.append(("FAILED", "brew upgrade", f"exit code {code}; see its messages above"))
    return results


def apply(plan):
    brew = c.brew_path()
    if not brew:
        sys.exit("Homebrew not found. Nothing was updated.")
    items = {i["id"]: i for i in plan["items"]}
    results = []
    for step in plan["steps"]:
        results += apply_step(brew, step, items)
    print("\nResult, checked against what is installed now:")
    for status, name, detail in results:
        print(f"  {status:<8} {c.show(name)}: {c.show(detail)}")
    if plan["manual"]:
        print("\nStill for the user to do: " + ", ".join(c.show(m["id"]) for m in plan["manual"]))
    return 0 if all(r[0] == "Updated" for r in results) else 1


def main():
    c.setup_output()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("preview")
    s.add_argument("list")
    s.add_argument("--plan", help="where to write the plan (default: LIST.plan.json)")
    s = sub.add_parser("apply")
    s.add_argument("plan")
    s.add_argument("--confirm", metavar="ID", required=True, help="plan id printed by preview")
    s = sub.add_parser("run")
    s.add_argument("list")
    args = p.parse_args()

    if args.cmd == "apply":
        with open(args.plan) as f:
            plan = json.load(f)
        if not plan_id(plan) == plan.get("id") == args.confirm:
            sys.exit("The plan does not match the confirmed id. Nothing was updated. Preview again.")
        return apply(plan)

    if args.cmd == "run" and not sys.stdin.isatty():
        sys.exit("'run' asks questions, so it needs a terminal. Use preview, then apply.")
    plan = build_plan(args.list)
    print_plan(plan)
    if not plan["items"]:
        print("\nNothing for this script to update.")
        return 0 if plan["manual"] else 1
    if args.cmd == "preview":
        target = args.plan or args.list + ".plan.json"
        with open(target, "w") as f:
            json.dump(plan, f, indent=1)
        print(f"\nNothing has been updated yet.\nPlan: {target}\nID:   {plan['id']}")
        return 0
    if input("\nRun these commands? Type 'yes' to go ahead: ").strip().lower() == "yes":
        return apply(plan)
    print("Cancelled. Nothing was updated.")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. Run check.py to see what is still out of date.")
        sys.exit(130)
