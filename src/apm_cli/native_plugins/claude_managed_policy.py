"""Claude Code's managed marketplace allowlist, read only (#6411).

An organization can restrict the plugin marketplaces Claude Code accepts with
``strictKnownMarketplaces`` (alias ``allowedMarketplaces``) in its managed
settings. APM declares Claude plugins through a local ``directory``
marketplace, so an allowlist that does not admit that directory means Claude
Code never loads the plugins APM installed. This module is the one reader of
that policy. It only reads: it never writes a managed file, and an unreadable
or invalid file is reported, never raised.

What Claude Code reads (https://code.claude.com/docs/en/managed-settings,
"Where each mechanism stores the policy" and "Split a file-based policy
across teams"): ``managed-settings.json`` and then every non-hidden
``managed-settings.d/*.json`` in alphabetical order, with lists combined, in
the system directory:

* macOS: ``/Library/Application Support/ClaudeCode``
* Linux and WSL: ``/etc/claude-code``
* Windows: ``C:\\Program Files\\ClaudeCode`` (Claude Code does not read the
  legacy ``C:\\ProgramData\\ClaudeCode``)

MDM profiles, the Windows registry and server-managed settings are not files
APM can read, so they stay unobserved (``lens.readers.records`` lists them).
Matching follows the settings reference for ``strictKnownMarketplaces``: a
``directory`` entry admits its exact path, and a ``pathPattern`` entry admits
every path its regex matches.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from apm_cli.utils.diagnostics import printable_ascii_text

DOC_URL = "https://code.claude.com/docs/en/managed-settings"
MANAGED_DIR_ENV = "APM_CLAUDE_MANAGED_SETTINGS_DIR"
"""Override the managed settings directory (tests and non-standard installs)."""
STRICT_KEY = "strictKnownMarketplaces"
STRICT_ALIAS = "allowedMarketplaces"
MANAGED_FILE = "managed-settings.json"
DROP_IN_DIR = "managed-settings.d"

# (os, directory template) per platform: the one list of Claude managed roots.
MANAGED_ROOTS: tuple[tuple[str, str], ...] = (
    ("macos", "/Library/Application Support/ClaudeCode"),
    ("linux", "/etc/claude-code"),
    ("windows", "%ProgramFiles%/ClaudeCode"),
)
_MAX_BYTES = 1 << 20


def managed_settings_dir() -> Path:
    """The system directory Claude Code reads managed settings from on this OS."""
    override = os.environ.get(MANAGED_DIR_ENV)
    if override:
        return Path(override)
    roots = dict(MANAGED_ROOTS)
    if sys.platform == "darwin":
        return Path(roots["macos"])
    if sys.platform == "win32":
        program_files = os.environ.get("PROGRAMFILES") or "C:\\Program Files"
        return Path(roots["windows"].replace("%ProgramFiles%", program_files))
    return Path(roots["linux"])


@dataclass(frozen=True)
class MarketplacePolicy:
    """The marketplace allowlist the managed files set, as far as APM can read it."""

    files: tuple[Path, ...]
    """Managed files that exist, in Claude Code's merge order."""
    allowlist: tuple[Any, ...] | None
    """Combined allowlist entries; ``None`` when no file sets the key."""
    problems: tuple[str, ...]
    """One line per file APM could not read or parse."""


def _read_document(path: Path) -> tuple[dict | None, str | None]:
    try:
        with open(path, "rb") as handle:
            raw = handle.read(_MAX_BYTES + 1)
    except OSError as exc:
        return None, f"{path} cannot be read ({exc.strerror or type(exc).__name__})"
    if len(raw) > _MAX_BYTES:
        return None, f"{path} is larger than {_MAX_BYTES} bytes"
    try:
        document = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return None, f"{path} is not valid JSON"
    if not isinstance(document, dict):
        return None, f"{path} is not a JSON object"
    return document, None


def _strict_value(document: dict) -> Any:
    """The file's allowlist: the canonical key wins over the alias in one file."""
    if document.get(STRICT_KEY) is not None:
        return document[STRICT_KEY]
    return document.get(STRICT_ALIAS)


