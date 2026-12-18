"""#5611: MCP write evidence gives one verdict on every runtime when HOME is reached through a link.

The user-scope evidence is bound to HOME. When HOME is recreated at the same
path (a new inode), install proves the evidence again before it trusts it.
The proof reads each recorded config path under the resolved HOME; a path
recorded through the link spelling must prove exactly like the resolved one,
and a link planted below HOME must be refused whichever spelling recorded it.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-legacy-mcp-ownership-key-migration"),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX symbolic links"),
]

_SERVER = "notes"
_CONFIGS = {
    "claude": (".claude", ".claude.json"),
    "cursor": (".cursor", "mcp.json"),
    "codex": (".codex", "config.toml"),
}


def _world(
    tmp_path: Path, target: str, *, resolved_roots: bool = False
) -> tuple[IsolatedApmEnvironment, dict, Path]:
    """A -g world whose HOME is reached through a symbolic link, with *target*'s server.

    With *resolved_roots* the configured harness roots (``CLAUDE_CONFIG_DIR``,
    ``CODEX_HOME``) are spelled through the resolved HOME instead.
    """
    real = tmp_path / "real"
    real.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(real, target_is_directory=True)
    isolated = IsolatedApmEnvironment.create(linked / "world", base_env=os.environ)
    home = isolated.home
    for folder, _name in _CONFIGS.values():
        (home / folder).mkdir(parents=True, exist_ok=True)
    roots = Path(os.path.realpath(home)) if resolved_roots else home
    env = isolated.subprocess_env(
        overrides={
            "APM_NON_INTERACTIVE": "1",
            "CLAUDE_CONFIG_DIR": str(roots / ".claude"),
            "CODEX_HOME": str(roots / ".codex"),
        }
    )
    folder, name = _CONFIGS[target]
    dump_yaml(
        {
            "name": "user-scope",
            "version": "1.0.0",
            "targets": [target],
            "dependencies": {
                "mcp": [
                    {
                        "name": _SERVER,
                        "registry": False,
                        "transport": "http",
                        "url": "http://127.0.0.1:8000/notes",
                    }
                ]
            },
        },
        isolated.config_root / "apm.yml",
    )
    return isolated, env, home / folder / name


def _recreate_home(home: Path) -> None:
    """The same HOME path with a new inode: the evidence must be proven again."""
    moved = home.with_name("home.before")
    home.rename(moved)
    shutil.copytree(moved, home, symlinks=True)


def _deselect(isolated: IsolatedApmEnvironment) -> None:
    manifest = load_yaml(isolated.config_root / "apm.yml")
    manifest["dependencies"]["mcp"] = []
    dump_yaml(manifest, isolated.config_root / "apm.yml")
    (isolated.config_root / "apm.lock.yaml").unlink()


@pytest.mark.parametrize("target", sorted(_CONFIGS))
def test_a_linked_home_gives_every_runtime_the_same_verdict(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Declared: silent and kept. Deselected without a lockfile: retired, and audit agrees."""
    isolated, env, config = _world(tmp_path, target)
    runner = ApmLifecycleRunner((str(apm_binary_path),), scenario_timeout_seconds=300)
    install = ("install", "--global", "--target", target, "--no-policy")
    project = isolated.work_root
    seeded = runner.run_sequence(
        (install, install),
        expected_returncodes=(0, 0),
        scenario_id=f"linked-home-{target}-declared",
        cwd=project,
        env=env,
    )
    assert _SERVER in config.read_text(encoding="utf-8")
    declared = seeded[1].stdout + seeded[1].stderr
    assert "Kept" not in declared and "Invalid MCP write evidence" not in declared, declared

    _recreate_home(isolated.home)
    _deselect(isolated)
    results = runner.run_sequence(
        (
            install,
            ("install", "--global", "--frozen", "--target", target, "--no-policy"),
        ),
        expected_returncodes=(0, 0),
        scenario_id=f"linked-home-{target}-deselected",
        cwd=project,
        env=env,
    )
    audit = runner.run_sequence(
        (("audit", "--ci", "--no-policy"),),
        expected_returncodes=(0,),
        scenario_id=f"linked-home-{target}-audit",
        cwd=isolated.config_root,
        env=env,
    )

    assert _SERVER not in config.read_text(encoding="utf-8")
    for result in (*results, *audit):
        output = result.stdout + result.stderr
        assert "Invalid MCP write evidence" not in output, output
        assert "Kept every MCP entry" not in output, output
        assert output.isascii(), output
    evidence = isolated.config_root / "deployment-receipts" / "mcp"
    assert not list(evidence.glob("*.unusable")), sorted(evidence.iterdir())


