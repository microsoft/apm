"""Hook entries in a merged config that two install scopes share (#5595).

A project rooted at the home directory and user scope (``-g``) both merge
their hooks into the same file, ``~/.claude/settings.json``. Each scope owns
only the entries its own lockfile records: cleanup in one scope keeps every
entry the other scope's lockfile records, and never deletes the shared file
while the other scope still records a dependency. The other scope is the one
the caller did not declare (``TargetProfile.user_scope``, #5587); sharing is
decided by both scopes' config paths naming the same file, never by the
project root being HOME alone.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path


@dataclass(frozen=True)
class SharedScopeOwner:
    """What the other scope sharing a merged hook config still owns in it."""

    markers: frozenset[str] = frozenset()
    claims_file: bool = False
    # The other scope's lockfile when it cannot be read: its entries cannot be
    # told apart, so the shared config is refused, never cleaned.
    unreadable: Path | None = None
    # The retiring scope and the shared target root, to tell the two scopes'
    # renderings of one package apart.
    retiring_user_scope: bool = False
    root_dir: str = ""
    # Marker -> the other scope's installed sources of that marker (#5641).
    sources: tuple[tuple[str, Path], ...] = ()
    # A dependency wipe's own root-local keep (#5655); None outside a wipe.
    root_keep: object = None

    def keeps(self, entry: object) -> bool:
        """Whether *entry* is the other scope's and stays when this scope retires (#5595).

        One package installed in both scopes has one marker in both; its two
        renderings differ only in how a script is referenced (project form
        ``${CLAUDE_PROJECT_DIR}/...`` or a relative path; user form an absolute
        or home-anchored path). The retiring scope removes its own form; an
        inline entry both scopes render alike stays while the other owns it.
        """
        if self.root_keep is not None and self.root_keep(entry):
            return True
        marker = entry.get("_apm_source") if isinstance(entry, dict) else None
        if marker not in self.markers:
            return False
        form = entry_scope_form(entry, self.root_dir)
        if form is None:
            # Both scopes render an inline entry alike: it stays only while the other
            # scope's installed package still ships it (#5641).
            return self.claims_inline(entry, marker)
        return form != ("user" if self.retiring_user_scope else "project")

    def _shipped(self, marker: str) -> frozenset[str] | None:
        """Every command the other scope's readable sources of *marker* ship, or ``None``."""
        found = [
            commands
            for owner, root in self.sources
            if owner == marker and (commands := _shipped_commands(root)) is not None
        ]
        return frozenset().union(*found) if found else None

    def claims_inline(self, entry: dict, marker: str) -> bool:
        """Whether the other scope's installed sources of *marker* still ship *entry*.

        Every command of the entry must equal (parsed, not by text) a command
        in a hook file of those sources. A marker with no readable source keeps
        the entry (fail closed: one the other scope may still own is never removed).
        """
        shipped = self._shipped(marker)
        return shipped is None or all(command in shipped for command in _commands(entry))

    def unverified(self, entry: object) -> bool:
        """Whether *entry* is kept only because the other scope's source is unreadable (#5641)."""
        marker = entry.get("_apm_source") if isinstance(entry, dict) else None
        return (
            marker in self.markers
            and entry_scope_form(entry, self.root_dir) is None
            and self._shipped(marker) is None
        )


NO_SHARED_OWNER = SharedScopeOwner()


def entry_scope_form(entry: dict, root_dir: str) -> str | None:
    """``"project"``, ``"user"`` or ``None`` (scope-neutral) for one merged hook entry."""
    from apm_cli.integration.hook_integrator import CLAUDE_PROJECT_DIR

    text = json.dumps({key: value for key, value in entry.items() if key != "_apm_source"})
    # Windows renders backslashes (JSON-escaped as two); classify one separator (#5637).
    text = text.replace("\\\\", "/")
    if CLAUDE_PROJECT_DIR in text:
        return "project"
    root = root_dir.strip("/") + "/"
    if not root_dir or root not in text:
        return None
    # A project rendering references the target root relatively; a user one under a path.
    relative = re.search(r"(?<![\w/.~$}-])" + re.escape(root), text)
    return "project" if relative else "user"


