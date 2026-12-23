"""Everything here works on temporary folders with HOME pointed at a fake one."""

import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "../skills/disk-cleanup/scripts")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = os.path.join(os.path.realpath(tmp.name), "home")
        os.makedirs(self.home)
        self.list = os.path.join(os.path.dirname(self.home), "list.txt")

    def file(self, rel, size=1000):
        path = os.path.join(self.home, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(os.urandom(size))
        return path

    def run_script(self, name, *args):
        return subprocess.run([sys.executable, os.path.join(SCRIPTS, name), *args], text=True,
                              capture_output=True, stdin=subprocess.DEVNULL,
                              env={**os.environ, "HOME": self.home})

    def preview(self, *lines):
        with open(self.list, "w") as f:
            f.write("\n".join(lines) + "\n")
        out = self.run_script("cleanup.py", "preview", self.list)
        self.assertEqual(out.stderr, "")
        m = re.search(r"^ID:\s+(\w+)", out.stdout, re.M)
        return out.stdout, m and m[1]

    def apply(self, plan_id, mode="delete"):
        return self.run_script("cleanup.py", "apply", self.list + ".plan.json",
                               "--mode", mode, "--confirm", plan_id)

    def plan(self):
        with open(self.list + ".plan.json") as f:
            return json.load(f)


class Cleanup(Base):
    def test_removes_only_what_is_listed(self):
        gone, kept = self.file("p/a/one"), self.file("p/b/two")
        odd = self.file("p/with space ' \"$x*.txt")
        _, pid = self.preview("# comment", "", "~/p/a", odd)
        self.assertTrue(os.path.exists(gone))
        r = self.apply(pid)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(os.path.dirname(gone)))
        self.assertFalse(os.path.exists(odd))
        self.assertTrue(os.path.exists(kept))

    def test_wrong_id_or_edited_plan_removes_nothing(self):
        path = self.file("p/one")
        other = self.file("p/two")
        _, pid = self.preview(path)
        self.assertNotEqual(self.apply("0000000000").returncode, 0)
        plan = self.plan()
        plan["items"][0]["path"] = other
        with open(self.list + ".plan.json", "w") as f:
            json.dump(plan, f)
        self.assertNotEqual(self.apply(pid).returncode, 0)
        self.assertTrue(os.path.exists(path) and os.path.exists(other))

    def test_refuses_protected_relative_and_glob_paths(self):
        self.file("Library/Caches/app/x")
        self.file(".ssh/id_ed25519")
        self.file("a/one")
        out, pid = self.preview("/", "/System/Library", "/usr/bin/env", "~", "~/Library",
                                os.path.dirname(self.home), "~/.ssh/id_ed25519", "a/one",
                                "~/a/../a", "~/a/*", "~/missing")
        self.assertIsNone(pid)
        self.assertEqual(out.split("NOT be touched:")[1].count("\n  "), 11, out)

    def test_home_aliases_are_still_protected(self):
        self.file("Library/x")
        link = os.path.join(os.path.dirname(self.home), "alias")
        os.symlink(self.home, link)
        paths = [link + "/Library"]
        if os.path.exists(os.path.join(self.home, "LIBRARY")):  # case-insensitive disk
            paths.append("~/LIBRARY")
        self.assertIsNone(self.preview(*paths)[1])

    def test_symlink_is_removed_not_followed(self):
        target = self.file("real/data")
        link = os.path.join(self.home, "link")
        os.symlink(os.path.dirname(target), link)
        inner = self.file("junk/x")
        os.symlink(os.path.dirname(target), os.path.join(self.home, "junk/inner"))
        self.apply(self.preview(link, os.path.dirname(inner))[1])
        self.assertFalse(os.path.lexists(link) or os.path.exists(inner))
        self.assertTrue(os.path.exists(target))

    def test_nested_and_duplicate_entries_count_once(self):
        self.file("p/a/one", 100_000)
        self.preview("~/p/a", "~/p", "~/p/", "~/p/a/one")
        self.assertEqual([i["path"] for i in self.plan()["items"]], [self.home + "/p"])

    def test_replaced_item_is_skipped(self):
        path = self.file("p/one")
        _, pid = self.preview(path)
        os.rename(path, path + ".old")
        self.file("p/one")
        r = self.apply(pid)
        self.assertEqual(r.returncode, 1)
        self.assertIn("replaced since the preview", r.stdout)
        self.assertTrue(os.path.exists(path))

    def test_grown_item_is_skipped(self):
        path = self.file("p/one")
        _, pid = self.preview("~/p")
        self.file("p/new", 60_000_000)
        self.assertIn("grew from", self.apply(pid).stdout)
        self.assertTrue(os.path.exists(path))

    def test_hard_links(self):
        a = self.file("store/a", 1_000_000)
        os.makedirs(self.home + "/one")
        os.link(a, self.home + "/one/a")
        out, _ = self.preview("~/one")
        self.assertLess(self.plan()["items"][0]["size"], 500_000)
        self.assertIn("shared with files elsewhere", out)
        self.preview("~/one", "~/store")
        self.assertGreaterEqual(list(self.plan()["shared"].values())[0]["freed"], 1_000_000)

    @unittest.skipUnless(sys.platform == "darwin", "APFS only")
    def test_apfs_clones(self):
        a = self.file("store/a", 60_000_000)
        os.makedirs(self.home + "/one")
        if subprocess.run(["cp", "-c", a, self.home + "/one/a"], capture_output=True).returncode:
            self.skipTest("not APFS")
        out, _ = self.preview("~/one")
        self.assertLess(self.plan()["items"][0]["size"], 1_000_000)
        self.assertIn("shared with files elsewhere", out)
        self.run_script("scan.py", self.home, "--save", self.list + ".scan")
        with open(self.list + ".scan") as f:
            self.assertLess(json.load(f)["size"], 70_000_000)
        out, pid = self.preview("~/one", "~/store")
        self.assertIn("Frees about 60.", out)
        r = self.apply(pid)  # removing the first must not make the second look grown
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_git_warning_and_terminal_escapes(self):
        self.file("repo/.git/HEAD")
        bad = self.file("esc\x1b[31mred")
        out, _ = self.preview("~/repo", bad)
        self.assertIn("contains a git repository", out)
        self.assertNotIn("\x1b", out)

    @unittest.skipIf(os.geteuid() == 0, "root can remove anything")
    def test_refuses_what_would_fail_halfway(self):
        inner = self.file("app/locked/x")
        self.file("app/free")
        locked = os.path.dirname(inner)
        os.chmod(locked, 0o555)
        self.addCleanup(os.chmod, locked, 0o755)
        out, pid = self.preview("~/app", inner)
        self.assertIsNone(pid)
        self.assertIn("read-only", out)
        self.assertIn("needs administrator rights", out)

    @unittest.skipUnless(shutil.which("lsof"), "needs lsof")
    def test_items_in_use_are_refused(self):
        path, free = self.file("proj/node_modules/x"), self.file("proj/node_modules2/x")
        folder = os.path.dirname(path)
        hold = lambda **kw: subprocess.Popen([sys.executable, "-c", "print(1, flush=True); input()"],
                                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, **kw)

        def stop(p):
            p.communicate(b"\n")

        with open(path) as f:  # an open file; the similarly named folder is unaffected
            out, _ = self.preview(folder, os.path.dirname(free))
        self.assertIn("in use by", out)
        self.assertEqual([i["path"] for i in self.plan()["items"]], [os.path.dirname(free)])

        _, pid = self.preview(folder)
        p = hold(cwd=folder)  # a program that starts there after the preview
        p.stdout.readline()
        for mode in ("trash", "delete"):
            r = self.apply(pid, mode)
            self.assertIn(f"(pid {p.pid})", r.stdout)
            self.assertTrue(os.path.exists(path))
        stop(p)
        self.assertEqual(self.apply(pid).returncode, 0)
        self.assertFalse(os.path.exists(path))

    def test_run_needs_a_terminal(self):
        path = self.file("p/one")
        with open(self.list, "w") as f:
            f.write(path)
        self.assertNotEqual(self.run_script("cleanup.py", "run", self.list).returncode, 0)
        self.assertTrue(os.path.exists(path))


