"""Catalog-derived ownership checks for root context compilation outputs."""

from __future__ import annotations

import copy
import errno
import io
import os
from collections.abc import Callable, MutableSequence, MutableSet
from pathlib import Path

from apm_cli.core.remediation import ROOT_CONTEXT_HAND_AUTHORED
from apm_cli.core.target_detection import get_dedup_rules_dir
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.primitives.models import Instruction, PrimitiveCollection
from apm_cli.utils.path_security import PathTraversalError, ensure_path_within, open_regular_file
from apm_cli.utils.paths import portable_relpath

from .build_id import has_valid_build_id
from .claude_formatter import CLAUDE_HEADER
from .constants import (
    AGENTS_MD_GENERATED_MARKER,
    DISTRIBUTED_AGENTS_MD_GENERATED_MARKER,
    GEMINI_MD_GENERATED_MARKER,
    decode_utf8_prefix,
    has_generated_marker_header,
)

_AGENTS_ROOT_GENERATED_MARKERS = (
    AGENTS_MD_GENERATED_MARKER,
    DISTRIBUTED_AGENTS_MD_GENERATED_MARKER,
)
_ROOT_CONTEXT_BY_COMPILE_FAMILY = {
    "agents": ("AGENTS.md", _AGENTS_ROOT_GENERATED_MARKERS),
    "claude": ("CLAUDE.md", (CLAUDE_HEADER,)),
    "gemini": ("GEMINI.md", (GEMINI_MD_GENERATED_MARKER,)),
    "vscode": ("AGENTS.md", _AGENTS_ROOT_GENERATED_MARKERS),
}


def _get_deployed_instruction_filenames(
    rules_dir: Path,
    base_dir: Path,
    warn_fn: Callable[[str], None],
    expected_filenames: set[str] | None = None,
) -> set[str]:
    """Return safely contained deployed rule names from a target rules directory."""
    if not rules_dir.is_dir():
        return set()
    try:
        ensure_path_within(rules_dir, base_dir)
    except PathTraversalError:
        warn_fn(f"{rules_dir} is a symlink outside the project root -- ignoring")
        return set()
    candidates = (
        (rules_dir / name for name in expected_filenames)
        if expected_filenames is not None
        else rules_dir.glob("*.md")
    )
    deployed: set[str] = set()
    for candidate in candidates:
        if not candidate.is_file():
            continue
        try:
            ensure_path_within(candidate, base_dir)
        except PathTraversalError:
            warn_fn(f"{candidate} is a symlink outside the project root -- ignoring")
            continue
        deployed.add(candidate.name)
    return deployed


def _instruction_rule_filename(target_key: str, instruction: Instruction) -> str | None:
    """Return the target-native filename for one instruction, when supported."""
    target_profile = KNOWN_TARGETS.get(target_key)
    if not target_profile or "instructions" not in target_profile.primitives:
        return None
    stem = instruction.file_path.name
    if stem.endswith(".instructions.md"):
        stem = stem[: -len(".instructions.md")]
    return f"{stem}{target_profile.primitives['instructions'].extension}"


def _build_expected_rule_filenames(
    target_key: str,
    primitives: PrimitiveCollection,
    instructions: list[Instruction] | None = None,
) -> set[str]:
    """Return the native rule filenames used to decide root-context coverage.

    Args:
        target_key: Canonical target profile key.
        primitives: Collection whose instructions supply expected filenames.
        instructions: Optional subset replacing primitives.instructions when
            only selected instructions contribute expected filenames.
    """
    source_instructions = primitives.instructions if instructions is None else instructions
    return {
        filename
        for instruction in source_instructions
        if (filename := _instruction_rule_filename(target_key, instruction)) is not None
    }


# Where a harness reads an instruction file natively without APM deploying it.
_NATIVE_INSTRUCTION_DIRS = {"copilot": (".github", "instructions")}


