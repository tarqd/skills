"""Helpers shared by check.py and update.py. Standard library only, Python 3.9+.

Nothing here changes installed software. Every external command goes through run().
"""

import datetime
import glob
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys

APP_DIRS = ["/Applications", os.path.expanduser("~/Applications")]
SETTINGS = "System Settings > General > Software Update"
SU_PREFS = "/Library/Preferences/com.apple.SoftwareUpdate.plist"
MANAGED_PREFS = "/Library/Managed Preferences/com.apple.applicationaccess.plist"
MUNKI = "/usr/local/munki/managedsoftwareupdate"
MICROSOFT_AUTOUPDATE = "/Library/Application Support/Microsoft/MAU2.0"

# How Homebrew is always called, so that it does what was previewed and nothing else.
BREW_ENV = {
    "HOMEBREW_NO_AUTO_UPDATE": "1",         # versions stay those the user saw
    "HOMEBREW_NO_INSTALL_CLEANUP": "1",     # no deleting of old versions or other packages' files
    "HOMEBREW_NO_UPGRADE_QUIT_CASKS": "1",  # no quitting of open apps
    "HOMEBREW_NO_SUDO": "1",                # no administrator rights
    "HOMEBREW_NO_ASK": "1",                 # update.py asks instead
}
QUIET_ENV = {"HOMEBREW_NO_ENV_HINTS": "1", "HOMEBREW_NO_COLOR": "1", "HOMEBREW_NO_EMOJI": "1",
             "LC_ALL": "en_US.UTF-8"}

DATABASES = {"postgresql", "postgres", "mysql", "mariadb", "percona-server", "mongodb-community", "redis",
             "valkey", "elasticsearch", "opensearch", "meilisearch", "influxdb", "neo4j", "cassandra",
             "clickhouse", "couchdb", "duckdb", "rabbitmq", "etcd"}
RUNTIMES = {"python", "node", "ruby", "go", "openjdk", "temurin", "zulu", "corretto", "php", "perl", "lua",
            "rust", "deno", "bun", "dotnet", "dotnet-sdk", "erlang", "elixir", "scala", "kotlin", "r", "julia",
            "ghc", "llvm", "gcc"}


def setup_output():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace", line_buffering=True)


def show(text):
    """Text made safe to print: control characters in names are escaped."""
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in str(text))


def child_env():
    env = {**os.environ, **BREW_ENV, **QUIET_ENV}
    env.pop("SUDO_ASKPASS", None)
    return env


def run(argv, timeout=120):
    """(exit code, stdout, stderr). The code is None if the command could not run or finish."""
    try:
        r = subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout, env=child_env())
    except subprocess.TimeoutExpired:
        return None, "", f"no answer after {timeout} seconds"
    except OSError as e:
        return None, "", e.strerror or str(e)
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def reason(code, err):
    """One line saying why a command failed. Prefers the line that names the error."""
    lines = [line.strip() for line in err.splitlines() if line.strip()]
    errors = [line for line in lines if line.startswith("Error:")]
    return show((errors or lines or [f"exit code {code}"])[0])


def tool(name, *extra):
    return shutil.which(name) or next((p for p in extra if os.access(p, os.X_OK)), None)


def brew_path():
    return tool("brew", "/opt/homebrew/bin/brew", "/usr/local/bin/brew")


def read_plist(path):
    try:
        with open(path, "rb") as f:
            data = plistlib.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:  # plistlib raises many kinds for damaged files
        return {}


# Versions

def parse_version(text):
    """Leading dotted numbers as a tuple, or None. Ignores a "v" prefix, Homebrew's _N rebuild
    number and what follows a comma in cask versions."""
    text = re.sub(r"_\d+$", "", str(text).strip().split(",")[0])
    m = re.match(r"v?(\d+(?:[.-]\d+)*)(?![\da-zA-Z])", text)
    if not m:
        return None
    parts = [int(n) for n in re.split(r"[.-]", m[1])]
    return tuple(parts)


def change(old, new):
    """major, routine, rebuild, older or unknown.

    A guess from the numbers alone: many projects do not follow semantic versioning."""
    a, b = parse_version(old), parse_version(new)
    if not a or not b:
        return "unknown"
    width = max(len(a), len(b))
    a, b = (v + (0,) * (width - len(v)) for v in (a, b))
    if b < a:
        return "older"
    if a == b:
        return "rebuild" if re.sub(r"_\d+$", "", old) == re.sub(r"_\d+$", "", new) else "routine"
    if all(1990 <= v[0] <= 2100 or 19900101 <= v[0] <= 21001231 for v in (a, b)):
        return "routine"  # numbered by date, so a new year means nothing
    return "major" if b[0] > a[0] else "routine"


