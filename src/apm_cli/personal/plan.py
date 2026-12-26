"""Decide what applying a personal selection would write, before any write.

:func:`plan_apply` is the one place that judges a selection. It refuses the
whole selection, naming every problem, when:

- the checkout has no current team install (lockfile, ``apm_modules``);
- a remote package (direct or transitive) has no pinned ``#ref``;
- the project's policy denies any package of the dependency tree;
- two packages provide the same skill name, or one repository is asked for
  at two refs (in any selection order);
- a personal skill would shadow a skill the team deploys;
- a destination is not ignored by Git, holds tracked files, crosses a link,
  or already exists without being this selection's unchanged copy;
- a source skill contains a link.

Only skills are planned; personal selections never deploy hooks, MCP
servers, executables or any other primitive, so no approval is consulted.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .store import (
    Checkout,
    ProfileError,
    Record,
    SavedProfile,
    bytes_digest,
    file_digest,
    read_snapshot,
)

MAX_PACKAGES = 64


@dataclass
class PlannedSkill:
    name: str
    source: str
    source_dir: Path
    dirs: dict[str, list[str]]  # project-relative POSIX destination folder -> targets
    files: dict[str, tuple[Path, str]] = field(default_factory=dict)  # dest rel -> (src, digest)


@dataclass
class Plan:
    profile: str
    checkout: Checkout
    skills: list[PlannedSkill]
    notes: list[str]
    staging: Path | None = None
    # Each destination file's lstat identity when planning judged it (None: absent).
    baseline: dict[str, tuple | None] = field(default_factory=dict)
    # Each source file's bytes, read once: what was scanned, hashed and is published.
    snapshots: dict[Path, bytes] = field(default_factory=dict)

    def files(self) -> dict[str, tuple[Path, str]]:
        out: dict[str, tuple[Path, str]] = {}
        for skill in self.skills:
            out.update(skill.files)
        return out

    def cleanup(self) -> None:
        if self.staging is not None:
            shutil.rmtree(self.staging, ignore_errors=True)
            self.staging = None


@dataclass
class _Package:
    source: str  # what the user (or a parent manifest) named, credentials removed
    ref: Any  # DependencyReference
    root: Path | None = None
    label: str = ""  # store.display_source(source), computed once: the only text shown
    # Every manifest edge that declared this package, with its skills:/targets:.
    edges: list = field(default_factory=list)

    def __post_init__(self) -> None:
        from .store import display_source

        self.label = display_source(self.source)


# -- team install ------------------------------------------------------------------


def team_lockfile(project: Path):
    """The team lockfile when this checkout has a current team install, else refuse."""
    from ..core.remediation import PROFILE_TEAM_INSTALL
    from ..core.scope import manifest_file
    from ..deps.lockfile import LockFile, get_lockfile_path
    from ..drift import detect_ref_change, locked_copy_is_stale
    from ..models.apm_package import APMPackage

    hint = PROFILE_TEAM_INSTALL.sentence()
    manifest = manifest_file(project)
    if not manifest.is_file():
        raise ProfileError(f"No apm.yml in {project}. Personal skills need a team project.")
    try:
        lock = LockFile.read(get_lockfile_path(project))
    except Exception as exc:
        raise ProfileError(f"The team lockfile cannot be read ({exc}). {hint}") from exc
    if lock is None:
        raise ProfileError(f"No current team install: apm.lock.yaml is missing. {hint}")
    try:
        declared = APMPackage.from_apm_yml(manifest).get_all_apm_dependencies()
    except Exception as exc:
        raise ProfileError(f"apm.yml cannot be read ({exc}).") from exc
    missing = [
        d.get_unique_key()
        for d in declared
        if d.get_unique_key() not in lock.dependencies
        or detect_ref_change(d, lock.dependencies[d.get_unique_key()])
    ]
    modules = project / "apm_modules"
    for key, dep in lock.dependencies.items():
        if key == ".":
            continue
        try:
            path = dep.to_dependency_ref().get_install_path(modules)
        except (ValueError, OSError):
            missing.append(key)
            continue
        if not path.is_dir() or locked_copy_is_stale(dep, path, lock):
            missing.append(key)
    if missing:
        raise ProfileError(
            "No current team install: "
            f"{', '.join(sorted(set(missing)))} not installed as locked. {hint}"
        )
    return lock


# -- sources -----------------------------------------------------------------------


def _parse(source: str, base: Path | None, ref=None) -> _Package:
    from ..models.dependency.reference import DependencyReference

    if ref is None:
        try:
            ref = DependencyReference.parse(source)
        except ValueError as exc:
            from ..utils.credential_rendering import redact_source_echo

            raise ProfileError(
                redact_source_echo(f"Invalid package source '{source}': {exc}", source)
            ) from exc
    from .store import strip_userinfo

    source = strip_userinfo(source)  # the label is recorded: no credentials, ref kept
    root = None
    if ref.is_local:
        local = Path(os.path.expanduser(ref.local_path or source))
        if not local.is_absolute():
            local = (base or Path.cwd()) / local
        root = Path(os.path.abspath(local))
    return _Package(source=source, ref=ref, root=root)


def _identity(pkg: _Package) -> str:
    if pkg.root is not None:
        return "local:" + os.path.normcase(str(pkg.root))
    return pkg.ref.get_identity() if hasattr(pkg.ref, "get_identity") else pkg.ref.repo_url


def _children(root: Path) -> list:
    """The parsed dependency references a package declares (host and provider kept)."""
    from ..core.scope import manifest_file
    from ..models.apm_package import APMPackage

    manifest = manifest_file(root)
    if not manifest.is_file():
        return []
    try:
        package = APMPackage.from_apm_yml(manifest, create_config=False)
    except Exception as exc:
        raise ProfileError(f"Cannot read {manifest}: {exc}") from exc
    return list(package.get_apm_dependencies())


def _label(dep) -> str:
    if dep.is_local:
        return dep.local_path or ""
    text = dep.get_canonical_dependency_string()
    if dep.host:
        text = f"{dep.host}/{text}" if not text.startswith(f"{dep.host}/") else text
    return f"{text}#{dep.reference}" if dep.reference else text


def _project_policy(project: Path, logger):
    """The project's policy, discovered once (cache first) through the outcome owner.

    Reports, never advises, the escape hatch when the environment disables policy.
    """
    from ..policy.discovery import policy_disabled_by_env
    from ..policy.outcome_routing import resolve_trust_policy

    if policy_disabled_by_env():
        logger.policy_disabled("APM_POLICY_DISABLE=1")
        return None
    try:
        return resolve_trust_policy(project, logger=logger)
    except Exception as exc:
        if type(exc).__name__ == "PolicyViolationError":
            raise ProfileError(str(exc)) from exc
        raise


class _Policy:
    """Judges each package of a selection against the project's policy."""

    def __init__(self, project: Path, logger) -> None:
        self.logger = logger
        self.policy = _project_policy(project, logger)
        self.logger = logger

    def unpinned(self, packages: list[_Package]) -> list[str]:
        """``require_pinned_constraint`` findings on the selection's own declarations.

        The check install runs on direct dependencies (``_check_pinned_constraints``);
        judged before any fetch. ``warn`` reports through install's renderer.
        """
        from ..policy.policy_checks import _check_pinned_constraints
        from ..utils.credential_rendering import redact_source_echo

        if self.policy is None or self.policy.enforcement == "off" or not packages:
            return []
        check = _check_pinned_constraints([p.ref for p in packages], self.policy.dependencies)
        if check.passed:
            return []
        if self.policy.enforcement == "warn":
            from ..policy.install_preflight import emit_check_violations

            emit_check_violations(self.logger, check, severity="warn", source=None)
            return []
        found = []
        for detail in check.details:
            for pkg in packages:  # the finding repeats the ref: mask its values
                detail = redact_source_echo(detail, pkg.source)
            found.append(f"blocked by project policy ({check.name}): {detail}")
        return found

    def denial(self, pkg: _Package) -> str | None:
        from ..policy.matcher import check_dependency_allowed, dependency_policy_subject

        if self.policy is None or self.policy.enforcement == "off":
            return None
        allowed, reason = check_dependency_allowed(pkg.ref, self.policy.dependencies)
        if allowed:
            return None
        subject = dependency_policy_subject(pkg.ref)
        if self.policy.enforcement == "block":
            return f"{subject}: blocked by project policy ({reason})"
        return None


