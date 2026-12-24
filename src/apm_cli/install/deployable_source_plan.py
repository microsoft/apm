"""Authorized source paths for one package deployment.

The plan is built only after target, subset, and executable authorization.
It is the single source of truth for both the pre-deploy security scan and
skill materialization, so a source-only fixture cannot become deployable
because it happens to be scanned.
"""

from __future__ import annotations

import os
import stat
import sys
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apm_cli.core.remediation import AGENT_SOURCE_SYMLINKED
from apm_cli.core.scope import is_user_scope_source_root
from apm_cli.install.cache_pin import MARKER_FILENAME
from apm_cli.models.dependency.subsets import skill_subset_filter_tokens
from apm_cli.security.gate import is_vcs_metadata_name
from apm_cli.utils.diagnostics import printable_ascii_text
from apm_cli.utils.path_security import (
    PathTraversalError,
    ensure_path_within_resolved,
    has_symlink_component,
)
from apm_cli.utils.paths import portable_relpath, portable_relpaths, relative_to

if TYPE_CHECKING:
    from apm_cli.utils.diagnostics import DiagnosticCollector

# Primitive files a package may keep at its root (not under .apm/): the package
# root's direct matches. HOME's own top level is never a package root (is_user_scope_source_root).
DIRECT_SOURCE_PATTERNS = {"prompts": "*.prompt.md", "agents": "*.agent.md"}


def _is_safe_source_path(
    path: Path,
    source_root: Path,
    on_symlink: Callable[[Path], None] | None = None,
) -> bool:
    """Check containment; notify on_symlink only for symlink-component rejection."""
    try:
        relative_to(path, source_root)
    except ValueError:
        return False
    # A missing path under the user's linked ~/.apm is no source: nothing to name (#7490).
    # An existing one stays skipped and named, as before: install does not follow the alias.
    if _apm_home_alias(path, source_root) is not None and not os.path.lexists(path):
        return False
    if has_symlink_component(source_root, path):
        if on_symlink is not None:
            on_symlink(path)
        return False
    try:
        ensure_path_within_resolved(path, source_root)
    except (OSError, PathTraversalError, RuntimeError):
        return False
    return True


_LINKED_APM_HOME = "deployable_source_plan.linked_apm_home"


def _apm_home_alias(path: Path, source_root: Path) -> Path | None:
    """The user's linked APM home (``~/.apm``, #7284) when *path* reads through it.

    The user scope's local package is rooted at HOME, so a dotfiles link at
    ``~/.apm`` is a link above every source it has; that one link is followed and
    containment is judged below it, as install does (#7490). Any other link stays.
    """
    if not is_user_scope_source_root(source_root):
        return None
    alias = _linked_apm_home(source_root)
    return alias if alias is not None and path.is_relative_to(alias) else None


def _linked_apm_home(source_root: Path) -> Path | None:
    """``~/.apm`` when it is a link to the user's APM home, else None; cost: one
    lstat and one realpath per command (memoized per invocation)."""
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.core.scope import get_apm_home

    memo = invocation_memo(_LINKED_APM_HOME)
    key = os.fspath(source_root)
    if memo is not None and key in memo:
        return memo[key]
    alias = source_root / ".apm"
    linked = alias.is_symlink() and os.path.realpath(alias) == os.path.realpath(get_apm_home())
    found = alias if linked else None
    if memo is not None:
        memo[key] = found
    return found


def _optional_source_directory(root: Path) -> bool | None:
    """Distinguish an absent optional root from a non-directory or an access failure."""
    try:
        return stat.S_ISDIR(root.stat().st_mode)
    except FileNotFoundError:
        return None


def _select_admitted_hook_sources(
    source_root: Path,
    target_names: list[str],
    hook_file_admitted: Callable[[Path], bool] | None,
):
    """Select hook sources, admitting each hook file on its own pin when pinned."""
    from apm_cli.integration.hook_integrator import HookIntegrator

    hook_files = None
    if hook_file_admitted is not None:
        hook_files = [
            hook_file
            for hook_file in HookIntegrator().find_hook_files(source_root)
            if hook_file_admitted(hook_file)
        ]
    return HookIntegrator.select_deployable_hook_sources(
        source_root, target_names, hook_files=hook_files
    )