def short(name):
    return name.rsplit("/", 1)[-1]


def role_note(name, kind):
    """Warning for software that other things depend on, or None."""
    base = short(name).split("@")[0]
    if base in DATABASES and kind != "rebuild":
        return "database: read its upgrade notes and back up its data first"
    if base in RUNTIMES and kind == "major":
        return "language or compiler: projects and installed packages may need changes"
    return None


# Running programs

def running():
    """[(program file, pid)] for the user's programs, or None if that cannot be determined."""
    lsof = tool("lsof", "/usr/sbin/lsof")
    if not lsof:
        return None
    _, out, _ = run([lsof, "-w", "-n", "-P", "-d", "txt", "-F", "pn"], 60)  # exits 1 for minor warnings
    found, pid = [], None
    for line in out.splitlines():
        if line[:1] == "p":
            pid = int(line[1:])
        elif line[:1] == "n" and pid is not None:
            found.append((line[1:], pid))  # the program itself comes first, then its libraries
            pid = None
    return found or None


def users_of(folder, programs):
    return sorted(pid for path, pid in programs or () if path.startswith(folder.rstrip("/") + "/"))


# Homebrew

def cask_apps(info):
    """Where a cask puts its .app bundles."""
    apps = []
    for artifact in info.get("artifacts") or []:
        if not isinstance(artifact, dict) or "app" not in artifact:
            continue
        target, value = artifact.get("target"), artifact["app"]
        for part in value if isinstance(value, list) else [value]:
            if not target and isinstance(part, dict):
                target = part.get("target")
        if not target and value:
            target = os.path.basename(str(value[0] if isinstance(value, list) else value))
        if target:
            apps.append(os.path.join("/Applications", os.path.expanduser(target)))
    return apps


def _has_sudo(value):
    if isinstance(value, dict):
        return value.get("sudo") is True or any(_has_sudo(v) for v in value.values())
    return isinstance(value, list) and any(_has_sudo(v) for v in value)


def needs_password(info):
    """Why Homebrew would need administrator rights to upgrade this cask, or None."""
    artifacts = [a for a in info.get("artifacts") or [] if isinstance(a, dict)]
    if any("pkg" in a for a in artifacts):
        return "uses an installer package"
    for artifact in artifacts:
        steps = {k for step in artifact.get("uninstall") or [] if isinstance(step, dict) for k in step}
        if steps & {"pkgutil", "kext", "launchctl", "delete"}:
            return "removes system-level files when it upgrades"
        if _has_sudo(artifact):
            return "runs a script as administrator"
    for app in cask_apps(info):
        if os.path.exists(app) and not os.access(app, os.W_OK):
            return "the app belongs to another account or to root"
    return None


def brew_state(brew):
    """({id: item}, {cask: info}, problems). Raises RuntimeError if Homebrew cannot say what is outdated."""
    # --greedy adds casks that update themselves or have no version number
    code, out, err = run([brew, "outdated", "--json=v2", "--greedy"], 300)
    if code != 0:
        raise RuntimeError("brew outdated failed: " + reason(code, err))
    try:
        outdated = json.loads(out)
        rows = [("brew", r) for r in outdated["formulae"]] + [("cask", r) for r in outdated["casks"]]
        rows = [(k, r["name"], r["installed_versions"], r["current_version"], r) for k, r in rows]
    except (ValueError, KeyError, TypeError):
        raise RuntimeError("could not understand the output of brew outdated") from None

    problems, formulae, casks = [], {}, {}
    code, out, err = run([brew, "info", "--json=v2", "--installed"], 300)
    try:
        if code != 0:
            raise ValueError
        info = json.loads(out)
        formulae = {f["full_name"]: f for f in info["formulae"]}
        casks = {c["token"]: c for c in info["casks"]}
    except (ValueError, KeyError, TypeError):
        problems.append("Details of installed packages are missing, so casks cannot be updated from here.")

    items = {}
    for kind, name, installed, new, row in rows:
        installed = [installed] if isinstance(installed, str) else installed
        details = (casks if kind == "cask" else formulae).get(name, {})
        old = ", ".join(installed) or "?"
        item = {"id": f"{kind}:{name}", "source": "Homebrew", "name": name, "old": old, "new": new,
                "pinned": bool(row.get("pinned")), "notes": []}
        if kind == "cask":
            item["old"] = details.get("bundle_short_version") or old  # the app may have updated itself
            item["auto_updates"] = bool(details.get("auto_updates"))
            item["apps"] = cask_apps(details)
            item["password"] = needs_password(details) if details else "Homebrew gave no details about it"
        else:
            kegs = details.get("installed") or []
            item["dependency"] = bool(kegs) and not any(k.get("installed_on_request", True) for k in kegs)
        item["change"] = change(installed[-1] if kind == "brew" and installed else item["old"], new)
        items[item["id"]] = item

    if formulae or casks:
        problems += unreadable(brew, formulae, casks)
    return items, casks, problems


