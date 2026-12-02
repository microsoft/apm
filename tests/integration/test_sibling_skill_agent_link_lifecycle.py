"""APMLifecycle: a primitive's link to a sibling skill survives a fresh clone.

PROMISE: P-INV-I7 -- a deployed agent, skill, instruction, prompt or command
that links to a file the same install deploys into the same harness folder
resolves to the committed deployed copy, not to gitignored apm_modules/, so a
clone without apm_modules has no broken links; every other in-package link
keeps the apm_modules link (source: issues #5523, #5531, #5733)
CELL: OP=install|audit SRC=local PRIM=agent|skill|instruction|prompt|command
TGT=copilot+codex+claude+cursor+agent-skills SCOPE=project
SELECT={all, excludes-linked-skill, per-target-pairing}
DEPLOYED=apm_modules-{present,missing}
"""

from __future__ import annotations

import os
import posixpath
import shutil
from collections.abc import Callable, Iterable
from pathlib import Path

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7"),
]

_TARGETS = ("copilot", "codex")
# The deployed agent per target: Markdown for Copilot, a TOML agent for Codex.
_AGENTS = {
    "copilot": ".github/agents/demo-reviewer.agent.md",
    "codex": ".codex/agents/demo-reviewer.toml",
}


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="ascii")


# Two parents select different skills per target; both targets share one
# skills root, so it holds both skills (req-rs-018 pairing union).
_PAIRED_PARENTS = {
    "pa": ("other-skill", "copilot"),
    "pb": ("demo-skill", "codex"),
}


def _reporter_world(root: Path, skills_selection: str | None) -> None:
    """The exact package and manifest from the #5523 report.

    A non-empty *skills_selection* adds a second skill and selects only it,
    so the linked demo-skill is not deployed (the negative control). ``None``
    reaches the package through two parents with distinct per-target pairings.
    """
    pkg = root / "pkg"
    skills = ("demo-skill", "other-skill") if skills_selection != "" else ("demo-skill",)
    declared = ", ".join(f'"skills/{skill}"' for skill in skills)
    _write(
        pkg / "plugin.json",
        '{\n  "name": "demo-plugin",\n  "version": "0.1.0",\n'
        f'  "skills": [{declared}],\n'
        '  "agents": ["agents/demo-reviewer.agent.md"]\n}\n',
    )
    for skill in skills:
        _write(
            pkg / "skills" / skill / "SKILL.md",
            f"---\nname: {skill}\ndescription: Demo skill.\n---\n# {skill}\n",
        )
    _write(
        pkg / "agents" / "demo-reviewer.agent.md",
        "---\nname: demo-reviewer\ndescription: Demo agent.\n---\n"
        "See [demo-skill](../skills/demo-skill/SKILL.md).\n",
    )
    header = "name: repro\nversion: 0.1.0\ntargets:\n  - copilot\n  - codex\n"
    if skills_selection is not None:
        _write(
            root / "apm.yml",
            header + "dependencies:\n  apm:\n    - path: ./pkg\n" + skills_selection,
        )
        return
    for parent, (skill, target) in _PAIRED_PARENTS.items():
        _write(
            root / parent / "apm.yml",
            f"name: {parent}\nversion: 0.1.0\ndependencies:\n  apm:\n"
            f"    - path: ../pkg\n      skills: [{skill}]\n      targets: [{target}]\n",
        )
    parents = "".join(f"    - path: ./{parent}\n" for parent in _PAIRED_PARENTS)
    _write(root / "apm.yml", header + "dependencies:\n  apm:\n" + parents)


def _skill_link(agent_text: str) -> str:
    """Return the single rewritten demo-skill link target in a deployed agent."""
    marker = "[demo-skill]("
    start = agent_text.index(marker) + len(marker)
    return agent_text[start : agent_text.index(")", start)]


