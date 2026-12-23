"""Reads what starts automatically on a Mac. Nothing here changes anything.
Standard library only, Python 3.9+."""

import glob
import hashlib
import json
import os
import plistlib
import re
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from urllib.parse import unquote, urlparse

HOME = os.path.expanduser("~")
UID = os.getuid()
LAUNCHCTL = "/bin/launchctl"
SETTINGS = "System Settings > General > Login Items & Extensions"

FOLDERS = [  # (kind, folder)
    ("agent", os.path.join(HOME, "Library/LaunchAgents")),
    ("shared agent", "/Library/LaunchAgents"),
    ("daemon", "/Library/LaunchDaemons"),
]
SYSTEM_FOLDERS = ["/System/Library/LaunchAgents", "/System/Library/LaunchDaemons"]
BTM_GLOB = "/private/var/db/com.apple.backgroundtaskmanagement/BackgroundItems-v*.btm"
MANAGED_RULES = "/Library/Managed Preferences/com.apple.servicemanagement.plist"

# Programs that run something else: the thing worth naming is their argument.
INTERPRETERS = re.compile(r"^(sh|bash|zsh|dash|ksh|csh|tcsh|fish|env|open|osascript|node|ruby|perl|java|"
                          r"nice|caffeinate|python[\d.]*)$")

# Matched against label, vendor and program. A hint for a warning, never proof.
SENSITIVE = [
    ("security software", r"sentinel(one|d\b|labs| labs)|crowdstrike|falcond|jamf ?protect|malwarebytes|sophos|"
     r"symantec|norton|mcafee|trellix|bitdefender|kaspersky|\beset\b|carbon ?black|cylance|defender|\bwdav|"
     r"objective-see|lulu|littlesnitch|little snitch|santa\b|1password|bitwarden|lastpass|dashlane|okta|"
     r"yubico|gpgtools|intego|avast|\bavg\b|webroot"),
    ("VPN or network filter", r"vpn|globalprotect|paloaltonetworks|anyconnect|cisco|zscaler|tailscale|"
     r"wireguard|cloudflare|netskope|forti(net|client)|tunnelblick|viscosity|mullvad|umbrella|zerotier"),
    ("backup or sync", r"backup|backblaze|\bbz(serv|bmenu)|crashplan|code42|carbonite|\barq\b|arqagent|superduper|"
     r"carbon ?copy|bombich|dropbox|onedrive|google drive|drivefs|\bbox(sync|\.com)|druva|insync|nextcloud|syncthing"),
    ("device management", r"munki|jamf|mosyle|kandji|\biru\b|addigy|kolide|\bintune|companyportal|workspace ?one|"
     r"\bws1\b|airwatch|omnissa|hexnode|simplemdm|jumpcloud|manageengine|tanium|osquery|fleetdm|\bfleet\b|"
     r"rippling|landesk|ivanti|bigfix"),
]


def run(cmd, timeout=30):
    """(exit code, stdout, stderr). Every program this skill starts goes through here."""
    try:
        r = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired:
        return -1, "", "timed out"
    except OSError as e:
        return -1, "", e.strerror or str(e)
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def show(text):
    """Text made safe to print: control characters are escaped."""
    text = os.fsencode(str(text)).decode("utf-8", "backslashreplace")
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in text)


def tilde(path):
    return show("~" + path[len(HOME):] if path.startswith(HOME + "/") else path)


def setup_output():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")


# --- launchd ---------------------------------------------------------------------------------

def overrides(domain):
    """{label: True if disabled} from launchd's own list, or None if it could not be read."""
    code, out, _ = run([LAUNCHCTL, "print-disabled", domain])
    if code or "disabled services" not in out:
        return None
    return {m[1]: m[2] in ("disabled", "true")
            for m in re.finditer(r'^\s*"(.+)" => (\w+)\s*$', out, re.M)}