def _commands(value: object):
    """Every hook ``command`` string inside a merged entry."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "command" and isinstance(item, str):
                yield item
            else:
                yield from _commands(item)
    elif isinstance(value, list):
        for item in value:
            yield from _commands(item)


_SHIPPED_MEMO = "hook-shared-scope-shipped-commands"


def _read_hook_source(path: Path) -> object:
    """Parse one hook source file; a special file (FIFO, device) raises, never blocks."""
    import stat

    from apm_cli.utils.path_security import open_regular_file

    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise OSError(f"{path} is not a regular file")
    with open_regular_file(path) as handle:
        return json.loads(handle.read().decode("utf-8"))


def _shipped_commands(root: Path) -> frozenset[str] | None:
    """Every hook command an installed package (or ``.apm`` root) ships.

    ``None`` (unknown, so callers fail closed) when the root is missing or any
    of its hook files cannot be read or parsed, a special file included; an
    empty set for a readable root that ships no hooks. Files are found by the
    hook owner (``HookIntegrator.find_hook_files``), parsed, and their commands
    read through the canonical grammar (``hook_contract.walk_hook_commands``:
    every accepted command key), so a command compares by value whatever its
    JSON escaping or source key. Computed once per command invocation.
    """
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.hook_contract import walk_hook_commands
    from apm_cli.integration.hook_integrator import HookIntegrator

    memo = invocation_memo(_SHIPPED_MEMO)
    key = str(root)
    if memo is not None and key in memo:
        return memo[key]
    result: frozenset[str] | None
    try:
        if not root.is_dir() or unreadable_hook_sources(root):
            raise OSError(f"{root} is missing or unreadable")
        commands: set[str] = set()
        for path in HookIntegrator().find_hook_files(root):
            document = _read_hook_source(path)
            commands.update(declaration.command for declaration in walk_hook_commands(document))
        result = frozenset(commands)
    except (OSError, UnicodeError, ValueError):
        result = None
    if memo is not None:
        memo[key] = result
    return result


def _same_file(left: Path, right: Path) -> bool:
    try:
        return os.path.realpath(left) == os.path.realpath(right)
    except (OSError, ValueError):
        return False


def _other_scope_config(target, json_path: Path, *, user_scope: bool) -> Path | None:
    from apm_cli.integration.targets import KNOWN_TARGETS, scoped_profile_or_none
    from apm_cli.utils.path_security import PathTraversalError

    base = KNOWN_TARGETS.get(getattr(target, "name", ""))
    try:
        other = scoped_profile_or_none(base, user_scope=not user_scope) if base else None
    except PathTraversalError:
        return None  # an unresolvable other-scope root shares nothing with this one
    if other is None:
        return None
    return Path.home() / other.root_dir / json_path.name


def _other_scope_root(*, user_scope: bool) -> Path:
    """The directory of the other scope's manifest and lockfile."""
    from apm_cli.core.scope import get_apm_home

    return Path.home() if user_scope else get_apm_home()


def _read_other_lockfile(lock_root: Path):
    """``(path, lockfile)``: ``lockfile`` is ``None`` when absent; raises when unreadable.

    A dangling link is not absence: it is an unreadable lockfile (fail closed).
    """
    from apm_cli.deps.lockfile import LockFile, resolve_lockfile_path_for_read
    from apm_cli.deps.lockfile_write_authority import lockfile_exists

    # Read-only: the other scope's legacy ``apm.lock`` still counts, unmigrated.
    lockfile_path = resolve_lockfile_path_for_read(lock_root, read_only=True)
    if not lockfile_exists(lockfile_path) and not lockfile_path.is_symlink():
        return lockfile_path, None
    import stat

    # A FIFO or device is never opened (a read would block): it is unreadable.
    if os.path.lexists(lockfile_path) and not stat.S_ISREG(os.stat(lockfile_path).st_mode):
        raise OSError(f"{lockfile_path} is not a regular file")
    lockfile = LockFile.read(lockfile_path)
    if lockfile is None:
        raise ValueError(f"unreadable lockfile {lockfile_path}")
    return lockfile_path, lockfile


def _lockfile_owner(lock_root: Path) -> SharedScopeOwner:
    """Hook markers of every dependency and root-local source the lockfile records."""
    lockfile_path = None
    try:
        lockfile_path, lockfile = _read_other_lockfile(lock_root)
        if lockfile is None:
            return NO_SHARED_OWNER
        return _markers(lockfile, lock_root)
    except Exception:
        from apm_cli.deps.lockfile import get_lockfile_path

        return SharedScopeOwner(
            claims_file=True, unreadable=lockfile_path or get_lockfile_path(lock_root)
        )


def _root_local_markers(manifest_root: Path) -> set[str]:
    """The markers of the scope's own ``.apm/hooks`` entries (``_local/<name>``)."""
    from apm_cli.core.scope import manifest_file
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.utils.yaml_io import load_yaml

    markers = {"_local"}
    try:
        data = load_yaml(manifest_file(manifest_root))
    except Exception:
        return markers
    name = HookIntegrator._safe_source_name(data.get("name") if isinstance(data, dict) else None)
    if name != "_local":
        markers.add(f"_local/{name}")
    return markers