def declared_rule_target(base_dir: Path, target_key: str) -> bool | None:
    """Whether apm.yml ``targets:`` declares *target_key* (None: nothing declared).

    ``None`` is a legacy project (no explicit declaration): its compile target comes
    from ``--target`` or folder detection, so install may never deliver rules there.
    """
    from apm_cli.core.scope import manifest_file
    from apm_cli.models.manifest_targets import read_manifest_target_declaration

    try:
        declaration = read_manifest_target_declaration(manifest_file(base_dir), lenient=True)
        if declaration is None or not declaration.explicit:
            return None
        return target_key in (declaration.restriction() or ())
    except Exception:
        return None


def compile_outside_declared_team(base_dir: Path, target: object) -> bool:
    """Whether *target* compiles for a harness apm.yml ``targets:`` does not declare (#6975).

    Such a compile serves your personal harness, so it never deletes team files.
    A legacy project (nothing declared) is the team's compile, as before.
    """
    from apm_cli.core.scope import manifest_file
    from apm_cli.core.target_catalog import get_target_capability
    from apm_cli.models.manifest_targets import read_manifest_target_declaration

    def family(name: str) -> str:
        try:
            return get_target_capability(name).compile_family or name
        except KeyError:
            return name

    try:
        declaration = read_manifest_target_declaration(manifest_file(base_dir), lenient=True)
        if declaration is None or not declaration.explicit:
            return False
        team = {family(name) for name in declaration.restriction() or ()}
    except Exception:
        return True
    names = target if isinstance(target, (frozenset, set, list, tuple)) else (target,)
    return not {family(str(name)) for name in names} <= team


def _install_deploys(instruction: Instruction) -> bool:
    """``apm install`` deploys exactly ``<package>/.apm/instructions/*.instructions.md``."""
    parent = instruction.file_path.parent
    return parent.name == "instructions" and parent.parent.name == ".apm"


def install_delivered_instructions(
    target_key: str, instructions: list[Instruction], base_dir: Path
) -> frozenset[Path]:
    """Source paths of the *instructions* *target_key* receives as native rules (#6981).

    Decided from the sources alone, never from the rule files on disk, so every
    actor and install state compiles the same AGENTS.md: an instruction install
    deploys (two sources sharing one rule name: install keeps one, so neither
    counts), or one in the harness's own native directory. For Claude, install
    keeps a routed (always-on or directory) instruction in AGENTS.md instead,
    unless a hand-authored root file blocks that route.
    """
    native = _NATIVE_INSTRUCTION_DIRS.get(target_key)
    native_dir = base_dir.joinpath(*native).resolve() if native else None
    deployed: dict[str, list[Instruction]] = {}
    delivered: list[Instruction] = []
    for instruction in instructions:
        name = _instruction_rule_filename(target_key, instruction)
        if name is None:
            continue
        if native_dir is not None and instruction.file_path.parent.resolve() == native_dir:
            delivered.append(instruction)
        elif _install_deploys(instruction):
            deployed.setdefault(name, []).append(instruction)
    delivered.extend(group[0] for group in deployed.values() if len(group) == 1)
    if target_key == "claude":
        from .claude_agents_md import claude_agents_md_blocker, routes_to_agents_md

        cache: dict = {}
        if claude_agents_md_blocker(base_dir, cache) is None:
            delivered = [
                i for i in delivered if not routes_to_agents_md(i.apply_to, base_dir, cache=cache)
            ]
    return frozenset(i.file_path for i in delivered)


def _detect_deployed_instructions(
    rules_dir: Path,
    base_dir: Path,
    warn_fn: Callable[[str], None],
    expected_filenames: set[str] | None = None,
) -> bool:
    """Return True when rules_dir contains at least one rule file safely inside base_dir.

    Shared by the Claude, Copilot, and Antigravity compile paths: each passes
    its own target-specific rules directory (.claude/rules/, .github/instructions/,
    or .agents/rules/) so the detection logic stays in one place (R0801 guard).
    """
    if not rules_dir.is_dir():
        return False
    try:
        ensure_path_within(rules_dir, base_dir)
    except PathTraversalError:
        warn_fn(f"{rules_dir} is a symlink outside the project root -- ignoring")
        return False

    if expected_filenames is not None:
        return any((rules_dir / name).is_file() for name in expected_filenames)
    return any(rules_dir.glob("*.md"))