def service(target):
    """What launchd holds for one service: {"loaded", "running", "pid", "path"}.

    Whether it is loaded comes from the exit code. The rest is read from text that Apple does not
    promise to keep stable, so anything not recognised is None ("unknown").
    """
    code, out, _ = run([LAUNCHCTL, "print", target])
    if code == 113:  # "Could not find specified service"
        return {"loaded": False, "running": False, "pid": None, "path": None}
    if code:
        return {"loaded": None, "running": None, "pid": None, "path": None}

    def field(name):
        m = re.search(rf"^\t{name} = (.+)$", out, re.M)
        return m and m[1]
    state, path = field("state"), field("path")
    return {"loaded": True, "running": None if state is None else state == "running",
            "pid": int(field("pid") or 0) or None, "path": path if path and path.startswith("/") else None}


def domain_for(kind, plist):
    """The launchd domain a job loads into, or None if this skill does not handle it."""
    if kind == "daemon":
        return "system"
    types = plist.get("LimitLoadToSessionType", "Aqua")
    types = [types] if isinstance(types, str) else list(types)
    if "Aqua" in types:
        return f"gui/{UID}"
    return f"user/{UID}" if "Background" in types else None


# --- what an item runs -----------------------------------------------------------------------

def program_of(plist, base=""):
    """(program, other arguments). Paths can be relative to the app that registered the job."""
    args = [str(a) for a in plist.get("ProgramArguments") or []]
    program = plist.get("Program") or (args[0] if args else None)
    program = str(program or plist.get("BundleProgram") or "")
    if base and "/" in program:
        program = os.path.join(base, program)  # leaves an absolute path as it is
    return program or None, args[1:]


def script_of(program, args):
    """The file an interpreter was asked to run, if that is what this is."""
    if program and INTERPRETERS.match(os.path.basename(program)):
        return next((a for a in args if a.startswith(("/", "~/"))), None)
    return None


def presence(path):
    """'present', 'missing', or 'unknown' when we may not look or its disk is not connected."""
    if not path:
        return "unknown"
    if not os.path.isabs(path):
        dirs = ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]
        return "present" if any(os.path.exists(os.path.join(d, path)) for d in dirs) else "unknown"
    try:
        os.stat(path)
        return "present"
    except (FileNotFoundError, NotADirectoryError):
        parts = path.split("/")
        if parts[1] == "Volumes" and not os.path.exists("/".join(parts[:3])):
            return "unknown"
        return "missing"
    except OSError:
        return "unknown"


def app_of(path):
    """The outermost app holding a program."""
    m = re.match(r"(.+?\.app)(/|$)", path or "")
    return m and m[1]


_signatures = {}


def signature(path):
    """(status, vendor). Status: apple, signed, script, unsigned, unverified or unreadable."""
    if path not in _signatures:
        _signatures[path] = _signature(path)
    return _signatures[path]


def _signature(path):
    code, _, err = run(["/usr/bin/codesign", "-dv", "--verbose=2", path])
    if "not signed at all" in err:
        try:
            with open(path, "rb") as f:
                return ("script" if f.read(2) == b"#!" else "unsigned"), None
        except OSError:
            return "unsigned", None
    if code:
        return "unreadable", None
    authority = re.search(r"^Authority=(.+)$", err, re.M)
    vendor = re.sub(r"^(Developer ID Application|Apple Development|Apple Distribution): | \(\w{10}\)$", "",
                    authority[1]) if authority else None
    if vendor == "Apple Mac OS Application Signing":
        vendor = None  # from the App Store, which replaces the developer's own signature
    # What codesign displays is only a claim; this checks that the code matches it.
    verify = ["/usr/bin/codesign", "--verify", "--ignore-resources"]
    if not run(verify + ["-R=anchor apple", path])[0]:
        return "apple", "Apple"
    if not run(verify + ["-R=anchor apple generic", path])[0]:
        return "signed", vendor
    return "unverified", vendor