def _markers(lockfile, lock_root: Path) -> SharedScopeOwner:
    from apm_cli.core.scope import InstallScope, home_project_owns_root_local, is_user_scope_root
    from apm_cli.integration.hook_ownership import dependency_hook_source_marker

    apm_modules = lock_root / "apm_modules"
    # The scope's own root-local hooks are its entries too (#5595), except at
    # user scope when ~/.apm/ is a HOME project's: -g owns none of it (#5646).
    user_skips = is_user_scope_root(lock_root) and home_project_owns_root_local(InstallScope.USER)
    markers: set[str] = set() if user_skips else _root_local_markers(lock_root)
    sources = [(marker, lock_root) for marker in markers]
    # The synthesized root-local self-entry has no dependency marker; the
    # root-local markers above cover it (#5595).
    dependencies = lockfile.get_package_dependencies()
    for locked in dependencies:
        dependency = locked.to_dependency_ref()
        install_path = dependency.get_install_path(apm_modules)
        # Entries written before collision-resistant markers carry the leaf name.
        for marker in (dependency_hook_source_marker(dependency), install_path.name):
            markers.add(marker)
            sources.append((marker, install_path))
    claims = bool(dependencies) or bool(lockfile.local_deployed_files)
    return SharedScopeOwner(frozenset(markers), claims, sources=tuple(sources))


def _covered(path: str, claims: frozenset[str]) -> bool:
    return path in claims or any(claim.endswith("/") and path.startswith(claim) for claim in claims)


def drop_other_scope_files(managed_files, project_root: Path, *, user_scope: bool | None) -> set:
    """*managed_files* without the files the other scope sharing HOME still records (#5595).

    A project rooted at HOME and user scope deploy to the same tree, so a
    package installed in both records the same hook scripts; deleting them for
    one scope would leave the other scope's kept entries running a missing
    script. An unreadable other lockfile keeps every file (fail closed).
    *user_scope* is the caller's declared scope; ``None`` (unknown) changes nothing.
    """
    managed_files = set(managed_files)
    if not managed_files or user_scope is None:
        return managed_files
    try:
        shared = os.path.realpath(project_root) == os.path.realpath(Path.home())
    except (OSError, ValueError):
        shared = False
    if not shared:
        return managed_files
    lock_root = _other_scope_root(user_scope=user_scope)
    try:
        _path, lockfile = _read_other_lockfile(lock_root)
    except Exception:
        return set()
    if lockfile is None:
        return managed_files
    claims = frozenset(
        path for locked in lockfile.get_all_dependencies() for path in locked.deployed_files
    ) | frozenset(lockfile.local_deployed_files)
    return {path for path in managed_files if not _covered(path, claims)}


def other_scope_owner(target, json_path: Path, *, user_scope: bool) -> SharedScopeOwner:
    """What the other install scope owns in *json_path* when both scopes share it.

    ``NO_SHARED_OWNER`` when the other scope's config for *target* is a
    different file. An unreadable lockfile of the other scope makes the file
    refused: ``unreadable`` names that lockfile.
    """
    other_config = _other_scope_config(target, json_path, user_scope=user_scope)
    if other_config is None or not _same_file(json_path, other_config):
        return NO_SHARED_OWNER
    root = _other_scope_root(user_scope=user_scope)
    if not _declares_target(root, getattr(target, "name", "")):
        return NO_SHARED_OWNER  # the other scope deploys nothing to this target
    owner = _lockfile_owner(root)
    return replace(owner, retiring_user_scope=user_scope, root_dir=getattr(target, "root_dir", ""))


def _declares_target(manifest_root: Path, name: str) -> bool:
    """Whether the other scope may deploy to *name*: false only for an explicit list without it."""
    from apm_cli.core.scope import manifest_file
    from apm_cli.models.manifest_targets import ManifestTargetDeclaration
    from apm_cli.utils.yaml_io import load_yaml

    try:
        path = manifest_file(manifest_root)
        declaration = ManifestTargetDeclaration.from_mapping(load_yaml(path), path)
        restricted = declaration.restriction() is not None
        declared = declaration.canonical
    except Exception:
        return True
    if not restricted:
        return True  # auto-detected, legacy all or unreadable targets: protect conservatively
    return name in declared


def retirement_keep(target, json_path: Path, markers: frozenset[str]):
    """The entries a package-scoped retirement in *json_path* must keep (#5595).

    The other scope sharing the config keeps its own entries
    (:meth:`SharedScopeOwner.keeps`). ``None`` when that scope's lockfile is
    unreadable: the retirement refuses.
    """
    from apm_cli.integration.hook_ownership import LocalBundleMarkers, target_user_scope

    if isinstance(markers, LocalBundleMarkers):
        return NO_SHARED_OWNER.keeps  # a local bundle is never another scope's dependency
    shared = other_scope_owner(target, json_path, user_scope=target_user_scope(target))
    return None if shared.unreadable is not None else shared.keeps


