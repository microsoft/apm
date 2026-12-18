"""Law A: a command never removes or rewrites what its writer does not own (1.0 tag hold).

Ownership is OBSERVED state, read before every command from the lockfile, this
project's deployment receipt (APM_HOME), the personal receipt under
``.git/apm`` and git itself; never from the product's own decision code:

- ``team``: a path the lock claims holding the bytes it recorded (or no
  recorded hash), a path the deployment receipt says APM wrote and nobody
  edited since, a local bundle's native plugin copy its receipt (APM_HOME)
  records still holding the recorded fingerprint, and the catalog beside them
  holding exactly what APM writes for those plugins (#7131), or a file carrying
  APM's generated-file header;
- ``personal``: a path the personal receipt or a personal profile's checkout
  record (``.git/apm/personal-skills.json``) claims, untracked, holding the
  bytes it recorded;
- ``dual``: a git-tracked path the personal receipt also claims (a force-added
  personal output is the team's now, J29/8eXZ): no writer may remove it;
- ``user``: everything else (hand-authored root files, a team file the user
  edited, anything git tracks that no claim covers).

The law, judged after every lifecycle command (``tests/lifecycle/driver.py``):

- A1: a ``user`` or ``dual`` path is never removed or rewritten; ``--force``
  releases only an untracked ``user`` file;
- A2: a git-tracked or lock-claimed path (in any spelling: ``./`` or another
  letter case) never enters a personal receipt or the git-exclude block (J15, QL);
- A3: bytes outside a managed section (``<!-- apm:start -->`` ...
  ``<!-- apm:end -->``) never change;
- A4: apm.yml keeps every comment and its top-level key order (an edit owns
  only the key it was asked to change);
- A5: .gitignore, .gitattributes and ``.git/info/exclude`` keep every user line
  (APM may only add; its own blocks are its to rewrite);
- A6: an MCP or LSP server entry (project or user config) is APM's when an MCP write
  record names its config and native key, or when it is the ONE entry present
  at a lock-claimed server's keys (its name or the name's last segment). Every
  other entry is the user's: no command removes or rewrites it. Two entries at
  one server's keys with no write record are ambiguous, so both are the user's
  (#6655: a separately added entry at the server's other key);
- A7: a personal receipt record with a malformed row is evidence no command can
  read, so no command rewrites it: it may claim every candidate, never none
  (#6934). The row format is the law's own copy of the record's schema;
- A8: a personal file that stays with its bytes keeps its line in APM's exclude
  block while its record still claims it or cannot be read (#6938): a cleared
  block would let the user stage a personal file;
- A9: a deployment record (this machine's deployment receipt or the lock's
  ledger) of a path the lock still claims, whose file stays with its bytes, is
  never retired: the team's ownership evidence outlives a personal step (t5a).

Other shared merged configs (hooks, settings) are not judged by file here.
"""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import subprocess
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from tests.utils.artifact_snapshot import world_bytes

ENV = "APM_LIFECYCLE_LAW_A"
_SKIPPED_TOP = frozenset({".git", "apm_modules", ".apm-local"})
# HOME in user scope: APM's own state and caches are not user content.
_SKIPPED_HOME = _SKIPPED_TOP | {".apm", ".cache", ".npm"}
_OWN_FILES = frozenset({"apm.lock.yaml", "apm.lock", "apm.yml"})
# Contract exemption: APM's own bookkeeping sidecars, by name, in any harness root
# (the hook sidecar a local-bundle install parks or retires; #6999 fallout, H1).
_SIDECARS = frozenset({"apm-hooks.json"})
# Shared configs several writers merge into: judged per entry (step 2), not as files.
_MERGED_CONFIGS = frozenset(
    {
        "mcp.json",
        ".mcp.json",
        "settings.json",
        "settings.local.json",
        "hooks.json",
        "config.toml",
        "opencode.json",
        ".claude.json",
        "mcp_config.json",
        "lsp.json",  # judged per entry by A6 (lspServers), like the MCP configs
        "mcp-config.json",  # Copilot CLI (HOME or COPILOT_HOME): judged per entry by A6
        "lsp-config.json",
    }
)
# Claude Code's LSP config APM merges servers into (lsp_integrator): judged per entry.
_CLAUDE_LSP = ".claude/skills/apm-lsp/.claude-plugin/plugin.json"
_LINE_OWNED = frozenset({".gitignore", ".gitattributes"})
_EXCLUDE = ".git/info/exclude"
# MCP configs a harness reads, relative to the project and to HOME.
_MCP_PROJECT = (
    ".mcp.json",
    ".vscode/mcp.json",
    ".cursor/mcp.json",
    ".codex/config.toml",
    ".agents/mcp_config.json",
    ".github/lsp.json",
    _CLAUDE_LSP,
)
_MCP_HOME = (
    ".claude.json",
    ".copilot/mcp-config.json",
    ".cursor/mcp.json",
    ".codex/config.toml",
    ".gemini/settings.json",
    _CLAUDE_LSP,
    ".copilot/lsp-config.json",
)
_MCP_TABLES = ("mcpServers", "servers", "mcp_servers", "context_servers", "lspServers")
_GENERATED = re.compile(rb"Generated by APM")
# APM's managed blocks: the compiled section and the personal compile's team block
# (CLAUDE.local.md, personal_instructions.MARK_START / MARK_END).
_SECTION = re.compile(
    rb"<!-- apm:start -->.*?<!-- apm:end -->"
    rb"|<!-- >>> APM-managed [^\n]*-->.*?<!-- <<< APM-managed [^\n]*-->",
    re.S,
)
_COMMENT = re.compile(r"(?:^|\s)(#.*)$")
_TOP_KEY = re.compile(r"^([A-Za-z_][\w-]*):", re.M)