@pytest.mark.parametrize("target", sorted(_CONFIGS))
def test_old_receipts_get_the_same_verdict(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Evidence recorded by an earlier release, through the resolved HOME, still retires.

    Earlier releases recorded some runtimes' config path through the resolved
    HOME. On load that record is spelled under the lexical HOME, so a lockless
    deselect after a HOME recreate retires the entry as for a fresh record.
    """
    isolated, env, config = _world(tmp_path, target)
    runner = ApmLifecycleRunner((str(apm_binary_path),), scenario_timeout_seconds=300)
    install = ("install", "--global", "--target", target, "--no-policy")
    runner.run_sequence(
        (install,),
        expected_returncodes=(0,),
        scenario_id=f"old-receipt-{target}-seed",
        cwd=isolated.work_root,
        env=env,
    )
    (receipt,) = (isolated.config_root / "deployment-receipts" / "mcp").glob("*.json")
    data = json.loads(receipt.read_text(encoding="utf-8"))
    lexical = os.path.abspath(isolated.home)
    resolved = os.path.realpath(isolated.home)
    configs = [row["config"] for row in data["writes"] if row.get("config")]
    assert configs, data
    assert all(path.startswith(lexical + "/") for path in configs), configs
    for row in data["writes"]:
        if row.get("config"):
            row["config"] = resolved + row["config"][len(lexical) :]
    receipt.write_text(json.dumps(data), encoding="utf-8")

    _recreate_home(isolated.home)
    _deselect(isolated)
    result = runner.run(install, cwd=isolated.work_root, env=env)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert _SERVER not in config.read_text(encoding="utf-8"), output
    assert "Invalid MCP write evidence" not in output, output
    assert "Kept every MCP entry" not in output, output
    assert output.isascii(), output


@pytest.mark.parametrize(
    ("target", "spelling"),
    [
        *((target, "lexical") for target in sorted(_CONFIGS)),
        ("claude", "resolved"),
        ("codex", "resolved"),
    ],
)
def test_a_link_planted_below_home_is_never_proven(
    tmp_path: Path, apm_binary_path: Path, target: str, spelling: str
) -> None:
    """A config folder relinked inside HOME after the write never proves the evidence.

    Whichever spelling configures the harness root: a root spelled through the
    resolved HOME is one a -g command writes through, and still proves nothing.
    """
    isolated, env, config = _world(tmp_path, target, resolved_roots=spelling == "resolved")
    runner = ApmLifecycleRunner((str(apm_binary_path),), scenario_timeout_seconds=300)
    install = ("install", "--global", "--target", target, "--no-policy")
    runner.run_sequence(
        (install,),
        expected_returncodes=(0,),
        scenario_id=f"planted-link-{target}-{spelling}-seed",
        cwd=isolated.work_root,
        env=env,
    )
    _recreate_home(isolated.home)
    folder = config.parent
    relocated = folder.with_name(folder.name + "-real")
    folder.rename(relocated)
    folder.symlink_to(relocated, target_is_directory=True)
    written = (relocated / config.name).read_bytes()
    _deselect(isolated)

    result = runner.run(install, cwd=isolated.work_root, env=env)

    output = result.stdout + result.stderr
    assert (relocated / config.name).read_bytes() == written, output
    assert _SERVER in (relocated / config.name).read_text(encoding="utf-8"), output
    assert output.isascii(), output
