"""The administrator's system policy file (#3703 slice 2, amendment 0.1.97).

An administrator places one policy file at a system path that applies to
user-scope and project commands:

- Linux and other POSIX systems: ``/etc/apm/policy.yml``
- macOS: ``/Library/Application Support/apm/policy.yml``
- Windows: ``%ProgramData%\\apm\\policy.yml``

APM refuses the file when it is a link or when someone other than its
administrator owner can write it. ``required: true`` in the file makes a
policy that cannot be loaded fail closed, and refuses ``--no-policy`` and
``APM_POLICY_DISABLE=1``. The admin layer only tightens: every other policy
composes on top of it.

``APM_TEST_ADMIN_POLICY_FILE`` names an extra admin file for installed-binary
tests. It only adds a layer (the system file keeps applying), passes the same
link and writability checks, is labelled ``test seam: <path>`` and never
admin or system, and every command that reads it says so once.
"""

from __future__ import annotations

import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

from .discovery_support import PolicyFetchResult

SEAM_ENV = "APM_TEST_ADMIN_POLICY_FILE"
_REQUIRED_KEY = "required"


class AdminPolicyRefused(Exception):
    """The admin policy file cannot be trusted or loaded; *label* names that layer."""

    def __init__(self, message: str, label: str | None = None) -> None:
        super().__init__(message)
        self.label = label


@dataclass(frozen=True)
class AdminPolicyFile:
    """One admin layer: where it is, how it is named, and whether it is required."""

    path: Path
    label: str
    required: bool


def system_admin_policy_path() -> Path:
    """The system path an administrator writes, for this operating system."""
    if sys.platform == "win32":
        root = os.environ.get("PROGRAMDATA") or r"C:\ProgramData"
        return Path(root) / "apm" / "policy.yml"
    if sys.platform == "darwin":
        return Path("/Library/Application Support/apm/policy.yml")
    return Path("/etc/apm/policy.yml")


def _candidates() -> list[tuple[Path, str]]:
    system = system_admin_policy_path()
    found = [(system, f"admin policy {system}")]
    seam = os.environ.get(SEAM_ENV, "").strip()
    if seam:
        found.append((Path(seam), f"test seam: {seam}"))
    return found


#: Labels an admin layer carries; the refused-file label names no path of its own.
ADMIN_FILE_LABEL = "admin policy file"
_ADMIN_PREFIXES = ("admin policy ", "test seam: ")


def is_admin_source(source: str) -> bool:
    """Whether *source* names an admin layer (the system file or the test seam)."""
    return source.startswith(_ADMIN_PREFIXES) or source == ADMIN_FILE_LABEL


def admin_failure_line(source: str, error: str) -> str:
    """The one line for an admin layer that failed closed: the file and the way out."""
    return (
        f"{source} could not be loaded ({error}). "
        "Only an administrator can change or remove that file."
    )


def seam_notice() -> str | None:
    """The one line a command prints while the test seam is set."""
    seam = os.environ.get(SEAM_ENV, "").strip()
    if not seam:
        return None
    return f"{SEAM_ENV} adds a test-only policy layer from {seam}; never set it outside tests."


def _check_trusted(path: Path, *, system: bool) -> None:
    """Refuse a link, a non-file, or a file a non-administrator can write."""
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise AdminPolicyRefused(f"{path} cannot be read ({exc.strerror})") from exc
    if stat.S_ISLNK(info.st_mode):
        raise AdminPolicyRefused(f"{path} is a link; an admin policy file must be a regular file")
    if not stat.S_ISREG(info.st_mode):
        raise AdminPolicyRefused(f"{path} is not a regular file")
    if os.name == "nt":
        return
    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise AdminPolicyRefused(
            f"{path} is writable by users other than its owner; an administrator must fix its mode"
        )
    owners = {0} if system else {0, os.geteuid()}
    if info.st_uid not in owners:
        raise AdminPolicyRefused(f"{path} is not owned by an administrator")


def _read_no_follow(path: Path) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise AdminPolicyRefused(f"{path} is not a regular file")
        return handle.read()


