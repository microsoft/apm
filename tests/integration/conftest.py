"""Integration test configuration: marker-driven skip + shared fixtures.

This conftest replaces the manual per-file ``pytest.mark.skipif`` boilerplate
with declarative markers that auto-skip when the required precondition is
absent. Tests apply markers via module-level ``pytestmark`` or per-test
decorators; the precondition logic lives here, exactly once.

It also exposes ``make_copilot_project`` for tests that need a project
directory whose target auto-detection resolves to ``copilot``. Under #1154
the bare ``.github/`` directory is no longer a copilot signal -- the file
``.github/copilot-instructions.md`` is required.

See microsoft/apm#1166 for the design rationale.
"""

from __future__ import annotations

import hashlib
import os
import platform as _platform
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from functools import cache, lru_cache
from pathlib import Path

import pytest

from tests.utils.hermetic_packaged_sample import (
    HermeticPackagedSample,
    create_hermetic_packaged_sample,
)

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent


@pytest.fixture(autouse=True)
def _integration_process_cwd_guard():
    """Keep process cwd valid across integration tests on POSIX workers.

    If a test changes the working directory into a directory that is later
    deleted without leaving first, the kernel leaves the process parked on a
    detached inode and :func:`os.getcwd` raises :exc:`FileNotFoundError`.
    That poisons the rest of an xdist worker (merge-queue CI runs
    ``-n 2 --dist loadgroup``).
    """
    try:
        os.getcwd()
    except (FileNotFoundError, OSError):
        os.chdir(_REPO_ROOT)
    yield
    try:
        os.getcwd()
    except (FileNotFoundError, OSError):
        os.chdir(_REPO_ROOT)


def make_copilot_project(tmp_path: Path, name: str = "test-project") -> Path:
    """Create a temp project with a valid copilot signal.

    Materializes ``<tmp_path>/<name>/.github/copilot-instructions.md`` so
    auto-detection resolves to the copilot target without ambiguity.

    Args:
        tmp_path: pytest ``tmp_path`` fixture.
        name: Project directory name (default ``"test-project"``).

    Returns:
        The created project root.
    """
    project = tmp_path / name
    project.mkdir()
    github_dir = project / ".github"
    github_dir.mkdir()
    (github_dir / "copilot-instructions.md").write_bytes(b"# Copilot instructions\n")
    return project


def _has_github_token() -> bool:
    return bool(os.environ.get("GITHUB_APM_PAT") or os.environ.get("GITHUB_TOKEN"))


def _has_ado_pat() -> bool:
    return bool(os.environ.get("ADO_APM_PAT"))