def _hooked_skill_admitted(
    skill_dir: Path,
    source_root: Path,
    approved: bool,
    hook_file_admitted: Callable[[Path], bool] | None,
    record: tuple[set[str], set[str]],
) -> bool:
    """Whether a skill's frontmatter hooks, if any, may deploy; record it when parked.

    Approved without item pins (the gate off, or a type grant) reads nothing.
    """
    if approved and hook_file_admitted is None:
        return True
    from apm_cli.security.frontmatter_hooks import SKILL_FILE, skill_declares_hooks

    skill_file = skill_dir / SKILL_FILE
    if not skill_declares_hooks(skill_file):
        return True
    parked, pinned = record
    relative = portable_relpath(skill_file, source_root)
    if approved:
        admitted = hook_file_admitted is None or hook_file_admitted(skill_file)
        if admitted:
            pinned.add(relative)
        return admitted
    parked.add(relative)
    return False


@dataclass(frozen=True)
class DeployableSourcePlan:
    """Authorized sources plus a skill-scoped discovery witness.

    Skill roots and members are source-relative coverage witnesses for the
    materializer, not certificates for other primitives. Legacy/plugin skill
    selectors without complete discovery stay unknown.
    """

    source_root: Path
    paths: frozenset[str]
    selected_skill_names: frozenset[str] | None = None
    authorized_parent_prefixes: frozenset[str] = frozenset()
    hook_source_selection: Any | None = None
    plugin_bin_deployable: bool = False
    skill_discovery_complete: bool = False
    skill_source_roots: frozenset[str] = frozenset()
    skill_source_files: frozenset[str] = frozenset()
    # Source-relative SKILL.md files parked because their frontmatter declares
    # hooks the package may not deploy (a pinned item is parked by its admission).
    parked_hooked_skills: frozenset[str] = frozenset()
    # Source-relative SKILL.md files admitted on their own pin: the write judges them again.
    pinned_hooked_skills: frozenset[str] = frozenset()
    # Builds this plan again with another hook admission (#6802).
    rebuild: Callable[[Any], DeployableSourcePlan] | None = field(
        default=None, compare=False, repr=False
    )

    def with_hook_admission(self, admission: Callable[[Path], bool]) -> DeployableSourcePlan:
        """This plan built again from the same inputs, each hook file judged by *admission*.

        A file another primitive authorizes stays planned when a hook is dropped. The
        rebuild only ever narrows this plan: a file the preflight checks never saw is
        never added (#6825 review).
        """
        if self.rebuild is None:
            return self
        rebuilt = self.rebuild(admission)
        selection = rebuilt.hook_source_selection
        if selection is not None:
            seen = (
                self.hook_source_selection.files
                if self.hook_source_selection is not None
                else frozenset()
            )
            selection = replace(
                selection,
                descriptor_files={t: f & seen for t, f in selection.descriptor_files.items()},
                bundle_files={t: f & seen for t, f in selection.bundle_files.items()},
            )
        return replace(
            rebuilt,
            paths=rebuilt.paths & self.paths,
            authorized_parent_prefixes=frozenset(),
            hook_source_selection=selection,
            plugin_bin_deployable=rebuilt.plugin_bin_deployable and self.plugin_bin_deployable,
            skill_source_roots=rebuilt.skill_source_roots & self.skill_source_roots,
            skill_source_files=rebuilt.skill_source_files & self.skill_source_files,
            parked_hooked_skills=rebuilt.parked_hooked_skills | self.parked_hooked_skills,
            pinned_hooked_skills=rebuilt.pinned_hooked_skills & self.pinned_hooked_skills,
        )

    def __post_init__(self) -> None:
        """Index authorized parents for constant-time copy filtering."""
        if self.authorized_parent_prefixes:
            return
        prefixes = {
            parent.as_posix()
            for path in self.paths
            for parent in Path(path).parents
            if parent.as_posix() != "."
        }
        object.__setattr__(self, "authorized_parent_prefixes", frozenset(prefixes))

    @classmethod
    def create(
        cls,
        package_info: Any,
        targets: list[Any],
        *,
        skill_subset: tuple[str, ...] | None,
        hooks_approved: bool,
        canvas_approved: bool,
        skip_bin: bool,
        hook_file_admitted: Callable[[Path], bool] | None = None,
        plugin_bin_deployable: bool = False,
        native_plugin_root: Path | None = None,
        diagnostics: DiagnosticCollector | None = None,
        package_name: str = "",
        shadowed_skills: frozenset[str] = frozenset(),
    ) -> DeployableSourcePlan:
        """Build the authorized deploy set after all deployment gates resolve.

        *shadowed_skills* names skills the project ships itself: local files win
        on collision, so a dependency's skill of the same name is not deployed.
        A skill whose ``SKILL.md`` frontmatter declares hooks is a hooks item:
        it deploys only when *hooks_approved* and its own pin admits it,
        otherwise the whole skill is parked; first-party skills are never gated.
        """
        inputs = {k: v for k, v in locals().items() if k not in ("cls", "hook_file_admitted")}
        from apm_cli.integration.base_integrator import BaseIntegrator

        source_root = Path(package_info.install_path).resolve()
        # Require the package root itself, while optional primitive roots may be absent.
        if not source_root.is_dir():
            raise OSError(
                f"Cannot enumerate source {source_root}: package root is missing or not a directory. "
                "Restore the package source and retry installation."
            )
        paths: set[str] = set()
        skill_source_roots: set[str] = set()
        skill_source_files: set[str] = set()
        discovery_complete = native_plugin_root is None
        selected_skill_names: frozenset[str] | None = None
        hook_source_selection = None
        target_primitives = {primitive for target in targets for primitive in target.primitives}
        parked_hooked_skills: set[str] = set()
        pinned_hooked_skills: set[str] = set()

        def skill_admitted(skill_dir: Path) -> bool:
            from apm_cli.security.executables import FIRST_PARTY_PACKAGE

            return _hooked_skill_admitted(
                skill_dir,
                source_root,
                hooks_approved or package_name == FIRST_PARTY_PACKAGE,
                hook_file_admitted,
                (parked_hooked_skills, pinned_hooked_skills),
            )

        def safe(path: Path, on_symlink: Callable[[Path], None] | None = None) -> bool:
            nonlocal discovery_complete
            admitted = _is_safe_source_path(path, source_root, on_symlink)
            discovery_complete = discovery_complete and admitted
            return admitted

        def warn_agent_symlink(path: Path) -> None:
            if diagnostics is not None:
                # Name the rejected link, not the target portable_relpath resolves.
                relative = path.relative_to(source_root).as_posix()
                diagnostics.warn(
                    message=(
                        "Skipped symlinked agent source: "
                        f"{printable_ascii_text(relative)}. "
                        "Symlinked agent sources are not deployed. "
                        f"{AGENT_SOURCE_SYMLINKED.sentence()}"
                    ),
                    package=printable_ascii_text(package_name),
                )

        def add_file(
            path: Path,
            on_symlink: Callable[[Path], None] | None = None,
            *,
            skill_member: bool = False,
        ) -> None:
            nonlocal discovery_complete
            if safe(path, on_symlink) and path.is_file():
                relative = portable_relpath(path, source_root)
                if _never_deployed(relative, native=native_plugin_root is not None):
                    return
                paths.add(relative)
                if skill_member:
                    skill_source_files.add(relative)
            else:
                _refuse_sealed_member(path)  # a sealed member is never skipped (#5838)
                discovery_complete = False

        def source_directory(root: Path, on_symlink: Callable[[Path], None] | None = None) -> bool:
            nonlocal discovery_complete
            if not safe(root, on_symlink):
                return False
            directory = _optional_source_directory(root)
            discovery_complete = discovery_complete and directory is not False
            return directory is True

        def tree_files(
            root: Path, on_symlink: Callable[[Path], None] | None = None
        ) -> Iterator[Path]:
            if not source_directory(root, on_symlink):
                return
            for parent, directory_names, file_names in BaseIntegrator.walk_source_tree(root):
                parent_path = Path(parent)
                directory_names[:] = [
                    name for name in directory_names if safe(parent_path / name, on_symlink)
                ]
                yield from (parent_path / name for name in file_names)

        def add_tree(root: Path) -> None:
            for path in tree_files(root):
                add_file(path)

        def add_matching_files(
            root: Path, pattern: str, on_symlink: Callable[[Path], None] | None = None
        ) -> None:
            for path in tree_files(root, on_symlink):
                if path.match(pattern):
                    add_file(path, on_symlink)

        def add_direct_matching_files(
            root: Path, pattern: str, on_symlink: Callable[[Path], None] | None = None
        ) -> None:
            # HOME's own top level is never content (one predicate: is_user_scope_source_root).
            if is_user_scope_source_root(root) or not source_directory(root, on_symlink):
                return
            for path in root.iterdir():
                if path.match(pattern):
                    add_file(path, on_symlink)

        if "prompts" in target_primitives or "commands" in target_primitives:
            add_direct_matching_files(source_root, DIRECT_SOURCE_PATTERNS["prompts"])
            add_matching_files(source_root / ".apm" / "prompts", "*.prompt.md")

        if "agents" in target_primitives:
            add_direct_matching_files(
                source_root, DIRECT_SOURCE_PATTERNS["agents"], warn_agent_symlink
            )
            add_matching_files(source_root / ".apm" / "agents", "*.md", warn_agent_symlink)

        if "instructions" in target_primitives:
            add_matching_files(source_root / ".apm" / "instructions", "*.instructions.md")

        if hooks_approved and "hooks" in target_primitives:
            hook_target_names = [
                target.name
                for target in targets
                if "hooks" in target.primitives and hasattr(target, "name")
            ]
            hook_source_selection = _select_admitted_hook_sources(
                source_root, hook_target_names, hook_file_admitted
            )
            for path in hook_source_selection.files:
                add_file(path)

        if native_plugin_root is not None:
            if native_plugin_root != source_root:
                raise ValueError("Native source plan must use the admitted package root.")
            for parent, directories, files in BaseIntegrator.walk_source_tree(source_root):
                for name in (*directories, *files):
                    path = Path(parent) / name
                    if not _is_safe_source_path(path, source_root):
                        raise ValueError(
                            "Native plugin contains an unsafe path or symlink; "
                            "a live loader cannot honor partial source exclusions."
                        )
                    add_file(path)
                directories[:] = [name for name in directories if not is_vcs_metadata_name(name)]

        if canvas_approved and "canvas" in target_primitives:
            from apm_cli.integration.canvas_integrator import CanvasIntegrator

            for bundle in CanvasIntegrator.find_canvas_bundles(source_root):
                add_tree(bundle)

        if "skills" in target_primitives:
            from apm_cli.integration.skill_bundle_routes import promoted_skill_name
            from apm_cli.models.apm_package import PackageType

            is_marketplace_plugin = (
                getattr(package_info, "package_type", None) is PackageType.MARKETPLACE_PLUGIN
            )
            if is_marketplace_plugin:
                # Legacy plugin normalization exposes membership, not a complete-discovery proof.
                discovery_complete = False
            source_skill = source_root / "SKILL.md"
            has_root_skill = safe(source_skill) and source_skill.is_file()
            if (
                has_root_skill
                and promoted_skill_name(package_info.install_path.name) not in shadowed_skills
                and skill_admitted(source_root)
            ):
                skill_source_roots.add(".")
                for path in tree_files(source_root):
                    relative = path.relative_to(source_root)
                    if (
                        relative.parts[0] == ".apm"
                        or path.name == MARKER_FILENAME
                        or (skip_bin and relative.parts[0] == "bin")
                        or (
                            is_marketplace_plugin
                            and len(relative.parts) == 1
                            and path.name == "apm.yml"
                        )
                    ):
                        continue
                    add_file(path, skill_member=True)

            selected = skill_subset_filter_tokens(skill_subset)
            selected_skill_names = frozenset(selected) if selected is not None else None
            if has_root_skill and selected is not None:
                discovery_complete = False
            if is_marketplace_plugin and not has_root_skill:
                from apm_cli.deps.plugin_parser import normalized_plugin_skill_sources

                plugin_sources, _declared = normalized_plugin_skill_sources(source_root)
                _require_sealed_skills(source_root, plugin_sources, selected)
                candidates = [
                    plugin_sources[name]
                    for name in (
                        sorted(selected) if selected is not None else sorted(plugin_sources)
                    )
                    if name in plugin_sources
                    and promoted_skill_name(plugin_sources[name].name) not in shadowed_skills
                ]
            else:
                candidates = _bundle_skill_candidates(
                    package_info, source_root, selected, has_root_skill, source_directory
                )
                if is_marketplace_plugin:
                    candidates = _with_receipt_children(candidates, source_root, selected)

            for skill_dir in _unshadowed(candidates, shadowed_skills):
                if not (
                    safe(skill_dir)
                    and skill_dir.is_dir()
                    and safe(skill_dir / "SKILL.md")
                    and (skill_dir / "SKILL.md").is_file()
                    and (selected is None or skill_dir.name in selected)
                    and skill_admitted(skill_dir)
                ):
                    continue
                skill_source_roots.add(portable_relpath(skill_dir, source_root))
                skill_files = list(tree_files(skill_dir))
                _require_sealed_members(skill_dir, skill_files)
                for path in skill_files:
                    relative = path.relative_to(skill_dir)
                    if skip_bin and relative.parts[0] == "bin":
                        continue
                    add_file(path, skill_member=True)
            if selected is not None and not set(selected).issubset(
                {Path(root).name for root in skill_source_roots} | skill_source_roots
            ):
                discovery_complete = False

        if plugin_bin_deployable:
            add_tree(source_root / "bin")
            add_file(source_root / ".claude-plugin" / "plugin.json")
        _require_sealed_members_present(source_root, paths, Path(package_info.install_path))

        return cls(
            rebuild=lambda admission: cls.create(**inputs, hook_file_admitted=admission),
            source_root=source_root,
            paths=frozenset(paths),
            selected_skill_names=selected_skill_names,
            hook_source_selection=hook_source_selection,
            plugin_bin_deployable=plugin_bin_deployable,
            skill_discovery_complete=discovery_complete,
            skill_source_roots=frozenset(skill_source_roots),
            skill_source_files=frozenset(skill_source_files),
            parked_hooked_skills=frozenset(parked_hooked_skills),
            pinned_hooked_skills=frozenset(pinned_hooked_skills),
        )

    def primitive_of(self, relative_path: str) -> str | None:
        """The primitive a planned source file deploys as, by the selection :meth:`create`
        makes: ``prompts``, ``agents`` or ``instructions``; ``None`` for anything else
        (skills, hooks, canvas, plugin files), which their own rules judge. A file nested
        below a primitive folder (``.apm/agents/nested/x.agent.md``) is that primitive."""
        from fnmatch import fnmatch

        path = Path(relative_path)
        parent, name = path.parent.as_posix(), path.name
        for kind, pattern in (
            ("prompts", "*.prompt.md"),
            ("agents", "*.md"),
            ("instructions", "*.instructions.md"),
        ):
            folder = f".apm/{kind}"
            if (parent == folder or parent.startswith(f"{folder}/")) and fnmatch(name, pattern):
                return kind
        for kind, pattern in DIRECT_SOURCE_PATTERNS.items():
            if parent == "." and fnmatch(name, pattern):
                return kind
        return None

    def includes(self, relative_path: str) -> bool:
        """Return whether a portable source-relative path is authorized."""
        return relative_path.replace("\\", "/") in self.paths

    def scan_security(self, *, policy, force: bool = False):
        """Scan exactly the source files authorized by this plan."""
        from apm_cli.security.gate import SecurityGate

        return SecurityGate.scan_files(
            self.source_root,
            policy=policy,
            force=force,
            paths=self.paths,
        )

    def copy_ignore(self, directory: str, contents: list[str]) -> list[str]:
        """Return source entries excluded from a skill copy by this plan."""
        current = Path(directory)
        admitted = [n for n in contents if _is_safe_source_path(current / n, self.source_root)]
        relatives = dict(
            zip(
                admitted,
                portable_relpaths([current / n for n in admitted], self.source_root),
                strict=True,
            )
        )
        ignored: list[str] = []
        for name in contents:
            relative = relatives.get(name)
            if relative is not None and (
                self.includes(relative) or relative in self.authorized_parent_prefixes
            ):
                continue
            ignored.append(name)
        return ignored