def unreadable(brew, formulae, casks):
    """Installed packages Homebrew silently leaves out of `brew outdated`, such as those from taps
    the user has not trusted."""
    missing = []
    code, out, _ = run([brew, "list", "--formula", "-1", "--full-name"])
    if code == 0:
        known = {short(n) for n in formulae}
        missing += [n for n in out.split() if short(n) not in known]
    for token, info in casks.items():
        if info.get("tap") not in (None, "homebrew/cask"):
            name = info.get("full_token") or token
            if run([brew, "info", "--json=v2", "--cask", name])[0] != 0:
                missing.append(name)
    return ["Not checked, Homebrew will not read their source (removed, or from an untrusted tap; "
            "see `brew trust --help`): " + ", ".join(map(show, missing))] if missing else []


def brew_metadata_time(brew):
    """When Homebrew last fetched its list of available versions, or None."""
    cache, repo = run([brew, "--cache"])[1].strip(), run([brew, "--repository"])[1].strip()
    for files in (glob.glob(cache + "/api/internal/*.jws.json") + glob.glob(cache + "/api/*.jws.json"),
                  [repo + "/.git/FETCH_HEAD"]):
        times = [os.path.getmtime(f) for f in files if os.path.isfile(f)]
        if times:
            return datetime.datetime.fromtimestamp(max(times))
    return None


# macOS

def parse_softwareupdate(text):
    """[{label, title, version, restart}], [] if macOS says there is nothing, None if unreadable."""
    found = []
    for line in text.splitlines():
        m = re.match(r"\s*[*-]\s*(?:Label:\s*)?(\S.*?)\s*$", line)
        if m:
            found.append({"label": m[1], "title": m[1], "version": "", "restart": False})
        elif found and "Title:" in line:
            fields = dict(re.findall(r"(Title|Version|Size|Recommended|Action):\s*(.*?)\s*(?=,\s*(?:Title|Version|"
                                     r"Size|Recommended|Action):|,?\s*$)", line))
            found[-1].update(title=fields.get("Title", found[-1]["label"]), version=fields.get("Version", ""),
                             restart="restart" in fields.get("Action", "").lower())
    if found:
        return found
    return [] if "No new software available" in text else None


def macos_updates():
    """Items softwareupdate offers. Raises RuntimeError if it cannot say."""
    path = tool("softwareupdate", "/usr/sbin/softwareupdate")
    if not path:
        raise RuntimeError("softwareupdate not found; this is not a Mac")
    code, out, err = run([path, "--list"], 300)
    rows = parse_softwareupdate(out + "\n" + err) if code == 0 else None
    if rows is None:
        raise RuntimeError("softwareupdate did not give a usable answer: " + reason(code, err or out))
    current = macos_version()
    items = []
    for r in rows:
        system = r["title"].startswith("macOS")
        kind = change(current, r["version"]) if system and current else "routine" if r["version"] else "unknown"
        item = {"id": "macos:" + r["label"], "source": "macOS", "name": r["title"], "new": r["version"] or "?",
                "old": current if system else "", "change": kind, "restart": r["restart"], "system": system,
                "notes": []}
        # Apple names these itself; other updates often contain fixes too, but the list does not say
        item["security"] = bool(re.search(r"\bsecurity\b", r["title"], re.I))
        if system and kind == "major":
            item["notes"].append("macOS upgrade: check that needed apps support it, and back up first")
        items.append(item)
    return items


def macos_version():
    return run(["/usr/bin/sw_vers", "-productVersion"])[1].strip()


def unlisted_macos(items):
    """Newer macOS versions this Mac was offered before that softwareupdate does not list now.
    Happens when an employer delays updates. Read from an undocumented file, so only a hint."""
    current = parse_version(macos_version())
    offered = read_plist(SU_PREFS).get("FirstOfferDateDictionary")
    if not current or not isinstance(offered, dict):
        return []
    listed = {i["new"] for i in items if i.get("system")}
    newest = {}
    for key in offered:
        m = re.match(r"MSU_UPDATE_\w+?_(?:patch|full)_([\d.]+)_(minor|major)", key)
        version = m and parse_version(m[1])
        if version and version > current:
            line = version[0] == current[0]
            newest[line] = max(newest.get(line, (version, m[1])), (version, m[1]))
    return [text for _, text in sorted(newest.values()) if text not in listed]


