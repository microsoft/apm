"""Catalog-derived ownership checks for root context compilation outputs."""

from __future__ import annotations

import errno
import io
import os
from collections.abc import Callable, MutableSequence, MutableSet
from pathlib import Path

from apm_cli.core.remediation import AGENTS_MD_HAND_AUTHORED, ROOT_CONTEXT_HAND_AUTHORED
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


def team_compile_families(base_dir: Path) -> frozenset[str] | None:
    """The compile families of the team's harnesses, or ``None`` when no team is known.

    AGENTS.md takes its shape from this set alone, never from local folders or
    ``--target``, so every clone of one commit compiles the same bytes (#6981). An
    empty team compiles AGENTS.md only (amendment 0.1.105), and so does a team git
    cannot tell (never guessed from local folders). ``None`` (outside git) keeps the
    compile target's shape.
    """
    names = team_target_names(base_dir)
    if names is None:
        return None
    families = {_compile_family(name) for name in names} - {None}
    return frozenset(families or {"agents"})


def declares_claude_only_team(base_dir: Path) -> bool:
    """Whether apm.yml declares exactly ``targets: [claude]`` (#7014).

    Only this declared team reads AGENTS.md through Claude alone, so only it may
    leave out of AGENTS.md what ``.claude/rules/`` delivers. An inferred team, a
    ``--target`` or local folders never count.
    """
    from apm_cli.core.scope import manifest_file
    from apm_cli.models.manifest_targets import read_manifest_target_declaration

    try:
        declaration = read_manifest_target_declaration(manifest_file(base_dir), lenient=True)
        if declaration is None or not declaration.explicit or declaration.empty_team:
            return False
        return declaration.restriction() == ["claude"]
    except Exception:
        return False


_TEAM_MEMO = "compile-team"
_NAMED_UNKNOWN: set[str] = set()


