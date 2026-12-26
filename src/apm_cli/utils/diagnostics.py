"""Diagnostic collector for structured warning/error reporting.

Provides a collect-then-render pattern: integrators push diagnostics
during install (or any command), and the collector renders a clean,
grouped summary at the end.  This replaces inline ``print()`` /
``_rich_warning()`` calls that previously produced noisy, repetitive
output when many packages are involved.
"""

import threading
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path

from apm_cli.core.remediation import LOCAL_FILES_COLLIDE
from apm_cli.utils.console import (
    _get_console,  # noqa: F401 -- re-exported; tests patch apm_cli.utils.diagnostics._get_console
    _rich_echo,
    _rich_info,
    _rich_warning,
)

# Diagnostic categories -- used as grouping keys in render_summary()
CATEGORY_COLLISION = "collision"
CATEGORY_OVERWRITE = "overwrite"
CATEGORY_WARNING = "warning"
WARNING_AGENT_PLUGIN_TARGET_EXCLUDED = "agent_plugin_target_excluded"
# Reserved for agent source semantics dropped during target-format translation.
CATEGORY_AGENT_LOSSY_COMPILATION = "agent_lossy_compilation"
CATEGORY_ERROR = "error"
CATEGORY_SECURITY = "security"
CATEGORY_POLICY = "policy"
CATEGORY_AUTH = "auth"
CATEGORY_DRIFT = "drift"
# Expected same-name dedup: one kept copy, the others skipped (#7075).
CATEGORY_SAME_NAME = "same_name"
CATEGORY_INFO = "info"

# Drift severities: kinds of divergence from the lockfile-defined state.
DRIFT_MODIFIED = "modified"  # tracked file content changed
DRIFT_UNINTEGRATED = "unintegrated"  # tracked file missing from project
DRIFT_ORPHANED = "orphaned"  # tracked in lockfile but not produced by replay

_CATEGORY_ORDER = [
    CATEGORY_SECURITY,
    CATEGORY_POLICY,
    CATEGORY_AUTH,
    CATEGORY_DRIFT,
    CATEGORY_COLLISION,
    CATEGORY_OVERWRITE,
    CATEGORY_AGENT_LOSSY_COMPILATION,
    CATEGORY_WARNING,
    CATEGORY_ERROR,
    CATEGORY_SAME_NAME,
    CATEGORY_INFO,
]


def printable_ascii_text(value: str) -> str:
    """Replace non-printable or non-ASCII characters for safe diagnostics."""
    ascii_only = value.encode("ascii", "replace").decode("ascii")
    return "".join("?" if ord(char) < 0x20 or ord(char) == 0x7F else char for char in ascii_only)


def shown_name(value: str, limit: int = 200) -> str:
    """*value* as one short, printable diagnostic field: escaped, then truncated."""
    text = printable_ascii_text(value)
    return text if len(text) <= limit else f"{text[:limit]}...({len(value)} chars)"


def terminal_safe_text(value: str, *, multiline: bool = False) -> str:
    """*value* with each control character shown as a visible ``\\xNN`` escape (#5990).

    Tabs stay, and line breaks stay only in a *multiline* field (a message or
    detail), so a package name cannot forge another summary line.
    Non-ASCII stays for the console's own visible escaping. Render-time only:
    callers group and count by the original value.
    """
    kept = "\n\t" if multiline else "\t"
    return "".join(f"\\x{ord(char):02x}" if _is_control(char, kept) else char for char in value)


def _is_control(char: str, kept: str) -> bool:
    code = ord(char)
    return (code < 0x20 and char not in kept) or 0x7F <= code <= 0x9F


@dataclass(frozen=True)
class Diagnostic:
    """Single diagnostic message produced during an operation."""

    message: str
    category: str
    package: str = ""
    detail: str = ""
    severity: str = ""  # e.g. "critical", "warning", "info", or warning subtype


