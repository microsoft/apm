# Root conftest.py -- shared pytest configuration
#
# Test directory structure:
#   tests/unit/          -- Fast isolated unit tests (default CI scope)
#   tests/integration/   -- E2E tests requiring network / external services
#   tests/acceptance/    -- Acceptance criteria tests
#   tests/benchmarks/    -- Performance benchmarks (excluded by default)
#   tests/test_*.py      -- Root-level tests (mixed unit/integration)
#
# Quick reference:
#   uv run pytest tests/unit tests/test_console.py -x   # CI-equivalent fast run
#   uv run pytest                                         # Full suite
#   uv run pytest -m benchmark                            # Benchmarks only
#
# Path.home() override (top of file, runs at conftest import time on every
# pytest-xdist worker): the windows-2025-vs2026 GitHub-hosted runner does not
# seed USERPROFILE / HOMEDRIVE / HOMEPATH for pytest-xdist worker subprocesses,
# so Path.home() raises RuntimeError. Earlier attempts patched only the env
# vars in tests/unit/conftest.py, but at least one xdist worker (gw2) still
# evaluated Path.home() before that conftest's import-time mutation took
# effect. Override Path.home() directly here -- the root conftest is loaded
# by every worker before any test in any test directory runs, so this is
# the earliest hook we have without writing a pytest plugin.

import contextlib
import functools
import os
import tempfile
from pathlib import Path

import pytest


@pytest.fixture
def valid_hook_package(tmp_path: Path) -> Path:
    """Materialize the minimum valid manifestless hook package."""
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "lint.json").write_text(
        '{"hooks":{"preToolUse":[{"bash":"echo fixture"}]}}', encoding="utf-8"
    )
    return tmp_path


_TMP_HOME = Path(tempfile.mkdtemp(prefix="apm-test-home-"))
# Taken before HOME is repointed below: the real home the session must not change (#5594).
from tests.utils.real_home_guard import RealHomeGuard, real_home, real_root_env  # noqa: E402
from tests.utils.source_tree_guard import require_local_apm_cli  # noqa: E402

# Before any conftest or test module imports apm_cli: refuse another checkout's (#5808).
require_local_apm_cli(Path(__file__).resolve().parent.parent)

_REAL_HOME = real_home()
_REAL_ROOT_ENV = real_root_env()


def _ensure_home_env(home: Path) -> None:
    home_str = str(home)
    os.environ["HOME"] = home_str
    if os.name == "nt":
        os.environ["USERPROFILE"] = home_str
        drive, _, tail = home_str.partition(":")
        if tail:
            os.environ["HOMEDRIVE"] = f"{drive}:"
            os.environ["HOMEPATH"] = tail


_ensure_home_env(_TMP_HOME)
# User-scope harness roots honor these variables; keep a developer's value
# from redirecting tests that expect the default roots, or from pointing a
# user-scope cell at a real harness directory. This module must not import
# apm_cli, so the names are listed here; a quality test holds the list equal
# to the registry (apm_cli.integration.targets.USER_ROOT_VARIABLES).
SCRUBBED_USER_ROOT_VARIABLES = (
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
    "COPILOT_HOME",
    "HERMES_HOME",
    "PI_CODING_AGENT_DIR",
    "XDG_CONFIG_HOME",
)
for _user_root_variable in SCRUBBED_USER_ROOT_VARIABLES:
    os.environ.pop(_user_root_variable, None)
# Adapters that root outside HOME (IntelliJ: %LOCALAPPDATA% on Windows,
# $XDG_CONFIG_HOME elsewhere) must land in the temporary home too, or a test
# that only isolates one platform's variable writes the real one (#5594).
for _xdg_variable in ("XDG_CONFIG_HOME", "XDG_DATA_HOME"):
    os.environ.pop(_xdg_variable, None)
if os.name == "nt":
    os.environ["LOCALAPPDATA"] = str(_TMP_HOME / "AppData" / "Local")
    os.environ["APPDATA"] = str(_TMP_HOME / "AppData" / "Roaming")
# The session values; each test gets its own under its home (windows_app_data).
_APP_DATA_VARIABLES = ("LOCALAPPDATA", "APPDATA")
_SESSION_APP_DATA = {name: os.environ.get(name) for name in _APP_DATA_VARIABLES}
# A developer's APM_HOME must not redirect user-scope metadata during tests.
os.environ.pop("APM_HOME", None)
# A lifecycle law switched off in CI credits nothing; read before CI is dropped below.
try:  # a copied mini-tree without the lifecycle laws (a mutation harness) has none to arm
    from tests.lifecycle.law_c import disabled_in_ci as _laws_off_in_ci