def _refuse_sealed_member(path: Path) -> None:
    """Refuse *path* when it is a bound sealed member the plan cannot admit.

    A verified member that is now missing, a link or a FIFO is a change after the
    seal; an optional path the image never had stays a silent skip.
    """
    from apm_cli.utils.sealed_probe import loaded_sealed_files

    registry = loaded_sealed_files()
    if registry is not None and registry.member_digest(path):
        raise registry.changed_error(path)


def _require_sealed_skills(
    source_root: Path, present: dict[str, Path], selected: set[str] | None
) -> None:
    """Refuse a sealed plugin whose sealed skill lost its directory or entrypoint (#5838).

    *present* is the skills that still exist; membership comes from the seal, so a
    skill deleted after its seal is refused here instead of silently not deployed.
    """
    from apm_cli.utils.sealed_probe import loaded_sealed_files

    registry = loaded_sealed_files()
    members = None if registry is None else registry.members_under(source_root)
    if not members:
        return
    entrypoint = registry.member_name("SKILL.md")
    if entrypoint in members:  # a root skill whose SKILL.md is gone takes this branch
        raise registry.changed_error(source_root / entrypoint)
    mirrors = registry.member_name(".apm/skills/")
    suffix = "/" + entrypoint
    kept = {registry.member_name(name) for name in present}
    wanted = None if selected is None else {registry.member_name(name) for name in selected}
    for member in sorted(members):
        name = member[len(mirrors) : -len(suffix)]
        if (
            member.startswith(mirrors)
            and member.endswith(suffix)
            and name
            and "/" not in name
            and name not in kept
            and (wanted is None or name in wanted)
        ):
            raise registry.changed_error(source_root / member)