def _content_type_denials(policy: _Policy, packages: list[_Package]) -> list[str]:
    """Blocking ``manifest.content_types`` findings, from the check install runs.

    In ``warn`` mode the findings are reported the way install reports them
    (one policy warning per package) and the apply continues.
    """
    from ..policy.content_types_check import check_content_types
    from ..policy.install_preflight import emit_check_violations

    if policy.policy is None or policy.policy.enforcement not in ("block", "warn"):
        return []
    roots: dict[str, tuple[Path, ...]] = {}
    for pkg in packages:  # two packages can share a label: judge every root
        if pkg.root is not None:
            roots[pkg.label] = (*roots.get(pkg.label, ()), pkg.root)
    check = check_content_types(roots, policy.policy.manifest)
    if check.passed:
        return []
    if policy.policy.enforcement == "warn":
        emit_check_violations(policy.logger, check, severity="warn", source=None)
        return []
    return [f"blocked by project policy: {d}" for d in check.details]


def _not_skills(packages: list[_Package]) -> list[str]:
    """Personal profiles deploy skills only (1.0): any other primitive or MCP server refuses.

    The kinds come from the owner ``manifest.content_types`` judges by
    (:func:`package_content_kinds`), so both name a package's content alike.
    """
    from ..core.scope import manifest_file
    from ..models.apm_package import APMPackage
    from ..policy.content_types_check import package_content_kinds

    problems: list[str] = []
    for pkg in packages:
        if pkg.root is None:
            continue
        kinds = sorted(package_content_kinds(pkg.root) - {"skill"})
        manifest = manifest_file(pkg.root)
        if manifest.is_file():
            try:
                if APMPackage.from_apm_yml(manifest, create_config=False).get_mcp_dependencies():
                    kinds.append("MCP server")
            except Exception:
                pass  # an unreadable manifest is refused where its dependencies are read
        if kinds:
            problems.append(
                f"{pkg.label}: ships {', '.join(kinds)}; personal profiles deploy skills only"
            )
    return problems


