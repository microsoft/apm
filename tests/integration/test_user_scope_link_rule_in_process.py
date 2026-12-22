"""The user-scope link rule under a linked HOME, run in-process (#7408, #7410).

The #7410 cells in tests/lifecycle/scenarios/test_user_scope.py drive the CLI in a
child process, which the integration lane's coverage does not measure. These build
the same shapes (a package whose skill links outside its folder, installed at user
scope through a HOME reached by a symbolic link) with the CLI, then run ``--frozen``
and ``audit --ci``, which render and verify every link, in-process, so the owners
(``canonical_link_relpath``, ``real_path``, ``links_for_scope``) and the
earlier-spelling proof (``retired_renders.keeps_link_spelling``) are measured too.
The promises and the printed-step convergence live in the lifecycle module.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_launcher import apm_command, guarded_env, preloaded_env
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-INV-I3"),
]

# The link rule before #7410 (the lifecycle module's _EARLIER_LINK_ROOT preload).
_EARLIER_LINK_ROOT = (
    "import apm_cli.compilation.link_resolver as o\n"
    "o.canonical_link_relpath = lambda source, target, *_, **__: (\n"
    "    o.portable_link_relpath(source, target)\n"
    ")\n"
)

_LINKED = "p-linked"
_SKILL = f".agents/skills/{_LINKED}/SKILL.md"
_RELOCATIONS = ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "COPILOT_HOME", "APM_HOME", "CI")
_LINK = re.compile(r"\]\(([^)#?]+\.md)\)")


def _package(root: Path) -> Path:
    """A package whose skill links a document outside its skill folder and a context."""
    source = root / _LINKED
    skill = source / ".apm" / "skills" / _LINKED / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        f"---\nname: {_LINKED}\ndescription: Links out.\n---\n\n"
        "Read [the guide](../../../docs/guide.md) first.\n"
        "Keep [the notes](../../context/notes.context.md) in mind.\n"
        'See [the guide](../../../docs/guide.md "The guide") as titled.\n',
        encoding="ascii",
    )
    (source / "docs").mkdir()
    (source / "docs" / "guide.md").write_text("# Guide\n", encoding="ascii")
    (source / ".apm" / "context").mkdir()
    (source / ".apm" / "context" / "notes.context.md").write_text("# Notes\n", encoding="ascii")
    (source / "apm.yml").write_text(f"name: {_LINKED}\nversion: 1.0.0\n", encoding="ascii")
    (source / ".apm" / "agents").mkdir()
    (source / ".apm" / "agents" / "p-agent.agent.md").write_text(
        "---\ndescription: An agent.\n---\n\n"
        "Keep [the notes](../context/notes.context.md) in mind.\n",
        encoding="ascii",
    )
    return source


def _linked_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str = "copilot", real: str = "home"
) -> tuple[Path, Path]:
    """A user manifest for *target* under a real HOME named *real*, reached through
    ``home-link``: (alias, real)."""
    root = tmp_path.resolve()
    real = root / real
    (real / ".apm").mkdir(parents=True)
    (real / f".{target}").mkdir()
    alias = root / "home-link"
    alias.symlink_to(real, target_is_directory=True)
    package = _package(root)
    dump_yaml(
        {
            "name": "user",
            "version": "1.0.0",
            "targets": [target],
            "dependencies": {"apm": [str(package)]},
        },
        real / ".apm" / "apm.yml",
    )
    for key in _RELOCATIONS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOME", str(alias))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(alias / ".config"))
    monkeypatch.setenv("APM_CACHE_DIR", str(root / "cache"))
    monkeypatch.setenv("APM_NON_INTERACTIVE", "1")
    monkeypatch.setenv("APM_NO_UPDATE_CHECK", "1")
    monkeypatch.chdir(alias)
    return alias, real


def _child(cwd: Path, *args: str, preload: str | None = None) -> int:
    """``apm ARGS`` through the CLI in a child (the commands that write), under this
    process's environment; with *preload*, an earlier rule runs in the child."""
    env = guarded_env(dict(os.environ))
    if preload is not None:
        env = preloaded_env(env, preload, Path(os.environ["HOME"]).parent / "preload")
    runner = ApmLifecycleRunner(apm_command(instrumented=True), timeout_seconds=240)
    result = runner.run(args, cwd=cwd, env=env)
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    return result.returncode


