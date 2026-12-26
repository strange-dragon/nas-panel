"""Verify status/exit behavior and the environment boundary without running tools."""
from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import check_local as runner


class RunnerTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "source"
        self.target = Path(temporary.name).resolve() / "scratch"
        self.target.mkdir()
        for name in runner.STATIC_FILES:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("fixture", encoding="utf-8")
        for name in runner.SOURCE_SETS:
            (self.root / name).mkdir(parents=True, exist_ok=True)
        (self.root / "server/app/example.py").write_text("fixture = 1", encoding="utf-8")
        (self.root / "web/tests/example.test.mjs").touch()
        (self.root / "web/tests/fixtures").mkdir()
        (self.root / "web/tests/fixtures/example.jsx").touch()
        (self.root / "deploy/enrollment/systemd/example.service").touch()

    def test_only_allowed_source_and_sanitized_env_reach_workspace(self):
        ignored = ("server/.env", "server/app/.env.test", "server/data/auth.sqlite3",
                   "web/.env.local", "web/src/.env", "deploy/authelia/config/secrets/key", "web/.npmrc")
        for name in ignored:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("synthetic-live-configuration", encoding="utf-8")
        dependencies = self.root / "web/node_modules"
        for name in (".bin", ".vite", "vite"):
            (dependencies / name).mkdir(parents=True)
        self.assertTrue(runner.prepare(self.root, self.target))
        self.assertEqual((self.target / "server/.env").read_bytes(), b"")
        self.assertFalse(any((self.target / name).exists() for name in ignored if name != "server/.env"))
        self.assertTrue((self.target / "web/node_modules/.bin").is_symlink())
        self.assertTrue((self.target / "web/node_modules/vite").is_symlink())
        self.assertFalse((self.target / "web/node_modules/.vite").exists())
        self.assertTrue((self.target / "server/app/example.py").is_file())
        self.assertTrue((self.target / "web/tests/fixtures/example.jsx").is_file())
        self.assertTrue((self.target / "deploy/enrollment/systemd/example.service").is_file())
        self.assertTrue((self.target / "deploy/docker-inventory/host_metrics.py").is_file())
        with patch.dict(os.environ, {"SESSION_SECRET": "fixture", "AUTH_DB_PATH": "/synthetic",
                                     "DOCKER_HOST": "tcp://192.0.2.1", "NPM_TOKEN": "fixture"}):
            env = runner.fixture_env(self.target)
        self.assertTrue({"SESSION_SECRET", "AUTH_DB_PATH", "DOCKER_HOST", "NPM_TOKEN"}.isdisjoint(env))
        self.assertEqual(env["HOME"], str(self.target / "home"))
        self.assertEqual(env["DOCKER_SOCK"], "none")

    def test_symlinked_source_is_rejected(self):
        source = self.root / "web/src/leak.ts"
        source.symlink_to(self.root / "server/app/example.py")
        with self.assertRaisesRegex(ValueError, "without symlinks"):
            runner.prepare(self.root, self.target)

    def test_run_step_distinguishes_missing_nonzero_and_success(self):
        command = ["fake", "version"]
        env = {"PATH": "/example"}
        with patch.object(runner.subprocess, "run", side_effect=FileNotFoundError), redirect_stdout(StringIO()):
            self.assertEqual(runner.run_step("Check", command, self.target, env).status, "SKIPPED")
        for exit_code, status in ((0, "PASSED"), (44, "FAILED")):
            with patch.object(runner.subprocess, "run", return_value=CompletedProcess(command, exit_code)) as run, redirect_stdout(StringIO()):
                self.assertEqual(runner.run_step("Check", command, self.target, env).status, status)
            run.assert_called_once_with(command, cwd=self.target, env=env, check=False)

    def test_runner_timeout_is_a_failure(self):
        command = ["node", "tools/browser_smoke.mjs"]
        with patch.object(runner.subprocess, "run", side_effect=TimeoutExpired(command, 60)), redirect_stdout(StringIO()):
            result = runner.run_step("Local browser fixture", command, self.target, {}, timeout=60)
        self.assertEqual((result.status, result.detail), ("FAILED", "Exceeded 60s limit"))

    def test_exit_codes_do_not_paint_unrun_stages_as_passed(self):
        scenarios = [
            ([runner.Step("required", "PASSED"), runner.Step("optional", "SKIPPED", required=False)], 0),
            ([runner.Step("missing tool", "SKIPPED")], 2),
            ([runner.Step("missing tool", "SKIPPED"), runner.Step("regression", "FAILED")], 1),
        ]
        for steps, code in scenarios:
            with self.subTest(code=code), redirect_stdout(StringIO()) as out:
                self.assertEqual(runner.summarize(steps), code)
                for step in steps:
                    self.assertRegex(out.getvalue(), rf"{step.status}\s+{step.label}")

    def test_default_requests_no_docker_and_requested_compose_runs_config_only(self):
        runner.prepare(self.root, self.target)

        def success(label, command, cwd, env, **kwargs):
            return runner.Step(label, "PASSED", **kwargs)

        with patch.object(runner, "run_step", side_effect=success) as tool:
            steps = runner.run_checks(self.target, {}, dependencies=False, compose=False)
            self.assertEqual([s.status for s in steps if s.label.startswith("Frontend")], ["SKIPPED", "SKIPPED"])
            self.assertFalse(any(call.args[1][0] == "docker" for call in tool.call_args_list))

            tool.reset_mock()
            steps = runner.run_checks(self.target, {}, dependencies=True, compose=True)
            docker = [call.args[1] for call in tool.call_args_list if call.args[1][0] == "docker"]
            self.assertEqual(docker, [
                ["docker", "compose", "version"],
                ["docker", "compose", "--env-file", "acceptance.env", "-f", "compose.yml", "config", "--quiet"],
            ])
            self.assertEqual(next(s.status for s in steps if s.label == "Authelia native config validation"), "SKIPPED")
            self.assertEqual(next(s.status for s in steps if s.label == "HAProxy native config validation"), "SKIPPED")

        with patch.object(runner, "run_step", side_effect=lambda label, *_args, **_kwargs: runner.Step(
                label, "SKIPPED" if label == "Docker Compose version" else "PASSED")):
            steps = runner.run_checks(self.target, {}, dependencies=True, compose=True)
        with redirect_stdout(StringIO()):
            self.assertEqual(runner.summarize(steps), 2)

    def test_browser_fixture_is_opt_in_and_missing_prerequisites_skip(self):
        none = runner.browser_check(self.target, {}, None, build_passed=True)
        self.assertEqual((none.status, none.required), ('SKIPPED', False))
        browser = runner.BrowserCheck("firefox", self.target / "no-browser", None)
        missing_build = runner.browser_check(self.target, {}, browser, build_passed=False)
        missing_browser = runner.browser_check(self.target, {}, browser, build_passed=True)
        self.assertEqual((missing_build.status, missing_browser.status), ("SKIPPED", "SKIPPED"))
        self.assertIn("build", missing_build.detail)
        self.assertIn("browser-executable", missing_browser.detail)
        with redirect_stdout(StringIO()):
            self.assertEqual(runner.summarize([missing_browser]), 2)
        self.assertTrue(missing_browser.required)

    def test_browser_fixture_invokes_existing_tools_with_sandboxed_dist_and_deadline(self):
        executable = self.target / "local-firefox"
        executable.touch(mode=0o700)
        browser = runner.BrowserCheck("firefox", executable, self.target / "playwright.mjs")
        missing_module = runner.browser_check(self.target, {}, browser, build_passed=True)
        self.assertEqual((missing_module.status, missing_module.required), ("SKIPPED", True))
        browser.module.touch()
        with patch.object(runner, "run_step", return_value=runner.Step("Local browser fixture", "PASSED")) as run:
            self.assertEqual(runner.browser_check(self.target, {"HOME": "isolated"}, browser, build_passed=True).status, "PASSED")
        run.assert_called_once_with("Local browser fixture", [
            "node", "tools/browser_smoke.mjs", "firefox", str(executable), str(browser.module),
            str(self.target / "web" / "dist"),
        ], self.target, {"HOME": "isolated"}, timeout=60)

    def test_performance_uses_only_bounded_isolated_worker_cases(self):
        runner.prepare(self.root, self.target)
        env = runner.fixture_env(self.target)
        with patch.object(runner, "run_step", side_effect=lambda label, *_args, **_kwargs:
                          runner.Step(label, "PASSED")) as tool, redirect_stdout(StringIO()):
            steps = runner.performance_check(self.target, env)
        cases = [("idle", "0"), *(("ws", str(n)) for n in (1, 2, 5)),
                 *(("poll", str(n)) for n in (1, 2, 5))]
        self.assertEqual(len(steps), len(cases) + 1)
        for call, (mode, n) in zip(tool.call_args_list[1:], cases):
            self.assertEqual(call.args[1], [runner.sys.executable, "-m", "tools.measure_panel_fixture", mode, n, "12"])
            self.assertEqual(call.args[2:], (self.target / "server", env))
            self.assertEqual(call.kwargs, {"timeout": 25})