def _managed_files(directory: Path) -> list[Path]:
    files = []
    main = directory / MANAGED_FILE
    if main.exists():
        files.append(main)
    drop_ins = directory / DROP_IN_DIR
    if drop_ins.is_dir():
        try:
            names = sorted(os.listdir(drop_ins))
        except OSError:
            names = []
            files.append(drop_ins)
        files += [
            drop_ins / name for name in names if name.endswith(".json") and not name.startswith(".")
        ]
    return files


def read_marketplace_policy(directory: Path | None = None) -> MarketplacePolicy | None:
    """Read the managed marketplace allowlist; ``None`` when no managed file exists."""
    directory = managed_settings_dir() if directory is None else directory
    files = _managed_files(directory)
    if not files:
        return None
    allowlist: list[Any] | None = None
    problems: list[str] = []
    for path in files:
        if path.is_dir():
            problems.append(f"{path} cannot be listed")
            continue
        document, problem = _read_document(path)
        if problem is not None:
            problems.append(problem)
            continue
        value = _strict_value(document)
        if value is None:
            continue
        if not isinstance(value, list):
            problems.append(f"{path} sets {STRICT_KEY} to a value that is not a list")
            continue
        allowlist = [] if allowlist is None else allowlist
        allowlist += [entry for entry in value if entry not in allowlist]
    return MarketplacePolicy(
        tuple(files), None if allowlist is None else tuple(allowlist), tuple(problems)
    )


def _candidates(directory: Path, written: Iterable[str]) -> set[str]:
    paths = {str(directory), directory.as_posix(), *written}
    try:
        real = directory.resolve()
    except OSError:
        return paths
    return paths | {str(real), real.as_posix()}


def admits_directory(
    allowlist: Iterable[Any], directory: Path, written: Iterable[str] = ()
) -> bool:
    """Whether an allowlist entry admits the ``directory`` marketplace at *directory*.

    *written* adds the path exactly as APM wrote it in a settings file (the
    relative ``./.agents/plugins`` at project scope).
    """
    candidates = _candidates(directory, written)
    for entry in allowlist:
        if not isinstance(entry, dict):
            continue
        kind = entry.get("source")
        if kind == "directory" and isinstance(entry.get("path"), str):
            listed = entry["path"]
            if listed in candidates or Path(listed).as_posix() in candidates:
                return True
        elif kind == "pathPattern" and isinstance(entry.get("pathPattern"), str):
            try:
                pattern = re.compile(entry["pathPattern"])
            except re.error:
                continue
            if any(pattern.search(path) for path in candidates):
                return True
    return False


def _names(plugins: Iterable[str]) -> str:
    return ", ".join(sorted(printable_ascii_text(name) for name in plugins))


def marketplace_policy_warnings(
    marketplace_dir: Path,
    plugins: Iterable[str],
    *,
    written: Iterable[str] = (),
    directory: Path | None = None,
) -> list[str]:
    """Warnings when Claude Code's managed policy blocks APM's marketplace, else ``[]``.

    No managed file, no allowlist key, or an allowlist that admits
    *marketplace_dir* yields nothing, so output without the policy is unchanged.
    """
    plugins = sorted(set(plugins))
    if not plugins:
        return []
    policy = read_marketplace_policy(directory)
    if policy is None:
        return []
    names = _names(plugins)
    shown = printable_ascii_text(marketplace_dir.as_posix())
    lines = [
        f"Cannot tell whether Claude Code loads {names}: managed settings "
        f"{printable_ascii_text(problem)}"
        for problem in policy.problems
    ]
    if policy.allowlist is not None and not admits_directory(
        policy.allowlist, marketplace_dir, written
    ):
        sources = ", ".join(printable_ascii_text(str(path)) for path in policy.files)
        lines.append(
            f"Claude Code will not load {names}: its managed settings ({sources}) allow "
            f"only listed plugin marketplaces ({STRICT_KEY}), and APM's local marketplace "
            f"{shown} is not listed. To load them, your organization must add "
            f'{{"source": "directory", "path": "{shown}"}} or a matching pathPattern '
            f"entry to {STRICT_KEY}. See {DOC_URL}"
        )
    return lines