def unreadable_shared_lockfiles(project_root: Path, *, user_scope: bool) -> list[tuple[Path, Path]]:
    """Each shared merged hook config whose other scope's lockfile is unreadable, and that lock.

    A command that would clean such a config refuses before any change: the
    other scope's entries cannot be told from its own (#5595).
    """
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
    from apm_cli.integration.targets import KNOWN_TARGETS, scoped_profile_or_none

    named = []
    for name, config in _MERGE_HOOK_TARGETS.items():
        profile = KNOWN_TARGETS.get(name)
        # A target whose user root cannot resolve (a relative CODEX_HOME) is
        # skipped, so it never blocks another target's cleanup.
        target = (
            scoped_profile_or_none(profile, user_scope=user_scope) if profile is not None else None
        )
        if target is None:
            continue
        json_path = project_root / target.root_dir / config.config_filename
        if not json_path.exists():
            continue
        owner = other_scope_owner(target, json_path, user_scope=user_scope)
        if owner.unreadable is not None:
            named.append((json_path, owner.unreadable))
    return named


def refuse_unreadable_shared_lockfile(project_root: Path, logger, *, user_scope: bool) -> bool:
    """Refuse in ONE line (config, lockfile, remedy, I9) when a shared config's other lock is unreadable."""
    named = unreadable_shared_lockfiles(project_root, user_scope=user_scope)
    if named:
        from apm_cli.core.remediation import SHARED_SCOPE_LOCKFILE_UNREADABLE

        # The other scope repairs its own lockfile: -g for user scope, plain for HOME.
        remedy = SHARED_SCOPE_LOCKFILE_UNREADABLE.bind(lockfile=named[0][1])
        if not user_scope:
            remedy = remedy.with_command("apm install -g")
        configs = ", ".join(str(config) for config, _lockfile in named)
        logger.error(
            f"Stopped: another install scope shares {configs} and its lockfile is unreadable, "
            f"so its hook entries cannot be told apart; nothing was changed. {remedy.sentence()}"
        )
    return bool(named)


def retire_user_scope_root_local(project_root: Path, targets, dependency_claimed=frozenset()):
    """Retire ``-g``'s own earlier renderings of the HOME project's ``~/.apm/`` hooks (#5646).

    Only an entry proven to be ``-g``'s earlier root-local deployment goes:
    every command runs a script whose resolved path the user lock's own
    root-local rows (``local_deployed_files``) claim. Inline commands render
    alike in both scopes and a marker or text never decides, so a current
    ``-g`` dependency spelling the project's marker, or a project hook whose
    text mentions ``$HOME``, stays. A refused config link is a per-target
    failure the caller names, never an install failure. A path a dependency of
    this install now claims (*dependency_claimed*, rows relative to HOME) is
    that dependency's, so its entry is never retired as the earlier copy.
    """
    from apm_cli.utils.path_security import PathTraversalError

    markers = root_local_markers(Path.home())
    current = {os.path.realpath(Path(project_root) / row) for row in dependency_claimed}
    claimed = _user_root_local_claims(Path(project_root)) - current
    stats = {"files_removed": 0, "errors": 0, "failed_paths": [], "failed_targets": []}
    stats["deleted_paths"] = []
    if not claimed:
        return stats

    def earlier_copy(entry: object) -> bool:
        commands = list(_entry_commands(entry))
        for command in commands:
            paths = _script_paths(command, Path(project_root))
            if not paths or any(path not in claimed for path in paths):
                return False
        return bool(commands)

    for target in targets:
        if not _sidecar_names_local(project_root, target):
            continue
        try:
            result = retire_marker_entries(project_root, [target], markers, retire=earlier_copy)
        except (PathTraversalError, OSError):
            config = _config_path_shown(target)
            result = {"errors": 1, "failed_paths": [config], "failed_targets": [target.name]}
        stats["errors"] += result.get("errors", 0)
        stats["failed_paths"] += list(result.get("failed_paths", []))
        stats["failed_targets"] += list(result.get("failed_targets", []))
        stats["deleted_paths"] += list(result.get("deleted_paths", []))
    return stats


def _kept_by(owned, keep, retire):
    """An entry stays when the other scope owns it, *keep* names it, or *retire* declines it."""

    def kept(entry: object) -> bool:
        return (
            owned(entry)
            or (keep is not None and keep(entry))
            or (retire is not None and not retire(entry))
        )

    return kept