def when(plist, agent=True):
    """Plain words for when launchd starts a job."""
    parts, again, keep = [], [], plist.get("KeepAlive", plist.get("OnDemand") is False)
    if keep is True:
        parts.append("always running")
    elif plist.get("RunAtLoad"):
        parts.append("at login" if agent else "when the Mac starts")
    if isinstance(keep, dict) and keep:
        what = {"SuccessfulExit": "restarted if it fails" if keep.get("SuccessfulExit") is False
                else "restarted when it finishes", "Crashed": "restarted if it crashes",
                "PathState": "while certain files exist", "OtherJobEnabled": "depending on another job",
                "NetworkState": "while the network is up"}
        for k in keep:
            (again if k in ("SuccessfulExit", "Crashed") else parts).append(what.get(k, k))
    if plist.get("StartInterval"):
        parts.append(f"every {span(plist['StartInterval'])}")
    if plist.get("StartCalendarInterval"):
        parts.append("on a schedule")
    if plist.get("WatchPaths") or plist.get("QueueDirectories"):
        parts.append("when certain files change")
    if plist.get("StartOnMount"):
        parts.append("when a disk is connected")
    if plist.get("LaunchEvents"):
        parts.append("on a system event, such as a device being connected")
    if plist.get("MachServices") or plist.get("Sockets"):
        parts.append("when another program asks for it")
    parts = parts or ["only when started by another program"]
    return ", ".join(dict.fromkeys(parts + again))


def span(seconds):
    try:
        seconds = int(seconds)
    except (TypeError, ValueError):
        return "interval"
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= size and seconds % size == 0:
            n = seconds // size
            return unit if n == 1 else f"{n} {unit}s"
    return str(timedelta(seconds=seconds)) if seconds >= 60 else f"{seconds} seconds"


# --- login items and background items --------------------------------------------------------

def user_uuid():
    out = run(["/usr/bin/dsmemberutil", "getuuid", "-u", str(UID)])[1].strip()
    return out.upper() or None


def unarchive(data):
    """Plain Python values from an NSKeyedArchiver plist."""
    objects = data["$objects"]

    def value(x, depth=0):
        if depth > 12:
            return None
        if isinstance(x, plistlib.UID):
            return value(objects[x.data], depth + 1)
        if isinstance(x, list):
            return [value(v, depth + 1) for v in x]
        if isinstance(x, dict):
            if "NS.keys" in x:
                return {str(value(k, depth + 1)): value(v, depth + 1)
                        for k, v in zip(x["NS.keys"], x["NS.objects"])}
            if "NS.objects" in x:
                return [value(v, depth + 1) for v in x["NS.objects"]]
            if "NS.relative" in x:
                return value(x["NS.relative"], depth + 1)
            return {k: value(v, depth + 1) for k, v in x.items() if k != "$class"}
        return None if x == "$null" else x
    return value(data["$top"]["store"])


def btm_from_file():
    """(records by user UUID, None) or (None, why not). Never prompts: macOS either allows
    the read or refuses it."""
    files = sorted(glob.glob(BTM_GLOB), key=lambda p: int(re.search(r"v(\d+)", os.path.basename(p))[1]))
    if not files:
        return None, "the background items database was not found (needs macOS 13 or later)"
    try:
        with open(files[-1], "rb") as f:
            store = unarchive(plistlib.load(f))
        users = {}
        for uuid, records in store["itemsByUserIdentifier"].items():
            users[uuid.upper()] = [{
                "name": r.get("name"), "vendor": r.get("developerName"), "type": int(r["type"]),
                "flags": int(r.get("flags") or 0), "disposition": int(r["disposition"]),
                "id": r["identifier"], "url": r.get("url"), "parent": r.get("container"),
                "program": r.get("executablePath")} for r in records]
        return users, None
    except PermissionError:
        return None, "macOS refused access to the background items database"
    except Exception as e:  # private format: any surprise means "could not read", not a crash
        return None, f"the background items database has an unfamiliar format ({type(e).__name__})"


