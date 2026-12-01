"""R-198u: ``apm uninstall -g`` deletes relative to pinned directories (chain probe).

PROMISE: P-LAW-links.scope_policy -- the batched -g deletes keep the #5598 link
invariant; on posix every skill file and directory ``apm uninstall -g`` removes
under the harness root is removed relative to a pinned directory descriptor
(``dir_fd``), so the batching is active on the real uninstall path, not only in
unit cells. A path-only delete there means the per-delete HOME walk still runs.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.skipif(sys.platform == "win32", reason="dir_fd deletes are posix only"),
    pytest.mark.promise("P-LAW-links.scope_policy", "P-INV-I5"),
]

_PROBE = Path(__file__).resolve().parents[1] / "fixtures" / "perf" / "dirfd_probe"
_SKILLS = ("one", "two", "three")
_MARKER_SITE = "import os\nopen(os.environ['APM_ENTRY_MARKER'], 'w').close()\n"


def _skip_unless_source_entry_point(apm_binary_path: Path, tmp_path: Path) -> None:
    """Skip unless *apm_binary_path* loads a sitecustomize from PYTHONPATH.

    Both cells observe the CLI through a PYTHONPATH sitecustomize, which a frozen
    (PyInstaller) binary never loads: one ``apm --version`` with a marker one tells.
    """
    import subprocess

    site = tmp_path / "entry-site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(_MARKER_SITE, encoding="utf-8")
    marker = site / "loaded"
    env = {**os.environ, "APM_ENTRY_MARKER": str(marker)}
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(site), env.get("PYTHONPATH", ""))))
    subprocess.run(
        [str(apm_binary_path), "--version"], env=env, capture_output=True, timeout=120, check=False
    )
    if not marker.exists():
        pytest.skip("the probe needs the source entry point")


def test_g_uninstall_removes_skill_files_relative_to_a_pinned_directory(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    _skip_unless_source_entry_point(apm_binary_path, tmp_path)
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    package = world.isolated.package_root / "s"
    write(package / "apm.yml", "name: s\nversion: 1.0.0\n")
    for name in _SKILLS:
        write(
            package / ".apm" / "skills" / name / "SKILL.md",
            f"---\nname: {name}\ndescription: {name}\n---\n# {name}\n",
        )
    dump_yaml(
        {
            "name": "user",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [str(package)]},
        },
        world.isolated.config_root / "apm.yml",
    )
    (home / ".claude").mkdir()
    world.apm("install", "-g", cwd=home)
    skills = home / ".claude" / "skills"
    assert all((skills / name / "SKILL.md").is_file() for name in _SKILLS)
    log = tmp_path / "dirfd.jsonl"
    world.env["APM_DIRFD_PROBE_LOG"] = str(log)
    world.env["PYTHONPATH"] = os.pathsep.join(
        filter(None, (str(_PROBE), world.env.get("PYTHONPATH", "")))
    )

    result = world.apm("uninstall", "-g", str(package), cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, text
    assert not any((skills / name).exists() for name in _SKILLS), text
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    # A relative name (dir_fd) or the absolute path under the skills root.
    under = [
        call
        for call in calls
        if call["dir_fd"]
        or call["path"].startswith(str(skills))
        or call["path"] in _SKILLS
        or call["path"] == "SKILL.md"
    ]
    assert under, calls  # the probe saw the deletes
    walked = [call for call in under if not call["dir_fd"]]
    assert walked == [], walked  # every skill delete ran relative to a pinned fd
    assert sum(call["dir_fd"] for call in under) >= 2 * len(_SKILLS), under


_LINK_CHANGE = Path(__file__).resolve().parents[1] / "fixtures" / "link_change"


def test_g_uninstall_never_follows_a_link_that_appears_mid_command(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R-5720: a deployed skill directory that becomes a link (to a directory outside the
    harness root) while uninstall -g runs is never followed: nothing at the link's target
    is removed, the command exits 1, names the link once and reports the cleanup as
    incomplete."""
    _skip_unless_source_entry_point(apm_binary_path, tmp_path)
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    package = world.isolated.package_root / "s"
    write(package / "apm.yml", "name: s\nversion: 1.0.0\n")
    write(
        package / ".apm" / "skills" / "one" / "SKILL.md", "---\nname: one\ndescription: one\n---\n"
    )
    write(package / ".apm" / "skills" / "one" / "sub" / "ref.md", "ref\n")
    dump_yaml(
        {
            "name": "user",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [str(package)]},
        },
        world.isolated.config_root / "apm.yml",
    )
    (home / ".claude").mkdir()
    world.apm("install", "-g", cwd=home)
    skill = home / ".claude" / "skills" / "one"
    elsewhere = tmp_path / "elsewhere" / "one"
    (elsewhere / "sub").mkdir(parents=True)
    (elsewhere / "SKILL.md").write_bytes((skill / "SKILL.md").read_bytes())
    (elsewhere / "sub" / "ref.md").write_text("ref\n", encoding="utf-8")
    (elsewhere / "notes.md").write_text("notes\n", encoding="utf-8")
    before = {
        path.relative_to(elsewhere).as_posix(): path.read_bytes()
        for path in sorted(elsewhere.rglob("*"))
        if path.is_file()
    }
    world.env["APM_LINK_CHANGE_SPEC"] = json.dumps({"dir": str(skill), "target": str(elsewhere)})
    world.env["PYTHONPATH"] = os.pathsep.join(
        filter(None, (str(_LINK_CHANGE), world.env.get("PYTHONPATH", "")))
    )

    result = world.apm("uninstall", "-g", str(package), cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert skill.is_symlink(), "the fixture changed the directory into a link"
    after = {
        path.relative_to(elsewhere).as_posix(): path.read_bytes()
        for path in sorted(elsewhere.rglob("*"))
        if path.is_file()
    }
    assert after == before, text
    assert result.returncode == 1, text
    assert text.count(".claude/skills/one ->") + text.count(".claude/skills/one:") == 1, text
    assert "cleanup is incomplete" in text, text