def _apm(*args: str, cwd: Path | None = None):
    """``apm ARGS`` in this process, with the per-run manifest cache cleared.

    An install runs ``--verbose``: its plain progress display is not built for the
    runner's captured stream, and the verbose lines name each step a failure needs.
    """
    from apm_cli.models.apm_package import clear_apm_yml_cache

    if cwd is not None:
        os.chdir(cwd)
    clear_apm_yml_cache()
    verbose = ("--verbose",) if args[0] == "install" else ()
    return CliRunner().invoke(cli, [*args, *verbose])


def _links_reach(skill: Path) -> list[str]:
    """The link targets in *skill* that name no file from its folder."""
    text = skill.read_text(encoding="utf-8")
    return [link for link in _LINK.findall(text) if not (skill.parent / link).is_file()]


def _state(real: Path) -> dict[str, bytes]:
    return {
        "lock": (real / ".apm" / "apm.lock.yaml").read_bytes(),
        "skill": (real / _SKILL).read_bytes(),
    }


def test_a_linked_home_installs_verifies_and_audits_alike(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through a linked HOME, install -g writes links that reach their files; --frozen
    and audit --ci, in-process, render the same links and agree with it (I2, I3)."""
    alias, real = _linked_home(tmp_path, monkeypatch)
    _child(alias, "install", "-g")
    assert _links_reach(real / _SKILL) == [], (real / _SKILL).read_text(encoding="utf-8")
    written = _state(real)

    frozen = _apm("install", "-g", "--frozen")
    audited = _apm("audit", "--ci", "--no-policy", cwd=alias / ".apm")

    assert frozen.exit_code == 0, frozen.output
    assert audited.exit_code == 0, audited.output
    assert _state(real) == written, frozen.output


@pytest.mark.parametrize(
    ("real", "crlf"),
    [("home", False), ("real home", False), ("home", True)],
    ids=["home", "spaced-real-home", "crlf-checkout"],
)
def test_a_lock_the_earlier_link_rule_wrote_is_kept_by_frozen_until_its_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real: str, crlf: bool
) -> None:
    """A user lock the link rule before #7410 wrote through a linked HOME: --frozen,
    in-process, keeps it (one kept line naming the step, no byte written) and audit
    --ci passes; the printed ``apm install -g --no-frozen`` then renders today's links
    once, and --frozen verifies them. A real HOME whose name holds a space (common on
    Windows) writes link targets with that space; they pair whole. A CRLF checkout of
    the earlier render (git autocrlf) pairs like its LF bytes."""
    alias, real = _linked_home(tmp_path, monkeypatch, real=real)
    _child(alias, "install", "-g", preload=_EARLIER_LINK_ROOT)
    if crlf:
        skill = real / _SKILL
        skill.write_bytes(skill.read_bytes().replace(b"\n", b"\r\n"))
    written = _state(real)

    frozen = _apm("install", "-g", "--frozen")
    audited = _apm("audit", "--ci", "--no-policy", cwd=alias / ".apm")

    assert frozen.exit_code == 0, frozen.output
    assert audited.exit_code == 0, audited.output
    assert _state(real) == written, frozen.output
    kept = [line for line in frozen.output.splitlines() if "kept unchanged" in line]
    assert len(kept) == 1, frozen.output
    assert "apm install -g --no-frozen" in kept[0], kept[0]
    step = _apm("install", "-g", "--no-frozen", cwd=alias)
    assert step.exit_code == 0, step.output
    assert _links_reach(real / _SKILL) == [], (real / _SKILL).read_text(encoding="utf-8")
    converged = _state(real)
    again = _apm("install", "-g", "--frozen", cwd=alias)
    assert again.exit_code == 0, again.output
    assert _state(real) == converged, again.output


def test_a_project_keeps_its_project_link_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At project scope the link text keeps the rule it had (#7410): audit --ci's
    in-process replay renders the skill a project install deployed byte for byte."""
    _linked_home(tmp_path, monkeypatch)
    project = tmp_path.resolve() / "proj"
    project.mkdir()
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["copilot"],
            "dependencies": {"apm": [str(tmp_path.resolve() / _LINKED)]},
        },
        project / "apm.yml",
    )
    _child(project, "install")
    skill = project / _SKILL
    assert _links_reach(skill) == [], skill.read_text(encoding="utf-8")
    before = skill.read_bytes()

    audited = _apm("audit", "--ci", "--no-policy", cwd=project)

    assert audited.exit_code == 0, audited.output
    assert skill.read_bytes() == before


