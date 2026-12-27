"""APMLifecycle: --dry-run reports the req-tg-011 skip of an excluded Agent Plugin (#5781).

PROMISE: P-INV-I3 -- ``apm install --frozen`` and ``apm audit --ci`` agree with
``apm install`` on that skip: frozen exits 0 with the same single skip line and
writes nothing, with or without a ``skills:`` selection (#7512).

PROMISE: P-INV-I7 -- ``apm install --dry-run`` reports the same per-dependency
deployment decision a real install makes, without mutating state: an Agent
Plugins dependency the selected targets exclude is shown as skipped with the
install's single diagnostic, and an ordinary dependency as installed
(source: openapm-v0.1 req-tg-011, section 8.5.5; issue #5781)
CELL: OP=install --dry-run|install SRC=local PRIM=skill PKG=agent-plugin+ordinary
TGT={claude, codex} (non-host targets) SCOPE=project
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.agent_plugins.constants import MCP_SCHEMA_ID, PLUGIN_SCHEMA_ID
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.lens.ci_scope import CI_ENV_VARS
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.lifecycle import driver
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshot
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7", "P-INV-I3"),
]

_SKIP = "No selected target received this package"
# The one line naming the #2796 rule when it fails a run (#7570).
_REFUSAL = (
    "No selected target received a package: an Agent Plugin was skipped for the "
    "selected targets and no other dependency deployed to them; run the step printed "
    "for it above."
)


# Policy enforcement on (record #7512): block mode, denying nothing these cells install.
_POLICY = "name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny:\n    - contoso/forbidden\n"


def _policy_file(root: Path) -> Path:
    path = root / "org-policy.yml"
    path.write_text(_POLICY, encoding="ascii")
    return path


def _with_policy(args: tuple[str, ...], policy: Path) -> tuple[str, ...]:
    """Every install and audit run is governed by the block-mode policy."""
    return (*args, "--policy", str(policy)) if args[0] in ("install", "audit") else args


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="ascii")


def _skill(name: str) -> str:
    return f"---\nname: {name}\ndescription: Skill {name}.\n---\n# {name}\n"


def _world(
    project: Path,
    target: str,
    selected: bool = False,
    deps: tuple[str, ...] = ("kit", "plain"),
    plain_targets: str | None = None,
) -> None:
    """The #5781 reporter's batch: one Agent Plugins kit and one ordinary package."""
    kit = project / "vendor" / "ap-kit"
    _write(kit / "skills" / "kit-skill" / "SKILL.md", _skill("kit-skill"))
    _write(
        kit / "plugin.json",
        json.dumps(
            {"$schema": PLUGIN_SCHEMA_ID, "name": "ap-kit", "version": "1.0.0"}, sort_keys=True
        ),
    )
    plain = project / "vendor" / "plain"
    _write(plain / "apm.yml", "name: plain\nversion: 1.0.0\n")
    _write(plain / ".apm" / "skills" / "plain-skill" / "SKILL.md", _skill("plain-skill"))
    (project / KNOWN_TARGETS[target].root_dir).mkdir(parents=True, exist_ok=True)
    _write(
        project / "apm.yml",
        f"name: repro\nversion: 0.1.0\ntargets:\n  - {target}\n"
        "dependencies:\n  apm:\n"
        + (
            (
                "    - path: ./vendor/ap-kit\n      skills: [kit-skill]\n"
                if selected
                else "    - ./vendor/ap-kit\n"
            )
            if "kit" in deps
            else ""
        )
        + (
            (
                f"    - path: ./vendor/plain\n      targets: [{plain_targets}]\n"
                if plain_targets
                else "    - ./vendor/plain\n"
            )
            if "plain" in deps
            else ""
        ),
    )