def _fetch(pkg: _Package, staging: Path, index: int) -> Path:
    from ..deps.github_downloader import GitHubPackageDownloader

    target = pkg.ref.get_install_path(staging / f"pkg-{index}")
    try:
        GitHubPackageDownloader().download_package(pkg.ref, target)
    except Exception as exc:
        from ..utils.credential_rendering import redact_source_echo

        raise ProfileError(
            redact_source_echo(f"Cannot fetch {pkg.label}: {exc}", pkg.source)
        ) from exc
    return target


def resolve_tree(
    sources: Iterable[str], project: Path, policy: _Policy, problems: list[str]
) -> tuple[list[_Package], Path | None]:
    """Every package of the selection's dependency tree, pinned and allowed.

    Pins and policy are judged before any fetch; a problem stops fetching. The
    staging folder is removed here unless this returns normally.
    """
    staging: list[Path] = []
    try:
        order = _walk_tree(sources, policy, problems, staging)
    except BaseException:
        for folder in staging:
            shutil.rmtree(folder, ignore_errors=True)
        raise
    return order, (staging[0] if staging else None)


def _repository(pkg: _Package) -> str | None:
    """The host-qualified repository of a remote package (subpackages share it)."""
    if pkg.root is not None:
        return None
    # The dependency identity keeps the host's effective port and casing rules;
    # only the virtual subpath is dropped, so subpackages share their repository.
    identity = pkg.ref.get_identity()
    subpath = pkg.ref.virtual_path if pkg.ref.is_virtual else None
    if subpath and identity.endswith("/" + subpath):
        identity = identity[: -len(subpath) - 1]
    return identity


def _seen_before(
    pkg: _Package,
    key: str,
    seen: dict[str, _Package],
    refs: dict[str, str | None],
    problems: list[str],
) -> bool:
    repository = _repository(pkg)
    if repository is not None:
        earlier_ref = refs.setdefault(repository, pkg.ref.reference)
        if earlier_ref != pkg.ref.reference:
            from ..utils.credential_rendering import display_ref

            problems.append(
                f"{pkg.label}: conflicting versions '{display_ref(earlier_ref)}' and "
                f"'{display_ref(pkg.ref.reference)}' of one repository"
            )
            return True
    return key in seen