@pytest.mark.parametrize(
    ("skills_selection", "linked_skill_deployed"),
    [
        pytest.param("", True, id="sibling-skill-deployed"),
        pytest.param("      skills: [other-skill]\n", False, id="sibling-skill-not-selected"),
        # Copilot pairs other-skill, Codex pairs demo-skill: the shared root
        # deploys demo-skill, so the Copilot agent links it too.
        pytest.param(None, True, id="shared-root-distinct-target-pairings"),
    ],
)
def test_agent_link_to_sibling_skill_resolves_on_a_fresh_clone(
    tmp_path: Path,
    apm_binary_path: Path,
    skills_selection: str | None,
    linked_skill_deployed: bool,
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "repro"
    _reporter_world(project, skills_selection)

    def apm(*args: str) -> CommandResult:
        result = runner.run(args, cwd=project, env=env)
        for stream in (result.stdout, result.stderr):
            assert stream.isascii(), _evidence(result)
        return result

    installed = apm("install")
    assert installed.returncode == 0, _evidence(installed)
    deployed_skill = posixpath.join(KNOWN_TARGETS["copilot"].skills_rel_root, "demo-skill")
    assert (project / deployed_skill / "SKILL.md").is_file() is linked_skill_deployed
    for target in _TARGETS:
        assert posixpath.join(KNOWN_TARGETS[target].skills_rel_root, "demo-skill") == (
            deployed_skill
        )

    links = {}
    for target, agent_path in _AGENTS.items():
        agent = project / agent_path
        link = _skill_link(agent.read_text(encoding="utf-8"))
        links[target] = link
        resolved = Path(posixpath.normpath(posixpath.join(agent.parent.as_posix(), link)))
        if linked_skill_deployed:
            # Decisive: the link names the committed deployed skill file.
            assert resolved == project / deployed_skill / "SKILL.md", (target, link)
        else:
            # Negative control: a skill this install does not deploy keeps
            # today's apm_modules projection.
            assert "apm_modules/" in link, (target, link)
            assert resolved.is_file(), (target, link)

    # I2: a converged install changes no bytes.
    before = LifecycleStateSnapshot.capture(project, targets=_TARGETS)
    again = apm("install")
    assert again.returncode == 0, _evidence(again)
    assert LifecycleStateSnapshot.capture(project, targets=_TARGETS) == before
    # I3: audit replay renders the same links, so it reports no drift.
    ci = apm("audit", "--ci")
    assert ci.returncode == 0, _evidence(ci)

    # A fresh clone: committed deployed files, no gitignored apm_modules.
    shutil.rmtree(project / "apm_modules")
    audit = apm("audit")
    missing = [
        line.strip()
        for line in (audit.stdout + audit.stderr).splitlines()
        if "links to apm_modules/" in line
    ]
    if linked_skill_deployed:
        assert missing == [], _evidence(audit)
        for target, agent_path in _AGENTS.items():
            agent = project / agent_path
            resolved = Path(
                posixpath.normpath(posixpath.join(agent.parent.as_posix(), links[target]))
            )
            assert resolved.is_file(), (target, links[target])
    else:
        assert len(missing) == len(_AGENTS), _evidence(audit)


# -- skills, instructions, prompts and commands (#5531, #5733) -------------


def _run_world(
    tmp_path: Path, binary: Path, build: Callable[[Path], None]
) -> tuple[Path, Callable[..., CommandResult]]:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(binary),), timeout_seconds=120)
    project = isolated.work_root / "repro"
    build(project)

    def apm(*args: str) -> CommandResult:
        result = runner.run(args, cwd=project, env=env)
        for stream in (result.stdout, result.stderr):
            assert stream.isascii(), _evidence(result)
        return result

    return project, apm


def _links(text: str, label: str) -> list[str]:
    """Return every link target written as ``[label](...)`` in *text*."""
    marker = f"[{label}]("
    found = []
    start = text.find(marker)
    while start != -1:
        begin = start + len(marker)
        found.append(text[begin : text.index(")", begin)])
        start = text.find(marker, begin)
    return found


def _resolve(project: Path, deployed: str, link: str) -> Path:
    base = (project / deployed).parent.as_posix()
    return Path(posixpath.normpath(posixpath.join(base, link.split("#")[0])))


_SKILLS_ROOT = KNOWN_TARGETS["copilot"].skills_rel_root
_CLAUDE_SKILLS = KNOWN_TARGETS["claude"].skills_rel_root
_DEMO = "demo-skill/SKILL.md"
_LINKS = "See [demo](../skills/demo-skill/SKILL.md#identity) and [notes](../../docs/notes.md).\n"