def _lines(result: CommandResult, needle: str) -> list[str]:
    return [line.strip() for line in (result.stdout + result.stderr).splitlines() if needle in line]


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_dry_run_reports_the_agent_plugin_skip_a_real_install_makes(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "repro"
    policy = _policy_file(isolated.work_root)
    _world(project, target)

    def apm(*args: str) -> CommandResult:
        result = runner.run(_with_policy(args, policy), cwd=project, env=env)
        for stream in (result.stdout, result.stderr):
            assert stream.isascii(), _evidence(result)
        return result

    before = LifecycleStateSnapshot.capture(project, targets=(target,))
    preview = apm("install", "--dry-run")
    assert preview.returncode == 0, _evidence(preview)
    assert "enforcement=block" in preview.stdout + preview.stderr, _evidence(preview)
    # The preview mutates nothing.
    assert LifecycleStateSnapshot.capture(project, targets=(target,)) == before

    # Decisive: the per-dependency decisions match the real install's.
    assert _lines(preview, "./vendor/ap-kit -> skip"), _evidence(preview)
    assert not _lines(preview, "./vendor/ap-kit -> install"), _evidence(preview)
    assert _lines(preview, "./vendor/plain -> install"), _evidence(preview)
    # I9: the install's single skip diagnostic, once.
    assert len(_lines(preview, _SKIP)) == 1, _evidence(preview)
    assert "would install 1 APM dependency" in preview.stdout + preview.stderr, _evidence(preview)

    installed = apm("install")
    assert installed.returncode == 0, _evidence(installed)
    assert len(_lines(installed, _SKIP)) == 1, _evidence(installed)
    assert _lines(preview, _SKIP) == _lines(installed, _SKIP)
    skills = project / KNOWN_TARGETS[target].skills_rel_root
    assert (skills / "plain-skill" / "SKILL.md").is_file()
    assert not (skills / "kit-skill").exists()


@pytest.mark.parametrize("selected", [False, True], ids=["whole-plugin", "skills-selected"])
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_frozen_install_and_audit_agree_with_the_install_that_skipped_the_plugin(
    tmp_path: Path, apm_binary_path: Path, target: str, selected: bool
) -> None:
    """After an install that skips the Agent Plugin for its targets, ``install --frozen``
    on the same lockfile exits 0 with the same skip line and writes nothing, and
    ``audit --ci`` passes (#7512)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "repro"
    policy = _policy_file(isolated.work_root)
    _world(project, target, selected)

    def apm(*args: str) -> CommandResult:
        result = runner.run(_with_policy(args, policy), cwd=project, env=env)
        for stream in (result.stdout, result.stderr):
            assert stream.isascii(), _evidence(result)
        return result

    installed = apm("install")
    assert installed.returncode == 0, _evidence(installed)
    assert "enforcement=block" in installed.stdout + installed.stderr, _evidence(installed)
    assert len(_lines(installed, _SKIP)) == 1, _evidence(installed)
    before = LifecycleStateSnapshot.capture(project, targets=(target,))
    lock = (project / "apm.lock.yaml").read_bytes()

    frozen = apm("install", "--frozen")

    assert frozen.returncode == 0, _evidence(frozen)
    assert _lines(frozen, _SKIP) == _lines(installed, _SKIP), _evidence(frozen)
    assert "Installation failed" not in frozen.stdout + frozen.stderr, _evidence(frozen)
    assert LifecycleStateSnapshot.capture(project, targets=(target,)) == before
    assert (project / "apm.lock.yaml").read_bytes() == lock
    if not selected:  # a selected plugin's audit is #7511's cell below
        audit = apm("audit", "--ci")
        assert audit.returncode == 0, _evidence(audit)


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_audit_agrees_with_the_install_that_skipped_a_skills_selected_plugin(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """``audit --ci`` passes after the install that skipped a ``skills:``-selected
    Agent Plugin for its targets (#7511)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "repro"
    policy = _policy_file(isolated.work_root)
    _world(project, target, selected=True)
    installed = runner.run(_with_policy(("install",), policy), cwd=project, env=env)
    assert installed.returncode == 0, _evidence(installed)
    assert "enforcement=block" in installed.stdout + installed.stderr, _evidence(installed)

    audit = runner.run(_with_policy(("audit", "--ci"), policy), cwd=project, env=env)

    assert audit.returncode == 0, _evidence(audit)


def _runner(
    tmp_path: Path,
    apm_binary_path: Path,
    target: str,
    deps: tuple[str, ...],
    plain_targets: str | None = None,
):
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "repro"
    policy = _policy_file(isolated.work_root)
    _world(project, target, deps=deps, plain_targets=plain_targets)

    def apm(*args: str) -> CommandResult:
        result = runner.run(_with_policy(args, policy), cwd=project, env=env)
        for stream in (result.stdout, result.stderr):
            assert stream.isascii(), _evidence(result)
        return result

    return project, apm


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_plain_dependencies_install_and_frozen_install_as_before(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Control: without an Agent Plugin, install then ``install --frozen`` exit 0, frozen
    writes nothing and no skip line prints (#7512 leaves this path as it was)."""
    project, apm = _runner(tmp_path, apm_binary_path, target, ("plain",))
    installed = apm("install")
    assert installed.returncode == 0, _evidence(installed)
    assert "enforcement=block" in installed.stdout + installed.stderr, _evidence(installed)
    assert _lines(installed, _SKIP) == [], _evidence(installed)
    skills = project / KNOWN_TARGETS[target].skills_rel_root
    assert (skills / "plain-skill" / "SKILL.md").is_file()
    before = LifecycleStateSnapshot.capture(project, targets=(target,))

    frozen = apm("install", "--frozen")

    assert frozen.returncode == 0, _evidence(frozen)
    assert _lines(frozen, _SKIP) == [], _evidence(frozen)
    assert LifecycleStateSnapshot.capture(project, targets=(target,)) == before
    audit = apm("audit", "--ci")
    assert audit.returncode == 0, _evidence(audit)


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_an_install_whose_only_dependency_is_a_skipped_plugin_still_fails(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """#2796 on the installed CLI: when the target-excluded Agent Plugin is the only
    dependency, nothing is deployed and the install fails, naming the skip once."""
    project, apm = _runner(tmp_path, apm_binary_path, target, ("kit",))
    before = LifecycleStateSnapshot.capture(project, targets=(target,))

    installed = apm("install")

    text = installed.stdout + installed.stderr
    assert installed.returncode == 1, _evidence(installed)
    assert "enforcement=block" in text, _evidence(installed)
    assert len(_lines(installed, _SKIP)) == 1, _evidence(installed)
    # The rule is named once, as this exact line (#7570), and its printed step
    # converges as printed.
    assert _lines(installed, _REFUSAL) == [f"[x] {_REFUSAL}"], _evidence(installed)
    assert "Installation failed" in text, _evidence(installed)
    assert LifecycleStateSnapshot.capture(project, targets=(target,)) == before
    assert not (project / "apm.lock.yaml").exists()
    step = _lines(installed, _SKIP)[0].split("use: apm ", 1)[1].split()
    ran = apm(*step)
    assert ran.returncode == 0, _evidence(ran)
    assert _lines(ran, _REFUSAL) == [], _evidence(ran)
    again = apm("install")
    assert again.returncode == 0, _evidence(again)
    assert _lines(again, _REFUSAL) == [], _evidence(again)


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_skipped_plugin_beside_a_dependency_its_own_targets_skip_still_fails(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """#2796 with a sibling: the other dependency's own ``targets:`` keeps it from every
    selected target, so nothing deploys and install fails as when the plugin is alone;
    ``install --frozen`` on a lockfile that matches, narrowed by ``--target`` to the
    same all-skipped batch, fails at the same rule with the skip named (#7512)."""
    other = "codex" if target == "claude" else "claude"
    project, apm = _runner(tmp_path, apm_binary_path, target, ("kit", "plain"), other)
    before = LifecycleStateSnapshot.capture(project, targets=(target,))

    installed = apm("install")

    text = installed.stdout + installed.stderr
    assert installed.returncode == 1, _evidence(installed)
    assert "enforcement=block" in text, _evidence(installed)
    assert len(_lines(installed, _SKIP)) == 1, _evidence(installed)
    assert len(_lines(installed, _REFUSAL)) == 1, _evidence(installed)
    assert "Installation failed" in text, _evidence(installed)
    assert LifecycleStateSnapshot.capture(project, targets=(target,)) == before
    # A lockfile that matches: both targets selected, so the restricted sibling deploys.
    manifest = project / "apm.yml"
    manifest.write_text(
        manifest.read_text(encoding="ascii").replace(
            f"targets:\n  - {target}\n", f"targets:\n  - {target}\n  - {other}\n"
        ),
        encoding="ascii",
    )
    (project / KNOWN_TARGETS[other].root_dir).mkdir(parents=True, exist_ok=True)
    seeded = apm("install")
    assert seeded.returncode == 0, _evidence(seeded)
    lock = (project / "apm.lock.yaml").read_bytes()

    frozen = apm("install", "--frozen", "--target", target)

    said = frozen.stdout + frozen.stderr
    assert frozen.returncode == 1, _evidence(frozen)
    assert len(_lines(frozen, _SKIP)) == 1, _evidence(frozen)
    assert len(_lines(frozen, _REFUSAL)) == 1, _evidence(frozen)
    assert "Installation failed" in said, _evidence(frozen)
    assert "apm.lock.yaml not found" not in said and "no lockfile" not in said.lower()
    assert (project / "apm.lock.yaml").read_bytes() == lock


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_content_free_aggregator_of_a_skipped_plugin_still_fails(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """#2796 through an aggregator: a local package with no content of its own whose only
    dependency is the target-excluded Agent Plugin deploys nothing, so install fails and
    writes nothing (#7512)."""
    project, apm = _runner(tmp_path, apm_binary_path, target, ())
    aggregator = project / "vendor" / "agg"
    _write(
        aggregator / "apm.yml",
        "name: agg\nversion: 1.0.0\ndependencies:\n  apm:\n    - ../ap-kit\n",
    )
    (project / "apm.yml").write_text(
        f"name: repro\nversion: 0.1.0\ntargets:\n  - {target}\n"
        "dependencies:\n  apm:\n    - ./vendor/agg\n",
        encoding="ascii",
    )
    before = LifecycleStateSnapshot.capture(project, targets=(target,))

    installed = apm("install")

    text = installed.stdout + installed.stderr
    assert installed.returncode == 1, _evidence(installed)
    assert "enforcement=block" in text, _evidence(installed)
    assert len(_lines(installed, _SKIP)) == 1, _evidence(installed)
    assert "Installation failed" in text, _evidence(installed)
    assert LifecycleStateSnapshot.capture(project, targets=(target,)) == before
    assert not (project / "apm.lock.yaml").exists()
    assert not (project / "apm_modules").exists()


def _home_tree(home: Path) -> dict[str, bytes]:
    return {
        path.relative_to(home).as_posix(): path.read_bytes()
        for path in sorted(home.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def test_a_skipped_plugin_beside_a_parked_codex_plugin_still_fails_at_user_scope(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """-g: the Agent Plugin no selected target hosts, beside a Codex native plugin the
    executables gate parks, deploys nothing; install fails and ``install --frozen``
    agrees, with nothing written (#7512). Policy comes from ``apm config set``, since
    ``--policy`` and APM_POLICY_SOURCE do not govern -g."""
    from tests.integration.test_codex_native_plugin_lifecycle import _source as codex_source

    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    home = isolated.config_root.parent
    (home / ".codex").mkdir(exist_ok=True)
    seed = isolated.work_root / "seed"
    _world(seed, "codex", deps=())
    native = seed / "vendor" / "cx"
    codex_source(native, "parked")
    kit = seed / "vendor" / "ap-kit"
    (isolated.config_root / "apm.yml").write_text(
        "name: user\nversion: 0.1.0\ntargets: [codex]\n"
        f"dependencies:\n  apm:\n    - {kit}\n    - {native}\n"
        # The gate is on: only an unrelated package is approved, so the plugin parks.
        "executables:\n  allow:\n    other/approved:\n      hooks: true\n",
        encoding="ascii",
    )
    policy = _policy_file(isolated.work_root)
    configured = runner.run(("config", "set", "policy-source", str(policy)), cwd=home, env=env)
    assert configured.returncode == 0, _evidence(configured)
    before = _home_tree(home)

    installed = runner.run(("install", "-g"), cwd=home, env=env)

    text = installed.stdout + installed.stderr
    assert installed.returncode == 1, _evidence(installed)
    assert "enforcement=block" in text, _evidence(installed)
    assert len(_lines(installed, _SKIP)) == 1, _evidence(installed)
    assert "Installation failed" in text, _evidence(installed)
    assert text.isascii(), _evidence(installed)
    assert _home_tree(home) == before
    frozen = runner.run(("install", "-g", "--frozen"), cwd=home, env=env)
    assert frozen.returncode == 1, _evidence(frozen)
    assert _home_tree(home) == before


# A package that deploys no file, only a stdio MCP server for the selected target (#7559).
_MCP_ONLY = (
    "name: mcp-only\nversion: 1.0.0\ndependencies:\n  mcp:\n"
    "    - name: local-srv\n      registry: false\n      transport: stdio\n      command: echo\n"
)
_MCP_CONFIG = {"claude": ".mcp.json", "codex": ".codex/config.toml"}


def _mcp_world(
    project: Path,
    target: str,
    *,
    with_plugin: bool,
    server_targets: str | None = None,
    transitive: bool = False,
) -> None:
    """The project declares the MCP-only package, or (``transitive``) a package
    ``mid`` that declares it, so its server is a dependency's dependency's."""
    _world(project, target, deps=())
    server = _MCP_ONLY + (f"      targets: [{server_targets}]\n" if server_targets else "")
    _write(project / "vendor" / "mcp-only" / "apm.yml", server)
    _write(
        project / "vendor" / "mid" / "apm.yml",
        "name: mid\nversion: 1.0.0\ndependencies:\n  apm:\n    - ../mcp-only\n",
    )
    leaf = "    - ./vendor/mid\n" if transitive else "    - ./vendor/mcp-only\n"
    deps = ("    - ./vendor/ap-kit\n" if with_plugin else "") + leaf
    (project / "apm.yml").write_text(
        f"name: repro\nversion: 0.1.0\ntargets:\n  - {target}\ndependencies:\n  apm:\n{deps}",
        encoding="ascii",
    )


@pytest.mark.parametrize(
    ("with_plugin", "flags"),
    [(True, ("--trust-transitive-mcp",)), (False, ("--trust-transitive-mcp",)), (True, ())],
    ids=["beside-skipped-plugin", "control", "direct-server-needs-no-trust"],
)
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_an_mcp_only_dependency_is_configured_beside_a_skipped_plugin(
    tmp_path: Path, apm_binary_path: Path, target: str, with_plugin: bool, flags: tuple[str, ...]
) -> None:
    """The target-excluded Agent Plugin is skipped with its notice and the rest of the
    install commits: the MCP-only sibling's server is configured for the target, and
    ``install --frozen`` then a second install change no byte (#7559). The control
    without the plugin is the same install with no skip line. A direct dependency's
    self-defined server needs no --trust-transitive-mcp, on main as here."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "repro"
    policy = _policy_file(isolated.work_root)
    _mcp_world(project, target, with_plugin=with_plugin)

    def apm(*args: str) -> CommandResult:
        result = runner.run(_with_policy(args, policy), cwd=project, env=env)
        assert result.stdout.isascii() and result.stderr.isascii(), _evidence(result)
        return result

    installed = apm("install", *flags)

    text = installed.stdout + installed.stderr
    assert installed.returncode == 0, _evidence(installed)
    assert "enforcement=block" in text, _evidence(installed)
    assert len(_lines(installed, _SKIP)) == (1 if with_plugin else 0), _evidence(installed)
    config = project / _MCP_CONFIG[target]
    assert "local-srv" in config.read_text(encoding="utf-8"), _evidence(installed)
    converged = ArtifactSnapshot.capture(project)
    for args in (("install", "--frozen", *flags), ("install", *flags)):
        again = apm(*args)
        assert again.returncode == 0, _evidence(again)
        assert ArtifactSnapshot.capture(project) == converged, _evidence(again)


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_an_mcp_only_dependency_is_configured_beside_a_skipped_plugin_at_user_scope(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """-g with absolute dependency paths: the skipped plugin's notice prints, the MCP-only
    sibling's server is configured in the user config, and frozen then a second install
    change no byte in HOME (#7559). Policy comes from ``apm config set``."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    home = isolated.config_root.parent
    (home / f".{target}").mkdir(exist_ok=True)
    seed = isolated.work_root / "seed"
    _mcp_world(seed, target, with_plugin=True)
    (isolated.config_root / "apm.yml").write_text(
        f"name: user\nversion: 0.1.0\ntargets: [{target}]\ndependencies:\n  apm:\n"
        f"    - {seed / 'vendor' / 'ap-kit'}\n    - {seed / 'vendor' / 'mcp-only'}\n",
        encoding="ascii",
    )
    policy = _policy_file(isolated.work_root)
    configured = runner.run(("config", "set", "policy-source", str(policy)), cwd=home, env=env)
    assert configured.returncode == 0, _evidence(configured)

    installed = runner.run(("install", "-g", "--trust-transitive-mcp"), cwd=home, env=env)

    text = installed.stdout + installed.stderr
    assert installed.returncode == 0, _evidence(installed)
    assert "enforcement=block" in text, _evidence(installed)
    assert len(_lines(installed, _SKIP)) == 1, _evidence(installed)
    assert text.isascii(), _evidence(installed)
    user_configs = {"claude": home / ".claude.json", "codex": home / ".codex" / "config.toml"}
    for name, path in user_configs.items():
        written = path.read_text(encoding="utf-8") if path.is_file() else ""
        assert ("local-srv" in written) is (name == target), _evidence(installed)
    converged = _home_tree(home)
    for args in (
        ("install", "-g", "--frozen", "--trust-transitive-mcp"),
        ("install", "-g", "--trust-transitive-mcp"),
    ):
        again = runner.run(args, cwd=home, env=env)
        assert again.returncode == 0, _evidence(again)
        assert _home_tree(home) == converged, _evidence(again)


_NO_MCP_TARGET = "no effective target can accept their configuration"
# Under a blocking org policy an untrusted transitive server is refused at the policy
# preflight, before any write (mcp.trust_transitive defaults to false).
_TRANSITIVE_REFUSED = "mcp.trust_transitive is false"


@pytest.mark.parametrize(
    ("target", "trust", "server_targets", "failure", "only"),
    [
        ("claude", True, "copilot", "Installation failed", ()),
        ("codex", True, "copilot", "Installation failed", ()),
        ("claude", False, None, _TRANSITIVE_REFUSED, ()),
        ("codex", False, None, _TRANSITIVE_REFUSED, ()),
        ("agent-skills", True, None, _NO_MCP_TARGET, ()),
        ("claude", True, None, "Installation failed", ("--only=apm",)),
        ("codex", True, None, "Installation failed", ("--only=apm",)),
    ],
    ids=[
        "claude-server-targets-elsewhere",
        "codex-server-targets-elsewhere",
        "claude-untrusted-transitive",
        "codex-untrusted-transitive",
        "no-mcp-adapter",
        "claude-only-apm",
        "codex-only-apm",
    ],
)
def test_a_skipped_plugin_beside_an_unconfigured_mcp_server_still_fails(
    tmp_path: Path,
    apm_binary_path: Path,
    target: str,
    trust: bool,
    server_targets: str | None,
    failure: str,
    only: tuple[str, ...],
) -> None:
    """#2796 counts a server the services stage configured, not one a package
    declares (#7559): a server whose own ``targets:`` leave out the selected target,
    a transitive server without --trust-transitive-mcp (the blocking policy refuses it), no
    MCP-capable selected target, or ``--only=apm`` (no MCP reconciliation) puts nothing on
    a selected target, so the install
    beside the skipped plugin fails and writes nothing, as on main."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "repro"
    policy = _policy_file(isolated.work_root)
    # Untrusted, the server is a dependency's dependency's: a direct one needs no trust.
    _mcp_world(
        project, target, with_plugin=True, server_targets=server_targets, transitive=not trust
    )
    before = ArtifactSnapshot.capture(project)
    args = ("install", "--trust-transitive-mcp", *only) if trust else ("install", *only)

    installed = runner.run(_with_policy(args, policy), cwd=project, env=env)

    text = installed.stdout + installed.stderr
    assert installed.returncode == 1, _evidence(installed)
    assert text.isascii(), _evidence(installed)
    assert "enforcement=block" in text, _evidence(installed)
    # The policy preflight refuses an untrusted transitive server before any package
    # is integrated, so no skip line is reached.
    skips = 0 if failure == _TRANSITIVE_REFUSED else 1
    assert len(_lines(installed, _SKIP)) == skips, _evidence(installed)
    assert failure in text, _evidence(installed)
    assert ArtifactSnapshot.capture(project) == before, _evidence(installed)
    assert not (project / "apm.lock.yaml").exists(), _evidence(installed)
    assert not (project / "apm_modules").exists(), _evidence(installed)


def _configured_mcp_world(tmp_path: Path, apm_binary_path: Path, target: str):
    """The plugin beside a direct MCP-only sibling, installed once: its server is
    configured and the lockfile records it for the target."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "repro"
    policy = _policy_file(isolated.work_root)
    _mcp_world(project, target, with_plugin=True)
    installed = runner.run(_with_policy(("install",), policy), cwd=project, env=env)
    return runner, env, project, policy, installed


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_rerun_that_settles_no_server_does_not_count_a_prior_run_row(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """After an install configured the MCP-only sibling's server beside the skipped
    plugin, ``install --only=apm`` reconciles no MCP server, so the row a prior run
    recorded cannot count (#7570): it still refuses, as on main, and changes no byte."""
    runner, env, project, policy, installed = _configured_mcp_world(
        tmp_path, apm_binary_path, target
    )
    assert installed.returncode == 0, _evidence(installed)
    assert "local-srv" in (project / _MCP_CONFIG[target]).read_text(encoding="utf-8")
    before = ArtifactSnapshot.capture(project)

    rerun = runner.run(_with_policy(("install", "--only=apm"), policy), cwd=project, env=env)

    text = rerun.stdout + rerun.stderr
    assert rerun.returncode == 1, _evidence(rerun)
    assert text.isascii(), _evidence(rerun)
    assert len(_lines(rerun, _SKIP)) == 1, _evidence(rerun)
    assert ArtifactSnapshot.capture(project) == before, _evidence(rerun)


@pytest.mark.parametrize(
    ("narrowed", "rc"),
    [("--target codex", 1), ("--target claude", 0), ("--exclude claude", 1)],
    ids=["unselected-row", "selected-row", "excluded-row"],
)
def test_a_narrowed_target_counts_only_the_rows_its_own_runtimes_hold(
    tmp_path: Path, apm_binary_path: Path, narrowed: str, rc: int
) -> None:
    """The project targets claude and codex; the MCP-only sibling's server is for
    claude only, so the first install records it under claude. A rerun narrowed to
    ``--target codex`` reconciles codex alone: the claude row is an earlier run's and
    cannot satisfy #2796 beside the skipped plugin, so it refuses with no changed byte,
    as on v1.0.0 (#7635). ``--exclude claude`` skips the claude writer the same way
    (#7570 review). Control: ``--target claude`` keeps its own row and exits 0."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "repro"
    policy = _policy_file(isolated.work_root)
    _mcp_world(project, "claude", with_plugin=True, server_targets="claude")
    manifest = project / "apm.yml"
    manifest.write_text(
        manifest.read_text(encoding="ascii").replace(
            "targets:\n  - claude\n", "targets:\n  - claude\n  - codex\n"
        ),
        encoding="ascii",
    )
    installed = runner.run(_with_policy(("install",), policy), cwd=project, env=env)
    assert installed.returncode == 0, _evidence(installed)
    assert "local-srv" in (project / _MCP_CONFIG["claude"]).read_text(encoding="utf-8")
    before = ArtifactSnapshot.capture(project)

    rerun = runner.run(_with_policy(("install", *narrowed.split()), policy), cwd=project, env=env)

    text = rerun.stdout + rerun.stderr
    assert rerun.returncode == rc, _evidence(rerun)
    assert text.isascii(), _evidence(rerun)
    assert len(_lines(rerun, _SKIP)) == 1, _evidence(rerun)
    assert len(_lines(rerun, _REFUSAL)) == rc, _evidence(rerun)
    if rc:
        assert ArtifactSnapshot.capture(project) == before, _evidence(rerun)
    else:
        assert "local-srv" in (project / _MCP_CONFIG["claude"]).read_text(encoding="utf-8")


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_an_auto_detected_install_counts_the_server_on_its_detected_target(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Auto-detection names the runtime the services stage reconciles (``Targets:
    <target> (source: auto-detect from .<target>/)``), so the MCP-only sibling's
    server configured there counts beside the skipped plugin: #7559 holds in an
    auto-detect project too, and the converged rerun changes no byte (#7635)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "repro"
    policy = _policy_file(isolated.work_root)
    _mcp_world(project, target, with_plugin=True)
    installed = runner.run(_with_policy(("install",), policy), cwd=project, env=env)
    assert installed.returncode == 0, _evidence(installed)
    manifest = project / "apm.yml"
    manifest.write_text(
        manifest.read_text(encoding="ascii").replace(f"targets:\n  - {target}\n", ""),
        encoding="ascii",
    )
    (project / f".{target}").mkdir(exist_ok=True)
    before = ArtifactSnapshot.capture(project)

    rerun = runner.run(_with_policy(("install",), policy), cwd=project, env=env)

    assert rerun.returncode == 0, _evidence(rerun)
    assert rerun.stdout.isascii() and rerun.stderr.isascii(), _evidence(rerun)
    assert f"(source: auto-detect from .{target}/)" in rerun.stdout, _evidence(rerun)
    assert len(_lines(rerun, _SKIP)) == 1, _evidence(rerun)
    assert _lines(rerun, _REFUSAL) == [], _evidence(rerun)
    assert "local-srv" in (project / _MCP_CONFIG[target]).read_text(encoding="utf-8")
    assert ArtifactSnapshot.capture(project) == before, _evidence(rerun)


_POST_INSTALL = (
    "lifecycle:\n  post-install:\n    - type: command\n      run: echo x> post-install-ran\n"
)


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_frozen_run_the_services_verdict_refuses_runs_no_post_install_script(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """``install --frozen`` settles the #2796 verdict after its services stage, so a
    trusted post-install script runs only once that verdict holds (#7570). Control: a
    frozen run that keeps the MCP-only sibling's server writes the sentinel. Under
    ``--only=apm`` the pipeline passes, the stage reconciles no server and the verdict
    refuses: rc 1, the rule named once, no sentinel and no changed byte."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "repro"
    policy = _policy_file(isolated.work_root)
    _mcp_world(project, target, with_plugin=True)
    manifest = project / "apm.yml"
    manifest.write_text(manifest.read_text(encoding="ascii") + _POST_INSTALL, encoding="ascii")
    trusted = runner.run(("lifecycle", "trust"), cwd=project, env=env)
    assert trusted.returncode == 0, _evidence(trusted)
    sentinel = project / "post-install-ran"
    installed = runner.run(_with_policy(("install",), policy), cwd=project, env=env)
    assert installed.returncode == 0, _evidence(installed)
    sentinel.unlink()

    kept = runner.run(_with_policy(("install", "--frozen"), policy), cwd=project, env=env)

    assert kept.returncode == 0, _evidence(kept)
    assert sentinel.is_file(), _evidence(kept)
    sentinel.unlink()
    before = ArtifactSnapshot.capture(project)

    refused = runner.run(
        _with_policy(("install", "--frozen", "--only=apm"), policy), cwd=project, env=env
    )

    assert refused.returncode == 1, _evidence(refused)
    assert refused.stdout.isascii() and refused.stderr.isascii(), _evidence(refused)
    assert _lines(refused, _REFUSAL) == [f"[x] {_REFUSAL}"], _evidence(refused)
    assert not sentinel.exists(), _evidence(refused)
    assert ArtifactSnapshot.capture(project) == before, _evidence(refused)


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_per_server_pin_admits_the_mcp_only_sibling_of_a_skipped_plugin(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """The executables gate is on and only a pin on the sibling's one server admits
    it, with no package-wide mcp grant: the services stage configures it, so the
    install beside the skipped plugin commits (#7570)."""
    from apm_cli.models.dependency.reference import DependencyReference
    from apm_cli.security.trust import package_pins, record_pins

    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "repro"
    policy = _policy_file(isolated.work_root)
    _mcp_world(project, target, with_plugin=True)
    allow: dict = {}
    identity = str(DependencyReference.parse("./vendor/mcp-only"))
    record_pins(
        allow, identity, ["mcp"], package_pins(project / "vendor" / "mcp-only", transitive=False)
    )
    assert isinstance(allow[identity]["mcp"], dict)
    manifest = project / "apm.yml"
    manifest.write_text(
        manifest.read_text(encoding="ascii")
        + "executables: "
        + json.dumps({"allow": allow}, sort_keys=True)
        + "\n",
        encoding="ascii",
    )

    installed = runner.run(_with_policy(("install",), policy), cwd=project, env=env)

    assert installed.returncode == 0, _evidence(installed)
    assert len(_lines(installed, _SKIP)) == 1, _evidence(installed)
    assert "local-srv" in (project / _MCP_CONFIG[target]).read_text(encoding="utf-8")


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_skipped_plugin_s_own_mcp_server_does_not_rescue_the_install(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """The target-excluded Agent Plugin declares its own MCP server and is the only
    dependency: its server reaches no selected target, so it cannot satisfy #2796 and
    the install fails and writes nothing, as on main (#7559)."""
    project, apm = _runner(tmp_path, apm_binary_path, target, ("kit",))
    _write(
        project / "vendor" / "ap-kit" / "mcp.json",
        json.dumps(
            {
                "$schema": MCP_SCHEMA_ID,
                "mcpServers": {"plug-srv": {"type": "stdio", "command": "echo"}},
            },
            sort_keys=True,
        ),
    )
    before = ArtifactSnapshot.capture(project)

    installed = apm("install", "--trust-transitive-mcp")

    text = installed.stdout + installed.stderr
    assert installed.returncode == 1, _evidence(installed)
    assert "enforcement=block" in text, _evidence(installed)
    assert len(_lines(installed, _SKIP)) == 1, _evidence(installed)
    assert "Installation failed" in text, _evidence(installed)
    assert ArtifactSnapshot.capture(project) == before, _evidence(installed)
    assert not (project / "apm.lock.yaml").exists(), _evidence(installed)


# A dependency whose only deployment is an inline hook merged into the target's
# shared hook config: no deployed file of its own (#7570, Copilot review on #7527).
_HOOK_ONLY = {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "echo guard"}]}]}}


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_hook_only_dependency_counts_beside_a_skipped_plugin(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Install, ``install --frozen`` and ``audit --ci`` agree, all rc 0: the hook-only
    sibling's merged hook entries are on a selected target, so the skipped plugin does
    not fail the run. Red on main e59e5e08: install rc 0 (it integrated the hook) while
    --frozen exits 1 with "Installation failed" and audit --ci exits 0."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "repro"
    policy = _policy_file(isolated.work_root)
    _world(project, target, deps=())
    _write(project / "vendor" / "hookonly" / "apm.yml", "name: hookonly\nversion: 1.0.0\n")
    _write(
        project / "vendor" / "hookonly" / ".apm" / "hooks" / "guard.json",
        json.dumps(_HOOK_ONLY, indent=2) + "\n",
    )
    (project / "apm.yml").write_text(
        f"name: repro\nversion: 0.1.0\ntargets:\n  - {target}\ndependencies:\n  apm:\n"
        "    - ./vendor/ap-kit\n    - ./vendor/hookonly\n",
        encoding="ascii",
    )

    def apm(*args: str) -> CommandResult:
        result = runner.run(_with_policy(args, policy), cwd=project, env=env)
        assert result.stdout.isascii() and result.stderr.isascii(), _evidence(result)
        return result

    installed = apm("install")

    text = installed.stdout + installed.stderr
    assert installed.returncode == 0, _evidence(installed)
    assert "enforcement=block" in text, _evidence(installed)
    assert len(_lines(installed, _SKIP)) == 1, _evidence(installed)
    assert _lines(installed, _REFUSAL) == [], _evidence(installed)
    wired = [
        path.relative_to(project).as_posix()
        for path in project.rglob("*.json")
        if not {"vendor", "apm_modules"} & set(path.relative_to(project).parts)
        and "echo guard" in path.read_text(encoding="utf-8")
    ]
    assert wired, _evidence(installed)
    converged = ArtifactSnapshot.capture(project)
    frozen = apm("install", "--frozen")
    assert frozen.returncode == 0, _evidence(frozen)
    assert ArtifactSnapshot.capture(project) == converged, _evidence(frozen)
    audit = apm("audit", "--ci")
    assert audit.returncode == 0, _evidence(audit)
    again = apm("install")
    assert again.returncode == 0, _evidence(again)
    assert ArtifactSnapshot.capture(project) == converged, _evidence(again)


def _lsp_entry(name: str) -> str:
    return (
        f"    - name: {name}\n      command: inert-language-server\n"
        f"      extensionToLanguage:\n        .{name}: {name}\n"
    )


_CLAUDE_LSP = ".claude/skills/apm-lsp/.claude-plugin/plugin.json"


@pytest.mark.parametrize("case", ["lsp-only-dependency", "root-lsp-control"])
def test_an_lsp_server_settles_the_verdict_like_an_mcp_server(
    tmp_path: Path, apm_binary_path: Path, case: str
) -> None:
    """#7570 review: an LSP-only dependency whose server the services stage configures
    on Claude rescues the install beside the skipped Agent Plugin, and the server is in
    Claude's native LSP config. Control: a server declared at the root never rescues it;
    beside an unconfigured dependency MCP server the install refuses, writing nothing."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "repro"
    policy = _policy_file(isolated.work_root)
    _world(project, "claude", deps=())
    rescue = case == "lsp-only-dependency"
    if rescue:
        lsp_only = "name: lsp-only\nversion: 1.0.0\ndependencies:\n  lsp:\n" + _lsp_entry("dep-lsp")
        _write(project / "vendor" / "lsp-only" / "apm.yml", lsp_only)
        deps, root = "    - ./vendor/ap-kit\n    - ./vendor/lsp-only\n", ""
    else:
        _write(
            project / "vendor" / "mcp-only" / "apm.yml", _MCP_ONLY + "      targets: [copilot]\n"
        )
        deps, root = (
            "    - ./vendor/ap-kit\n    - ./vendor/mcp-only\n",
            "  lsp:\n" + _lsp_entry("root-lsp"),
        )
    (project / "apm.yml").write_text(
        f"name: repro\nversion: 0.1.0\ntargets:\n  - claude\ndependencies:\n  apm:\n{deps}{root}",
        encoding="ascii",
    )
    before = ArtifactSnapshot.capture(project)

    installed = runner.run(_with_policy(("install",), policy), cwd=project, env=env)

    text = installed.stdout + installed.stderr
    assert text.isascii(), _evidence(installed)
    assert len(_lines(installed, _SKIP)) == 1, _evidence(installed)
    if rescue:
        assert installed.returncode == 0, _evidence(installed)
        assert "dep-lsp" in (project / _CLAUDE_LSP).read_text(encoding="utf-8")
    else:
        assert installed.returncode == 1, _evidence(installed)
        assert "Installation failed" in text, _evidence(installed)
        assert ArtifactSnapshot.capture(project) == before, _evidence(installed)


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_refused_rerun_with_an_unchanged_lockfile_restores_every_write(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """#7570 review: a rerun under ``--only=apm`` reconciles no server, so the verdict
    refuses beside the skipped plugin. Its lockfile is unchanged (nothing staged), yet
    the refusal still rolls back what the run wrote: the ``.gitignore`` it recreated
    is gone again and no byte changed."""
    runner, env, project, policy, installed = _configured_mcp_world(
        tmp_path, apm_binary_path, target
    )
    assert installed.returncode == 0, _evidence(installed)
    (project / ".gitignore").unlink()
    before = ArtifactSnapshot.capture(project)

    rerun = runner.run(_with_policy(("install", "--only=apm"), policy), cwd=project, env=env)

    assert rerun.returncode == 1, _evidence(rerun)
    assert (rerun.stdout + rerun.stderr).isascii(), _evidence(rerun)
    assert not (project / ".gitignore").exists(), _evidence(rerun)
    assert ArtifactSnapshot.capture(project) == before, _evidence(rerun)


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_refused_rerun_writes_no_personal_state(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """#7570 review: personal-state actions wait for the services verdict. A rerun the
    verdict refuses, with an unchanged lockfile, writes no per-clone personal state
    (the harnesses a committed run served) and no file."""
    runner, env, project, policy, installed = _configured_mcp_world(
        tmp_path, apm_binary_path, target
    )
    assert installed.returncode == 0, _evidence(installed)
    # A developer's clone: a CI install changes nothing personal, so the control fails.
    env = {name: value for name, value in env.items() if name not in CI_ENV_VARS}
    git = ("git", "-c", "user.name=t", "-c", "user.email=t@example.com")
    subprocess.run((*git, "init", "-q"), cwd=project, env=env, check=True)
    added = runner.run(("targets", "add", "cursor", "--local"), cwd=project, env=env)
    assert added.returncode == 0, _evidence(added)
    before = ArtifactSnapshot.capture(project)

    rerun = runner.run(_with_policy(("install", "--only=apm"), policy), cwd=project, env=env)

    assert rerun.returncode == 1, _evidence(rerun)
    changed = before.diff(ArtifactSnapshot.capture(project))
    assert (changed.added, changed.removed, changed.changed) == (set(), set(), set()), (
        changed,
        _evidence(rerun),
    )
    # Control: the verdict holds on a full install, which then records the served harness.
    settled = runner.run(_with_policy(("install",), policy), cwd=project, env=env)
    assert settled.returncode == 0, _evidence(settled)
    state = json.loads((project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    assert "cursor" in state.get("served", []), state


def test_a_personal_runtime_counts_the_team_runtime_the_server_lands_on(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7570 review: ``--target cursor --runtime cursor`` in a Claude-team clone names a
    personal harness, so the team's LSP services land on claude, not cursor. The verdict
    counts the runtime the writers used: the LSP-only sibling's server on claude keeps
    the install beside the skipped Agent Plugin."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "repro"
    policy = _policy_file(isolated.work_root)
    _world(project, "claude", deps=())
    lsp_only = "name: lsp-only\nversion: 1.0.0\ndependencies:\n  lsp:\n" + _lsp_entry("dep-lsp")
    _write(project / "vendor" / "lsp-only" / "apm.yml", lsp_only)
    deps = "    - ./vendor/ap-kit\n    - ./vendor/lsp-only\n"
    (project / "apm.yml").write_text(
        f"name: repro\nversion: 0.1.0\ntargets:\n  - claude\ndependencies:\n  apm:\n{deps}",
        encoding="ascii",
    )
    git = ("git", "-c", "user.name=t", "-c", "user.email=t@example.com")
    for args in (("init", "-q"), ("add", "-A"), ("commit", "-qm", "team claude")):
        subprocess.run((*git, *args), cwd=project, env=env, check=True)

    args = ("install", "--target", "cursor", "--runtime", "cursor")
    installed = runner.run(_with_policy(args, policy), cwd=project, env=env)

    assert "team services follow the team targets (claude)" in installed.stdout, _evidence(
        installed
    )
    assert installed.returncode == 0, _evidence(installed)
    assert "dep-lsp" in (project / _CLAUDE_LSP).read_text(encoding="utf-8"), _evidence(installed)


@pytest.mark.parametrize(
    "flags",
    [("--target", "codex"), ("--target", "codex", "--runtime", "claude")],
    ids=["target-codex", "target-codex-runtime-claude"],
)
def test_a_personal_only_rerun_never_counts_the_team_s_mcp_row(
    tmp_path: Path, apm_binary_path: Path, flags: tuple[str, ...]
) -> None:
    """#7570 review: a personal ``--target codex`` rerun in a Claude-team clone writes
    no MCP server (MCP follows its exact list) while LSP keeps the team's claude. The
    earlier run's Claude MCP row is MCP's, not LSP's: it never counts, so the rerun
    that deploys nothing beside the skipped plugin is refused and changes nothing."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "repro"
    policy = _policy_file(isolated.work_root)
    _mcp_world(project, "claude", with_plugin=True)
    git = ("git", "-c", "user.name=t", "-c", "user.email=t@example.com")
    for args in (("init", "-q"), ("add", "-A"), ("commit", "-qm", "team claude")):
        subprocess.run((*git, *args), cwd=project, env=env, check=True)
    installed = runner.run(_with_policy(("install",), policy), cwd=project, env=env)
    assert installed.returncode == 0, _evidence(installed)
    assert "local-srv" in (project / _MCP_CONFIG["claude"]).read_text("utf-8")
    before = ArtifactSnapshot.capture(project)

    rerun = runner.run(_with_policy(("install", *flags), policy), cwd=project, env=env)

    assert rerun.returncode == 1, _evidence(rerun)
    assert "No selected target received a package" in rerun.stderr, _evidence(rerun)
    changed = before.diff(ArtifactSnapshot.capture(project))
    assert (changed.added, changed.removed, changed.changed) == (set(), set(), set()), (
        changed,
        _evidence(rerun),
    )


def test_a_blocked_lsp_edit_keeps_the_servers_the_run_wrote(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7570 review: only the #2796 refusal rolls a run back after its services stage.
    With no Agent Plugin skipped, an edited APM-managed LSP entry that blocks its own
    update fails the install as on main, and the MCP server another dependency added
    in the same run stays configured."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "repro"
    policy = _policy_file(isolated.work_root)
    _world(project, "claude", deps=())
    lsp_yml = project / "vendor" / "lsp-only" / "apm.yml"
    _write(
        lsp_yml, "name: lsp-only\nversion: 1.0.0\ndependencies:\n  lsp:\n" + _lsp_entry("dep-lsp")
    )
    _write(project / "vendor" / "mcp-only" / "apm.yml", _MCP_ONLY)
    manifest = "name: repro\nversion: 0.1.0\ntargets:\n  - claude\ndependencies:\n  apm:\n"
    (project / "apm.yml").write_text(manifest + "    - ./vendor/lsp-only\n", encoding="ascii")
    first = runner.run(_with_policy(("install",), policy), cwd=project, env=env)
    assert first.returncode == 0, _evidence(first)
    config = project / _CLAUDE_LSP
    config.write_text(
        config.read_text("utf-8").replace("inert-language-server", "my-edit"), "utf-8"
    )
    lsp_yml.write_text(lsp_yml.read_text("utf-8").replace("inert-language-server", "v2-server"))
    (project / "apm.yml").write_text(
        manifest + "    - ./vendor/lsp-only\n    - ./vendor/mcp-only\n", encoding="ascii"
    )

    rerun = runner.run(_with_policy(("install",), policy), cwd=project, env=env)

    assert rerun.returncode == 1, _evidence(rerun)
    assert "dep-lsp" in rerun.stdout + rerun.stderr, _evidence(rerun)
    assert "my-edit" in config.read_text("utf-8"), _evidence(rerun)
    assert "local-srv" in (project / _MCP_CONFIG["claude"]).read_text("utf-8"), _evidence(rerun)


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
@pytest.mark.skipif(
    driver.selected_driver() == "binary",
    reason="engine-only: the interrupt seam (tests/integration/_deploy_kill) is a "
    "sitecustomize hook the packaged binary does not load",
)
def test_an_interrupted_services_stage_restores_what_the_run_wrote(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7570 review: Ctrl+C in the services stage of a rerun whose verdict waits on it
    (lockfile unchanged, the deploy journal held) keeps that journal, so the rollback
    removes the ``.gitignore`` the run recreated."""
    _runner, env, project, policy, installed = _configured_mcp_world(
        tmp_path, apm_binary_path, "claude"
    )
    assert installed.returncode == 0, _evidence(installed)
    (project / ".gitignore").unlink()
    hook = Path(__file__).with_name("_deploy_kill")
    faulted_env = {
        **env,
        "APM_TEST_INTERRUPT_PHASE": "apm_cli.install.phases.services:_reconcile:before",
        "PYTHONPATH": os.pathsep.join(p for p in (str(hook), env.get("PYTHONPATH", "")) if p),
    }

    interrupted = subprocess.run(
        (*driver.driver_command(), *_with_policy(("install",), policy)),
        cwd=project,
        env=driver.driver_env(faulted_env),
        capture_output=True,
        text=True,
        timeout=180,
    )

    assert interrupted.returncode != 0, interrupted.stdout + interrupted.stderr
    assert not (project / ".gitignore").exists(), interrupted.stdout + interrupted.stderr


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_refused_rerun_that_retires_the_last_server_restores_its_write_receipt(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """#7570 review: a rerun whose MCP-only sibling now targets another harness retires
    the configured server and empties its write receipt, then the verdict refuses. The
    rollback restores the receipt with the config and the lockfile: no byte changes."""
    runner, env, project, policy, installed = _configured_mcp_world(
        tmp_path, apm_binary_path, target
    )
    assert installed.returncode == 0, _evidence(installed)
    server = project / "vendor" / "mcp-only" / "apm.yml"
    server.write_text(_MCP_ONLY + "      targets: [copilot]\n", encoding="ascii")
    home = Path(env["APM_HOME"]) if env.get("APM_HOME") else Path(env["HOME"]) / ".apm"
    receipts = home / "deployment-receipts"
    assert sorted(receipts.rglob("mcp/*.json")), sorted(map(str, home.rglob("*")))
    before = (ArtifactSnapshot.capture(project), ArtifactSnapshot.capture(receipts))

    rerun = runner.run(_with_policy(("install",), policy), cwd=project, env=env)

    assert rerun.returncode == 1, _evidence(rerun)
    for snapshot in before:
        changed = snapshot.diff(ArtifactSnapshot.capture(snapshot.root))
        assert (changed.added, changed.removed, changed.changed) == (set(), set(), set()), (
            snapshot.root,
            changed,
            _evidence(rerun),
        )


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_frozen_install_counts_the_server_a_legacy_lock_adopts(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """#7570 review: a lockfile written before MCP ownership was recorded (no
    ``mcp_target_servers``) has its configured server adopted in memory by the MCP
    writer; ``install --frozen`` counts that server beside the skipped plugin, so it
    passes without writing the lock."""
    runner, env, project, policy, installed = _configured_mcp_world(
        tmp_path, apm_binary_path, target
    )
    assert installed.returncode == 0, _evidence(installed)
    lock_path = project / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    assert lock.pop("mcp_target_servers"), lock
    dump_yaml(lock, lock_path)
    before = ArtifactSnapshot.capture(project)

    frozen = runner.run(_with_policy(("install", "--frozen"), policy), cwd=project, env=env)

    assert frozen.returncode == 0, _evidence(frozen)
    changed = before.diff(ArtifactSnapshot.capture(project))
    assert "apm.lock.yaml" not in changed.changed, (changed, _evidence(frozen))


_USER_MCP_CONFIG_REL = {
    "claude": ".claude.json",
    "codex": ".codex/config.toml",
    "cursor": ".cursor/mcp.json",
}


def _configure_user_policy(
    runner: ApmLifecycleRunner, isolated: IsolatedApmEnvironment, env: dict[str, str], home: Path
) -> None:
    policy = _policy_file(isolated.work_root)
    configured = runner.run(("config", "set", "policy-source", str(policy)), cwd=home, env=env)
    assert configured.returncode == 0, _evidence(configured)


@pytest.mark.parametrize("target", ["claude", "codex", "cursor"])
def test_an_mcp_only_dependency_is_configured_at_user_scope_without_declared_targets(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """-g with no ``targets:`` in ``~/.apm/apm.yml`` and no configured target: a skipped
    Agent Plugin beside an MCP-only sibling still configures the sibling's server on the
    detected harness, exits 0, and frozen then a repeat install change no byte in HOME
    (#7636)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    home = isolated.config_root.parent
    (home / f".{target}").mkdir(parents=True, exist_ok=True)
    if target == "codex":
        # codex is discovered via PATH or APM's managed runtime dir, not ~/.codex/.
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        stub = bin_dir / "codex"
        stub.write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
        stub.chmod(0o755)
        env["PATH"] = os.pathsep.join(p for p in (str(bin_dir), env.get("PATH", "")) if p)
    seed = isolated.work_root / "seed"
    _mcp_world(seed, target, with_plugin=True)
    (isolated.config_root / "apm.yml").write_text(
        "name: user\nversion: 0.1.0\ndependencies:\n  apm:\n"
        f"    - {seed / 'vendor' / 'ap-kit'}\n    - {seed / 'vendor' / 'mcp-only'}\n",
        encoding="ascii",
    )
    _configure_user_policy(runner, isolated, env, home)

    installed = runner.run(("install", "-g", "--trust-transitive-mcp"), cwd=home, env=env)

    text = installed.stdout + installed.stderr
    assert installed.returncode == 0, _evidence(installed)
    assert "enforcement=block" in text, _evidence(installed)
    assert len(_lines(installed, _SKIP)) == 1, _evidence(installed)
    assert _lines(installed, _REFUSAL) == [], _evidence(installed)
    assert text.isascii(), _evidence(installed)
    config = home / _USER_MCP_CONFIG_REL[target]
    assert "local-srv" in config.read_text(encoding="utf-8"), _evidence(installed)
    converged = _home_tree(home)
    for args in (
        ("install", "-g", "--frozen", "--trust-transitive-mcp"),
        ("install", "-g", "--trust-transitive-mcp"),
    ):
        again = runner.run(args, cwd=home, env=env)
        assert again.returncode == 0, _evidence(again)
        assert again.stdout.isascii() and again.stderr.isascii(), _evidence(again)
        assert _home_tree(home) == converged, _evidence(again)


def test_an_mcp_only_dependency_scoped_out_at_user_scope_without_targets_still_fails(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Negative control (#7636): at user scope with no ``targets:``, a detected claude
    harness whose MCP-only sibling scopes itself to ``targets: [cursor]`` receives no
    configured server, so the skipped Agent Plugin still refuses and writes nothing."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    home = isolated.config_root.parent
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    seed = isolated.work_root / "seed"
    _mcp_world(seed, "claude", with_plugin=True, server_targets="cursor")
    (isolated.config_root / "apm.yml").write_text(
        "name: user\nversion: 0.1.0\ndependencies:\n  apm:\n"
        f"    - {seed / 'vendor' / 'ap-kit'}\n    - {seed / 'vendor' / 'mcp-only'}\n",
        encoding="ascii",
    )
    _configure_user_policy(runner, isolated, env, home)
    before = _home_tree(home)

    installed = runner.run(("install", "-g", "--trust-transitive-mcp"), cwd=home, env=env)

    text = installed.stdout + installed.stderr
    assert installed.returncode == 1, _evidence(installed)
    assert "enforcement=block" in text, _evidence(installed)
    assert text.isascii(), _evidence(installed)
    assert len(_lines(installed, _SKIP)) == 1, _evidence(installed)
    assert _lines(installed, _REFUSAL) == [f"[x] {_REFUSAL}"], _evidence(installed)
    assert not (home / ".claude.json").exists(), _evidence(installed)
    assert _home_tree(home) == before


def test_a_markerless_empty_inferred_team_still_refuses_without_configured_servers(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """D4/D3 regression guard (#7636): a git repo with no ``targets:``, a committed empty
    lockfile, and only an untracked ``.claude/`` gives the empty inferred team zero MCP
    targets, so nothing is configured and the skipped Agent Plugin still refuses."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "repro"
    policy = _policy_file(isolated.work_root)
    _mcp_world(project, "claude", with_plugin=True)
    manifest = project / "apm.yml"
    manifest.write_text(
        manifest.read_text(encoding="ascii").replace("targets:\n  - claude\n", ""),
        encoding="ascii",
    )
    _write(project / "apm.lock.yaml", "lockfile_version: '1'\ndependencies: []\n")
    for cmd in (
        ("git", "init"),
        ("git", "config", "user.email", "test@example.com"),
        ("git", "config", "user.name", "Test User"),
        ("git", "add", "apm.yml", "apm.lock.yaml", "vendor"),
        ("git", "commit", "-m", "init"),
    ):
        res = subprocess.run(cmd, cwd=project, env=env, capture_output=True, text=True, check=False)
        assert res.returncode == 0, res.stdout + res.stderr

    installed = runner.run(_with_policy(("install",), policy), cwd=project, env=env)

    text = installed.stdout + installed.stderr
    assert installed.returncode == 1, _evidence(installed)
    assert "enforcement=block" in text, _evidence(installed)
    assert text.isascii(), _evidence(installed)
    assert _lines(installed, _REFUSAL) == [f"[x] {_REFUSAL}"], _evidence(installed)
    assert not (project / ".mcp.json").exists(), _evidence(installed)
