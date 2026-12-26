"""Context link resolution for APM primitives.

Resolves markdown links to context files across the APM lifecycle:
- Installation: Rewrite links when copying from dependencies
- Compilation: Rewrite links when generating AGENTS.md
- Runtime: Resolve links when executing prompts

Following KISS principle - simple, pragmatic implementation.
"""

import builtins
import functools
import os
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from apm_cli.utils.diagnostics import printable_ascii_text
from apm_cli.utils.path_security import PathTraversalError, ensure_path_within
from apm_cli.utils.paths import portable_link_relpath, portable_relpath

# CRITICAL: Shadow Click commands to prevent namespace collision
set = builtins.set
list = builtins.list
dict = builtins.dict


# A compile-lookup probe that refuses the link: it stays as written (#7162).
_REFUSED = object()
# The longest file or folder name, in bytes, that filesystems accept (NAME_MAX).
_NAME_MAX = 255


class DeploymentFrame(tuple):
    """``(replay root, live deploy root)``, plus each external replay root's live root.

    Audit replay renders an external harness root (``CLAUDE_CONFIG_DIR``, a
    dotfiles-linked ``~/.claude``) under its own scratch folder; link text must
    still be computed where install deployed it (#7481). Unpacks as the pair.
    """

    externals: tuple[tuple[Path, Path], ...]

    def __new__(cls, replay: Path, live: Path, externals=()) -> "DeploymentFrame":
        frame = super().__new__(cls, (replay, live))
        frame.externals = tuple(sorted(externals, key=lambda pair: -len(pair[0].parts)))
        return frame

    def to_live(self, path: Path, *, resolve: bool = False) -> Path | None:
        """Where *path*, written under a replay root, lives after install, or ``None``."""
        for replay, live in (*self.externals, (self[0], self[1])):
            base = replay.resolve() if resolve else replay
            if path.is_relative_to(base):
                return (live.resolve() if resolve else live) / path.relative_to(base)
        return None

    def __truediv__(self, rel: str) -> Path:
        """Where *rel* under the replay root lives after install: a user-scope hook
        command names the live script path install -g wrote (#7543)."""
        return self.to_live(self[0] / rel) or self[1] / rel

    def to_replay(self, live_path: Path) -> Path | None:
        """Where an external target's live *live_path* was replayed, or ``None``."""
        found = [
            (live, replay) for replay, live in self.externals if live_path.is_relative_to(live)
        ]
        if not found:
            return None
        live, replay = max(found, key=lambda pair: len(pair[0].parts))
        return replay / live_path.relative_to(live)


def _to_live(frame: tuple[Path, Path], path: Path, *, resolve: bool = False) -> Path | None:
    """The live location of *path* under a plain pair or a :class:`DeploymentFrame`."""
    return DeploymentFrame(*frame, getattr(frame, "externals", ())).to_live(path, resolve=resolve)


@dataclass
class MissingContextLink:
    """A diagnostic, without a regex match holding the entire document alive."""

    position: int
    path: str
    label: str
    link_index: int = 0  # Negative after rendering, relative to the last Markdown link.

    @classmethod
    def from_match(cls, match: re.Match[str], link_index: int = 0) -> "MissingContextLink":
        # In a YAML list like ['[doc](path)'], the raw match starts at the list
        # bracket. The label ends at the same ']' before and after YAML decoding.
        label = match[1]
        if label.lstrip().startswith(("'", '"')):
            label = label.partition("[")[2] or label
        return cls(match.end(1), match[2], label, link_index)

    @property
    def message(self) -> str:
        return _missing_link_message(self.path, self.label)


@dataclass
class LinkResolutionContext:
    """Context for resolving links during different APM operations."""

    source_file: Path  # File containing the link
    source_location: Path  # Original location (directory)
    target_location: Path  # Where file will live (directory or file)
    base_dir: Path  # Project root
    available_contexts: builtins.dict[str, Path]  # Map of context name -> actual path
    # Authoritative source-package root (e.g. apm_modules/<owner>/<repo>/ or
    # apm_modules/_local/<name>/). When set, in-package asset links may be
    # rewritten to point at the package's install location. None disables
    # generalized asset rewriting (compile path, legacy callers).
    package_root: Path | None = None
    # Whether to attempt generalized in-package asset link rewriting (#1147).
    # Only enabled by ``resolve_links_for_installation`` where source/target
    # are a true 1:1 pair. Compilation must leave this False because the
    # source_file is a synthetic AGENTS.md output dir, not per-link provenance.
    enable_asset_rewrite: bool = False
    # Compile lookup (#6035): a context link resolves from the file holding it
    # first; the name registry is a fallback only when one package ships the name.
    compile_lookup: bool = False
    # Source subtree copied whole to the target. Relative links whose targets
    # stay inside this subtree already resolve after copy and should remain
    # portable bundle-local links.
    preserved_source_root: Path | None = None
    # Source package in the deployment output frame; package_root remains the
    # real source tree. Audit replay sets the live install path for dependencies
    # (with deployment_frame) and scratch for the project self-entry (without).
    deployment_package_root: Path | None = None
    # (replay output root, live deploy root). Audit replay writes under the
    # first but renders asset links as if the target lived under the second,
    # matching install wherever apm_modules sits (#3901).
    deployment_frame: tuple[Path, Path] | None = None
    # Resolved source file -> where this install deploys it (e.g. a sibling
    # skill under .agents/skills/). Wins over the apm_modules projection so
    # committed deployed files link to committed files (#5523).
    deployed_link_targets: Mapping[Path, Path] | None = None
    # A missing target under a normalized plugin's ``.apm/skills/<name>/`` -> the
    # skill source the one-copy layout keeps (#5838); asked only on a miss.
    skill_mirror_source: Callable[[Path], Path | None] | None = None
    # Install defers diagnostics until this render is actually deployed (#7252).
    missing_contexts: list[MissingContextLink] | None = None
    link_count: int = 0


def _resolved_or_none(path: Path) -> Path | None:
    """*path* resolved, or None when the filesystem cannot answer for it: a symlink
    loop (RuntimeError before Python 3.13, OSError after), a name too long, a NUL.
    Install's lookups then leave the link as written, as compile does (#7228, #7249)."""
    try:
        return path.resolve()
    except (OSError, ValueError, RuntimeError):
        return None


def _missing_link_message(path: str, label: str) -> str:
    return f"Referenced file not found: {path} (in link '{label}')"


def _omit_inline_examples(content: str, missing: list[MissingContextLink] | None) -> None:
    """Filter diagnostics only, keeping the original link indices and rendered bytes."""
    if not missing or "`" not in content:
        return
    # Pair equal-length backtick runs on one line. Visit spans and links in source order.
    spans = re.finditer(r"(?<![\\`])(`+)(?!`).*?(?<!`)\1(?!`)", content)
    span = next(spans, None)
    kept = []
    for link in missing:
        while span and span.end() <= link.position:
            span = next(spans, None)
        if not span or link.position < span.start():
            kept.append(link)
    missing[:] = kept