def dedup_rule_instructions(
    base_dir: Path,
    config,
    primitives: PrimitiveCollection,
    *,
    info: Callable[[str], None],
    warn: Callable[[str], None],
) -> tuple[PrimitiveCollection, bool, str]:
    """``(primitives, skip_instructions, coverage note)`` for the distributed AGENTS.md.

    With declared targets the omitted instructions are exactly those install
    delivers as native rules, decided from the sources (#6981); a legacy project
    keeps the check of the rules directory on disk.
    """
    dedup_coverage = "deployed rules already cover this target"
    if config.no_dedup:
        info("Including instructions in AGENTS.md (--force-instructions overrides deduplication)")
        return primitives, False, dedup_coverage
    dedup_rules = get_dedup_rules_dir(config.target)
    if dedup_rules is None:
        return primitives, False, dedup_coverage
    rules_dir_rel, target_key = dedup_rules
    log_dep_dir = f"{rules_dir_rel}/"
    dedup_coverage = f"{log_dep_dir} already covers {target_key.title()}"
    declared = declared_rule_target(base_dir, target_key)
    if declared is None:
        skip_instructions = _detect_deployed_instructions(
            base_dir / rules_dir_rel,
            base_dir,
            warn,
            expected_filenames=_build_expected_rule_filenames(target_key, primitives),
        )
        if skip_instructions:
            info(
                f"Instructions already in {log_dep_dir} -- omitting from"
                " AGENTS.md to avoid duplicate context"
            )
        return primitives, skip_instructions, dedup_coverage
    delivered = (
        install_delivered_instructions(target_key, primitives.instructions, base_dir)
        if declared
        else frozenset()
    )
    if not delivered:
        return primitives, False, dedup_coverage
    info(
        f"Instructions install deploys to {log_dep_dir} -- omitting them from"
        " AGENTS.md to avoid duplicate context"
    )
    remaining = [i for i in primitives.instructions if i.file_path not in delivered]
    if not remaining:
        return primitives, True, dedup_coverage
    filtered = copy.copy(primitives)
    filtered.instructions = remaining
    return filtered, False, dedup_coverage


def root_context_filename(compile_family: str | None) -> str | None:
    """Return the known context filename for one catalog compile family."""
    contract = _ROOT_CONTEXT_BY_COMPILE_FAMILY.get(compile_family)
    return contract[0] if contract is not None else None


def protected_user_root_status(path: Path, content: str) -> str | None:
    """Protect user-authored or edited compiled roots before replacement/cleanup."""
    if path.is_symlink():
        return "skipped-symlink"
    if not content.lstrip().startswith(AGENTS_MD_GENERATED_MARKER):
        return "skipped-hand-authored"
    if not has_valid_build_id(content):
        return "skipped-modified"
    return None


def read_compiled_root(path: Path) -> str:
    """Read an existing user-scope root context file as text, never blocking.

    Opened non-blocking and judged on the descriptor
    (``path_security.open_regular_file``): a FIFO, socket, device or
    directory raises ``CompiledOutputSpecialFileError`` naming the path,
    instead of waiting for a writer. Callers pass a path without a final
    link (resolved, or refused as a symlink first).
    """
    from .output_writer import CompiledOutputSpecialFileError, special_file_refusal

    try:
        handle = open_regular_file(path)
    except OSError as exc:
        if exc.errno != errno.EINVAL:
            raise
        raise CompiledOutputSpecialFileError(special_file_refusal(_user_display(path))) from None
    with io.TextIOWrapper(handle, encoding="utf-8") as text:
        return text.read()


def _user_display(path: Path) -> str:
    from apm_cli.utils.diagnostics import printable_ascii_text

    try:
        shown = f"~/{path.resolve().relative_to(Path.home().resolve()).as_posix()}"
    except (OSError, ValueError):
        shown = str(path)
    return printable_ascii_text(shown)