def admin_policy_files() -> list[AdminPolicyFile]:
    """Every admin layer that applies; raises :class:`AdminPolicyRefused` for an untrusted one."""
    import yaml

    layers = []
    for path, label in _candidates():
        try:
            layer = _admin_layer(path, label, yaml)
        except AdminPolicyRefused as exc:
            raise AdminPolicyRefused(str(exc), label=label) from exc
        if layer is not None:
            layers.append(layer)
    return layers


def _admin_layer(path: Path, label: str, yaml) -> AdminPolicyFile | None:
    """One candidate admin file, checked and read; ``None`` when the system file is absent."""
    from apm_cli.utils.diagnostics import printable_ascii_text

    seam = label.startswith("test seam:")
    if not os.path.lexists(path):
        if seam:
            # A file named on purpose must exist; the system path is optional.
            shown = printable_ascii_text(str(path))
            raise AdminPolicyRefused(f"{SEAM_ENV} names {shown}, which does not exist")
        return None
    _check_trusted(path, system=not seam)
    try:
        raw = _read_no_follow(path)
    except OSError as exc:
        raise AdminPolicyRefused(f"{path} cannot be read ({exc.strerror})") from exc
    try:
        document = yaml.safe_load(raw.decode("utf-8")) or {}
    except (ValueError, yaml.YAMLError) as exc:
        raise AdminPolicyRefused(f"{path} cannot be parsed ({exc})") from exc
    _refuse_host_qualified_extends(path, document)
    required = isinstance(document, dict) and document.get(_REQUIRED_KEY) is True
    return AdminPolicyFile(path, label, required)


def _local_extends_path(ref: str) -> bool:
    """An explicit local file path: absolute, ``~``, ``./`` or ``../`` (never shorthand)."""
    if ref.startswith(("./", "../", ".\\", "..\\")):
        return True
    return Path(ref).expanduser().is_absolute()


def _refuse_host_qualified_extends(path: Path, document: object) -> None:
    """The admin file is a local leaf (req-pl-004): any ``extends:`` that is not a local
    file path (a URL, a host-qualified ref, ``owner/repo`` or ``org`` shorthand) is
    refused at parse, before any fetch; administrators distribute the full policy."""
    extends = document.get("extends") if isinstance(document, dict) else None
    if not isinstance(extends, str):
        return
    from apm_cli.utils.diagnostics import printable_ascii_text

    from .discovery import _validate_extends_host
    from .inheritance import PolicyInheritanceError

    try:
        _validate_extends_host(None, extends)
    except PolicyInheritanceError as exc:
        raise AdminPolicyRefused(f"{path}: {exc}") from exc
    if not _local_extends_path(extends):
        raise AdminPolicyRefused(
            f"{path}: Policy extends: cross-host reference rejected "
            f"(leaf: local admin file, extends: {printable_ascii_text(extends)}); "
            "an admin policy file may extend only a local file"
        )


def required_admin_file() -> AdminPolicyFile | None:
    """The first admin layer that sets ``required: true``, if any (a refused file counts)."""
    try:
        layers = admin_policy_files()
    except AdminPolicyRefused:
        return None
    return next((layer for layer in layers if layer.required), None)


def bypass_refusal(*, no_policy: bool, disabled_by_env: bool) -> str | None:
    """The one refusal line when a policy bypass meets a required admin file."""
    if not (no_policy or disabled_by_env):
        return None
    layer = required_admin_file()
    if layer is None:
        return None
    bypass = "--no-policy" if no_policy else "APM_POLICY_DISABLE=1"
    return (
        f"{bypass} is refused: {layer.label} sets required: true. "
        "Only an administrator can change or remove that file."
    )