def _yaml_link_positions(raw: str, value: str) -> dict[int, int]:
    """Pair closing brackets in a decoded scalar with their authored positions."""
    # Double-quoted YAML can escape ']' itself. Skip escaped backslashes.
    pattern = r"\]"
    if raw.startswith(('"', "&", "!")) and raw.endswith('"'):
        pattern = r"\]|\\\\|\\(?:x5|u005|U0000005)[dD]"
    decoded = [i for i, ch in enumerate(value) if ch == "]"]
    authored = [m.start() for m in re.finditer(pattern, raw) if m[0] != "\\\\"]
    # The node's prefix may include a tag, an anchor and comments.
    return dict(zip(reversed(decoded), reversed(authored), strict=False))


def is_external_url(path: str) -> bool:
    """Whether a link target is an external URL the resolver never rewrites.

    Security: only http/https URLs with a host are external. Every other
    scheme (javascript:, data:, file:, ...) and ``http:relative/path`` is an
    internal path.
    """
    try:
        parsed = urlparse(path.strip())
    except Exception:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


# The path part of each Markdown link target, as UnifiedLinkResolver.LINK_PATTERN reads
# the whole target and _split_link_target leaves a ``#``/``?`` suffix outside it: the
# one target spelling the renderer writes and the earlier-spelling proof pairs (#7410).
# Whitespace is part of the path (a spaced HOME), so a ``"title"`` stays in it, as the
# renderer leaves such a target unchanged.
LINK_PATH_TARGET = re.compile(r"\]\((<[^>#?]*>|[^()#?]*(?:\([^()#?]*\)[^()#?]*)+|[^()#?]+)")