def _require_sealed_members_present(
    source_root: Path, planned: Iterable[str], install_path: Path
) -> None:
    """Refuse a sealed image that lost any member after its seal (#6704).

    The plan lists only what it will deploy, so a removed member (a root SKILL.md,
    a prompt, a whole folder) would otherwise just be left out under the kept
    digest. Members the plan listed were just seen; only the others are checked, one
    lstat per path component, so a folder swapped for a link is refused too.
    A sealed *install_path* that now resolves to a folder without its own seal
    (unsealed, or another image's) was swapped for a link after the keep and is
    refused, never read raw or under the other seal: registry lookups, no syscall.
    """
    from apm_cli.utils.sealed_probe import loaded_sealed_files

    registry = loaded_sealed_files()
    members = None if registry is None else registry.members_under(source_root)
    if registry is not None:
        # The resolved root must carry the logical path's own seal: unsealed, or
        # another image's seal, means the root was swapped for a link after the keep.
        sealed = registry.members_under(install_path)
        if sealed and registry.seal_identity(source_root) is not registry.seal_identity(
            install_path
        ):
            raise registry.changed_error(install_path / sorted(sealed)[0])
    if not members:
        return
    listed = {registry.member_name(path) for path in planned}
    listings: dict[str, dict[str, os.DirEntry] | None] = {}  # one scandir per folder
    for member in sorted(members - listed):
        if not _present_without_links(source_root, member, listings):
            raise registry.changed_error(source_root / member)


