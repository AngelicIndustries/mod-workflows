import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import maintain  # noqa: E402

DONE = '[12:00:00] [Server thread/INFO]: Done (1.234s)! For help, type "help" or "?"'


class IgnoreFileTest(unittest.TestCase):
    def test_patterns_skip_comments_and_blank_lines(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            (project / ".github").mkdir()
            (project / maintain.IGNORE_FILE).write_text(
                "# held back\ncom.github.GTNewHorizons:Angelica\n\ncurse.maven:*  # all of CurseMaven\n")
            patterns = maintain.read_ignore(project)
        self.assertEqual(["com.github.GTNewHorizons:Angelica", "curse.maven:*"], patterns)
        self.assertTrue(maintain.ignored("com.github.GTNewHorizons:Angelica", patterns))
        self.assertTrue(maintain.ignored("curse.maven:archaicfix-677782", patterns))
        self.assertFalse(maintain.ignored("com.github.GTNewHorizons:Hodgepodge", patterns))

    def test_minecrafts_lwjgl_is_never_bumped(self):
        self.assertTrue(maintain.ignored("org.lwjgl.lwjgl:lwjgl", maintain.BUILTIN_IGNORES))
        self.assertTrue(maintain.ignored("org.mockito:mockito-core", maintain.BUILTIN_IGNORES))

    def test_no_file_ignores_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual([], maintain.read_ignore(Path(folder)))


RATE_LIMITED = ("> Could not resolve com.github.GTNewHorizons:Angelica:2.2.59.\n"
                "Caused by: org.gradle.internal.resource.transport.http.HttpErrorStatusCodeException: Could not GET "
                "'https://repo.maven.apache.org/maven2/com/github/GTNewHorizons/Angelica/2.2.59/Angelica-2.2.59.pom'. "
                "Received status code 429 from server: Too Many Requests")


class MavenOutageTest(unittest.TestCase):
    def test_rate_limits_and_server_errors_are_outages(self):
        self.assertEqual("repo.maven.apache.org (HTTP 429)", maintain.maven_outage(RATE_LIMITED))
        self.assertEqual("nexus.gtnewhorizons.com (HTTP 522)", maintain.maven_outage(
            "Could not HEAD 'https://nexus.gtnewhorizons.com/repository/public/a/b/1/b-1.pom'. "
            "Received status code 522 from server: <unknown>"))

    def test_cursemaven_403_is_a_rate_limit(self):
        self.assertEqual("cursemaven.com (HTTP 403)", maintain.maven_outage(
            "Could not GET 'https://cursemaven.com/curse/maven/x-1/2/x-1-2.pom'. "
            "Received status code 403 from server: Forbidden"))

    def test_403_elsewhere_is_not(self):
        self.assertEqual("", maintain.maven_outage(
            "Could not GET 'https://maven.example.com/a/b/1/b-1.pom'. Received status code 403 from server: Forbidden"))

    def test_timeouts_are_outages(self):
        self.assertEqual("gregtech.overminddl1.com (no answer)", maintain.maven_outage(
            "Could not GET 'https://gregtech.overminddl1.com/a/b/1/b-1.pom'.\n> Read timed out"))

    def test_spotless_settings_download_is_an_outage(self):
        self.assertEqual("raw.githubusercontent.com (HTTP 503)", maintain.maven_outage(
            "> Could not create task ':spotlessJava'.\n"
            "   > https://raw.githubusercontent.com/GTNewHorizons/ExampleMod1.7.10/0.2.2/gtnhShared/"
            "spotless.eclipseformat.xml\n     received http code 503\n"))

    def test_real_failures_are_not(self):
        self.assertEqual("", maintain.maven_outage("> Could not find com.github.GTNewHorizons:Angelica:2.2.59."))
        self.assertEqual("", maintain.maven_outage("error: cannot find symbol\n> Compilation failed"))
        self.assertEqual("", maintain.maven_outage("Loading...\nthe server did not finish starting"))

    def test_an_outage_runs_the_checks_again(self):
        results = [maintain.CheckResult(False, "assemble", RATE_LIMITED, "repo.maven.apache.org (HTTP 429)"),
                   maintain.CheckResult(True)]
        saved = maintain.checks_once, maintain.RETRY_DELAY
        maintain.checks_once, maintain.RETRY_DELAY = lambda project, timeout: results.pop(0), 0
        try:
            self.assertTrue(maintain.checks(Path("."), 300).ok)
        finally:
            maintain.checks_once, maintain.RETRY_DELAY = saved
        self.assertEqual([], results)

    def test_a_real_failure_runs_once(self):
        results = [maintain.CheckResult(False, "build and tests", "Compilation failed"), maintain.CheckResult(True)]
        saved = maintain.checks_once
        maintain.checks_once = lambda project, timeout: results.pop(0)
        try:
            self.assertFalse(maintain.checks(Path("."), 300).ok)
        finally:
            maintain.checks_once = saved
        self.assertEqual(1, len(results))

    def test_annotation_titles_are_escaped(self):
        with mock.patch("builtins.print") as printed:
            maintain.annotate("warning", "Couldn't check a:b, 2.0", "50% done\nnext")
        self.assertEqual("::warning title=Couldn't check a%3Ab%2C 2.0::50%25 done%0Anext", printed.call_args[0][0])


class ServerCheckTest(unittest.TestCase):
    def test_clean_start_and_stop_passes(self):
        self.assertIsNone(maintain.server_problem(DONE + "\nStopping server", []))

    def test_unfinished_start_fails(self):
        self.assertEqual("the server did not finish starting", maintain.server_problem("Loading...", []))

    def test_fatal_errors_fail(self):
        self.assertEqual("fatal errors were detected",
                         maintain.server_problem(DONE + "\nFatal errors were detected during the transition", []))

    def test_crash_report_fails_with_its_text(self):
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / "crash-2026-11-21_12.00.00-server.txt"
            report.write_text("java.lang.NoClassDefFoundError: Foo")
            problem = maintain.server_problem(DONE, [report])
        self.assertIn("NoClassDefFoundError", problem)


class ServerPortTest(unittest.TestCase):
    def test_port_replaces_an_existing_one_and_keeps_the_rest(self):
        with tempfile.TemporaryDirectory() as folder:
            properties = Path(folder) / "server.properties"
            properties.write_text("online-mode=true\nserver-port=25565\n")
            maintain.set_server_port(properties, 31000)
            self.assertEqual("online-mode=true\nserver-port=31000\n", properties.read_text())

    def test_free_port_is_usable(self):
        self.assertGreater(maintain.free_port(), 0)


class IsolationTest(unittest.TestCase):
    """test_bumps with the checks faked: a set of bumps fails when it contains a broken one."""

    def setUp(self):
        self.applied = []
        self.saved = (maintain.apply, maintain.checks, maintain.git)
        maintain.apply = lambda project, tools, state, bumps: self.applied.append(list(bumps)) or list(bumps)
        maintain.git = lambda project, *args: self.applied.append([]) or ""

    def tearDown(self):
        maintain.apply, maintain.checks, maintain.git = self.saved

    def fake_checks(self, broken, base_ok=True, down=(), base_down=False):
        """Sets with a bump in broken fail; with one in down, a Maven outage fails them."""
        def checks(project, timeout):
            current = self.applied[-1]
            if not current:
                if base_down:
                    return maintain.CheckResult(False, "assemble", RATE_LIMITED, "repo.maven.apache.org (HTTP 429)")
                return maintain.CheckResult(base_ok, "" if base_ok else "dev server", "base")
            if any(b.coordinate in down for b in current):
                return maintain.CheckResult(False, "assemble", RATE_LIMITED, "repo.maven.apache.org (HTTP 429)")
            bad = [b for b in current if b.coordinate in broken]
            return maintain.CheckResult(not bad, "dev server" if bad else "", "log")
        return checks

    def bumps(self):
        return [maintain.Bump(i, name, "1", "2") for i, name in enumerate(("a:a", "b:b", "c:c"))]

    def test_one_broken_bump_is_split_out(self):
        maintain.checks = self.fake_checks({"b:b"})
        report = maintain.test_bumps(Path("."), Path("."), Path("."), self.bumps(), 300)
        self.assertEqual(["a:a", "c:c"], [b.coordinate for b in report.passing])
        self.assertEqual(["b:b"], [b.coordinate for b, _ in report.failing])
        self.assertIsNone(report.baseline)
        self.assertIsNone(report.together)

    def test_all_passing_needs_one_run(self):
        maintain.checks = self.fake_checks(set())
        report = maintain.test_bumps(Path("."), Path("."), Path("."), self.bumps(), 300)
        self.assertEqual(3, len(report.passing))
        self.assertEqual(1, len(self.applied))

    def test_bumps_for_vanished_versions_become_the_base(self):
        def checks(project, timeout):
            current = [b.coordinate for b in self.applied[-1]]
            if "a:a" not in current:
                return maintain.CheckResult(False, "assemble", "Could not find a:a:1.")
            return maintain.CheckResult("b:b" not in current, "build", "log")
        maintain.checks = checks
        report = maintain.test_bumps(Path("."), Path("."), Path("."), self.bumps(), 300)
        self.assertIsNone(report.baseline)
        self.assertEqual(["a:a"], [b.coordinate for b in report.required])
        self.assertEqual(["a:a", "c:c"], [b.coordinate for b in report.passing])
        self.assertEqual(["b:b"], [b.coordinate for b, _ in report.failing])
        self.assertIn("(needed: 1 is gone from its Maven)", maintain.deps_pr_body(report.passing, report.required))

    def test_an_outage_blames_no_bump(self):
        maintain.checks = self.fake_checks({"b:b"}, down={"c:c"})
        report = maintain.test_bumps(Path("."), Path("."), Path("."), self.bumps(), 300)
        self.assertEqual(["a:a"], [b.coordinate for b in report.passing])
        self.assertEqual(["b:b"], [b.coordinate for b, _ in report.failing])
        self.assertEqual(["c:c"], [b.coordinate for b, _ in report.untested])
        body = maintain.deps_pr_body(report.passing, report.required, [b for b, _ in report.untested])
        self.assertIn("A Maven was unreachable while checking `c:c` 2, so the next run tries again.", body)

    def test_an_outage_without_updates_is_no_baseline_failure(self):
        maintain.checks = self.fake_checks({"b:b"}, base_down=True)
        report = maintain.test_bumps(Path("."), Path("."), Path("."), self.bumps(), 300)
        self.assertEqual("repo.maven.apache.org (HTTP 429)", report.baseline.outage)
        self.assertEqual([], report.failing)

    def test_bumps_that_only_break_together_are_reported(self):
        def checks(project, timeout):
            return maintain.CheckResult(len(self.applied[-1]) != 3, "build", "log")
        maintain.checks = checks
        report = maintain.test_bumps(Path("."), Path("."), Path("."), self.bumps(), 300)
        self.assertEqual(3, len(report.passing))
        self.assertIsNotNone(report.together)

    def test_a_broken_mod_blames_no_bump(self):
        maintain.checks = self.fake_checks({"b:b"}, base_ok=False)
        report = maintain.test_bumps(Path("."), Path("."), Path("."), self.bumps(), 300)
        self.assertIsNotNone(report.baseline)
        self.assertEqual([], report.failing)
        self.assertEqual([], report.passing)


class BuildscriptFilesTest(unittest.TestCase):
    """What a buildscript update commits, in a real repository."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.project = Path(self.folder.name)
        self.git("init", "-q")
        (self.project / ".gitattributes").write_text("* text eol=lf\n*.jar binary\n")
        (self.project / "gradle.properties").write_text("# The mod's own comment\nmodId = test\n")
        (self.project / "settings.gradle.kts").write_text('id("gtnhsettingsconvention") version("2.0.36")\n')
        self.git("add", ".")
        # Committed with CRLF before the attributes applied, like mo-creatures-legacy's lang file and stray class
        (self.project / "zh_CN.lang").write_bytes(b"a=b\r\nc=d\r\n")
        (self.project / "Snake.class").write_bytes(b"\xca\xfe\xba\xbe\r\n\x00")
        self.git("-c", "core.autocrlf=false", "update-index", "--add", "--cacheinfo",
                 "100644," + self.blob("zh_CN.lang") + ",zh_CN.lang")
        self.git("update-index", "--add", "--cacheinfo", "100644," + self.blob("Snake.class") + ",Snake.class")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")

    def tearDown(self):
        self.folder.cleanup()

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.project, check=True, capture_output=True, text=True).stdout

    def blob(self, path):
        return self.git("hash-object", "-w", "--no-filters", path).strip()

    def test_only_real_changes_are_committed_and_properties_stay(self):
        (self.project / "settings.gradle.kts").write_text('id("gtnhsettingsconvention") version("2.0.37")\n')
        (self.project / "gradle.properties").write_text("# GTNH's template\nmodId = test\ncurseForgeEnvironments =\n")
        (self.project / "gradle").mkdir()
        (self.project / "gradle" / "gradle-daemon-jvm.properties").write_text("toolchainVersion=25\n")
        # Touching the CRLF files makes git status list them, as it does in a fresh CI checkout
        os.utime(self.project / "zh_CN.lang", None)
        os.utime(self.project / "Snake.class", None)
        maintain.keep_properties(self.project)
        changed = sorted(maintain.changed_files(self.project))
        self.assertEqual(["gradle/gradle-daemon-jvm.properties", "settings.gradle.kts"], changed)
        self.assertEqual("# The mod's own comment\nmodId = test\n", (self.project / "gradle.properties").read_text())


class ClientOnlyTest(unittest.TestCase):
    def test_client_only_skips_the_dev_server(self):
        commands = []
        saved = maintain.run, maintain.CLIENT_ONLY
        maintain.run = lambda command, cwd, *rest: commands.append(command) or (0, "")
        maintain.CLIENT_ONLY = True
        try:
            with tempfile.TemporaryDirectory() as folder:
                self.assertTrue(maintain.checks(Path(folder), 300).ok)
        finally:
            maintain.run, maintain.CLIENT_ONLY = saved
        self.assertTrue(any("build" in command for command in commands))
        self.assertFalse(any("runServer" in command for command in commands))


class IssuesOffTest(unittest.TestCase):
    def test_reports_go_to_the_summary(self):
        github = maintain.GitHub.__new__(maintain.GitHub)
        github.project, github.dry_run, github.issues = Path("."), False, False
        with tempfile.TemporaryDirectory() as folder:
            summary = Path(folder) / "summary.md"
            os.environ["GITHUB_STEP_SUMMARY"] = str(summary)
            try:
                github.upsert_issue("dependency update", "a:b", "Updating a:b breaks the build", "the log")
                github.close_issues("dependency update", [], "fixed")
            finally:
                del os.environ["GITHUB_STEP_SUMMARY"]
            self.assertIn("## Updating a:b breaks the build", summary.read_text())


class TextTest(unittest.TestCase):
    def test_issue_names_the_dependency_and_stage(self):
        bump = maintain.Bump(1, "com.github.GTNewHorizons:Angelica", "2.2.17", "2.2.46")
        result = maintain.CheckResult(False, "dev server", "\n".join("line " + str(i) for i in range(200)))
        title, body = maintain.deps_issue(bump, result)
        self.assertEqual("Updating com.github.GTNewHorizons:Angelica to 2.2.46 breaks the dev server", title)
        self.assertIn("line 199", body)
        self.assertNotIn("line 100\n", body)
        self.assertIn(maintain.IGNORE_FILE, body)

    def test_pr_body_lists_every_bump(self):
        body = maintain.deps_pr_body([maintain.Bump(1, "a:b", "1", "2"), maintain.Bump(2, "c:d", "3", "id", "4.0")])
        self.assertIn("| `a:b` | 1 | 2 |", body)
        self.assertIn("| `c:d` | 3 | 4.0 |", body)

    def test_buildscript_version_comes_from_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            (project / "settings.gradle.kts").write_text(
                'plugins {\n    id("com.gtnewhorizons.gtnhsettingsconvention") version("2.0.34")\n}\n')
            self.assertEqual("2.0.34", maintain.buildscript_version(project))

    def test_buildscript_version_reads_groovy_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            (project / "settings.gradle").write_text(
                "plugins {\n    id 'com.gtnewhorizons.gtnhsettingsconvention' version '1.0.38'\n}\n")
            self.assertEqual("1.0.38", maintain.buildscript_version(project))

    def test_gradle_properties_unescape_colons(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            (project / "gradle.properties").write_text(
                "# comment\nmodrinthProjectId = 1viIIPBy\n67minecraftRelations = required-project\\:unimixins\n"
                "curseForgeProjectId =\n")
            values = maintain.gradle_properties(project)
        self.assertEqual("1viIIPBy", values["modrinthProjectId"])
        self.assertEqual("required-project:unimixins", values["67minecraftRelations"])
        self.assertEqual("", values["curseForgeProjectId"])


if __name__ == "__main__":
    unittest.main()