except ModuleNotFoundError as missing:
    if missing.name not in ("tests.lifecycle", "tests.lifecycle.law_c"):
        raise  # a broken law, never a silently disarmed one
    _LAWS_OFF_IN_CI: list[str] = []
else:
    _LAWS_OFF_IN_CI = _laws_off_in_ci(os.environ)
# A runner's CI makes `apm install` frozen (req-lk-018); tests that need it set it.
os.environ.pop("CI", None)
# The session's home roots; a broader fixture that moves them owns them (#5425).
_SESSION_HOME_ROOTS = tuple(os.environ.get(key) for key in ("HOME", "USERPROFILE", "APM_HOME"))

# Git must not reach the host's credential helpers (osxkeychain on macOS):
# a blocked helper stalls each `git credential fill` until its timeout and
# outlives the killed git (#5474). See tests/utils/credential_helpers.py.
from tests.utils import credential_helpers as _credential_helpers  # noqa: E402
from tests.utils import gh_cli_guard as _gh_cli_guard  # noqa: E402

_credential_helpers.isolate_git_credential_helpers(Path(tempfile.mkdtemp(prefix="apm-test-git-")))


def _hermetic_home(_cls=Path) -> Path:
    """Resolve a home dir without ever raising.

    Honors HOME / USERPROFILE / HOMEDRIVE+HOMEPATH so per-test
    `monkeypatch.setenv("HOME", ...)` (or its Windows-trio equivalent)
    keeps working. Falls back to a hermetic tmp dir only when the env
    is empty -- which is the windows-2025-vs2026 xdist worker case.
    """
    home = os.environ.get("HOME")
    if not home and os.name == "nt":
        home = os.environ.get("USERPROFILE")
        if not home:
            drive = os.environ.get("HOMEDRIVE", "")
            tail = os.environ.get("HOMEPATH", "")
            if tail:
                home = drive + tail
    return Path(home) if home else _TMP_HOME


# Override Path.home() so any code path -- production or test -- that calls
# it during the test run gets the hermetic tmp dir, regardless of whether
# the runner subprocess inherited a usable HOME / USERPROFILE.
Path.home = classmethod(_hermetic_home)  # type: ignore[method-assign]


# Same problem, different code path: Path("~/pkg").expanduser() goes through
# ntpath.expanduser, which raises RuntimeError("Could not determine home
# directory.") on the windows-2025-vs2026 runner when USERPROFILE and
# HOMEPATH are both absent. Production code (e.g. install.package_resolution
# user_scope_rejection_reason) relies on expanduser to detect that ~/pkg is
# absolute. Wrap Path.expanduser so the RuntimeError can never surface.
_ORIGINAL_EXPANDUSER = Path.expanduser


def _hermetic_expanduser(self):
    try:
        return _ORIGINAL_EXPANDUSER(self)
    except RuntimeError:
        parts = self.parts
        if not parts or not parts[0].startswith("~"):
            return self
        remainder = parts[1:]
        return _TMP_HOME.joinpath(*remainder) if remainder else _TMP_HOME


Path.expanduser = _hermetic_expanduser  # type: ignore[method-assign]


@pytest.fixture(autouse=True, scope="session")
def _validate_primitive_coverage():
    """Fail fast if KNOWN_TARGETS has primitives without dispatch handlers."""
    from apm_cli.integration.coverage import check_primitive_coverage
    from apm_cli.integration.dispatch import get_dispatch_table

    dispatch = get_dispatch_table()
    check_primitive_coverage(dispatch)


@pytest.fixture(autouse=True)
def _apm_state_leak_detector(request: pytest.FixtureRequest):
    """Fail the test that leaves process state changed, then restore it.

    Snapshots the environment (including PATH), the working directory and the
    process-global state in ``tests/utils/state_leaks.py`` (console routing,
    config cache, git/gh executable memos). A leak there reaches every later
    test on the same xdist worker, so a victim fails far from its cause.
    Known leakers live in ``tests/fixtures/test_state_leak_baseline.json``,
    which may only shrink.

    The name sorts first among this file's autouse fixtures, so it wraps the
    resets below and judges the state they leave; a unit guard pins that.
    """
    from tests.utils import state_leaks

    nodeid = request.node.nodeid
    if not state_leaks.applies_to(nodeid):
        yield
        return
    before = state_leaks.take_snapshot()
    yield
    after = state_leaks.take_snapshot()
    leaks = state_leaks.leaked_keys(before, after)
    if not leaks and nodeid not in _state_leak_baseline():
        return
    state_leaks.restore(before)
    message = state_leaks.verdict(nodeid, leaks, _state_leak_baseline())
    if message:
        pytest.fail(message, pytrace=False)