def retire_marker_entries(
    project_root: Path, targets, markers: frozenset[str], *, dry_run=False, retire=None, keep=None
) -> dict:
    """Remove *markers*' entries from each merged target config; the one retire loop.

    The other scope's entries stay (:func:`retirement_keep`, #5595), and so do
    those an extra *keep* names; with *retire*, only the entries it accepts go
    (#5646). Call it per target for per-target stats. A config the removal
    empties is reported in ``deleted_paths``; a target that fails names its
    config and sidecar in ``failed_paths``.
    """
    from apm_cli.integration.hook_bundle import hook_cleanup_root
    from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS
    from apm_cli.integration.hook_ownership import clean_source_entries, target_user_scope
    from apm_cli.utils.paths import portable_relpath

    stats: dict = {
        "files_removed": 0, "errors": 0, "failed_targets": [], "failed_paths": [],
        "deleted_paths": [],
    }  # fmt: skip
    for target in targets:
        config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
        if config is None:
            continue
        json_path = project_root / target.root_dir / config.config_filename
        sidecar = json_path.parent / _APM_HOOKS_SIDECAR
        # (errors, parse refusals) so far: a refusal names its own paths (#5609, I7).
        mark, existed = (stats["errors"], len(stats.get("refusals", []))), json_path.exists()
        owned = retirement_keep(target, json_path, markers)
        if owned is None:
            stats["errors"] += 1
        else:
            kept = _kept_by(owned, keep, retire)
            clean_source_entries(
                json_path, markers, stats, container=config.event_container_key,
                sidecar_path=sidecar, dry_run=dry_run, defaults=config.top_level_defaults,
                root=hook_cleanup_root(target, project_root),
                user_scope=target_user_scope(target), keep=kept,
            )  # fmt: skip
        if existed and not dry_run and not json_path.exists():
            stats["deleted_paths"].append(portable_relpath(json_path, project_root))
        if stats["errors"] != mark[0]:
            stats["failed_targets"].append(target.name)
            for path in (json_path, sidecar):
                stats["failed_paths"].append(portable_relpath(path, project_root))
            if len(stats.get("refusals", [])) != mark[1]:
                stats.setdefault("refused_paths", []).extend(stats["failed_paths"][-2:])
    return stats


def _config_path_shown(target) -> str:
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
    name = config.config_filename if config is not None else ""
    return f"{target.root_dir}/{name}".strip("/")


def _user_root_local_claims(project_root: Path) -> frozenset[str]:
    """Resolved paths the user lock's root-local rows claim (an earlier ``-g`` deployment)."""
    from apm_cli.core.scope import get_apm_home
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    try:
        lock = LockFile.read(get_lockfile_path(get_apm_home()))
    except Exception:
        return frozenset()
    rows = lock.local_deployed_files if lock is not None else []
    return frozenset(os.path.realpath(project_root / row) for row in rows)


_SCRIPT_PATH = re.compile(
    r"(?:\$\{?(?:env:)?[A-Za-z_]\w*\}?|~)?[^\s\"'`]*"
    r"\.(?:sh|bash|zsh|js|mjs|cjs|ts|py|rb|pl|php|lua|ps1|psm1|cmd|bat|exe)"
)
_INTERPRETERS = frozenset(
    {"bash", "sh", "zsh", "dash", "node", "deno", "bun", "python", "python3", "py", "ruby",
     "perl", "php", "lua", "pwsh", "powershell", "cmd"}
)  # fmt: skip
_SHELL_OPERATORS = ("&&", "||", ";", "|", "`", "$(", "<", ">", "\n")
_COMMAND_KEYS = frozenset({"command", "bash", "powershell"})
_UNREADABLE_ROOT_WARNED: set[str] = set()