def _walk_tree(
    sources: Iterable[str], policy: _Policy, problems: list[str], staging: list[Path]
) -> list[_Package]:
    queue: list[tuple[str, Path | None, Any, tuple[str, ...]]] = [
        (source, None, None, ()) for source in sources
    ]
    problems.extend(policy.unpinned([_parse(source, None, None) for source in sources]))
    seen: dict[str, _Package] = {}
    refs: dict[str, str | None] = {}
    order: list[_Package] = []
    while queue:
        source, base, ref, chain = queue.pop(0)
        pkg = _parse(source, base, ref)
        key = _identity(pkg)
        edge = _edge(ref, chain)
        if _seen_before(pkg, key, seen, refs, problems):
            if key in seen:
                seen[key].edges.append(edge)
            continue
        pkg.edges.append(edge)
        if pkg.root is None and not pkg.ref.reference:
            problems.append(f"{pkg.label}: not pinned; add '#<tag or commit>' to the source")
        seen[key] = pkg
        if len(seen) > MAX_PACKAGES:
            raise ProfileError(f"The selection has more than {MAX_PACKAGES} packages.")
        denial = policy.denial(pkg)
        if denial:
            problems.append(denial)
        order.append(pkg)
        if problems:
            continue
        remote = pkg.root is None
        if remote:
            if not staging:
                staging.append(Path(tempfile.mkdtemp(prefix="apm-personal-")))
            pkg.root = _fetch(pkg, staging[0], len(order))
        if not pkg.root.is_dir():
            problems.append(f"{pkg.label}: no such package folder ({pkg.root})")
            continue
        children = _children(pkg.root)
        from .store import display_source

        local = [display_source(_label(dep)) for dep in children if dep.is_local]
        if remote and local:
            # A fetched package never reaches into this machine's folders.
            problems.append(
                f"{pkg.label}: a remote package declares local path dependencies {local}"
            )
            continue
        queue.extend((_label(dep), pkg.root, dep, (*chain, pkg.label)) for dep in children)
    return order


def _edge(ref: Any, chain: tuple[str, ...]):
    """The selection one declaring manifest places on a package (a source: unrestricted)."""
    from ..models.dependency.subsets import EdgeSelection

    if ref is None:
        return EdgeSelection(parent_chain=(), skill_subset=None, target_subset=None)
    return EdgeSelection.from_dependency(ref, chain)


def _kept_by_exclusion(pkg: _Package, node: Any, problems: list[str]) -> frozenset[str] | None:
    """The skills a ``skills: {exclude}`` keeps, or ``None`` when the node is not an exclusion."""
    if node.mode != "exclude":
        return None
    from types import SimpleNamespace

    from ..install.skill_exclusion import SkillExclusionError, kept_skills
    from ..models.validation import detect_package_type

    try:
        package_type, _plugin = detect_package_type(pkg.root)
        info = SimpleNamespace(install_path=pkg.root, package_type=package_type)
        return frozenset(kept_skills(pkg.label, node.skill_exclude, info))
    except SkillExclusionError as exc:
        problems.append(str(exc))
    except (OSError, ValueError) as exc:
        problems.append(f"{pkg.label}: cannot read its skills ({exc})")
    return frozenset()


def _selected_roots(
    pkg: _Package,
    skills: list[tuple[str, Path]],
    roots: list[tuple[str, str]],
    problems: list[str],
) -> dict[Path, list[tuple[str, str]]]:
    """The skills roots each skill of *pkg* deploys to under its declared selections.

    The team's owners decide: :func:`merge_edge_selections` merges every
    declaring edge's ``skills:`` and ``targets:``, and :func:`paired_name_filter`
    names the skills each skills root receives, exactly as skill deployment does.
    A ``skills:`` list that matches none of the package's skills refuses.
    """
    from ..integration.skill_integrator import SkillIntegrator
    from ..models.dependency.subsets import (
        merge_edge_selections,
        paired_name_filter,
        skill_subset_filter_tokens,
        skill_subset_selects_all,
    )

    kept = _kept_by_exclusion(pkg, merge_edge_selections(pkg.edges), problems)
    if kept is not None:
        return {folder: list(roots) if folder.name in kept else [] for _name, folder in skills}
    pairing = merge_edge_selections(pkg.edges).pairing
    filtered = [(name, folder) for name, folder in skills if folder != pkg.root]
    available = frozenset(folder.name for _name, folder in filtered)
    native = any(folder == pkg.root for _name, folder in skills)
    for edge in () if native else pkg.edges:  # a native skill is never name-checked
        tokens = skill_subset_filter_tokens(edge.skill_subset)
        misses = SkillIntegrator._skill_filter_misses_available(
            tokens, available, selects_all=skill_subset_selects_all(edge.skill_subset)
        )
        if edge.skill_subset and misses:
            problems.append(
                f"{pkg.label}: skills: {list(edge.skill_subset)} declared by "
                f"{edge.declared_by()} matches no skill of the package"
            )
    sharing: dict[str, tuple[str, ...]] = {}
    for target, rel in roots:
        sharing[rel] = (*sharing.get(rel, ()), target)
    placed: dict[Path, list[tuple[str, str]]] = {}
    for _name, folder in skills:
        is_root = folder == pkg.root  # a native skill package deploys itself, unnamed
        chosen = []
        for target, rel in roots:
            names = paired_name_filter(None, pairing, sharing[rel])
            if names is not None and (not names or (not is_root and folder.name not in names)):
                continue  # this root's targets are not selected, or the skill is not named
            chosen.append((target, rel))
        placed[folder] = chosen
    return placed