def _primitives_package(pkg: Path) -> None:
    """One package with a linked skill and every primitive that links to it."""
    _write(pkg / "apm.yml", "name: pkg\nversion: 0.1.0\ndescription: Demo.\n")
    _write(
        pkg / ".apm/skills/demo-skill/SKILL.md",
        "---\nname: demo-skill\ndescription: Demo skill.\n---\n# Identity\n",
    )
    _write(pkg / ".apm/skills/demo-skill/references/example.md", "# Example\n")
    _write(
        pkg / ".apm/skills/other-skill/SKILL.md",
        "---\nname: other-skill\ndescription: Other skill.\n---\n"
        "See [demo](../demo-skill/SKILL.md#identity) and "
        "[example](../demo-skill/references/example.md).\n",
    )
    _write(
        pkg / ".apm/instructions/style.instructions.md",
        '---\napplyTo: "**"\ndescription: Style.\n---\n' + _LINKS,
    )
    _write(pkg / ".apm/prompts/review.prompt.md", "---\ndescription: Review.\n---\n" + _LINKS)
    # A package file no primitive deploys keeps the apm_modules link.
    _write(pkg / "docs/notes.md", "# Notes\n")


_HEADER = "name: repro\nversion: 0.1.0\n"


def _all_selected_world(project: Path) -> None:
    _primitives_package(project / "pkg")
    (project / ".claude").mkdir(parents=True)
    _write(
        project / "apm.yml",
        _HEADER + "targets:\n  - copilot\n  - claude\ndependencies:\n  apm:\n    - path: ./pkg\n",
    )


def _paired_world(project: Path) -> None:
    """Copilot pairs other-skill, Codex pairs demo-skill, Claude pairs other-skill.

    Copilot and Codex share one skills root, so it deploys both skills (the
    union); the Claude skills root holds only other-skill, so the Claude rule
    and command keep the apm_modules link to demo-skill.
    """
    _primitives_package(project / "pkg")
    (project / ".claude").mkdir(parents=True)
    parents = {"pa": ("other-skill", "copilot"), "pb": ("demo-skill", "codex")}
    parents["pc"] = ("other-skill", "claude")
    for parent, (skill, target) in parents.items():
        _write(
            project / parent / "apm.yml",
            f"name: {parent}\nversion: 0.1.0\ndependencies:\n  apm:\n"
            f"    - path: ../pkg\n      skills: [{skill}]\n      targets: [{target}]\n",
        )
    _write(
        project / "apm.yml",
        _HEADER + "targets:\n  - copilot\n  - codex\n  - claude\n"
        "dependencies:\n  apm:\n" + "".join(f"    - path: ./{p}\n" for p in parents),
    )


# Deployed file -> (link label, skills root it must resolve into or None for
# the apm_modules fallback).
_ALL_SELECTED = {
    f"{_SKILLS_ROOT}/other-skill/SKILL.md": _SKILLS_ROOT,
    f"{_CLAUDE_SKILLS}/other-skill/SKILL.md": _CLAUDE_SKILLS,
    ".github/instructions/style.instructions.md": _SKILLS_ROOT,
    ".github/prompts/review.prompt.md": _SKILLS_ROOT,
    ".claude/rules/style.md": _CLAUDE_SKILLS,
    ".claude/commands/review.md": _CLAUDE_SKILLS,
}
_PAIRED = {
    f"{_SKILLS_ROOT}/other-skill/SKILL.md": _SKILLS_ROOT,
    f"{_CLAUDE_SKILLS}/other-skill/SKILL.md": None,
    ".github/instructions/style.instructions.md": _SKILLS_ROOT,
    ".github/prompts/review.prompt.md": _SKILLS_ROOT,
    ".claude/rules/style.md": None,
    ".claude/commands/review.md": None,
}


def _assert_converged(
    apm: Callable[..., CommandResult],
    project: Path,
    targets: tuple[str, ...],
    deployed: Iterable[str],
    *args: str,
) -> None:
    """I2: a second install changes no bytes; I3: audit replay reports no drift.

    Without the lockfile the deployed files are unmanaged; install adopts
    them as identical instead of refusing a false collision.
    """
    before = LifecycleStateSnapshot.capture(project, targets=targets)
    again = apm("install", *args)
    assert again.returncode == 0, _evidence(again)
    assert LifecycleStateSnapshot.capture(project, targets=targets) == before
    ci = apm("audit", "--ci")
    assert ci.returncode == 0, _evidence(ci)
    rendered = {path: (project / path).read_bytes() for path in deployed}
    (project / "apm.lock.yaml").unlink()
    adopted = apm("install", *args)
    assert adopted.returncode == 0, _evidence(adopted)
    assert {path: (project / path).read_bytes() for path in rendered} == rendered