def _entry_commands(value: object):
    """Every command string inside a merged entry, whatever its command key."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _COMMAND_KEYS and isinstance(item, str):
                yield item
            else:
                yield from _entry_commands(item)
    elif isinstance(value, list):
        for item in value:
            yield from _entry_commands(item)


def _script_paths(command: str, project_root: Path) -> list[str] | None:
    """The resolved path of the script *command* executes; ``None`` when undecidable.

    Only the executed position counts (R135 anchoring): the command itself, or
    the first operand of a known interpreter (``bash x.sh``, ``pwsh -File
    x.ps1``), as one whole shell token that ends exactly in a script
    extension. A path merely mentioned (``echo .../own.sh``) or a longer name
    (``own.sh.backup``) is no script. A compound command, inline code
    (``-c``) or a variable this owner cannot resolve is undecidable.
    """
    import shlex

    text = command.replace("\\", "/")
    if any(operator in text for operator in _SHELL_OPERATORS):
        return None
    try:
        tokens = shlex.split(text)
    except ValueError:
        return None
    if not tokens:
        return []
    executed = tokens[0]
    if os.path.basename(executed).lower().removesuffix(".exe") in _INTERPRETERS:
        operands = tokens[1:]
        lowered = [operand.lower() for operand in operands]
        if any(flag in lowered for flag in ("-c", "-command", "/c", "-e", "--eval")):
            return None
        if "-file" in lowered:
            position = lowered.index("-file") + 1
            operands = operands[position : position + 1]
        operands = [operand for operand in operands if not operand.startswith("-")]
        if not operands:
            return []
        executed = operands[0]
    if not _SCRIPT_PATH.fullmatch(executed):
        return []
    home = str(Path.home())
    for variable in (
        "${env:CLAUDE_PROJECT_DIR}", "$env:CLAUDE_PROJECT_DIR", "${CLAUDE_PROJECT_DIR}",
        "$CLAUDE_PROJECT_DIR",
    ):  # fmt: skip
        executed = executed.replace(variable, str(project_root))
    for variable in ("${HOME}", "$HOME"):
        executed = executed.replace(variable, home)
    if executed.startswith("~/"):
        executed = home + executed[1:]
    if "$" in executed:
        return None  # a variable this owner cannot resolve: never decide by guess
    path = Path(executed) if os.path.isabs(executed) else Path(project_root) / executed
    return [os.path.realpath(path)]


def _sidecar_names_local(project_root: Path, target) -> bool:
    """Whether *target*'s ownership sidecar records any root-local entry (cheap pre-check)."""
    from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS

    config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
    if config is None:
        return False
    json_path = project_root / target.root_dir / config.config_filename
    sidecar = json_path.parent / _APM_HOOKS_SIDECAR
    if not os.path.lexists(sidecar):
        # A config written before the sidecar carries its markers inline: let the owner read it.
        return os.path.lexists(json_path)
    try:
        return not sidecar.is_file() or '"_local' in sidecar.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return True  # unreadable: let the owner refuse and name it


def refuse_install_on_unreadable_lockfile(scope, logger, *, dry_run: bool) -> None:
    """Refuse install/update/lock before any write when the other scope's lockfile is unreadable.

    A project rooted at HOME and ``-g`` merge hooks into one config; with the
    other scope's lockfile unreadable its entries cannot be told apart, so
    install, update and lock exit 1 with nothing changed (#5645, R130).
    """
    from apm_cli.core.scope import InstallScope, get_deploy_root

    if dry_run or logger is None:
        return
    if refuse_unreadable_shared_lockfile(
        get_deploy_root(scope), logger, user_scope=scope is InstallScope.USER
    ):
        raise SystemExit(1)


def report_unverified_entries(hooks: dict, shared: SharedScopeOwner, config: Path, stats) -> None:
    """Name each entry a cleanup kept only because the other scope's source is unreadable.

    The entry may still be the other scope's, so it stays (fail closed). It is
    named once (kept_note) and counted in ``stats["kept_unverified"]``, apart
    from errors, so no caller reports it as an unreadable config (#5641).
    """
    from apm_cli.core.remediation import kept_note
    from apm_cli.utils.console import _rich_warning
    from apm_cli.utils.diagnostics import printable_ascii_text

    for entries in hooks.values():
        for entry in entries if isinstance(entries, list) else ():
            if not shared.unverified(entry):
                continue
            commands = ", ".join(sorted(set(_commands(entry)))) or "an inline hook"
            subject = printable_ascii_text(
                f"hook entry '{commands}' of {entry['_apm_source']} in {config}"
            )
            _rich_warning(
                kept_note(
                    subject,
                    "the other install scope's copy of that package cannot be read, so APM "
                    "cannot tell whether that scope still ships it",
                    "Reinstall the package in the other scope (or remove it there), then retry.",
                ),
                symbol="warning",
            )
            stats["kept_unverified"] = stats.get("kept_unverified", 0) + 1


def root_local_markers(project_root: Path) -> frozenset[str]:
    """The markers merge writes for *project_root*'s own ``.apm/hooks`` entries (#5655).

    The name merge uses (the root's ``apm.yml`` name, or the synthetic
    package's fallback when there is none), plus the legacy spellings.
    """
    from types import SimpleNamespace

    from apm_cli.integration.hook_integrator import HookIntegrator

    info = SimpleNamespace(package=SimpleNamespace(name="_local"), install_path=project_root)
    name = HookIntegrator._get_root_local_package_name(info, Path(project_root))
    marker = "_local" if name == "_local" else f"_local/{name}"
    return frozenset({marker, *_root_local_markers(Path(project_root))})


def _root_deployed_scripts(project_root: Path, *, user_scope: bool) -> frozenset[str] | None:
    """Resolved paths of the files the root's own lock rows claim (``local_deployed_files``)."""
    from apm_cli.core.scope import manifest_root
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    try:
        lock = LockFile.read(get_lockfile_path(manifest_root(project_root, user_scope=user_scope)))
    except Exception:
        return None
    rows = lock.local_deployed_files if lock is not None else []
    return frozenset(os.path.realpath(Path(project_root) / row) for row in rows)