class UnifiedLinkResolver:
    """Resolves markdown links across all APM operations.

    Simple implementation focusing on:
    - Registering available context files from .apm/ and apm_modules/
    - Rewriting links to point directly to source locations
    - No copying needed - links point to actual files
    """

    # Regex for markdown links: [text](path). The target may carry one level of
    # balanced parentheses, as in a ``manual(v2).context.md`` filename (#7705).
    LINK_PATTERN = re.compile(r"\[([^\]]+)\]\((<[^>]*>|[^()]*(?:\([^()]*\)[^()]*)+|[^()]+)\)")

    # Context file extensions we handle
    CONTEXT_EXTENSIONS = {".context.md", ".memory.md"}  # noqa: RUF012

    def __init__(self, base_dir: Path):
        """Initialize link resolver.

        Args:
            base_dir: Project root directory
        """
        self.base_dir = Path(base_dir)
        self.context_registry: builtins.dict[str, Path] = {}
        # Every file per bare name, and the names compile found ambiguous (#6035).
        self.context_candidates: builtins.dict[str, builtins.list[Path]] = {}
        self.ambiguous_links: builtins.dict[str, tuple[Path, ...]] = {}
        # (linking file, link) pairs whose path leaves the linking package (#6035).
        self.escaped_links: builtins.set[tuple[str, str]] = builtins.set()
        # Authoritative source-package root, set by integrators after
        # init_link_resolver(). Used by generalized in-package asset
        # rewriting (#1147). None for compile / legacy callers disables
        # the generalization safely.
        self.package_root: Path | None = None
        self.deployment_package_root: Path | None = None
        self.deployment_frame: tuple[Path, Path] | None = None
        self.deployed_link_targets: Mapping[Path, Path] | None = None
        self.skill_mirror_source: Callable[[Path], Path | None] | None = None
        # The install's scope, set by the integrator (init_link_resolver) from the
        # integration entry's authoritative scope; picks the link rule (#7410).
        self.user_scope = False

    def register_contexts(self, primitives) -> None:
        """Build registry of all available context files.

        Registers contexts by:
        1. Simple filename: "api-standards.context.md" -> path
        2. Qualified name (for dependencies): "company/standards:api.context.md" -> path

        Args:
            primitives: Collection of discovered primitives (PrimitiveCollection)
        """
        self.context_candidates = {}
        for context in primitives.contexts:
            filename = context.file_path.name

            # Register by simple filename
            self.context_registry[filename] = context.file_path
            self._add_candidate(context.file_path)

            # If from dependency, also register with qualified name
            if context.source and context.source.startswith("dependency:"):
                package = context.source.replace("dependency:", "")
                qualified_name = f"{package}:{filename}"
                self.context_registry[qualified_name] = context.file_path
        # A shadowed same-name file is never the registry's answer, but it makes
        # the bare name ambiguous for compile (#6035).
        shadowed = getattr(primitives, "shadowed_contexts", None)
        for context in shadowed if isinstance(shadowed, list) else ():
            self._add_candidate(context.file_path)

    def _add_candidate(self, path: Path) -> None:
        candidates = self.context_candidates.setdefault(path.name, [])
        if path.resolve() not in {known.resolve() for known in candidates}:
            candidates.append(path)

    def resolve_links_for_installation(
        self,
        content: str,
        source_file: Path,
        target_file: Path,
        preserved_source_root: Path | None = None,
        *,
        missing_contexts: list[MissingContextLink] | None = None,
    ) -> str:
        """Resolve links when copying files during installation.

        Called when copying .prompt.md/.agent.md/.instructions.md from
        ``apm_modules/`` to the host's deploy directory (e.g. ``.github/``).

        Two rewrite passes apply:

        1. Context/memory link rewriting (existing behaviour).
        2. Generalized in-package asset link rewriting (#1147), enabled
           when ``self.package_root`` is set. Rewrites any relative link
           whose target file exists inside the source package tree to a
           stable path under ``apm_modules/`` so the deployed file's
           sibling references survive the host-tool path split.

        Args:
            content: File content to process
            source_file: Original file path in apm_modules/
            target_file: Target path in .github/
            preserved_source_root: Source subtree copied intact with the target.
            missing_contexts: Collect offsets and messages for missing context links.

        Returns:
            Content with resolved links
        """
        ctx = LinkResolutionContext(
            source_file=source_file,
            source_location=source_file.parent,
            target_location=target_file.parent,
            base_dir=self.base_dir,
            available_contexts=self.context_registry,
            package_root=self.package_root,
            enable_asset_rewrite=self.package_root is not None,
            preserved_source_root=preserved_source_root,
            deployment_package_root=self.deployment_package_root,
            deployment_frame=self.deployment_frame,
            deployed_link_targets=self.deployed_link_targets,
            skill_mirror_source=self.skill_mirror_source,
            missing_contexts=missing_contexts,
        )

        rendered = self._rewrite_markdown_links(content, ctx)
        _omit_inline_examples(content, missing_contexts)
        # Converters may replace the header, but keep the body links in order.
        # Index from the end so a generated description cannot add a body link.
        for miss in missing_contexts or ():
            miss.link_index -= ctx.link_count
        return rendered

    def retained_context_links(self, source: Path, data: bytes) -> list[MissingContextLink]:
        """Check verbatim Markdown using the bytes already verified for adoption or replay."""
        from apm_cli.deps.carried_license import is_license_file_name
        from apm_cli.utils.sealed_probe import decode_package_text

        if source.suffix != ".md" or b"](" not in data or is_license_file_name(source.name):
            return []
        return self.missing_context_links(decode_package_text(data, errors="replace"), source)

    def missing_context_links(self, content: str, source: Path) -> list[MissingContextLink]:
        """Check text deployed verbatim, with the same lookup as a normal install."""
        missing = []
        for match in self.LINK_PATTERN.finditer(content):
            path = match[2]
            if not self._is_external_url(path) and self._is_context_link(
                path, compile_lookup=False
            ):
                if self._install_context_target(path, source) is None:
                    missing.append(MissingContextLink.from_match(match))
        _omit_inline_examples(content, missing)
        return missing

    def source_context_links(
        self,
        source: Path,
        original: str,
        body: str,
        fields: Iterable[str],
        missing: list[MissingContextLink] | None,
    ) -> list[MissingContextLink]:
        """Report only links from the retained fields and the authored body."""
        from apm_cli.utils.yaml_io import frontmatter_value_spans

        start = len(original) - len(body)
        found = []
        header = original[:start]
        if fields and ("](" in header or "\\" in header):
            for left, right, value in frontmatter_value_spans(header, fields):
                if not (misses := self.missing_context_links(value, source)):
                    continue
                offsets = _yaml_link_positions(header[left:right], value)
                for miss in misses:
                    miss.position = left + offsets[miss.position]
                    found.append(miss)
        if missing is None:
            missing = self.missing_context_links(body, source)
            for miss in missing:
                miss.position += start
            return found + missing
        if missing:
            positions = [m.end(1) for m in self.LINK_PATTERN.finditer(original, start)]
            for miss in missing:
                if -len(positions) <= miss.link_index < 0:
                    miss.position = positions[miss.link_index]
                    found.append(miss)
        return found

    def resolve_links_for_compilation(
        self, content: str, source_file: Path, compiled_output: Path | None = None
    ) -> str:
        """Resolve links when generating AGENTS.md.

        Links are rewritten to point directly to source files in:
        - .apm/context/ (local contexts)
        - apm_modules/org/repo/.apm/context/ (dependency contexts)

        Args:
            content: Content to process
            source_file: Source file or directory
            compiled_output: Where AGENTS.md will be written

        Returns:
            Content with resolved links
        """
        # If compiled_output is None, use source_file directory
        if compiled_output is None:
            compiled_output = source_file if source_file.is_dir() else source_file.parent

        # If compiled_output is a file, use its parent directory
        if compiled_output.is_file() or str(compiled_output).endswith(".md"):
            target_location = compiled_output.parent
        else:
            target_location = compiled_output

        return self._rewrite_markdown_links(
            content, self._compile_context(source_file, target_location)
        )

    def _compile_context(self, source_file: Path, target_location: Path) -> LinkResolutionContext:
        """The compile lookup's context: links resolve from *source_file* and are
        written relative to the output directory *target_location*."""
        return LinkResolutionContext(
            source_file=source_file,
            source_location=source_file if source_file.is_dir() else source_file.parent,
            target_location=target_location,
            base_dir=self.base_dir,
            available_contexts=self.context_registry,
            # Compilation must NOT enable asset rewrite: source_file here is
            # a synthetic AGENTS.md output dir aggregating multiple sources,
            # so per-link source provenance is lost. Generalized rewriting
            # would mis-resolve consumer-repo-relative links. (#1147)
            package_root=None,
            enable_asset_rewrite=False,
            compile_lookup=True,
        )

    def resolve_instruction_links(self, content: str, instruction_file: Path, output: Path) -> str:
        """Resolve one instruction's context links for the generated *output* file (#6035).

        Each link resolves from *instruction_file*, the file that holds it, so a
        project instruction links the project's context file and a dependency's
        instruction links its own package's copy, whatever else ships that name.
        """
        return self.resolve_links_for_compilation(content, instruction_file, output)

    def inline_instruction_links(
        self,
        content: str,
        instruction_file: Path,
        legacy_base: Path | None = None,
        output_dir: Path | None = None,
    ) -> str:
        """Single-file compile: inline one instruction's links in one pass (#6035).

        A context link resolves from *instruction_file*, as in distributed
        compile; any other link keeps the legacy lookup from *legacy_base* (the
        output root, defaulting to the project root). Resolved
        ``.md``/``.txt`` targets are inlined like :func:`resolve_markdown_links`.
        A context link with a #fragment or ?query is never inlined: one with an
        explicit path is rewritten relative to *output_dir*, the directory of the
        file being written (default: *legacy_base*), keeping its suffix (#7219).
        """

        def replace_link(match: re.Match) -> str:
            text, path = match.group(1), match.group(2)
            if path.startswith(("http://", "https://", "ftp://", "mailto:", "#")):
                return match.group(0)
            path_part, suffix = self._split_link_target(path)
            if not path_part:
                return match.group(0)
            if suffix:
                # Inlining copies the whole file, so a #fragment or ?query link is
                # never inlined (#7162). An explicit path to a context file is
                # rewritten for the output file like distributed compile does
                # (#7219); a bare name, or a path that resolves to nothing, stays
                # as written.
                if _is_explicit_path(path_part) and self._is_context_file(path_part):
                    target = output_dir or legacy_base or self.base_dir
                    ctx = self._compile_context(instruction_file, target)
                    resolved = self._resolve_context_link(path, ctx)
                    if resolved:
                        return f"[{text}]({resolved})"
                return match.group(0)
            if "\x00" not in path_part and self._is_context_file(path_part):
                full_path = self._resolve_compile_link(path_part, instruction_file)
            else:
                full_path = _resolve_path(path_part, legacy_base or self.base_dir)
            return _inline_link(match.group(0), text, full_path)

        return self.LINK_PATTERN.sub(replace_link, content)

    def clear_link_findings(self) -> None:
        """Forget the ambiguous and escaping links of an earlier compile."""
        self.ambiguous_links.clear()
        self.escaped_links.clear()

    def ambiguous_link_warnings(self) -> builtins.list[str]:
        """One warning per ambiguous context name, and per link that leaves its package."""
        warnings = [
            f"Context link '{printable_ascii_text(link)}' in {printable_ascii_text(source)} "
            "leaves its package; left as written. "
            "Link a context file inside the package that holds the instruction."
            for source, link in sorted(self.escaped_links)
        ]
        for name, candidates in sorted(self.ambiguous_links.items()):
            shown = ", ".join(sorted(portable_relpath(path, self.base_dir) for path in candidates))
            warnings.append(
                f"Context link '{name}' is ambiguous: {len(candidates)} packages ship it "
                f"({shown}); left as written. Link it by its path from the instruction."
            )
        return warnings

    def get_referenced_contexts(self, all_files_to_scan: builtins.list[Path]) -> builtins.set[Path]:
        """Scan files for context references (for reporting/validation).

        Args:
            all_files_to_scan: Files to scan for context references

        Returns:
            Set of referenced context file paths
        """
        referenced_contexts: builtins.set[Path] = builtins.set()

        for file_path in all_files_to_scan:
            if not file_path.exists():
                continue

            try:
                content = file_path.read_text(encoding="utf-8")
                refs = self._extract_context_references(content, file_path)
                referenced_contexts.update(refs)
            except Exception:  # noqa: S112
                continue

        return referenced_contexts

    def _rewrite_markdown_links(self, content: str, ctx: LinkResolutionContext) -> str:
        """Core link rewriting logic.

        Process markdown links and rewrite:

        1. Context/memory file references (existing behaviour, all callers).
        2. In-package asset references (#1147), enabled only when
           ``ctx.enable_asset_rewrite`` is True and ``ctx.package_root`` is
           set. Skipped otherwise to preserve compile/legacy semantics.

        Args:
            content: Content to process
            ctx: Resolution context

        Returns:
            Content with rewritten links
        """

        def replace_link(match):
            if ctx.missing_contexts is not None:
                ctx.link_count += 1
            link_text = match.group(1)
            link_path = match.group(2)

            # Skip external URLs
            if self._is_external_url(link_path):
                return match.group(0)  # Return unchanged

            # Context / memory files, classified by the path part only (#7162, #7220).
            if self._is_context_link(link_path, compile_lookup=ctx.compile_lookup):
                resolved_path = self._resolve_context_link(link_path, ctx, match=match)
                if resolved_path:
                    return f"[{link_text}]({resolved_path})"
                return match.group(0)

            # Generalized in-package asset link rewriting (#1147).
            # Strictly opt-in: requires both the context flag AND a
            # package_root, which only ``resolve_links_for_installation``
            # provides. Compile callers leave both unset.
            if ctx.enable_asset_rewrite and ctx.package_root is not None:
                if not self._is_rewritable_relative_link(link_path):
                    return match.group(0)
                rewritten = self._resolve_in_package_asset_link(link_path, ctx)
                if rewritten:
                    return f"[{link_text}]({rewritten})"
                return match.group(0)

            return match.group(0)

        return self.LINK_PATTERN.sub(replace_link, content)

    def _extract_context_references(self, content: str, source_file: Path) -> builtins.set[Path]:
        """Extract all context file references from content.

        Args:
            content: Content to scan
            source_file: File containing the content

        Returns:
            Set of resolved context file paths
        """
        references: builtins.set[Path] = builtins.set()

        for match in self.LINK_PATTERN.finditer(content):
            link_path = match.group(2)

            # Skip external URLs and non-context files
            if self._is_external_url(link_path) or not self._is_context_file(link_path):
                continue

            # Try to resolve to actual file path
            resolved = self._resolve_to_actual_file(link_path, source_file)
            if resolved and resolved.exists():
                references.add(resolved)

        return references

    def _install_context_target(self, path: str, source: Path) -> Path | None:
        actual = self._resolve_to_actual_file(path, source)
        return actual if actual and actual.exists() else None

    def _resolve_context_link(
        self, link_path: str, ctx: LinkResolutionContext, *, match: re.Match[str] | None = None
    ) -> str | None:
        """Resolve a context link to point directly to source file.

        Links point to actual source locations:
        - .apm/context/file.context.md (local)
        - apm_modules/org/repo/.apm/context/file.context.md (dependency)

        Args:
            link_path: Original link path
            ctx: Resolution context

        Returns:
            Resolved relative path to actual source file, or None if can't resolve
        """
        path_part, suffix = (
            self._split_link_target(link_path) if ctx.compile_lookup else (link_path, "")
        )
        if not path_part:
            return None

        if ctx.compile_lookup:
            actual_file = self._resolve_compile_link(path_part, ctx.source_file)
            if not actual_file or not actual_file.exists():
                return None
        else:
            actual_file = self._install_context_target(path_part, ctx.source_file)
            if actual_file is None:
                if ctx.missing_contexts is not None and match is not None:
                    ctx.missing_contexts.append(
                        MissingContextLink.from_match(match, ctx.link_count - 1)
                    )
                return None

        # Calculate relative path from target location to actual source file
        # The shared helper owns ../ handling and cross-drive refusal. Audit
        # replay renders in the live deployment coordinates install used (#4832).
        # A context file a skill of this install deploys links its deployed copy (#5523).
        deployed = (ctx.deployed_link_targets or {}).get(actual_file.resolve())
        source = (
            self._live_deployed_path(deployed, ctx)
            if deployed is not None
            else self._live_context_source(actual_file, ctx)
        )
        relative = canonical_link_relpath(
            source, self._live_target_location(ctx), user_scope=self.user_scope
        )
        # None across incompatible drives: the link stays as written.
        return None if relative is None else f"{relative}{suffix}"

    @staticmethod
    def _live_context_source(actual_file: Path, ctx: LinkResolutionContext) -> Path:
        """Map a replay-materialized context file to where install deployed it.

        A dependency replay may read its package from scratch; its context
        file projects through ``deployment_package_root`` like asset links,
        other scratch paths map through the frame, and live or external
        sources stay as they are. Projected roots are resolved because
        discovery registers physical paths (a symlinked ``APM_HOME``).
        Only link text changes.
        """
        if ctx.deployment_frame is None:
            return actual_file
        if ctx.package_root is not None and ctx.deployment_package_root is not None:
            try:
                package_relative = actual_file.resolve().relative_to(ctx.package_root.resolve())
                return ctx.deployment_package_root.resolve() / package_relative
            except (OSError, ValueError):
                pass
        try:
            live = _to_live(ctx.deployment_frame, actual_file.resolve(), resolve=True)
        except OSError:
            return actual_file
        return live or actual_file

    @staticmethod
    def _live_target_location(ctx: LinkResolutionContext) -> Path:
        """Map a replay target directory to where install deployed it.

        Audit replay writes under ``deployment_frame[0]`` (scratch) but must
        emit the link text install wrote under ``deployment_frame[1]``; the
        frame only shapes link text, nothing is read or written through it.
        """
        target_location = ctx.target_location
        if ctx.deployment_frame is not None:
            return _to_live(ctx.deployment_frame, target_location) or target_location
        return target_location

    @staticmethod
    def _live_deployed_path(deployed: Path, ctx: LinkResolutionContext) -> Path:
        """Map a deployed file planned under a replay root to its live location."""
        if ctx.deployment_frame is not None:
            return _to_live(ctx.deployment_frame, deployed) or deployed
        return deployed

    def _resolve_compile_link(self, link_path: str, source_file: Path) -> Path | None:
        """Compile lookup (#6035): the linking file's own path wins over the name registry.

        A path relative to *source_file*, then to the project root, wins. Only
        then does a bare file name fall back to the registry, and only when
        exactly one package ships that name; otherwise the name is recorded as
        ambiguous and the link stays as written. An explicit path that names no
        file falls back only to its own package's copy, never another package's.
        """
        path_part, _suffix = self._split_link_target(link_path)
        if not path_part or "\x00" in path_part:
            return None

        source_dir = source_file if source_file.is_dir() else source_file.parent
        filename = Path(path_part).name
        candidates = self.context_candidates.get(filename, [])
        package_root = self._package_root_of(source_dir)
        # A bare name never takes the project-root shortcut: only the file beside the
        # instruction, else the registry (unique, or named as ambiguous).
        roots = (
            (source_dir,)
            if package_root != self.base_dir.resolve() or path_part == filename
            else (source_dir, self.base_dir)
        )
        for root in roots:
            found = self._probe_compile_root(
                root, path_part, package_root, source_file, primary=root == source_dir
            )
            if found is _REFUSED:
                return None
            if found is not None:
                # Keep the discovered spelling of a registered file (stable output bytes).
                return next((path for path in candidates if path.resolve() == found), found)
        if path_part != filename:
            own = [c for c in candidates if self._package_root_of(c.parent) == package_root]
            return own[0] if len(own) == 1 else None
        if len(candidates) == 1:
            return candidates[0]
        if len(candidates) > 1:
            self.ambiguous_links[filename] = tuple(candidates)
        return None

    def _probe_compile_root(
        self, root: Path, path_part: str, package_root: Path, source_file: Path, *, primary: bool
    ) -> object:
        """*path_part* read from *root*: the file, ``None`` when it is not there, or
        ``_REFUSED`` when the link must stay as written (it leaves the package, or the
        filesystem cannot answer for it), with no fallback by name (#7162)."""
        # A name no filesystem can hold (NAME_MAX, 255 bytes) is refused before any
        # filesystem call: POSIX raises for it, Windows quietly reports it absent.
        if any(len(part.encode("utf-8")) > _NAME_MAX for part in re.split(r"[\\/]", path_part)):
            return _REFUSED
        try:
            # Containment is decided on the lexical path first, so a ../ link out of
            # the package never touches the filesystem outside it.
            lexical = Path(os.path.normpath(root.resolve() / path_part))
            if not lexical.is_relative_to(package_root):
                if not primary:
                    return None  # the project-root reading of a ../ link: not there
                self.escaped_links.add((portable_relpath(source_file, self.base_dir), path_part))
                return _REFUSED
            potential_path = (root / path_part).resolve()
            if not potential_path.is_relative_to(package_root):
                # A symlink out of the package: never read outside it.
                self.escaped_links.add((portable_relpath(source_file, self.base_dir), path_part))
                return _REFUSED
            return potential_path if potential_path.is_file() else None
        except (OSError, ValueError, RuntimeError):  # RuntimeError: a symlink loop (< 3.13)
            return _REFUSED

    def _package_root_of(self, source_dir: Path) -> Path:
        """The realpath of the package holding *source_dir* (#6035).

        A local instruction (inside the project, outside ``apm_modules``) is
        bounded by the project root, however deep its ``.apm`` folder sits. A
        dependency, under ``apm_modules`` or read from elsewhere, is bounded by
        the folder above its ``.apm``/``.github`` primitive folder.
        """
        project = self.base_dir.resolve()
        resolved = source_dir.resolve()
        if resolved.is_relative_to(project) and not resolved.is_relative_to(
            project / "apm_modules"
        ):
            return project
        for folder in (resolved, *resolved.parents):
            if folder.name in {".apm", ".github"}:
                return folder.parent
            if folder == project:
                break
        return project

    def _resolve_to_actual_file(self, link_path: str, source_file: Path) -> Path | None:
        """Resolve a link path to the actual file on disk.

        Args:
            link_path: Link path from markdown
            source_file: File containing the link

        Returns:
            Resolved file path or None
        """
        # Get filename from link
        filename = Path(link_path).name

        # Try context registry first
        if filename in self.context_registry:
            return self.context_registry[filename]

        # Try resolving relative to source file
        if source_file.is_file():  # noqa: SIM108
            source_dir = source_file.parent
        else:
            source_dir = source_file

        for root in (source_dir, self.base_dir):  # the linking file's folder, then the project
            potential_path = _resolved_or_none(root / link_path)
            if potential_path is not None and potential_path.exists():
                return potential_path
        return None

    def _is_external_url(self, path: str) -> bool:
        """Check if path is an external URL (see :func:`is_external_url`)."""
        return is_external_url(path)

    def _is_context_file(self, path: str) -> bool:
        """Check if path is a context or memory file.

        Args:
            path: Path to check

        Returns:
            True if context/memory file
        """
        path_lower = path.lower()
        return any(path_lower.endswith(ext) for ext in self.CONTEXT_EXTENSIONS)

    def _is_context_link(self, link_path: str, *, compile_lookup: bool) -> bool:
        """Whether *link_path* takes the context-link lookup (#7162, #7220).

        A ``#fragment`` or ``?query`` never names a file: the link is classified
        by its path part alone, for compile and install alike. Compile resolves a
        suffixed context link by its path and keeps the suffix. Install's lookup is
        by name, so a suffixed link never takes it; the in-package asset pass then
        resolves the path part the author wrote and keeps the suffix, or leaves the
        link as written.
        """
        path_part, suffix = self._split_link_target(link_path)
        if not path_part or not self._is_context_file(path_part):
            return False
        return compile_lookup or not suffix

    # ------------------------------------------------------------------
    # In-package asset link rewriting (#1147)
    # ------------------------------------------------------------------

    def _is_rewritable_relative_link(self, link_path: str) -> bool:
        """Decide whether a link is a candidate for in-package asset rewrite.

        Filters out everything that obviously is not a relative filesystem
        path inside the package: empty links, fragment-only links, links
        with any URL scheme, root-absolute paths, and protocol-relative
        URLs. The remaining links are *relative paths* that may resolve
        to a sibling file inside the source package.

        Args:
            link_path: Raw link target as it appears in the markdown.

        Returns:
            True if the link should be considered for asset rewriting.
        """
        if not link_path:
            return False
        stripped = link_path.strip()
        if not stripped:
            return False
        if stripped.startswith("#"):
            return False
        if stripped.startswith("//"):
            return False
        if stripped.startswith("/"):
            # Root-absolute paths are consumer-side, not package-relative.
            return False
        # Any URL scheme (http:, mailto:, file:, javascript:, ...): skip.
        try:
            parsed = urlparse(stripped)
        except Exception:
            return False
        return not parsed.scheme

    @staticmethod
    def _split_link_target(link_path: str) -> tuple[str, str]:
        """Split a markdown link target into ``(path, suffix)``.

        Preserves a trailing ``#fragment`` or ``?query`` so the resolver
        can rewrite only the path component and re-append the suffix
        verbatim. Markdown link titles (``"title"`` after a space) are
        intentionally NOT stripped here -- the existing ``LINK_PATTERN``
        treats the whole inside of the parentheses as a single group, so
        a title would be embedded in ``link_path``. Such links are passed
        through unchanged by ``_is_rewritable_relative_link`` indirectly
        (they typically contain a space and resolve to nothing).

        Returns:
            ``(path_part, suffix)`` where ``suffix`` includes its leading
            delimiter (``#`` or ``?``) or is the empty string. When both
            delimiters are present (e.g. ``doc.md?x=1#sec``), the split
            occurs at whichever appears first so the full remainder is
            preserved verbatim.
        """
        candidates = [link_path.find(sep) for sep in ("#", "?")]
        positions = [idx for idx in candidates if idx != -1]
        if not positions:
            return link_path, ""
        idx = min(positions)
        return link_path[:idx], link_path[idx:]

    @staticmethod
    def _mirrored_skill_source(candidate: Path, ctx: LinkResolutionContext) -> Path | None:
        """The skill source a missing ``.apm/skills`` mirror path stands for (#5838)."""
        if ctx.skill_mirror_source is None:
            return None
        source = ctx.skill_mirror_source(candidate)
        if source is None:
            return None
        try:
            source = source.resolve()
        except (OSError, ValueError):
            return None
        return source if source.is_file() else None

    def _resolve_in_package_asset_link(
        self, link_path: str, ctx: LinkResolutionContext
    ) -> str | None:
        """Rewrite an in-package relative link to its post-install location.

        Resolves ``link_path`` relative to ``ctx.source_file.parent``,
        validates the resolved path lies inside ``ctx.package_root`` via
        :func:`ensure_path_within` (which also normalises symlinks and
        Windows extended prefixes), and returns the relative path from
        ``ctx.target_location`` to the resolved file. Preserves any
        ``#fragment`` or ``?query`` suffix.

        Returns ``None`` if any of the following hold; the caller
        preserves the original link unchanged:

        * ``ctx.package_root`` is not a directory (defensive).
        * The candidate file does not exist or is not a regular file.
        * The candidate escapes ``ctx.package_root`` (symlink traversal,
          ``..`` chains, etc.).
        * Path computation raises (broken filesystem, encoding, ...).
        """
        if ctx.package_root is None:
            return None
        if not ctx.package_root.is_dir():
            return None

        path_part, suffix = self._split_link_target(link_path)
        if not path_part:
            return None

        try:
            source_dir = (
                ctx.source_file.parent if ctx.source_file.is_file() else ctx.source_location
            )
        except OSError:
            return None

        candidate = _resolved_or_none(source_dir / path_part)
        if candidate is None:
            return None

        if not candidate.exists() or not candidate.is_file():
            candidate = self._mirrored_skill_source(candidate, ctx)
            if candidate is None:
                return None

        if ctx.preserved_source_root is not None:
            try:
                ensure_path_within(candidate, ctx.preserved_source_root)
                return None
            except PathTraversalError:
                pass

        try:
            source_package_root = ctx.package_root.resolve()
            ensure_path_within(candidate, source_package_root)
        except (OSError, ValueError, PathTraversalError):
            return None

        candidate_in_deployment = candidate
        deployed = (ctx.deployed_link_targets or {}).get(candidate)
        if deployed is not None:
            # The same install deploys this file; link the deployed copy,
            # in the live coordinates audit replay renders (#5523).
            candidate_in_deployment = self._live_deployed_path(deployed, ctx)
        elif ctx.deployment_package_root is not None:
            # Source containment is already enforced above. This projection only
            # changes emitted link text; it does not access the deployment path.
            try:
                package_relative = candidate.relative_to(source_package_root)
                candidate_in_deployment = ctx.deployment_package_root / package_relative
            except (OSError, ValueError):
                return None
        elif not candidate.is_relative_to(ctx.base_dir):
            # Legacy replay callers project source-relative assets under base_dir.
            try:
                package_relative = candidate.relative_to(source_package_root)
                candidate_in_deployment = ctx.base_dir / package_relative
            except (OSError, ValueError):
                return None

        try:
            relative_path = canonical_link_relpath(
                candidate_in_deployment,
                self._live_target_location(ctx),
                user_scope=self.user_scope,
            )
        except (OSError, ValueError):
            return None

        return f"{relative_path}{suffix}" if relative_path is not None else None