def _present_without_links(
    root: Path, member: str, listings: dict[str, dict[str, os.DirEntry] | None]
) -> bool:
    """Whether *member* is still a regular file under *root* with no link on the way:
    a folder or file swapped for a link, a FIFO or a directory is not what the seal
    verified. Each folder on the way is listed once per check (*listings*) and its
    entries' types come from that listing, so no component is lstat'd."""
    parts = member.split("/")
    folder = ""
    for index, part in enumerate(parts):
        entries = _folder_entries(root, folder, listings)
        entry = None if entries is None else entries.get(part)
        if entry is None or entry.is_symlink() or _is_reparse_link(entry):
            return False
        if index == len(parts) - 1:
            return entry.is_file(follow_symlinks=False)
        if not entry.is_dir(follow_symlinks=False):
            return False
        folder = f"{folder}/{part}" if folder else part
    return False


def _is_reparse_link(entry: os.DirEntry) -> bool:
    """A Windows junction or other name-surrogate reparse point, which
    ``is_symlink`` misses (``path_security.is_link_stat``, the one owner). Windows
    serves ``DirEntry.stat`` from the listing, so it costs no syscall; elsewhere
    there are none and it is not asked."""
    if sys.platform != "win32":
        return False
    from apm_cli.utils.path_security import is_link_stat

    return is_link_stat(entry.stat(follow_symlinks=False))


