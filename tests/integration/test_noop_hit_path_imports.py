"""The no-op install hit path never loads the HTTP stack (#6338), over the real CLI.

PROMISE: P-OWN-cli-startup-import-budget -- an unchanged ``apm install`` that the
fast path proves already deployed makes no request, so it must not import
``requests`` and its transitive stack (about 130 modules). Every deployed file is
still hashed: a changed byte forces the full install, and the hit writes nothing.

The real CLI over the tree-10 offline world: install once, then a traced
re-install must take the no-op fast path with the HTTP stack unloaded, and the
next one (#3+) must replay the verified-state record without loading the
console stack (rich, click) either.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

import apm_cli
from tests.fixtures.perf import TREE_RECIPES, build_tree, serve_offline

pytestmark = [
    pytest.mark.component,
    pytest.mark.integration,
    pytest.mark.promise("P-OWN-cli-startup-import-budget"),
]

# SSL_CERT_DIR is a recorded replay input on some hosts: drop it so #3 can hit.
_NO_HIT = (
    "CI",
    "GITHUB_ACTIONS",
    "TF_BUILD",
    "BUILD_ID",
    "GITLAB_CI",
    "BUILDKITE",
    "SSL_CERT_DIR",
)
_HTTP = ("requests", "urllib3", "charset_normalizer", "idna", "certifi", "http.client")
_CONSOLE = ("rich", "click")
_HEAVY = _HTTP + _CONSOLE
_NOOP = "install fast path: no-op ("
# The console script's own entry (pyproject: apm = apm_cli.entrypoint:main),
# reporting which heavy modules the run loaded once it is done.
_ENTRY = (
    "import json, sys\n"
    "from apm_cli.entrypoint import main\n"
    "try:\n"
    "    main()\n"
    "finally:\n"
    f"    loaded = sorted(m for m in {_HEAVY!r} if m in sys.modules)\n"
    "    sys.stderr.write('HEAVY=' + json.dumps(loaded) + '\\n')\n"
)


@pytest.fixture
def world():
    """``(install, project)`` in a fresh, installed tree-10 project."""
    work = Path(tempfile.mkdtemp(prefix="apm-hit-imports-"))
    try:
        tree = build_tree(TREE_RECIPES["tree-10"], work / "tree")
        with serve_offline(tree, work / "world") as served:
            project = work / "project"
            shutil.copytree(tree.project, project)
            env = {k: v for k, v in served.env.items() if k not in _NO_HIT}
            env["PYTHONPATH"] = str(Path(apm_cli.__file__).resolve().parents[1])

            def install(mode: str = "trace") -> subprocess.CompletedProcess:
                return subprocess.run(
                    [sys.executable, "-c", _ENTRY, "install"],
                    cwd=project,
                    env=dict(env, APM_INSTALL_FAST_PATH=mode),
                    capture_output=True,
                    text=True,
                    timeout=600,
                )

            install.env = env  # type: ignore[attr-defined]
            first = install()
            assert first.returncode == 0, first.stderr[-2000:]
            yield install, project
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _heavy(result: subprocess.CompletedProcess) -> list[str]:
    line = next(x for x in result.stderr.splitlines() if x.startswith("HEAVY="))
    return json.loads(line.removeprefix("HEAVY="))


def _tree(project: Path) -> dict[str, str]:
    return {
        path.relative_to(project).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(project.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def _deployed_file(project: Path) -> Path:
    return next(
        path
        for path in sorted((project / ".github").rglob("*.md"))
        if path.is_file() and not path.is_symlink()
    )


def test_a_noop_hit_does_not_import_the_http_stack(world) -> None:
    install, project = world
    before = _tree(project)

    hit = install()

    assert hit.returncode == 0, hit.stderr[-2000:]
    assert _NOOP in hit.stderr
    assert not set(_heavy(hit)) & set(_HTTP)
    assert _tree(project) == before  # the hit writes nothing: byte-identical to the install


def test_a_verified_state_replay_loads_neither_http_nor_console(world) -> None:
    install, project = world
    recorded = install("verdict")
    assert recorded.returncode == 0, recorded.stderr[-2000:]
    before = _tree(project)

    replay = install("verdict")

    assert replay.returncode == 0, replay.stderr[-2000:]
    assert "[i] verdict record: hit" in replay.stderr
    assert _heavy(replay) == []
    assert _tree(project) == before


def test_a_home_harness_installed_after_the_record_never_replays_past_it(world) -> None:
    # #6608 C3d: the hit skips the in-process home probe (its owners import click and
    # rich), so the record keys every harness home root; a new one misses the hit.
    install, _project = world
    recorded = install("verdict")
    assert recorded.returncode == 0, recorded.stderr[-2000:]
    home = Path(install.env.get("HOME") or os.path.expanduser("~"))
    assert not (home / ".cursor").exists(), home
    (home / ".cursor").mkdir()

    rerun = install("verdict")

    assert rerun.returncode == 0, rerun.stderr[-2000:]
    assert "[i] verdict record: hit" not in rerun.stderr, rerun.stderr[-2000:]
    assert "home-harness:" in rerun.stderr, rerun.stderr[-2000:]


def test_a_dangling_home_harness_link_resolved_after_the_record_never_replays_past_it(
    world,
) -> None:
    # #6608 (Copilot on verdict_record.py:451, QL ruling): detection follows a ~/.cursor
    # link, so the record keys whether its target exists; creating it misses the hit.
    install, _project = world
    home = Path(install.env.get("HOME") or os.path.expanduser("~"))
    app = home / "cursor-app"
    try:
        (home / ".cursor").symlink_to(app, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this host cannot create a directory symlink")
    recorded = install("verdict")
    assert recorded.returncode == 0, recorded.stderr[-2000:]
    dangling = install("verdict")
    assert "[i] verdict record: hit" in dangling.stderr, dangling.stderr[-2000:]  # control
    app.mkdir()

    rerun = install("verdict")

    assert rerun.returncode == 0, rerun.stderr[-2000:]
    assert "[i] verdict record: hit" not in rerun.stderr, rerun.stderr[-2000:]
    assert "home-harness:" in rerun.stderr, rerun.stderr[-2000:]


def test_a_changed_byte_forces_the_full_install(world) -> None:
    install, project = world
    target = _deployed_file(project)
    original = target.read_bytes()
    target.write_bytes(original[:-1] + bytes([original[-1] ^ 0x01]))

    rerun = install()

    assert rerun.returncode == 0, rerun.stderr[-2000:]
    assert _NOOP not in rerun.stderr
    assert "install fast path: full run (edited deployed file)" in rerun.stderr
    # The full install reports the edit and keeps it (local-edit preservation).
    assert f"Kept {target.relative_to(project).as_posix()}: it was modified" in rerun.stdout
    assert target.read_bytes() != original


# A fresh cached HTTPS policy.source answers from the cache: no request, so no HTTP stack.
_CACHED_URL_POLICY = """
import sys, tempfile
from pathlib import Path
from apm_cli.policy.discovery import _fetch_from_url, _write_cache
from apm_cli.policy.schema import ApmPolicy
url = "https://policy.example.com/apm-policy.yml"
root = Path(tempfile.mkdtemp())
_write_cache(url, ApmPolicy(name="cached", version="1.0"), root, chain_refs=[url])
result = _fetch_from_url(url, root)
print("CACHED", result.cached, result.outcome)
print("LOADED", sorted(m for m in ("requests", "urllib3") if m in sys.modules))
"""


def test_a_cached_url_policy_does_not_import_the_http_stack(tmp_path: Path) -> None:
    env = {"HOME": str(tmp_path), "APM_HOME": str(tmp_path / ".apm")}
    result = subprocess.run(
        [sys.executable, "-c", _CACHED_URL_POLICY],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env={**os.environ, **env},
    )
    assert result.returncode == 0, result.stderr[-2000:]
    cached, loaded = result.stdout.splitlines()[-2:]
    assert cached.startswith("CACHED True ")
    assert loaded == "LOADED []"