def canonical_link_relpath(source: Path, target: Path, *, user_scope: bool) -> str | None:
    """Link text from *target* to *source*, the one rule install and audit's replay use (#7410).

    *user_scope* is the install's scope, never inferred from the paths. At user scope
    the link runs from the target's real location to the real source, except that a
    source under APM_HOME keeps APM_HOME's own name below its real parent: a linked
    HOME, ancestor or harness root (macOS /var too) writes one link that reaches the
    file, and a dotfiles-linked ``~/.apm`` keeps the logical ``.apm/...`` text. At
    project scope the text is the one it was before (project bytes are unchanged).
    Where neither path crosses a link the text is unchanged.
    """
    if not user_scope:
        return portable_link_relpath(source, target)
    try:
        return portable_link_relpath(_user_scope_source(Path(source)), real_path(Path(target)))
    except (OSError, RuntimeError):
        return portable_link_relpath(source, target)


def real_path(path: Path) -> Path:
    """``path.resolve()``, each path once per integration (:func:`link_paths_cache`): a new
    path costs one ``lstat`` of its own name above its parent's cached real path, so a
    run's cost follows its distinct folders, not its links. Link text only, never a
    write decision: the write path re-checks every component at use (#7410)."""
    from apm_cli.core.scope import link_paths_cache

    cache = link_paths_cache()
    if cache is None or os.name == "nt" or not path.is_absolute() or ".." in path.parts:
        return path.resolve()  # Windows: resolve() also expands junctions and short names
    key = str(path)
    real = cache.get(key)
    if real is None:
        parent = path.parent
        if parent == path:
            real = path.resolve()
        else:
            here = real_path(parent) / path.name
            real = here.resolve() if here.is_symlink() else here
        cache[key] = real
    return real


