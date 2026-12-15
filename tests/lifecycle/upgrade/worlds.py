"""Hermetic worlds for the upgrade lane (#5515 O17, #6277 lane 2).

Each world is one project (or, for ``home``, the user scope run from ``HOME``)
whose dependencies are published to owned local git repositories and reached
under ``github.com/<owner>/<repo>`` identities (:mod:`tests.utils.skill_selection_world`).
Commits are deterministic, so the same world built twice (the producer's world
and the candidate's fresh control) locks the same SHAs.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.skill_selection_world import OWNER, Published, SkillSelectionWorld, skill_body

# Fallback when no producer is named: targets every pinned producer knows (0.39.4 on).
STABLE_TARGETS = ("claude", "codex", "copilot", "cursor", "gemini", "opencode", "windsurf")
UNKNOWN_KEY = "x-upgrade-probe"


@dataclass
class World:
    name: str
    sel: SkillSelectionWorld
    cwd: Path
    scope_args: tuple[str, ...] = ()
    no_git: bool = False
    extra: dict[str, object] = field(default_factory=dict)

    @property
    def state_roots(self) -> dict[str, Path]:
        """Durable state the oracles compare: the project (if any) and HOME."""
        roots = {"home": self.sel.isolated.home}
        if self.cwd != self.sel.isolated.home:
            roots["project"] = self.cwd
        return roots

    @property
    def restore_roots(self) -> list[Path]:
        """Everything a command may write: state roots plus the APM cache."""
        return [*self.state_roots.values(), self.sel.isolated.cache_root]


def _write(path: Path, text: str) -> None:
    """Write *text* as LF bytes on every OS; the CRLF cells write CRLF on purpose."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def _publish_tree(sel: SkillSelectionWorld, repo: str, files: Mapping[str, str]) -> Published:
    """Publish an arbitrary file tree (no apm.yml is written for it)."""
    source = sel.isolated.package_root / f"{OWNER}--{repo}--tree"
    for rel, text in files.items():
        _write(source / rel, text)
    repository = sel.repositories.create(f"github.com--{OWNER}--{repo}", source_tree=source)
    commit = sel.repositories.commit(repository, message=f"seed {repo}")
    published = Published(f"{OWNER}/{repo}", repository, commit)
    sel.published[published.remote_url] = published
    return published


def _project(sel: SkillSelectionWorld, manifest: dict[str, object]) -> Path:
    root = sel.isolated.work_root / "app"
    root.mkdir(parents=True)
    dump_yaml(manifest, root / "apm.yml")
    return root


def _base_manifest(**extra: object) -> dict[str, object]:
    return {
        "name": "app",
        "version": "1.0.0",
        "description": "Upgrade lane world",
        "author": "APM Test",
        **extra,
    }


def _primitives_files() -> dict[str, str]:
    hook = {"hooks": {"PostToolUse": [{"hooks": [{"type": "command", "command": "echo ok"}]}]}}
    return {
        "apm.yml": "name: prims\nversion: 1.0.0\ndescription: primitives\nauthor: APM Test\n",
        "skills/alpha/SKILL.md": skill_body("alpha"),
        ".apm/instructions/rules.instructions.md": (
            "---\napplyTo: '**'\ndescription: rules\n---\n# rules\n"
        ),
        ".apm/agents/helper.agent.md": "---\ndescription: helper agent\n---\n# helper\n",
        ".apm/prompts/review.prompt.md": "---\ndescription: review prompt\n---\n# review\n",
        ".apm/hooks/check.json": json.dumps(hook, indent=2, sort_keys=True) + "\n",
    }


def build_manifest(sel: SkillSelectionWorld) -> World:
    pkg = sel.publish("pkg", skills=["alpha"], instructions=["rules"]).slug
    manifest = _base_manifest(
        license="MIT",
        targets=["claude", "copilot"],
        dependencies={"apm": [pkg]},
        scripts={"hello": "echo hello"},
    )
    manifest[UNKNOWN_KEY] = {"kept": True}
    return World("manifest", sel, _project(sel, manifest))


