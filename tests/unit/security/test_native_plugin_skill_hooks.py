"""The native type set counts a plugin's skill frontmatter hooks only on the gate answer.

``security/trust.native_plugin_exec_types`` is the one owner: with ``skill_hooks``
(the caller's gate answer) a skill whose frontmatter declares hooks, in any skill
folder the plugin deploys, makes ``hooks`` a type; without it no ``SKILL.md`` is read.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.security.executables import build_exec_trust_context, materialize_exec_map
from apm_cli.security.trust import admit_native_plugin, native_plugin_exec_types

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I4")]

_HOOKED = (
    "---\nname: {name}\ndescription: d\nhooks:\n  PreToolUse:\n    - matcher: Bash\n"
    "      hooks:\n        - type: command\n          command: echo ran\n---\n# h\n"
)


def _plugin(root: Path, manifest: str, skill: str) -> Path:
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(manifest, encoding="utf-8")
    path = root / skill / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(_HOOKED.format(name=path.parent.name), encoding="utf-8")
    return root


@pytest.mark.parametrize(
    ("manifest", "skill"),
    [
        pytest.param('{"name": "plug"}', "skills/hooked", id="default-skills"),
        pytest.param(
            '{"name": "plug", "skills": ["./extra-skills"]}',
            "extra-skills/review",
            id="declared-skill-folder",
        ),
    ],
)
def test_a_skill_frontmatter_hook_is_a_hooks_type_on_the_gate_answer(
    tmp_path: Path, manifest: str, skill: str
) -> None:
    plugin = _plugin(tmp_path / "plug", manifest, skill)
    assert native_plugin_exec_types(plugin, skill_hooks=True) == ("hooks",)
    assert native_plugin_exec_types(plugin) == ()
    gate_on = build_exec_trust_context(
        policy=None, project_data={"executables": {"allow": {}, "deny": {}}}
    )
    verdict = admit_native_plugin(materialize_exec_map(gate_on), ("acme/plug",), plugin)
    assert (verdict.allowed, verdict.reason) == (False, "unapproved-executables")


def test_without_the_gate_answer_no_skill_file_is_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Counted at ``os.open``: a gate-off caller opens no ``SKILL.md``."""
    plugin = _plugin(
        tmp_path / "plug", '{"name": "plug", "skills": ["./extra-skills"]}', "extra-skills/review"
    )
    opened: list[str] = []
    real_open = os.open

    def counting_open(path, *args, **kwargs):
        opened.append(os.fspath(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", counting_open)
    assert native_plugin_exec_types(plugin) == ()
    assert [p for p in opened if p.endswith("SKILL.md")] == []
    assert native_plugin_exec_types(plugin, skill_hooks=True) == ("hooks",)
    assert [p for p in opened if p.endswith("SKILL.md")], opened


@pytest.mark.parametrize(("gate", "types"), [("off", ()), ("on", ("hooks",))])
def test_a_locked_native_row_reads_skill_files_only_with_the_gate_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gate: str, types: tuple[str, ...]
) -> None:
    """The locked-row scan ``install --dry-run`` and ``--frozen`` previews ask
    (``withheld_executables``) passes its trust context: gate off, no ``SKILL.md`` is
    opened (counted at ``os.open``); gate on, the skill hook is a ``hooks`` type."""
    from types import SimpleNamespace

    from apm_cli.install.plan_admission import _declared_exec_types

    plugin = _plugin(tmp_path / "plug", '{"name": "plug"}', "skills/hooked")
    data = {"executables": {}} if gate == "on" else {}
    trust = build_exec_trust_context(policy=None, project_data=data, include_user=False)
    opened: list[str] = []
    real_open = os.open

    def counting_open(path, *args, **kwargs):
        opened.append(os.fspath(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", counting_open)
    package_info = SimpleNamespace(install_path=str(plugin))
    declared = _declared_exec_types(
        package_info, "acme/plug", whole=True, skill_hooks=lambda: trust
    )
    assert declared[3] == types
    assert bool([p for p in opened if p.endswith("SKILL.md")]) is (gate == "on"), opened