def _user_scope_source(source: Path) -> Path:
    """*source* as the user-scope rule spells it: real, APM_HOME by its own name."""
    from apm_cli.core.scope import get_apm_home

    real = real_path(source)
    physical, logical = _apm_home_spellings(str(get_apm_home()))
    if real == physical or real.is_relative_to(physical):
        return logical / real.relative_to(physical)
    return real


@functools.lru_cache(maxsize=8)
def _apm_home_spellings(apm_home: str) -> tuple[Path, Path]:
    """``(real APM_HOME, APM_HOME by its own name below its real parent)``, once per run.

    An APM_HOME that is HOME itself keeps no name: its name would be a linked HOME's.
    """
    home = Path(apm_home)
    real = home.resolve()
    if real == Path.home().resolve():
        return real, real
    return real, home.parent.resolve() / home.name


def instruction_link_inliner(
    source_dir: Path,
    primitives,
    warnings: builtins.list[str],
    legacy_base: Path,
    output_dir: Path | None = None,
):
    """Single-file compile: inline each instruction's links from its own file (#6035).

    Context links resolve within the source project *source_dir* (``--root``
    only redirects the output); other links keep their lookup from
    *legacy_base*. A suffixed context link is written relative to *output_dir*,
    the directory of the generated file (default: *legacy_base*). Returns
    ``inline(content, instruction_file)``; ambiguous and escaping context links
    are appended once each to *warnings*.
    """
    resolver = UnifiedLinkResolver(source_dir)
    resolver.register_contexts(primitives)

    def inline(content: str, instruction_file: Path) -> str:
        resolved = resolver.inline_instruction_links(
            content, instruction_file, legacy_base, output_dir
        )
        warnings.extend(w for w in resolver.ambiguous_link_warnings() if w not in warnings)
        return resolved

    return inline