def discover_admin_layer(
    project_root: Path, *, no_cache: bool, cache_only: bool, rows: list | None = None
) -> tuple[PolicyFetchResult | None, PolicyFetchResult | None]:
    """The admin layer (#3703 slice 2): ``(policy, None)``, ``(None, failure)`` or ``(None, None)``.

    An untrusted admin file always fails closed; an unloadable one fails
    closed when it sets ``required: true`` and is skipped otherwise. *rows*
    collects one status row per admin file (slice 3).
    """
    rows = [] if rows is None else rows
    from dataclasses import replace

    from .discovery import _discover_one_with_chain
    from .outcome_routing import POLICY_DISCOVERY_ERRORS
    from .selected_source import is_usable, selected_source_failure

    try:
        layers = admin_policy_files()
    except AdminPolicyRefused as exc:
        failed = PolicyFetchResult(error=str(exc), outcome="cache_miss_fetch_fail")
        rows.append(layer_row(exc.label or ADMIN_FILE_LABEL, failed))
        return None, selected_source_failure(failed, "", label=exc.label or ADMIN_FILE_LABEL)
    composed: PolicyFetchResult | None = None
    for layer in layers:
        try:
            result = _discover_one_with_chain(
                project_root, None, str(layer.path), no_cache=no_cache, cache_only=cache_only
            )
        except POLICY_DISCOVERY_ERRORS as exc:
            result = PolicyFetchResult(error=str(exc), outcome="cache_miss_fetch_fail")
        rows.append(layer_row(layer.label, result))
        if not is_usable(result) or result.policy is None:
            if layer.required:
                return None, selected_source_failure(result, "", label=layer.label)
            continue
        result = replace(result, source=layer.label)
        composed = result if composed is None else _merge_admin(composed, result)
    return composed, None


def _merge_admin(parent: PolicyFetchResult, child: PolicyFetchResult) -> PolicyFetchResult:
    from dataclasses import replace

    from .inheritance import merge_policies
    from .outcome_routing import composed_outcome

    merged = merge_policies(parent.policy, child.policy)
    return replace(
        child,
        policy=merged,
        outcome=composed_outcome(child.outcome, merged),
        source=f"{parent.source} + {child.source}",
    )


def compose_admin_layer(
    project_root: Path, admin: PolicyFetchResult | None, result: PolicyFetchResult
) -> PolicyFetchResult:
    """Every other policy composes on top of the admin layer: it only tightens it."""
    if admin is None:
        return result
    if result.policy is None:
        from .outcome_routing import classify_project_policy

        # A blocking lower layer still blocks; a missing one leaves the admin layer.
        if classify_project_policy(project_root, fetch_result=result).blocks:
            return result
        return admin
    return _merge_admin(admin, result)


def layer_row(source: str, result: PolicyFetchResult, name: str | None = None) -> dict[str, str]:
    """One ``apm policy status`` layer: its name, its source, and whether it loaded.

    An admin file is the ``admin`` layer; the seam file is ``test seam``, never admin.
    """
    from .outcome_routing import layer_state

    if name is None:
        name = "test seam" if source.startswith("test seam:") else "admin"
    return {"layer": name, "source": source, "state": layer_state(result)}


def discover_policy_layers(
    project_root: Path,
    *,
    expected_hash: str | None = None,
    policy_override: str | None = None,
    additive_sources: tuple[str, ...] = (),
    no_cache: bool = False,
    cache_only: bool = False,
    user_scope: bool = False,
) -> PolicyFetchResult:
    """The effective policy, carrying every layer it composes in ``layers`` (#3703 slice 3).

    The single owner of the composition ``discover_policy_with_chain`` returns:
    every other policy composes on top of the admin layer and only tightens it.
    """
    from .discovery import _discover_policy_below_admin

    rows: list[dict[str, str]] = []
    admin, admin_failure = discover_admin_layer(
        project_root, no_cache=no_cache, cache_only=cache_only, rows=rows
    )
    if admin_failure is not None:
        return _with_layers(admin_failure, rows)
    result = _discover_policy_below_admin(
        project_root,
        expected_hash=expected_hash,
        policy_override=policy_override,
        additive_sources=additive_sources,
        no_cache=no_cache,
        cache_only=cache_only,
    )
    if policy_override:
        rows.append(layer_row(result.source or policy_override, result, "--policy"))
    elif not user_scope:
        rows.append(layer_row(result.source or "none", result, "project discovery"))
    elif result.outcome != "absent":
        rows.append(layer_row(result.source or "none", result, "user scope"))
    return _with_layers(compose_admin_layer(project_root, admin, result), rows)


def _with_layers(result: PolicyFetchResult, rows: list[dict[str, str]]) -> PolicyFetchResult:
    """*result* carrying *rows*; a duck-typed result without the field is returned as is."""
    import contextlib

    with contextlib.suppress(AttributeError):
        result.layers = tuple(rows)
    return result
