"""NAS Panel local checks. Use existing tools and dependencies; do not deploy."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import os
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent.parent
SOURCE_SETS = {
    "server/app": {".py"},
    "server/tests": {".py"},
    "server/tools": {".py"},
    "web/src": {".ts", ".tsx", ".css"},
    "web/tests": {".mjs", ".jsx"},
    "deploy/enrollment/systemd": {".service", ".timer", ".example"},
    "tools/tests": {".py"},
}
STATIC_FILES = (
    "tools/check_local.py", "tools/browser_smoke.mjs",
    "deploy/docker-inventory/collect.py", "deploy/docker-inventory/test_collect.py",
    "deploy/docker-inventory/host_metrics.py",
    "web/package.json", "web/package-lock.json", "web/index.html",
    "web/tsconfig.json", "web/tsconfig.contracts.json", "web/vite.config.ts",
    "web/postcss.config.js", "web/tailwind.config.js",
    "deploy/authelia/init.sh", "deploy/authelia/create-oidc-client.sh",
    "deploy/authelia/configuration.example.yml", "deploy/authelia/compose.yml",
    "deploy/authelia/users_database.example.yml", "deploy/isolated/smoke_user.py",
    "deploy/isolated/smoke_browser.py", "deploy/isolated/test_smoke_browser.py",
    "deploy/isolated/haproxy.cfg",
)


@dataclass(frozen=True)
class Step:
    label: str
    status: str
    detail: str = ""
    required: bool = True


@dataclass(frozen=True)
class BrowserCheck:
    engine: str
    executable: Path | None
    module: Path | None


def _copy_source(root: Path, target: Path, relative: Path) -> None:
    source = root / relative
    if not source.is_file() or source.resolve() != source:
        raise ValueError(f"Expected a regular source file without symlinks: {relative}")
    dest = target / relative
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, dest)


def prepare(root: Path, target: Path) -> bool:
    """Copy allowlisted source files only; link existing frontend dependencies."""
    root = root.resolve()
    for name in STATIC_FILES:
        _copy_source(root, target, Path(name))
    for name, extensions in SOURCE_SETS.items():
        directory = root / name
        if not directory.is_dir() or directory.resolve() != directory:
            raise ValueError(f"Expected a source directory without symlinks: {name}")
        for path in sorted(directory.rglob("*")):
            if path.suffix in extensions:
                _copy_source(root, target, path.relative_to(root))

    # Empty test-only dotenv/Compose environment. Do not copy any runtime data.
    (target / "server" / ".env").touch()
    (target / "deploy" / "authelia" / "acceptance.env").write_text("AUTHELIA_IMAGE_TAG=latest\n", encoding="utf-8")

    dependencies = root / "web" / "node_modules"
    if not dependencies.is_dir():
        return False
    modules = target / "web" / "node_modules"
    modules.mkdir()
    # Keep writable Vite/cache folders local to the scratch directory.
    for entry in dependencies.iterdir():
        if not entry.name.startswith(".") or entry.name == ".bin":
            (modules / entry.name).symlink_to(entry, target_is_directory=entry.is_dir())
    return True


def fixture_env(target: Path) -> dict[str, str]:
    home = target / "home"
    home.mkdir()
    npm_user, npm_global = home / "npm-user.conf", home / "npm-global.conf"
    npm_user.touch()
    npm_global.touch()
    return {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(home),
        "LANG": "C.UTF-8",
        "APP_ENV": "test",
        "DOCKER_SOCK": "none",
        "DOCKER_CONFIG": str(home / ".docker"),
        "WEATHER_ENABLE": "0",
        "UPDATES_ENABLE": "0",
        "NPM_CONFIG_USERCONFIG": str(npm_user),
        "NPM_CONFIG_GLOBALCONFIG": str(npm_global),
        "NPM_CONFIG_OFFLINE": "true",
        "NPM_CONFIG_UPDATE_NOTIFIER": "false",
    }


def run_step(label: str, command: list[str], cwd: Path, env: dict[str, str], *,
             required: bool = True, timeout: float | None = None) -> Step:
    print(f"\n== {label} ==", flush=True)
    try:
        options = {"timeout": timeout} if timeout is not None else {}
        result = subprocess.run(command, cwd=cwd, env=env, check=False, **options)
    except subprocess.TimeoutExpired as error:
        return Step(label, "FAILED", f"Exceeded {error.timeout:g}s limit", required)
    except FileNotFoundError:
        return Step(label, "SKIPPED", f"Executable not found: {command[0]}", required)
    except OSError as error:
        return Step(label, "FAILED", str(error), required)
    if result.returncode:
        return Step(label, "FAILED", f"Exit code {result.returncode}", required)
    return Step(label, "PASSED", required=required)


def browser_check(target: Path, env: dict[str, str], browser: BrowserCheck | None, build_passed: bool) -> Step:
    label = "Local browser fixture"
    if browser is None:
        return Step(label, "SKIPPED", "Not requested; use --browser", required=False)
    if not build_passed:
        return Step(label, "SKIPPED", "A successful frontend build is required")
    executable = browser.executable
    module = browser.module or target / "web" / "node_modules" / "playwright" / "index.mjs"
    if executable is None or not executable.is_file() or not os.access(executable, os.X_OK):
        return Step(label, "SKIPPED", "Existing --browser-executable is required")
    if not module.is_file():
        return Step(label, "SKIPPED", "Existing Playwright module unavailable; use --playwright-module")
    return run_step(label, [
        "node", "tools/browser_smoke.mjs", browser.engine, str(executable.resolve()),
        str(module.resolve()), str(target / "web" / "dist"),
    ], target, env, timeout=60)


def run_checks(target: Path, env: dict[str, str], *, dependencies: bool, compose: bool,
               browser: BrowserCheck | None = None) -> list[Step]:
    server, web = target / "server", target / "web"
    steps = [
        run_step("Python version", [sys.executable, "--version"], target, env),
        run_step("Backend compile", [sys.executable, "-m", "compileall", "-q", "app", "tools", "tests"], server, env),
        run_step("Backend unit and regression tests", [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"], server, env),
        run_step("Docker inventory exporter fixture tests", [sys.executable, "-m", "unittest", "discover", "-s", "deploy/docker-inventory", "-v"], target, env),
        run_step("Local runner unit tests", [sys.executable, "-m", "unittest", "discover", "-s", "tools/tests", "-v"], target, env),
    ]
    node = run_step("Node version", ["node", "--version"], web, env)
    steps.append(node)
    build_passed = False
    if dependencies and node.status == "PASSED":
        tests = sorted(test.relative_to(web).as_posix() for test in (web / "tests").glob("*.test.mjs"))
        if tests:
            steps.append(run_step("Frontend unit and regression tests", ["node", "--test", "--test-concurrency=1", *tests], web, env))
        else:
            steps.append(Step("Frontend unit and regression tests", "FAILED", "No test files found"))
        build = run_step("Frontend typecheck and build", ["npm", "run", "build"], web, env)
        steps.append(build)
        build_passed = build.status == "PASSED"
    else:
        detail = "web/node_modules missing" if not dependencies else "Node unavailable"
        steps += [Step(label, "SKIPPED", detail) for label in ("Frontend unit and regression tests", "Frontend typecheck and build")]

    steps.append(browser_check(target, env, browser, build_passed))

    steps.append(run_step("Isolated OIDC browser fixture unit tests", [
        sys.executable, "-m", "unittest", "discover", "-s", "deploy/isolated", "-p", "test_smoke_browser.py", "-v",
    ], target, env))
    deploy = target / "deploy" / "authelia"
    for script in ("init.sh", "create-oidc-client.sh"):
        steps.append(run_step(f"Authelia {script} shell syntax", ["bash", "-n", script], deploy, env))
    if compose:
        probe = run_step("Docker Compose version", ["docker", "compose", "version"], deploy, env, required=False)
        if probe.status == "PASSED":
            steps.append(probe)
            steps.append(run_step("Authelia Compose static config", [
                "docker", "compose", "--env-file", "acceptance.env", "-f", "compose.yml", "config", "--quiet",
            ], deploy, env))
        else:
            steps.append(Step("Authelia Compose static config", "SKIPPED", "Local Docker Compose unavailable"))
    else:
        steps.append(Step("Authelia Compose static config", "SKIPPED", "Not requested; use --compose", required=False))
    steps.extend((
        Step("Authelia native config validation", "SKIPPED", "No isolated rendered config check in this runner", required=False),
        Step("HAProxy native config validation", "SKIPPED", "R09 fixture checked structurally; native syntax not run", required=False),
        Step("Real OIDC, browser integration and NAS deployment", "SKIPPED", "Require separate environment acceptance", required=False),
    ))
    return steps


def performance_check(target: Path, env: dict[str, str]) -> list[Step]:
    """Run each timed case in its own process, without the browser, CI or a listener."""
    cases = (("idle", 0), *(("ws", n) for n in (1, 2, 5)), *(("poll", n) for n in (1, 2, 5)))
    print("Offline ASGI fixture: process CPU/endpoint RSS and application payload; not on-wire or N150", flush=True)
    steps = [run_step("Python version", [sys.executable, "--version"], target, env)]
    for transport, clients in cases:
        step = run_step(f"ASGI fixture {transport} ({clients} clients)", [
            sys.executable, "-m", "tools.measure_panel_fixture", transport, str(clients), "12",
        ], target / "server", env, timeout=25)
        steps.append(step)
        if step.status != "PASSED":
            break
    return steps


def summarize(steps: list[Step]) -> int:
    print("\n== Local checks ==", flush=True)
    for step in steps:
        detail = f" ({step.detail})" if step.detail else ""
        print(f"{step.status:8} {step.label}{detail}")
    if any(step.status == "FAILED" for step in steps):
        return 1
    if any(step.status == "SKIPPED" and step.required for step in steps):
        return 2
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--performance", action="store_true",
                        help="Only run the offline sustained ASGI baseline (~90s)")
    parser.add_argument("--compose", action="store_true", help="Also validate Compose syntax using already installed local Docker Compose")
    parser.add_argument("--browser", choices=("chromium", "firefox"), help="Run the offline browser fixture with an installed engine")
    parser.add_argument("--browser-executable", type=Path, help="Path to an existing browser executable")
    parser.add_argument("--playwright-module", type=Path, help="Path to an existing Playwright entry point (e.g. index.mjs)")
    args = parser.parse_args()
    if not args.browser and (args.browser_executable or args.playwright_module):
        parser.error("--browser-executable and --playwright-module require --browser")
    if args.performance and (args.compose or args.browser):
        parser.error("--performance is a standalone fixture; omit --compose and --browser")
    browser = BrowserCheck(args.browser, args.browser_executable, args.playwright_module) if args.browser else None
    with TemporaryDirectory(prefix="nas-panel-check-") as temporary:
        target = Path(temporary).resolve()
        try:
            dependencies = prepare(ROOT, target)
            env = fixture_env(target)
        except (OSError, ValueError) as error:
            return summarize([Step("Isolated test workspace", "FAILED", str(error))])
        if args.performance:
            return summarize(performance_check(target, env))
        return summarize(run_checks(target, env, dependencies=dependencies, compose=args.compose, browser=browser))


if __name__ == "__main__":
    raise SystemExit(main())
