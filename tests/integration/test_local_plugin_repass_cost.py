"""Re-passing unchanged local plugins skips their copy and normalization (#5838).

``apm install -g`` re-passed with the same 23 local plugins used to copy and
normalize every plugin again. A plugin whose source still matches its lock row
reuses the image in ``apm_modules`` instead, but only when that image proves
itself: any edit to the source, any tampered or planted file in the image, or an
image another build normalized takes the full copy-and-normalize path, and
the deployed bytes always equal the source.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest

from apm_cli.utils.content_hash import compute_package_digests
from apm_cli.utils.yaml_io import load_yaml
from tests.fixtures.perf import serve_offline
from tests.fixtures.perf.counters import run_counted
from tests.fixtures.perf.plugins import PluginWorld, build_plugin_world

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-PERF-count-budgets"),
]

_TARGET = ("--target", "opencode")
_EDITED = "np00"
_SKILL = "np00-s0"


def _image(config_root: Path) -> Path:
    return config_root / "apm_modules" / "_local" / _EDITED


def _edit_source(world: PluginWorld, config_root: Path) -> None:
    skill = world.new[0] / "skills" / _SKILL / "SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"\nEdited after install.\n")


def _tamper_image(world: PluginWorld, config_root: Path) -> None:
    skill = _image(config_root) / ".apm" / "skills" / _SKILL / "SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"\nTampered in apm_modules.\n")


def _plant_in_image(world: PluginWorld, config_root: Path) -> None:
    planted = _image(config_root) / ".apm" / "skills" / _SKILL / "planted.md"
    planted.write_text("# Planted in apm_modules\n", encoding="ascii")


def _stale_build(world: PluginWorld, config_root: Path) -> None:
    """Every image was normalized by another build (same version string)."""
    for stamp in sorted((config_root / "apm_modules" / "_local").glob("*/.apm/.build")):
        stamp.write_text("another-dev-build\n", encoding="ascii")


def _unchanged(world: PluginWorld, config_root: Path) -> None:
    return None


_MUTATIONS: dict[str, Callable[[PluginWorld, Path], None]] = {
    "unchanged": _unchanged,
    "source-edit": _edit_source,
    "image-tamper": _tamper_image,
    "image-plant": _plant_in_image,
    "stale-build": _stale_build,
}


def _repass(apm: list[str], mutation: str) -> dict:
    work = Path(tempfile.mkdtemp(prefix="apm-repass-"))
    try:
        with serve_offline((), work / "world") as world:
            isolated = world.isolated
            plugins = build_plugin_world(isolated.package_root / "plugins")
            (isolated.home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
            env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}
            every = [*map(str, plugins.pre), *map(str, plugins.new)]
            first, _ = run_counted(
                [*apm, "install", "-g", *_TARGET, *every],
                cwd=isolated.home,
                env=env,
                log=work / "first.jsonl",
                fs=False,
            )
            assert first.returncode == 0, first.stdout[-3000:] + first.stderr[-3000:]
            _MUTATIONS[mutation](plugins, isolated.config_root)
            result, counts = run_counted(
                [*apm, "install", "-g", *_TARGET, *every],
                cwd=isolated.home,
                env=env,
                log=work / "repass.jsonl",
                fs=False,
                calls=True,
            )
            skills = isolated.home / ".config" / "opencode" / "skills"
            source = plugins.new[0] / "skills" / _SKILL
            lock = load_yaml(isolated.config_root / "apm.lock.yaml")
            row = next(
                r for r in lock["dependencies"] if str(r.get("local_path", "")).endswith(_EDITED)
            )
            return {
                "result": result,
                "calls": counts["calls"],
                "deployed": {
                    p.relative_to(skills / _SKILL).as_posix(): p.read_bytes()
                    for p in sorted((skills / _SKILL).rglob("*"))
                    if p.is_file()
                },
                "source": {
                    p.relative_to(source).as_posix(): p.read_bytes()
                    for p in sorted(source.rglob("*"))
                    if p.is_file()
                },
                "row_hash": row["content_hash"],
                "source_digests": compute_package_digests(plugins.new[0], legacy=True),
            }
    finally:
        shutil.rmtree(work, ignore_errors=True)


@pytest.fixture(scope="module")
def repasses(apm_engine_command) -> dict[str, dict]:
    return {name: _repass(list(apm_engine_command), name) for name in _MUTATIONS}


# Normalizations a re-pass of the 23 plugins may cost, per mutation.
_EXPECTED_NORMALIZE = {
    "unchanged": 0,
    "source-edit": 1,
    "image-tamper": 1,
    "image-plant": 1,
    "stale-build": 23,
}


@pytest.mark.parametrize("mutation", list(_MUTATIONS))
def test_repass_normalizes_only_what_cannot_prove_itself(mutation: str, repasses) -> None:
    run = repasses[mutation]
    result = run["result"]
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    assert run["calls"].get("normalize_plugin_directory", 0) == _EXPECTED_NORMALIZE[mutation], run[
        "calls"
    ]
    assert run["calls"].get("copytree", 0) <= _EXPECTED_NORMALIZE[mutation], run["calls"]


@pytest.mark.parametrize("mutation", list(_MUTATIONS))
def test_only_a_differing_image_is_reported(mutation: str, repasses) -> None:
    """A tampered or planted image is named once; a source edit or new build is silent."""
    result = repasses[mutation]["result"]
    output = result.stdout + result.stderr
    expected = 1 if mutation in {"image-tamper", "image-plant"} else 0
    assert output.count("Cached copy of") == expected, output[-3000:]
    if expected:
        assert f"Cached copy of {_EDITED}" in output or _EDITED in output, output[-3000:]


@pytest.mark.parametrize("mutation", list(_MUTATIONS))
def test_repass_deploys_the_source_bytes(mutation: str, repasses) -> None:
    run = repasses[mutation]
    assert run["deployed"] == run["source"], sorted(set(run["deployed"]) ^ set(run["source"]))
    digests = run["source_digests"]
    assert run["row_hash"] in {digests.legacy, digests.framed}