def clean_redundant_user_root(
    path: Path, deploy_root: Path, expected: str, *, dry_run: bool
) -> str:
    """Remove only a regular, unchanged, currently redundant compiled user root.

    Compiled roots are not deployed primitives tracked by the install lockfile.
    The reproducible legacy root is their ownership and native-coverage proof.
    Recheck it immediately before deletion; never follow a final symlink.
    """
    if path.is_symlink():
        return "skipped-symlink"
    ensure_path_within(path, deploy_root)
    existing = read_compiled_root(path)
    protected = protected_user_root_status(path, existing)
    if protected is not None:
        return protected
    if existing != expected:
        return "skipped-modified"
    if dry_run:
        return "would-remove"
    path.unlink()
    return "removed"


def catalog_root_context_markers() -> dict[str, tuple[str, ...]]:
    """Return generated root context filenames implied by the target catalog."""
    markers_by_name: dict[str, tuple[str, ...]] = {}
    for profile in KNOWN_TARGETS.values():
        family = profile.compile_family
        if family is None:
            continue
        root_context = _ROOT_CONTEXT_BY_COMPILE_FAMILY.get(family)
        if root_context is None:
            continue
        filename, markers = root_context
        existing = markers_by_name.setdefault(filename, markers)
        if existing != markers:
            raise ValueError(f"Conflicting root context markers for {filename}")
    return dict(sorted(markers_by_name.items()))


def hand_authored_root_context_blocks_write(
    path: Path,
    *,
    base_dir: Path,
    resolved_base_dir: Path,
    protected_paths: MutableSet[Path],
    warnings: MutableSequence[str],
) -> bool:
    """Return whether an existing project context file must be retained.

    Root files and distributed outputs below the root share one rule: a
    catalog context file (``AGENTS.md``, ``CLAUDE.md``, ``GEMINI.md``)
    without the APM-generated marker is hand-authored and never overwritten.
    """
    canonical_name = None
    normalized_path = Path(os.path.abspath(path))
    lexical_root = Path(os.path.abspath(path.parent)) == resolved_base_dir
    accepted_markers_by_name = catalog_root_context_markers()
    canonical_paths = tuple(resolved_base_dir / filename for filename in accepted_markers_by_name)
    if not lexical_root and path.name in accepted_markers_by_name:
        canonical_name = path.name
    elif lexical_root:
        for candidate in canonical_paths:
            if normalized_path == candidate:
                canonical_name = candidate.name
                break
            try:
                if os.path.samestat(path.lstat(), candidate.lstat()):
                    canonical_name = candidate.name
                    break
            except OSError:
                continue
    if canonical_name is None:
        if not path.is_file():
            return False
        try:
            resolved = ensure_path_within(path, base_dir)
            if resolved.parent != resolved_base_dir:
                return False
            for candidate in canonical_paths:
                if candidate.is_file() and path.samefile(candidate):
                    canonical_name = candidate.name
                    break
        except (OSError, PathTraversalError):
            return False
        if canonical_name is None:
            return False
    rel_path = portable_relpath(path, base_dir)
    if lexical_root and path.is_symlink():
        protected_paths.add(path)
        warnings.append(
            f"Protected {rel_path}: root context symlinks are not overwritten. "
            "Replace the symlink with a regular generated file before rerunning."
        )
        return True
    if not path.is_file():
        return False
    try:
        ensure_path_within(path, base_dir)
        with path.open("rb") as handle:
            prefix = decode_utf8_prefix(handle.read(4096))
    except (OSError, PathTraversalError, UnicodeDecodeError) as exc:
        protected_paths.add(path)
        warnings.append(
            f"Skipped {rel_path}: could not verify the APM-generated marker; "
            f"file will not be overwritten ({type(exc).__name__}). "
            "Fix file access, UTF-8 encoding, or path containment, then rerun."
        )
        return True
    accepted_markers = accepted_markers_by_name[canonical_name]
    if has_generated_marker_header(prefix, accepted_markers):
        return False
    protected_paths.add(path)
    warnings.append(
        f"Protected {rel_path}: hand-authored file will not be overwritten. "
        f"{ROOT_CONTEXT_HAND_AUTHORED.sentence()}"
    )
    return True