@functools.cache
def _state_leak_baseline() -> dict[str, frozenset[str]]:
    from tests.utils import state_leaks

    return state_leaks.load_baseline()


@pytest.fixture(autouse=True)
def _reset_secret_registry():
    """Forget the credential values a test resolved (#6768), before and after it.

    The registry is process-global, so a value one test registers would mask
    text in every later test on the worker. Never imports the registry itself.
    """
    import sys

    registry = sys.modules.get("apm_cli.utils.secret_registry")
    if registry is not None:
        registry.clear_registered_secrets()
    yield
    registry = sys.modules.get("apm_cli.utils.secret_registry")
    if registry is not None:
        registry.clear_registered_secrets()


@pytest.fixture(autouse=True)
def _reset_console_state():
    """Reset APM and Rich console singletons before and after each test.

    Machine-readable output (``--json``, ``--format json``; see
    ``configure_output_mode``) calls ``set_console_stderr(True)``, which
    routes rich/click output to stderr for the rest of the process. A test
    that invokes such a command in-process would otherwise leave every later
    test on the worker reading empty stdout.

    Tests that initialize Rich's process-global console while its
    ``Console`` class is patched can also leave a ``MagicMock`` clock
    behind. Rich progress then compares mock timestamps in later tests.
    """
    reset_console_singletons()
    yield
    reset_console_singletons()


def reset_console_singletons() -> None:
    """Drop every cached console so the next one reads the current environment.

    Rich fixes a console's width when it is built. The themed console that
    ``commands/_helpers._get_console`` returns is a module singleton, so a
    console built by an earlier test (under another ``COLUMNS``) would render
    every later table on the worker at that width (#4773).
    """
    import rich

    from apm_cli.core.ssh_origins import forget_ssh_sources
    from apm_cli.deps.transport_selection import forget_fallback_notices
    from apm_cli.utils import themed_console
    from apm_cli.utils.console import _reset_console
    from apm_cli.utils.credential_rendering import forget_declared_values

    # ``rich._console`` is Rich's process-global default console (the one
    # ``rich.get_console()``/``rich.print`` lazily create). Nulling it forces
    # a fresh real console next call. The attribute has lived at this name
    # since Rich 10.0; the project pins ``rich>=13.0.0`` (verified on 15.x).
    _reset_console()
    rich._console = None
    themed_console._console = None
    forget_declared_values()
    forget_fallback_notices()
    forget_ssh_sources()


@pytest.fixture(autouse=True)
def _reset_config_cache():
    """Drop the process-wide ``~/.apm/config.json`` cache around each test.

    ``get_config`` caches the file for the process lifetime. A test that reads
    config under a patched HOME would otherwise serve that config to later
    tests on the worker.
    """
    from apm_cli import config

    config._invalidate_config_cache()
    yield
    config._invalidate_config_cache()


@contextlib.contextmanager
def windows_app_data(root: Path, *, windows: bool = os.name == "nt"):
    """%LOCALAPPDATA% and %APPDATA% under *root* for one test (Windows only).

    One session-wide value let a test's JetBrains config (under %LOCALAPPDATA%) make
    every later probe on that xdist worker see JetBrains installed (#6766). A fixture
    or test that already moved either variable keeps its own; off Windows nothing is
    set (the install verdict key hashes both variables).
    """
    current = {name: os.environ.get(name) for name in _APP_DATA_VARIABLES}
    if not windows or current != _SESSION_APP_DATA:
        yield
        return
    os.environ["LOCALAPPDATA"] = str(root / "AppData" / "Local")
    os.environ["APPDATA"] = str(root / "AppData" / "Roaming")
    try:
        yield
    finally:
        for name, value in _SESSION_APP_DATA.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


