"""Command integration functionality for APM packages.

Integrates .prompt.md files as commands for any target that supports the
``commands`` primitive (e.g. ``.claude/commands/``, ``.opencode/commands/``).
"""

from __future__ import annotations

import functools
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

import frontmatter
import yaml

from apm_cli.integration import write_seam
from apm_cli.integration.base_integrator import BaseIntegrator, IntegrationResult
from apm_cli.security.gate import BLOCK_POLICY, SecurityGate
from apm_cli.utils.path_security import (
    PathTraversalError,
    ensure_path_within,
    validate_path_segments,
)
from apm_cli.utils.paths import portable_relpath
from apm_cli.utils.yaml_io import load_frontmatter

if TYPE_CHECKING:
    from collections.abc import Callable

    from apm_cli.integration.cleanup import DeploymentEvidence
    from apm_cli.integration.targets import TargetProfile
    from apm_cli.utils.diagnostics import DiagnosticCollector

logger = logging.getLogger(__name__)


# Allowlist for argument names extracted from package-supplied 'input:' front-matter.
# Restricts to identifiers that are safe to embed in YAML frontmatter and in
# Claude command bodies as $name placeholders. Rejects YAML-significant
# characters (newline, colon, quote, etc.) to prevent frontmatter injection.
_INPUT_NAME_RE = re.compile(r"^[A-Za-z][\w-]{0,63}$")


# Frontmatter keys preserved (or consumed) by the shared claude_command
# transformer.  Any key in source frontmatter not in this set is dropped
# during transformation and surfaced as a diagnostic warning so package
# authors can act on it.  See command_integrator.integrate_command().
_PRESERVED_COMMAND_KEYS = frozenset(
    {
        "description",
        "allowed-tools",
        "allowedTools",
        "model",
        "argument-hint",
        "argumentHint",
        "input",
    }
)

# User-facing display names for preserved keys.  Excludes camelCase
# aliases (allowedTools, argumentHint) -- those are accepted on input
# for compat but the canonical kebab-case form is what we surface to
# package authors in diagnostic messages.
_PRESERVED_COMMAND_KEYS_DISPLAY = frozenset(
    {
        "description",
        "allowed-tools",
        "model",
        "argument-hint",
        "input",
    }
)

# Extra keys kept only on the Claude target.  Claude Code documents that
# ``.claude/commands/*.md`` accept the skill frontmatter except ``name``
# and ``paths`` (https://code.claude.com/docs/en/skills#frontmatter-reference).
# ``arguments`` is handled separately because ``input`` also maps to it.
# ``hooks`` is withheld on purpose: frontmatter hooks are not routed through
# APM's executable consent yet (see #3067 and #3227).
_CLAUDE_NATIVE_COMMAND_KEYS = frozenset(
    {
        "when_to_use",
        "disable-model-invocation",
        "user-invocable",
        "disallowed-tools",
        "effort",
        "context",
        "agent",
        "background",
        "shell",
    }
)

_CLAUDE_WITHHELD_COMMAND_KEYS = frozenset({"hooks"})


_INPUT_REFERENCE = re.compile(r"\$\{\{?\s*input\s*:\s*([\w-]+)\s*\}?\}")
# Native positional placeholders a body may already use: mapping an input onto them
# would change what the author wrote, so the text is kept.
# OpenCode counts from $1 and expands ``$ARGUMENTS`` with no word boundary (#6937).
_NATIVE_POSITIONAL = re.compile(r"\$(?:[1-9]|ARGUMENTS|@|\{@\})")
# A reference followed by a digit would render as another argument (``$1`` + ``0``).
_REFERENCE_THEN_DIGIT = re.compile(_INPUT_REFERENCE.pattern + r"(?=\d)")


def _command_fields(metadata: dict, is_claude: bool) -> dict[str, str]:
    """Command field -> authored key, with canonical spellings taking precedence."""
    keys = {
        "description": "description",
        "allowed-tools": "allowed-tools" if "allowed-tools" in metadata else "allowedTools",
        "model": "model",
        "argument-hint": "argument-hint" if "argument-hint" in metadata else "argumentHint",
    }
    if is_claude:
        keys.update((key, key) for key in sorted(_CLAUDE_NATIVE_COMMAND_KEYS))
        if "input" not in metadata:
            keys["arguments"] = "arguments"
    return {key: original for key, original in keys.items() if original in metadata}


def _input_style(target_name: str | None) -> str:
    """The placeholder style the target catalog declares for *target_name* (#6935): the
    one place a target's command inputs are decided; a caller with no target keeps today's."""
    if target_name is None:
        return "named"
    from apm_cli.core.target_catalog import TARGET_CAPABILITIES

    capability = TARGET_CAPABILITIES.get(target_name)
    return capability.command_inputs if capability is not None else ""


def _is_valid_input_name(name: str) -> bool:
    """Return True if *name* is a safe argument identifier."""
    return bool(_INPUT_NAME_RE.match(name))