def build_primitives(sel: SkillSelectionWorld) -> World:
    prims = _publish_tree(sel, "prims", _primitives_files()).slug
    mcp = {"name": "upgrade-echo", "registry": False, "transport": "stdio", "command": "echo"}
    manifest = _base_manifest(
        targets=["claude", "copilot"], dependencies={"apm": [prims], "mcp": [mcp]}
    )
    return World("primitives", sel, _project(sel, manifest))


def build_targets(sel: SkillSelectionWorld, targets: tuple[str, ...] = STABLE_TARGETS) -> World:
    """Every supported target the producer and the candidate share (see shared_targets)."""
    pkg = sel.publish("pkg", skills=["alpha"], instructions=["rules"]).slug
    manifest = _base_manifest(targets=list(targets), dependencies={"apm": [pkg]})
    return World("targets", sel, _project(sel, manifest))


def shared_targets(producer_names: frozenset[str]) -> tuple[str, ...]:
    """The candidate's advertised stable targets that *producer_names* also accepts."""
    from apm_cli.core.target_catalog import advertised_manifest_target_names

    return tuple(sorted(advertised_manifest_target_names() & producer_names))


def build_world(
    name: str, sel: SkillSelectionWorld, targets: tuple[str, ...] | None = None
) -> World:
    """Build world *name*; the ``targets`` world uses *targets* when given."""
    if name == "targets" and targets is not None:
        return build_targets(sel, targets)
    return BUILDERS[name](sel)


def build_skills_repo(sel: SkillSelectionWorld) -> World:
    """The 0.40.2 trap: ``skills/<name>/``, ``.claude/skills/`` and a nested same-name copy."""
    repo = _publish_tree(
        sel,
        "skills-repo",
        {
            "skills/foo/SKILL.md": skill_body("foo"),
            "skills/bar/SKILL.md": skill_body("bar"),
            "skills/g/foo/SKILL.md": skill_body("foo", "nested"),
            ".claude/skills/cl/SKILL.md": skill_body("cl"),
        },
    ).slug
    manifest = _base_manifest(targets=["claude", "copilot"], dependencies={"apm": [repo]})
    return World("skills-repo", sel, _project(sel, manifest))


def _local_package(root: Path, *, absolute: bool = False) -> str:
    """A package beside the manifest, reached by a path: no git needed."""
    pkg = root / "pkgs" / "pkg"
    _write(pkg / "apm.yml", "name: pkg\nversion: 1.0.0\ndescription: pkg\nauthor: APM Test\n")
    _write(pkg / "skills" / "alpha" / "SKILL.md", skill_body("alpha"))
    _write(
        pkg / ".apm" / "instructions" / "rules.instructions.md",
        "---\napplyTo: '**'\ndescription: rules\n---\n# rules\n",
    )
    return str(pkg) if absolute else "./pkgs/pkg"


def build_home(sel: SkillSelectionWorld) -> World:
    """A project rooted at ``HOME``, run from there with no git on ``PATH`` (0.38 -> 0.39)."""
    home = sel.isolated.home
    manifest = _base_manifest(targets=["claude", "copilot"])
    manifest["dependencies"] = {"apm": [_local_package(home)]}
    dump_yaml(manifest, home / "apm.yml")
    return World("home", sel, home, no_git=True)


def build_home_user(sel: SkillSelectionWorld) -> World:
    """User scope (``-g``) from ``HOME`` with no git on ``PATH``."""
    user = sel.isolated.home / ".apm"
    manifest = _base_manifest(name="user", targets=["claude", "copilot"])
    manifest["dependencies"] = {"apm": [_local_package(user, absolute=True)]}
    dump_yaml(manifest, user / "apm.yml")
    return World("home-user", sel, sel.isolated.home, scope_args=("-g",), no_git=True)


BUILDERS: dict[str, Callable[[SkillSelectionWorld], World]] = {
    "home": build_home,
    "home-user": build_home_user,
    "manifest": build_manifest,
    "primitives": build_primitives,
    "skills-repo": build_skills_repo,
    "targets": build_targets,
}
PR_WORLDS = ("home",)