def _folder_entries(
    root: Path, folder: str, listings: dict[str, dict[str, os.DirEntry] | None]
) -> dict[str, os.DirEntry] | None:
    """*folder*'s entries keyed as seal member names fold them (case on Windows)."""
    if folder not in listings:
        try:
            with os.scandir(root / folder if folder else root) as scan:
                listings[folder] = {os.path.normcase(entry.name): entry for entry in scan}
        except OSError:
            listings[folder] = None
    return listings[folder]


def _require_sealed_members(skill_dir: Path, files: list[Path]) -> None:
    """Refuse a sealed skill directory whose files are not exactly its verified members (#5838).

    A re-pass integrates a sealed image without walking it again; this walk is
    the one that would see a member deleted or added after the seal.
    """

    from apm_cli.utils.sealed_probe import loaded_sealed_files

    registry = loaded_sealed_files()
    expected = None if registry is None else registry.members_under(skill_dir)
    if expected is None:
        return
    walked: set[str] = set()
    for path in files:  # named as walked: a link swapped in is refused by name, never followed
        relative = path.relative_to(skill_dir).as_posix()
        folded = registry.member_name(relative)
        if folded in walked:  # two files that fold to one name: one was added after the seal
            raise registry.changed_error(skill_dir / relative)
        walked.add(folded)
    if walked != expected:
        changed = sorted(walked ^ expected)[0]
        raise registry.changed_error(skill_dir / changed)