def _has_ado_bearer() -> bool:
    if os.getenv("APM_TEST_ADO_BEARER") != "1":
        return False
    az_bin = shutil.which("az")
    if az_bin is None:
        return False
    try:
        result = subprocess.run(
            [
                az_bin,
                "account",
                "get-access-token",
                "--resource",
                "499b84ac-1321-427f-aa17-267ca6975798",
                "--query",
                "accessToken",
                "-o",
                "tsv",
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        # Discard the bearer token immediately; persist only the boolean
        # outcome. Keeping the JWT in `result.stdout` would let it survive
        # in a fixture/closure (or surface in pytest capture on failure).
        ok = result.returncode == 0 and result.stdout.strip().startswith("eyJ")
        del result
        return ok
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def _local_dist_apm_binary() -> Path | None:
    """Return ``./dist/apm-<os>-<arch>/apm`` if it exists, else None.

    Encapsulates the local-build naming convention used by
    ``scripts/build-binary.sh`` so both the marker predicate and the
    session fixture share one source of truth.
    """
    os_name = _platform.system().lower()
    arch = _platform.machine().lower()
    arch_map = {
        "x86_64": "x86_64",
        "amd64": "x86_64",
        "arm64": "arm64",
        "aarch64": "arm64",
    }
    binary_name = f"apm-{os_name}-{arch_map.get(arch, arch)}"
    candidate = Path("dist") / binary_name / "apm"
    return candidate if candidate.is_file() else None


@lru_cache(maxsize=1)
def _resolve_apm_binary() -> Path | None:
    """Resolve the apm binary used by integration tests.

    Resolution order (prefers the build under test over a system install):
      1. ``APM_BINARY_PATH`` env var (CI sets this after the build step). When
         set, this path is authoritative and invalid values fail closed.
      2. ``./dist/<platform>/apm`` (local build convention).
      3. ``shutil.which("apm")`` lookup on ``PATH``.

    The order intentionally pushes ``PATH`` last so that a globally
    installed ``apm`` does not silently shadow the local build a
    contributor is trying to validate.
    """
    env_path = os.environ.get("APM_BINARY_PATH")
    if env_path is not None:
        if not env_path:
            raise pytest.UsageError(
                "APM_BINARY_PATH is set but empty. "
                "Set it to the expected executable or remove the variable."
            )
        candidate = Path(env_path)
        if not candidate.is_file():
            raise pytest.UsageError(
                f"APM_BINARY_PATH does not exist or is not a file: {candidate}. "
                "Build the expected artifact or correct APM_BINARY_PATH."
            )
        if not os.access(candidate, os.X_OK):
            raise pytest.UsageError(
                f"APM_BINARY_PATH is not executable: {candidate}. "
                "Make the expected artifact executable and rerun the test."
            )
        return candidate.resolve()

    local = _local_dist_apm_binary()
    if local is not None:
        return local.resolve()

    on_path = shutil.which("apm")
    if on_path:
        return Path(on_path).resolve()

    return None


def _is_e2e_mode() -> bool:
    return os.environ.get("APM_E2E_TESTS", "").lower() in ("1", "true", "yes")


def _is_network_integration() -> bool:
    return os.environ.get("APM_RUN_INTEGRATION_TESTS") == "1"


def _is_inference_mode() -> bool:
    return os.environ.get("APM_RUN_INFERENCE_TESTS") == "1"


def _is_windows() -> bool:
    return _platform.system() == "Windows"


def _is_windows_native_standard_user() -> bool:
    return _is_windows() and os.environ.get("APM_WINDOWS_NATIVE_STANDARD_USER") == "1"


def _has_apm_binary() -> bool:
    return _resolve_apm_binary() is not None


def _has_runtime(name: str) -> bool:
    if shutil.which(name):
        return True
    runtime_path = Path.home() / ".apm" / "runtimes" / name
    return runtime_path.is_file() and os.access(runtime_path, os.X_OK)


_MARKER_CHECKS: dict[str, tuple[Callable[[], bool], str]] = {
    "requires_e2e_mode": (_is_e2e_mode, "APM_E2E_TESTS=1 not set"),
    "requires_github_token": (
        _has_github_token,
        "GITHUB_APM_PAT or GITHUB_TOKEN not set",
    ),
    "requires_ado_pat": (_has_ado_pat, "ADO_APM_PAT not set"),
    "requires_ado_bearer": (
        _has_ado_bearer,
        "az CLI + APM_TEST_ADO_BEARER=1 required",
    ),
    "requires_network_integration": (
        _is_network_integration,
        "APM_RUN_INTEGRATION_TESTS=1 not set",
    ),
    "requires_windows": (_is_windows, "Windows required"),
    "requires_windows_native_standard_user": (
        _is_windows_native_standard_user,
        "Capability-qualified native Windows standard-user runner required",
    ),
    "requires_apm_binary": (
        _has_apm_binary,
        "apm binary not found on PATH (set APM_BINARY_PATH or build via scripts/build-binary.sh)",
    ),
    "requires_runtime_codex": (
        lambda: _has_runtime("codex"),
        "codex runtime not available (run apm runtime setup codex)",
    ),
    "requires_runtime_copilot": (
        lambda: _has_runtime("copilot"),
        "GitHub Copilot CLI runtime not available (run apm runtime setup copilot)",
    ),
    "requires_runtime_llm": (
        lambda: _has_runtime("llm"),
        "llm runtime not available (run apm runtime setup llm)",
    ),
    "requires_inference": (
        _is_inference_mode,
        "APM_RUN_INFERENCE_TESTS=1 not set",
    ),
}


@cache
def _has_runtime_version(name: str, minimum: str) -> bool:
    """Require a stable release at or above a marker minimum without starting a session."""
    executable = shutil.which(name)
    if executable is None:
        return False
    try:
        result = subprocess.run(
            [executable, "--version"], capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    words = result.stdout.split()
    if result.returncode or not words:
        return False
    found = re.fullmatch(r"([0-9]+)\.([0-9]+)\.([0-9]+)", words[-1])
    floor = tuple(int(part) for part in minimum.split("."))
    return found is not None and tuple(int(part) for part in found.groups()) >= floor


def pytest_itemcollected(item: pytest.Item) -> None:
    """Classify architecture-linter contracts before `-m` selection runs.

    Every tests/integration/test_architecture_* module lints repository source
    text, so its outcome does not depend on the host OS. CI runs them once on
    Linux and deselects them with `not architecture_contract` elsewhere.
    """
    if item.path.name.startswith("test_architecture_"):
        item.add_marker(pytest.mark.architecture_contract)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Auto-skip items whose marker precondition is not met.

    The skip decision is made once at collection time, so ``-v`` output shows
    the test as ``SKIPPED`` with a clear reason, exactly mirroring the prior
    ``pytestmark = pytest.mark.skipif(...)`` behavior.
    """
    for item in items:
        for marker_name, (check_fn, reason) in _MARKER_CHECKS.items():
            marker = item.get_closest_marker(marker_name)
            if marker and not check_fn():
                item.add_marker(pytest.mark.skip(reason=reason))
            if (
                marker
                and marker_name.startswith("requires_runtime_")
                and marker.kwargs.get("min_version")
            ):
                runtime = marker_name.removeprefix("requires_runtime_")
                minimum = marker.kwargs["min_version"]
                if not _has_runtime_version(runtime, minimum):
                    item.add_marker(
                        pytest.mark.skip(reason=f"{runtime} {minimum} or later required")
                    )


@pytest.fixture(scope="session")
def apm_engine_command() -> tuple[str, ...]:
    """Select the installed Python CLI for engine contracts with boundary faults.

    This is explicitly not a packaged-binary test. Unlike apm_binary_path,
    engine contracts must retain Python startup instrumentation even when CI
    also provides a frozen artifact through APM_BINARY_PATH.
    """
    return (sys.executable, "-m", "apm_cli.cli")


@pytest.fixture(scope="session")
def apm_binary_path() -> Path:
    """Resolve the apm binary path for tests that need to shell out to it.

    Delegates to :func:`_resolve_apm_binary` so the marker predicate
    (collection-time skip decision) and the fixture (test-time path
    handed to subprocess) cannot drift. See the helper docstring for
    the full resolution order.
    """
    resolved = _resolve_apm_binary()
    if resolved is not None:
        return resolved

    pytest.skip("No apm binary found (set APM_BINARY_PATH or build via scripts/build-binary.sh)")
    raise RuntimeError("unreachable")  # for type-checker


@pytest.fixture
def hermetic_packaged_sample(
    tmp_path: Path,
    apm_binary_path: Path,
) -> HermeticPackagedSample:
    """Create the owned GitHub-shaped package fixture for packaged E2E tests."""
    return create_hermetic_packaged_sample(
        tmp_path,
        apm_binary_path=apm_binary_path,
        project_name="hermetic-packaged-consumer",
    )


@pytest.fixture
def packaged_sample(
    hermetic_packaged_sample: HermeticPackagedSample,
) -> HermeticPackagedSample:
    """Back-compat alias for established lifecycle suites.

    Prefer ``hermetic_packaged_sample`` in new tests; this alias only preserves the
    shorter name used by the pre-hermetic deployed-files and silent-adopt suites.
    """
    return hermetic_packaged_sample


def _wheel_source_hash() -> str:
    digest = hashlib.sha256()
    for base in ("src", "pyproject.toml"):
        path = _REPO_ROOT / base
        files = [path] if path.is_file() else sorted(path.rglob("*"))
        for file in files:
            if file.is_file() and "__pycache__" not in file.parts:
                digest.update(file.relative_to(_REPO_ROOT).as_posix().encode() + b"\0")
                digest.update(file.read_bytes())
    return digest.hexdigest()[:16]


@pytest.fixture(scope="session")
def apm_wheel_binary(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The installed ``apm`` of a wheel built from this tree, cached by its source hash.

    Its dependencies are pinned to uv.lock (the counters never drift with an
    upstream release), resolved offline when the uv cache already holds them.
    The venv sits in pytest's per-user temp root (the ``pytest-of-*`` ancestor
    of the basetemp), not in the basetemp itself: xdist adds a worker folder
    there, and the interpreter's own path calls are counted and grow with
    depth. One lock serializes the build across workers.
    """
    from filelock import FileLock

    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("building the wheel needs uv")
    basetemp = tmp_path_factory.getbasetemp()
    user_root = next(
        (p for p in (basetemp, *basetemp.parents) if p.name.startswith("pytest-of-")), basetemp
    )
    root = Path(os.path.realpath(user_root)) / f"apm-wheel-{_wheel_source_hash()}"
    venv = root / "venv"
    script = venv / "bin" / "apm"
    complete = root / "complete"  # written last: only a finished build is ever reused
    with FileLock(f"{root}.lock"):
        if complete.is_file() and script.is_file():
            return script
        shutil.rmtree(root, ignore_errors=True)  # a build an earlier run left unfinished
        dist = root / "dist"
        pins = root / "constraints.txt"
        subprocess.run([uv, "build", "--wheel", "-q", "-o", str(dist)], cwd=_REPO_ROOT, check=True)
        export = [uv, "export", "--frozen", "--no-dev", "--no-hashes", "--no-emit-project"]
        subprocess.run([*export, "-o", str(pins)], cwd=_REPO_ROOT, check=True)
        (wheel,) = dist.glob("*.whl")
        subprocess.run([uv, "venv", "-q", str(venv), "--python", sys.executable], check=True)
        install = [uv, "pip", "install", "-q", "--python", str(venv / "bin" / "python")]
        install += ["-c", str(pins), str(wheel)]
        if subprocess.run([*install, "--offline"], check=False).returncode != 0:
            subprocess.run(install, check=True)  # a cold cache fetches the same pins
        assert script.is_file(), f"the wheel installed no apm script in {venv}"
        complete.write_text(f"{wheel.name}\n", encoding="utf-8")
    return script