def _extract_input_names(
    input_spec: Any,
) -> tuple[list[str], list[str]]:
    """Extract argument names from an APM 'input' front-matter value.

    Handles both formats:
      - Simple list:  input: [name, category]
      - Object list:  input:
                        - feature_name: "desc"
                        - feature_description: "desc"

    Args:
        input_spec: The raw value of the 'input' front-matter key.

    Returns:
        Tuple[List[str], List[str]]: (valid names in order, rejected raw entries).
        Names are accepted only if they match ``^[A-Za-z][\\w-]{0,63}$``;
        anything else (empty/whitespace, YAML-significant chars, oversize) is
        rejected and reported back so the caller can surface a warning.
    """
    valid: list[str] = []
    rejected: list[str] = []

    def _accept(candidate: Any) -> None:
        if not isinstance(candidate, str):
            rejected.append(repr(candidate))
            return
        stripped = candidate.strip()
        if not stripped:
            return  # silently drop pure-whitespace entries
        if _is_valid_input_name(stripped):
            valid.append(stripped)
        else:
            rejected.append(stripped)

    if input_spec is None:
        return valid, rejected

    if isinstance(input_spec, list):
        for item in input_spec:
            if isinstance(item, str):
                _accept(item)
            elif isinstance(item, dict):
                for k in item.keys():  # noqa: SIM118
                    _accept(k)
            else:
                rejected.append(repr(item))
        return valid, rejected

    if isinstance(input_spec, str):
        _accept(input_spec)
        return valid, rejected

    if isinstance(input_spec, dict):
        for k in input_spec.keys():  # noqa: SIM118
            _accept(k)
        return valid, rejected

    return valid, rejected


# Re-export for backward compat (tests import CommandIntegrationResult)
CommandIntegrationResult = IntegrationResult


def _map_input_references(
    content: str,
    input_names: list[str],
    style: str,
    target_name: str | None,
    command_name: str,
    warnings: list[str],
) -> tuple[str, list[str]]:
    """*content* with ``${input:name}`` in the form *style* expands, and the names mapped.

    ``named``: ``$name``. ``positional``: ``$1..$n`` in ``input:`` order, unless the body
    already uses native positional placeholders (the text is kept, with one warning).
    No style: the text is kept, with one warning naming the placeholder (#6935).
    """
    if not input_names:
        return content, []
    if style == "named":
        return _INPUT_REFERENCE.sub(r"$\1", content), input_names
    referenced = sorted({match.group(1) for match in _INPUT_REFERENCE.finditer(content)})
    if not referenced:
        return content, []
    shown = ", ".join(f"${{input:{name}}}" for name in referenced)
    target = target_name or "this target"
    if style == "positional" and _NATIVE_POSITIONAL.search(content):
        warnings.append(
            f"{target.capitalize()} command {command_name}: {shown} kept as written, because "
            "the prompt also uses native positional placeholders ($1, $ARGUMENTS). Use one "
            "form: input: names, or native $1..$n."
        )
        return content, []
    if style == "positional" and _REFERENCE_THEN_DIGIT.search(content):
        warnings.append(
            f"{target.capitalize()} command {command_name}: {shown} kept as written, because "
            "a digit follows a reference, so $1..$n would name another argument. Separate "
            "the reference from the digit."
        )
        return content, []
    if style == "positional":
        position = {name: index for index, name in enumerate(input_names, start=1)}

        def positional(match: re.Match) -> str:
            name = match.group(1)
            return f"${position[name]}" if name in position else match.group(0)

        return _INPUT_REFERENCE.sub(positional, content), input_names
    warnings.append(
        f"{target.capitalize()} command {command_name}: {shown} is not expanded by "
        f"{target}, so it is kept as written. Use {target}'s native argument syntax."
    )
    return content, []