def btm_from_sfltool():
    """The same records from Apple's tool. Shows an administrator password dialog."""
    code, out, err = run(["/usr/bin/sfltool", "dumpbtm"], timeout=180)
    users = parse_sfltool(out) if not code else {}
    if not users:
        return None, f"sfltool dumpbtm gave nothing usable: {(err or out).strip()[:120] or 'no output'}"
    return users, None


def parse_sfltool(text):
    users, record = {}, None
    records = []

    def number(value):
        m = re.search(r"\((0x[0-9a-f]+)\)\s*$", value or "", re.I)
        return int(m[1], 16) if m else 0
    for line in text.splitlines():
        m = re.match(r"\s*Records for UID \S+ : (\S+)", line)
        if m:
            records = users.setdefault(m[1].upper(), [])
            record = None
        elif re.match(r"\s*#\d+:\s*$", line):
            record = {}
            records.append(record)
        elif record is not None:
            m = re.match(r"\s*([A-Z][A-Za-z /]+?):\s(.*)$", line)
            if m:
                record.setdefault(m[1], None if m[2].strip() in ("(null)", "") else m[2].strip())
    for uuid, raw in users.items():
        users[uuid] = [{
            "name": r.get("Name"), "vendor": r.get("Developer Name"), "type": number(r.get("Type")),
            "flags": number(r.get("Flags")), "disposition": number(r.get("Disposition")),
            "id": r["Identifier"], "url": r.get("URL"), "parent": r.get("Parent Identifier"),
            "program": r.get("Executable Path")} for r in raw if r.get("Identifier")]
    return users


def url_path(url):
    if not url:
        return None
    parsed = urlparse(url)
    return unquote(parsed.path).rstrip("/") or None


# Bits in a record's type, disposition and flags, as `sfltool dumpbtm` names them
APP, LOGIN_ITEM, AGENT, DAEMON, LEGACY = 0x2, 0x4, 0x8, 0x10, 0x10000
ENABLED, ALLOWED = 0x1, 0x2
MANAGED = 0x8

ROOT_UUIDS = ("FFFFEEEE-DDDD-CCCC-BBBB-AAAAFFFFFFFE", "FFFFEEEE-DDDD-CCCC-BBBB-AAAA00000000")


def background_items(users, uuid):
    """(items registered by apps, {plist path: record} for plain launchd jobs)."""
    items, legacy, seen = [], {}, set()
    for owner in (uuid, *ROOT_UUIDS):
        records = users.get(owner, [])
        by_id = {r["id"]: r for r in records}
        for r in records:
            path = url_path(r["url"])
            parent = by_id.get(r["parent"])
            base = url_path(parent["url"]) if parent else None
            if r["type"] & LEGACY:
                if path:
                    legacy.setdefault(path, {**r, "app": base})
                continue
            if not r["type"] & (APP | LOGIN_ITEM | AGENT | DAEMON) or (r["type"], r["id"]) in seen:
                continue
            on = r["disposition"] & (ENABLED | ALLOWED)
            if r["type"] & APP and not on & ENABLED:
                continue  # known only as the owner of something else
            seen.add((r["type"], r["id"]))
            if path and not path.startswith("/"):
                path = os.path.join(base, path) if base else None
            kind = ("login app" if r["type"] & APP else "login helper" if r["type"] & LOGIN_ITEM
                    else "app agent" if r["type"] & AGENT else "app daemon")
            label = r["id"].split(".", 1)[-1]
            plist = read_plist(path)[0] if kind in ("app agent", "app daemon") else None
            program, args = program_of(plist, base or "") if plist else (path, [])
            if plist is None and kind in ("app agent", "app daemon"):
                rel = r["program"]
                program = os.path.join(base, rel) if rel and base else rel
            items.append({
                "kind": kind, "label": label, "name": r["name"], "path": path, "program": program,
                "args": args, "app": base or app_of(path), "vendor": r["vendor"],
                "when": when(plist, kind == "app agent") if plist else "at login" if "login" in kind else "unknown",
                "state": "on" if on == ENABLED | ALLOWED else
                         "switched off in System Settings" if on & ENABLED else "off",
                "managed": bool(r["flags"] & MANAGED),
                "domain": "system" if kind == "app daemon" else f"gui/{UID}"})
    return items, legacy


