"""APMLifecycle: audit never reads APM's own package store as harness content (#7567).

PROMISE: P-INV-I3 -- `apm install -g --frozen` and `apm audit --ci` agree. With
``CLAUDE_CONFIG_DIR`` set to the home folder, Claude's folder contains APM's
package store (``APM_HOME/apm_modules``); the audit replay must not report the
store as unintegrated Claude content, while a real finding in Claude's folder
is still reported (source: #7567 apm-scope record).
CELL: OP=install-g,frozen,audit SRC=local PRIM=skill SCOPE=user TGT=claude+copilot
HOME={plain,linked} CLAUDE_CONFIG_DIR={$HOME,unset} POLICY=enforcing(block)
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I3", "P-INV-I6"),
]

_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny: ['acme/never-installed']\n"
)
_STORE_LINE = "unintegrated: apm_modules/"


def _flat(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


@pytest.mark.parametrize(
    ("config_dir_home", "linked_home"),
    [(True, False), (True, True), (False, False)],
    ids=["config-dir-home", "config-dir-linked-home", "config-dir-unset"],
)
def test_audit_agrees_with_frozen_when_claude_folder_holds_the_package_store(
    tmp_path: Path, apm_binary_path: Path, config_dir_home: bool, linked_home: bool
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    real_home = world.isolated.home
    package = world.isolated.package_root / "pl"
    write(package / "apm.yml", "name: pl\nversion: 1.0.0\n")
    write(package / ".apm/skills/pl/SKILL.md", "---\nname: pl\ndescription: d\n---\n# pl\n")
    dump_yaml(
        {"name": "user", "version": "1.0.0", "targets": ["claude", "copilot"]},
        world.isolated.config_root / "apm.yml",
    )
    home = real_home
    if linked_home:
        home = tmp_path / "linked-home"
        home.symlink_to(real_home)
        for key, value in list(world.env.items()):
            if isinstance(value, str) and value.startswith(str(real_home)):
                world.env[key] = str(home) + value[len(str(real_home)) :]
        world.env.update(HOME=str(home), USERPROFILE=str(home))
    if config_dir_home:
        world.env["CLAUDE_CONFIG_DIR"] = str(home)
    else:
        world.env.pop("CLAUDE_CONFIG_DIR", None)
    policy = write(tmp_path / "org-policy.yml", _POLICY)
    world.apm("config", "set", "policy-source", str(policy), cwd=home)

    installed = world.apm("install", "-g", str(package), cwd=home)

    assert "enforcement=block" in _flat(installed), _flat(installed)  # policy ON
    frozen = world.apm("install", "-g", "--frozen", cwd=home)
    assert _flat(frozen).isascii(), _flat(frozen)
    audited = world.apm("audit", "--ci", "--no-fail-fast", cwd=home / ".apm", expect=None)
    assert audited.returncode == 0, _flat(audited)
    assert _STORE_LINE not in _flat(audited), _flat(audited)
    assert _flat(audited).isascii(), _flat(audited)

    # A real finding in Claude's folder is still reported: the deployed skill removed.
    skills = real_home / "skills" if config_dir_home else real_home / ".claude" / "skills"
    deployed = skills / "pl" / "SKILL.md"
    assert deployed.is_file(), sorted(p.name for p in skills.parent.iterdir())
    deployed.unlink()
    missing = world.apm("audit", "--ci", "--no-fail-fast", cwd=home / ".apm", expect=None)
    assert missing.returncode == 1, _flat(missing)
    rel = "skills/pl/SKILL.md" if config_dir_home else ".claude/skills/pl/SKILL.md"
    assert rel in _flat(missing), _flat(missing)
    assert _STORE_LINE not in _flat(missing), _flat(missing)
