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
every path its regex matches, both against the marketplace path resolved to
an absolute path (Claude Code 2.1.323 blocks an entry with the relative
``./.agents/plugins`` APM writes at project scope; the #5750 lane observed it).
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

from apm_cli.native_plugins import CLAUDE_MANAGED_ROOTS as MANAGED_ROOTS

DOC_URL = "https://code.claude.com/docs/en/managed-settings"
STRICT_KEY = "strictKnownMarketplaces"
STRICT_ALIAS = "allowedMarketplaces"
MANAGED_FILE = "managed-settings.json"
DROP_IN_DIR = "managed-settings.d"

_MAX_BYTES = 1 << 20


def managed_settings_dir() -> Path:
    """The system directory Claude Code reads managed settings from on this OS."""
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
    from apm_cli.utils.path_security import open_regular_file

    try:
        # Non-blocking and regular files only: a FIFO or device never hangs the command.
        with open_regular_file(path, follow_links=True) as handle:
            raw = handle.read(_MAX_BYTES + 1)
    except OSError as exc:
        return None, f"{path} cannot be read ({exc.strerror or type(exc).__name__})"
    if len(raw) > _MAX_BYTES:
        return None, f"{path} is larger than {_MAX_BYTES} bytes"
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None, f"{path} is not valid JSON"
    if not isinstance(document, dict):
        return None, f"{path} is not a JSON object"
    return document, None


_ABSENT = object()


def _strict_value(document: dict) -> tuple[str, Any]:
    """``(key, value)`` of the file's allowlist; ``_ABSENT`` when neither key is set.

    The canonical key wins over the alias whenever it is present, even as
    ``null``; an explicit ``null`` is a value, not an absent key.
    """
    for key in (STRICT_KEY, STRICT_ALIAS):
        if key in document:
            return key, document[key]
    return STRICT_KEY, _ABSENT


def _present(path: Path) -> bool | None:
    """Whether *path* exists; ``None`` when APM cannot tell (no search permission)."""
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return None
    return True


def _managed_files(directory: Path) -> tuple[list[Path], list[str]]:
    """Managed files in Claude Code's merge order, and what could not be checked."""
    files: list[Path] = []
    problems: list[str] = []
    main = directory / MANAGED_FILE
    present = _present(main)
    if present is None:
        problems.append(f"{main} cannot be checked")
    elif present:
        files.append(main)
    drop_ins = directory / DROP_IN_DIR
    try:
        names = sorted(os.listdir(drop_ins))
    except (FileNotFoundError, NotADirectoryError):
        names = []
    except OSError:
        names = []
        problems.append(f"{drop_ins} cannot be listed")
    files += [
        drop_ins / name for name in names if name.endswith(".json") and not name.startswith(".")
    ]
    return files, problems


def read_marketplace_policy(directory: Path | None = None) -> MarketplacePolicy | None:
    """Read the managed marketplace allowlist; ``None`` when no managed file exists."""
    directory = managed_settings_dir() if directory is None else directory
    files, problems = _managed_files(directory)
    if not files and not problems:
        return None
    allowlist: list[Any] | None = None
    for path in files:
        document, problem = _read_document(path)
        if problem is not None:
            problems.append(problem)
            continue
        key, value = _strict_value(document)
        if value is _ABSENT:
            continue
        if not isinstance(value, list):
            problems.append(f"{path} sets {key} to a value that is not a list")
            continue
        allowlist = [] if allowlist is None else allowlist
        allowlist += [entry for entry in value if entry not in allowlist]
    return MarketplacePolicy(
        tuple(files), None if allowlist is None else tuple(allowlist), tuple(problems)
    )


def admits_directory(allowlist: Iterable[Any], candidates: Iterable[str]) -> bool:
    """Whether an allowlist entry admits a ``directory`` marketplace at any of *candidates*.

    *candidates* are absolute source paths, resolved against the project root as
    Claude Code resolves them (a relative entry never matches). A ``directory``
    entry matches only the exact string (case-sensitive, no normalization); a
    ``pathPattern`` entry matches when its regex is found in the path. No other
    entry kind (``github``, ``git``, ``url``, ``hostPattern``, ...) can match a
    directory source.
    """
    paths = [path for path in candidates if path]
    for entry in allowlist:
        if not isinstance(entry, dict):
            continue
        kind = entry.get("source")
        if kind == "directory" and entry.get("path") in paths:
            return True
        if kind == "pathPattern" and isinstance(entry.get("pathPattern"), str):
            try:
                pattern = re.compile(entry["pathPattern"])
            except re.error:
                continue
            if any(pattern.search(path) for path in paths):
                return True
    return False


def _ascii(value: str) -> str:
    from apm_cli.utils.diagnostics import printable_ascii_text

    return printable_ascii_text(value)


def _names(plugins: Iterable[str]) -> str:
    return ", ".join(sorted(_ascii(name) for name in plugins))


def marketplace_policy_warnings(
    marketplace_dir: Path,
    plugins: Iterable[str],
    *,
    user_scope: bool,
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
    lines = [
        f"Cannot tell whether Claude Code loads {names}: managed settings {_ascii(problem)}"
        for problem in policy.problems
    ]
    # Claude Code compares the source path resolved against the project root: the
    # absolute marketplace directory at both scopes (observed on 2.1.323, #5750).
    # APM registers a project marketplace by its real path (claude_marketplaces)
    # and writes the user one as is, so either spelling of it is the source.
    from apm_cli.native_plugins.scopes import PROJECT_MARKETPLACE_PATH

    real = Path(os.path.realpath(marketplace_dir))
    written = [str(marketplace_dir), str(real)]
    if not user_scope:
        marketplace_dir = real
    if policy.allowlist is not None and not admits_directory(policy.allowlist, written):
        sources = ", ".join(_ascii(str(path)) for path in policy.files)
        shown = _ascii(str(marketplace_dir))
        # json.dumps escapes every non-ASCII character, so the entry stays ASCII and
        # copies into a managed file as is.
        entry = json.dumps({"source": "directory", "path": str(marketplace_dir)})
        head = (
            f"Claude Code will not load {names}: its managed settings ({sources}) allow only "
            f"the plugin marketplaces listed in {STRICT_KEY}, and APM's local marketplace "
            f"{shown} is not one of them."
        )
        if user_scope:
            advice = f" To load them, your organization must add {entry} to {STRICT_KEY}."
        else:
            advice = (
                f" APM suggests no allowlist entry: no pattern can tell APM's committed "
                f"{PROJECT_MARKETPLACE_PATH} from the same folder in any other cloned "
                f"repository, so allowing it would load every such repository's plugins. "
                f"An administrator who trusts this checkout can allow its absolute path "
                f"at their own risk ({entry}), never the "
                f"relative {PROJECT_MARKETPLACE_PATH}, which Claude Code does not match."
            )
        lines.append(f"{head}{advice} See {DOC_URL}")
    return lines
