"""User-scope installs deploy primitives only from ~/.apm/, never from HOME's top level (#6054)."""

from __future__ import annotations

import json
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


def _hook_file(command: str, matcher: str = "Bash") -> str:
    entry = {"matcher": matcher, "hooks": [{"type": "command", "command": command}]}
    return json.dumps({"hooks": {"PreToolUse": [entry]}})


def _mentions(home: Path, text: str) -> list[str]:
    return sorted(
        path.relative_to(home).as_posix()
        for target in _ROOTS
        for path in (home / target).rglob("*")
        if path.is_file() and text in path.read_text(encoding="utf-8", errors="replace")
    )


def test_a_hooks_folder_at_the_home_top_level_is_not_integrated(
    apm_binary_path: Path, home: Path
) -> None:
    top = home / "hooks" / "hooks.json"
    top.parent.mkdir()
    top.write_text(_hook_file("echo top-level-hooks-folder"), encoding="utf-8")
    kept = home / ".apm" / "hooks" / "kept.json"
    kept.parent.mkdir(parents=True)
    kept.write_text(_hook_file("echo apm-hooks-folder"), encoding="utf-8")

    _install(apm_binary_path, home)

    settings = (home / ".claude" / "settings.json").read_text(encoding="utf-8")
    assert "apm-hooks-folder" in settings and "top-level-hooks-folder" not in settings
    assert _mentions(home, "top-level-hooks-folder") == []
    assert _mentions(home, "apm-hooks-folder"), "a hook under ~/.apm/hooks/ still integrates"


def test_an_upgrade_retires_hooks_apm_merged_from_the_home_top_level(
    apm_binary_path: Path, home: Path
) -> None:
    own = {"matcher": "Read", "hooks": [{"type": "command", "command": "echo users-own"}]}
    settings = home / ".claude" / "settings.json"
    settings.write_text(json.dumps({"hooks": {"PreToolUse": [own]}}), encoding="utf-8")
    # The entry an earlier release merged: recorded as this scope's local content.
    source = home / ".apm" / "hooks" / "top.json"
    source.parent.mkdir(parents=True)
    source.write_text(_hook_file("echo merged-earlier"), encoding="utf-8")
    _install(apm_binary_path, home)
    assert _mentions(home, "merged-earlier"), "the earlier entries were merged"
    moved = home / "hooks" / "top.json"
    moved.parent.mkdir()
    shutil.move(source, moved)

    upgrade = _install(apm_binary_path, home)

    assert _mentions(home, "merged-earlier") == []
    assert "Cleaned" in upgrade.stdout, upgrade.stdout
    entries = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert [json.dumps(e, sort_keys=True) for e in entries] == [json.dumps(own, sort_keys=True)]
    assert moved.read_text(encoding="utf-8") == _hook_file("echo merged-earlier")


# A project whose root is HOME is project scope: its top level stays content (#6054).
_PROJECT_FILES = {
    "x.prompt.md": "---\ndescription: home project prompt\n---\nhello\n",
    "y.agent.md": "---\nname: y\ndescription: home project agent\n---\nagent\n",
    "hooks/h.json": _hook_file("echo home-project-hook"),
}
_PROJECT_ROOTS = (".github", ".claude")


def _project(root: Path) -> Path:
    # A project's root-level primitives deploy when it has .apm/ (at HOME, ~/.apm/ always does).
    for target in (*_PROJECT_ROOTS, ".apm"):
        (root / target).mkdir(parents=True)
    (root / "apm.yml").write_text(
        "name: homeproj\nversion: 1.0.0\ntargets: [copilot, claude]\ndependencies:\n  apm: []\n",
        encoding="utf-8",
    )
    for rel, text in _PROJECT_FILES.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _project_install(apm: Path, root: Path, home: Path) -> subprocess.CompletedProcess:
    home.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "HOME": str(home), "APM_NON_INTERACTIVE": "1"}
    return subprocess.run(
        [str(apm), "install"], cwd=root, env=env, capture_output=True, text=True, timeout=120
    )


def _project_tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for target in _PROJECT_ROOTS
        for path in sorted((root / target).rglob("*"))
        if path.is_file()
    }


def test_a_project_rooted_at_home_deploys_its_top_level_content(
    apm_binary_path: Path, tmp_path: Path
) -> None:
    # The same project away from HOME: a root no release treats specially.
    elsewhere = _project(tmp_path / "elsewhere" / "proj")
    away = _project_install(apm_binary_path, elsewhere, tmp_path / "elsewhere" / "home")
    at_home = _project(tmp_path / "home")

    result = _project_install(apm_binary_path, at_home, at_home)

    assert away.returncode == 0, away.stdout + away.stderr
    assert result.returncode == 0, result.stdout + result.stderr
    deployed = _project_tree(at_home)
    assert deployed == _project_tree(elsewhere)
    names = {Path(rel).name for rel in deployed}
    assert {"x.prompt.md", "y.agent.md", "x.md", "y.md", "settings.json"} <= names, sorted(names)
    assert any("home-project-hook" in data.decode() for data in deployed.values())


def test_reinstalling_a_project_rooted_at_home_keeps_what_it_deployed(
    apm_binary_path: Path, tmp_path: Path
) -> None:
    root = _project(tmp_path / "home")
    # The deployment an earlier release made: installed while the root was not HOME.
    first = _project_install(apm_binary_path, root, tmp_path / "other-home")
    assert first.returncode == 0, first.stdout + first.stderr
    before = _project_tree(root)
    lock_before = (root / "apm.lock.yaml").read_text(encoding="utf-8")

    upgrade = _project_install(apm_binary_path, root, root)

    assert upgrade.returncode == 0, upgrade.stdout + upgrade.stderr
    assert "Cleaned" not in upgrade.stdout, upgrade.stdout
    assert _project_tree(root) == before
    assert "x.prompt.md" in lock_before
    assert "x.prompt.md" in (root / "apm.lock.yaml").read_text(encoding="utf-8")


def test_an_upgrade_keeps_a_top_level_copy_the_user_edited(
    apm_binary_path: Path, home: Path
) -> None:
    # The copy an earlier release deployed (recorded as this scope's local content),
    # then edited by the user before the upgrade.
    subdir, body = _SOURCE["prompts"]
    source = home / ".apm" / subdir / _name(DIRECT_SOURCE_PATTERNS["prompts"])
    source.parent.mkdir(parents=True)
    source.write_text(body, encoding="utf-8")
    _install(apm_binary_path, home)
    copies = _deployed(home, "stray")
    assert copies, "the earlier copies were deployed"
    edited = home / copies[0]
    edited.write_text(edited.read_text(encoding="utf-8") + "\nmy edit\n", encoding="utf-8")
    before = edited.read_bytes()
    shutil.move(source, home / source.name)

    upgrade = _install(apm_binary_path, home)

    assert edited.read_bytes() == before
    assert copies[0] in upgrade.stdout + upgrade.stderr, upgrade.stdout + upgrade.stderr