def _never_deployed(relative: str, *, native: bool) -> bool:
    """Version-control metadata at any depth, and a native plugin's cache pin marker."""
    if any(is_vcs_metadata_name(part) for part in Path(relative).parts):
        return True
    return native and relative == MARKER_FILENAME


def _unshadowed(candidates: list[Path], shadowed: frozenset[str]) -> list[Path]:
    """*candidates* without the skills the project ships itself (#5962)."""
    from apm_cli.integration.skill_bundle_routes import promoted_skill_name

    return [path for path in candidates if promoted_skill_name(path.name) not in shadowed]


def _with_receipt_children(candidates: list[Path], source_root: Path, selected: Any) -> list[Path]:
    """A root-skill plugin's children: its receipt's sources replace same-name
    candidates, and a declared child outside skills/ (``.apm/authored/x``) joins
    them (#5838: a raw-hashed local install writes no .apm/skills mirror)."""
    from apm_cli.deps.plugin_parser import receipt_skill_children

    receipt = receipt_skill_children(source_root)  # the native root is never a child
    if not receipt:
        return candidates
    by_name = {path.name: path for path in candidates}
    for name, path in receipt.items():
        if selected is None or name in selected:
            by_name[name] = path
    return list(by_name.values())


def _bundle_skill_candidates(
    package_info: Any,
    source_root: Path,
    selected: set[str] | None,
    has_root_skill: bool,
    source_directory: Callable[[Path], bool],
) -> list[Path]:
    """Skill folders a non-plugin package may deploy, before shadowing and safety checks.

    A skill bundle without ``apm.yml`` uses the skill discovery owner (#5990);
    otherwise APM's ``skills/<name>/`` and ``.apm/skills/<name>/`` layout.
    """
    from apm_cli.integration.skill_discovery import package_skills, walks_package
    from apm_cli.models.apm_package import PackageType

    if getattr(package_info, "package_type", None) is PackageType.SKILL_BUNDLE and (
        walks_package(source_root)
    ):
        source_directory(
            source_root / "skills"
        )  # a linked or non-directory skills/ stays a witness
        return [
            source_root / skill.subpath
            for skill in package_skills(source_root, package_info).resolve(selected)
        ]
    candidates: list[Path] = []
    for skills_root in (source_root / "skills", source_root / ".apm" / "skills"):
        if not source_directory(skills_root) or (
            has_root_skill and selected is None and skills_root == source_root / "skills"
        ):
            continue
        candidates.extend(
            [skills_root / name for name in sorted(selected)]
            if selected is not None
            else skills_root.iterdir()
        )
    return candidates