@pytest.fixture(autouse=True)
def _isolate_app_data(_isolate_apm_home, tmp_path_factory):
    """Per-test Windows app-data roots, under the test's isolated home when it has one
    (so ``_isolate_apm_home``'s version-check stamp stays where APM looks)."""
    if os.name != "nt":
        yield
        return
    root = _isolate_apm_home or tmp_path_factory.mktemp("app-data")
    with windows_app_data(root):
        yield


@pytest.fixture(autouse=True)
def _isolate_apm_home(tmp_path_factory):
    """Isolate ``APM_HOME`` per test and clear legacy attribute overrides.

    A module- or class-scoped fixture that already moved HOME or APM_HOME (the
    runtime smoke and golden-scenario homes) owns them for its tests: they set up
    before this fixture, so repointing HOME here would split the setup script's
    home from the one the test asserts on.
    """
    from apm_cli import config

    config_vars = vars(config)
    config_vars.pop("CONFIG_DIR", None)
    config_vars.pop("CONFIG_FILE", None)
    if tuple(os.environ.get(k) for k in ("HOME", "USERPROFILE", "APM_HOME")) != (
        _SESSION_HOME_ROOTS
    ):
        try:
            yield None
        finally:
            config_vars.pop("CONFIG_DIR", None)
            config_vars.pop("CONFIG_FILE", None)
        return
    prev_apm_home = os.environ.pop("APM_HOME", None)
    prev_home = os.environ.get("HOME")
    prev_userprofile = os.environ.get("USERPROFILE")
    isolated_home = tmp_path_factory.mktemp("apm-home")
    (isolated_home / ".apm").mkdir(exist_ok=True)
    cache_dir = (
        isolated_home / "AppData" / "Local" / "apm" / "cache"
        if os.name == "nt"
        else isolated_home / ".cache" / "apm"
    )
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "last_version_check").touch()
    home_str = str(isolated_home)
    os.environ["HOME"] = home_str
    os.environ["USERPROFILE"] = home_str
    try:
        yield isolated_home
    finally:
        config_vars.pop("CONFIG_DIR", None)
        config_vars.pop("CONFIG_FILE", None)
        if prev_apm_home is None:
            os.environ.pop("APM_HOME", None)
        else:
            os.environ["APM_HOME"] = prev_apm_home
        if prev_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = prev_home
        if prev_userprofile is None:
            os.environ.pop("USERPROFILE", None)
        else:
            os.environ["USERPROFILE"] = prev_userprofile


@pytest.fixture(autouse=True)
def _reset_verdict_stage():
    """Discard a commit-reachability verdict stage a test left open.

    An install transaction opens a process-global stage whose ref listings
    are memoized per remote. A test that builds one without committing or
    discarding it would serve those listings to later tests on the worker
    (#5199: a no-ref dependency now lists refs too).
    """
    from apm_cli.cache import commit_reachability

    def _discard() -> None:
        stage = commit_reachability._stage()
        if stage is not None:
            stage.discard()

    _discard()
    yield
    _discard()


@pytest.fixture(autouse=True)
def _reset_marketplace_registry_cache():
    """Drop the process-wide marketplace registry cache around each test.

    ``marketplace.registry`` caches ``marketplaces.json`` for the process. A
    test that registers a marketplace under a temporary HOME would otherwise
    leave that alias visible to later tests on the worker.
    """
    from apm_cli.marketplace import registry

    registry._invalidate_cache()
    yield
    registry._invalidate_cache()


@pytest.fixture(autouse=True)
def _forget_termination_request():
    """Clear a SIGTERM request an in-process handler recorded (#6457).

    A CLI process that saw SIGTERM stops; a test worker runs on, and a left
    request would interrupt every later install at its first phase boundary.
    Mid-import cells re-import the owner and monkeypatch restores only its
    ``sys.modules`` entry, so resolve it there at each use, never through the
    package attribute, which can still name the replacement.
    """
    import importlib

    importlib.import_module("apm_cli.core.termination")._forget_termination_request()
    yield
    importlib.import_module("apm_cli.core.termination")._forget_termination_request()


@pytest.fixture(autouse=True)
def _reset_once_per_process_warnings():
    """Forget which once-per-process CLI notices were shown (#4242, #4256).

    One CLI process prints each such notice once; a test is one process
    in production, so a notice seen by an earlier test must not hide it here.
    """
    from apm_cli.integration import mcp_config_view
    from apm_cli.models.dependency import mcp

    shown = (mcp._PASSTHROUGH_WARNED, mcp_config_view._TRUST_NOTICES_SHOWN)
    for notices in shown:
        notices.clear()
    yield
    for notices in shown:
        notices.clear()