def test_a_codex_agent_the_earlier_link_rule_wrote_is_kept_by_frozen_and_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Codex agent (``.toml`` embedding the agent's Markdown) the link rule before
    #7410 wrote through a linked HOME: --frozen keeps it (one kept line, no byte
    written) and audit --ci passes, as for Markdown files (R12)."""
    alias, real = _linked_home(tmp_path, monkeypatch, target="codex")
    _child(alias, "install", "-g", preload=_EARLIER_LINK_ROOT)
    agent = real / ".codex" / "agents" / "p-agent.toml"
    assert "](" in agent.read_text(encoding="utf-8")
    before = (agent.read_bytes(), (real / ".apm" / "apm.lock.yaml").read_bytes())

    frozen = _apm("install", "-g", "--frozen")
    audited = _apm("audit", "--ci", "--no-policy", cwd=alias / ".apm")

    assert frozen.exit_code == 0, frozen.output
    assert audited.exit_code == 0, audited.output
    assert (agent.read_bytes(), (real / ".apm" / "apm.lock.yaml").read_bytes()) == before
    kept = [line for line in frozen.output.splitlines() if "kept unchanged" in line]
    assert len(kept) == 1 and "p-agent.toml" in kept[0], frozen.output


@pytest.mark.parametrize("earlier", [True, False], ids=["earlier-lock", "current-lock"])
def test_a_linked_apm_home_with_an_external_claude_root_keeps_an_earlier_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, earlier: bool
) -> None:
    """A dotfiles-linked ``~/.apm`` and a ``CLAUDE_CONFIG_DIR`` outside HOME: a user lock
    the link rule before #7410 wrote is kept by --frozen (no byte written) and audit
    --ci passes (QL 09:55 probe A)."""
    root = tmp_path.resolve()
    home = root / "home"
    dots = home / "dots" / "apm"
    dots.mkdir(parents=True)
    (home / ".apm").symlink_to(dots, target_is_directory=True)
    claude = root / "claude-root"
    claude.mkdir()
    package = _package(root)
    dump_yaml(
        {
            "name": "user",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [str(package)]},
        },
        dots / "apm.yml",
    )
    for key in _RELOCATIONS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("APM_CACHE_DIR", str(root / "cache"))
    monkeypatch.setenv("APM_NON_INTERACTIVE", "1")
    monkeypatch.setenv("APM_NO_UPDATE_CHECK", "1")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    monkeypatch.chdir(home)
    _child(home, "install", "-g", preload=_EARLIER_LINK_ROOT if earlier else None)
    skill = claude / "skills" / _LINKED / "SKILL.md"
    assert skill.is_file()
    before = {p: p.read_bytes() for p in (skill, dots / "apm.lock.yaml")}

    frozen = _apm("install", "-g", "--frozen")
    audited = _apm("audit", "--ci", "--no-policy", cwd=home / ".apm")

    assert frozen.exit_code == 0, frozen.output
    assert audited.exit_code == 0, audited.output
    assert {p: p.read_bytes() for p in before} == before, frozen.output


def test_a_cursor_instruction_the_earlier_link_rule_wrote_is_kept_by_frozen_and_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Cursor user-scope rule (``.mdc``) whose link the #7410 rule respells, written
    by the earlier link rule through a linked HOME: --frozen keeps it (no byte written)
    and audit --ci passes, as for Markdown and Codex files."""
    alias, real = _linked_home(tmp_path, monkeypatch, target="cursor")
    source = tmp_path.resolve() / _LINKED
    rule = source / ".apm" / "instructions" / "style.instructions.md"
    rule.parent.mkdir(parents=True)
    rule.write_text(
        '---\ndescription: style\napplyTo: "**"\n---\n\nRead [the guide](../../docs/guide.md).\n',
        encoding="ascii",
    )
    _child(alias, "install", "-g", preload=_EARLIER_LINK_ROOT)
    deployed = sorted((real / ".cursor").rglob("*.mdc"))
    assert deployed and "](" in deployed[0].read_text(encoding="utf-8")
    before = {p: p.read_bytes() for p in (*deployed, real / ".apm" / "apm.lock.yaml")}

    frozen = _apm("install", "-g", "--frozen")
    audited = _apm("audit", "--ci", "--no-policy", cwd=alias / ".apm")

    assert frozen.exit_code == 0, frozen.output
    assert audited.exit_code == 0, audited.output
    assert {p: p.read_bytes() for p in before} == before, frozen.output