# -- skills and destinations -------------------------------------------------------


def _skills_of(pkg: _Package, problems: list[str]) -> list[tuple[str, Path]]:
    """``(deployed name, source folder)`` of every skill an install of *pkg* deploys."""
    from ..integration.skill_discovery import (
        package_skills,
        resolved_skill_paths,
        selection_ambiguities,
        walks_package,
    )
    from ..integration.skill_integrator import SkillIntegrator
    from ..models.dependency.subsets import merge_edge_selections
    from ..models.validation import PackageType, detect_package_type
    from ..utils.diagnostics import printable_ascii_text
    from ..utils.path_security import has_symlink_component

    root = pkg.root
    try:
        if (root / "SKILL.md").is_file():
            found = package_skills(root)  # a native skill deploys itself
            paths = {skill.name: root / skill.subpath for skill in found.skills}
        else:
            package_type, _plugin = detect_package_type(root)
            if package_type is PackageType.SKILL_BUNDLE and walks_package(root):
                # A walked bundle resolves its sources through the selection, as
                # install does: a path selector picks that member of a same-name set.
                node = merge_edge_selections(pkg.edges)
                subset = None if node.mode == "exclude" else node.skill_subset
                ambiguous = selection_ambiguities(root, subset)
                for same in ambiguous:  # resolving would keep one of them silently
                    shown = ", ".join(printable_ascii_text(path) for path in same)
                    problems.append(
                        f"{pkg.label}: skills: selects more than one skill that deploys "
                        f"under one name ({shown}); keep one of these paths"
                    )
                if ambiguous:
                    return []
                paths = resolved_skill_paths(root, subset)
            else:
                paths = SkillIntegrator.skill_source_paths(root, package_type)
    except Exception as exc:
        problems.append(f"{pkg.label}: cannot read its skills ({exc})")
        return []
    skills: list[tuple[str, Path]] = []
    for name, path in sorted(paths.items()):
        if has_symlink_component(root, Path(path)):
            problems.append(f"skill '{name}': its folder is a link; links are refused")
            continue
        skills.append((name, Path(os.path.normpath(path))))
    return skills


def _source_files(
    name: str, folder: Path, problems: list[str], notes: list[str], bin_skip: str | None = None
) -> dict[Path, bytes]:
    """The content files of a skill folder and their bytes, read once and scanned.

    Links (and Windows junctions) are refused, VCS metadata is skipped, a
    package-root ``bin/`` follows *bin_skip* (the executables-policy owner's
    verdict) and is named when skipped, and blocking hidden-character
    findings refuse the skill.
    """
    from ..security.gate import ignore_non_content, is_vcs_metadata_name
    from ..utils.path_security import has_symlink_component

    files: list[Path] = []
    errors: list[OSError] = []
    for dirpath, dirnames, filenames in os.walk(folder, onerror=errors.append, followlinks=False):
        here = Path(dirpath)
        for entry in [*dirnames, *filenames]:
            if has_symlink_component(folder, here / entry):
                problems.append(f"skill '{name}': contains a link ({entry}); links are refused")
            if here == folder and is_vcs_metadata_name(entry):
                # A clone's own .git (dir or gitlink file): never read, followed or deployed.
                notes.append(f"skill '{name}': {entry} at the skill root not deployed")
            elif _git_control(entry):
                # Git honors these in a work tree; they could change what the
                # destination check proved (ignore rules, attributes, a repo).
                rel = (here / entry).relative_to(folder).as_posix()
                problems.append(f"skill '{name}': ships {rel}; Git control files are refused")
        skipped = set(ignore_non_content(dirpath, [*dirnames, *filenames]))
        if here == folder and bin_skip:
            # bin/ in any letter case: one folder on a case-insensitive volume.
            for entry in sorted(d for d in dirnames if d.casefold() == "bin"):
                skipped.add(entry)
                notes.append(f"skill '{name}': {entry}/ not deployed ({bin_skip})")
        for entry in dirnames:
            if entry not in skipped and "\\" in entry:
                rel = (here / entry).relative_to(folder).as_posix()
                problems.append(f"skill '{name}': {rel} has a backslash in its name; refused")
        dirnames[:] = [d for d in dirnames if d not in skipped and "\\" not in d]
        for entry in filenames:
            if entry in skipped:
                continue
            if "\\" in entry:
                # The record keeps POSIX paths; a backslash name would brick it.
                rel = (here / entry).relative_to(folder).as_posix()
                problems.append(f"skill '{name}': {rel} has a backslash in its name; refused")
                continue
            if not _regular(here / entry):
                rel = (here / entry).relative_to(folder).as_posix()
                problems.append(f"skill '{name}': {rel} is not a regular file")
                continue
            files.append(here / entry)
    for error in errors:
        problems.append(f"skill '{name}': cannot read {error.filename} ({error.strerror})")
    snapshot: dict[Path, bytes] = {}
    for path in sorted(files):
        try:
            snapshot[path] = read_snapshot(path)
        except OSError as exc:
            rel = path.relative_to(folder).as_posix()
            problems.append(f"skill '{name}': cannot read {rel} ({exc.strerror or exc})")
    _scan(name, folder, snapshot, problems)
    return snapshot