@pytest.fixture(autouse=True)
def _restore_apm_logger_state():
    """An ``apm_cli`` logger a test disabled or re-levelled is restored after it."""
    from tests.utils.logger_state import apm_logger_state_restored

    with apm_logger_state_restored():
        yield


@pytest.fixture(autouse=True)
def _restore_executable_caches():
    """Restore the process-wide git/gh executable caches after each test.

    A test that patches ``shutil.which`` while git resolves would otherwise
    cache a wrong path for every later test on the same worker. Restoring
    the pre-test value (rather than clearing it) undoes that leak without
    changing what any test observes at its start.
    """
    from apm_cli.utils import git_env

    if git_env._git_executable is None:
        # Start every test from the real, resolved git, so a test that clears
        # PATH sees the same warm cache whatever ran before it on the worker.
        with contextlib.suppress(FileNotFoundError):
            git_env.get_git_executable()
    saved = (git_env._git_executable, git_env._gh_executable)
    # An in-process CLI start disables the Windows working-directory program
    # search for the process; undo it so later tests see the original env.
    cwd_search = os.environ.get(git_env._NO_CWD_SEARCH)
    user_cwd_search = git_env._user_no_cwd_search
    yield
    git_env._git_executable, git_env._gh_executable = saved
    git_env._user_no_cwd_search = user_cwd_search
    if cwd_search is None:
        os.environ.pop(git_env._NO_CWD_SEARCH, None)
    else:
        os.environ[git_env._NO_CWD_SEARCH] = cwd_search


_UNIT_TESTS = Path(__file__).resolve().parent / "unit"
# Taken at import, before any test edits PATH: the gh executables unit tests must not run.
_REAL_GH = _gh_cli_guard.real_gh_executables(os.environ.get("PATH"))
_EMPTY_GH_CONFIG = Path(tempfile.mkdtemp(prefix="apm-test-gh-"))


@pytest.fixture(autouse=True)
def _unit_tests_never_reach_the_host_gh(request: pytest.FixtureRequest):
    """Keep unit tests off the host's gh CLI and GitHub tokens (tests/utils/gh_cli_guard.py).

    A private MonkeyPatch, not the ``monkeypatch`` fixture: requesting that here
    would change when a test's own patches are undone relative to its fixtures.
    """
    if not Path(request.node.path).is_relative_to(_UNIT_TESTS) or request.node.get_closest_marker(
        _gh_cli_guard.OPT_OUT_MARKER
    ):
        yield
        return
    with (
        pytest.MonkeyPatch.context() as patches,
        _gh_cli_guard.host_gh_refused(patches, _REAL_GH, _EMPTY_GH_CONFIG),
    ):
        yield


@pytest.fixture(autouse=True)
def _isolate_discovery_state():
    """Clear process-scoped discovery cache + perf counters between tests.

    These globals are reset at the top of ``run_install_pipeline`` in
    production, but unit tests exercise ``discover_primitives`` and
    ``find_primitive_files`` directly. Without this fixture, cache hits
    from test A would silently shadow walk-time measurements (and even
    primitive results) in test B -- making the suite order-dependent.
    See review notes for #1533.
    """
    from apm_cli.primitives.discovery import clear_discovery_cache
    from apm_cli.utils import perf_stats

    clear_discovery_cache()
    perf_stats.reset()
    yield
    clear_discovery_cache()
    perf_stats.reset()


@pytest.fixture(autouse=True)
def _hermetic_copilot_plugin_capability():
    """Reset native Agent Plugin registration state between tests.

    Admission is a pure function of resolved target names -- it never reads
    the host (no binary probe, no version, no environment override), so
    there is nothing to pin here. This fixture only resets the published
    capability contextvar so one test's ``activate_native_registration``
    call can never leak into the next.
    """
    from apm_cli.copilot_plugins.capability import _ACTIVE as _capability_var
    from apm_cli.copilot_plugins.capability import reset_native_registration

    token = _capability_var.set(None)
    try:
        yield
    finally:
        with contextlib.suppress(ValueError):
            reset_native_registration(token)


class _OfflineMcpRegistryClient:
    registry_url = "https://mcp-registry.invalid"

    def find_server_by_reference(self, name):
        raise ConnectionError("MCP registry lookups are disabled in tests")


