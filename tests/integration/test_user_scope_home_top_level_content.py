"""User-scope installs deploy primitives only from ~/.apm/, never from HOME's top level (#6054)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from apm_cli.install.deployable_source_plan import DIRECT_SOURCE_PATTERNS

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-links.scope_policy"),
    pytest.mark.skipif(sys.platform == "win32", reason="HOME layout below is POSIX"),
]

_TARGETS = "claude,copilot"
_ROOTS = (".claude", ".copilot")
# Each pattern's .apm/ source directory and the body that makes it that primitive.
_SOURCE = {
    "prompts": ("prompts", "---\ndescription: stray prompt\n---\nhello\n"),
    "agents": ("agents", "---\nname: stray\ndescription: stray agent\n---\nagent\n"),
}


def _name(pattern: str) -> str:
    return "stray" + pattern.removeprefix("*")


@pytest.fixture
def home(tmp_path: Path) -> Path:
    root = tmp_path / "home"
    (root / ".apm").mkdir(parents=True)
    (root / ".apm" / "apm.yml").write_text(
        "name: home\nversion: 1.0.0\ndependencies:\n  apm: []\n", encoding="utf-8"
    )
    for target in _ROOTS:
        (root / target).mkdir()
    return root


def _install(apm: Path, home: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, "HOME": str(home), "APM_NON_INTERACTIVE": "1"}
    result = subprocess.run(
        [str(apm), "install", "-g", "--target", _TARGETS],
        cwd=home,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result


def _deployed(home: Path, stem: str) -> list[str]:
    found = []
    for target in _ROOTS:
        for path in (home / target).rglob("*"):
            if path.is_file() and path.name.startswith(stem):
                found.append(path.relative_to(home).as_posix())
    return sorted(found)


@pytest.mark.parametrize("primitive", sorted(DIRECT_SOURCE_PATTERNS))
def test_a_top_level_home_primitive_is_not_deployed_and_an_apm_one_is(
    apm_binary_path: Path, home: Path, primitive: str
) -> None:
    subdir, body = _SOURCE[primitive]
    name = _name(DIRECT_SOURCE_PATTERNS[primitive])
    (home / name).write_text(body, encoding="utf-8")
    kept = home / ".apm" / subdir / name.replace("stray", "mine")
    kept.parent.mkdir(parents=True)
    kept.write_text(body.replace("stray", "mine"), encoding="utf-8")

    _install(apm_binary_path, home)

    assert _deployed(home, "stray") == []
    assert _deployed(home, "mine"), "a primitive under ~/.apm/ still deploys"
    assert (home / name).read_text(encoding="utf-8") == body


def test_an_upgrade_removes_only_the_copies_apm_deployed_from_the_top_level(
    apm_binary_path: Path, home: Path
) -> None:
    # The copies an earlier release deployed: recorded as this scope's local content.
    sources = {}
    for primitive, pattern in DIRECT_SOURCE_PATTERNS.items():
        subdir, body = _SOURCE[primitive]
        source = home / ".apm" / subdir / _name(pattern)
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(body, encoding="utf-8")
        sources[primitive] = source
    _install(apm_binary_path, home)
    before = _deployed(home, "stray")
    assert before, "the earlier copies were deployed"
    # Their sources now sit at HOME's top level, next to files the user wrote by hand.
    for source in sources.values():
        shutil.move(source, home / source.name)
    handwritten = {
        home / ".claude" / "commands" / "handwritten.md": "mine\n",
        home / ".copilot" / "agents" / "handwritten.agent.md": "mine too\n",
    }
    for path, text in handwritten.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    upgrade = _install(apm_binary_path, home)

    assert _deployed(home, "stray") == []
    assert "Cleaned" in upgrade.stdout, upgrade.stdout
    assert {path: path.read_text(encoding="utf-8") for path in handwritten} == handwritten
    assert all((home / source.name).is_file() for source in sources.values())

    # The remedy: move them under ~/.apm/ and install again.
    for source in sources.values():
        shutil.move(home / source.name, source)
    _install(apm_binary_path, home)
    assert _deployed(home, "stray") == before