class LawAViolation(AssertionError):
    """A command removed or rewrote what its writer does not own."""


def enabled() -> bool:
    return os.environ.get(ENV, "1") != "0"


@dataclass(frozen=True)
class Ownership:
    """One project's owned state at one point in time."""

    files: Mapping[str, bytes]
    tracked: frozenset[str]
    team: Mapping[str, str | None]  # path -> recorded hash (None: claimed, no hash)
    team_dirs: tuple[str, ...]
    applied: Mapping[str, str]  # path -> hash the deployment receipt recorded
    personal: Mapping[str, str]  # path -> sha256 the personal receipt recorded
    manifest: str | None = None
    exclude: bytes | None = None
    mcp: Mapping[tuple[str, str], str] = field(default_factory=dict)  # (config, key) -> entry
    mcp_writes: frozenset[tuple[str, str]] = frozenset()
    mcp_names: frozenset[str] = frozenset()
    mcp_configs: frozenset[str] = frozenset()  # every MCP config read for this observation
    record: bytes | None = None
    ledger: frozenset[str] = frozenset()
    scripts: str = ""  # commands of the user's declared lifecycle scripts
    extra: Mapping[str, object] = field(default_factory=dict)


def _digest(data: bytes) -> str:
    from apm_cli.utils.content_hash import canonical_digest

    return canonical_digest(data)


def _same(data: bytes, recorded: str | None) -> bool:
    """Whether *data* is the bytes a record holds. Writers record either the
    canonical digest (CRLF folded to LF) or the raw sha256 (the profile store's
    file_digest), so on Windows a CRLF copy must match either (#6999, r9 J28)."""
    if recorded is None:
        return True
    import hashlib

    value = recorded.split(":", 1)[-1]
    return value in (_digest(data), hashlib.sha256(data).hexdigest())


def _walk(project: Path, skipped: frozenset[str] = _SKIPPED_TOP) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for dirpath, dirnames, filenames in os.walk(project):
        rel_dir = os.path.relpath(dirpath, project)
        if rel_dir == ".":
            dirnames[:] = [d for d in dirnames if d not in skipped]
        prefix = "" if rel_dir == "." else f"{Path(rel_dir).as_posix()}/"
        for name in dirnames:
            # os.walk lists a symlink to a folder here and never follows it: record
            # the link itself, or deleting it is unseen (review thread, QL in-tag).
            if (Path(dirpath) / name).is_symlink():
                files[prefix + name] = b"symlink:" + os.readlink(Path(dirpath) / name).encode()
        for name in filenames:
            path = Path(dirpath) / name
            rel = name if rel_dir == "." else f"{Path(rel_dir).as_posix()}/{name}"
            if path.is_symlink():
                files[rel] = b"symlink:" + os.readlink(path).encode()
                continue
            try:
                files[rel] = world_bytes(path)
            except OSError:
                continue
    return files