@pytest.fixture(autouse=True)
def _hermetic_mcp_transport_lookup():
    """Keep policy transport resolution off the public MCP registry.

    Policy ``mcp.transport.allow`` resolves registry servers through
    ``mcp_transport_resolution._registry_client``; tests that need a
    registry patch that seam with their own fake. Restored by hand (not
    ``monkeypatch``) so this autouse fixture does not reorder other
    fixtures' monkeypatch teardown.
    """
    from apm_cli.integration import mcp_transport_resolution

    original = mcp_transport_resolution._registry_client
    mcp_transport_resolution.clear_registry_info_memo()
    mcp_transport_resolution._registry_client = lambda registry_url: _OfflineMcpRegistryClient()
    try:
        yield
    finally:
        mcp_transport_resolution._registry_client = original
        mcp_transport_resolution.clear_registry_info_memo()


_LIFECYCLE_MERGE_GROUP_MARKER = "lifecycle_merge_group"
_LIFECYCLE_SMOKE_MARKER = "lifecycle_smoke"


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Imply ``lifecycle_smoke`` and bind OpenAPM req markers to the conformance map.

    A ``lifecycle_merge_group`` node is also ``lifecycle_smoke``, so the
    merge-group selection is a subset of the full lifecycle smoke selection by
    construction; ``tryfirst`` runs this before ``-m`` deselection. Running
    first also means environment-dependent skip markers that other conftests
    add at collection time never change a requirement's recorded status.
    """
    for item in items:
        if item.get_closest_marker(_LIFECYCLE_MERGE_GROUP_MARKER) and not item.get_closest_marker(
            _LIFECYCLE_SMOKE_MARKER
        ):
            item.add_marker(_LIFECYCLE_SMOKE_MARKER)

    # Bounded candidate copies (mutation harnesses) ship no tests/spec_conformance.
    if not config.getoption("collectonly", False) and not any(
        item.get_closest_marker("req") for item in items
    ):
        return
    from tests.spec_conformance.coverage_map import record

    record(config, items)


_MOCK_GLOBALS_KEY = "apm_mock_bound_module_globals"

# Modules that production code imports lazily and that bind names from a
# module tests patch at its source (lockfile, scope, marketplace registry,
# policy discovery, github_host). First imported inside such a patch, each
# would keep the mock for the rest of the worker; loading them at session
# start keeps every later patch transient. pytest_sessionfinish below fails
# the run if another module is captured this way.
_LAZY_CONSUMERS = (
    "apm_cli.claude_plugins.registrar",
    "apm_cli.deps.artifactory_orchestrator",
    "apm_cli.deps.clone_engine",
    "apm_cli.deps.download_strategies",
    "apm_cli.deps.file_provenance",
    "apm_cli.deps.git_reference_resolver",
    "apm_cli.deps.git_semver_resolver",
    "apm_cli.deps.github_downloader",
    "apm_cli.install.audit_replay",
    "apm_cli.install.integrity",
    "apm_cli.install.legacy_plugin_compat",
    "apm_cli.install.phases.claude_plugins",
    "apm_cli.install.phases.cleanup",
    "apm_cli.install.phases.codex_plugins",
    "apm_cli.marketplace.catalog_origin",
    "apm_cli.marketplace.yml_editor",
    "apm_cli.policy.install_preflight",
)


# A shard that collects only its own test files no longer imports, at
# collection, the modules other test files would have loaded first. The
# integration shard step sets this flag so every apm_cli module is loaded
# before any test can patch a name one of them binds (#4120).
_PRELOAD_ALL_ENV = "APM_TEST_PRELOAD_ALL_MODULES"


def _preload_all_apm_cli_modules() -> None:
    import importlib
    import pkgutil

    import apm_cli

    def refuse(name: str) -> None:
        raise pytest.UsageError(f"[x] could not preload {name} (set by {_PRELOAD_ALL_ENV})")

    for module in pkgutil.walk_packages(apm_cli.__path__, "apm_cli.", onerror=refuse):
        try:
            importlib.import_module(module.name)
        except Exception as exc:
            raise pytest.UsageError(
                f"[x] could not preload {module.name} (set by {_PRELOAD_ALL_ENV}): {exc}"
            ) from exc


def _load_command_tree(group, ctx) -> None:
    import click

    for name in group.list_commands(ctx):
        command = group.get_command(ctx, name)
        if isinstance(command, click.Group):
            _load_command_tree(command, click.Context(command, parent=ctx, info_name=name))


def pytest_sessionstart(session: pytest.Session) -> None:
    """Load lazily imported modules before any test can patch their sources.

    The CLI imports each verb's module on first dispatch; loading the command
    tree here keeps tests that patch a source module and then invoke a verb
    from leaving that verb's module bound to the mock.

    GitPython is loaded here too. Its import runs ``git version``, so a first
    import inside a test that clears ``os.environ`` finds no git on Windows
    (there is no default search path) and fails with "Bad git executable",
    depending on which test reaches GitPython first in the worker.
    """
    import importlib

    import click
    import git  # noqa: F401

    from apm_cli.cli import cli

    for name in _LAZY_CONSUMERS:
        importlib.import_module(name)
    _load_command_tree(cli, click.Context(cli, info_name="apm"))
    if os.environ.get(_PRELOAD_ALL_ENV) == "1":
        _preload_all_apm_cli_modules()


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Fail the run when an ``apm_cli`` module global is left as a mock.

    xdist workers hand their findings to the controller, which reports them.
    """
    from tests.utils import state_leaks

    config = session.config
    found = set(state_leaks.mock_bound_module_globals())
    if hasattr(config, "workeroutput"):
        config.workeroutput[_MOCK_GLOBALS_KEY] = sorted(found)
        return
    found |= getattr(config, "_apm_worker_mock_globals", set())
    if found:
        reporter = config.pluginmanager.get_plugin("terminalreporter")
        lines = [
            "[x] apm_cli module globals left as unittest.mock objects "
            "(a patch was captured by a module first imported inside it):",
            *(f"    {name}" for name in sorted(found)),
        ]
        if reporter is not None:
            reporter.write_line("\n".join(lines), red=True)
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error) -> None:
    """Collect an xdist worker's mock-bound module globals on the controller."""
    found = getattr(node, "workeroutput", {}).get(_MOCK_GLOBALS_KEY, [])
    collected = getattr(node.config, "_apm_worker_mock_globals", set())
    collected.update(found)
    node.config._apm_worker_mock_globals = collected