def _regular(path: Path) -> bool:
    """Whether *path* is a regular file (a FIFO, socket or device never is)."""
    import stat

    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


_GIT_CONTROL_FILES = frozenset({".gitignore", ".gitattributes", ".gitmodules"})


def _git_control(entry: str) -> bool:
    """A name Git honors inside a work tree, in any case: ignore, attribute and module files or .git."""
    from ..security.gate import is_vcs_metadata_name

    return entry.casefold() in _GIT_CONTROL_FILES or is_vcs_metadata_name(entry)


def _scan(name: str, folder: Path, snapshot: dict[Path, bytes], problems: list[str]) -> None:
    """Refuse a skill whose content the shared scanner blocks (hidden characters).

    The scan reads the snapshot that is hashed and published, never the path again;
    text is decoded as the scanner reads files (UTF-8, universal newlines).
    """
    from ..security.gate import BLOCK_POLICY, SecurityGate

    texts: dict[str, str] = {}
    for path, data in snapshot.items():
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue  # the file scanner skips undecodable (binary) files too
        texts[path.relative_to(folder).as_posix()] = text.replace("\r\n", "\n").replace("\r", "\n")
    verdict = SecurityGate.scan_texts(texts, policy=BLOCK_POLICY)
    if verdict.should_block:
        flagged = ", ".join(sorted(verdict.findings_by_file)) or "its files"
        problems.append(f"skill '{name}': blocked by the content scan ({flagged})")


def _bin_skip(pkg: _Package, policy: _Policy) -> str | None:
    """Why a package-root ``bin/`` is not deployed, from the install owners.

    Personal apply consults no approval, so ``bin/`` is never approved; an org
    ``bin_deploy`` rule that denies it is named first.
    """
    from ..install.plan_admission import bin_deploy_denial, resolve_bin_skip

    if policy.policy is not None:
        denial = bin_deploy_denial(pkg.ref, policy.policy)
        if denial:
            return f"denied by project policy {denial}"
    skip, reason = resolve_bin_skip(False, None, non_interactive=True)
    return f"executables are {reason.replace('_', ' ')} for personal skills" if skip else None


def _skill_roots(project: Path, lock) -> list[tuple[str, str]]:
    """``(target, project-relative skills root)`` of every target this install deploys."""
    from ..integration.targets import resolve_audit_targets

    roots: list[tuple[str, str]] = []
    for profile in resolve_audit_targets(project, lockfile=lock):
        if "skills" not in profile.primitives:
            continue
        path = Path(os.path.abspath(profile.skills_deploy_path(project)))
        try:
            rel = path.relative_to(project).as_posix()
        except ValueError:
            continue  # a skills root outside the checkout is never personal
        if (profile.name, rel) not in roots:
            roots.append((profile.name, rel))
    if not roots:
        raise ProfileError(
            "The team install deploys skills to no target in this checkout; "
            "nothing personal can be applied."
        )
    return roots


def team_skill_names(project: Path, lock) -> set[str]:
    """Skill folder names the team owns in any skills root (casefolded)."""
    from ..integration.skill_layout import recorded_deployed_paths, with_every_skill_layout
    from ..integration.targets import KNOWN_TARGETS
    from .store import claim_key

    roots = set()
    for profile in with_every_skill_layout(KNOWN_TARGETS.values()):
        if "skills" in profile.primitives:
            roots.add(claim_key(profile.skills_rel_root) + "/")
    names: set[str] = set()
    for claim in recorded_deployed_paths(lock):
        key = claim_key(claim)  # the spelling reset and cleanup match on
        for root in roots:
            if key.startswith(root):
                names.add(key[len(root) :].split("/", 1)[0])
    local = project / ".apm" / "skills"
    if local.is_dir():
        names.update(child.name.casefold() for child in local.iterdir())
    return names


