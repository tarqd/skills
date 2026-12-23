"""Everything here runs against made-up command output. No real brew, softwareupdate or mas is called."""

import contextlib
import io
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "../skills/software-updates/scripts")
sys.path.insert(0, SCRIPTS)
import check  # noqa: E402
import update  # noqa: E402
import update_common as c  # noqa: E402

SAFARI = """Software Update Tool

Finding available software
Software Update found the following new or updated software:
* Label: Safari27.3.1TahoeAuto-27.3.1
\tTitle: Safari, Version: 27.3.1, Size: 254666KiB, Recommended: YES, 
"""
SYSTEM = """* Label: macOS Tahoe 26.8-25H10
\tTitle: macOS Tahoe 26.8, Version: 26.8, Size: 3000000KiB, Recommended: YES, Action: restart, 
* Label: macOS Golden Gate 27.3-26C62
\tTitle: macOS Golden Gate 27.3, Version: 27.3, Size: 9000000KiB, Recommended: YES, Action: restart, 
- Label: Security Update 2026-001
\tTitle: Security Update, with commas, Version: 1.0, Size: 1K, Recommended: NO, Action: restart,
"""
DRY_RUN = """==> Downloading bottle manifests
✔︎ Bottle Manifest boost (1.92.0_1)
==> Would install 1 dependency:
icu4c@79 79.1
==> Would upgrade 1 requested outdated package
boost 1.92.0 -> 1.92.0_1 (60.2MB)
==> Would upgrade 2 dependents
fizz   2026.10.19.00 -> 2026.12.14.00  (708.9KB)
llvm   22.1.0        -> 23.1.8  (7.7MB)
==> 1 homebrew/core formula that would build from source
boost
"""


def formula(name, old, new, pinned=False):
    return {"name": name, "installed_versions": [old], "current_version": new, "pinned": pinned,
            "pinned_version": old if pinned else None}