# Legacy functions for backward compatibility
def resolve_markdown_links(content: str, base_path: Path) -> str:
    """Resolve markdown links and inline referenced content.

    Args:
        content (str): Content with markdown links to resolve.
        base_path (Path): Base directory for resolving relative paths.

    Returns:
        str: Content with resolved links and inlined content where appropriate.
    """
    # Pattern to match markdown links: [text](path)
    link_pattern = UnifiedLinkResolver.LINK_PATTERN

    def replace_link(match):
        text = match.group(1)
        path = match.group(2)

        # Skip external URLs
        if path.startswith(("http://", "https://", "ftp://", "mailto:")):
            return match.group(0)  # Return original link

        # Skip anchors
        if path.startswith("#"):
            return match.group(0)  # Return original link

        return _inline_link(match.group(0), text, _resolve_path(path, base_path))

    return link_pattern.sub(replace_link, content)


def _inline_link(original: str, text: str, full_path: Path | None) -> str:
    """Inline a resolved ``.md``/``.txt`` link target; keep any other link as written."""
    if full_path and full_path.exists() and full_path.is_file():
        # For certain file types, inline the content
        if full_path.suffix.lower() in [".md", ".txt"]:
            try:
                file_content = full_path.read_text(encoding="utf-8")
                # Remove frontmatter if present
                file_content = _remove_frontmatter(file_content)
                return f"**{text}**:\n\n{file_content}"
            except (OSError, UnicodeDecodeError):
                # Fall back to original link if file can't be read
                return original
        # For other file types, keep the link but update path if needed
        return original
    # File doesn't exist, keep original link (will be caught by validation)
    return original