def unreadable_hook_sources(root: Path) -> list[Path]:
    """The hook sources under *root* that exist but cannot be read (R138, class 3).

    A hook directory (``.apm/hooks`` or ``hooks``) that cannot be listed, a
    dangling link in its place, a ``.apm/hooks`` that is not a directory, and
    every hook file that is not a readable, parseable regular file (a FIFO,
    socket or device is judged without opening it). Never blocks.
    """
    from apm_cli.integration.hook_integrator import HookIntegrator

    found: list[Path] = []
    for name in (".apm/hooks", "hooks"):
        directory = Path(root) / name
        if not os.path.lexists(directory):
            continue
        if not directory.is_dir():
            if name == ".apm/hooks" or not directory.exists():
                found.append(directory)  # a dangling link, or not a directory at all
            continue
        try:
            os.listdir(directory)
        except OSError:
            found.append(directory)
    if found:
        return found
    try:
        hook_files = HookIntegrator().find_hook_files(Path(root))
    except OSError:
        return [Path(root) / ".apm" / "hooks"]
    for path in hook_files:
        try:
            _read_hook_source(path)
        except (OSError, UnicodeError, ValueError):
            found.append(path)
    return found


def warn_unreadable_root_hooks(project_root: Path) -> bool:
    """Name each unreadable root hook source once, with the remedy (R138, class 3).

    Its merged entries cannot be refreshed or told apart, so install and the
    dependency wipe remove them; fixing the source and running ``apm install``
    restores them. Returns whether any source was unreadable.
    """
    from apm_cli.core.remediation import PROJECT_HOOK_FILE_UNREADABLE
    from apm_cli.utils.console import _rich_warning
    from apm_cli.utils.diagnostics import printable_ascii_text

    unreadable = unreadable_hook_sources(Path(project_root))
    for path in unreadable:
        if str(path) in _UNREADABLE_ROOT_WARNED:
            continue
        _UNREADABLE_ROOT_WARNED.add(str(path))
        _rich_warning(
            printable_ascii_text(
                f"Could not read the project hook source {path}, so its merged hook "
                f"entries were removed. {PROJECT_HOOK_FILE_UNREADABLE.sentence()}"
            ),
            symbol="warning",
        )
    return bool(unreadable)


def unreadable_root(integrator, package_info, project_root: Path) -> bool:
    """Whether *package_info* is the project's own root and a hook source of it is unreadable.

    Its merged entries are then retired as if it shipped none (no entry
    outlives its script, and nothing merges from a source that cannot be
    read), and each source is named once with the remedy (R138, class 3).
    """
    if not integrator._is_root_local_package(package_info, project_root):
        return False
    return warn_unreadable_root_hooks(Path(package_info.install_path))


def root_local_keep(project_root: Path, *, user_scope: bool = False):
    """The predicate a dependency wipe keeps the project's own root-local entries by (#5655).

    A marker alone never keeps an entry: a local-path dependency's
    ``_local/<slug>`` can spell the project's own marker. An entry stays only
    when EVERY command it runs is the root's own (R138): an inline command the
    root's hook files ship verbatim, or a script whose resolved path is a file
    the root's lock rows (``local_deployed_files``) claim, never a file name.
    An unreadable root falls back to the wipe and is named once; the next
    install restores its entries (no entry outlives a deleted script). A
    root-local entry under a marker the root no longer spells (its manifest
    was renamed since install) stays only on script evidence.
    """
    markers = root_local_markers(project_root)
    shipped = _shipped_commands(Path(project_root))
    if shipped is None:

        def wipe(entry: object) -> bool:
            if isinstance(entry, dict) and entry.get("_apm_source") in markers:
                warn_unreadable_root_hooks(project_root)  # named once, only when it matters
            return False

        return wipe
    from apm_cli.core.scope import InstallScope, home_project_owns_root_local

    # At -g with a project at HOME, ~/.apm/ is that project's: its lock is the evidence (#5646).
    evidence_user = user_scope and not home_project_owns_root_local(InstallScope.USER)
    deployed = _root_deployed_scripts(project_root, user_scope=evidence_user)

    def ships(command: str, *, scripts_only: bool = False) -> bool:
        paths = _script_paths(command, Path(project_root))
        if paths is None:
            return False
        if not paths:
            return not scripts_only and command in shipped
        return deployed is not None and all(path in deployed for path in paths)

    def keep(entry: object) -> bool:
        marker = entry.get("_apm_source") if isinstance(entry, dict) else None
        if not isinstance(marker, str) or not (marker == "_local" or marker.startswith("_local/")):
            return False
        commands = list(_entry_commands(entry))
        if not commands:  # prompt or agent handlers: each one the root ships, verbatim
            return marker in markers and _ships_handlers(entry, Path(project_root))
        # A root renamed since install wrote another _local/<name>: only scripts its
        # own lock rows claim prove the entry is still the root's (#5654 thread).
        scripts_only = marker not in markers
        return all(ships(command, scripts_only=scripts_only) for command in commands)

    return keep