class DiagnosticCollector:
    """Collects diagnostics during a multi-package operation and renders
    a grouped summary at the end.

    Thread-safe: multiple integrators may push diagnostics concurrently
    during parallel installs.
    """

    def __init__(self, verbose: bool = False) -> None:
        self.verbose = verbose
        self._diagnostics: list[Diagnostic] = []
        self._named_elsewhere: frozenset[str] = frozenset()
        self._warned_once: set[tuple[str, str]] = set()
        self._context_links: dict[Path, dict[tuple[str, int], str]] = {}
        self._grouped: dict[str, tuple[int, list[str]]] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Recording helpers
    # ------------------------------------------------------------------

    def skip(self, path: str, package: str = "") -> None:
        """Record a collision skip (file exists, not managed by APM)."""
        with self._lock:
            if self._covers(path):
                return
            self._diagnostics.append(
                Diagnostic(
                    message=path,
                    category=CATEGORY_COLLISION,
                    package=package,
                )
            )

    def retract_skips(self, paths) -> None:
        """Withdraw collision skips for files another line already names (#6608 R8b).

        A skip for a kept path, or for the skill folder holding it, is dropped now
        and refused later in the run, so the generic skipped-files count never
        names that file a second time.
        """
        kept = {str(path).replace("\\", "/") for path in paths}
        if not kept:
            return
        with self._lock:
            self._named_elsewhere = self._named_elsewhere | kept
            self._diagnostics = [
                d
                for d in self._diagnostics
                if d.category != CATEGORY_COLLISION or not self._covers(d.message)
            ]

    def named_elsewhere(self, path: str) -> bool:
        """Whether another line already names *path* (a pull-risk warning, #6972)."""
        return str(path).replace("\\", "/") in self._named_elsewhere

    def _covers(self, path: str) -> bool:
        folder = path.replace("\\", "/").rstrip("/")
        named = self._named_elsewhere
        return folder in named or any(kept.startswith(f"{folder}/") for kept in named)

    def overwrite(self, path: str, package: str = "", detail: str = "") -> None:
        """Record a sub-skill or file overwrite."""
        with self._lock:
            self._diagnostics.append(
                Diagnostic(
                    message=path,
                    category=CATEGORY_OVERWRITE,
                    package=package,
                    detail=detail,
                )
            )

    def restate(self, old: str, new: str) -> None:
        """Replace a recorded message with *new*, so it states the end state (R151)."""
        with self._lock:
            self._diagnostics = [
                replace(d, message=new) if d.message == old else d for d in self._diagnostics
            ]

    def warn(
        self,
        message: str,
        package: str = "",
        detail: str = "",
        severity: str = "",
    ) -> None:
        """Record a general warning."""
        with self._lock:
            self._diagnostics.append(
                Diagnostic(
                    message=message,
                    category=CATEGORY_WARNING,
                    package=package,
                    detail=detail,
                    severity=severity,
                )
            )

    def warn_grouped(self, key: str, item: str, render: Callable[[list[str]], str]) -> None:
        """One warning per *key* for the whole operation, naming every *item* (I9).

        The first call records ``render([item])``; each later new item re-renders
        the same warning in place, so N packages give one line, not N.
        """
        self._record_grouped(
            key, item, lambda items: (render(items), ""), category=CATEGORY_WARNING
        )

    def warn_grouped_detail(
        self,
        key: str,
        item: str,
        render: Callable[[list[str]], tuple[str, str]],
        *,
        package: str = "",
    ) -> None:
        """Like :meth:`warn_grouped`, where *render* returns ``(message, detail)``; the
        detail (one line per item) shows only with ``--verbose`` (#7075)."""
        self._record_grouped(key, item, render, category=CATEGORY_WARNING, package=package)

    def same_name_grouped(
        self, key: str, item: str, render: Callable[[list[str]], tuple[str, str]]
    ) -> None:
        """One ``[!]`` line per deployed path or skill name several packages ship (#7075).

        A copy the user declared is not deployed, so each is a warning naming the
        packages, grouped once per path or name; *render* returns ``(message,
        detail)`` and the per-package detail shows only with ``--verbose``.
        """
        self._record_grouped(key, item, render, category=CATEGORY_SAME_NAME)

    def _record_grouped(
        self,
        key: str,
        item: str,
        render: Callable[[list[str]], tuple[str, str]],
        *,
        category: str,
        package: str = "",
    ) -> None:
        with self._lock:
            index, items = self._grouped.get(key, (len(self._diagnostics), []))
            if item in items:
                return
            items.append(item)
            message, detail = render(list(items))
            diagnostic = Diagnostic(
                message=message, category=category, package=package, detail=detail
            )
            if key in self._grouped:
                self._diagnostics[index] = diagnostic
            else:
                self._grouped[key] = (index, items)
                self._diagnostics.append(diagnostic)

    def warn_once(
        self, message: str, package: str = "", *, key: str = "", per_package: bool = True
    ) -> None:
        """Record a warning once per package and *key* (I9: named once).

        For a per-file finding that every target's pass rediscovers; *key* is the
        file's identity, so two files with the same message are both named.
        With *per_package* false, the first package to report *key* names it once.
        """
        with self._lock:
            ident = (package if per_package else "", key or message)
            if ident in self._warned_once:
                return
            self._warned_once.add(ident)
            self._diagnostics.append(
                Diagnostic(message=message, category=CATEGORY_WARNING, package=package)
            )

    def context_links(self, target: Path, source: str = "", misses=()) -> None:
        """Keep only the last deployment at each path, including a clean overwrite (#7252)."""
        with self._lock:
            if misses:
                self._context_links[target] = {
                    (source, m.position): printable_ascii_text(f"{source}: {m.message}")
                    for m in misses
                }
            else:
                self._context_links.pop(target, None)

    def agent_plugin_target_excluded(
        self,
        message: str,
        package: str = "",
        detail: str = "",
    ) -> None:
        """Record an Agent Plugin target exclusion warning."""
        self.warn(
            message,
            package=package,
            detail=detail,
            severity=WARNING_AGENT_PLUGIN_TARGET_EXCLUDED,
        )

    def lossy_agent_compilation(
        self,
        message: str,
        package: str = "",
        detail: str = "",
    ) -> None:
        """Record a warning that target conversion discarded agent semantics."""
        with self._lock:
            self._diagnostics.append(
                Diagnostic(
                    message=message,
                    category=CATEGORY_AGENT_LOSSY_COMPILATION,
                    package=package,
                    detail=detail,
                )
            )

    def error(self, message: str, package: str = "", detail: str = "") -> None:
        """Record an error (download failure, integration failure, etc.)."""
        with self._lock:
            self._diagnostics.append(
                Diagnostic(
                    message=message,
                    category=CATEGORY_ERROR,
                    package=package,
                    detail=detail,
                )
            )

    def security(
        self,
        message: str,
        package: str = "",
        detail: str = "",
        severity: str = "warning",
    ) -> None:
        """Record a security finding (hidden characters, etc.)."""
        with self._lock:
            self._diagnostics.append(
                Diagnostic(
                    message=message,
                    category=CATEGORY_SECURITY,
                    package=package,
                    detail=detail,
                    severity=severity,
                )
            )

    def info(self, message: str, package: str = "", detail: str = "") -> None:
        """Record an informational hint (non-blocking, actionable guidance)."""
        with self._lock:
            self._diagnostics.append(
                Diagnostic(
                    message=message,
                    category=CATEGORY_INFO,
                    package=package,
                    detail=detail,
                )
            )

    def policy(
        self,
        message: str,
        package: str = "",
        detail: str = "",
        severity: str = "warning",
    ) -> None:
        """Record a policy violation (blocked dep, denied source, etc.).

        A violation reported again by a later phase of the same command (the
        same package, message and severity) is recorded once (#4307).
        """
        diagnostic = Diagnostic(
            message=message,
            category=CATEGORY_POLICY,
            package=package,
            detail=detail,
            severity=severity,
        )
        with self._lock:
            if diagnostic not in self._diagnostics:
                self._diagnostics.append(diagnostic)

    def auth(self, message: str, package: str = "", detail: str = "") -> None:
        """Record an authentication diagnostic (credential resolution, fallback, EMU detection)."""
        with self._lock:
            self._diagnostics.append(
                Diagnostic(
                    message=message,
                    category=CATEGORY_AUTH,
                    package=package,
                    detail=detail,
                )
            )

    def drift(
        self,
        path: str,
        kind: str,
        package: str = "",
        detail: str = "",
    ) -> None:
        """Record a drift finding from ``apm audit`` replay.

        Parameters
        ----------
        path : str
            Project-relative path of the divergent file.
        kind : str
            One of ``DRIFT_MODIFIED``, ``DRIFT_UNINTEGRATED``, ``DRIFT_ORPHANED``.
        package : str
            Package name owning the file (best-effort; may be empty for orphans).
        detail : str
            Optional inline diff or extra context (rendered only in verbose).
        """
        with self._lock:
            self._diagnostics.append(
                Diagnostic(
                    message=path,
                    category=CATEGORY_DRIFT,
                    package=package,
                    detail=detail,
                    severity=kind,
                )
            )

    # ------------------------------------------------------------------
    # Query helpers
    # ------------------------------------------------------------------

    @property
    def has_diagnostics(self) -> bool:
        """Return True if any diagnostics have been recorded."""
        return bool(self._diagnostics or self._context_links)

    @property
    def error_count(self) -> int:
        return sum(1 for d in self._diagnostics if d.category == CATEGORY_ERROR)

    @property
    def agent_plugin_target_excluded_count(self) -> int:
        """Return target-excluded Agent Plugin warning count."""
        return sum(
            1
            for d in self._diagnostics
            if d.category == CATEGORY_WARNING and d.severity == WARNING_AGENT_PLUGIN_TARGET_EXCLUDED
        )

    @property
    def security_count(self) -> int:
        """Return number of security findings."""
        return sum(1 for d in self._diagnostics if d.category == CATEGORY_SECURITY)

    @property
    def auth_count(self) -> int:
        """Return number of auth diagnostics."""
        return sum(1 for d in self._diagnostics if d.category == CATEGORY_AUTH)

    @property
    def policy_count(self) -> int:
        """Return number of policy diagnostics."""
        return sum(1 for d in self._diagnostics if d.category == CATEGORY_POLICY)

    @property
    def drift_count(self) -> int:
        """Return number of drift findings."""
        return sum(1 for d in self._diagnostics if d.category == CATEGORY_DRIFT)

    @property
    def failed_package_count(self) -> int:
        """Packages that failed, counted as the error summary counts them (#4703).

        Each attributed package counts once, however many errors or critical
        security findings it has (a package blocked for critical hidden
        characters is recorded as a security finding, not an error, but it
        was not deployed); each unattributed error counts on its own.
        """
        failed = [
            d
            for d in self._diagnostics
            if d.category == CATEGORY_ERROR
            or (d.category == CATEGORY_SECURITY and d.severity == "critical")
        ]
        return len({d.package for d in failed if d.package}) + sum(
            1 for d in failed if not d.package and d.category == CATEGORY_ERROR
        )

    @property
    def has_critical_security(self) -> bool:
        """Return True if any critical-severity security finding exists."""
        return any(
            d.category == CATEGORY_SECURITY and d.severity == "critical" for d in self._diagnostics
        )

    def _all_diagnostics(self) -> Iterator[Diagnostic]:
        yield from self._diagnostics
        # A source link can survive in several harnesses or only one of them.
        seen = set()
        counts: Counter[str] = Counter()
        for links in self._context_links.values():
            for position, message in links.items():
                if position in seen:
                    continue
                seen.add(position)
                counts[message] += 1
                if counts[message] > 1:
                    message += f" (occurrence {counts[message]})"
                yield Diagnostic(message, CATEGORY_WARNING)

    def by_category(self) -> dict[str, list[Diagnostic]]:
        """Return diagnostics grouped by category, preserving insertion order."""
        groups: dict[str, list[Diagnostic]] = {}
        with self._lock:
            for d in self._all_diagnostics():
                groups.setdefault(d.category, []).append(d)
        return groups

    def count_for_package(self, package: str, category: str = "") -> int:
        """Count diagnostics for a specific package, optionally filtered by category."""
        with self._lock:
            items = self._diagnostics if package else self._all_diagnostics()
            return sum(
                1
                for d in items
                if d.package == package and (not category or d.category == category)
            )

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------

    def render_summary(self) -> None:
        """Render a grouped diagnostic summary to the console.

        In normal mode, shows counts and actionable hints.
        In verbose mode, also lists individual file paths / messages.

        The legacy "-- Diagnostics --" section header has been removed: each
        category renderer already labels itself, and the header added visual
        weight without information. The closing blank-line separator is
        retained so subsequent install output starts cleanly.
        """
        if not self.has_diagnostics:
            return

        groups = self.by_category()

        for cat in _CATEGORY_ORDER:
            items = groups.get(cat)
            if not items:
                continue

            if cat == CATEGORY_SECURITY:
                self._render_security_group(items)
            elif cat == CATEGORY_POLICY:
                self._render_policy_group(items)
            elif cat == CATEGORY_AUTH:
                self._render_auth_group(items)
            elif cat == CATEGORY_DRIFT:
                self._render_drift_group(items)
            elif cat == CATEGORY_COLLISION:
                self._render_collision_group(items)
            elif cat == CATEGORY_OVERWRITE:
                self._render_overwrite_group(items)
            elif cat == CATEGORY_AGENT_LOSSY_COMPILATION:
                self._render_lossy_agent_compilation_group(items)
            elif cat == CATEGORY_WARNING:
                self._render_warning_group(items)
            elif cat == CATEGORY_ERROR:
                self._render_error_group(items)
            elif cat == CATEGORY_SAME_NAME:
                self._render_same_name_group(items)
            elif cat == CATEGORY_INFO:
                self._render_info_group(items)

    # -- Per-category renderers ------------------------------------

    def _render_security_group(self, items: list[Diagnostic]) -> None:
        critical = [d for d in items if d.severity == "critical"]
        warnings = [d for d in items if d.severity == "warning"]
        info = [d for d in items if d.severity == "info"]

        if critical:
            _rich_echo(
                f"  [!] {len(critical)} critical security finding(s) -- hidden characters detected",
                color="red",
                bold=True,
            )
            _rich_info("    Run 'apm audit' for full details")
            for detail in dict.fromkeys(d.detail for d in critical if d.detail):
                _rich_info(f"    {_shown_detail(detail)}")
            if self.verbose:
                by_pkg = _group_by_package(critical)
                for pkg, diags in by_pkg.items():
                    if pkg:
                        _rich_echo(f"    [{_shown(pkg)}]", color="dim")
                    for d in diags:
                        _rich_echo(f"      +- {_shown_detail(d.message)}", color="red")

        if warnings:
            _rich_warning(f"  [!] {len(warnings)} file(s) contain hidden characters")
            if not self.verbose:
                _rich_info("    Run with --verbose to see details")
            else:
                by_pkg = _group_by_package(warnings)
                for pkg, diags in by_pkg.items():
                    if pkg:
                        _rich_echo(f"    [{_shown(pkg)}]", color="dim")
                    for d in diags:
                        _rich_echo(f"      +- {_shown_detail(d.message)}", color="dim")

        if info and self.verbose:
            _rich_info(f"  [i] {len(info)} file(s) contain unusual characters")

    def _render_policy_group(self, items: list[Diagnostic]) -> None:
        """Render policy violation diagnostics group.

        Blocked items are rendered in red; warnings in yellow.
        All items show the actionable reason text.
        """
        blocked = [d for d in items if d.severity == "block"]
        warnings = [d for d in items if d.severity != "block"]

        if blocked:
            noun = "dependency" if len(blocked) == 1 else "dependencies"
            _rich_echo(
                f"  [x] {len(blocked)} {noun} blocked by org policy",
                color="red",
                bold=True,
            )
            for d in blocked:
                pkg_prefix = f"{_shown(d.package)} -- " if d.package else ""
                _rich_echo(f"    +- {pkg_prefix}{_shown_detail(d.message)}", color="red")
                if d.detail:
                    _rich_echo(f"         {_shown_detail(d.detail)}", color="dim")

        if warnings:
            noun = "policy warning" if len(warnings) == 1 else "policy warnings"
            _rich_warning(f"  [!] {len(warnings)} {noun}")
            for d in warnings:
                pkg_prefix = f"[{_shown(d.package)}] " if d.package else ""
                _rich_echo(f"    +- {pkg_prefix}{_shown_detail(d.message)}", color="yellow")
                if d.detail and self.verbose:
                    _rich_echo(f"         {_shown_detail(d.detail)}", color="dim")

    def _render_auth_group(self, items: list[Diagnostic]) -> None:
        """Render auth diagnostics group."""
        count = len(items)
        noun = "issue" if count == 1 else "issues"
        _rich_warning(f"  [!] {count} authentication {noun}")
        for d in items:
            pkg_prefix = f"[{_shown(d.package)}] " if d.package else ""
            _rich_echo(f"    +- {pkg_prefix}{_shown_detail(d.message)}", color="yellow")
            if d.detail and self.verbose:
                _rich_echo(f"         {_shown_detail(d.detail)}", color="dim")
        if not self.verbose:
            _rich_info("    Run with --verbose for auth resolution details")

    def _render_collision_group(self, items: list[Diagnostic]) -> None:
        count = len(items)
        noun = "file" if count == 1 else "files"
        _rich_warning(f"  [!] {count} {noun} skipped -- local files exist, not managed by APM")
        _rich_info(f"    {LOCAL_FILES_COLLIDE.sentence()}")
        # Per-dep attribution is now emitted inline by the integrate phase
        # (see services.integrate_package_primitives -- the
        # "(files unchanged)" annotation under each [+] header). The
        # collision footer stays as a global count summary; do NOT enumerate
        # individual file paths even under --verbose.

    def _render_overwrite_group(self, items: list[Diagnostic]) -> None:
        count = len(items)
        noun = "skill" if count == 1 else "skills"
        _rich_warning(f"  [!] {count} {noun} replaced by a different package")
        if not self.verbose:
            _rich_info("    Run with --verbose to see details")
        else:
            by_pkg = _group_by_package(items)
            for pkg, diags in by_pkg.items():
                if pkg:
                    _rich_echo(f"    [{_shown(pkg)}]", color="dim")
                for d in diags:
                    _rich_echo(f"      +- {_shown_detail(d.message)}", color="dim")
                    if d.detail:
                        _rich_echo(f"         {_shown_detail(d.detail)}", color="dim")

    def _render_warning_group(self, items: list[Diagnostic]) -> None:
        for d in items:
            pkg_prefix = f"[{_shown(d.package)}] " if d.package else ""
            _rich_warning(f"  [!] {pkg_prefix}{_shown_detail(d.message)}")
            if d.detail and self.verbose:
                _rich_echo(f"    +- {_shown_detail(d.detail)}", color="dim")

    def _render_same_name_group(self, items: list[Diagnostic]) -> None:
        # One warning per path or skill name, naming the packages (1.0.0 install.md).
        for d in items:
            _rich_warning(f"  [!] {_shown_detail(d.message)}")
            if d.detail and self.verbose:
                self._render_detail_lines(d.detail)
        if not self.verbose and any(d.detail for d in items):
            _rich_info("    Run with --verbose to see each skipped copy")

    @staticmethod
    def _render_detail_lines(detail: str) -> None:
        # Escape first: splitlines() also breaks on \r, \x0b, \x0c, \x1c and \x85.
        for line in _shown_detail(detail).split("\n"):
            _rich_echo(f"    +- {line}", color="dim")

    def _render_lossy_agent_compilation_group(self, items: list[Diagnostic]) -> None:
        """Render per-agent losses and deduplicate their shared remediation."""
        count = len(items)
        noun = "warning" if count == 1 else "warnings"
        _rich_warning(f"  [!] {count} lossy agent compilation {noun}")
        for diagnostic in items:
            package = f"[{_shown(diagnostic.package)}] " if diagnostic.package else ""
            _rich_echo(f"    +- {package}{_shown_detail(diagnostic.message)}", color="yellow")
        fixes = tuple(dict.fromkeys(item.detail for item in items if item.detail))
        for fix in fixes:
            _rich_info(f"    {_shown_detail(fix)}")

    def _render_error_group(self, items: list[Diagnostic]) -> None:
        # One package can record several errors; count each attributed
        # package once and each unattributed error on its own.
        count = len({d.package for d in items if d.package}) + sum(
            1 for d in items if not d.package
        )
        noun = "package" if count == 1 else "packages"
        _rich_echo(f"  [x] {count} {noun} failed:", color="red")
        for d in items:
            pkg_prefix = f"{_shown(d.package)} -- " if d.package else ""
            _rich_echo(f"    +- {pkg_prefix}{_shown_detail(d.message)}", color="red")
            if d.detail and self.verbose:
                _rich_echo(f"         {_shown_detail(d.detail)}", color="dim")

    def _render_info_group(self, items: list[Diagnostic]) -> None:
        for d in items:
            _rich_info(f"  [i] {_shown_detail(d.message)}")
            if d.detail and self.verbose:
                _rich_echo(f"    +- {_shown_detail(d.detail)}", color="dim")

    def _render_drift_group(self, items: list[Diagnostic]) -> None:
        """Render drift findings: modified / unintegrated / orphaned files.

        Stable section header so machine consumers can grep for it.
        Counts shown by kind, then per-file lines with severity-coded markers.
        """
        modified = [d for d in items if d.severity == "modified"]
        unintegrated = [d for d in items if d.severity == "unintegrated"]
        orphaned = [d for d in items if d.severity == "orphaned"]

        total = len(items)
        _rich_warning(f"  [!] Drift detected: {total} file(s) diverge from lockfile")

        for label, group, marker in (
            ("modified", modified, "M"),
            ("unintegrated", unintegrated, "U"),
            ("orphaned", orphaned, "O"),
        ):
            if not group:
                continue
            _rich_echo(f"    {len(group)} {label}:", color="yellow")
            for d in group:
                pkg_prefix = f"[{_shown(d.package)}] " if d.package else ""
                _rich_echo(
                    f"      {marker}  {pkg_prefix}{_shown_detail(d.message)}", color="yellow"
                )
                if d.detail and self.verbose:
                    # Escape first: splitlines() also breaks on \r, \x0b, \x0c, \x1c and \x85.
                    for line in _shown_detail(d.detail).split("\n"):
                        _rich_echo(f"         {line}", color="dim")


_shown = terminal_safe_text


def _shown_detail(value: str) -> str:
    return terminal_safe_text(value, multiline=True)


def _group_by_package(items: list[Diagnostic]) -> dict[str, list[Diagnostic]]:
    """Group diagnostics by package, preserving insertion order.

    Items with an empty package key are collected under ``""``.
    """
    groups: dict[str, list[Diagnostic]] = {}
    for d in items:
        groups.setdefault(d.package, []).append(d)
    return groups