class Fake:
    """Stands in for run(): answers by the longest matching start of the command, and keeps a log."""

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __call__(self, argv, timeout=0):
        self.calls.append(argv)
        words = [os.path.basename(argv[0]), *argv[1:]]
        for n in range(len(words), 0, -1):
            answer = self.answers.get(" ".join(words[:n]))
            if answer is not None:
                answer = answer(words) if callable(answer) else answer
                return (0, answer, "") if isinstance(answer, str) else answer
        return None, "", "not mocked: " + " ".join(words)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.list = os.path.join(self.tmp, "list.txt")
        self.programs, self.installed = [("/usr/bin/true", 1)], {}
        self.formulae = [formula("ripgrep", "14.1.1", "16.0.0"), formula("jq", "1.8.1", "1.8.2"),
                         formula("held", "1.0", "1.1", pinned=True)]
        self.casks = [formula("skim", "1.7.13", "1.7.20"), formula("temurin", "25.0.2,10", "27.0.1,4")]
        self.app = os.path.join(self.tmp, "Skim.app")
        os.makedirs(self.app)
        self.info = {
            "formulae": [{"full_name": f["name"], "installed": [{"installed_on_request": f["name"] != "jq"}]}
                         for f in self.formulae],
            "casks": [{"token": "skim", "tap": "homebrew/cask", "auto_updates": True, "bundle_short_version": "1.7.14",
                       "artifacts": [{"app": ["Skim.app"], "target": self.app}]},
                      {"token": "temurin", "tap": "homebrew/cask", "auto_updates": None,
                       "artifacts": [{"uninstall": [{"pkgutil": "x"}]}, {"pkg": ["t.pkg"]}]}]}
        self.fake = Fake({
            "brew outdated": lambda w: json.dumps({"formulae": self.formulae, "casks": self.casks}),
            "brew info": lambda w: json.dumps(self.info),
            "brew list --formula": lambda w: "\n".join(f["full_name"] for f in self.info["formulae"]),
            "brew --cache": self.tmp, "brew --repository": self.tmp,
            "brew upgrade --dry-run": self.dry_run,
            "brew list --versions": lambda w: "\n".join(f"{n} {v}" for n, v in self.installed.items() if n in w),
            "softwareupdate --list": SAFARI,
            "sw_vers": "26.7.3\n",
            "profiles": "MDM enrollment: No\n",
            "tmutil": "/Volumes/B/2026-12-20-101010.backup\n",
        })
        self.streamed = []
        for target, value in ((c, {"run": self.fake, "tool": lambda name, *_: None if name == "mas" else "/x/" + name,
                                   "running": lambda: self.programs, "SU_PREFS": self.tmp + "/none",
                                   "MANAGED_PREFS": self.tmp + "/none", "MUNKI": self.tmp + "/none",
                                   "APP_DIRS": [self.tmp + "/apps"]}),
                              (update, {"stream": self.stream})):
            patch = mock.patch.multiple(target, **value)
            patch.start()
            self.addCleanup(patch.stop)
        # Nothing may slip past the fakes
        for name in ("run", "Popen"):
            patch = mock.patch("subprocess." + name, side_effect=AssertionError("real command"))
            patch.start()
            self.addCleanup(patch.stop)

    def dry_run(self, words):
        rows = {r["name"]: r for r in self.formulae + self.casks}
        chosen = [rows[n] for n in words[4:]]
        return f"==> Would upgrade {len(chosen)} requested outdated packages\n" + "\n".join(
            f"{r['name']} {r['installed_versions'][0]} -> {r['current_version']} (1MB)" for r in chosen) + "\n"

    def stream(self, argv):
        """A brew upgrade that works."""
        self.streamed.append(argv)
        for r in self.formulae + self.casks:
            if r["name"] in argv:
                self.installed[r["name"]] = r["current_version"]
        return 0

    def main(self, module, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(sys, "argv", ["x", *args]), \
                mock.patch.object(c, "setup_output"):
            try:
                code = module.main()
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def preview(self, *lines):
        with open(self.list, "w") as f:
            f.write("\n".join(lines) + "\n")
        code, out = self.main(update, "preview", self.list)
        plan = {}
        if os.path.exists(self.list + ".plan.json"):
            with open(self.list + ".plan.json") as f:
                plan = json.load(f)
        return out, plan

    def apply(self, plan):
        return self.main(update, "apply", self.list + ".plan.json", "--confirm", plan["id"])


class Versions(unittest.TestCase):
    def test_change(self):
        for old, new, expected in (
                ("1.2.3", "1.3.0", "routine"), ("9.7", "9.12_1", "routine"), ("9.0.306", "11.0.1", "major"),
                ("1.92.0", "1.92.0_1", "rebuild"), ("v1.2", "v2.0", "major"), ("25.0.2,10", "27.0.1.1,4", "major"),
                ("2025.0308", "2026.0324", "routine"), ("2026-11-05", "2027-01-03", "routine"),
                ("20250722", "20261122", "routine"), ("3.5.3-849ad017", "4.0.1-53be01da", "major"),
                ("3.6.5", "3.5.10", "older"), ("latest", "latest", "unknown"), ("HEAD-abc123", "1.0", "unknown"),
                ("r1234", "r1300", "unknown"), ("", "1.0", "unknown"), ("4a", "5b", "unknown"),
                ("0.29.0.gfm.13", "0.29.0.gfm.14", "routine")):
            self.assertEqual(c.change(old, new), expected, (old, new))

    def test_role_notes(self):
        self.assertIn("database", c.role_note("postgresql@17", "routine"))
        self.assertIn("language", c.role_note("homebrew/core/python@3.14", "major"))
        self.assertIsNone(c.role_note("node", "routine"))
        self.assertIsNone(c.role_note("jq", "major"))


class Parsers(unittest.TestCase):
    def test_softwareupdate(self):
        self.assertEqual(c.parse_softwareupdate(SAFARI), [
            {"label": "Safari27.3.1TahoeAuto-27.3.1", "title": "Safari", "version": "27.3.1", "restart": False}])
        rows = c.parse_softwareupdate(SYSTEM)
        self.assertEqual([r["restart"] for r in rows], [True] * 3)
        self.assertEqual(rows[2]["title"], "Security Update, with commas")
        self.assertEqual(c.parse_softwareupdate("Finding available software\nNo new software available.\n"), [])
        self.assertIsNone(c.parse_softwareupdate("The operation could not be completed"))

    def test_mas(self):
        rows, bad = c.parse_mas(" 497799835  Xcode (beta)  (16.0  -> 16.1)\n1 A (1 -> 2)\nnonsense\n")
        self.assertEqual(rows, [("497799835", "Xcode (beta)", "16.0", "16.1"), ("1", "A", "1", "2")])
        self.assertEqual(bad, ["nonsense"])

    def test_dry_run(self):
        effects, notes = update.parse_dry_run(DRY_RUN)
        self.assertEqual(effects, [
            ["dependency", "icu4c@79", "", "79.1"], ["requested", "boost", "1.92.0", "1.92.0_1"],
            ["dependent", "fizz", "2026.10.19.00", "2026.12.14.00"], ["dependent", "llvm", "22.1.0", "23.1.8"]])
        self.assertIn("  boost", notes)
        self.assertEqual(update.parse_dry_run("==> Would install 2 dependencies for foo:\nada-url bar\n")[0],
                         [["dependency", "ada-url", "", "?"], ["dependency", "bar", "", "?"]])
        with self.assertRaises(ValueError):
            update.parse_dry_run("==> Would upgrade 3 dependents\na 1 -> 2\n")

    def test_upgrade_always_names_packages(self):
        for names in ([], ["--greedy"], ["a b"], [""], ["-n", "jq"]):
            with self.assertRaises(ValueError):
                update.upgrade_command("brew", "brew", names)

    def test_cask_password(self):
        self.assertIsNone(c.needs_password({"artifacts": [{"app": ["Nope-xyz.app"]}, {"zap": [{"delete": "/x"}]}]}))
        self.assertTrue(c.needs_password({"artifacts": [{"uninstall": [{"launchctl": "x"}]}]}))
        self.assertTrue(c.needs_password({"artifacts": [{"installer": [{"script": {"sudo": True}}]}]}))
        self.assertEqual(c.cask_apps({"artifacts": [{"app": ["A.app", {"target": "B.app"}]}, {"app": ["C.app"]}]}),
                         ["/Applications/B.app", "/Applications/C.app"])


class Check(Base):
    def groups(self):
        return {i["id"]: i["group"] for i in check.gather()["items"]}

    def test_groups(self):
        self.fake.answers["softwareupdate --list"] = SYSTEM
        self.assertEqual(self.groups(), {
            "brew:ripgrep": "major", "brew:jq": "routine", "brew:held": "held", "cask:skim": "routine",
            "cask:temurin": "major", "macos:macOS Tahoe 26.8-25H10": "restart",
            "macos:macOS Golden Gate 27.3-26C62": "restart", "macos:Security Update 2026-001": "security"})
        _, out = self.main(check)
        self.assertIn("back up first", out)
        self.assertIn("Latest Time Machine backup: 2026-12-20", out)

    def test_safari_is_not_called_a_security_fix(self):
        self.assertEqual(self.groups()["macos:Safari27.3.1TahoeAuto-27.3.1"], "routine")

    def test_failures_are_not_checked_rather_than_up_to_date(self):
        self.fake.answers["softwareupdate --list"] = (1, "", "Can't connect to the server")
        self.fake.answers["brew outdated"] = (1, "", "Warning: x\nError: broken")
        code, out = self.main(check)
        self.assertEqual(code, 0)
        self.assertRegex(out, r"macOS +NOT CHECKED: .*Can't connect")
        self.assertRegex(out, r"Homebrew +NOT CHECKED: .*Error: broken")
        self.assertRegex(out, r"App Store +NOT CHECKED: .*mas")
        self.assertNotIn("nothing to update", out)
        for bad in ("not json", "{}", '{"formulae": [{}], "casks": []}'):
            self.fake.answers["brew outdated"] = bad
            self.assertRegex(self.main(check)[1], r"Homebrew +NOT CHECKED")

    def test_unexpected_error_in_one_source_keeps_the_others(self):
        with mock.patch.object(c, "macos_updates", side_effect=KeyError("x")):
            _, out = self.main(check)
        self.assertRegex(out, r"macOS +NOT CHECKED")
        self.assertIn("brew:ripgrep", out)

    def test_packages_homebrew_ignores_are_reported(self):
        self.fake.answers["brew list --formula"] = "jq\nripgrep\nheld\nacme/tap/tool\n"
        self.info["casks"][0].update(tap="acme/tap", full_token="acme/tap/skim")
        self.fake.answers["brew info --json=v2 --cask acme/tap/skim"] = (1, "", "Error: untrusted")
        _, out = self.main(check)
        self.assertRegex(out, r"Not checked.*acme/tap/tool, acme/tap/skim")

    def test_does_not_refresh_or_ask_osv_unless_told(self):
        check.gather()
        calls = [" ".join(a[1:]) for a in self.fake.calls]
        self.assertFalse([x for x in calls if x.startswith("update") or "vulnerable" in x or "upgrade" in x])
        self.fake.answers["brew update"] = (1, "", "Error: offline")
        self.fake.answers["brew outdated --vulnerable"] = json.dumps({"formulae": [self.formulae[1]], "casks": []})
        _, out = self.main(check, "--refresh", "--vulnerabilities")
        self.assertIn("Could not refresh Homebrew's list: Error: offline", out)
        self.assertRegex(out, r"Security fixes[^\n]*: 1\n  brew:jq")
        self.fake.answers["brew outdated --vulnerable"] = (1, "", "Error: invalid option")
        self.assertIn("Known vulnerabilities not checked", self.main(check, "--vulnerabilities")[1])

    def test_old_metadata_is_pointed_out(self):
        path = os.path.join(self.tmp, "api/x.jws.json")
        os.makedirs(os.path.dirname(path))
        open(path, "w").close()
        self.assertNotIn("hours old", self.main(check)[1])
        os.utime(path, (1e9, 1e9))
        self.assertIn("hours old", self.main(check)[1])

    def test_managed_mac_and_delayed_macos(self):
        self.fake.answers["profiles"] = "MDM enrollment: Yes (User Approved)\nMDM server: https://secret.example\n"
        prefs = os.path.join(self.tmp, "su.plist")
        with open(prefs, "wb") as f:
            plistlib.dump({"FirstOfferDateDictionary": {f"MSU_UPDATE_{k}": "x" for k in (
                "25G1_patch_26.7.2_minor", "25G2_patch_26.7.4_minor", "26A1_patch_27.0_major",
                "26B1_full_27.3_major", "odd")}}, f)
        with mock.patch.object(c, "SU_PREFS", prefs):
            _, out = self.main(check)
        self.assertIn("is managed", out)
        self.assertNotIn("secret.example", out)
        self.assertIn("macOS 26.7.4, 27.3.", out)

    def test_app_store(self):
        with mock.patch.object(c, "tool", lambda name, *_: "/x/" + name):
            self.fake.answers["mas outdated"] = "12  Thing  (1.0 -> 2.0)\n"
            self.assertEqual(self.groups()["mas:12"], "major")
            self.fake.answers["mas outdated"] = self.fake.answers["mas list"] = ""
            with self.assertRaises(RuntimeError):  # sees no apps at all, so its silence means nothing
                c.mas_updates(5)
            self.fake.answers["mas list"] = "12 Thing (2.0)\n"
            self.assertEqual(c.mas_updates(5), ([], []))

    def make_app(self, rel, info=None, *files):
        path = os.path.join(self.tmp, "apps", rel)
        for f in files:
            os.makedirs(os.path.join(path, "Contents", os.path.dirname(f)), exist_ok=True)
            open(os.path.join(path, "Contents", f), "w").close()
        os.makedirs(os.path.join(path, "Contents"), exist_ok=True)
        with open(os.path.join(path, "Contents/Info.plist"), "wb") as f:
            f.write(b"broken") if info is None else plistlib.dump(info, f)

    def test_apps_that_update_themselves(self):
        self.make_app("Feed.app", {"SUFeedURL": "https://feed.example/x.xml", "CFBundleShortVersionString": "3.1"})
        self.make_app("Store.app", {}, "_MASReceipt/receipt")
        self.make_app("Electron.app", {}, "Resources/app-update.yml")
        self.make_app("Setapp/Sub.app", {})
        self.make_app("Broken.app")
        self.make_app("Page.app", {"CrAppModeShortcutID": "x"})
        methods = {a["name"]: a["method"] for a in c.installed_apps()}
        self.assertEqual(methods["Sub"], "Setapp")
        self.assertIsNone(methods["Broken"])
        _, out = self.main(check)
        self.assertRegex(out, r"\(Sparkle\): Feed 3\.1")
        self.assertRegex(out, r"No sign of how these update: Broken")
        self.assertIn("(1 App Store apps installed)", out)
        self.assertNotIn("Page", out)
        self.assertNotIn("feed.example", str(self.fake.calls))


class Update(Base):
    def test_preview_shows_exact_commands_and_changes_nothing(self):
        out, plan = self.preview("# comment", "brew:ripgrep  # yes", "brew:ripgrep", "cask:skim")
        self.assertIn("/x/brew upgrade --formula ripgrep\n", out)
        self.assertIn("/x/brew upgrade --cask skim\n", out)
        self.assertIn("HOMEBREW_NO_SUDO=1", out)
        self.assertEqual(self.streamed, [])
        self.assertFalse([a for a in self.fake.calls if "upgrade" in a and "--dry-run" not in a])
        self.assertEqual([i["id"] for i in plan["items"]], ["brew:ripgrep", "cask:skim"])

    def test_apply_runs_exactly_the_plan_and_verifies(self):
        _, plan = self.preview("brew:ripgrep", "cask:skim")
        open(self.list, "w").close()  # later edits to the list do not matter
        code, out = self.apply(plan)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.streamed, [["/x/brew", "upgrade", "--formula", "ripgrep"],
                                         ["/x/brew", "upgrade", "--cask", "skim"]])
        self.assertRegex(out, r"Updated +ripgrep: 14\.1\.1 -> 16\.0\.0")

    def test_wrong_id_or_edited_plan_runs_nothing(self):
        _, plan = self.preview("brew:ripgrep")
        self.assertIn("Nothing was updated", self.apply({"id": "0000000000"})[0])
        plan["steps"][0]["names"] = ["jq"]
        with open(self.list + ".plan.json", "w") as f:
            json.dump(plan, f)
        self.assertIn("Nothing was updated", self.apply(plan)[0])
        self.assertEqual(self.streamed, [])

    def test_refusals(self):
        self.programs = [(self.app + "/Contents/MacOS/Skim", 42)]
        out, plan = self.preview("brew:held", "cask:skim", "brew:nope", "brew:", "Slack", "brew:--all", "mas:5",
                                 "macos:nope")
        self.assertEqual(plan, {})
        for text in ("brew:held: pinned", "running (pid 42)", "brew:nope: Homebrew does not", "Slack: not an id",
                     "brew:--all: Homebrew does not", "mas:5: `mas` is not", "macos:nope: Apple's list"):
            self.assertIn(text, out)

    def test_passwords_and_restarts_are_left_to_the_user(self):
        self.fake.answers["softwareupdate --list"] = SAFARI + SYSTEM
        out, plan = self.preview("cask:temurin", "macos:Safari27.3.1TahoeAuto-27.3.1",
                                 "macos:macOS Golden Gate 27.3-26C62")
        self.assertEqual(plan, {})  # nothing to confirm or apply
        self.assertIn("brew upgrade --cask temurin", out)
        self.assertIn("sudo softwareupdate --install Safari27.3.1TahoeAuto-27.3.1", out)
        self.assertNotIn("--install 'macOS", out)
        self.assertIn("recent backup", out)
        self.assertFalse([a for a in self.fake.calls if "sudo" in a or "--install" in a or "upgrade" in a])

    def test_effects_on_other_packages(self):
        self.formulae.append(formula("boost", "1.92.0", "1.92.0_1"))
        self.fake.answers["brew upgrade --dry-run"] = DRY_RUN
        self.programs = [("/opt/homebrew/Cellar/fizz/1/bin/fizz", 7)]
        out, plan = self.preview("brew:boost")
        self.assertRegex(out, r"They need these.*\(1\):\n +icu4c@79 +79\.1 \(new install\)")
        self.assertRegex(out, r"llvm +22\.1\.0 -> 23\.1\.8  ! major")
        self.assertIn("fizz is running (pid 7)", out)
        self.installed = {"boost": "1.92.0_1", "icu4c@79": "79.1", "fizz": "2026.10.19.00", "llvm": "23.1.8"}
        code, out = self.apply(plan)
        self.assertEqual(code, 1)
        self.assertRegex(out, r"FAILED +fizz \(dependent\)")
        self.assertRegex(out, r"Updated +icu4c@79 \(dependency\)")

    def test_unreadable_or_failed_dry_run_makes_no_plan(self):
        for answer in ((1, "", "Error: no bottle"), "", "==> Would upgrade 2 dependents\na 1 -> 2\n"):
            self.fake.answers["brew upgrade --dry-run"] = answer
            out, plan = self.preview("brew:jq")
            self.assertEqual(plan, {})
            self.assertIn("dry run", out)

    def test_changes_since_the_preview_are_skipped(self):
        def attempt(prepare):
            _, plan = self.preview("brew:jq", "cask:skim")
            prepare()
            self.streamed.clear()
            return self.apply(plan)

        def newer():
            self.formulae[1] = formula("jq", "1.8.1", "1.9.0")
            self.programs = [(self.app + "/Contents/MacOS/Skim", 42)]
        code, out = attempt(newer)
        self.assertEqual((code, self.streamed), (1, []))
        self.assertIn("new version is now 1.9.0", out)
        self.assertIn("quit it first", out)

        self.programs = [("/x", 1)]
        def more():  # noqa: E306
            self.fake.answers["brew upgrade --dry-run --formula"] = (
                "==> Would upgrade 1 requested outdated package\njq 1.8.1 -> 1.9.0\n"
                "==> Would upgrade 1 dependent\npostgresql@17 17.1 -> 17.2\n")
        code, out = attempt(more)
        self.assertIn("would now also change postgresql@17", out)
        self.assertEqual(self.streamed, [["/x/brew", "upgrade", "--cask", "skim"]])

    def test_failed_upgrade_is_reported(self):
        _, plan = self.preview("brew:jq", "brew:ripgrep")
        self.installed = {"jq": "1.8.2", "ripgrep": "14.1.1"}
        with mock.patch.object(update, "stream", lambda argv: 1):
            code, out = self.apply(plan)
        self.assertEqual(code, 1)
        self.assertRegex(out, r"Updated +jq")
        self.assertRegex(out, r"FAILED +ripgrep: has 14\.1\.1, expected 16\.0\.0")

    def test_no_sudo_for_children(self):
        with mock.patch.dict(os.environ, {"SUDO_ASKPASS": "/x", "HOMEBREW_NO_SUDO": ""}):
            env = c.child_env()
        self.assertNotIn("SUDO_ASKPASS", env)
        self.assertEqual(env["HOMEBREW_NO_SUDO"], "1")

    def test_run_needs_a_terminal(self):
        with mock.patch.object(sys, "stdin", io.StringIO()):
            self.assertIn("needs a terminal", self.main(update, "run", self.list)[0])


class Stream(unittest.TestCase):
    def test_passes_output_and_exit_code_without_a_terminal(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = update.stream(["/bin/sh", "-c", "echo hi; (: < /dev/tty) 2>/dev/null || echo no tty; exit 3"])
        self.assertEqual(code, 3)
        self.assertIn("  hi\n  no tty\n", out.getvalue())


class ClosedPipe(unittest.TestCase):
    def test_reader_closing_early_is_not_an_error(self):
        script = Path(__file__).resolve().parent.parent / "skills/software-updates/scripts/check.py"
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