@pytest.mark.parametrize(
    ("build", "expected"),
    [
        pytest.param(_all_selected_world, _ALL_SELECTED, id="all-selected"),
        # Union on the shared root; the Claude root lacks demo-skill.
        pytest.param(_paired_world, _PAIRED, id="per-target-pairing"),
    ],
)
def test_primitive_links_to_sibling_skill_resolve_on_a_fresh_clone(
    tmp_path: Path, apm_binary_path: Path, build, expected: dict[str, str | None]
) -> None:
    project, apm = _run_world(tmp_path, apm_binary_path, build)
    installed = apm("install")
    assert installed.returncode == 0, _evidence(installed)

    links: dict[str, list[str]] = {}
    wrong: dict[str, str] = {}
    for deployed, skills_root in expected.items():
        text = (project / deployed).read_text(encoding="utf-8")
        demo = _links(text, "demo")
        assert len(demo) == 1, (deployed, text)
        assert demo[0].endswith("#identity"), (deployed, demo)
        if skills_root is None:
            # Negative control: the sibling is deployed only to another
            # harness folder, so the link keeps today's apm_modules path.
            assert "apm_modules/" in demo[0], (deployed, demo)
        elif _resolve(project, deployed, demo[0]) != project / skills_root / _DEMO:
            # Decisive: the link names the deployed copy in the same folder.
            wrong[deployed] = demo[0]
        for notes in _links(text, "notes"):
            # A file no primitive deploys keeps the apm_modules link.
            assert "apm_modules/" in notes, (deployed, notes)
        links[deployed] = demo + _links(text, "example")
    # One report per primitive that still links apm_modules.
    assert wrong == {}, wrong

    _assert_converged(apm, project, ("copilot", "codex", "claude"), expected)

    # A fresh clone: committed deployed files, no gitignored apm_modules.
    shutil.rmtree(project / "apm_modules")
    for deployed, skills_root in expected.items():
        for link in links[deployed]:
            if skills_root is not None:
                assert _resolve(project, deployed, link).is_file(), (deployed, link)


def _issue_5733_world(project: Path) -> None:
    """The exact fixture from the #5733 report."""
    pkg = project / "package"
    _write(
        project / "apm.yml",
        'name: skill-link-review-fixture\nversion: "0.1.0"\ntargets:\n'
        "  - agent-skills\n  - codex\n  - cursor\n  - copilot\n"
        "dependencies:\n  apm:\n    - path: ./package\n",
    )
    _write(
        pkg / "apm.yml",
        'name: sibling-skill-fixture\nversion: "0.1.0"\n'
        "description: Local fixture for relative skill links.\nincludes: auto\n",
    )
    _write(
        pkg / ".apm/skills/fixture-system/SKILL.md",
        "---\nname: fixture-system\ndescription: Checks relative links to a sibling skill.\n"
        "---\nUse the [shared reference](../fixture-service/references/example.md).\n"
        "Use the [sibling skill](../fixture-service/SKILL.md#identity).\n",
    )
    _write(
        pkg / ".apm/skills/fixture-service/SKILL.md",
        "---\nname: fixture-service\ndescription: Stores a shared documentation reference.\n"
        "---\n# Identity\n",
    )
    _write(pkg / ".apm/skills/fixture-service/references/example.md", "# Shared reference\n")


def test_issue_5733_skill_to_skill_links_resolve_on_a_fresh_clone(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project, apm = _run_world(tmp_path, apm_binary_path, _issue_5733_world)
    installed = apm("install", "--only", "apm")
    assert installed.returncode == 0, _evidence(installed)
    deployed = f"{KNOWN_TARGETS['agent-skills'].skills_rel_root}/fixture-system/SKILL.md"
    text = (project / deployed).read_text(encoding="utf-8")
    # Decisive: the reporter's expected output, fragment kept.
    assert _links(text, "shared reference") == ["../fixture-service/references/example.md"], text
    assert _links(text, "sibling skill") == ["../fixture-service/SKILL.md#identity"], text

    _assert_converged(apm, project, ("copilot", "codex", "cursor"), [deployed], "--only", "apm")

    shutil.rmtree(project / "apm_modules")
    audit = apm("audit")
    assert "links to apm_modules/" not in audit.stdout + audit.stderr, _evidence(audit)
    for label in ("shared reference", "sibling skill"):
        for link in _links(text, label):
            assert _resolve(project, deployed, link).is_file(), link