class Scan(Base):
    def test_total_matches_du_and_finds_things(self):
        self.file("proj/package.json")
        self.file("proj/node_modules/x/big.bin", 3_000_000)
        self.file("plain/target/data.bin", 2_000_000)  # no Cargo.toml: not build output
        os.link(self.home + "/plain/target/data.bin", self.home + "/plain/again.bin")
        self.file("Downloads/app.dmg", 2_000_000)
        save = self.home + "/../scan.json"
        r = self.run_script("scan.py", self.home, "--min-size", "1M", "--save", save)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(save) as f:
            data = json.load(f)
        du = int(subprocess.run(["du", "-sk", self.home], capture_output=True, text=True).stdout.split()[0])
        self.assertAlmostEqual(data["size"] / 1024, du, delta=8)
        self.assertEqual([a[1] for a in data["artifacts"] if "/Library/" not in a[1]],  # Apple's Python caches there
                         [self.home + "/proj/node_modules"])
        self.assertEqual([i[1] for i in data["installers"]], [self.home + "/Downloads/app.dmg"])
        r = self.run_script("scan.py", self.home + "/proj", "--load", save, "--min-size", "1M")
        self.assertIn("node_modules/", r.stdout)
        self.assertNotIn("app.dmg", r.stdout)

    def test_build_output_of_installed_tools_is_not_offered(self):
        self.file(".vscode/extensions/x/package.json")
        self.file(".vscode/extensions/x/node_modules/y", 2_000_000)
        r = self.run_script("scan.py", self.home, "--min-size", "1M")
        self.assertNotIn("npm/pnpm", r.stdout)