def team_target_names(base_dir: Path) -> tuple[str, ...] | None:
    """The team's harness names: apm.yml's declared ``targets:``, else the set inferred
    from what git shares (the committed lock and git-tracked harness markers, the one
    owner in ``core/team_inference``; #6981, INT 7831882433). ``()`` is an empty team,
    and also a team git cannot tell (said once; :func:`team_unknown`): compile then
    writes only the harness-neutral AGENTS.md, never a guess from this checkout's
    folders. ``None`` means no team exists to infer (outside git). Read once per command.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_TEAM_MEMO)
    key = Path(base_dir).resolve().as_posix()
    if memo is not None and key in memo:
        return memo[key]
    names = _read_team_names(Path(base_dir))
    if memo is not None:
        memo[key] = names
    return names


def _read_team_names(base_dir: Path) -> tuple[str, ...] | None:
    from apm_cli.core.scope import manifest_file
    from apm_cli.models.manifest_targets import read_manifest_target_declaration

    try:  # validation is lazy: a manifest that cannot name a team (both target: and
        # targets:) names none here, so compile keeps its own target, as released;
        # install and the targets commands report the conflict.
        declaration = read_manifest_target_declaration(manifest_file(base_dir), lenient=True)
        explicit = declaration is not None and declaration.explicit
    except Exception:
        return None
    if explicit:
        # The declaration's canonical names: the legacy `target: agents` alias reads as
        # copilot, as install reads it (OpenAPM 4.2.1 admits it; only the CLI flag is removed).
        return () if declaration.empty_team else declaration.canonical
    from apm_cli.core.team_inference import infer_team_set
    from apm_cli.core.team_inputs import TeamInputsUnknown, gather_team_inputs

    try:
        inferred = infer_team_set(*gather_team_inputs(base_dir))
    except TeamInputsUnknown as unknown:
        _name_unknown_team(base_dir, str(unknown))
        return ()
    return None if inferred is None else tuple(sorted(inferred.team))


def _name_unknown_team(base_dir: Path, reason: str) -> None:
    """Say once per project and process that compile falls back (targets.md, D2)."""
    key = base_dir.resolve().as_posix()
    if key in _NAMED_UNKNOWN:
        return
    _NAMED_UNKNOWN.add(key)
    from apm_cli.utils.console import _rich_warning

    _rich_warning(
        f"The team's harnesses could not be inferred ({reason}), so compile writes only "
        "the harness-neutral AGENTS.md from your sources. Declare the team in apm.yml "
        "targets:, or let git read the checkout, then compile again.",
        symbol="warning",
    )


def team_unknown(base_dir: Path) -> bool:
    """Whether this process found the team of *base_dir* unreadable in git (named once)."""
    return Path(base_dir).resolve().as_posix() in _NAMED_UNKNOWN


def _compile_family(name: str) -> str | None:
    from apm_cli.core.target_catalog import get_target_capability

    try:
        return get_target_capability(name).compile_family
    except KeyError:
        return None


def compile_outside_declared_team(base_dir: Path, target: object) -> bool:
    """Whether *target* compiles for a harness outside the team (#6975).

    Such a compile serves your personal harness, so it never deletes team files.
    With no known team (:func:`team_compile_families`), it is the team's compile.
    """
    team = team_compile_families(base_dir)
    if team is None:
        return False
    names = target if isinstance(target, (frozenset, set, list, tuple)) else (target,)
    return not {_compile_family(str(name)) or str(name) for name in names} <= team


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
    shape: object,
    team_known: bool,
) -> tuple[PrimitiveCollection, bool, str]:
    """``(primitives, skip_instructions, coverage note)`` for the distributed AGENTS.md.

    *shape* is what AGENTS.md is compiled for: the team's families when a team is
    known (:func:`team_compile_families`, #6981), else the compile target. Only a
    Copilot-only shape omits an instruction, and only one whose SOURCE lives under
    ``.github/instructions/`` with no other source of that name: native Copilot
    content every clone holds, never a copy install deployed from ``.apm/`` or a
    package, so AGENTS.md never depends on install state (QL, #6981). A
    shape with any other AGENTS.md reader, and an empty or unknown team
    (``{"agents"}``), keeps every instruction. *skip_instructions* is set only when
    every instruction is native (the AGENTS.md would carry none). With no known team
    (outside git, no declared targets), and for every other harness's rules directory
    (antigravity's ``.agents/rules/``), the released check on disk still decides (#1730).
    """
    import copy

    dedup_coverage = "deployed rules already cover this target"
    if config.no_dedup:
        info("Including instructions in AGENTS.md (--force-instructions overrides deduplication)")
        return primitives, False, dedup_coverage
    names = team_target_names(base_dir) if team_known else None
    if names is not None and len(names) == 1 and get_dedup_rules_dir(names[0]) is not None:
        shape = names[0]  # one harness with its own rules dir: antigravity shares "agents"
    dedup_rules = get_dedup_rules_dir(shape)
    if dedup_rules is None:
        return primitives, False, dedup_coverage
    rules_dir_rel, target_key = dedup_rules
    log_dep_dir = f"{rules_dir_rel}/"
    dedup_coverage = f"{log_dep_dir} already covers {target_key.title()}"
    if not team_known or target_key != "copilot":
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
    native_dir = (base_dir / rules_dir_rel).resolve()
    # A copy install deployed there shadows (or is shadowed by) its .apm/ or package
    # source under one name; a native file has no other source.
    copied = {
        c.primitive_name
        for c in getattr(primitives, "conflicts", ())
        if c.primitive_type == "instruction"
    }
    kept = [
        i
        for i in primitives.instructions
        if i.name in copied or not Path(i.file_path).resolve().is_relative_to(native_dir)
    ]
    if len(kept) == len(primitives.instructions):
        return primitives, False, dedup_coverage
    info(
        f"Instructions already in {log_dep_dir} -- omitting from"
        " AGENTS.md to avoid duplicate context"
    )
    if not kept:
        return primitives, True, dedup_coverage
    filtered = copy.copy(primitives)
    filtered.instructions = kept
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


def compiled_root_context_status(path: Path) -> str | None:
    """Whether a project root context file is APM-compiled and unedited (Law A).

    None when *path* carries its catalog header (``CLAUDE.md`` carries
    ``CLAUDE_HEADER``) and a Build ID that still matches its bytes, so APM may
    retire it; otherwise why it stays, in :func:`protected_user_root_status`'s
    terms. A name the catalog does not compile is hand-authored.
    """
    markers = catalog_root_context_markers().get(path.name)
    if path.is_symlink():
        return "skipped-symlink"
    if markers is None:
        return "skipped-hand-authored"
    content = read_compiled_root(path)
    if not has_generated_marker_header(content, markers):
        return "skipped-hand-authored"
    return None if has_valid_build_id(content) else "skipped-modified"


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
    if canonical_name == "AGENTS.md":
        # Law A: never advise deleting the team's own AGENTS.md; name the opt-in instead.
        from .claude_agents_md import _compilation_config, _managed_section_markers

        start, end = _managed_section_markers(_compilation_config(base_dir).get("agents_md"))
        opt_in = AGENTS_MD_HAND_AUTHORED.bind(start=start, end=end)
        note = InfoNotice(
            f"Protected {rel_path}: hand-authored file will not be overwritten. "
            f"To keep your text, {opt_in.clause()}."
        )
        if note not in warnings:
            warnings.append(note)
        return True
    warnings.append(
        f"Protected {rel_path}: hand-authored file will not be overwritten. "
        f"{ROOT_CONTEXT_HAND_AUTHORED.sentence()}"
    )
    return True


class InfoNotice(str):
    """A compile notice that is information, not a warning: rendered as one ``[i]``.

    It travels in the result's ``warnings`` list (callers that read that list keep
    working) but its type, not its wording, decides how it renders (#6981).
    """


def is_agents_md_protection_note(text: str) -> bool:
    """Whether *text* is the hand-written AGENTS.md notice: information, not a warning.

    The user's file is safe and nothing is wrong, so compile renders it as one
    ``[i]`` line instead of a ``[!]`` that would repeat on every compile (#6981).
    """
    return isinstance(text, InfoNotice)