def management():
    """Lines about an employer controlling this Mac."""
    lines = []
    _, out, _ = run(["/usr/bin/profiles", "status", "-type", "enrollment"])
    if re.search(r"MDM enrollment:\s*Yes", out):
        lines.append("This Mac is managed (MDM). The organisation may delay, require or install updates itself.")
    elif "MDM enrollment:" not in out:
        lines.append("Could not tell whether this Mac is managed by an organisation.")
    prefs = read_plist(MANAGED_PREFS)
    if any(prefs.get(k) for k in prefs if k.startswith("forceDelayed") and "SoftwareUpdates" in k):
        lines.append("A management profile delays software updates, so newer ones may exist that are not listed.")
    if os.path.exists(MUNKI):
        lines.append("Managed Software Center is installed. Updates it handles were not checked; open that app.")
    return lines


def last_backup():
    """Text about the latest Time Machine backup. Other backup tools are not looked at."""
    code, out, _ = run(["/usr/bin/tmutil", "latestbackup"], 30)
    dates = re.findall(r"(\d{4}-\d{2}-\d{2})-\d{6}", out)
    if code == 0 and dates and out.lstrip().startswith("/"):
        return f"Latest Time Machine backup: {dates[-1]}."
    return "Could not find a Time Machine backup (none set up, disk not connected, or no permission to look)."


# App Store

def parse_mas(text):
    """([(id, name, old, new)], lines not understood)"""
    rows, bad = [], []
    for line in filter(str.strip, text.splitlines()):
        m = re.match(r"\s*(\d+)\s+(.+?)\s+\(\s*(\S*)\s*->\s*(.+?)\s*\)\s*$", line)
        rows.append(m.groups()) if m else bad.append(line.strip())
    return rows, bad


def mas_updates(store_apps):
    """(items, problems). Raises RuntimeError if the App Store could not be checked."""
    mas = tool("mas", "/opt/homebrew/bin/mas", "/usr/local/bin/mas")
    if not mas:
        raise RuntimeError("`mas` is not installed. Look in the App Store app, under Updates")
    code, out, err = run([mas, "outdated"], 300)
    rows, bad = parse_mas(out)
    if code != 0 or (bad and not rows):
        raise RuntimeError("mas outdated failed: " + (reason(code, err) if code != 0 else show(bad[0])))
    problems = [f"mas said something unexpected: {show(line)}" for line in bad]
    problems += [show(line) for line in err.splitlines() if line.strip()]
    if not rows and store_apps and not run([mas, "list"])[1].strip():
        raise RuntimeError(f"mas cannot see the {store_apps} App Store apps here (Spotlight may be off). "
                           "Look in the App Store app, under Updates")
    return [{"id": f"mas:{n}", "source": "App Store", "name": name, "old": old or "?", "new": new,
             "change": change(old, new), "notes": []} for n, name, old, new in rows], problems


# Apps that update themselves

def update_method(app, info):
    """(method, sure) for how an app gets its updates; (None, False) if there is no sign."""
    contents = os.path.join(app, "Contents")
    has = lambda *p: os.path.exists(os.path.join(contents, *p))  # noqa: E731
    bundle = str(info.get("CFBundleIdentifier", ""))
    if os.path.basename(os.path.dirname(app)) == "Setapp":
        return "Setapp", True
    if has("_MASReceipt", "receipt"):
        return "App Store", True
    if info.get("CrAppModeShortcutID"):
        return "browser", True  # a web page saved as an app
    if bundle.startswith("com.apple."):
        return "macOS", True
    if info.get("SUFeedURL") or has("Frameworks", "Sparkle.framework"):
        return "its own updater (Sparkle)", True
    if has("Resources", "app-update.yml"):
        return "its own updater (Electron)", True
    if info.get("KSProductID"):
        return "Google's updater", True
    if bundle.startswith("com.microsoft.") and os.path.exists(MICROSOFT_AUTOUPDATE):
        return "Microsoft AutoUpdate", True
    if has("Frameworks", "Squirrel.framework"):  # shipped with every Electron app, used or not
        return "its own updater (Squirrel)", False
    return None, False


def installed_apps(folders=None):
    """[{name, path, version, method, sure}] from the Applications folders and one level below."""
    apps = []
    for folder in folders or APP_DIRS:
        for path in sorted(glob.glob(glob.escape(folder) + "/*.app") + glob.glob(glob.escape(folder) + "/*/*.app")):
            if ".app/" in path:
                continue
            info = read_plist(os.path.join(path, "Contents/Info.plist"))
            method, sure = update_method(path, info)
            apps.append({"name": os.path.basename(path)[:-4], "path": path, "method": method, "sure": sure,
                         "version": str(info.get("CFBundleShortVersionString") or "?")})
    return apps