class Suggest(Base):
    def project(self, name, days, edited=None):
        self.file(name + "/package.json")
        self.file(name + "/src/a.js")
        self.file(name + "/node_modules/x/big", 2_000_000)
        for folder, dirs, files in os.walk(os.path.join(self.home, name), topdown=False):
            for f in files + ["."]:
                when = time.time() - 86400 * (edited if edited and f == "a.js" else days)
                os.utime(os.path.join(folder, f), (when, when))

    def test_only_idle_projects(self):
        self.project("old", 200)
        self.project("new", 5)
        self.project("edited", 200, edited=3)
        out = self.run_script("suggest.py", "builds", self.home, "--min-size", "1M")
        self.assertEqual(out.stderr, "")
        self.assertIn(self.home + "/old/node_modules", out.stdout)
        self.assertNotIn("/new", out.stdout)
        self.assertNotIn("/edited", out.stdout)

    def test_recent_commit_counts_and_tracked_output_is_flagged(self):
        def git(*a):
            subprocess.run(["git", "-C", self.home + "/repo", "-c", "user.name=t", "-c", "user.email=t@example.com",
                            "-c", "commit.gpgsign=false", *a], check=True, capture_output=True)
        self.project("repo", 200)
        git("init")
        git("add", "-f", ".")
        git("commit", "-m", "x")
        run = lambda: self.run_script("suggest.py", "builds", self.home, "--min-size", "1M").stdout
        self.assertNotIn("/repo", run())
        old = time.time() - 86400 * 100
        os.utime(self.home + "/repo/.git/logs/HEAD", (old, old))
        self.assertIn("TRACKED IN GIT", run())

    def test_duplicates(self):
        a = self.file("Downloads/movie.mp4", 2_000_000)
        copy = self.home + "/Downloads/movie (1).mp4"
        shutil.copyfile(a, copy)
        old = time.time() - 86400 * 9
        os.utime(copy, (old, old))  # older, but its name says it is the copy
        self.file("Downloads/same-size.mp4", 2_000_000)
        os.link(a, self.home + "/Downloads/hard-link.mp4")
        self.file("Desktop/Tool.app/Contents/x", 10)
        shutil.copyfile(a, self.home + "/Desktop/Tool.app/Contents/movie.mp4")
        with open(a, "rb") as f:  # same start and size, different end
            data = f.read()
        with open(self.home + "/Desktop/almost.mp4", "wb") as f:
            f.write(data[:-1] + bytes([data[-1] ^ 1]))
        self.file("Downloads/setup.dmg", 1000)
        r = self.run_script("suggest.py", "duplicates")
        self.assertEqual(r.stderr, "")
        self.assertIn("in 1 groups", r.stdout)
        self.assertRegex(r.stdout, r"keep\? .*/(movie|hard-link)\.mp4\n.*extra .*movie \(1\)\.mp4\n")
        self.assertNotIn("Tool.app", r.stdout)
        self.assertNotIn("same-size", r.stdout)
        self.assertIn("setup.dmg", r.stdout)

    def app(self, name, ident):
        path = self.file(f"Applications/{name}.app/Contents/Info.plist")
        with open(path, "wb") as f:
            plistlib.dump({"CFBundleIdentifier": ident, "CFBundleName": name}, f)
        return self.home + f"/Applications/{name}.app"

    @unittest.skipUnless(sys.platform == "darwin", "macOS only")
    def test_uninstall_lists_only_the_apps_own_data(self):
        self.app("Zorp Paint", "test.zorp.Paint")
        lib = self.home + "/Library/"
        mine = ["Preferences/test.zorp.Paint.plist", "Containers/test.zorp.paint/x", "Caches/test.zorp.Paint.helper/x",
                "Application Support/Zorp/Paint/x", "Logs/Zorp Paint/x"]
        other = ["Preferences/test.zorp.Painter.plist", "Application Support/Zorp/Other/x", "Caches/test.zorp/x"]
        for f in mine + other:
            self.file("Library/" + f)
        out = self.run_script("suggest.py", "uninstall", "zorp paint").stdout
        listed = {line.split("  ! ")[0].split("  ")[-1] for line in out.splitlines() if lib in line}
        self.assertEqual(listed, {lib + (m[:-2] if m.endswith("/x") else m) for m in mine}, out)

    @unittest.skipUnless(sys.platform == "darwin", "macOS only")
    def test_leftovers(self):
        for f in ("Caches/test.gone.App/x", "Caches/test.fresh.App/x", "Caches/com.apple.Thing/x",
                  "Caches/com.apple.finder.extra/x", "Logs/some.service.log", "Application Support/PlainName/x"):
            path = self.file("Library/" + f)
            old = time.time() - 86400 * (1 if "fresh" in f else 300)
            os.utime(path, (old, old))
            if f.endswith("/x"):
                os.utime(os.path.dirname(path), (old, old))
        r = self.run_script("suggest.py", "leftovers", "--min-size", "1")
        self.assertEqual(r.stderr, "")
        self.assertIn("for 1 IDs", r.stdout)
        self.assertIn(self.home + "/Library/Caches/test.gone.App", r.stdout)
        self.assertIn("1 IDs with recent changes", r.stdout)


if __name__ == "__main__":
    unittest.main()
