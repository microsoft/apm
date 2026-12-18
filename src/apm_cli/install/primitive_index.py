"""Read-only index of the primitives one package tree deploys (#6331).

``apm update`` compares two of these, the package copy it replaces and the
copy resolve fetched, to list the primitives a bump adds, removes and changes.
Each primitive kind is found through its integrator's own discovery, so the
index can never name a file the deploy would not. Reading never follows a
link: a linked file is indexed by its link text, a linked folder member is
skipped, and nothing outside the package root is read.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from types import SimpleNamespace

from apm_cli.utils.path_security import PathTraversalError, ensure_path_within, read_regular_file
from apm_cli.utils.paths import portable_relpath

# Kind -> the plural label the update plan prints, in `apm list` section order.
KIND_LABELS: dict[str, str] = {
    "skill": "skills",
    "agent": "agents",
    "instruction": "instructions",
    "prompt": "prompts",
    "hook": "hooks",
    "mcp": "MCP servers",
}

PrimitiveIndex = dict[tuple[str, str], str]


def _strip(name: str, *suffixes: str) -> str:
    for suffix in suffixes:
        if name.endswith(suffix) and name != suffix:
            return name[: -len(suffix)]
    return name


def _file_digest(root: Path, path: Path) -> str | None:
    """sha256 over the package-relative path and its bytes; a link hashes its text."""
    try:
        ensure_path_within(path.parent, root)
        relative = path.relative_to(root).as_posix().encode("utf-8")
        from apm_cli.utils.sealed_probe import verified_bytes

        # The seal is asked first (#6704): a sealed member swapped for a link is
        # refused, never indexed by its link text.
        payload = verified_bytes(path)
        if payload is None and path.is_symlink():
            payload = b"link:" + str(path.readlink()).encode("utf-8")
        if payload is None:
            payload = read_regular_file(path)  # non-blocking: a FIFO is refused, never waited on
    except (OSError, ValueError, PathTraversalError):
        return None
    return hashlib.sha256(relative + b"\0" + payload).hexdigest()


def _folder_digest(root: Path, folder: Path) -> str | None:
    from apm_cli.utils.content_hash import compute_package_hash

    try:
        ensure_path_within(folder, root)
        if folder.is_symlink():
            return _file_digest(root, folder)
        return compute_package_hash(folder, framed=True)
    except (OSError, ValueError, PathTraversalError):
        return None


def _native_skill(root: Path, name: str) -> PrimitiveIndex:
    """A root ``SKILL.md`` deploys itself without ``.apm/``; its ``.apm/skills`` children
    are promoted as their own skills (``SkillIntegrator._integrate_native_skill``)."""
    from apm_cli.integration.skill_bundle_routes import promoted_skill_name
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.utils.content_hash import compute_package_hash

    found: PrimitiveIndex = {}
    apm_dir = root / ".apm"
    # The parent copy leaves .apm/ out; compute_package_hash excludes exact file paths.
    excluded = (
        {portable_relpath(path, root) for path in apm_dir.rglob("*")}
        if apm_dir.is_dir() and not apm_dir.is_symlink()
        else set()
    )
    with contextlib.suppress(OSError, ValueError):
        found[("skill", name)] = compute_package_hash(root, exclude=excluded, framed=True)
    children = apm_dir / "skills"
    if children.exists() and not _contained(root, children):
        _refuse_outward(name, ".apm/skills")
        return found
    for child in sorted(SkillIntegrator._skill_names_in_directory(children)):
        digest = _folder_digest(root, children / child)
        if digest:
            found[("skill", promoted_skill_name(child))] = digest
    from apm_cli.deps.plugin_parser import receipt_skill_children

    # A normalized plugin's receipt children deploy too, the receipt's source winning
    # over a same-name mirror, as deployment selects them (#5838).
    for child, source in receipt_skill_children(root).items():
        digest = _folder_digest(root, source) if (source / "SKILL.md").is_file() else None
        if digest:
            found[("skill", promoted_skill_name(child))] = digest
    return found


def _skills(
    root: Path,
    name: str,
    skill_subset: Iterable[object] | None,
    recorded_skill_paths: Mapping[str, str] | None,
) -> PrimitiveIndex:
    """The skills *root* deploys under *skill_subset*, routed as deployment routes them."""
    from apm_cli.integration.skill_discovery import (
        SkillReplayError,
        resolved_skill_paths,
        walks_package,
    )
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.models.dependency.subsets import skill_subset_filter_tokens
    from apm_cli.models.validation import PackageType, detect_package_type

    if (root / "SKILL.md").is_file():
        # Deployment ignores a selection for a native skill: the root and every child deploy.
        return _native_skill(root, name)
    # The package type routes skill discovery: a skill repository's bundle
    # (.claude/skills/<x>, a nested container) and a plugin's normalized skills.
    package_type, _ = detect_package_type(root)
    if package_type is PackageType.SKILL_BUNDLE and walks_package(root):
        # A walked bundle resolves the selection itself (a shadowed or internal
        # copy it names), from the set the lock row recorded when it applies.
        recorded = SimpleNamespace(
            locked_skill_paths=None if recorded_skill_paths is None else dict(recorded_skill_paths)
        )
        try:
            paths = resolved_skill_paths(root, list(skill_subset or ()) or None, recorded)
        except SkillReplayError:
            paths = {}
    else:
        tokens = skill_subset_filter_tokens(skill_subset)
        paths = {
            skill: folder
            for skill, folder in SkillIntegrator.skill_source_paths(root, package_type).items()
            if tokens is None or skill in tokens
        }
    found: PrimitiveIndex = {}
    for skill, folder in sorted(paths.items()):
        digest = _folder_digest(root, folder)
        if digest:
            found[("skill", skill)] = digest
    return found


def _agent_files(root: Path, name: str) -> list[Path]:
    """The agents *root* deploys, never reading through ``.apm/agents`` out of the package.

    Agent discovery classifies each candidate by reading it, with
    ``.apm/agents`` as its containment root, so a linked folder pointing out
    of the package is refused here first (one realpath) and only the
    root-level agents are listed.
    """
    from apm_cli.integration.agent_integrator import AgentIntegrator

    integrator = AgentIntegrator()
    folder = root / ".apm" / "agents"
    try:
        if folder.exists():
            ensure_path_within(folder, root)
    except (OSError, ValueError, PathTraversalError):
        from apm_cli.install.primitive_classification import (
            PrimitiveKind,
            classify_agent_source_file,
        )

        _refuse_outward(name, ".apm/agents")
        return [
            path
            for path in integrator.find_files_by_glob(root, "*.agent.md")
            if classify_agent_source_file(path, root).kind is PrimitiveKind.AGENT
        ]
    return integrator.find_agent_files(root)


def _refuse_outward(name: str, folder: str, consequence: str | None = None) -> None:
    from apm_cli.core.command_logger import library_logger

    # Both copies of one package are indexed: one line per package per command.
    consequence = consequence or f"its {folder.rsplit('/', 1)[-1]} are not read or listed"
    library_logger().warning_once(
        f"{name}: {folder} points outside the package; {consequence}",
        symbol="warning",
    )


def _lexical_relpath(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.name


def _contained(root: Path, path: Path) -> bool:
    try:
        ensure_path_within(path, root)
    except (OSError, ValueError, PathTraversalError):
        return False
    return True


def _hooks(root: Path, name: str) -> PrimitiveIndex:
    """Each hook descriptor with the scripts and bundle files it deploys (#6331).

    The hook selection owner parses each descriptor to find what it deploys,
    so a hook folder linked out of the package is refused first; a governing
    ``package.json`` linked out of it is refused once per package.
    """
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.integration.targets import KNOWN_TARGETS

    descriptors: list[Path] = []
    for path in sorted(HookIntegrator().find_hook_files(root)):
        if _contained(root, path.parent):
            descriptors.append(path)
        else:
            _refuse_outward(name, portable_relpath(path.parent, root))
    found: PrimitiveIndex = {}
    outward: set[str] = set()
    for descriptor in descriptors:
        selection = HookIntegrator.select_deployable_hook_sources(
            root, tuple(KNOWN_TARGETS), hook_files=[descriptor]
        )
        deployed = sorted(selection.files - {descriptor})
        parts = [_file_digest(root, descriptor)]
        parts += [_file_digest(root, f) for f in deployed]
        parts += _module_types(root, descriptor, deployed, outward)
        if parts[0] is not None and None not in parts:
            joined = "\0".join(part for part in parts if part is not None)
            found[("hook", _strip(descriptor.name, ".json"))] = hashlib.sha256(
                joined.encode("utf-8")
            ).hexdigest()
    for metadata in sorted(outward):
        _refuse_outward(name, metadata, "it is not read for the hook module type")
    return found


def _module_types(
    root: Path, descriptor: Path, deployed: list[Path], outward: set[str]
) -> list[str]:
    """The Node module type each deployed hook root runs under (its governing ``package.json``).

    The hook owner writes that type into the deployed sidecar, so a
    ``commonjs`` to ``module`` switch changes the hook even when no deployed
    byte does. A ``package.json`` resolving outside the package is never read
    (the owner counts it absent); its relative path is collected in *outward*.
    """
    from apm_cli.integration.hook_bundle import (
        _hook_module_type,
        _hook_source_root,
        governing_package_json,
    )

    roots = sorted(
        {_hook_source_root(root, descriptor.parent, path) for path in deployed},
    )
    types = []
    for hook_root in roots:
        if not _contained(root, hook_root):
            continue
        metadata = governing_package_json(root, hook_root)
        if metadata is not None and not _contained(root, metadata):
            # Named lexically: resolving the link would print where it points.
            outward.add(_lexical_relpath(metadata, root))
        types.append(f"{portable_relpath(hook_root, root)}={_hook_module_type(root, hook_root)}")
    return types


def _files(root: Path, name: str) -> PrimitiveIndex:
    from apm_cli.integration.instruction_integrator import InstructionIntegrator
    from apm_cli.integration.prompt_integrator import PromptIntegrator

    sources = (
        ("agent", _agent_files(root, name), (".agent.md", ".md")),
        (
            "instruction",
            InstructionIntegrator().find_instruction_files(root),
            (".instructions.md",),
        ),
        ("prompt", PromptIntegrator().find_prompt_files(root), (".prompt.md",)),
    )
    found: PrimitiveIndex = {}
    for kind, paths, suffixes in sources:
        for path in sorted(paths):
            digest = _file_digest(root, Path(path))
            if digest:
                found[(kind, _strip(Path(path).name, *suffixes))] = digest
    return {**found, **_hooks(root, name)}


def _mcp_servers(root: Path) -> PrimitiveIndex:
    from apm_cli.core.scope import manifest_file
    from apm_cli.utils.yaml_io import load_yaml

    manifest = manifest_file(root)
    if manifest.is_symlink() or not manifest.is_file():
        return {}
    try:
        data = load_yaml(manifest) or {}
    except Exception:
        return {}
    entries = ((data.get("dependencies") or {}) if isinstance(data, dict) else {}).get("mcp")
    found: PrimitiveIndex = {}
    for entry in entries if isinstance(entries, list) else ():
        name = entry if isinstance(entry, str) else (entry or {}).get("name")
        if isinstance(name, str) and name:
            canonical = json.dumps(entry, sort_keys=True, default=str).encode("utf-8")
            found[("mcp", name)] = hashlib.sha256(canonical).hexdigest()
    return found


def package_primitive_index(
    package_path: Path,
    name: str,
    skill_subset: Iterable[object] | None = None,
    recorded_skill_paths: Mapping[str, str] | None = None,
) -> PrimitiveIndex:
    """Return ``{(kind, name): digest}`` for every primitive *package_path* deploys.

    *name* names a package that is itself one skill (a root ``SKILL.md``).
    *skill_subset* is the dependency's ``skills:`` selection; the selection
    owner decides which skills it keeps (``["*"]`` and source-relative names).
    """
    root = Path(package_path)
    if root.is_symlink() or not root.is_dir():
        return {}
    skills = _skills(root, name, skill_subset, recorded_skill_paths)
    return {**skills, **_files(root, name), **_mcp_servers(root)}