def validate_link_targets(
    content: str,
    base_path: Path,
    *,
    resolver: UnifiedLinkResolver | None = None,
    source_file: Path | None = None,
    single_file: bool = False,
) -> builtins.list[str]:
    """Validate that all referenced files exist.

    Args:
        content (str): Content to validate links in.
        base_path (Path): Base directory for resolving relative paths.
        resolver: The compile resolver with the run's contexts registered; a context link
            its compile lookup resolves (a unique bare name across packages) is found (#7157).
        source_file: The file *content* comes from, which that lookup resolves against.
        single_file: A single-file compile, which keeps a bare-name link with a #fragment
            or ?query as written (#7162), so such a link never takes the compile lookup
            either; one with an explicit path is rewritten and takes it (#7219).

    Returns:
        List[str]: List of error messages for missing or invalid links.
    """
    errors = []

    # Check markdown links
    link_pattern = UnifiedLinkResolver.LINK_PATTERN
    for match in link_pattern.finditer(content):
        text = match.group(1)
        path = match.group(2)

        # Skip external URLs and anchors
        if path.startswith(("http://", "https://", "ftp://", "mailto:")) or path.startswith("#"):
            continue

        # A markdown target may carry a ``#fragment``, ``?query``, or both.
        # Those address part of the target; they are not part of the filename.
        # Reuse the resolver's existing split so validation agrees with the
        # rewriting path instead of looking for ``file.md#fragment``.
        path_part, suffix = UnifiedLinkResolver._split_link_target(path)
        if not path_part:
            continue

        # Resolve and check path
        full_path = _resolve_path(path_part, base_path)
        # Only a link the rewriter would resolve takes the compile lookup: its path
        # component is a context file without a NUL (#7157, #7162), and single-file
        # compile resolves no bare-name link with a #fragment or ?query (#7219).
        context = (
            resolver is not None
            and "\x00" not in path_part
            and not (single_file and suffix and not _is_explicit_path(path_part))
            and resolver._is_context_file(path_part)
        )
        try:
            exists = bool(full_path and full_path.exists())
        except (OSError, ValueError):
            exists = False
        if not exists and source_file and context:
            resolved_compile = resolver._resolve_compile_link(path_part, source_file)
            if resolved_compile is not None:
                full_path = resolved_compile
                try:
                    exists = full_path.exists()
                except (OSError, ValueError):
                    exists = False
        if not exists:
            errors.append(_missing_link_message(path_part, text))
        else:
            try:
                valid_target = full_path is not None and (full_path.is_file() or full_path.is_dir())
            except (OSError, ValueError):
                valid_target = False
            if not valid_target:
                errors.append(
                    f"Referenced path is neither a file nor directory: {path_part} (in link '{text}')"
                )

    return errors


