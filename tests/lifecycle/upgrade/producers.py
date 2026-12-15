"""Previous-release producers for the upgrade lane (#5515 O17, #6277 lane 2).

A producer is a released APM, installed from its PyPI wheel into a clean venv
and started through that venv's shipped ``apm`` console script. The wheel is
pinned by sha256 in ``producers.json``; the harness refuses any other bytes.

The cache is hermetic: the wheel, the uv cache that resolved its dependencies
(as of the wheel's upload time, ``uv --exclude-newer``) and the built venv live
under :func:`cache_root`. A warm cache needs no network; with
``APM_UPGRADE_OFFLINE=1`` a cold one fails instead of downloading.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import urllib.request
from pathlib import Path

from filelock import FileLock

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
PINS = HERE / "producers.json"
CACHE_ENV = "APM_UPGRADE_CACHE"
OFFLINE_ENV = "APM_UPGRADE_OFFLINE"
PRODUCER_ENV = "APM_UPGRADE_PRODUCER"
_BIN = "Scripts" if os.name == "nt" else "bin"
_PYTHON = "python.exe" if os.name == "nt" else "python"
_READY = ".apm-upgrade-ready"


class ProducerError(RuntimeError):
    """A pinned previous release cannot be provided."""


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def pins() -> dict[str, dict[str, str]]:
    return json.loads(PINS.read_text(encoding="utf-8"))["wheels"]


def candidate_version() -> str:
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return data["project"]["version"]


def previous_release(candidate: str, pinned: dict[str, object] | None = None) -> str:
    """N-1: the newest pinned release strictly older than *candidate*."""
    older = [v for v in (pinned or pins()) if version_key(v) < version_key(candidate)]
    if not older:
        raise ProducerError(f"no pinned release older than {candidate} in {PINS.name}")
    return max(older, key=version_key)


def last_patch_of_previous_minor(candidate: str, pinned: dict[str, object] | None = None) -> str:
    """The newest pinned release of the minor before *candidate*'s minor."""
    major, minor = version_key(candidate)[:2]
    older = [v for v in (pinned or pins()) if version_key(v)[:2] < (major, minor)]
    if not older:
        raise ProducerError(f"no pinned release before {major}.{minor} in {PINS.name}")
    return max(older, key=version_key)


def producers(candidate: str) -> tuple[str, ...]:
    """The producer set for *candidate*: N-1 and the last patch of the previous minor."""
    chosen = {previous_release(candidate)}
    with contextlib.suppress(ProducerError):
        chosen.add(last_patch_of_previous_minor(candidate))
    return tuple(sorted(chosen, key=version_key))


# Captured at import, before tests/conftest.py gives each test its own HOME: one
# cache for every test and xdist worker (the venv build holds a file lock).
_DEFAULT_CACHE = Path(os.path.expanduser("~")) / ".cache" / "apm-upgrade-lane"


def cache_root() -> Path:
    """The producer cache: ``APM_UPGRADE_CACHE``, else ``~/.cache/apm-upgrade-lane``.

    The default is the user's real home, never a test's temporary HOME, so a
    warm cache serves every later run; set ``APM_UPGRADE_OFFLINE=1`` to reuse
    it without network.
    """
    configured = os.environ.get(CACHE_ENV)
    if configured:
        return Path(configured)
    return _DEFAULT_CACHE


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def wheel(version: str) -> Path:
    """The pinned wheel for *version*, from the cache or downloaded and verified."""
    pin = pins().get(version)
    if pin is None:
        raise ProducerError(f"apm-cli {version} is not pinned in {PINS.name}")
    target = cache_root() / "wheels" / pin["filename"]
    if target.is_file() and _sha256(target) == pin["sha256"]:
        return target
    if os.environ.get(OFFLINE_ENV) == "1":
        raise ProducerError(f"{target} is not cached and {OFFLINE_ENV}=1 forbids a download")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, partial = tempfile.mkstemp(dir=target.parent, suffix=".part")
    os.close(fd)
    try:
        with urllib.request.urlopen(pin["url"], timeout=300) as response:  # noqa: S310
            Path(partial).write_bytes(response.read())
        actual = _sha256(Path(partial))
        if actual != pin["sha256"]:
            raise ProducerError(f"{pin['filename']} sha256 {actual} != pinned {pin['sha256']}")
        os.replace(partial, target)
    finally:
        Path(partial).unlink(missing_ok=True)
    return target


def _uv() -> str:
    found = shutil.which("uv")
    if found is None:
        raise ProducerError("uv is required to build a producer venv")
    return found


def producer_venv(version: str) -> Path:
    """A clean venv holding only the pinned *version* and its dependencies."""
    pin = pins()[version]
    tag = f"py{sys.version_info.major}{sys.version_info.minor}"
    venv = cache_root() / "venvs" / f"{version}-{pin['sha256'][:12]}-{tag}"
    venv.parent.mkdir(parents=True, exist_ok=True)
    # xdist workers share the cache: one builds, the others wait and reuse it.
    with FileLock(str(venv) + ".lock", timeout=900):
        if (venv / _READY).is_file():
            return venv
        _build_venv(venv, version, pin)
    return venv


# Run with the producer venv's own interpreter: the manifest target names that
# release accepts (older releases name them through KNOWN_TARGETS).
_TARGETS_PROBE = """
import json
try:
    from apm_cli.core.target_catalog import advertised_manifest_target_names as names
except ImportError:
    try:
        from apm_cli.core.target_catalog import manifest_target_names as names
    except ImportError:
        names = None
if names is None:
    from apm_cli.integration.targets import KNOWN_TARGETS
    found = set(KNOWN_TARGETS)
else:
    found = set(names())
print(json.dumps(sorted(found)))
"""


def producer_targets(version: str) -> frozenset[str]:
    """The ``apm.yml`` target names the pinned *version* accepts, read from its own code."""
    python = producer_venv(version) / _BIN / _PYTHON
    done = subprocess.run(
        [str(python), "-c", _TARGETS_PROBE], capture_output=True, text=True, check=False
    )
    if done.returncode != 0:
        raise ProducerError(f"{version} target probe failed:\n{done.stderr}")
    return frozenset(json.loads(done.stdout))


def _build_venv(venv: Path, version: str, pin: dict[str, str]) -> None:
    built = wheel(version)
    env = {**os.environ, "UV_CACHE_DIR": str(cache_root() / "uv")}
    env.pop("VIRTUAL_ENV", None)
    offline = ["--offline"] if os.environ.get(OFFLINE_ENV) == "1" else []
    shutil.rmtree(venv, ignore_errors=True)
    uv = _uv()
    steps = (
        [uv, "venv", "--quiet", "--python", sys.executable, str(venv)],
        [
            uv,
            "pip",
            "install",
            "--quiet",
            *offline,
            "--exclude-newer",
            pin["uploaded"],
            "--python",
            str(venv / _BIN / _PYTHON),
            str(built),
        ],
    )
    for step in steps:
        done = subprocess.run(step, env=env, capture_output=True, text=True, check=False)
        if done.returncode != 0:
            raise ProducerError(f"{' '.join(step)} failed:\n{done.stdout}\n{done.stderr}")
    (venv / _READY).write_text(pin["sha256"] + "\n", encoding="ascii")
