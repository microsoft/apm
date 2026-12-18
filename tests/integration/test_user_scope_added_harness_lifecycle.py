"""A harness added to the user targets announces the skill copy it writes (J37 step 4).

With claude converged, adding codex to ``~/.apm/apm.yml`` targets makes ``apm install
-g`` write the codex skill copy; the package line must name it, never say "(files
unchanged)" (I7: no silent success, and no false "unchanged" claim).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-INV-I7"),
]

_SKILL = "---\nname: live\ndescription: A live skill\n---\nlive\n"


def _evidence(result: CommandResult) -> str:
    return f"exit={result.returncode}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


def _package_lines(result: CommandResult, name: str) -> list[str]:
    """The tree lines printed under the package's own [+] line."""
    lines = result.stdout.splitlines()
    start = next(
        i for i, line in enumerate(lines) if line.strip().startswith("[+]") and name in line
    )
    tail = []
    for line in lines[start + 1 :]:
        if not line.startswith("  |--"):
            break
        tail.append(line.strip())
    return tail


def test_a_harness_added_to_the_user_targets_announces_its_skill_copy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    home = isolated.home
    for harness in (".claude", ".codex"):
        (home / harness).mkdir(parents=True, exist_ok=True)
    packages = LocalPackageFactory(home / "pkgs")
    source = packages.create("live-kit", version="1.0.0")
    packages.add_skill(source, "live", _SKILL)
    manifest = home / ".apm" / "apm.yml"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text("name: user\nversion: 1.0.0\ntargets:\n  - claude\n", encoding="utf-8")

    env = isolated.subprocess_env()
    env.update(APM_NON_INTERACTIVE="1", COLUMNS="200")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str) -> CommandResult:
        return runner.run(args, cwd=isolated.work_root, env=env, scenario_id=" ".join(args))

    first = apm("install", "-g", str(source.root))
    assert first.returncode == 0, _evidence(first)
    assert (home / ".claude" / "skills" / "live" / "SKILL.md").is_file(), _evidence(first)
    assert not (home / ".agents" / "skills" / "live").exists(), _evidence(first)

    text = manifest.read_text(encoding="utf-8")
    manifest.write_text(text.replace("  - claude\n", "  - claude\n  - codex\n"), encoding="utf-8")
    added = apm("install", "-g")

    assert added.returncode == 0, _evidence(added)
    assert (home / ".agents" / "skills" / "live" / "SKILL.md").read_text(
        encoding="utf-8"
    ) == _SKILL, _evidence(added)
    tree = _package_lines(added, "live-kit")
    assert "|-- (files unchanged)" not in tree, _evidence(added)
    skill_lines = [line for line in tree if "integrated" in line and "skill" in line.lower()]
    assert len(skill_lines) == 1, _evidence(added)
    assert skill_lines[0].startswith("|-- 1 skill(s) integrated -> .agents/skills/"), _evidence(
        added
    )

    converged = apm("install", "-g")
    assert converged.returncode == 0, _evidence(converged)
    assert not [line for line in _package_lines(converged, "live-kit") if "integrated" in line], (
        _evidence(converged)
    )


def test_a_target_dropped_from_the_user_targets_is_not_a_narrowed_run(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """J37 steps 5 and 10: dropping claude from ~/.apm/apm.yml while its skill copy is
    edited keeps and names that copy once, with no '--target' refresh that would re-add
    claude; once the user moves the file aside, the next install cleans the copy and
    never also says it kept it (QL 22:03, #4692 is the narrowed-run case only)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    home = isolated.home
    for harness in (".claude", ".codex"):
        (home / harness).mkdir(parents=True, exist_ok=True)
    packages = LocalPackageFactory(home / "pkgs")
    source = packages.create("live-kit", version="1.0.0")
    packages.add_skill(source, "live", _SKILL)
    manifest = home / ".apm" / "apm.yml"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(
        "name: user\nversion: 1.0.0\ntargets:\n  - claude\n  - codex\n", encoding="utf-8"
    )
    env = isolated.subprocess_env()
    env.update(APM_NON_INTERACTIVE="1", COLUMNS="200")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str) -> CommandResult:
        return runner.run(args, cwd=isolated.work_root, env=env, scenario_id=" ".join(args))

    assert apm("install", "-g", str(source.root)).returncode == 0
    kept = home / ".claude" / "skills" / "live" / "SKILL.md"
    kept.write_text(_SKILL + "\nMy own note.\n", encoding="utf-8")
    text = manifest.read_text(encoding="utf-8")
    manifest.write_text(text.replace("  - claude\n  - codex\n", "  - codex\n"), encoding="utf-8")

    for _ in range(2):  # the dropped run, then a rerun: neither re-adds claude
        dropped = apm("install", "-g")
        out = dropped.stdout + dropped.stderr
        assert dropped.returncode == 0, _evidence(dropped)
        assert kept.read_text(encoding="utf-8").endswith("My own note.\n"), _evidence(dropped)
        assert "not part of this install" not in out, _evidence(dropped)
        assert "--target codex,claude" not in out, _evidence(dropped)
        assert out.count(".claude/skills/live/SKILL.md") <= 1, _evidence(dropped)

    kept.rename(home / "live-note.md")
    cleaned = apm("install", "-g")
    out = cleaned.stdout + cleaned.stderr
    assert cleaned.returncode == 0, _evidence(cleaned)
    assert "~/.claude/skills/live/" in out, _evidence(cleaned)
    assert "Kept stale skill copy" not in out, _evidence(cleaned)
    assert not (home / ".claude" / "skills" / "live").exists(), _evidence(cleaned)
    assert (home / "live-note.md").read_text(encoding="utf-8").endswith("My own note.\n")