def primitive_link_errors(
    primitive, resolver: UnifiedLinkResolver, single_file: bool
) -> builtins.list[str]:
    """The missing-link findings for *primitive*'s content, from its own directory.

    A global instruction (no ``applyTo``) also renders through the single-file
    inliner into ``.github/copilot-instructions.md``, which keeps a bare suffixed
    link as written, so it is validated as single-file compile renders it (#7219).
    """
    from apm_cli.primitives.models import Instruction

    global_instruction = isinstance(primitive, Instruction) and not primitive.apply_to
    return validate_link_targets(
        primitive.content,
        primitive.file_path.parent,
        resolver=resolver,
        source_file=primitive.file_path,
        single_file=single_file or global_instruction,
    )


def _is_explicit_path(path_part: str) -> bool:
    """A link path with a directory part (``../context/x.context.md``), not a bare name."""
    return bool(re.search(r"[\\/]", path_part))


def _resolve_path(path: str, base_path: Path) -> Path | None:
    """Resolve a relative path against a base path.

    Args:
        path (str): Relative path to resolve.
        base_path (Path): Base directory for resolution.

    Returns:
        Optional[Path]: Resolved path or None if invalid.
    """
    if not path or not path.strip():
        return None
    # NUL bytes survive ``Path()`` construction on POSIX but every downstream
    # filesystem call (``.exists()``, ``.is_file()``, ``.read_text()``) raises
    # ``ValueError``. Callers in this module do not catch ``ValueError`` so an
    # unguarded NUL would abort markdown link resolution / validation. Reject
    # at the resolver boundary instead.
    if "\x00" in path:
        return None
    try:
        if Path(path).is_absolute():
            return Path(path)
        else:
            return base_path / path
    except (OSError, ValueError):
        return None


def _remove_frontmatter(content: str) -> str:
    """Remove YAML frontmatter from content.

    Args:
        content (str): Content that may contain frontmatter.

    Returns:
        str: Content without frontmatter.
    """
    # Remove YAML frontmatter (--- at start, --- at end)
    if content.startswith("---\n"):
        lines = content.split("\n")
        in_frontmatter = True
        content_lines = []

        for i, line in enumerate(lines[1:], 1):  # Skip first ---  # noqa: B007
            if line.strip() == "---" and in_frontmatter:
                in_frontmatter = False
                continue
            if not in_frontmatter:
                content_lines.append(line)

        content = "\n".join(content_lines)

    return content.strip()


def _detect_circular_references(
    content: str, base_path: Path, visited: set | None = None
) -> builtins.list[str]:
    """Detect circular references in markdown links.

    Args:
        content (str): Content to check for circular references.
        base_path (Path): Base directory for resolving paths.
        visited (Optional[set]): Set of already visited files.

    Returns:
        List[str]: List of circular reference errors.
    """
    if visited is None:
        visited = set()

    errors = []
    current_file = base_path

    if current_file in visited:
        errors.append(f"Circular reference detected: {current_file}")
        return errors

    visited.add(current_file)

    # Check markdown links for potential circular references
    link_pattern = UnifiedLinkResolver.LINK_PATTERN
    for match in link_pattern.finditer(content):
        path = match.group(2)

        # Skip external URLs and anchors
        if path.startswith(("http://", "https://", "ftp://", "mailto:")) or path.startswith("#"):
            continue

        full_path = _resolve_path(path, base_path.parent if base_path.is_file() else base_path)
        if full_path and full_path.exists() and full_path.is_file():
            if full_path.suffix.lower() in [".md", ".txt"]:
                try:
                    linked_content = full_path.read_text(encoding="utf-8")
                    errors.extend(
                        _detect_circular_references(linked_content, full_path, visited.copy())
                    )
                except (OSError, UnicodeDecodeError):
                    continue

    return errors


def _markdown_link_destination(raw: str) -> str:
    """Return the destination of a Markdown link body, without a title or ``<>``."""
    body = raw.strip()
    if body.startswith("<") and ">" in body:
        return body[1 : body.index(">")]
    return body.split()[0] if body else body


def _deployed_link_text(path: Path) -> str | None:
    """Return the linkable text of a deployed Markdown file or Codex TOML agent."""
    content = path.read_text(encoding="utf-8")
    if path.suffix == ".md":
        return content
    import tomllib

    instructions = tomllib.loads(content).get("developer_instructions")
    return instructions if isinstance(instructions, str) else None


def missing_module_link_targets(
    project_root: Path, package: str | None = None
) -> builtins.list[tuple[str, str]]:
    """Return ``(deployed file, target)`` for each link into apm_modules that is missing.

    Installation rewrites a dependency's context links to point under
    ``apm_modules``, so a committed deployed file is incomplete until
    ``apm install`` materializes them, for example after a fresh clone
    (#3143). Scans the Markdown files and Codex TOML agents apm.lock.yaml
    records as deployed (workspace files included), or only *package*'s;
    each claim passes the deploy-path safety gate before it is read. Both
    returned paths are project-relative.
    """
    import os
    import tomllib

    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.integration.base_integrator import BaseIntegrator

    lockfile = LockFile.read(get_lockfile_path(project_root))
    if lockfile is None:
        return []
    if package is None:
        deployed = builtins.set(DeploymentLedgerCodec.legacy_deployed_file_claims(lockfile))
    else:
        dependency = lockfile.dependencies.get(package)
        deployed = builtins.set(dependency.deployed_files if dependency else ())
    root = os.path.normpath(str(project_root))
    missing: builtins.list[tuple[str, str]] = []
    for relative in sorted(path for path in deployed if path.endswith((".md", ".toml"))):
        source = project_root / relative
        try:
            if not BaseIntegrator.validate_deploy_path(relative, project_root):
                continue
            if source.is_symlink() or not source.is_file():
                continue
            content = _deployed_link_text(source)
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            continue
        for match in UnifiedLinkResolver.LINK_PATTERN.finditer(content or ""):
            destination = _markdown_link_destination(match.group(2))
            target, _suffix = UnifiedLinkResolver._split_link_target(destination)
            if "://" in target or target.startswith("//"):
                continue
            if "apm_modules" not in target.replace("\\", "/").split("/"):
                continue
            resolved = os.path.normpath(os.path.join(os.path.dirname(str(source)), target))
            if os.path.exists(resolved):
                continue
            try:
                shown = os.path.relpath(resolved, root).replace(os.sep, "/")
            except ValueError:  # another drive (Windows)
                shown = target
            if (relative, shown) not in missing:
                missing.append((relative, shown))
    return missing


def warn_missing_module_links(project_root: Path, logger, package: str | None = None) -> None:
    """Warn once per deployed file link into apm_modules whose target is missing (#3143)."""
    from apm_cli.core.remediation import DEPENDENCIES_NOT_INSTALLED

    for deployed, target in missing_module_link_targets(project_root, package):
        logger.warning(
            f"{deployed} links to {target}, which is missing. "
            f"{DEPENDENCIES_NOT_INSTALLED.sentence()}"
        )
