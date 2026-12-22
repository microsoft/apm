"""User-scope root-context compilation engine.

Reads global (apply_to-less) instructions from ~/.apm/apm_modules and
writes each active target's user-scope root context file:
  claude  -> ~/.claude/CLAUDE.md  (or $CLAUDE_CONFIG_DIR/CLAUDE.md)
  codex   -> ~/.codex/AGENTS.md  (or $CODEX_HOME/AGENTS.md)
  gemini  -> ~/.gemini/GEMINI.md
  cursor  -> ~/.cursor/AGENTS.md
  opencode -> ~/.config/opencode/AGENTS.md

Copilot (compile_family ``vscode``) writes no user root: global instructions
deploy natively to ~/.copilot/instructions/ and no supported reader loads
~/.copilot/AGENTS.md. Its filename stays mapped only so explicit cleanup can
retire a legacy generated copy (#5553).

Files are ONLY written when:
1. The target supports user scope (for_scope returns non-None)
2. The target has a recognised compile_family with a root-file mapping
3. The family has a user-scope root-context reader
4. Global instructions exist in the module tree
5. The existing file either does not exist OR carries the generated marker

Hand-authored files (no marker) are left untouched. Claude omits individually
verified native rules and protects edited generated roots. Explicit cleanup
removes only an unchanged, fully redundant generated Claude or Copilot root.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import logging as _logging_module

    from ..integration.targets import TargetProfile
    from ..models.manifest_targets import ManifestTargetDeclaration
    from ..primitives.models import Instruction

# Root filename by compile_family.  Targets whose compile_family is not in
# this map do not produce a root file (e.g. family=None for agent-skills).
_ROOT_FILENAME: dict[str, str] = {
    "claude": "CLAUDE.md",
    "agents": "AGENTS.md",
    "vscode": "AGENTS.md",
    "gemini": "GEMINI.md",
}

# Families whose user-scope readers load global instructions only from native
# files (Copilot CLI and VS Code read ~/.copilot/copilot-instructions.md and
# ~/.copilot/instructions/**, never ~/.copilot/AGENTS.md). A compiled root is
# always redundant there: compile never writes it, and --clean retires an
# unchanged generated legacy copy under the Claude root-ownership rules.
_NATIVE_ONLY_USER_ROOT_FAMILIES = frozenset({"vscode"})

# Copilot CLI also loads AGENTS.md from every directory this comma-separated
# variable lists. When it lists the Copilot root, that root has a reader, so
# cleanup keeps it (compile still never writes it: the same instructions are
# already loaded from ~/.copilot/instructions/).
# Ref: https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-custom-instructions
COPILOT_CUSTOM_INSTRUCTIONS_DIRS = "COPILOT_CUSTOM_INSTRUCTIONS_DIRS"


def _custom_instruction_dirs_list(deploy_root: Path) -> bool:
    """Return whether COPILOT_CUSTOM_INSTRUCTIONS_DIRS lists *deploy_root*."""
    import os

    raw = os.environ.get(COPILOT_CUSTOM_INSTRUCTIONS_DIRS, "")
    if not raw.strip():
        return False
    try:
        root = deploy_root.resolve()
    except (OSError, RuntimeError):
        root = deploy_root
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        try:
            if Path(entry).expanduser().resolve() == root:
                return True
        except (OSError, RuntimeError):
            continue
    return False


@dataclass(frozen=True)
class UserRootCompileResult:
    """Result for one user-scope root context compilation target."""

    target: str
    path: Path | None
    status: str
    has_critical_security: bool = False


def _contained_output_path(output_path: Path, deploy_root: Path) -> Path:
    """*output_path* resolved inside *deploy_root*; a ``-g`` foreign link is refused too.

    The logical path is judged, since the resolved one would hide a link above the
    root (``~/.config`` above ``~/.config/opencode``), by the same owner as
    every other ``-g`` write (#5578).
    """
    from ..utils.path_security import ensure_path_within, refuse_foreign_user_link

    resolved = ensure_path_within(output_path, deploy_root)
    refuse_foreign_user_link(output_path)
    return resolved


def _resolves_nowhere(path: Path) -> bool:
    """Whether *path* is a link that loops or names a missing target (#7322)."""
    from ..utils.user_link_policy import resolves_nowhere

    return resolves_nowhere(path)


def _contained_root(
    target: str, output_path: Path, deploy_root: Path, log: logging.Logger
) -> Path | UserRootCompileResult:
    """The resolved root to write, or the result that stops this target.

    A root that is a link resolving nowhere is the user's file: it is kept and
    named, never written through or reported as an error (#7322). Only a path
    that resolved somewhere else can be one, so a plain root costs no lstat.
    """
    from ..utils.path_security import PathTraversalError

    try:
        resolved: Path | PathTraversalError = _contained_output_path(output_path, deploy_root)
    except PathTraversalError as exc:
        resolved = exc
    if resolved != output_path and _resolves_nowhere(output_path):
        return UserRootCompileResult(target, output_path, "skipped-symlink")
    if isinstance(resolved, PathTraversalError):
        # The error result names it to the user once (I9); this is a debug trace.
        log.debug("user_root_context: unsafe output path for %s: %s", target, resolved)
        return UserRootCompileResult(target, output_path, f"error:{resolved}")
    return resolved


def _resolve_deploy_root(profile: TargetProfile) -> Path:
    """Return the absolute deploy root for a user-scoped TargetProfile.

    After for_scope(user_scope=True):
    * profile.resolved_deploy_root is set   -> use it directly
    * otherwise                             -> Path.home() / profile.root_dir
    """
    if profile.resolved_deploy_root is not None:
        return profile.resolved_deploy_root
    return Path.home() / profile.root_dir


def _finalize_build_id(content: str) -> str:
    """Replace the BUILD_ID_PLACEHOLDER sentinel with a 12-char content hash.

    The hash is computed over all lines EXCEPT the placeholder line so the
    result is deterministic (not self-referential).
    """
    from .build_id import stabilize_build_id

    return stabilize_build_id(content)


def _generate_content(
    instructions: list[Instruction],
    *,
    preserve_scoped_sections: bool = False,
    base_dir: Path | None = None,
) -> str:
    """Generate root context content, retaining scoped sections when supported.

    Embeds the APM-generated marker and a deterministic Build ID so that
    subsequent runs can detect APM-owned files and apply overwrite protection.

    ASCII-only: no Unicode in the generated skeleton; instruction *content*
    is passed through as-is (callers are responsible for encoding checks).
    """
    from .constants import AGENTS_MD_GENERATED_MARKER, BUILD_ID_PLACEHOLDER

    sections: list[str] = [
        AGENTS_MD_GENERATED_MARKER,
        BUILD_ID_PLACEHOLDER,
        "",
    ]

    if preserve_scoped_sections:
        from .template_builder import render_instructions_block

        def emit(instruction: Instruction) -> list[str]:
            return [instruction.content.strip(), ""]

        sections.extend(
            render_instructions_block(
                instructions,
                base_dir=base_dir or Path.cwd(),
                emit_instruction=emit,
            )
        )
    else:
        for instruction in instructions:
            sections.append(instruction.content.strip())
            sections.append("")

    return _finalize_build_id("\n".join(sections))


def discover_global_instructions(
    source_root: Path,
    *,
    logger: _logging_module.Logger | None = None,
    include_scoped: bool = False,
) -> list[Instruction]:
    """Return global instructions and optionally scoped ones from ``apm_modules``.

    Returns an empty list when the ``apm_modules`` tree is absent or carries no
    matching instructions. Results are sorted by file path for determinism so
    callers (the compile engine and the install-time hint) agree on ordering.
    """
    from ..primitives.discovery import discover_primitives

    log = logger or logging.getLogger(__name__)

    apm_modules = source_root / "apm_modules"
    if not apm_modules.is_dir():
        log.debug(
            "user_root_context: apm_modules dir not found at %s -- no global instructions",
            apm_modules,
        )
        return []

    primitives = discover_primitives(str(apm_modules))
    return sorted(
        [instr for instr in primitives.instructions if include_scoped or not instr.apply_to],
        key=lambda instr: str(instr.file_path),
    )


def package_instruction_list(package_root: Path) -> list[list]:
    """``[[name, is_global], ...]`` for one package, in discovery order (#5838).

    First instruction of a name wins and a file that fails to parse claims no
    name, exactly as discovery rooted at the package. Reuses this run's
    discovery of the package when the link resolver already made one.
    """
    from ..primitives.discovery import cached_primitives

    cached = cached_primitives(str(package_root))
    if cached is not None:
        return [[i.name, not i.apply_to] for i in cached.instructions]
    entries: list[list] = []
    seen: set[str] = set()
    for instruction in _parsed_instructions(package_root):
        if instruction.name not in seen:
            seen.add(instruction.name)
            entries.append([instruction.name, not instruction.apply_to])
    return entries


def _parsed_instructions(base: Path) -> list:
    """Every instruction discovery rooted at *base* parses, in its order."""
    from ..primitives.discovery import LOCAL_PRIMITIVE_PATTERNS, find_primitive_files
    from ..primitives.parser import parse_primitive_file
    from ..utils.exclude import validate_exclude_patterns

    parsed = []
    for file_path in find_primitive_files(
        str(base),
        LOCAL_PRIMITIVE_PATTERNS["instruction"],
        exclude_patterns=validate_exclude_patterns(None),
    ):
        try:
            parsed.append(parse_primitive_file(file_path, source="local"))
        except Exception as exc:
            print(f"Warning: Failed to parse {file_path}: {exc}")
    return parsed


def global_instruction_presence(
    source_root: Path,
    *,
    include_scoped: bool = False,
    package_lists: Callable[[str], list[list] | None] | None = None,
) -> tuple[bool, bool]:
    """``(any, any_global)`` for :func:`discover_global_instructions`, without parsing everything.

    The install hint only asks whether that function would return anything
    and whether any result is global. Discovery semantics are kept: the same
    instruction patterns and walk order, the first instruction of a name wins
    (every one is local), and a file that fails to parse claims no name.

    *package_lists* maps a package root (absolute path text) to its recorded
    ``[[name, is_global], ...]`` (:func:`package_instruction_list`), or
    ``None`` when it has none: such a package is walked. Directories outside
    any recorded package are walked with discovery's rules, so the answer is
    the one a full discovery would give (#5838). The one exception is the
    install's own staging tree at the root of ``apm_modules``: it is scratch,
    not installed content, and is never read.
    """
    apm_modules = source_root / "apm_modules"
    if not apm_modules.is_dir():
        return False, False
    sequence = _merged_instructions(str(apm_modules), package_lists or (lambda _root: None))
    seen: set[str] = set()
    scoped = False
    for name, is_global in sequence:
        if name in seen:
            continue
        seen.add(name)
        if is_global:
            return True, True
        scoped = True
    return include_scoped and scoped, False


def _hint_listing(directory: str) -> list | None:
    """Sorted entries of one directory the install hint walks; ``None`` if unreadable."""
    import os

    try:
        with os.scandir(directory) as it:
            return sorted(it, key=lambda entry: entry.name)
    except OSError:
        return None


def _merged_instructions(
    root: str, package_lists: Callable[[str], list[list] | None]
) -> Iterator[list]:
    """``[name, is_global]`` in discovery's walk order, using recorded packages (#5838).

    Mirrors CompileInventory and find_primitive_files: a directory's own files
    come before its child directories (sorted); a directory below the root
    holding ``.git`` is pruned; universally skipped and linked directories are
    not entered; a file under any ``DEFAULT_SKIP_DIRS`` part is not a primitive.
    A recorded package root contributes its record without being listed. The
    staging tree at the root (``STAGING_DIR_NAME``) is not entered.
    """
    import os
    import stat

    from ..compilation.inventory import _UNIVERSALLY_SKIPPED_DIRS
    from ..constants import DEFAULT_SKIP_DIRS
    from ..primitives.parser import parse_primitive_file
    from ..utils.staging_guard import STAGING_DIR_NAME

    def walk(directory: str, skipped: bool) -> Iterator[list]:
        if directory != root:
            recorded = package_lists(directory)
            if recorded is not None:
                if not os.path.lexists(os.path.join(directory, ".git")):
                    yield from ([] if skipped else recorded)
                return  # with .git it is a nested repository: discovery prunes it
        entries = _hint_listing(directory)
        if entries is None:
            return
        if directory != root and any(entry.name == ".git" for entry in entries):
            return  # a nested repository: discovery prunes it
        for entry in entries:
            if skipped or not entry.name.endswith(".instructions.md"):
                continue
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            try:
                instruction = parse_primitive_file(entry.path, source="local")
            except Exception as exc:
                print(f"Warning: Failed to parse {entry.path}: {exc}")
                continue
            yield [instruction.name, not instruction.apply_to]
        for entry in entries:
            if entry.name in _UNIVERSALLY_SKIPPED_DIRS:
                continue
            if directory == root and entry.name == STAGING_DIR_NAME:
                continue
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            yield from walk(entry.path, skipped or entry.name in DEFAULT_SKIP_DIRS)

    yield from walk(root, False)


def _special_root_refusals(
    scoped_targets: list[TargetProfile | None], all_instructions: list, global_instructions: list
) -> list[UserRootCompileResult]:
    """Each selected root context file that is not a regular file (#5627).

    Checked before any root is written or cleaned: one FIFO, socket, device or
    directory at any selected root stops the whole compile, so a healthy
    sibling root is never changed by a command that exits 1 (fail closed).
    """
    import stat

    from .output_writer import special_file_refusal
    from .root_context_protection import _user_display

    refused: list[UserRootCompileResult] = []
    for scoped in scoped_targets:
        family = scoped.compile_family if scoped is not None else None
        if scoped is None or family not in _ROOT_FILENAME:
            continue
        scoped_too = scoped.include_scoped_in_user_root_context
        if not (all_instructions if scoped_too else global_instructions):
            continue
        path = _resolve_deploy_root(scoped) / _ROOT_FILENAME[family]
        if (family == "claude" or family in _NATIVE_ONLY_USER_ROOT_FAMILIES) and path.is_symlink():
            continue  # a linked root of these families is retained unread
        try:
            mode = path.stat().st_mode
        except OSError:
            continue
        if not stat.S_ISREG(mode):
            message = special_file_refusal(_user_display(path))
            refused.append(UserRootCompileResult(scoped.name, path, f"error:{message}"))
    return refused


def declared_compile_targets(source_root: Path) -> list[str] | None:
    """The targets ``$APM_HOME/apm.yml`` declares for ``apm compile -g``, as spelled.

    ``None`` means nothing is declared, so every user-scope target is written.
    Strict, like the compile itself: a broken manifest raises (``OSError``,
    ``yaml.YAMLError``, ``InvalidManifestError``, ``TargetResolutionError``)
    instead of reading as "nothing declared".
    """
    return compile_target_declaration(source_root)[0]


def compile_target_declaration(
    source_root: Path,
) -> tuple[list[str] | None, ManifestTargetDeclaration | None]:
    """:func:`declared_compile_targets` and the declaration that holds them (or ``None``)."""
    from ..core.scope import manifest_file
    from ..core.target_detection import reject_user_scope_empty_team
    from ..models.manifest_targets import read_manifest_target_declaration

    declaration = read_manifest_target_declaration(manifest_file(source_root))
    if declaration is None or declaration.spelling is None:
        return None, None
    restriction = declaration.restriction(strict=True)
    reject_user_scope_empty_team(restriction)  # [] is never "nothing declared" (#6613)
    return restriction or None, declaration


def _write_pending(
    pending: list[tuple[int, str, Path, str]],
    results: list[UserRootCompileResult],
    log: _logging_module.Logger,
) -> None:
    """Write every pending root in one validated batch and record each outcome."""
    from .output_writer import CompiledOutputPolicyError, CompiledOutputWriter

    try:
        verdict = CompiledOutputWriter().write_many(
            {path: content for _, _, path, content in pending}
        )
    except CompiledOutputPolicyError:
        for index, name, path, _ in pending:
            results[index] = UserRootCompileResult(
                name,
                path,
                "error:critical hidden characters in compiled output",
                has_critical_security=True,
            )
    except OSError as exc:
        log.warning("user_root_context: failed to write output batch: %s", exc)
        for index, name, path, _ in pending:
            results[index] = UserRootCompileResult(name, path, f"error:{exc}")
    else:
        for index, name, path, _ in pending:
            findings = verdict.findings_by_file.get(str(path), [])
            if findings:
                log.warning(
                    "user_root_context: %s contains %s hidden character(s) "
                    "-- run 'apm audit --file %s' to inspect",
                    path,
                    len(findings),
                    path,
                )
            log.debug("user_root_context: wrote %s", path)
            results[index] = UserRootCompileResult(name, path, "written")


def compile_user_root_contexts(
    targets: Iterable[TargetProfile],
    source_root: Path,
    *,
    dry_run: bool = False,
    clean: bool = False,
    logger: _logging_module.Logger | None = None,
) -> list[UserRootCompileResult]:
    """Compile user-scope root context files from global (apply_to-less) instructions.

    Iterates over *targets*, skipping any that:
    * do not support user scope (for_scope returns None)
    * have no recognised compile_family root-file mapping

    For each remaining target the function discovers global instructions from
    ``source_root / "apm_modules"``, generates content, and writes the root
    file -- unless the existing file is hand-authored (no marker).

    Args:
        targets: Iterable of TargetProfile instances to process.
        source_root: Root of the user's APM installation tree,
            e.g. ``Path.home() / ".apm"``.
        dry_run: When True, no files are written or directories created.
            The returned status values reflect what *would* happen.
        clean: Remove a redundant, unchanged generated Claude or Copilot user root.
        logger: Optional logger.  Falls back to ``logging.getLogger(__name__)``.

    Returns:
        A list of UserRootCompileResult entries, one per target that was
        evaluated.  Each entry contains ``target``, ``path``, and ``status``.

        Status values:
        * ``"written"``              -- file was created or updated
        * ``"unchanged"``            -- file already matches generated content
        * ``"would-write"``          -- dry_run; file would have been written
        * ``"skipped-no-instructions"`` -- no global instructions found
        * ``"skipped-hand-authored"`` -- existing file has no APM marker
        * ``"skipped-native-rules"`` -- equivalent native rules cover all instructions
        * ``"skipped-redundant"`` -- existing redundant root requires explicit clean
        * ``"skipped-env-reader"`` -- COPILOT_CUSTOM_INSTRUCTIONS_DIRS reads the root
        * ``"skipped-modified"`` / ``"skipped-symlink"`` -- protected existing root
        * ``"removed"`` / ``"would-remove"`` -- explicit redundant-root cleanup
        * ``"error:<msg>"``          -- OS error during read or write
    """
    import yaml

    from ..integration.instruction_integrator import InstructionIntegrator
    from ..utils.path_security import PathTraversalError
    from .constants import AGENTS_MD_GENERATED_MARKER
    from .output_writer import CompiledOutputPolicyError, CompiledOutputWriter
    from .root_context_protection import (
        clean_redundant_user_root,
        protected_user_root_status,
        read_compiled_root,
    )

    log = logger or logging.getLogger(__name__)

    results: list[UserRootCompileResult] = []
    pending: list[tuple[int, str, Path, str]] = []

    apm_modules = source_root / "apm_modules"
    if not apm_modules.is_dir():
        log.debug(
            "user_root_context: apm_modules dir not found at %s -- no root files written",
            apm_modules,
        )
        return results

    all_instructions = discover_global_instructions(source_root, logger=log, include_scoped=True)
    global_instructions = [instr for instr in all_instructions if not instr.apply_to]
    integrator = InstructionIntegrator()

    # Each target resolves its user scope once; the preflight and the loop share it.
    resolved = [(target, target.for_scope(user_scope=True)) for target in targets]
    refused = _special_root_refusals(
        [scoped for _, scoped in resolved], all_instructions, global_instructions
    )
    if refused:
        return refused

    for target, scoped in resolved:
        # Resolve to user scope; None == target does not support user scope
        if scoped is None:
            log.debug("user_root_context: %s does not support user scope -- skipping", target.name)
            continue

        family = scoped.compile_family
        if family not in _ROOT_FILENAME:
            log.debug(
                "user_root_context: %s compile_family=%r has no root-file mapping -- skipping",
                scoped.name,
                family,
            )
            continue

        preserve_scoped_sections = scoped.include_scoped_in_user_root_context
        target_instructions = all_instructions if preserve_scoped_sections else global_instructions
        if not target_instructions:
            log.debug(
                "user_root_context: no applicable instructions found in %s -- skipping %s",
                apm_modules,
                scoped.name,
            )
            results.append(UserRootCompileResult(scoped.name, None, "skipped-no-instructions"))
            continue

        deploy_root = _resolve_deploy_root(scoped)
        root_filename = _ROOT_FILENAME[family]
        output_path = deploy_root / root_filename
        contained = _contained_root(scoped.name, output_path, deploy_root, log)
        if isinstance(contained, UserRootCompileResult):
            results.append(contained)
            continue
        native_only = family in _NATIVE_ONLY_USER_ROOT_FAMILIES
        if (family == "claude" or native_only) and output_path.is_symlink():
            results.append(UserRootCompileResult(scoped.name, output_path, "skipped-symlink"))
            continue
        output_path = contained

        unfiltered_instructions = target_instructions
        if native_only:
            target_instructions = []
        elif family == "claude":
            try:
                _, coverage_verdict = CompiledOutputWriter().prepare(
                    {output_path: _generate_content(unfiltered_instructions)}
                )
            except CompiledOutputPolicyError:
                results.append(
                    UserRootCompileResult(
                        scoped.name,
                        output_path,
                        "error:critical hidden characters in compiled output",
                        has_critical_security=True,
                    )
                )
                continue
            if coverage_verdict.has_findings:
                log.warning(
                    "user_root_context: selected Claude instructions contain hidden "
                    "characters -- run 'apm audit' to inspect"
                )
            target_instructions = []
            for instruction in unfiltered_instructions:
                try:
                    matched = integrator.deployed_rule_matches(
                        instruction.file_path, scoped, deploy_root
                    )
                except (OSError, UnicodeError, PathTraversalError, yaml.YAMLError) as exc:
                    log.warning(
                        "Cannot verify native rule for %s; retaining compiled fallback. "
                        "Check rule access, content and containment, then rerun: %s",
                        instruction.file_path,
                        exc,
                    )
                    matched = False
                if not matched:
                    target_instructions.append(instruction)

        if not target_instructions:
            status = "skipped-native-rules"
            if native_only and output_path.exists() and _custom_instruction_dirs_list(deploy_root):
                status = "skipped-env-reader"
            elif output_path.exists():
                try:
                    status = clean_redundant_user_root(
                        output_path,
                        deploy_root,
                        _generate_content(unfiltered_instructions),
                        dry_run=dry_run or not clean,
                    )
                    if not clean and status == "would-remove":
                        status = "skipped-redundant"
                except (OSError, UnicodeError, PathTraversalError) as exc:
                    log.warning("Cannot verify or clean %s: %s", output_path, exc)
                    status = f"error:{exc}"
            results.append(UserRootCompileResult(scoped.name, output_path, status))
            continue

        content = _generate_content(
            target_instructions,
            preserve_scoped_sections=preserve_scoped_sections,
            base_dir=source_root,
        )

        # -- overwrite protection --
        if output_path.exists():
            try:
                existing = read_compiled_root(output_path)
            except (OSError, UnicodeError) as exc:
                log.warning("user_root_context: cannot read %s: %s", output_path, exc)
                results.append(UserRootCompileResult(scoped.name, output_path, f"error:{exc}"))
                continue

            if not existing.lstrip().startswith(AGENTS_MD_GENERATED_MARKER):
                log.info(
                    "user_root_context: %s is hand-authored (no APM marker) -- not overwriting",
                    output_path,
                )
                results.append(
                    UserRootCompileResult(scoped.name, output_path, "skipped-hand-authored")
                )
                continue

            if family == "claude":
                protected = protected_user_root_status(output_path, existing)
                if protected is not None:
                    results.append(UserRootCompileResult(scoped.name, output_path, protected))
                    continue

            if existing == content:
                log.debug("user_root_context: %s is unchanged", output_path)
                results.append(UserRootCompileResult(scoped.name, output_path, "unchanged"))
                continue

        if dry_run:
            log.debug("user_root_context: [dry-run] would write %s", output_path)
            results.append(UserRootCompileResult(scoped.name, output_path, "would-write"))
            continue

        index = len(results)
        results.append(UserRootCompileResult(scoped.name, output_path, "pending"))
        pending.append((index, scoped.name, output_path, content))

    if pending:
        _write_pending(pending, results, log)

    return results