_MUTMUT_SOURCE_PATHS = pytest.StashKey[list]()


def _pin_mutmut_source_paths(config: pytest.Config) -> None:
    """Make mutmut's source_paths absolute for this in-process pytest run (#5782).

    mutmut 3.6 resolves its relative ``source_paths`` against the working
    directory on every trampoline hit, so a test that changes directory and
    reaches mutated code fails with ENOENT. mutmut runs pytest in-process, so
    :func:`pytest_unconfigure` restores the original paths afterwards.
    """
    if "MUTANT_UNDER_TEST" not in os.environ:
        return
    from mutmut.configuration import Config

    mutmut_config = Config.get()
    config.stash[_MUTMUT_SOURCE_PATHS] = mutmut_config.source_paths
    mutmut_config.source_paths = [Path(path).resolve() for path in mutmut_config.source_paths]


def pytest_unconfigure(config: pytest.Config) -> None:
    """Restore the mutmut source paths :func:`_pin_mutmut_source_paths` replaced."""
    saved = config.stash.get(_MUTMUT_SOURCE_PATHS, None)
    if saved is not None:
        from mutmut.configuration import Config

        Config.get().source_paths = saved


_KNOWN_CELLS_PLUGIN = "apm-known-cells"
_REAL_HOME_GUARD_PLUGIN = "apm-real-home-guard"


def pytest_configure(config: pytest.Config) -> None:
    """Enforce KnownFailure signatures on every strict known cell (tests/lifecycle/known.py)."""
    from tests.lifecycle import known

    if _LAWS_OFF_IN_CI:
        raise pytest.UsageError(
            f"lifecycle laws switched off in CI: {', '.join(_LAWS_OFF_IN_CI)}. Unset them: "
            "a law that does not run credits nothing."
        )

    if not config.pluginmanager.has_plugin(_KNOWN_CELLS_PLUGIN):
        config.pluginmanager.register(known, _KNOWN_CELLS_PLUGIN)
    if not config.pluginmanager.has_plugin(_REAL_HOME_GUARD_PLUGIN):
        config.pluginmanager.register(
            RealHomeGuard(_REAL_HOME, root_env=_REAL_ROOT_ENV), _REAL_HOME_GUARD_PLUGIN
        )
    _credential_helpers.register(config)
    _pin_mutmut_source_paths(config)
