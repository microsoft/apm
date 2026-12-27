"""Finalize phase: emit verbose stats, bare-success fallback, and return result.

Extracted from the trailing block of ``_install_apm_dependencies`` in
``commands/install.py`` (P2.S6).  Faithfully preserves the four separate
``if X > 0:`` stat blocks, the ``if not logger:`` bare-success fallback,
and the unpinned-dependency warning.

``_rich_success`` comes from the console owner directly; the install layer
does not import the commands layer (#3879).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apm_cli.core.remediation import (
    USER_ROOT_CONTEXT_COMPILE,
    USER_ROOT_CONTEXT_DECLARE,
)
from apm_cli.utils.console import _rich_info, _rich_success

if TYPE_CHECKING:
    from apm_cli.core.command_logger import CommandLogger
    from apm_cli.install.context import InstallContext
    from apm_cli.models.results import InstallResult

# compile_family values whose user-scope surface for global instructions can
# require a root context file (AGENTS.md / CLAUDE.md / GEMINI.md).  The excluded
# target names deploy user-scope instructions natively or have no verified
# user-scope root-context reader, so they should not receive the hint.
_ROOT_CONTEXT_ONLY_FAMILIES = frozenset({"agents", "claude", "gemini"})
# Claude loads a path-scoped instruction from its .claude/rules/ copy; it needs
# ``apm compile`` only for one routed to a compiled AGENTS.md (#3939, G4/G9 S3).
_RULES_FED_FAMILIES = frozenset({"claude"})
_ROOT_CONTEXT_HINT_EXCLUDED_TARGETS = frozenset(
    {"antigravity", "copilot", "cursor", "intellij", "kiro", "windsurf"}
)


# apm.lock.yaml already pins the resolved commit; the ref in apm.yml decides
# what 'apm update' moves to. A literal tag pins it; only a semver range
# tracks releases (#3994).
UNPINNED_HINT = (
    "apm.lock.yaml pins the resolved commit; to pin it in apm.yml, declare the "
    "dependency at that commit as shown, or, when it publishes release tags, use a "
    "semver range such as #^1.0.0 to track releases on update "
    "(a tag like #v1.0.0 stays put)"
)


def _unpinned_entries(ctx: Any) -> tuple[list[str], list[str]]:
    """Return (direct, transitive) unpinned remote dependencies, de-duplicated.

    Each entry is the exact apm.yml entry that pins the locked commit. A
    transitive entry also names the package that declares it.
    """
    direct: list[str] = []
    transitive: list[str] = []
    for installed in ctx.installed_packages:
        ref = getattr(installed, "dep_ref", None)
        if ref is None or ref.reference or getattr(ref, "is_local", False) is True:
            continue
        name = getattr(ref, "repo_url", None) or ""
        commit = getattr(installed, "resolved_commit", None)
        if name and isinstance(commit, str) and commit:
            name = f"{ref.to_display_reference()}#{commit}"
        if not name:
            continue
        depth = getattr(installed, "depth", 1)
        parent = getattr(installed, "resolved_by", None)
        if isinstance(depth, int) and depth > 1:
            entry = f"{name} (declared by {parent})" if isinstance(parent, str) else str(name)
            if entry not in transitive:
                transitive.append(entry)
        elif str(name) not in direct:
            direct.append(str(name))
    return direct, transitive


def _name_list(names: list[str]) -> str:
    shown = ", ".join(names[:5])
    extra = len(names) - 5
    return f"{shown}, and {extra} more" if extra > 0 else shown


def _warn_unpinned(ctx: Any) -> None:
    """Warn about unpinned direct dependencies; transitive ones are verbose (#4183).

    The user can pin only what their apm.yml declares. A transitive
    dependency is chosen by the package that declares it, so it is reported
    only in verbose output, naming that package.
    """
    direct, transitive = _unpinned_entries(ctx)
    if direct:
        noun = "dependency" if len(direct) == 1 else "dependencies"
        ctx.diagnostics.warn(
            f"{len(direct)} {noun} unpinned: {_name_list(direct)} -- {UNPINNED_HINT}"
        )
    elif not transitive:
        noun = "dependency" if ctx.unpinned_count == 1 else "dependencies"
        ctx.diagnostics.warn(f"{ctx.unpinned_count} {noun} unpinned -- {UNPINNED_HINT}")
    verbose = bool(getattr(ctx.diagnostics, "verbose", False)) or bool(
        getattr(getattr(ctx, "logger", None), "verbose", False) is True
    )
    if transitive and verbose:
        noun = "dependency" if len(transitive) == 1 else "dependencies"
        ctx.diagnostics.info(
            f"{len(transitive)} transitive {noun} unpinned: {_name_list(transitive)} -- "
            "apm.lock.yaml pins the resolved commit; the declaring package chooses "
            "its version, or declare it in apm.yml at that commit to override"
        )


def _declares_empty_team(project_root: Path) -> bool:
    """Whether apm.yml declares ``targets: []`` (lenient: unreadable means no)."""
    from apm_cli.core.scope import manifest_file
    from apm_cli.models.manifest_targets import read_manifest_target_declaration

    try:
        declaration = read_manifest_target_declaration(manifest_file(project_root), lenient=True)
    except Exception:
        return False
    return declaration is not None and declaration.empty_team


def _compile_hint_targets(
    targets: Iterable[object],
    *,
    user_scope: bool,
    scoped_instructions_only: bool = False,
    exclude_families: frozenset[str] = frozenset(),
    project_root: Path | None = None,
) -> tuple[list[str], frozenset[str]]:
    """Return display names and compiler families that need root-context hints.

    Under an empty team (*project_root*'s ``targets: []``) compile writes only a
    harness's personal instruction file, so a harness without one is never named:
    its ``apm compile --target`` would compile nothing (G1/J34 S4).
    """
    personal_only = project_root is not None and _declares_empty_team(project_root)
    target_names: list[str] = []
    families: set[str] = set()
    seen: set[str] = set()
    for target in targets:
        scoped = target.for_scope(user_scope=user_scope)
        if scoped is None:
            continue
        if personal_only and not getattr(scoped, "personal_instruction_file", None):
            continue
        if scoped.name.lower() in _ROOT_CONTEXT_HINT_EXCLUDED_TARGETS:
            continue
        if scoped.compile_family not in _ROOT_CONTEXT_ONLY_FAMILIES - exclude_families:
            continue
        if scoped_instructions_only and not scoped.include_scoped_in_user_root_context:
            continue
        families.add(scoped.compile_family)
        if scoped.name not in seen:
            seen.add(scoped.name)
            target_names.append(scoped.name)
    return target_names, frozenset(families)


def _root_context_outputs(families: frozenset[str]) -> list[str]:
    """Return root context filenames produced for compiler families."""
    from apm_cli.core.target_detection import (
        should_compile_agents_md,
        should_compile_claude_md,
        should_compile_gemini_md,
    )

    outputs: list[str] = []
    if should_compile_agents_md(families):
        outputs.append("AGENTS.md")
    if should_compile_claude_md(families):
        outputs.append("CLAUDE.md")
    if should_compile_gemini_md(families):
        outputs.append("GEMINI.md")
    return outputs


def _iter_dep_instruction_files(apm_modules: Path, diagnostics=None) -> Iterator[str]:
    """Yield ``apm_modules``-relative compile-input instruction files.

    Scans ``apm_modules/`` for ``*.instructions.md`` files under any
    ``.apm/instructions/`` subdirectory, which is where ``_copy_local_package``
    and the bundle staging logic place compile-only instruction files.  Links
    that resolve outside ``apm_modules`` are skipped (and reported when
    *diagnostics* is given).  Imports stay lazy to keep the common no-hint
    path lightweight.
    """
    from apm_cli.utils.path_security import PathTraversalError, ensure_path_within

    apm_modules = apm_modules.resolve()
    if not apm_modules.is_dir():
        return

    for found in apm_modules.rglob("*.instructions.md"):
        relative_found = found.relative_to(apm_modules).as_posix()
        try:
            candidate = ensure_path_within(found, apm_modules)
        except PathTraversalError:
            if diagnostics is not None:
                diagnostics.warn(
                    "Ignored unsafe instruction link that resolves outside "
                    f"apm_modules: {relative_found}"
                )
            continue
        if not candidate.is_file():
            continue
        parts = candidate.parts
        try:
            idx = parts.index(".apm")
        except ValueError:
            continue
        if idx + 1 < len(parts) and parts[idx + 1] == "instructions":
            yield relative_found


def _has_dep_instruction_files(ctx: InstallContext) -> bool:
    """Return True if any installed dep directory contains ``.instructions.md`` files.

    The all-modules scan is intentionally conservative: after any successful
    install, every dependency instruction must be represented in the next
    compile.  Diagnostics are optional at this boundary: the hint must work
    for a context that carries none (unsafe links are then skipped silently).
    """
    apm_modules = ctx.apm_modules_dir or (ctx.project_root / "apm_modules")
    diagnostics = getattr(ctx, "diagnostics", None)
    return any(True for _ in _iter_dep_instruction_files(apm_modules, diagnostics))


def _project_compile_hint(
    target_names: list[str],
    families: frozenset[str],
    verb: str,
    project_root: Path,
    *,
    personal_files: tuple[str, ...] = (),
) -> str:
    """Render the single project-scope ``apm compile`` hint line (a command that runs:
    under an empty team it names the harness, G1/J34 S4). With *personal_files*, only
    those may still carry the instructions, so the line says they may be stale."""
    from apm_cli.core.remediation import runnable_compile

    targets = ", ".join(target_names)
    outputs = " / ".join(personal_files or _root_context_outputs(families))
    from apm_cli.compilation.agents_md_check import root_context_compile_remedy

    remedy = runnable_compile(
        root_context_compile_remedy(outputs), project_root, target_names, personal_outputs=True
    )
    advice = remedy.sentence()
    if personal_files:
        return f"Instructions {verb} for {targets}; {outputs} may be stale. {advice}"
    return f"Instructions {verb} for {targets}. {advice}"


def _report_rules_moved_to_agents_md(ctx: InstallContext) -> None:
    """Name each Claude rule this install retired because AGENTS.md now carries it (#5343)."""
    from apm_cli.utils.diagnostics import printable_ascii_text
    from apm_cli.utils.paths import portable_relpath

    integrator = (getattr(ctx, "integrators", None) or {}).get("instruction")
    carried = getattr(integrator, "agents_md_carried", None)
    if not isinstance(carried, dict) or ctx.dry_run or not ctx.logger:
        return
    root = Path(ctx.project_root)
    for rule, agents_md in sorted(carried.items()):
        if rule.exists():
            continue  # kept (edited by hand or not owned): nothing moved
        ctx.logger.info(
            f"Retired {printable_ascii_text(portable_relpath(rule, root))}: "
            f"{printable_ascii_text(portable_relpath(agents_md, root))} now carries it "
            "for Claude Code.",
            symbol="info",
        )


def _hint_project_compile_needed(ctx: InstallContext) -> None:
    """Hint to run ``apm compile`` after installing packages with compile-only instructions.

    Fires on project-scope installs (not global) when BOTH conditions hold:

    1. At least one active target stores instructions via the compile pipeline
       (``compile_family`` is in :data:`_ROOT_CONTEXT_ONLY_FAMILIES`, e.g. gemini,
       agents, claude) -- i.e. instructions are NOT written to a per-file rules
       directory during ``apm install``.
    2. At least one installed dependency directory contains ``.instructions.md``
       files under its ``.apm/instructions/`` subtree.

    It also fires whenever install routed a Claude instruction -- local
    ``.apm/`` ones included -- to compiled ``AGENTS.md`` instead of
    ``.claude/rules/`` (#3939) and no compiled ``AGENTS.md`` carries it yet:
    until ``apm compile`` runs, Claude Code has no copy of it. A no-op
    reinstall after compile stays quiet.

    No file is written.  Compilation stays explicit: the user runs
    ``apm compile`` to materialise AGENTS.md / GEMINI.md / CLAUDE.md.
    """
    if ctx.dry_run:
        return
    routed = getattr(
        (getattr(ctx, "integrators", None) or {}).get("instruction"), "agents_md_stale", None
    )
    routed_to_agents_md = isinstance(routed, set) and bool(routed)
    if ctx.installed_count == 0 and not routed_to_agents_md:
        return

    target_names, families = _compile_hint_targets(
        ctx.targets, user_scope=False, project_root=ctx.project_root
    )
    if not target_names:
        return

    if not routed_to_agents_md:
        apm_modules = ctx.apm_modules_dir or (ctx.project_root / "apm_modules")
        files = frozenset(
            _iter_dep_instruction_files(apm_modules, getattr(ctx, "diagnostics", None))
        )
        if not files:
            return
        if not (
            families & _RULES_FED_FAMILIES and _claude_pending(apm_modules, files, ctx.project_root)
        ):
            target_names, families = _compile_hint_targets(
                ctx.targets,
                user_scope=False,
                exclude_families=_RULES_FED_FAMILIES,
                project_root=ctx.project_root,
            )
            if not target_names:
                return

    if ctx.logger:
        hint = _project_compile_hint(target_names, families, "installed", ctx.project_root)
        ctx.logger.info(hint, symbol="info")


@dataclass(frozen=True)
class CompileInputSnapshot:
    """Compile-input instructions present before a project-scope removal."""

    target_names: tuple[str, ...] = ()
    families: frozenset[str] = frozenset()
    instruction_files: frozenset[str] = frozenset()
    project_root: Path | None = None
    targets: tuple = ()
    # Instruction files a compiled AGENTS.md Claude loads carries (G4/G9 S3).
    claude_carried: frozenset[str] = frozenset()
    # Your personal instruction files, when they alone carry the instructions (no
    # team AGENTS.md compile recorded): the removal hint says they may be stale.
    personal_files: tuple[str, ...] = ()


def snapshot_compile_inputs(
    project_root: Path, explicit_target: str | list[str] | None, apm_modules: Path
) -> CompileInputSnapshot:
    """Record compile-input instructions before ``apm uninstall`` / ``apm prune``.

    Targets come from the same declaration ``apm install`` resolves.  The scan
    is skipped when no active target compiles root context files, so the
    common native-rules path stays cheap.  Never raises: a hint must not break
    the removal it follows.
    """
    from apm_cli.integration.targets import resolve_targets

    try:
        targets = resolve_targets(
            project_root, explicit_target=explicit_target, create_config=False
        )
    except Exception:
        return CompileInputSnapshot()
    target_names, families = _compile_hint_targets(
        targets, user_scope=False, project_root=Path(project_root)
    )
    if not target_names:
        return CompileInputSnapshot()
    files = frozenset(_iter_dep_instruction_files(apm_modules))
    carried, personal_files = (
        _claude_carried(apm_modules, files, Path(project_root))
        if families & _RULES_FED_FAMILIES
        else (frozenset(), ())
    )
    return CompileInputSnapshot(
        tuple(target_names),
        families,
        files,
        Path(project_root),
        tuple(targets),
        carried,
        personal_files,
    )


def _dep_instruction_scopes(apm_modules: Path, files: frozenset[str]) -> Iterator[tuple]:
    """``(relative, (applyTo, body))`` per dependency instruction; ``None`` when unreadable."""
    from apm_cli.integration.instruction_integrator import InstructionIntegrator
    from apm_cli.utils.sealed_probe import read_package_text

    for relative in sorted(files):
        try:
            metadata, body = InstructionIntegrator._parse_frontmatter(
                read_package_text(apm_modules / relative)
            )
        except Exception:
            yield relative, None
            continue
        yield relative, (metadata.get("applyTo"), body)


def _claude_pending(apm_modules: Path, files: frozenset[str], project_root: Path) -> bool:
    """Whether a compile would add one of *files* to what Claude reads (G4/G9 S3).

    True when a root ``AGENTS.md`` (any author) has no ``CLAUDE.md`` beside it yet:
    compile writes one that imports it. Otherwise true for an instruction install
    routes to AGENTS.md that no compiled AGENTS.md Claude loads carries yet,
    whichever install deployed it; never when a hand-authored root keeps every
    instruction in ``.claude/rules/``. An unreadable one counts. cost: one frontmatter read per dependency instruction, only when a
    Claude target is active.
    """
    from apm_cli.compilation.claude_agents_md import (
        CompiledCoverage,
        claude_agents_md_blocker,
        routes_to_agents_md,
    )

    claude_md = project_root / "CLAUDE.md"
    if (project_root / "AGENTS.md").is_file() and not (
        claude_md.is_symlink() or claude_md.exists()
    ):
        return True  # compile writes the CLAUDE.md that imports it (J34 step 2)
    cache: dict = {}
    if claude_agents_md_blocker(project_root, cache) is not None:
        return False
    coverage = CompiledCoverage(project_root)
    for _relative, scope in _dep_instruction_scopes(apm_modules, files):
        if scope is None:
            return True
        apply_to, body = scope
        if routes_to_agents_md(apply_to, project_root, cache=cache) and not coverage.has(
            apply_to, body
        ):
            return True
    return False


def _claude_carried(
    apm_modules: Path, files: frozenset[str], project_root: Path
) -> tuple[frozenset[str], tuple[str, ...]]:
    """The *files* a compiled file Claude loads may still carry: a routed instruction
    once APM has compiled an ``AGENTS.md`` here (its recorded version may be older
    than the installed one), or any one in your personal instruction file, plus those
    personal files when they alone carry them."""
    from apm_cli.compilation.claude_agents_md import routes_to_agents_md
    from apm_cli.compilation.personal_instructions import instruction_paths
    from apm_cli.core.agents_md_compile_record import read_record

    try:
        personal = tuple(instruction_paths(project_root))
    except Exception:  # unreadable personal state: keep the remedy rather than guess
        personal = ("your personal instruction file",)
    compiled = bool(read_record(project_root))
    if personal:
        return files, () if compiled else personal
    if not compiled:
        return frozenset(), ()
    return frozenset(
        relative
        for relative, scope in _dep_instruction_scopes(apm_modules, files)
        if scope is None or routes_to_agents_md(scope[0])
    ), ()


def hint_compile_after_removal(
    snapshot: CompileInputSnapshot, apm_modules: Path, logger: CommandLogger
) -> None:
    """Hint to run ``apm compile`` when a removal dropped compile-input instructions.

    The compiled root context files (AGENTS.md / GEMINI.md) still carry the
    removed instructions until the next compile.  Compilation stays explicit:
    no file is written or recompiled here.
    """
    if not snapshot.instruction_files:
        return
    removed = snapshot.instruction_files - frozenset(_iter_dep_instruction_files(apm_modules))
    if not removed:
        return
    target_names, families = list(snapshot.target_names), snapshot.families
    if snapshot.targets and not removed & snapshot.claude_carried:
        # Claude dropped these with their .claude/rules/ copies; no AGENTS.md carries them.
        target_names, families = _compile_hint_targets(
            snapshot.targets,
            user_scope=False,
            exclude_families=_RULES_FED_FAMILIES,
            project_root=snapshot.project_root,
        )
        if not target_names:
            return
    root = snapshot.project_root or apm_modules.parent
    if snapshot.personal_files and removed & snapshot.claude_carried:
        # Only your personal file may still carry them (QL, #6993 T2): say so plainly.
        message = _project_compile_hint(
            target_names, families, "removed", root, personal_files=snapshot.personal_files
        )
    else:
        message = _project_compile_hint(target_names, families, "removed", root)
    logger.info(message, symbol="info")


def _recorded_instruction_lists(ctx: InstallContext) -> Any:
    """Package root -> its instruction list: this run's, else the store's hint record (#5838)."""
    import os

    from apm_cli.cache.deploy_store import DeployStore

    stores: list = []

    def lookup(root: str) -> list | None:
        entry = ctx.root_context_lists.get(os.path.normpath(root))
        if entry is None:
            return None
        key, entries = entry
        if entries is not None:
            return entries
        if not stores:
            stores.append(DeployStore.open_default())
        return stores[0].instruction_record(key) if stores[0] is not None else None

    return lookup


def _hint_global_root_context(ctx: InstallContext) -> None:
    """Print a one-line hint pointing at ``apm compile -g`` after ``install -g``.

    The hint is emitted only when BOTH conditions hold:

    1. At least one global (apply_to-less) instruction was installed under the
       user-scope ``apm_modules`` tree.
    2. At least one active target is root-context-only -- its user-scope
       ``compile_family`` is in :data:`_ROOT_CONTEXT_ONLY_FAMILIES`.

    No file is written.  Compilation stays explicit: the user runs
    ``apm compile -g`` to materialise the root context files.  Imports are
    kept lazy to avoid pulling the compilation package into the hot install
    path and to prevent import cycles.
    """
    if ctx.dry_run or not ctx.logger:
        return
    if not _compile_hint_targets(ctx.targets, user_scope=True)[0]:
        return  # no root-context-only target can print the hint: skip the walk (#5838)

    from apm_cli.compilation.user_root_context import global_instruction_presence
    from apm_cli.core.scope import InstallScope, get_apm_dir

    source_root = get_apm_dir(InstallScope.USER)
    include_scoped = any(
        scoped is not None and scoped.include_scoped_in_user_root_context
        for target in ctx.targets
        if (scoped := target.for_scope(user_scope=True)) is not None
    )
    found, any_global = global_instruction_presence(
        source_root,
        include_scoped=include_scoped,
        package_lists=_recorded_instruction_lists(ctx),
    )
    if not found:
        return

    target_names, _ = _compile_hint_targets(
        ctx.targets,
        user_scope=True,
        scoped_instructions_only=not any_global,
    )
    if not target_names:
        return

    covered, undeclared, declaration = _split_by_declaration(target_names, source_root)
    advice = []
    if covered:
        advice.append(USER_ROOT_CONTEXT_COMPILE.bind(targets=", ".join(covered)))
    if undeclared:
        from apm_cli.compilation.root_context_protection import _user_display
        from apm_cli.core.scope import manifest_file

        manifest = _user_display(manifest_file(source_root))
        targets = ", ".join(undeclared)
        change: str | None = f"add {targets} to targets:"
        if declaration is not None and declaration.spelling == "target":
            # target: and targets: cannot both be declared: the declaration owner
            # respells it (None: no targets: list deploys the same, so no advice).
            listed = declaration.targets_replacement(user_scope=True, adding=tuple(undeclared))
            change = (
                None if listed is None else f"replace target: with targets: [{', '.join(listed)}]"
            )
        if change is not None:
            advice.append(
                USER_ROOT_CONTEXT_DECLARE.bind(targets=targets, change=change, manifest=manifest)
            )
    for remedy in advice:
        message = f"Applicable instructions are available. {remedy.sentence()}"
        ctx.logger.info(message, symbol="info")


def _split_by_declaration(names: list[str], source_root: Path) -> tuple[list[str], list[str], Any]:
    """Split hinted targets into those 'apm compile -g' writes and those it skips (#6572).

    ``apm compile -g`` writes only the targets the user manifest declares, or
    every target when it declares none. A manifest it cannot read leaves the
    hint unchanged: ``apm compile -g`` then reports the manifest problem itself.
    Also returns the user manifest's target declaration (``None`` when absent).
    """
    import yaml

    from apm_cli.compilation.user_root_context import compile_target_declaration
    from apm_cli.core.errors import TargetResolutionError
    from apm_cli.core.target_catalog import normalize_target_name
    from apm_cli.models.manifest_io import InvalidManifestError

    try:
        declared, declaration = compile_target_declaration(source_root)
    except (OSError, yaml.YAMLError, InvalidManifestError, TargetResolutionError):
        return names, [], None
    if declared is None:
        return names, [], declaration
    written = {normalize_target_name(name) for name in declared}
    covered = [name for name in names if normalize_target_name(name) in written]
    return covered, [name for name in names if name not in covered], declaration


def _hint_project_trust(ctx: InstallContext) -> None:
    """Print each active target's registry ``trust_hint`` after a project install.

    A project deploying only its own ``.apm`` skills or prompts installs no
    dependency, yet still writes files the harness gates behind trust.
    """
    if ctx.dry_run or not ctx.logger or not (ctx.installed_count or ctx.local_files_changed):
        return
    hints = (getattr(t, "trust_hint", None) for t in ctx.targets)
    emit_trust_hints(hints, lambda hint: ctx.logger.info(hint, symbol="info"))


def emit_trust_hints(hints: Any, info: Any) -> None:
    """Print each distinct harness trust hint once per command (package and MCP stages)."""
    from apm_cli.core.invocation_memo import invocation_memo

    shown = invocation_memo("harness-trust-hints")
    for hint in dict.fromkeys(hint for hint in hints if hint):
        if shown is not None and shown.setdefault(hint, False):
            continue
        if shown is not None:
            shown[hint] = True
        info(hint)


def _report_skill_read_overlap(ctx: InstallContext) -> None:
    """Print one line naming each harness that reads a skill from two written folders."""
    if ctx.dry_run or not ctx.logger:
        return
    from apm_cli.install.skill_read_overlap import report_skill_read_overlap

    entries = [entry for files in ctx.package_deployed_files.values() for entry in files]
    report_skill_read_overlap(
        ctx.logger,
        [*entries, *ctx.local_deployed_files],
        (target.name for target in ctx.targets),
        root=Path(ctx.project_root),
    )


def _warn_nested_dependency_instructions(ctx: InstallContext) -> None:
    """One warning per dependency whose sub-folder instructions are skipped (#7574).

    Runs after the lockfile is written, so a first install knows its transitive
    dependencies. The fast paths print the same lines (install/fast_output.py).
    """
    from apm_cli.primitives.discovery import unread_instruction_notices

    lock = getattr(ctx, "final_lockfile", None)  # unset by a dry run and by apm lock
    if lock is None or ctx.diagnostics is None:
        return
    for line in unread_instruction_notices(Path(ctx.project_root), ctx.apm_package, lock):
        ctx.diagnostics.warn(line)


def run(ctx: InstallContext) -> InstallResult:
    """Emit verbose stats, fallback success, unpinned warning, and return final result."""
    # Show integration stats (verbose-only when logger is available)
    if ctx.total_links_resolved > 0:
        if ctx.logger:
            ctx.logger.verbose_detail(f"Resolved {ctx.total_links_resolved} context file links")

    if ctx.total_commands_integrated > 0:
        if ctx.logger:
            ctx.logger.verbose_detail(f"Integrated {ctx.total_commands_integrated} command(s)")

    if ctx.total_hooks_integrated > 0:
        if ctx.logger:
            ctx.logger.verbose_detail(f"Integrated {ctx.total_hooks_integrated} hook(s)")

    if ctx.total_instructions_integrated > 0:
        if ctx.logger:
            ctx.logger.verbose_detail(
                f"Integrated {ctx.total_instructions_integrated} instruction(s)"
            )

    # Summary is now emitted by the caller via logger.install_summary()
    if not ctx.logger:
        _rich_success(f"Installed {ctx.installed_count} APM dependencies")

    # A converged run changed nothing, so it repeats no unpinned notice (#4184).
    if ctx.unpinned_count and ctx.installed_count:
        _warn_unpinned(ctx)

    # Post-install hints: remind the user to run ``apm compile`` when
    # instructions land in deps but are not written to a per-file rules
    # directory (compile-only targets such as gemini, agents, claude).
    from apm_cli.core.scope import InstallScope

    if ctx.scope is InstallScope.USER:
        _hint_global_root_context(ctx)
        _report_skill_read_overlap(ctx)
    elif ctx.scope is InstallScope.PROJECT:
        _warn_nested_dependency_instructions(ctx)
        _report_rules_moved_to_agents_md(ctx)
        _hint_project_compile_needed(ctx)
        _hint_project_trust(ctx)

    _report_kept_overwrites(ctx)
    _disclose_absolute_anchors(ctx)

    from apm_cli.install.outcome import result_from_install_context

    return result_from_install_context(ctx)


def _disclose_absolute_anchors(ctx: InstallContext) -> None:
    """One [i] line per absolute anchored_local_path this run writes to the lockfile (#2818 G4)."""
    refs = getattr(ctx, "deps_to_install", None) or ()
    if not refs:
        return
    from apm_cli.install.service import InstallService

    if InstallService.frozen_disposition(ctx).withhold_lockfile_writes:
        return  # a --frozen replay writes no lock entry
    from apm_cli.deps.local_identity import absolute_anchor_disclosures

    for line in absolute_anchor_disclosures(refs, getattr(ctx, "existing_lockfile", None)):
        if ctx.logger is not None:
            ctx.logger.info(line, symbol="info")
        else:
            _rich_info(line, symbol="info")


def kept_overwrites_fail_install(ctx: InstallContext) -> bool:
    """Whether finalize will fail this install on kept managed files (#4360)."""
    kinds = getattr(ctx, "kept_overwrite_kinds", {})
    return any(kinds.get(entry) != "drift" for _owner, entry in ctx.kept_overwrites or ())


def _report_kept_overwrites(ctx: InstallContext) -> None:
    """Fail on managed files install kept without deployment evidence (#4360).

    The lockfile already keeps their prior entries; the files written this
    run are recorded, so the lockfile matches the project.
    """
    if not ctx.kept_overwrites:
        return
    from apm_cli.core.deployment_personal import personal_edit_refusal
    from apm_cli.core.scope import InstallScope
    from apm_cli.integration.base_integrator import kept_edit_message

    user_scope = ctx.scope is InstallScope.USER
    kinds = getattr(ctx, "kept_overwrite_kinds", {})
    blocking = 0
    for owner, entry in ctx.kept_overwrites:
        kind = kinds.get(entry)
        # Under deny, the one refusal line names the policy (#6608 R17c, E2 7e001634).
        message = personal_edit_refusal(None, entry) or kept_edit_message(
            entry, user_scope=user_scope, proven_edit=kind is not None
        )
        if kind == "drift":
            # A user edit with nothing new to deploy: kept and reported, not a failure.
            ctx.diagnostics.warn(message, package=owner)
            continue
        blocking += 1
        ctx.diagnostics.error(message, package=owner)
    if blocking and ctx.logger is not None:
        ctx.logger.kept_overwrites(blocking, ctx.kept_overwrite_written)
