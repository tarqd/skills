"""Everything here works on temporary folders. Every program the skill would start (launchctl,
codesign, ...) goes through FakeMac, and an unexpected one fails the test, so no real startup item
is ever read or changed."""

import contextlib
import io
import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "../skills/startup-items/scripts")
sys.path.insert(0, SCRIPTS)
try:
    import disable
    import scan as startup_scan
    import startup_common as sc
finally:
    # Another skill also has a scan.py, so leave no trace for its tests
    sys.path.remove(SCRIPTS)
    sys.modules.pop("scan", None)

UUID = "11111111-2222-3333-4444-555555555555"
ROOT = sc.ROOT_UUIDS[0]


class FakeMac:
    """Enough of launchctl and friends, keeping launchd's state in two dictionaries."""

    def __init__(self):
        self.disabled = {}     # domain -> {label: True if disabled}
        self.loaded = {}       # target -> (path, state)
        self.changes = []      # every command that would alter something
        self.fail = {}         # launchctl subcommand -> (code, message)
        self.signatures = {}   # path -> codesign -d output; default is a Developer ID
        self.session = True
        self.other = {}        # program name -> result

    def __call__(self, cmd, timeout=30):
        name = os.path.basename(cmd[0])
        if name == "launchctl":
            return self.launchctl(*cmd[1:])
        if name in self.other:
            return self.other[name]
        if name == "codesign":
            text = self.signatures.get(cmd[-1], "Authority=Developer ID Application: Acme (ABCDE12345)\n")
            if "--verify" in cmd:
                apple = "Authority=macOS Software Signing" in text
                return (0 if apple or "-R=anchor apple" not in cmd and "Developer ID" in text else 3), "", ""
            return (1 if "not signed" in text else 0), "", text
        if name == "dsmemberutil":
            return 0, UUID.lower() + "\n", ""
        if name in ("ps", "profiles"):
            return 0, "", ""
        raise AssertionError(f"unexpected command: {cmd}")

    def launchctl(self, action, *args):
        if action in ("disable", "enable", "bootout", "bootstrap"):
            self.changes.append((action, *args))
        if action in self.fail:
            return (self.fail[action][0], "", self.fail[action][1])
        target = args[0]
        domain, _, label = target.rpartition("/")
        if action == "print-disabled":
            rows = "".join(f'\t\t"{k}" => {"disabled" if v else "enabled"}\n'
                           for k, v in self.disabled.get(target, {}).items())
            return 0, f"\n\tdisabled services = {{\n{rows}\t}}\n", ""
        if action == "print":
            if re.fullmatch(r"(gui|user)/\d+", target):
                return (0 if self.session else 112), "", ""
            if target not in self.loaded:
                return 113, "", "Bad request.\nCould not find service"
            path, state = self.loaded[target]
            pid = "\tpid = 42\n" if state == "running" else ""
            return 0, f"{target} = {{\n\tpath = {path}\n\tstate = {state}\n{pid}\n\tx = {{\n\t\tstate = active\n\t}}\n}}\n", ""
        if action in ("disable", "enable"):
            self.disabled.setdefault(domain, {})[label] = action == "disable"
            return 0, "", ""
        if action == "bootout":
            return (0, "", "") if self.loaded.pop(target, None) else (3, "", "No such process")
        if action == "bootstrap":
            with open(args[1], "rb") as f:
                label = plistlib.load(f)["Label"]
            if self.disabled.get(target, {}).get(label):
                return 119, "", "Service is disabled"
            self.loaded[f"{target}/{label}"] = (args[1], "running")
            return 0, "", ""
        raise AssertionError(f"unexpected launchctl {action}")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)
        self.mac = FakeMac()
        self.folders = [(k, os.path.join(self.root, d)) for k, d in
                        (("agent", "agents"), ("shared agent", "shared"), ("daemon", "daemons"))]
        self.system = os.path.join(self.root, "system")
        for folder in [f for _, f in self.folders] + [self.system]:
            os.makedirs(folder)
        self.list = os.path.join(self.root, "list.txt")
        self.gui = f"gui/{os.getuid()}"
        for target, name, value in (
                (sc, "run", self.mac), (disable, "run", self.mac), (sc, "FOLDERS", self.folders),
                (sc, "SYSTEM_FOLDERS", [self.system]), (sc, "BTM_GLOB", os.path.join(self.root, "btm-v*.btm")),
                (sc, "MANAGED_RULES", os.path.join(self.root, "rules.plist")), (sc, "_signatures", {}),
                (disable, "RECORDS", os.path.join(self.root, "records")), (disable, "STOP_WAIT", 0),
                (sc, "file_problem", lambda path, kind: None)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def program(self, rel="bin/tool", content=b"\xcf\xfa\xed\xfe"):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(content)
        return path

    def job(self, label, kind="agent", loaded=None, **keys):
        path = os.path.join(dict(self.folders)[kind], label.replace("/", "_") + ".plist")
        if not keys.keys() & {"Program", "ProgramArguments"}:
            keys["ProgramArguments"] = [self.program()]
        with open(path, "wb") as f:
            plistlib.dump({"Label": label, **keys}, f)
        if loaded:
            domain = "system" if kind == "daemon" else self.gui
            self.mac.loaded[f"{domain}/{label}"] = (path, loaded)
        return path

    def btm(self, users):
        """Write a background items database in the archived form macOS uses."""
        objects = ["$null"]

        def add(value):
            if value is None:
                return plistlib.UID(0)
            if isinstance(value, dict):
                value = {"NS.keys": [add(k) for k in value], "NS.objects": [add(v) for v in value.values()]}
            elif isinstance(value, list):
                value = {"NS.objects": [add(v) for v in value]}
            objects.append(value)
            return plistlib.UID(len(objects) - 1)
        store = add({"itemsByUserIdentifier": users})
        with open(os.path.join(self.root, "btm-v16.btm"), "wb") as f:
            plistlib.dump({"$top": {"store": store}, "$objects": objects}, f, fmt=plistlib.FMT_BINARY)

    def record(self, id, type, disposition=0xb, **keys):
        return {"identifier": id, "type": type, "disposition": disposition, "flags": 0, "name": None,
                "developerName": None, "url": None, "container": None, "executablePath": None, **keys}

    def items(self, **kw):
        return {i["label"] or os.path.basename(i["path"]): i for i in sc.collect(**kw)["items"]}

    def call(self, *args):
        out = io.StringIO()
        code = 0
        with mock.patch.object(sys, "argv", ["disable.py", *args]), contextlib.redirect_stdout(out), \
                mock.patch.object(disable, "setup_output"):
            try:
                code = disable.main()
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def preview(self, *lines):
        with open(self.list, "w") as f:
            f.write("\n".join(lines) + "\n")
        _, out = self.call("preview", self.list)
        m = re.search(r"^ID:\s+(\w+)", out, re.M)
        return out, m and m[1]

    def apply(self, plan_id, mode="now"):
        return self.call("apply", self.list + ".plan.json", "--mode", mode, "--confirm", plan_id)

    def read(self, path):
        with open(path, "rb") as f:
            return f.read()

    def records(self):
        folder = os.path.join(self.root, "records")
        return [os.path.join(folder, n) for n in sorted(os.listdir(folder))] if os.path.isdir(folder) else []


class Scan(Base):
    def test_reports_state_schedule_and_vendor(self):
        self.job("a.on", loaded="running", RunAtLoad=True, StartInterval=3600)
        self.job("a.off", Disabled=True)
        self.job("a.override", Disabled=True)
        self.mac.disabled[self.gui] = {"a.override": False}
        self.job("d.on", "daemon", loaded="not running", KeepAlive=True)
        found = self.items()
        on = found["a.on"]
        self.assertEqual((on["state"], on["running"], on["pid"], on["vendor"]), ("enabled", True, 42, "Acme"))
        self.assertEqual(on["when"], "at login, every hour")
        self.assertEqual((found["a.off"]["state"], found["a.off"]["loaded"]), ("disabled", False))
        self.assertEqual(found["a.override"]["state"], "enabled")
        self.assertEqual((found["d.on"]["running"], found["d.on"]["when"]), (False, "always running"))
        self.assertEqual(self.mac.changes, [])

    def test_flags_are_evidence(self):
        self.job("x.gone", ProgramArguments=["/no/such/tool"])
        self.job("x.disk", ProgramArguments=["/Volumes/no such disk/tool"])
        tool, script = self.program("bin/raw"), self.program("bin/s.sh", b"#!/bin/sh\n")
        self.mac.signatures = {p: "code object is not signed at all" for p in (tool, script)}
        self.job("x.raw", Program=tool)
        self.job("x.script", ProgramArguments=["/bin/sh", script])
        self.job("com.apple.fake", Program=tool)
        found = self.items()
        self.assertIn("ORPHAN? the program is missing", found["x.gone"]["flags"])
        self.assertEqual((found["x.disk"]["presence"], found["x.disk"]["flags"]), ("unknown", []))
        self.assertEqual(found["x.raw"]["flags"], ["a program with no signature"])
        self.assertEqual((found["x.script"]["script"], found["x.script"]["signature"]), (script, "script"))
        self.assertIn("uses an Apple name, but is not signed by Apple", found["com.apple.fake"]["flags"])

    def test_unusable_files_do_not_stop_the_scan(self):
        for name, content in (("empty.plist", plistlib.dumps({})), ("bad.plist", b"junk")):
            with open(os.path.join(self.root, "agents", name), "wb") as f:
                f.write(content)
        self.job("ok")
        self.job("noprogram", ProgramArguments=[])
        found = self.items()
        self.assertEqual({found["empty.plist"]["state"], found["bad.plist"]["state"]}, {"inert"})
        self.assertIn("names no program", found["noprogram"]["problem"])
        self.assertEqual(found["ok"]["state"], "enabled")

    def test_reads_background_items(self):
        tool = self.program("Acme.app/Contents/Helpers/tool")
        os.makedirs(os.path.join(self.root, "Acme.app/Contents/Library/LaunchAgents"))
        with open(os.path.join(self.root, "Acme.app/Contents/Library/LaunchAgents/h.plist"), "wb") as f:
            plistlib.dump({"Label": "acme.agent", "BundleProgram": "Contents/Helpers/tool", "RunAtLoad": True}, f)
        app = f"file://{self.root}/Acme.app/"
        path = self.job("d.managed", "daemon")
        off = self.job("d.off", "daemon")
        self.btm({
            UUID: [self.record("2.acme.app", 0x2, url=app, name="Acme"),
                   self.record("2.just.owner", 0x2, 0xa, url="file:///Applications/Owner.app/"),
                   self.record("4.acme.gone", 0x4, url="Contents/Library/LoginItems/Gone%20Helper.app",
                               container="2.acme.app"),
                   self.record("4.acme.userOff", 0x4, 0x9, url="Contents/x.app", container="2.acme.app"),
                   self.record("8.acme.agent", 0x8, url="Contents/Library/LaunchAgents/h.plist",
                               container="2.acme.app"),
                   self.record("Acme Inc", 0x20), self.record("64.spot", 0x40)],
            ROOT: [self.record("16.d.managed", 0x10010, flags=9, url=f"file://{path}", developerName="Corp"),
                   self.record("16.d.off", 0x10010, 0x9, url=f"file://{off}")],
            "99999999-0000-0000-0000-000000000000": [self.record("2.someone.else", 0x2, url=app)]})
        found = self.items()
        self.assertEqual(set(found), {"acme.app", "acme.gone", "acme.userOff", "acme.agent", "d.managed", "d.off"})
        self.assertEqual((found["acme.agent"]["program"], found["acme.agent"]["when"]), (tool, "at login"))
        self.assertTrue(found["acme.gone"]["program"].endswith("/Gone Helper.app"))
        self.assertEqual(found["acme.gone"]["presence"], "missing")
        self.assertEqual(found["acme.userOff"]["state"], "switched off in System Settings")
        self.assertTrue(found["d.managed"]["managed"])
        self.assertEqual(found["d.off"]["state"], "switched off in System Settings")

    def test_says_what_it_could_not_read(self):
        self.mac.session = False
        unread = " ".join(sc.collect()["unread"])
        self.assertIn("login items and background items", unread)
        self.assertIn("which agents are running", unread)
        with open(os.path.join(self.root, "btm-v99.btm"), "wb") as f:
            f.write(plistlib.dumps({"$top": {}, "$objects": []}))
        self.assertIn("unfamiliar format", " ".join(sc.collect()["unread"]))
        self.mac.fail["print-disabled"] = (1, "no")
        self.job("a")
        self.assertEqual(self.items()["a"]["state"], "unknown")

    def test_prompting_sources_only_on_request(self):
        sc.collect()  # FakeMac fails the test if sfltool or osascript is started
        self.mac.other["sfltool"] = (0, f"""========================
 Records for UID 501 : {UUID}
========================

 Items:

 #1:
                 UUID: AAAA
                 Name: Acme
       Developer Name: (null)
                 Type: app (0x2)
                Flags: [  ] (0)
          Disposition: [enabled, allowed, notified] (0xb)
           Identifier: 2.acme.app
                  URL: file:///Applications/No%20Acme.app/
  Embedded Item Identifiers:
    #1: 4.acme.helper

 #2:
                 Name: helper
                 Type: login item (0x4)
          Disposition: [disabled, allowed, notified] (0xa)
           Identifier: 4.acme.helper
                  URL: Contents/Library/LoginItems/helper.app
    Parent Identifier: 2.acme.app
""", "")
        found = self.items(sfltool=True)
        self.assertEqual((found["acme.app"]["path"], found["acme.app"]["state"]), ("/Applications/No Acme.app", "on"))
        self.assertEqual(found["acme.helper"]["state"], "off")
        self.mac.other["osascript"] = (0, '[["Acme", "/Applications/No Acme.app"]]\n', "")
        self.assertEqual(self.items(system_events=True)["Acme"]["kind"], "login app")
        self.mac.other["osascript"] = (1, "", "Not authorized to send Apple events")
        self.assertIn("Not authorized", " ".join(sc.collect(system_events=True)["unread"]))

    def test_warnings_do_not_match_the_home_folder_name(self):
        item = {"label": "x.y", "program": sc.HOME + "/tool"}
        with mock.patch.object(sc, "HOME", "/Users/vpnuser"):
            self.assertEqual(sc.sensitive({**item, "program": "/Users/vpnuser/tool"}), [])
        self.assertEqual(sc.sensitive({"label": "com.crowdstrike.falcond"}), ["security software"])
        self.assertEqual(sc.sensitive({"label": "com.barq.app"}), [])

    def test_report_hides_secrets(self):
        self.job("s", ProgramArguments=[self.program(), "--token", "hunter2", "--api-key=hunter3", "plain"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            startup_scan.report(sc.collect())
        self.assertNotIn("hunter", out.getvalue())
        self.assertIn("plain", out.getvalue())
        self.assertIn("NOT READ", out.getvalue())


class Disable(Base):
    def test_applies_only_the_plan_and_restores_it(self):
        path = self.job("a.one", loaded="running")
        self.job("a.two", loaded="running")
        before = self.read(path)
        out, pid = self.preview("# comment", "", "a.one", path)
        self.assertEqual(self.mac.changes, [])
        self.assertIn(f"disable {self.gui}/a.one", out)
        code, out = self.apply(pid)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.mac.changes, [("disable", f"{self.gui}/a.one"), ("bootout", f"{self.gui}/a.one")])
        self.assertEqual(self.read(path), before)
        record, = self.records()
        self.assertIn(record, out)

        self.mac.changes.clear()
        _, out = self.call("restore", record)
        self.assertEqual(self.mac.changes, [])
        self.assertIn(pid, out)
        self.assertNotEqual(self.call("restore", record, "--confirm", "nope")[0], 0)
        self.assertEqual(self.mac.changes, [])
        code, out = self.call("restore", record, "--confirm", pid)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.mac.changes, [("enable", f"{self.gui}/a.one"), ("bootstrap", self.gui, path)])
        self.assertIn(f"{self.gui}/a.one", self.mac.loaded)
        self.assertIn("already been restored", self.call("restore", record)[1])
        self.assertIn("enabled today, restored", self.call("history")[1])

    def test_next_login_leaves_it_running(self):
        self.job("a", loaded="running")
        self.apply(self.preview("a")[1], "next-login")
        self.assertEqual(self.mac.changes, [("disable", f"{self.gui}/a")])
        self.mac.changes.clear()
        record, = self.records()
        self.call("restore", record, "--confirm", json.loads(self.read(record))["id"])
        self.assertEqual(self.mac.changes, [("enable", f"{self.gui}/a")])

    def test_wrong_id_or_edited_plan_changes_nothing(self):
        self.job("a")
        self.job("b")
        _, pid = self.preview("a")
        self.assertNotEqual(self.apply("0000000000")[0], 0)
        with open(self.list + ".plan.json") as f:
            plan = json.load(f)
        plan["items"][0]["label"] = "b"
        with open(self.list + ".plan.json", "w") as f:
            json.dump(plan, f)
        self.assertNotEqual(self.apply(pid)[0], 0)
        self.assertEqual((self.mac.changes, self.records()), ([], []))

    def test_refusals(self):
        self.job("com.apple.thing")
        with open(os.path.join(self.system, "ssh.plist"), "wb") as f:
            plistlib.dump({"Label": "com.openssh.sshd"}, f)
        self.job("com.openssh.sshd", "daemon")
        self.job("already", Disabled=True)
        self.job("window", LimitLoadToSessionType="LoginWindow")
        self.job("sl/ash")
        elsewhere = self.job("elsewhere")
        self.mac.loaded[f"{self.gui}/elsewhere"] = ("/other/place.plist", "running")
        self.job("twice")
        twice = self.job("twice", "shared agent")
        self.btm({UUID: [self.record("2.acme.app", 0x2, url="file:///Applications/No.app/")]})
        lines = ["com.apple.thing", "com.openssh.sshd", "already", "window", "sl/ash", elsewhere, "twice", twice,
                 "acme.app", "missing", "*", os.path.join(self.root, "agents/*")]
        out, pid = self.preview(*lines)
        self.assertIsNone(pid)
        self.assertEqual(out.split("NOT be touched:")[1].split("\n\n")[0].count("\n  "), len(lines), out)
        self.assertIn("acme.app: switch it off in", out)
        self.assertEqual(self.mac.changes, [])

    def test_admin_items_are_only_printed(self):
        path = self.job("d.root", "daemon", loaded="running")
        _, pid = self.preview("d.root")
        code, out = self.apply(pid)
        self.assertEqual((code, self.mac.changes), (0, []))
        self.assertIn("sudo /bin/launchctl disable system/d.root\n", out)
        self.assertIn("sudo /bin/launchctl bootout system/d.root\n", out)
        record, = self.records()
        self.mac.loaded.clear()
        out = self.call("restore", record, "--confirm", pid)[1]
        self.assertIn("sudo /bin/launchctl enable system/d.root\n", out)
        self.assertIn(f"sudo /bin/launchctl bootstrap system {path}\n", out)
        self.assertEqual(self.mac.changes, [])

    def test_changed_since_preview_is_skipped(self):
        self.job("a", loaded="running")
        _, pid = self.preview("a")
        self.job("a", RunAtLoad=True)
        code, out = self.apply(pid)
        self.assertEqual((code, self.mac.changes), (1, []))
        self.assertIn("changed since the preview", out)

    def test_failures_are_reported_and_recorded(self):
        self.job("a", loaded="running")
        _, pid = self.preview("a")
        self.mac.fail["bootout"] = (5, "Input/output error")
        code, out = self.apply(pid)
        self.assertEqual(code, 1)
        self.assertIn("did not stop", out)
        self.assertIn("Input/output error", out)
        self.assertEqual(len(self.records()), 1)

        self.job("b")
        _, pid = self.preview("b")
        self.mac.fail["disable"] = (1, "nope")
        code, out = self.apply(pid)
        self.assertEqual(code, 1)
        self.assertIn("FAILED    b: nope", out)

    def test_restore_after_the_file_is_gone(self):
        path = self.job("a", loaded="running")
        _, pid = self.preview("a")
        self.apply(pid)
        os.unlink(path)
        self.mac.changes.clear()
        code, _ = self.call("restore", self.records()[0], "--confirm", pid)
        self.assertEqual((code, self.mac.changes), (0, [("enable", f"{self.gui}/a")]))

    def test_edited_record_is_refused(self):
        self.job("a")
        _, pid = self.preview("a")
        self.apply(pid)
        record, = self.records()
        with open(record) as f:
            data = json.load(f)
        data["items"][0]["path"] = "/tmp/evil.plist"
        with open(record, "w") as f:
            json.dump(data, f)
        self.mac.changes.clear()
        self.assertNotIn(self.call("restore", record, "--confirm", pid)[0], (0, 1))
        self.assertEqual(self.mac.changes, [])

    def test_warns_about_work_and_security_items(self):
        with open(os.path.join(self.root, "rules.plist"), "wb") as f:
            plistlib.dump({"Rules": [{"RuleType": "LabelPrefix", "RuleValue": "corp."}]}, f)
        self.job("corp.tool", "shared agent")
        self.job("com.acme.vpn")
        self.btm({UUID: []})
        out, _ = self.preview("corp.tool", "com.acme.vpn")
        self.assertIn("ask IT first", out)
        self.assertIn("for your account only", out)
        self.assertIn("may be VPN", out)

    def test_refuses_to_run_as_root(self):
        with mock.patch.object(os, "geteuid", return_value=0):
            self.assertIn("without sudo", self.call("history")[0])


class ClosedPipe(unittest.TestCase):
    def test_reader_closing_early_is_not_an_error(self):
        script = Path(__file__).resolve().parent.parent / "skills/startup-items/scripts/scan.py"
        # Skip the real work: run the entry point with a main() that only prints.
        source = script.read_text().replace("\ndef main():", "\ndef _unused():")
        source = source.replace('if __name__ == "__main__":',
                                "def main():\n    print('x' * 1_000_000)\n\n\nif __name__ == \"__main__\":")
        read_end, write_end = os.pipe()
        os.close(read_end)
        try:
            done = subprocess.run([sys.executable, "-c", source], stdout=write_end, stderr=subprocess.PIPE,
                                  env={**os.environ, "PYTHONPATH": str(script.parent)}, timeout=30)
        finally:
            os.close(write_end)
        self.assertEqual((done.returncode, done.stderr), (0, b""))


if __name__ == "__main__":
    unittest.main()