def login_items_from_system_events():
    """[(name, path)] through System Events. macOS may ask to allow controlling System Events."""
    script = ('const i = Application("System Events").loginItems; '
              'JSON.stringify(i().map(x => [x.name(), x.path()]))')
    code, out, err = run(["/usr/bin/osascript", "-l", "JavaScript", "-e", script], timeout=180)
    try:
        return [(n, p) for n, p in json.loads(out)], None
    except (ValueError, TypeError):
        return None, f"System Events did not answer: {err.strip()[:120] or f'exit code {code}'}"


# --- the scan --------------------------------------------------------------------------------

def read_plist(path):
    """(contents, error)."""
    try:
        with open(path, "rb") as f:
            data = plistlib.load(f)
        return (data, None) if isinstance(data, dict) else (None, "not a dictionary")
    except (OSError, TypeError) as e:
        return None, getattr(e, "strerror", None) or "no file"
    except Exception:  # malformed plists raise many types
        return None, "not a valid plist"


def digest(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def file_problem(path, kind):
    """launchd ignores jobs whose file has the wrong owner or can be edited by others."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    if st.st_uid != (UID if kind == "agent" else 0):
        return "its file has the wrong owner, so launchd should refuse to load it"
    if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        return "its file can be changed by other users, so launchd should refuse to load it"
    return None


def system_labels():
    """Labels of macOS's own jobs that do not start with com.apple."""
    found = set()
    for folder in SYSTEM_FOLDERS:
        for path in glob.glob(os.path.join(folder, "*.plist")):
            if not os.path.basename(path).startswith("com.apple."):
                found.add((read_plist(path)[0] or {}).get("Label"))
    return found - {None}


def launchd_items(notes):
    items, disabled = [], {}
    for kind, folder in FOLDERS:
        try:
            names = sorted(n for n in os.listdir(folder) if n.endswith(".plist"))
        except FileNotFoundError:
            continue
        except OSError as e:
            notes.append(f"{tilde(folder)}: {e.strerror}")
            continue
        for name in names:
            path = os.path.join(folder, name)
            plist, error = read_plist(path)
            label = (plist or {}).get("Label")
            if error or not isinstance(label, str) or not label:
                items.append({"kind": kind, "label": None, "path": path, "domain": None, "state": "inert",
                              "problem": error or "names no job (an empty placeholder)"})
                continue
            domain = domain_for(kind, plist)
            if domain and domain not in disabled:
                disabled[domain] = overrides(domain)
                if disabled[domain] is None:
                    notes.append(f"launchd's list of disabled jobs for {domain}")
            override = (disabled.get(domain) or {}).get(label)
            off = plist.get("Disabled") is True if override is None else override
            program, args = program_of(plist)
            items.append({
                "kind": kind, "label": label, "path": path, "domain": domain, "program": program, "args": args,
                "app": app_of(program),
                "when": when(plist, kind != "daemon") if domain else "at the login window",
                "override": override, 
                "problem": "; ".join(filter(None, (None if program else "names no program, so it cannot run",
                                                   file_problem(path, kind)))),
                "state": "unknown" if domain and disabled[domain] is None else "disabled" if off else "enabled"})
    return items


def sensitive(item):
    text = " ".join(tilde(str(item.get(k) or "")) for k in ("label", "vendor", "program", "script", "name", "app"))
    return [name for name, pattern in SENSITIVE if re.search(pattern, text, re.I)]


def add_evidence(item):
    """Fill in vendor, live state and flags."""
    item.setdefault("args", [])
    program = item.get("program")
    item["script"] = script_of(program, item["args"])
    subject = item["script"] or program
    item["presence"] = presence(os.path.expanduser(subject) if subject else None)
    item["signature"], signer = (signature(subject) if item["presence"] == "present" and os.path.isabs(subject)
                                 else ("unknown", None))
    item["vendor"] = signer or item.get("vendor")
    if item["kind"] != "login app" and item.get("domain") and item.get("label"):
        item.update({k: v for k, v in service(f"{item['domain']}/{item['label']}").items() if k != "path"})
    item["sensitive"] = sensitive(item)

    flags = [item["problem"]] if item.get("problem") else []
    if item["presence"] == "missing":
        flags.append("ORPHAN? the program is missing")
    elif "/.Trash/" in (subject or ""):
        flags.append("the program is in the Trash")
    if item["signature"] == "unsigned":
        flags.append("a program with no signature")
    elif item["signature"] == "script":
        flags.append("a script, so it has no signature; read it to see what it does")
    elif item["signature"] == "unverified":
        flags.append("signed only locally, or its signature does not check out")
    if str(item.get("label")).startswith("com.apple.") and item["signature"] not in ("apple", "unknown", "unreadable"):
        flags.append("uses an Apple name, but is not signed by Apple")
    item["flags"] = flags
    return item


def managed_match(item, rules):
    label = item.get("label") or ""
    return any((r.get("RuleType") == "Label" and r.get("RuleValue") == label)
               or (r.get("RuleType") == "LabelPrefix" and label.startswith(r.get("RuleValue") or "\0"))
               for r in rules if isinstance(r, dict))


def collect(sfltool=False, system_events=False):
    """{"items": [...], "unread": [what could not be read], "enrolled": True/False/None}"""
    unread = []
    items = launchd_items(unread)
    if run([LAUNCHCTL, "print", f"gui/{UID}"])[0]:
        unread.append("which agents are running (no desktop session for this user, for example over SSH)")

    users, why = btm_from_file()
    if users is None and sfltool:
        users, why = btm_from_sfltool()
    uuid = user_uuid()
    if users is not None and uuid not in users:
        users, why = None, "the background items database has no entry for this user"
    if users is None:
        unread.append(f"login items and background items registered by apps: {why}")
    else:
        extra, legacy = background_items(users, uuid)
        rules = (read_plist(MANAGED_RULES)[0] or {}).get("Rules") or []
        for item in items:
            record = legacy.get(item["path"])
            if record:
                item["vendor"] = record["vendor"]
                item["app"] = item["app"] or record["app"]
                item["managed"] = bool(record["flags"] & MANAGED)
                if not record["disposition"] & ALLOWED and item["state"] == "enabled":
                    item["state"] = "switched off in System Settings"
            item["managed"] = item.get("managed") or managed_match(item, rules)
        items += extra
    if system_events:
        found, error = login_items_from_system_events()
        if error:
            unread.append(f"login items through System Events: {error}")
        known = {i["path"] for i in items if i["kind"] == "login app"}
        items += [{"kind": "login app", "label": name, "name": name, "path": path, "program": path,
                   "app": path, "when": "at login", "state": "on", "domain": None}
                  for name, path in found or () if path not in known]

    processes = run(["/bin/ps", "-axo", "comm="])[1]
    with ThreadPoolExecutor(8) as pool:
        items = list(pool.map(add_evidence, items))
    for item in items:
        if item["kind"] == "login app" and item["path"]:
            item["running"] = item["path"] + "/" in processes
    enrollment = run(["/usr/bin/profiles", "status", "-type", "enrollment"])[1]
    m = re.search(r"MDM enrollment: (Yes|No)", enrollment)
    return {"items": items, "unread": unread, "enrolled": m and m[1] == "Yes"}