def wipe_owner(target, json_path: Path, project_root: Path, targets) -> SharedScopeOwner:
    """The owner a dependency wipe of *json_path* keeps entries by (#5595, #5655).

    The other scope's entries (:func:`other_scope_owner`) and the project's own
    root-local entries (:func:`root_local_keep`) both stay.
    """
    from apm_cli.integration.hook_ownership import target_user_scope

    owner = other_scope_owner(target, json_path, user_scope=target_user_scope(target))
    keep = root_local_keep(project_root, user_scope=any(map(target_user_scope, targets)))
    return replace(owner, root_keep=keep)


def merge_owner(integrator, package_info, target, json_path: Path, project_root: Path, user_scope):
    """The owner a merge of *package_info* into *json_path* keeps prior entries by.

    The other scope's entries (:func:`other_scope_owner`) stay. A local-path
    dependency whose directory name spells the project's own marker
    (``_local/<name>``) shares it: the project's merge keeps the dependency's
    entries and the dependency's merge keeps the project's, each told apart by
    what its own source ships (a script by resolved path), never by marker.
    """
    owner = other_scope_owner(target, json_path, user_scope=user_scope) if target else None
    owner = owner or NO_SHARED_OWNER
    name = integrator._get_package_name(package_info, project_root)
    marker = integrator._get_hook_source_marker(package_info, project_root, name)
    if target is None or marker not in root_local_markers(Path(project_root)):
        return owner
    if not integrator._is_root_local_package(package_info, project_root):
        return replace(owner, root_keep=root_local_keep(project_root, user_scope=user_scope))
    keep = _colliding_dependency_keep(
        Path(project_root), Path(package_info.install_path), marker, name, target, user_scope
    )
    return owner if keep is None else replace(owner, root_keep=keep)


def _colliding_dependency_keep(project_root: Path, source_root: Path, marker, name, target, user):
    """Keep the entries the local dependency sharing the root's *marker* ships (collision)."""
    from apm_cli.core.scope import get_apm_home
    from apm_cli.integration.hook_command_paths import hook_scripts_parent
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    if not marker.startswith("_local/"):
        return None
    modules = [project_root / "apm_modules"] + ([get_apm_home() / "apm_modules"] if user else [])
    dependency = next((m / marker for m in modules if (m / marker).is_dir()), None)
    config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
    if dependency is None or config is None:
        return None
    dependency_ships, root_ships = _shipped_commands(dependency), _shipped_commands(source_root)
    if dependency_ships is None or root_ships is None:
        return None
    scripts = project_root / (hook_scripts_parent(config.target_key, target.root_dir) + name)
    base = os.path.realpath(scripts)

    def ships_file(root: Path, rel: str) -> bool:
        return any((root / sub / rel).is_file() for sub in (".apm/hooks", "hooks", "."))

    def dependency_command(command: str) -> bool:
        paths = _script_paths(command, project_root)
        if paths is None:
            return False
        if not paths:
            return command in dependency_ships and command not in root_ships
        rels = [os.path.relpath(path, base) for path in paths]
        return all(
            not rel.startswith("..")
            and ships_file(dependency, rel)
            and not ships_file(source_root, rel)
            for rel in rels
        )

    def keep(entry: object) -> bool:
        if not isinstance(entry, dict) or entry.get("_apm_source") != marker:
            return False
        commands = list(_entry_commands(entry))
        return bool(commands) and all(map(dependency_command, commands))

    return keep


def _ships_handlers(entry: dict, root: Path) -> bool:
    """Whether every handler of a command-less *entry* is one the root's hook files ship."""
    from apm_cli.integration.hook_integrator import HookIntegrator

    handlers = entry.get("hooks")
    if not isinstance(handlers, list) or not handlers:
        return False
    shipped: set[str] = set()
    try:
        for path in HookIntegrator().find_hook_files(root):
            document = _read_hook_source(path)
            events = document.get("hooks", {}) if isinstance(document, dict) else {}
            for groups in events.values() if isinstance(events, dict) else ():
                for group in groups if isinstance(groups, list) else ():
                    for handler in group.get("hooks", []) if isinstance(group, dict) else ():
                        shipped.add(json.dumps(handler, sort_keys=True))
    except (OSError, UnicodeError, ValueError, AttributeError):
        return False
    return all(json.dumps(handler, sort_keys=True) in shipped for handler in handlers)