class CommandIntegrator(BaseIntegrator):
    """Handles integration of APM package prompts into .claude/commands/.

    Transforms .prompt.md files into Claude Code custom slash commands
    during package installation, following the same pattern as PromptIntegrator.
    """

    # Deploys via write_text_lf -> compare adopt candidates in LF mode.
    _LF_NORMALIZED_DEPLOY = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Track which (target_name) values have already received the
        # one-shot Claude-frontmatter-passthrough notice so the message
        # fires once per (install run, target), not once per package or
        # once per file.  Reset implicitly when a new integrator is
        # constructed (one per install run).
        self._passthrough_notified: set[str] = set()

    def _should_emit_passthrough_notice(
        self,
        target_name: str,
        format_id: str,
        *,
        had_dropped_keys: bool,
    ) -> bool:
        """Return True the first time *target_name* sees a passthrough deploy
        in which at least one file actually had dropped keys.

        Only fires for cursor-style targets that reuse the shared
        ``claude_command`` transformer (and would benefit from the
        cross-tool-compatibility explanation).  Returns False for
        targets that have their own dedicated writer (e.g. Gemini),
        and -- per review feedback -- returns False on the happy path
        where no frontmatter keys were dropped (the notice would be
        pure noise then).
        """
        if not had_dropped_keys:
            return False
        if format_id != "claude_command" or target_name == "claude":
            return False
        if target_name in self._passthrough_notified:
            return False
        self._passthrough_notified.add(target_name)
        return True

    def find_prompt_files(self, package_path: Path, source_plan=None) -> list[Path]:
        """Find all .prompt.md files in a package."""
        return self.filter_authorized_files(
            self.find_files_by_glob(package_path, "*.prompt.md", subdirs=[".apm/prompts"]),
            source_plan,
        )

    def _transform_prompt_to_command(
        self,
        source: Path,
        target_name: str | None = None,
        *,
        post: frontmatter.Post | None = None,
    ) -> tuple[str, frontmatter.Post, list[str], list[str]]:
        """Transform a .prompt.md file into Claude command format.

        Args:
            source: Path to the .prompt.md file
            target_name: Deployment target.  Only ``"claude"`` keeps the
                Claude-native keys in ``_CLAUDE_NATIVE_COMMAND_KEYS`` and an
                authored ``arguments``; other targets keep the shared subset.

        Returns:
            Tuple of (command_name, post, warnings, dropped_keys).
            ``dropped_keys`` lists source frontmatter keys that the shared
            command transformer does not preserve (e.g. ``author``,
            ``mcp``, ``parameters`` for Cursor-specific frontmatter).
        """
        command_name, post, warnings, dropped_keys, _mapped = self._render_command_post(
            source, target_name, post=post
        )
        return (command_name, post, warnings, dropped_keys)

    def _render_command_post(
        self,
        source: Path,
        target_name: str | None = None,
        *,
        post: frontmatter.Post | None = None,
    ) -> tuple[str, frontmatter.Post, list[str], list[str], list[str]]:
        """Render *source* as a command post; see ``_transform_prompt_to_command``.

        The fifth element lists the argument names mapped from ``input:``
        (empty when no mapping happened, including when an authored Claude
        ``arguments`` was kept verbatim).
        """
        is_claude = target_name == "claude"
        warnings: list[str] = []

        if post is None:
            post = load_frontmatter(source)

        # Extract command name from filename
        filename = source.name
        if filename.endswith(".prompt.md"):
            command_name = filename[: -len(".prompt.md")]
        else:
            command_name = source.stem

        fields = _command_fields(post.metadata, is_claude)
        claude_metadata = {key: post.metadata[original] for key, original in fields.items()}

        # Map APM 'input' to Claude 'arguments' and 'argument-hint'
        input_names, rejected_names = _extract_input_names(post.metadata.get("input"))
        if rejected_names:
            warnings.append(
                f"input: rejected {len(rejected_names)} invalid name(s) "
                f"(must match [A-Za-z][\\w-]{{0,63}}): "
                f"{', '.join(rejected_names[:5])}" + (" ..." if len(rejected_names) > 5 else "")
            )
        style = _input_style(target_name)
        if input_names and style == "named":
            claude_metadata["arguments"] = input_names
            if "argument-hint" not in claude_metadata:
                claude_metadata["argument-hint"] = " ".join(f"<{name}>" for name in input_names)

        # load_frontmatter strips a fenced body. A shared prompt keeps the
        # whitespace for source offsets and for formats that use it verbatim.
        body = post.content.strip() if post.handler is not None else post.content
        content, input_names = _map_input_references(
            body, input_names, style, target_name, command_name, warnings
        )

        # Create new post with Claude metadata
        new_post = frontmatter.Post(content)
        new_post.metadata = claude_metadata

        # Compute keys present in source frontmatter but not preserved by
        # the shared command transformer.  Surfaced by integrate_command()
        # via diagnostics so users see the lossy transform at install time.
        preserved = _PRESERVED_COMMAND_KEYS
        if is_claude:
            preserved = preserved | _CLAUDE_NATIVE_COMMAND_KEYS
            if "input" not in post.metadata:
                preserved = preserved | {"arguments"}
        dropped_keys = sorted(set(post.metadata.keys()) - preserved, key=str)

        return (command_name, new_post, warnings, dropped_keys, input_names)

    @staticmethod
    def _warn_withheld_command_keys(
        command_name: str,
        withheld_keys: list[str],
        diagnostics: DiagnosticCollector | None,
        pkg_name: str,
    ) -> None:
        """Warn that Claude-native keys were withheld on purpose (inline ``hooks``)."""
        if not withheld_keys or diagnostics is None:
            return
        diagnostics.warn(
            message=(
                f"Claude command {command_name}: frontmatter "
                f"{', '.join(withheld_keys)} withheld. Claude Code supports "
                f"inline hooks on commands, but APM does not yet run them "
                f"through executable consent, so the command was deployed "
                f"without them and may not behave as authored."
            ),
            package=pkg_name,
        )

    def _warn_retained_command(
        self,
        source: Path,
        target_name: str,
        diagnostics: Any,
        pkg_name: str,
        post: frontmatter.Post | None,
    ) -> None:
        """Repeat the render's warnings when the rendered command is retained.

        Adopted and receipted-unchanged commands skip ``integrate_command()``,
        so without this a source that only gained ``hooks:`` would keep the
        hook-free command silently, and a kept ``${input:name}`` would go unnamed
        (#6935).  Called only for files identical to the render (``on_identical``);
        planning passes stay quiet.
        """
        if diagnostics is None or self._overwrite_plan is not None:
            return
        try:
            command_name, _post, warnings, dropped_keys = self._transform_prompt_to_command(
                source, target_name, post=post
            )
        except (yaml.YAMLError, OSError, ValueError) as exc:
            # Kept by a raw-bytes match; report it per file, never abort the run.
            # ValueError covers UnicodeDecodeError on a non-UTF-8 source.
            diagnostics.warn(
                message=(
                    f"Command {source.name} left unchanged: unreadable, malformed "
                    f"or over-budget frontmatter ({exc})."
                ),
                package=pkg_name,
            )
            return
        for warning in warnings:  # e.g. a kept input placeholder (#6935), as on a write
            diagnostics.warn(message=warning, package=pkg_name)
        if target_name != "claude":
            return
        withheld = [k for k in dropped_keys if k in _CLAUDE_WITHHELD_COMMAND_KEYS]
        self._warn_withheld_command_keys(command_name, withheld, diagnostics, pkg_name)

    def integrate_command(
        self,
        source: Path,
        target: Path,
        package_info: Any,
        original_path: Path,
        *,
        diagnostics: DiagnosticCollector | None = None,
        target_name: str = "claude",
        post: frontmatter.Post | None = None,
    ) -> tuple[int, bool, bool]:
        """Integrate a prompt file as a slash command (verbatim copy with format conversion).

        Deploys to ``.claude/commands/`` (Claude Code), ``.cursor/commands/``
        (Cursor), or any other target whose ``commands`` primitive uses the
        shared ``claude_command`` format_id.  ``target_name`` is woven into
        diagnostic messages so users can tell which IDE the command was
        installed for.

        TODO(cursor-command-format): track via dedicated follow-up issue
        once filed.  Cursor currently reuses the ``claude_command``
        transformer which preserves only a common subset of frontmatter
        (description, allowed-tools, model, argument-hint, input).  When a
        dedicated ``cursor_command`` transformer lands, the target
        dispatch in ``integrate_commands_for_target`` should branch to
        it.  Dropped keys are surfaced via diagnostics.warn() per file
        in the meantime.

        Args:
            source: Source .prompt.md file path
            target: Target command file path (e.g. .claude/commands/foo.md
                    or .cursor/commands/foo.md)
            package_info: PackageInfo object with package metadata
            original_path: Original path to the prompt file
            diagnostics: Optional DiagnosticCollector for surfacing warnings.
            target_name: Name of the deployment target (e.g. ``"claude"``,
                ``"cursor"``, ``"opencode"``) so diagnostic messages stay
                target-agnostic instead of always saying "Claude".

        Returns:
            tuple[int, bool, bool]: (links_resolved, written, had_dropped_keys).
            ``written`` is False when a critical post-transform security
            finding causes the write to be skipped (defense-in-depth on
            top of the pre-install BLOCK gate).  ``had_dropped_keys`` is
            True when the source frontmatter carried at least one key
            outside the cross-tool subset preserved by the shared
            ``claude_command`` transformer; the dispatcher uses this to
            decide whether to surface the one-shot passthrough notice.
        """
        # Transform to command format
        command_name, post, warnings, dropped_keys, mapped_args = self._render_command_post(
            source, target_name, post=post
        )

        # Resolve context links in content
        post.content, links_resolved = self.resolve_links(post.content, source, target)

        pkg_name = getattr(
            getattr(package_info, "package", None),
            "name",
            "",
        )

        # Surface dropped (lossy-transform) frontmatter keys.  The shared
        # claude_command transformer preserves only a common subset of
        # frontmatter.  A key the target format cannot carry is expected
        # behaviour, not a problem the user must act on, so it is a verbose
        # note rather than a [!] warning (#4182).  Claude-native keys that
        # APM withholds on purpose (inline ``hooks``) change how the command
        # behaves, so they stay a warning.
        withheld_keys: list[str] = []
        unsupported_keys = dropped_keys
        display_keys = _PRESERVED_COMMAND_KEYS_DISPLAY
        if target_name == "claude":
            withheld_keys = [k for k in dropped_keys if k in _CLAUDE_WITHHELD_COMMAND_KEYS]
            unsupported_keys = [k for k in dropped_keys if k not in _CLAUDE_WITHHELD_COMMAND_KEYS]
            display_keys = display_keys | _CLAUDE_NATIVE_COMMAND_KEYS | {"arguments"}
        if unsupported_keys and diagnostics is not None and getattr(diagnostics, "verbose", False):
            preserved_list = ", ".join(sorted(display_keys))
            diagnostics.info(
                message=(
                    f"{target_name.capitalize()} command {command_name}: "
                    f"frontmatter keys not supported for {target_name} commands "
                    f"and were dropped: {', '.join(unsupported_keys)}. "
                    f"Supported keys: {preserved_list}."
                ),
                package=pkg_name,
            )
        self._warn_withheld_command_keys(command_name, withheld_keys, diagnostics, pkg_name)

        # Surface install-time info when input -> arguments mapping happened so
        # users aren't surprised by content that differs from the source package.
        if mapped_args and diagnostics is not None:
            diagnostics.info(
                message=(
                    f"Mapped input -> command arguments in {target.name}: "
                    f"[{', '.join(mapped_args)}]"
                ),
                package=pkg_name,
                detail=(
                    f"${{input:name}} references in {source.name} were rewritten to "
                    + (
                        "$1..$n in input: order."
                        if _input_style(target_name) == "positional"
                        else "$name and 'argument-hint' was generated unless explicitly set."
                    )
                ),
            )

        # Defense-in-depth: scan compiled command before writing.  Uses
        # BLOCK_POLICY so a critical finding introduced by the
        # transform itself (e.g. via link resolution) prevents the file
        # from being written -- matches the secure-by-default contract
        # of the pre-install BLOCK gate that scans source files.
        # Fail-closed on missing/broken security gate (re-raise ImportError);
        # other I/O-style errors are surfaced as a warning so installs stay observable.
        compiled = frontmatter.dumps(post)
        scan_verdict = None
        try:
            scan_verdict = SecurityGate.scan_text(
                compiled,
                str(target),
                policy=BLOCK_POLICY,
            )
        except ImportError:
            # Missing/tampered gate must not silently become a no-op.
            raise
        except (OSError, ValueError) as exc:
            warnings.append(f"{target.name}: security scan skipped due to scan error: {exc}")

        security_messages: list[tuple[str, str, str]] = []
        if scan_verdict is not None:
            if scan_verdict.has_critical:
                security_messages.append(
                    (
                        f"Critical hidden characters in {target.name}",
                        (
                            f"{scan_verdict.critical_count} critical, "
                            f"{scan_verdict.warning_count} warning(s) -- "
                            f"run 'apm audit --file {target}' to inspect"
                        ),
                        "critical",
                    )
                )
            elif scan_verdict.has_findings:
                security_messages.append(
                    (
                        f"Hidden character warnings in {target.name}",
                        (
                            f"{scan_verdict.warning_count} warning(s) -- "
                            f"run 'apm audit --file {target}' to inspect"
                        ),
                        "warning",
                    )
                )

        # Surface security findings via diagnostics.security() with correct severity.
        for message, detail, severity in security_messages:
            if diagnostics is not None:
                diagnostics.security(
                    message=message,
                    package=pkg_name,
                    detail=detail,
                    severity=severity,
                )
            else:
                logger.warning("%s: %s", message, detail)

        # Surface non-security warnings (e.g. parse / scan-error / rejected
        # input names) via the general warning channel so they don't get
        # miscategorized as security findings.
        for warning in warnings:
            if diagnostics is not None:
                diagnostics.warn(
                    message=warning,
                    package=pkg_name,
                )
            else:
                logger.warning(warning)

        # Defense-in-depth skip: a critical post-transform finding must
        # not be deployed.  Surfaced as severity=critical above so the
        # user sees why nothing landed on disk.
        if scan_verdict is not None and scan_verdict.has_critical:
            return (links_resolved, False, bool(dropped_keys))

        # Ensure target directory exists
        write_seam.mkdir(target.parent, parents=True, exist_ok=True)

        # A byte-identical rendered command is left untouched (#4184); the
        # write is LF on every platform, as _LF_NORMALIZED_DEPLOY declares.
        self.write_text_if_changed(target, compiled)

        return (links_resolved, True, bool(dropped_keys))

    # ------------------------------------------------------------------
    # Target-driven API (data-driven dispatch)
    # ------------------------------------------------------------------

    def integrate_commands_for_target(
        self,
        target: TargetProfile,
        package_info,
        project_root: Path,
        *,
        force: bool = False,
        managed_files: set = None,  # noqa: RUF013
        diagnostics=None,
        scope=None,
        source_plan=None,
        skill_pairing=None,
        skill_targets=None,
    ) -> IntegrationResult:
        """Integrate prompt files as commands for a single *target*.

        Reads deployment paths from *target*'s ``commands`` primitive
        mapping, applying the opt-in guard when ``auto_create`` is
        ``False``.
        """
        mapping = target.primitives.get("commands")
        if not mapping:
            return IntegrationResult(0, 0, 0, [], 0)

        # Hoist the per-package name lookup once -- used by every
        # diagnostic emitted below instead of being recomputed at each
        # call site (was duplicated 4x in this method).
        pkg_name = getattr(
            getattr(package_info, "package", None),
            "name",
            "",
        )

        effective_root = mapping.deploy_root or target.root_dir
        target_root = project_root / effective_root
        if not target.auto_create and not (project_root / target.root_dir).is_dir():
            # Surface a discoverability note so users (and CI logs) see
            # why the target was skipped.
            if diagnostics is not None:
                diagnostics.info(
                    message=(
                        f"Skipped {target.root_dir}/{mapping.subdir}/ -- "
                        f"create a {target.root_dir}/ directory to enable "
                        f"{target.name} command deployment."
                    ),
                    package=pkg_name,
                )
            return IntegrationResult(0, 0, 0, [], 0)

        prompt_files = self.find_prompt_files(package_info.install_path, source_plan)
        if not prompt_files:
            return IntegrationResult(0, 0, 0, [], 0)

        # NOTE: the one-shot passthrough notice that used to fire here
        # is now emitted *after* the loop, gated on whether at least one
        # file in the batch actually had dropped frontmatter keys.  This
        # avoids polluting the happy path on Cursor installs of packages
        # whose prompts only use the cross-tool subset.
        self.init_target_link_resolver(
            package_info, project_root, target, source_plan, skill_pairing, skill_targets
        )

        commands_dir = target_root / mapping.subdir
        files_integrated = 0
        files_skipped = 0
        files_adopted = 0
        target_paths: list[Path] = []
        total_links_resolved = 0
        any_dropped_keys = False

        from apm_cli.integration.prompt_integrator import _is_workflow_shape, read_deployment_prompt

        for prompt_file in prompt_files:
            # Skip workflow-shape prompts: they belong to the Copilot
            # App workflows table, not a slash-command directory.  This
            # is the central fix for Option B's slash-command leak:
            # a single .prompt.md file with execution metadata used to
            # ship to .claude/commands/, .cursor/commands/, .gemini/
            # commands/, .copilot/prompts/ AND the App DB.  Only the
            # last destination was correct.
            original, post = read_deployment_prompt(prompt_file)
            if post is not None and _is_workflow_shape(post.metadata):
                files_skipped += 1
                continue

            filename = prompt_file.name
            if filename.endswith(".prompt.md"):
                base_name = filename[: -len(".prompt.md")]
            else:
                base_name = prompt_file.stem

            # Containment: reject base names containing path traversal
            # sequences before joining into commands_dir.  A malicious
            # package shipping ``../../evil.prompt.md`` would otherwise
            # escape the target commands directory.
            try:
                validate_path_segments(base_name, context="command filename")
            except PathTraversalError as exc:
                if diagnostics is not None:
                    diagnostics.warn(
                        message=f"Rejected command filename: {exc}",
                        package=pkg_name,
                    )
                files_skipped += 1
                continue

            target_path = commands_dir / f"{base_name}{mapping.extension}"

            # Defense-in-depth: assert the resolved target stays inside
            # the commands directory even if validate_path_segments was
            # bypassed by a future regression.
            try:
                ensure_path_within(target_path, commands_dir)
            except PathTraversalError as exc:
                if diagnostics is not None:
                    diagnostics.warn(
                        message=f"Rejected command target path: {exc}",
                        package=pkg_name,
                    )
                files_skipped += 1
                continue

            rel_path = portable_relpath(target_path, project_root)

            skip, adopted = self._check_adopt_or_skip(
                target_path,
                prompt_file,
                rel_path,
                managed_files,
                force,
                diagnostics,
                target_paths,
                expected_content=self._rendered_command(
                    prompt_file, target_path, mapping, target.name, original, post
                ),
                # Only a file holding the hook-free render was deployed without
                # hooks; a kept user file or legacy adopt may carry its own.
                on_identical=functools.partial(
                    self._warn_retained_command,
                    prompt_file,
                    target.name,
                    diagnostics,
                    pkg_name,
                    post,
                ),
            )
            if skip:
                if adopted:
                    files_adopted += 1
                else:
                    files_skipped += 1
                continue

            prior_bytes = target_path.read_bytes() if target_path.is_file() else None
            if mapping.format_id == "gemini_command":
                try:
                    raw_links = self._write_gemini_command(
                        prompt_file, target_path, resolve_links=self.resolve_links, post=post
                    )
                except yaml.YAMLError as exc:
                    if diagnostics is not None:
                        diagnostics.warn(
                            message=(
                                f"Skipped command {prompt_file.name}: malformed or "
                                f"over-budget YAML frontmatter ({exc})."
                            ),
                            package=getattr(getattr(package_info, "package", None), "name", ""),
                        )
                    files_skipped += 1
                    continue
                links_resolved = (
                    raw_links
                    if isinstance(raw_links, int) and not isinstance(raw_links, bool)
                    else 0
                )
                written = True
                had_dropped = False
            else:
                # Cursor reuses the shared claude_command transformer;
                # pass target.name so diagnostic messages stay
                # target-agnostic (no Claude branding for Cursor
                # installs).  See the cursor-command-format TODO on
                # KNOWN_TARGETS["cursor"]["commands"] in targets.py.
                try:
                    links_resolved, written, had_dropped = self.integrate_command(
                        prompt_file,
                        target_path,
                        package_info,
                        prompt_file,
                        diagnostics=diagnostics,
                        target_name=target.name,
                        post=post,
                    )
                except yaml.YAMLError as exc:
                    # A malformed / over-budget frontmatter block must fail
                    # CLOSED with a per-file diagnostic, never abort the whole
                    # run.  ``apm install`` already degrades this way via the
                    # per-package wrapper in install/template.py; the audit
                    # drift-replay loop (install/drift.py::run_replay) has no
                    # such catcher, so an unwrapped raise here would crash the
                    # entire audit with a traceback.
                    if diagnostics is not None:
                        diagnostics.warn(
                            message=(
                                f"Skipped command {prompt_file.name}: malformed or "
                                f"over-budget YAML frontmatter ({exc})."
                            ),
                            package=getattr(getattr(package_info, "package", None), "name", ""),
                        )
                    files_skipped += 1
                    continue
            if not written:
                self._missing_contexts.pop(target_path, None)
                # Critical post-transform finding -- defense-in-depth
                # skip already surfaced via diagnostics.security().
                files_skipped += 1
                continue
            if had_dropped:
                any_dropped_keys = True
            target_paths.append(target_path)
            self._map_command_links(prompt_file, target_path, mapping, target.name, original, post)
            self._report_missing_contexts(target_path, diagnostics)
            # Rendered bytes already on disk are adopted, not integrated (#4184).
            if prior_bytes is not None and target_path.read_bytes() == prior_bytes:
                files_adopted += 1
                continue
            files_integrated += 1
            total_links_resolved += links_resolved
            self.note_rendered_write(target_path)

        # One-shot install-time notice for cursor-style targets that
        # actually dropped at least one frontmatter key in this batch.
        # Suppressed on the happy path (no dropped keys) to avoid
        # noise on Cursor installs of packages whose prompts only use
        # the cross-tool subset.  Per-file dropped-keys warnings already
        # fire from integrate_command() for keys that *are* discarded;
        # this one-shot info adds the cross-tool-compatibility context
        # so users who inspect ``.cursor/commands/*.md`` and see
        # Claude-style frontmatter understand it is intentional.
        if diagnostics is not None and self._should_emit_passthrough_notice(
            target.name,
            mapping.format_id,
            had_dropped_keys=any_dropped_keys,
        ):
            diagnostics.info(
                message=(
                    f"{target.name.capitalize()} command files keep "
                    f"Claude-compatible frontmatter (description, "
                    f"allowed-tools, model, argument-hint, input) "
                    f"intentionally for cross-tool compatibility."
                ),
                package=pkg_name,
            )

        return IntegrationResult(
            files_integrated=files_integrated,
            files_updated=0,
            files_skipped=files_skipped,
            target_paths=target_paths,
            links_resolved=total_links_resolved,
            files_adopted=files_adopted,
        )

    def sync_for_target(
        self,
        target: TargetProfile,
        apm_package,
        project_root: Path,
        managed_files: set = None,  # noqa: RUF013
        evidence: DeploymentEvidence | None = None,
    ) -> dict:
        """Remove APM-managed command files for a single *target*."""
        mapping = target.primitives.get("commands")
        if not mapping:
            return {"files_removed": 0, "errors": 0}
        effective_root = mapping.deploy_root or target.root_dir
        prefix = f"{effective_root}/{mapping.subdir}/"
        legacy_dir = project_root / effective_root / mapping.subdir
        return self.sync_remove_files(
            project_root,
            managed_files,
            prefix=prefix,
            legacy_glob_dir=legacy_dir,
            legacy_glob_pattern="*-apm.md",
            targets=[target],
            evidence=evidence,
        )

    def _map_command_links(self, source, target, mapping, target_name, original, post) -> None:
        """Map the retained command fields and body back to the authored prompt."""
        if post is None:
            return
        fields = (
            ("description",)
            if mapping.format_id == "gemini_command"
            else _command_fields(post.metadata, target_name == "claude").values()
        )
        self._map_source_links(source, target, original, post.content, fields)

    def _rendered_command(
        self,
        source: Path,
        target: Path,
        mapping: Any,
        target_name: str,
        original: str,
        post: frontmatter.Post | None,
    ) -> str | None:
        """Compare an existing command with the render of the already parsed prompt."""
        if post is None or not target.is_file():
            return None
        try:
            if mapping.format_id == "gemini_command":
                rendered = self._gemini_command_text(
                    source, target=target, resolve_links=self.resolve_links, post=post
                )
            else:
                _, command, *_ = self._transform_prompt_to_command(source, target_name, post=post)
                command.content, _ = self.resolve_links(command.content, source, target)
                rendered = frontmatter.dumps(command)
        except Exception:
            return None
        self._map_command_links(source, target, mapping, target_name, original, post)
        return rendered

    # ------------------------------------------------------------------
    # Gemini CLI Commands (.toml format)
    # ------------------------------------------------------------------

    @staticmethod
    def _render_gemini_command(
        source: Path,
        target: Path | None = None,
        resolve_links: Callable[[str, Path, Path], tuple[str, int]] | None = None,
        *,
        post: frontmatter.Post | None = None,
    ) -> tuple[str, int]:
        """Render a ``.prompt.md`` file as Gemini CLI ``.toml`` command text and link count."""
        import toml as _toml

        if post is None:
            post = load_frontmatter(source)

        description = post.metadata.get("description", "")
        prompt_text = post.content
        links_resolved = 0
        if resolve_links is not None and target is not None:
            prompt_text, links_resolved = resolve_links(prompt_text, source, target)
        prompt_text = prompt_text.strip()
        prompt_text = prompt_text.replace("$ARGUMENTS", "{{args}}")

        if re.search(r"(?<!\d)\$\d+", prompt_text):
            prompt_text = f"Arguments: {{{{args}}}}\n\n{prompt_text}"

        doc = {"prompt": prompt_text}
        if description:
            doc = {"description": description, "prompt": prompt_text}

        return _toml.dumps(doc), links_resolved

    @staticmethod
    def _write_gemini_command(
        source: Path,
        target: Path,
        resolve_links: Callable[[str, Path, Path], tuple[str, int]] | None = None,
        *,
        post: frontmatter.Post | None = None,
    ) -> int:
        """Transform a ``.prompt.md`` file to Gemini CLI ``.toml`` format.

        Parses YAML frontmatter for ``description``, uses the markdown
        body as the ``prompt`` field.  Replaces ``$ARGUMENTS`` with
        ``{{args}}`` (Gemini CLI's argument interpolation syntax).

        Ref: https://geminicli.com/docs/cli/gemini-md/
        """
        text, links_resolved = CommandIntegrator._render_gemini_command(
            source, target=target, resolve_links=resolve_links, post=post
        )
        write_seam.mkdir(target.parent, parents=True, exist_ok=True)
        BaseIntegrator.write_text_if_changed(target, text)
        return links_resolved

    @staticmethod
    def _gemini_command_text(
        source: Path,
        target: Path | None = None,
        resolve_links: Callable[[str, Path, Path], tuple[str, int]] | None = None,
        *,
        post: frontmatter.Post | None = None,
    ) -> str:
        """Render a ``.prompt.md`` file as Gemini CLI ``.toml`` command text."""
        text, _ = CommandIntegrator._render_gemini_command(
            source, target=target, resolve_links=resolve_links, post=post
        )
        return text

    # ------------------------------------------------------------------
    # Legacy per-target API (DEPRECATED)
    #
    # These methods hardcode a specific target and bypass scope
    # resolution.  Use the target-driven API (*_for_target) with
    # profiles from resolve_targets() instead.
    #
    # Kept for backward compatibility with external consumers.
    # Do NOT add new per-target methods here.
    # ------------------------------------------------------------------

    # DEPRECATED: use integrate_commands_for_target(KNOWN_TARGETS["claude"], ...) instead.
    def integrate_package_commands(
        self,
        package_info,
        project_root: Path,
        force: bool = False,
        managed_files: set = None,  # noqa: RUF013
        diagnostics=None,
    ) -> IntegrationResult:
        """Integrate prompt files as Claude commands (.claude/commands/).

        Legacy compat: ensures ``.claude/`` exists so the target-driven
        method does not skip.
        """
        from apm_cli.integration.targets import KNOWN_TARGETS

        write_seam.mkdir(project_root / ".claude", parents=True, exist_ok=True)
        return self.integrate_commands_for_target(
            KNOWN_TARGETS["claude"],
            package_info,
            project_root,
            force=force,
            managed_files=managed_files,
            diagnostics=diagnostics,
        )

    # DEPRECATED: use sync_for_target(KNOWN_TARGETS["claude"], ...) instead.
    def sync_integration(  # pylint: disable=duplicate-code  # deprecated shim; structural similarity is intentional
        self,
        apm_package,
        project_root: Path,
        managed_files: set = None,  # noqa: RUF013
    ) -> dict:
        """Remove APM-managed command files from .claude/commands/."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        return self.sync_for_target(
            KNOWN_TARGETS["claude"],
            apm_package,
            project_root,
            managed_files=managed_files,
        )

    # DEPRECATED: use sync_for_target(KNOWN_TARGETS["claude"], ...) instead.
    def remove_package_commands(
        self,
        package_name: str,
        project_root: Path,
        managed_files: set = None,  # noqa: RUF013
    ) -> int:
        """Remove APM-managed command files."""
        stats = self.sync_integration(None, project_root, managed_files=managed_files)
        return stats["files_removed"]

    # DEPRECATED: use integrate_commands_for_target(KNOWN_TARGETS["opencode"], ...) instead.
    def integrate_package_commands_opencode(
        self,
        package_info,
        project_root: Path,
        force: bool = False,
        managed_files: set = None,  # noqa: RUF013
        diagnostics=None,
    ) -> IntegrationResult:
        """Integrate prompt files as OpenCode commands (.opencode/commands/)."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        return self.integrate_commands_for_target(
            KNOWN_TARGETS["opencode"],
            package_info,
            project_root,
            force=force,
            managed_files=managed_files,
            diagnostics=diagnostics,
        )

    # DEPRECATED: use sync_for_target(KNOWN_TARGETS["opencode"], ...) instead.
    def sync_integration_opencode(  # pylint: disable=duplicate-code  # deprecated shim; structural similarity is intentional
        self,
        apm_package,
        project_root: Path,
        managed_files: set = None,  # noqa: RUF013
    ) -> dict:
        """Remove APM-managed command files from .opencode/commands/."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        return self.sync_for_target(
            KNOWN_TARGETS["opencode"],
            apm_package,
            project_root,
            managed_files=managed_files,
        )