def _git(project: Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    from ..utils.git_env import get_git_executable

    return subprocess.run(
        (get_git_executable(), "-C", str(project), *args),
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )


def _ignored(project: Path, paths: list[str]) -> set[str]:
    if not paths:
        return set()
    result = _git(project, "check-ignore", "--stdin", "-z", stdin="\0".join(paths) + "\0")
    if result.returncode not in (0, 1):
        raise ProfileError(f"git check-ignore failed: {result.stderr.strip()}")
    return {p for p in result.stdout.split("\0") if p}


def _tracked(project: Path, rel_dir: str) -> list[str]:
    result = _git(project, "ls-files", "-z", "--", rel_dir)
    if result.returncode != 0:
        raise ProfileError(f"git ls-files failed: {result.stderr.strip()}")
    return [p for p in result.stdout.split("\0") if p]


def _has_symlink_component(project: Path, rel: str) -> bool:
    from ..utils.path_security import has_symlink_component

    return has_symlink_component(project, project / rel)


def own_unchanged_copy(
    project: Path, rel_dir: str, profile: str, record: Record, seen: dict | None = None
) -> bool:
    """Whether *rel_dir* holds only files *profile* recorded, each unchanged, and no link.

    *seen* collects each file's identity as judged; a file that changes while it
    is read is not proven unchanged.
    """
    from ..utils.atomic_io import lstat_identity
    from ..utils.path_security import has_symlink_component

    applied = record.profiles.get(profile)
    folder = project / rel_dir
    if applied is None or has_symlink_component(project, folder):
        return False
    errors: list[OSError] = []
    for dirpath, dirnames, filenames in os.walk(folder, onerror=errors.append, followlinks=False):
        if any(has_symlink_component(project, Path(dirpath) / d) for d in dirnames):
            return False
        for name in filenames:
            path = Path(dirpath) / name
            rel = path.relative_to(project).as_posix()
            try:
                before = lstat_identity(path)
                digest = file_digest(path)
                if before is None or lstat_identity(path) != before:
                    return False
            except OSError:
                return False
            if path.is_symlink() or not applied.unchanged(rel, digest):
                return False
            if seen is not None:
                seen[rel] = before
    # A folder that could not be listed completely is not proven unchanged.
    return not errors


def _check_destination(
    project: Path,
    rel_dir: str,
    plan_profile: str,
    record: Record,
    problems: list[str],
    seen: dict,
) -> None:
    if _has_symlink_component(project, rel_dir):
        problems.append(f"{rel_dir}: the destination crosses a link; links are refused")
        return
    tracked = _tracked(project, rel_dir)
    if tracked:
        problems.append(f"{rel_dir}: holds files tracked by Git ({tracked[0]})")
        return
    if os.path.lexists(project / rel_dir):
        others = sorted(
            name
            for name, applied in record.profiles.items()
            if name != plan_profile
            and rel_dir in {d for s in applied.skills.values() for d in s.dirs}
        )
        if others:
            problems.append(f"{rel_dir}: already applied by profile '{others[0]}'")
        elif not own_unchanged_copy(project, rel_dir, plan_profile, record, seen):
            problems.append(f"{rel_dir}: already exists and is not this profile's unchanged copy")


def _baseline(project: Path, paths: list[str], seen: dict[str, tuple]) -> dict:
    """Each planned path's judged identity; a same-file spelling alias counts as judged."""
    from ..utils.paths import SpellingAliasIndex

    spellings = SpellingAliasIndex(seen)
    out: dict[str, tuple | None] = {}
    for rel in paths:
        alias = rel if rel in seen else spellings.alias(rel, project)
        out[rel] = seen.get(alias) if alias is not None else None
    return out


def _check_file_shape(project: Path, rel: str, problems: list[str]) -> None:
    """Every parent of a planned file is a folder (or absent) and the file is not a folder."""
    parts = rel.split("/")
    current = project
    for part in parts[:-1]:
        current = current / part
        if os.path.lexists(current) and not current.is_dir():
            problems.append(f"{rel}: '{current.relative_to(project).as_posix()}' is not a folder")
            return
    if (project / rel).is_dir():
        problems.append(f"{rel}: a folder is in the way")


def _place(
    skills: list[tuple[str, Path, str, list[tuple[str, str]]]], problems: list[str]
) -> list[PlannedSkill]:
    from ..integration.skill_integrator import validate_skill_name

    by_name: dict[str, list[tuple[str, Path, str, list[tuple[str, str]]]]] = {}
    for name, folder, source, roots in skills:
        by_name.setdefault(name.casefold(), []).append((name, folder, source, roots))
    planned: list[PlannedSkill] = []
    for key in sorted(by_name):
        entries = by_name[key]
        if len(entries) > 1:
            from .store import display_source

            sources = " and ".join(sorted({display_source(e[2]) for e in entries}))
            problems.append(
                f"skill '{entries[0][0]}': provided by more than one package ({sources})"
            )
            continue
        name, folder, source, roots = entries[0]
        valid, why = validate_skill_name(name)
        if not valid:
            problems.append(f"skill '{name}': {why}")
            continue
        dirs: dict[str, list[str]] = {}
        for target, root in roots:
            dirs.setdefault(f"{root}/{name}", []).append(target)
        planned.append(PlannedSkill(name, source, folder, dirs))
    return planned


def plan_apply(checkout: Checkout, saved: SavedProfile, record: Record, logger) -> Plan:
    """The full plan of applying *saved* here, or :class:`ProfileError` naming every problem."""
    project = checkout.project
    lock = team_lockfile(project)
    roots = _skill_roots(project, lock)
    problems: list[str] = []
    policy = _Policy(project, logger)
    packages, staging = resolve_tree(saved.sources, project, policy, problems)
    plan = Plan(profile=saved.name, checkout=checkout, skills=[], notes=[], staging=staging)
    try:
        _fill(plan, packages, roots, lock, record, problems, policy)
    except BaseException:
        plan.cleanup()
        raise
    if problems:
        plan.cleanup()
        raise ProfileError(
            f"Refused to apply profile '{saved.name}'; nothing was written:\n"
            + "\n".join(f"  - {p}" for p in dict.fromkeys(problems))
        )
    return plan


def _fill(
    plan: Plan,
    packages: list[_Package],
    roots: list[tuple[str, str]],
    lock,
    record: Record,
    problems: list[str],
    policy: _Policy,
) -> None:
    project = plan.checkout.project
    if problems:
        return
    problems.extend(_content_type_denials(policy, packages))
    problems.extend(_not_skills(packages))
    if problems:
        return
    bin_skips: dict[Path, str | None] = {}
    found: list[tuple[str, Path, str]] = []
    for pkg in packages:
        decision = _bin_skip(pkg, policy)
        skills = _skills_of(pkg, problems)
        placed = _selected_roots(pkg, skills, roots, problems)
        for name, folder in skills:
            if not placed[folder]:
                continue  # its selections send it to no target of this checkout
            found.append((name, folder, pkg.source, placed[folder]))
            # Each skill folder carries its package's executables decision.
            bin_skips[Path(os.path.normpath(folder))] = decision
    plan.skills = _place(found, problems)
    team = team_skill_names(project, lock)
    for skill in plan.skills:
        if skill.name.casefold() in team:
            problems.append(f"skill '{skill.name}': would shadow a team skill of the same name")
    if problems:
        return
    paths: list[str] = []
    seen: dict[str, tuple] = {}
    for skill in plan.skills:
        sources = _source_files(
            skill.name, skill.source_dir, problems, plan.notes, bin_skips.get(skill.source_dir)
        )
        for rel_dir in skill.dirs:
            _check_destination(project, rel_dir, plan.profile, record, problems, seen)
            for src, data in sources.items():
                rel = f"{rel_dir}/{src.relative_to(skill.source_dir).as_posix()}"
                skill.files[rel] = (src, bytes_digest(data))
                plan.snapshots[src] = data
                paths.append(rel)
    plan.baseline = _baseline(project, paths, seen)
    for rel in paths:
        _check_file_shape(project, rel, problems)
    ignored = _ignored(project, paths)
    unignored = [rel for rel in paths if rel not in ignored]
    for skill in plan.skills:
        for rel_dir in skill.dirs:
            hit = next((rel for rel in unignored if rel.startswith(rel_dir + "/")), None)
            if hit is not None:
                problems.append(f"{rel_dir}: not ignored by Git ({hit})")
    previous = record.profiles.get(plan.profile)
    if previous is not None:
        dropped = sorted(set(previous.skills) - {s.name for s in plan.skills})
        if dropped:
            from ..core.remediation import PROFILE_RESET_FIRST

            problems.append(
                f"profile '{plan.profile}' is applied here with skills no longer selected "
                f"({', '.join(dropped)}). " + PROFILE_RESET_FIRST.bind(name=plan.profile).sentence()
            )


__all__ = ["Plan", "PlannedSkill", "own_unchanged_copy", "plan_apply", "team_lockfile"]