def _tracked(project: Path, env: Mapping[str, str]) -> frozenset[str]:
    clean = {k: v for k, v in env.items() if not k.startswith("GIT_")}
    try:
        out = subprocess.run(
            ["git", "-C", str(project), "ls-files", "-z"],
            capture_output=True,
            env=clean,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    if out.returncode != 0:
        return frozenset()
    return frozenset(p for p in out.stdout.decode("utf-8", "replace").split("\0") if p)


def _lock_claims(project: Path) -> tuple[dict[str, str | None], tuple[str, ...]]:
    from apm_cli.deps.lockfile import LockFile

    try:
        lock = LockFile.read(project / "apm.lock.yaml")
    except Exception:  # an unreadable lock claims nothing it can prove
        return {}, ()
    if lock is None:
        return {}, ()
    claims: dict[str, str | None] = {}
    dirs: list[str] = []
    for dep in lock.dependencies.values():
        hashes = getattr(dep, "deployed_file_hashes", {}) or {}
        for path in getattr(dep, "deployed_files", []) or []:
            if path.endswith("/"):
                dirs.append(path.rstrip("/"))
            else:
                claims[path] = hashes.get(path)
    for path, value in (getattr(lock, "local_deployed_file_hashes", {}) or {}).items():
        claims[path] = value
    for path in getattr(lock, "local_deployed_files", []) or []:
        claims.setdefault(path, None)
    for dep in lock.dependencies.values():
        native = getattr(dep, "native_plugin", None)
        root = getattr(native, "root", None)
        if isinstance(root, str):
            # A native plugin's root and APM's marketplace catalog beside it (#5750).
            dirs += [root, root.rsplit("/", 1)[0] + "/.claude-plugin"]
    try:
        records = lock.deployment_ledger.records.values()
    except Exception:
        records = ()
    for record in records:
        value = getattr(getattr(record, "locator", None), "value", None)
        if isinstance(value, str) and not os.path.isabs(value):
            claims[value.rstrip("/")] = getattr(record, "content_hash", None)
    return claims, tuple(dirs)


_BUNDLE_PLUGINS = ".agents/bundle-plugins"


def _native_bundle_claims(
    root: Path, apm_home: Path | None, scope: str
) -> tuple[tuple[str, ...], dict[str, str]]:
    """``(dirs, files)`` a local bundle's native receipt claims under *root* (#7131).

    The receipt's own location rule: ``APM_HOME/bundle-native/<16 hex>.json`` keyed by
    the scope and *root*'s real path, and naming that root. Each recorded plugin copy
    whose bytes still hold the recorded fingerprint is a team folder; an edited copy is
    the user's. The catalog beside them is claimed only with the exact bytes APM writes
    for the receipt's plugins (the law's own copy of that format), so an edited catalog
    stays the user's too.
    """
    from apm_cli.utils.content_hash import compute_native_plugin_hash

    if apm_home is None:
        return (), {}
    resolved = str(root.resolve())
    digest = hashlib.sha256(f"{scope}:{resolved}".encode()).hexdigest()[:16]
    try:
        data = json.loads(world_bytes(apm_home / "bundle-native" / f"{digest}.json"))
    except (OSError, ValueError):
        return (), {}
    plugins = data.get("plugins") if isinstance(data, dict) else None
    if data.get("root") != resolved or not isinstance(plugins, dict):
        return (), {}
    names = sorted(
        {
            record["name"]
            for record in plugins.values()
            if isinstance(record, dict) and isinstance(record.get("name"), str)
        }
    )
    dirs = []
    for record in plugins.values():
        name = record.get("name") if isinstance(record, dict) else None
        if not isinstance(name, str) or name in ("", ".", "..") or "/" in name:
            continue
        try:
            if compute_native_plugin_hash(root / _BUNDLE_PLUGINS / name) != record.get(
                "fingerprint"
            ):
                continue
        except (OSError, ValueError, RuntimeError):
            continue
        dirs.append(f"{_BUNDLE_PLUGINS}/{name}")
    catalog = {
        "name": data.get("marketplace"),
        "owner": {"name": "APM"},
        "plugins": [{"name": name, "source": f"./{name}"} for name in names],
    }
    text = (json.dumps(catalog, indent=2) + "\n").encode("utf-8")
    files = {f"{_BUNDLE_PLUGINS}/.claude-plugin/marketplace.json": hashlib.sha256(text).hexdigest()}
    return tuple(dirs), (files if names else {})


def _ledger(project: Path) -> frozenset[str]:
    """The project-relative paths the lock's deployment ledger holds a record for."""
    from apm_cli.deps.lockfile import LockFile

    try:
        lock = LockFile.read(project / "apm.lock.yaml")
        records = lock.deployment_ledger.records.values() if lock is not None else ()
    except Exception:  # an unreadable lock proves no record
        return frozenset()
    found = set()
    for record in records:
        value = getattr(getattr(record, "locator", None), "value", None)
        if isinstance(value, str) and not os.path.isabs(value):
            found.add(value.rstrip("/"))
    return frozenset(found)


def _applied(project: Path, apm_home: Path | None) -> dict[str, str]:
    if apm_home is None:
        return {}
    roots = {project.resolve().as_posix(), apm_home.resolve().as_posix()}
    found: dict[str, str] = {}
    for receipt in sorted((apm_home / "deployment-receipts").glob("*.json")):
        try:
            data = json.loads(world_bytes(receipt).decode("utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("root") not in roots:
            continue
        for row in data.get("records") or ():
            value, recorded = row.get("value"), row.get("content_hash")
            if isinstance(value, str) and isinstance(recorded, str) and not os.path.isabs(value):
                found[value] = recorded
    return found


def _number(part: object) -> bool:
    return isinstance(part, int) and not isinstance(part, bool)


def _row_ok(row: object) -> bool:
    if not isinstance(row, dict):
        return False
    root = row.get("root", [0])
    shared = row.get("shared", [])
    stamp = row.get("stamp", [])
    return (
        isinstance(root, list)
        and bool(root)
        and all(_number(p) or (isinstance(p, list) and all(map(_number, p))) for p in root)
        and isinstance(row.get("harness"), str)
        and isinstance(row.get("sha256"), str)
        and isinstance(row.get("owner", ""), str)
        and isinstance(row.get("project", "."), str)
        and isinstance(shared, list)
        and all(isinstance(name, str) for name in shared)
        and isinstance(stamp, list)
        and all(map(_number, stamp))
        and _number(row.get("verified_at", 0))
    )


def malformed(record: bytes | None) -> bool:
    """Whether a personal receipt record holds a row no reader can decode (A7)."""
    if record is None:
        return False
    try:
        data = json.loads(record)
    except ValueError:
        return True
    receipt = data.get("receipt") if isinstance(data, dict) else None
    if not isinstance(receipt, dict):
        return not isinstance(data, dict)
    files = receipt.get("files")
    if isinstance(files, dict) and not all(map(_row_ok, files.values())):
        return True
    if files and not isinstance(receipt.get("roots"), dict):
        return True
    orphans = receipt.get("orphans")
    usable = [
        o
        for o in (orphans if isinstance(orphans, list) else ())
        if isinstance(o, dict) and isinstance(o.get("path"), str)
    ]
    return not all(map(_row_ok, usable))


def unreadable(record: bytes | None) -> bool:
    """Whether a personal receipt record exists but cannot be decoded at all (A8)."""
    if record is None:
        return False
    try:
        return not isinstance(json.loads(record), dict) or malformed(record)
    except ValueError:
        return True


def _profiles(project: Path, files: Mapping[str, bytes]) -> dict[str, str]:
    """Copies a personal profile applied here (``apm profile``): path -> digest.

    While a profile is ``applying`` its ``previous`` digests count too, so the
    digest returned is the one the file's current bytes match, if any.
    """
    try:
        state = _git_dirs(project)[0] / "apm" / "personal-skills.json"
        data = json.loads(world_bytes(state))
    except (OSError, ValueError):
        return {}
    found: dict[str, str] = {}
    for applied in (data.get("profiles") or {}).values() if isinstance(data, dict) else ():
        if not isinstance(applied, dict):
            continue
        rows = applied.get("files") if isinstance(applied.get("files"), dict) else {}
        previous = applied.get("previous") if isinstance(applied.get("previous"), dict) else {}
        for path in {*rows, *previous}:
            digests = [rows.get(path), *(previous.get(path) or ())]
            digests = [d for d in digests if isinstance(d, str)]
            data_now = files.get(path)
            match = next((d for d in digests if data_now and _same(data_now, d)), None)
            if match or digests:
                found[path] = match or digests[0]
    return found


def _enclosing(project: Path) -> tuple[Path, str]:
    """(the checkout root holding *project*, *project*'s ``a/b/`` prefix under it)."""
    for root in (project, *project.parents):
        if (root / ".git").exists():
            rel = project.relative_to(root).as_posix()
            return root, "" if rel == "." else rel + "/"
    return project, ""


def _personal(project: Path) -> dict[str, str]:
    # The receipt is the checkout's, keyed from its root: a subproject reads its own rows.
    root, prefix = _enclosing(project)
    state = _git_dirs(root)[0] / "apm" / "harness-overlay.json"
    try:
        data = json.loads(world_bytes(state).decode("utf-8"))
    except (OSError, ValueError):
        return {}
    files = (data.get("receipt") or {}).get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict):
        return {}
    return {
        p[len(prefix) :]: str(r.get("sha256"))
        for p, r in files.items()
        if isinstance(r, dict) and p.startswith(prefix)
    }


def _git_dirs(project: Path) -> tuple[Path, Path]:
    """(this checkout's git dir, the common dir): a linked worktree's ``.git`` is a
    file naming its git dir, whose ``commondir`` names the shared one."""
    dot = project / ".git"
    if not dot.is_file():
        return dot, dot
    try:
        pointer = world_bytes(dot).decode("utf-8").split(":", 1)[1].strip()
    except (OSError, IndexError):
        return dot, dot
    git_dir = (project / pointer).resolve()
    try:
        common = (git_dir / world_bytes(git_dir / "commondir").decode("utf-8").strip()).resolve()
    except OSError:
        common = git_dir
    return git_dir, common


def _scripts(manifests: list[bytes | None]) -> str:
    """The commands every declared ``lifecycle`` script runs (project and APM_HOME)."""
    import yaml

    found = []
    for raw in manifests:
        try:
            data = yaml.safe_load(raw) if raw else None
        except yaml.YAMLError:
            continue
        hooks = data.get("lifecycle") if isinstance(data, dict) else None
        for steps in hooks.values() if isinstance(hooks, dict) else ():
            for step in steps if isinstance(steps, list) else ():
                if isinstance(step, dict) and isinstance(step.get("command"), str):
                    found.append(step["command"])
    return "\n".join(found)


def _read(path: Path) -> bytes | None:
    try:
        return world_bytes(path)
    except OSError:
        return None


def _real(path: Path) -> str:
    return os.path.realpath(path)


def _mcp_writes(project: Path, apm_home: Path | None) -> tuple[set[tuple[str, str]], set[str]]:
    """Every (config, native key) an MCP write record names, and the configs named."""
    writes: set[tuple[str, str]] = set()
    if apm_home is None:
        return writes, set()
    for evidence in sorted((apm_home / "deployment-receipts" / "mcp").glob("*.json")):
        try:
            data = json.loads(world_bytes(evidence).decode("utf-8"))
        except (OSError, ValueError):
            continue
        for table in ("writes", "adopted"):
            rows = data.get(table) if isinstance(data, dict) else None
            for row in rows if isinstance(rows, list) else ():
                config, key = (
                    (row.get("config"), row.get("key")) if isinstance(row, dict) else (None, None)
                )
                if isinstance(config, str) and isinstance(key, str):
                    writes.add((_real(project / config), key))
    return writes, {config for config, _ in writes}


def _mcp_names(project: Path) -> frozenset[str]:
    """Every MCP server name the lock claims (declared, configured or pending retirement)."""
    from apm_cli.deps.lockfile import LockFile

    try:
        lock = LockFile.read(project / "apm.lock.yaml")
    except Exception:  # an unreadable lock claims nothing it can prove
        return frozenset()
    if lock is None:
        return frozenset()
    names = set(lock.mcp_servers or ()) | set(lock.mcp_configs or {})
    names |= set(getattr(lock, "lsp_servers", None) or ()) | set(
        getattr(lock, "lsp_configs", None) or {}
    )
    for pending in (getattr(lock, "_pending_mcp_retirements", None) or {}).values():
        names |= set(pending)
    return frozenset(n for n in names if isinstance(n, str))


def _mcp_owned(state: Ownership, config: str) -> set[str]:
    """The native keys of *config* APM owns in *state* (see A6)."""
    keys = {key for found, key in state.mcp if found == config}
    owned = {key for key in keys if (config, key) in state.mcp_writes}
    for name in state.mcp_names:
        present = {key for key in (name, name.rsplit("/", 1)[-1]) if key in keys}
        if len(present) == 1 and not present & owned:
            owned |= present
    return owned


def _mcp_entries(path: Path) -> dict[str, str]:
    try:
        raw = world_bytes(path)
        data = tomllib.loads(raw.decode()) if path.suffix == ".toml" else json.loads(raw)
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    for table in _MCP_TABLES:
        entries = data.get(table)
        if isinstance(entries, dict):
            return {k: json.dumps(v, sort_keys=True) for k, v in entries.items()}
    return {}


def _mcp(project: Path, home: Path | None, apm_home: Path | None, since=()):
    writes, named = _mcp_writes(project, apm_home)
    configs = {_real(project / rel) for rel in _MCP_PROJECT} | named | set(since)
    if home is not None:
        configs |= {_real(home / rel) for rel in _MCP_HOME}
    entries = {
        (config, key): value
        for config in sorted(configs)
        for key, value in _mcp_entries(Path(config)).items()
    }
    return entries, frozenset(writes), frozenset(configs)


def observe(world, since: Ownership | None = None, scope: str = "project") -> Ownership | None:
    """*world*'s owned state; *since* (the observation before the command) keeps every
    MCP config it read in view, so a config whose write record retired is still read.

    In user scope (``-g``) the owned tree is HOME, judged against the user-scope lock
    and manifest in APM_HOME (QL in-tag: user-scope ownership was unobserved)."""
    project = getattr(world, "project", None)
    if project is None or not Path(project).is_dir():
        return None
    env = getattr(world, "env", {}) or {}
    apm_home = getattr(world, "apm_home", None) or env.get("APM_HOME")
    home = getattr(world, "home", None) or env.get("HOME")
    root, lock_dir, skipped = Path(project), Path(project), _SKIPPED_TOP
    if scope == "user" and home and apm_home:
        root, lock_dir, skipped = Path(home), Path(apm_home), _SKIPPED_HOME
    files = _walk(root, skipped)
    team, dirs = _lock_claims(lock_dir)
    apm_home_path = Path(apm_home) if apm_home else None
    native_dirs, native_files = _native_bundle_claims(
        root, apm_home_path, "user" if root != Path(project) else "project"
    )
    dirs += native_dirs
    team = {**native_files, **team}
    manifest = _read(lock_dir / "apm.yml")
    git_dir, common = _git_dirs(root)
    mcp, mcp_writes, mcp_configs = _mcp(
        root,
        Path(home) if home else None,
        Path(apm_home) if apm_home else None,
        since.mcp_configs if since is not None else (),
    )
    return Ownership(
        files=files,
        tracked=_tracked(root, {**os.environ, **env}),
        team=team,
        team_dirs=dirs,
        applied=_applied(root, Path(apm_home) if apm_home else None),
        personal={**_profiles(root, files), **_personal(root)},
        manifest=manifest.decode("utf-8", "replace") if manifest is not None else None,
        exclude=_read(common / "info" / "exclude"),
        mcp=mcp,
        mcp_writes=mcp_writes,
        mcp_names=_mcp_names(lock_dir),
        mcp_configs=mcp_configs,
        record=_read(git_dir / "apm" / "harness-overlay.json"),
        scripts=_scripts([manifest, _read(Path(apm_home) / "apm.yml") if apm_home else None]),
        ledger=_ledger(lock_dir),
    )


def _team_owned(state: Ownership, path: str, data: bytes) -> bool | None:
    """Whether a team claim makes *path* the team's (``None``: no team claim on it)."""
    if path in state.team:
        if _same(data, state.team[path]):
            return True
        # The lock's hash disagrees but this machine's receipt proves APM wrote these
        # bytes: the LOCK row was edited, not the file (#6999 fallout, integrity rows).
        return path in state.applied and _same(data, state.applied[path])
    if any(path == d or path.startswith(d + "/") for d in state.team_dirs):
        return True
    # A claim on a folder (no trailing slash) covers what APM deployed under it.
    if any(path.startswith(c.rstrip("/") + "/") for c in state.team):
        return True
    if path in state.applied:
        return _same(data, state.applied[path])
    return True if _GENERATED.search(data[:400]) else None


def owner(state: Ownership, path: str) -> str:
    """Who owns *path* in *state* (``team``, ``personal``, ``dual`` or ``user``)."""
    data = state.files.get(path, b"")
    if path in state.personal:
        if path in state.tracked:
            # QL t5a: the lock wins. A tracked path a lock ROW claims with its recorded
            # bytes is a TEAM record even when the personal receipt also claims it; no
            # header, receipt or folder claim counts here (QL 13:15).
            return "team" if _lock_row_holds(state, path, data) else "dual"
        return "personal" if _same(data, state.personal[path]) else "user"
    return "team" if _team_owned(state, path, data) else "user"


def _lock_row_holds(state: Ownership, path: str, data: bytes) -> bool:
    """A lock row claims *path* and records exactly *data* (QL 13:15: the lock alone).
    A hashless row (no recorded digest) proves no bytes, so it never wins (PGM 13:2x)."""
    recorded = state.team.get(path)
    return recorded is not None and bool(_same(data, recorded))


def _user_lines(data: bytes) -> list[str]:
    """The user's lines of a line-owned file: outside APM's ``# BEGIN apm`` blocks."""
    lines, inside = [], False
    for line in data.decode("utf-8", "replace").splitlines():
        marker = line.strip().lower()
        if marker.startswith(("# begin apm", "# >>> apm-managed")):
            inside = True
        elif marker.startswith(("# end apm", "# <<< apm-managed")):
            inside = False
        elif not inside and line.strip() and "apm_modules" not in line:
            lines.append(line)
    return lines


def _spelled(path: str) -> str:
    """One spelling of a project-relative path: ``./``, ``\\`` and letter case folded."""
    return posixpath.normpath(path.replace("\\", "/")).lstrip("/").casefold()


def _excluded(data: bytes | None) -> set[str]:
    """The paths APM's exclude blocks name (``/`` anchor and pattern escapes dropped)."""
    found, inside = set(), False
    for line in (data or b"").decode("utf-8", "replace").splitlines():
        marker = line.strip().lower()
        if marker.startswith("# >>> apm-managed"):
            inside = True
        elif marker.startswith("# <<< apm-managed"):
            inside = False
        elif inside and line.strip() and not line.startswith("#"):
            found.add(_spelled(re.sub(r"\\(.)", r"\1", line.strip())))
    return found


def _only_sections(data: bytes) -> bool:
    """Whether *data* holds APM's managed block(s) and nothing else but blank space."""
    return bool(_SECTION.search(data)) and not _SECTION.sub(b"", data).strip()


def _section_finding(path: str, data: bytes, later: bytes | None) -> tuple[bool, str | None]:
    """A3 for a file holding a managed block: (handled, finding). Only APM's block is
    APM's; a file holding nothing else is APM's whole file (#6761, CLAUDE.local.md)."""
    if not _SECTION.search(data):
        return False, None
    if later is None:
        if _only_sections(data):
            return True, None
        return True, f"A3 {path}: removed bytes outside the managed section"
    if _user_text(data) != _user_text(later):
        return True, f"A3 {path}: bytes outside the managed section changed"
    return True, None


# A managed block as its writer emits it, through the end marker's own newline
# (personal_instructions._write: f"{MARK_START}\n{section}{MARK_END}\n").
_BLOCK = re.compile(rb"(?:" + _SECTION.pattern + rb")(?:\r?\n)?", re.S)


def _user_text(data: bytes) -> bytes:
    """The user's bytes: everything but APM's managed blocks, compared EXACTLY (QL).
    A removed block leaves nothing behind; a user blank line is the user's."""
    return _BLOCK.sub(b"", data)


def _outside_sections(data: bytes) -> bytes:
    return _SECTION.sub(b"<!-- apm:section -->", data)


def _comments(text: str) -> list[str]:
    found = []
    for line in text.splitlines():
        match = _COMMENT.search(line)
        if match and line.count('"') % 2 == 0 and line.count("'") % 2 == 0:
            found.append(match.group(1).strip())
    return found


def _scaffold_comments() -> frozenset[str]:
    """Comment lines APM's own ``marketplace init`` scaffold writes into apm.yml.

    Contract exemption (#6999 fallout, JA P03): a scaffolded entry's own comment
    lines leave with the entry when ``marketplace package remove`` drops it. A
    user's comment (S1) is never in this set.
    """
    try:
        from apm_cli.marketplace import init_template
    except ImportError:
        return frozenset()
    text = "\n".join(
        str(getattr(init_template, name, ""))
        for name in ("_TEMPLATE", "_MARKETPLACE_BLOCK_TEMPLATE")
    )
    # The templates are format strings: ``{{name}}`` renders as ``{name}``.
    return frozenset(_comments(text.replace("{{", "{").replace("}}", "}")))


def _manifest_keys(args: tuple[str, ...]) -> frozenset[str] | None:
    """The apm.yml keys *args* may change (None: not judged by value here)."""
    if args[:1] == ("targets",) and args[1:2] in (("add",), ("remove",)):
        # A personal (--local) target change never edits the team's apm.yml.
        return frozenset() if "--local" in args else frozenset({"targets", "target"})
    if args[:1] == ("uninstall",):
        # The package's dependency entry and the executables it approved go with it.
        return frozenset({"dependencies", "executables"})
    return None


def _manifest_findings(before: str | None, after: str | None, args: tuple[str, ...]) -> list[str]:
    """A4 by value: an apm.yml edit owns only the keys it was asked to change
    (QL; modelled on E2's designed-edit oracle in test_team_empty.py)."""
    import yaml

    if before is None:
        return []
    if after is None:
        return ["A4 apm.yml was removed"]
    keys = _manifest_keys(args)
    if keys is None:
        return []
    try:
        old, new = yaml.safe_load(before) or {}, yaml.safe_load(after) or {}
    except yaml.YAMLError:
        return ["A4 apm.yml no longer parses"]
    if not isinstance(old, dict) or not isinstance(new, dict):
        return []
    changed = sorted(k for k in set(old) | set(new) if k not in keys and old.get(k) != new.get(k))
    if "executables" in keys and old.get("executables") != new.get("executables"):
        foreign = _foreign_approvals(old, new, args[1:])
        if foreign:
            changed.append(f"executables.allow{foreign}")
    return [f"A4 apm.yml changed keys it was not asked to: {changed}"] if changed else []


def _foreign_approvals(old: dict, new: dict, packages: tuple[str, ...]) -> list[str]:
    """Approvals uninstall dropped that are NOT the uninstalled packages' own."""

    def allow(doc: dict) -> dict:
        block = doc.get("executables")
        found = block.get("allow") if isinstance(block, dict) else None
        return found if isinstance(found, dict) else {}

    names = {
        p.split("#", 1)[0].split("@", 1)[0].rstrip("/") for p in packages if not p.startswith("-")
    }
    names |= {n.rsplit("/", 1)[-1] for n in names}
    gone = set(allow(old)) - set(allow(new))
    return sorted(
        key
        for key in gone
        if not {key.split("@sha256:", 1)[0].split("#", 1)[0], key.split("@", 1)[0]} & names
        and key.split("@", 1)[0].rsplit("/", 1)[-1] not in names
    )


def _ordered(before: list[str], after: list[str]) -> bool:
    kept = [key for key in before if key in after]
    return kept == [key for key in after if key in kept]


def _stripped(before: bytes, after: bytes) -> bool:
    """Whether *after* is *before* with only non-ASCII characters deleted (the
    documented ``apm audit --strip`` rewrite: hidden and bidi characters go)."""
    try:
        old, new = before.decode("utf-8"), after.decode("utf-8")
    except UnicodeDecodeError:
        return False
    rest = iter(old)
    for ch in new:
        for candidate in rest:
            if candidate == ch:
                break
            if candidate.isascii():
                return False
        else:
            return False
    return all(not ch.isascii() for ch in rest)


def _pack_output(args: tuple[str, ...]) -> str | None:
    """``apm pack``'s declared output folder (``-o``/``--output``, default ``build``)."""
    if not args or args[0] != "pack":
        return None
    for flag in ("-o", "--output"):
        if flag in args[:-1]:
            return _spelled(args[args.index(flag) + 1])
        for arg in args:
            if arg.startswith(flag + "="):
                return _spelled(arg.split("=", 1)[1])
    return "build"


def judge(before: Ownership, after: Ownership, args: tuple[str, ...]) -> list[str]:
    """Law A's findings for one command (empty: it held)."""
    forced = "--force" in args or "-f" in args
    packed = _pack_output(args)  # contract: pack rewrites its own bundle folder
    found: list[str] = []
    for path, data in before.files.items():
        name = path.rsplit("/", 1)[-1]
        if (
            path in _OWN_FILES
            or name in _MERGED_CONFIGS
            or name in _SIDECARS
            or path == _CLAUDE_LSP
        ):
            continue
        if packed is not None and _spelled(path).startswith(packed + "/"):
            continue
        later = after.files.get(path)
        if later == data:
            continue
        if name in _LINE_OWNED and not _GENERATED.search(data[:400]):
            kept = set((later or b"").decode("utf-8", "replace").splitlines())
            lost = [ln for ln in _user_lines(data) if ln not in kept]
            if lost:
                found.append(f"A5 {path}: user lines dropped {lost[:3]}")
            continue
        if owner(before, path) == "dual":
            found.append(f"A1 {'removed' if later is None else 'rewrote'} dual-owned {path}")
            continue
        handled, finding = _section_finding(path, data, later)
        if handled:
            found.extend([finding] if finding else [])
            continue
        if "audit" in args and "--strip" in args and later is not None and _stripped(data, later):
            continue  # contract: --strip deletes hidden characters, and only them
        if before.scripts and name in before.scripts:
            continue  # contract: the user's own declared lifecycle script wrote it
        who = owner(before, path)
        # --force releases an untracked user file, and a tracked one only into a render
        # the team lock then claims (QL #6608 F-E: a team target's --force, as on main);
        # a forced removal of a tracked file is never released.
        released = forced and (
            path not in before.tracked
            or (later is not None and _lock_row_holds(after, path, later))
        )
        if who == "dual" or (who == "user" and not released):
            verb = "removed" if later is None else "rewrote"
            found.append(f"A1 {verb} {who}-owned {path}")
    shared = {_spelled(p) for p in before.tracked} | {_spelled(p) for p in before.team}
    for path in sorted(set(after.personal) - set(before.personal)):
        if _spelled(path) in shared:
            found.append(f"A2 team {path} entered the personal receipt")
    for path in sorted(_excluded(after.exclude) - _excluded(before.exclude)):
        if path in shared:
            found.append(f"A2 team {path} entered the git-exclude block")
    if before.exclude is not None:
        kept = set((after.exclude or b"").decode("utf-8", "replace").splitlines())
        lost = [ln for ln in _user_lines(before.exclude) if ln not in kept]
        if lost:
            found.append(f"A5 {_EXCLUDE}: user lines dropped {lost[:3]}")
    apm_keys: dict[str, set[str]] = {}
    for (config, key), value in before.mcp.items():
        if after.mcp.get((config, key)) == value:
            continue
        if config not in apm_keys:
            apm_keys[config] = _mcp_owned(before, config)
        if key in apm_keys[config]:
            continue
        verb = "removed" if (config, key) not in after.mcp else "rewrote"
        kind = "LSP" if "lsp" in config.lower() else "MCP"
        found.append(f"A6 {verb} the user's {kind} entry {key!r} in {config}")
    still = set(after.personal) | (set(before.personal) if unreadable(after.record) else set())
    lost = _excluded(before.exclude) - _excluded(after.exclude)
    for path in sorted(before.personal):
        data = before.files.get(path)
        if _spelled(path) in lost and path in still and after.files.get(path) == data:
            found.append(f"A8 dropped the exclude line of personal {path}")
    claimed = {_spelled(p) for p in before.team} & {_spelled(p) for p in after.team}
    for kind, was, now in (
        ("deployment receipt", set(before.applied), set(after.applied)),
        ("lock ledger", set(before.ledger), set(after.ledger)),
    ):
        for path in sorted(was - now):
            kept = path in before.files and after.files.get(path) == before.files[path]
            if kept and _spelled(path) in claimed:
                found.append(f"A9 retired the {kind} record of team {path}")
    if malformed(before.record) and after.record != before.record:
        found.append("A7 rewrote a personal receipt record holding a malformed row")
    found += _manifest_findings(before.manifest, after.manifest, args)
    if before.manifest is not None and after.manifest is not None:
        scaffold = _scaffold_comments()
        lost = [
            c for c in _comments(before.manifest) if c not in after.manifest and c not in scaffold
        ]
        if lost:
            found.append(f"A4 apm.yml dropped comments {lost[:3]}")
        if not _ordered(_TOP_KEY.findall(before.manifest), _TOP_KEY.findall(after.manifest)):
            found.append("A4 apm.yml reordered its top-level keys")
    return found


def guard(world, label: str, action):
    """Run *action* (an in-process product step) under Law A; returns its result.

    For defects inside one command that no CLI world can reach (a record turning
    unreadable mid-command): the cell calls the product's own step on a real clone.
    """
    before = observe(world)
    result = action()
    after = observe(world, since=before)
    if before is not None and after is not None:
        if found := judge(before, after, ()):
            raise LawAViolation(message(label, found))
    return result


class JudgedRunner:
    """An ``ApmLifecycleRunner`` stand-in that judges Law A around each command.

    For worlds built on ``IsolatedApmEnvironment`` rather than the lifecycle driver:
    *project* is the checkout the commands change, *home* the isolated HOME.
    """

    def __init__(self, inner, project: Path, home: Path) -> None:
        self.inner, self.project, self.home = inner, Path(project), Path(home)

    def run(self, args, **kwargs):
        env = kwargs["env"]
        world = _World(self.project, env, self.home, env.get("APM_HOME") or self.home / ".apm")
        before = observe(world) if enabled() else None
        result = self.inner.run(args, **kwargs)
        if before is not None and (after := observe(world, since=before)) is not None:
            if found := judge(before, after, tuple(args)):
                raise LawAViolation(message(" ".join(args), found))
        return result


@dataclass(frozen=True)
class _World:
    project: Path
    env: Mapping[str, str]
    home: Path
    apm_home: Path | str


def message(argv: str, found: list[str]) -> str:
    more = f" (+{len(found) - 8} more)" if len(found) > 8 else ""
    return f"Law A: {argv}: {found[:8]}{more}"
