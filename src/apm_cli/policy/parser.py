"""YAML parser and validator for apm-policy.yml files."""

from __future__ import annotations

import errno
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from ..core.deprecations import deprecation_message
from ..mcp_transport import POLICY_TRANSPORTS, canonical_transport_names
from ..models.extension_keys import is_extension_key
from ..utils.diagnostics import printable_ascii_text
from ..utils.yaml_io import load_yaml_str
from .schema import (
    ApmPolicy,
    AuditPolicy,
    BinDeployPolicy,
    CompilationPolicy,
    CompilationStrategyPolicy,
    CompilationTargetPolicy,
    DependencyPolicy,
    ExecutablesPolicy,
    IntegrityPolicy,
    ManifestPolicy,
    MarketplacePolicy,
    McpPolicy,
    McpRegistryPolicy,
    McpTransportPolicy,
    PolicyCache,
    RegistrySourcePolicy,
    ScannerGovernance,
    SecurityPolicy,
    UnmanagedFilesPolicy,
)

if TYPE_CHECKING:  # pragma: no cover - type-checking only
    from ..models.openapm_schema_id import SchemaVersion

# The shared OpenAPM schema-id grammar is imported where a pin is read, so an
# unpinned policy (the common case) never loads it (install import budget).

# Valid enum values for schema fields
_VALID_ENFORCEMENT = {"warn", "block", "off"}
_VALID_FETCH_FAILURE = {"warn", "block"}
_VALID_REQUIRE_RESOLUTION = {"project-wins", "policy-wins", "block"}
_VALID_SELF_DEFINED = {"deny", "warn", "allow"}
_VALID_SCRIPTS = {"allow", "deny"}
_VALID_UNMANAGED_ACTION = {"ignore", "warn", "deny"}
_VALID_AUDIT_ON_INSTALL = {"off", "warn", "block"}

# YAML 1.1 treats "off"/"on" as booleans — map them back to strings
_YAML_BOOL_COERCE = {False: "off", True: "on"}

_KNOWN_TOP_LEVEL_KEYS = {
    "$schema",
    "schema_required",
    "name",
    "version",
    "extends",
    "enforcement",
    "fetch_failure",
    # Admin system policy file only (#3703, 0.1.97): fail closed, refuse bypasses.
    "required",
    "cache",
    "dependencies",
    "mcp",
    "compilation",
    "manifest",
    "unmanaged_files",
    "security",
    "registry_source",
    "marketplace",
    "bin_deploy",
    "executables",
}

# Keys the `mcp` block understands. The published v0.1 schema leaves `mcp`
# open, so a misspelled key is only caught by this warning (#5542).
_KNOWN_MCP_KEYS = frozenset(
    {
        "allow",
        "deny",
        "transport",
        "registry",
        "self_defined",
        "trust_transitive",
        "require_pinned_version",
    }
)


class PolicyValidationError(Exception):
    """Raised when policy YAML is malformed or violates schema constraints."""

    def __init__(self, errors: list[str], warnings: list[str] | None = None):
        self.errors = errors
        self.warnings = warnings or []
        super().__init__(f"Policy validation failed: {'; '.join(errors)}")


class UnsupportedPolicySchemaError(PolicyValidationError):
    """``$schema`` names a policy contract this APM cannot read (#6626).

    Discovery reports it as the ``unsupported_schema`` outcome, which blocks
    whatever ``policy.fetch_failure_default`` says.
    """

    def __init__(self, error: str):
        super().__init__([error])
        self.args = (error,)


# The policy contract pin (#6626). The ``$id`` grammar belongs to
# models/openapm_schema_id.py; this reader decides what a version means: per
# major, the newest published policy schema it reads. A later version of a
# known major loads under these rules plus the forward-compatibility rules
# (req-pl-009), and any other major is refused.
# Major 1 reads its published ids only, from policy-1.0.0-rc.2 (record
# 7762636920).
_NEWEST_KNOWN = {0: "0.1", 1: "1.0.0-rc.2"}
# From major 1 on, only the policy versions #6299 published are known (by
# version text; no v prefix, PATCH required): any other major-1 id at or below
# the newest, or without PATCH, fails closed.
_PUBLISHED_FROM_MAJOR_1: frozenset[str] = frozenset({"1.0.0-rc.2"})
_POLICY_SCHEMA_ID = "policy-v0.1.schema.json"


def _reads(version: SchemaVersion) -> SchemaVersion:
    """The newest version this APM reads of *version*'s major."""
    from ..models.openapm_schema_id import parse_version

    known = parse_version(_NEWEST_KNOWN[version.major])
    if known is None:  # pragma: no cover - the table holds published versions only
        raise ValueError(f"unparseable reader version {_NEWEST_KNOWN[version.major]!r}")
    return known


def _newer_than_reader(version: SchemaVersion) -> bool:
    known = _reads(version)
    if version.major == 0:
        # Every published 0.1.x revision (policy-v0.1.92) reads as 0.1.
        return (version.major, version.minor) > (known.major, known.minor)
    from ..models.openapm_schema_id import is_newer

    return is_newer(version, known)


def _unpublished(version: SchemaVersion) -> bool:
    """A major-1 id #6299 never published, at or below the newest this APM reads."""
    if version.major == 0 or (not version.v_prefix and version.text in _PUBLISHED_FROM_MAJOR_1):
        return False
    # A published major-1 id has no v prefix and always carries PATCH.
    return version.v_prefix or version.patch is None or not _newer_than_reader(version)


_SCHEMA_ATTR = "_apm_policy_schema"


def _major_1_by_version() -> list[str]:
    from ..models.openapm_schema_id import parse_version

    return sorted(_PUBLISHED_FROM_MAJOR_1, key=lambda text: parse_version(text).sort_key())


def _published_pins() -> str:
    """The published policy schema URLs this APM names as pins.

    The major-0 base id, then the major-1 ids in version order; not every
    published revision (policy-v0.1.92 reads as policy-v0.1).
    """
    from ..models.openapm_schema_id import SCHEMA_BASE

    names = [_POLICY_SCHEMA_ID] + [f"policy-{text}.schema.json" for text in _major_1_by_version()]
    return " or ".join(SCHEMA_BASE + name for name in names)


def _published_pin(major: int) -> str:
    """The full published policy schema URL this APM reads for *major*.

    Major 0 gives the base id policy-v0.1, not its newest 0.1.x revision.
    """
    from ..models.openapm_schema_id import SCHEMA_BASE

    if major == 0:
        return SCHEMA_BASE + _POLICY_SCHEMA_ID
    return f"{SCHEMA_BASE}policy-{_major_1_by_version()[-1]}.schema.json"


def _other_major_pins(major: int) -> str:
    """The pins of the other majors this APM reads, behind the re-pin caution."""
    others = [_published_pin(other) for other in sorted(_NEWEST_KNOWN) if other != major]
    if not others:
        return ""
    return (
        "A pin of another major is safe only if the policy uses nothing beyond that "
        f"version: {' or '.join(others)}"
    )


def _check_schema_pin(data: dict, warnings: list[str]) -> SchemaVersion | None:
    """Validate the ``$schema`` pin; raise when this APM cannot read the contract.

    Returns the pinned version, or ``None`` when the policy is unpinned.
    """
    if "$schema" not in data:
        return None
    pin = data["$schema"]
    majors = " or ".join(f"major {major}" for major in sorted(_NEWEST_KNOWN))
    from ..models.openapm_schema_id import parse_schema_id

    pins = _published_pins()
    version = parse_schema_id(pin, "policy")
    if version is not None and version.major in _NEWEST_KNOWN and _unpublished(version):
        remedy = (
            f"apm-policy.yml $schema {printable_ascii_text(pin)!r} is not a published OpenAPM "
            f"policy schema; this APM supports policy {majors}. Set $schema to "
            f"{_published_pin(version.major)}, the published policy schema this APM reads "
            f"for major {version.major}, if the policy uses nothing beyond that version."
        )
        raise UnsupportedPolicySchemaError(
            " ".join(part for part in (remedy, _other_major_pins(version.major)) if part)
        )
    if version is None:
        shown = printable_ascii_text(pin if isinstance(pin, str) else _type_name(pin))
        raise UnsupportedPolicySchemaError(
            f"apm-policy.yml $schema {shown!r} is not a published OpenAPM policy "
            f"schema; this APM supports policy {majors}. Set $schema to a published "
            f"policy schema this APM reads: {pins}"
        )
    if version.major not in _NEWEST_KNOWN:
        raise UnsupportedPolicySchemaError(
            f"apm-policy.yml $schema {printable_ascii_text(pin)} targets OpenAPM policy "
            f"major {version.major}; this APM supports policy {majors}. Upgrade APM to a "
            f"release that reads OpenAPM policy major {version.major}. Pin a published policy "
            f"schema this APM reads only if the policy uses nothing beyond it: {pins}"
        )
    if _newer_than_reader(version):
        reader = _NEWEST_KNOWN[version.major]
        named = f"{version.major}.{version.minor}" if version.major == 0 else version.text
        upgrade = f"Upgrade APM to a release that reads OpenAPM policy schema {named}"
        if data.get("schema_required") is True:
            raise UnsupportedPolicySchemaError(
                f"policy '{_policy_label(data)}' requires OpenAPM policy schema "
                f"{named}; this APM reads {reader}. {upgrade}."
            )
        provisional = (
            ""
            if version.major == 0
            else f" Schema {named} is not known to be published, so a later APM may refuse it."
        )
        warnings.append(
            f"policy uses schema {named}, newer than this APM supports "
            f"({reader}); unknown fields are ignored.{provisional} {upgrade}, or set $schema "
            f"to {_published_pin(version.major)}, a published policy schema this APM reads."
        )
    return version


def _policy_label(data: dict) -> str:
    name = data.get("name")
    return printable_ascii_text(name) if isinstance(name, str) and name else "apm-policy.yml"


def _check_required_reading(data: dict, pinned: SchemaVersion | None) -> None:
    """Under ``schema_required``, refuse a key this APM does not read (#6638).

    The author opted into strict reading: a typo must never silently drop a
    rule, so unknown top-level and nested keys fail closed; ``x-`` keys stay silent.
    """
    if pinned is None or data.get("schema_required") is not True:
        return
    unknown = sorted(
        printable_ascii_text(str(key))
        for key in data
        if not is_extension_key(key) and key not in _KNOWN_TOP_LEVEL_KEYS
    )
    unknown += _unknown_nested_keys(data) + _unknown_scanner_names(data)
    if unknown:
        keys = ", ".join(f"'{printable_ascii_text(key)}'" for key in unknown)
        raise UnsupportedPolicySchemaError(
            f"policy '{_policy_label(data)}' requires OpenAPM policy schema "
            f"{pinned.text} and sets keys this apm does not read: {keys}. "
            "Fix or remove those keys, or upgrade APM to a release that reads them."
        )


_NEWER_SCHEMA_RE = re.compile(r"policy uses schema (\S+), newer than this APM supports")


def _notice_version(warning: str) -> SchemaVersion | None:
    """The version a newer-schema notice names, read through the shared grammar."""
    match = _NEWER_SCHEMA_RE.match(warning)
    if not match:
        return None
    from ..models.openapm_schema_id import parse_version

    return parse_version(match.group(1))


def normalize_schema_notices(warnings: list[str]) -> list[str]:
    """Keep one newer-minor notice, the newest, where the first one stood (#6626)."""
    notice = schema_notice(warnings)
    if notice is None:
        return list(warnings)
    kept: list[str] = []
    for warning in warnings:
        if _notice_version(warning) is None:
            kept.append(warning)
        elif notice not in kept:
            kept.append(notice)
    return kept


def nested_key_warnings(warnings: list[str]) -> list[str]:
    """The unknown nested-key warnings every policy-enforcing command prints (#6638)."""
    return [w for w in warnings if w.startswith("Unknown policy key: ")]


def schema_notice(warnings: list[str]) -> str | None:
    """The one newer-minor notice for a composed policy: its newest pin wins (#6626)."""
    notices = [(v, w) for w in warnings if (v := _notice_version(w)) is not None]
    if not notices:
        return None
    return max(notices, key=lambda item: item[0].sort_key())[1]


_REQUIRED_ATTR = "_apm_policy_schema_required"


def policy_schema_required(policy: ApmPolicy | None) -> bool:
    """Whether the policy's contract pin is required (``schema_required: true``)."""
    return bool(getattr(policy, _REQUIRED_ATTR, False))


def with_policy_contract(policy: ApmPolicy, pin: str | None, required: bool) -> ApmPolicy:
    """Record the contract on *policy*; merge, serialization and equality never see it."""
    with_schema_pin(policy, pin)
    if pin is not None and required:
        object.__setattr__(policy, _REQUIRED_ATTR, True)
    return policy


def _contract_version(pin: str) -> tuple:
    from ..models.openapm_schema_id import parse_schema_id

    version = parse_schema_id(pin, "policy")
    return version.sort_key() if version is not None else (-1,)


def compose_contract(leaf: ApmPolicy, chain: list[ApmPolicy]) -> tuple[str | None, bool]:
    """The contract of a composed policy: the newest required pin in the chain, else the leaf's.

    A cache of the composition must keep every requirement a level made, so a
    reader that cannot honour one never serves the composed rules.
    """
    required = [policy_schema_pin(p) for p in chain if policy_schema_required(p)]
    required = [pin for pin in required if pin is not None]
    if required:
        return max(required, key=_contract_version), True
    return policy_schema_pin(leaf), False


def contract_header(policy: ApmPolicy) -> str:
    """The ``$schema``/``schema_required`` lines a canonical policy document keeps."""
    pin = policy_schema_pin(policy)
    if pin is None:
        return ""
    header = f"$schema: {pin}\n"
    return header + ("schema_required: true\n" if policy_schema_required(policy) else "")


def policy_schema_pin(policy: ApmPolicy | None) -> str | None:
    """The ``$schema`` the policy's leaf document pinned, or ``None`` when unpinned."""
    return getattr(policy, _SCHEMA_ATTR, None)


def with_schema_pin(policy: ApmPolicy, pin: str | None) -> ApmPolicy:
    """Record *pin* on *policy*; never seen by merge, serialization or equality."""
    if pin is not None:
        object.__setattr__(policy, _SCHEMA_ATTR, pin)
    return policy


# Every typed policy field, by path. A value of the wrong type is a
# validation error (a malformed policy), checked before any membership test,
# hashing or iteration, so no TypeError escapes the parser (#4140).
_MAPPING_FIELDS: tuple[tuple[str, ...], ...] = (
    ("cache",),
    ("dependencies",),
    ("mcp",),
    ("mcp", "transport"),
    ("mcp", "registry"),
    ("compilation",),
    ("compilation", "target"),
    ("compilation", "strategy"),
    ("manifest",),
    ("manifest", "content_types"),
    ("unmanaged_files",),
    ("registry_source",),
    ("marketplace",),
    ("security",),
    ("security", "audit"),
    ("security", "integrity"),
    ("bin_deploy",),
    ("executables",),
)
_ENUM_FIELDS: tuple[tuple[tuple[str, ...], frozenset[str]], ...] = (
    (("enforcement",), frozenset(_VALID_ENFORCEMENT)),
    (("fetch_failure",), frozenset(_VALID_FETCH_FAILURE)),
    (("dependencies", "require_resolution"), frozenset(_VALID_REQUIRE_RESOLUTION)),
    (("mcp", "self_defined"), frozenset(_VALID_SELF_DEFINED)),
    (("manifest", "scripts"), frozenset(_VALID_SCRIPTS)),
    (("unmanaged_files", "action"), frozenset(_VALID_UNMANAGED_ACTION)),
    (("security", "audit", "on_install"), frozenset(_VALID_AUDIT_ON_INSTALL)),
)
_BOOL_FIELDS: tuple[tuple[str, ...], ...] = (
    ("schema_required",),
    ("dependencies", "require_pinned_constraint"),
    ("mcp", "trust_transitive"),
    ("mcp", "require_pinned_version"),
    ("compilation", "source_attribution"),
    ("manifest", "require_explicit_includes"),
    ("manifest", "require_explicit_targets"),
    ("registry_source", "allow_non_registry"),
    ("security", "audit", "fail_on_drift"),
    ("security", "integrity", "require_hashes"),
    ("bin_deploy", "deny_all"),
    ("executables", "deny_all"),
)
_STR_FIELDS: tuple[tuple[str, ...], ...] = (
    ("name",),
    ("extends",),
    ("compilation", "target", "enforce"),
    ("compilation", "strategy", "enforce"),
)
_POSITIVE_INT_FIELDS: tuple[tuple[str, ...], ...] = (
    ("cache", "ttl"),
    ("dependencies", "max_depth"),
)
_STR_LIST_FIELDS: dict[tuple[str, ...], str] = {
    ("dependencies", "allow"): "a YAML list of package patterns",
    ("dependencies", "deny"): "a YAML list of package patterns",
    ("dependencies", "require"): "a YAML list of package patterns",
    ("mcp", "allow"): "a YAML list of server patterns",
    ("mcp", "deny"): "a YAML list of server patterns",
    ("mcp", "transport", "allow"): "a YAML list of transport names",
    # Fail closed: a malformed allow-list must not read as "no opinion".
    ("mcp", "registry", "allow"): "a YAML list of registry URLs",
    ("compilation", "target", "allow"): "a YAML list of target names",
    ("manifest", "required_fields"): "a YAML list of field names",
    ("manifest", "content_types", "allow"): "a YAML list of content types",
    ("unmanaged_files", "directories"): "a YAML list of directories",
    ("unmanaged_files", "exclude"): "a YAML list of path globs",
    ("registry_source", "require"): "a YAML list of package patterns",
    # Fail closed: a malformed allow-list must not read as "no opinion".
    ("marketplace", "allow"): "a YAML list of origin patterns",
    ("security", "audit", "external"): "a YAML list of scanner names",
    ("bin_deploy", "deny"): "a YAML list of package strings",
    ("executables", "deny"): "a YAML list of package strings",
    ("executables", "require"): "a YAML list of package strings",
    ("executables", "recommend"): "a YAML list of package strings",
    ("executables", "enforce"): "a YAML list of package strings",
}
_UNMANAGED_FILES_SHAPE_HINT = (
    "; use a block, for example:\n"
    "  unmanaged_files:\n"
    "    action: deny\n"
    "    directories:\n"
    "      - .github/instructions"
)
_MISSING = object()

# The keys each known policy block reads (#6638). Any other key in a known
# block is unknown: one warning names it, as for an unknown top-level key
# (req-pl-009); vendor-extension keys stay silent.
_KNOWN_NESTED_KEYS: dict[tuple[str, ...], frozenset[str]] = {
    ("cache",): frozenset({"ttl"}),
    ("dependencies",): frozenset(
        {"allow", "deny", "require", "require_resolution", "max_depth", "require_pinned_constraint"}
    ),
    ("mcp",): _KNOWN_MCP_KEYS,
    ("mcp", "transport"): frozenset({"allow"}),
    ("mcp", "registry"): frozenset({"allow"}),
    ("compilation",): frozenset({"target", "strategy", "source_attribution"}),
    ("compilation", "target"): frozenset({"allow", "enforce"}),
    ("compilation", "strategy"): frozenset({"enforce"}),
    ("manifest",): frozenset(
        {
            "required_fields",
            "scripts",
            "content_types",
            "require_explicit_includes",
            "require_explicit_targets",
        }
    ),
    ("manifest", "content_types"): frozenset({"allow"}),
    ("unmanaged_files",): frozenset({"action", "directories", "exclude"}),
    ("registry_source",): frozenset({"require", "allow_non_registry"}),
    ("marketplace",): frozenset({"allow"}),
    ("security",): frozenset({"audit", "integrity"}),
    ("security", "audit"): frozenset({"on_install", "external", "scanners", "fail_on_drift"}),
    ("security", "integrity"): frozenset({"require_hashes"}),
    ("bin_deploy",): frozenset({"deny_all", "deny"}),
    ("executables",): frozenset({"deny_all", "deny", "require", "recommend", "enforce"}),
}


def _unknown_nested_keys(data: dict) -> list[str]:
    """Dotted paths of keys a known block does not read, vendor extensions excluded."""
    unknown: list[str] = []
    for path, known in _KNOWN_NESTED_KEYS.items():
        block = _field(data, path)
        if not isinstance(block, dict):
            continue
        for key in block:
            if key not in known and not is_extension_key(key):
                unknown.append(".".join((*path, printable_ascii_text(str(key)))))
    scanners = _field(data, ("security", "audit", "scanners"))
    if isinstance(scanners, dict):
        for name, block in scanners.items():
            if not isinstance(block, dict) or is_extension_key(name):
                continue
            for key in block:
                if key != "allow_args" and not is_extension_key(key):
                    shown = ".".join(printable_ascii_text(str(part)) for part in (name, key))
                    unknown.append(f"security.audit.scanners.{shown}")
    return sorted(unknown)


def _unknown_scanner_names(data: dict) -> list[str]:
    """Scanner names the registry does not know; a warning owner already reports them."""
    from ..security.external.registry import SUPPORTED_SCANNERS

    scanners = _field(data, ("security", "audit", "scanners"))
    if not isinstance(scanners, dict):
        return []
    return sorted(
        f"security.audit.scanners.{printable_ascii_text(str(name))}"
        for name in scanners
        if name not in SUPPORTED_SCANNERS and not is_extension_key(name)
    )


def _field(data: dict, path: tuple[str, ...]) -> Any:
    """Return the value at *path*, or ``_MISSING`` when absent or under a non-mapping."""
    node: Any = data
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return _MISSING
        node = node[key]
    return node


def _set_field(data: dict, path: tuple[str, ...], value: Any) -> None:
    node = data
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value


def _type_name(value: Any) -> str:
    return type(value).__name__


def _check_mappings(data: dict, errors: list[str]) -> None:
    for path in _MAPPING_FIELDS:
        value = _field(data, path)
        if value is _MISSING or value is None or isinstance(value, dict):
            continue
        name = ".".join(path)
        if path == ("unmanaged_files",):
            errors.append(
                f"unmanaged_files must be a YAML mapping (got {_type_name(value)} {value!r})"
                + _UNMANAGED_FILES_SHAPE_HINT
            )
        else:
            errors.append(f"{name} must be a YAML mapping")


def _check_enums(data: dict, errors: list[str]) -> None:
    """Membership runs only on a string, so a list or mapping never reaches ``in``."""
    for path, valid in _ENUM_FIELDS:
        value = _field(data, path)
        if value is _MISSING or value is None:
            continue
        if isinstance(value, bool):
            # YAML 1.1 reads off/on as booleans; map them back to strings.
            value = _YAML_BOOL_COERCE[value]
            _set_field(data, path, value)
        if not isinstance(value, str) or value not in valid:
            errors.append(f"{'.'.join(path)} must be one of {sorted(valid)}, got '{value}'")


def _check_scalars(data: dict, errors: list[str]) -> None:
    for path in _BOOL_FIELDS:
        value = _field(data, path)
        if value is not _MISSING and value is not None and not isinstance(value, bool):
            errors.append(f"{'.'.join(path)} must be a boolean, got '{value}'")
    for path in _STR_FIELDS:
        value = _field(data, path)
        if value is not _MISSING and value is not None and not isinstance(value, str):
            errors.append(f"{'.'.join(path)} must be a string (got {_type_name(value)})")
    version = data.get("version")
    if version is not None and (
        isinstance(version, bool) or not isinstance(version, (str, int, float))
    ):
        errors.append(f"version must be a string (got {_type_name(version)})")
    for path in _POSITIVE_INT_FIELDS:
        value = _field(data, path)
        if value is _MISSING or value is None:
            continue
        name = ".".join(path)
        if not isinstance(value, int) or isinstance(value, bool):
            errors.append(f"{name} must be a positive integer, got '{value}'")
        elif value <= 0:
            errors.append(f"{name} must be a positive integer, got {value}")


def _check_str_lists(data: dict, errors: list[str]) -> None:
    for path, shape in _STR_LIST_FIELDS.items():
        value = _field(data, path)
        if value is _MISSING or value is None:
            continue
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            errors.append(f"{'.'.join(path)} must be {shape} (got {_type_name(value)})")


def validate_policy(data: dict) -> tuple[list[str], list[str]]:
    """Validate a raw dict against the policy schema.

    Returns (errors, warnings) where each is a list of strings. Every field
    is type-checked first; a wrongly typed field is an error, never a crash.
    """
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(data, dict):
        errors.append("Policy must be a YAML mapping")
        return errors, warnings

    # Unknown top-level keys (warn, don't fail). Vendor-extension keys are
    # ignored, never interpreted, and do not warn (req-pl-009).
    unknown = {key for key in data if not is_extension_key(key)} - _KNOWN_TOP_LEVEL_KEYS
    for key in sorted(printable_ascii_text(str(key)) for key in unknown):
        warnings.append(f"Unknown top-level policy key: '{key}'")
    for path in _unknown_nested_keys(data):
        warnings.append(f"Unknown policy key: '{path}' ({_ignored_hint(path)})")

    if "schema_required" in data and data.get("$schema") is None:
        errors.append("schema_required needs $schema naming the policy schema it requires")
    if "schema_required" in data and data["schema_required"] is None:
        errors.append("schema_required must be a boolean, got None")
    _check_mappings(data, errors)
    _check_enums(data, errors)
    _check_scalars(data, errors)
    _check_str_lists(data, errors)

    mcp = data.get("mcp")
    if isinstance(mcp, dict):
        _warn_unknown_mcp_transports(mcp.get("transport"), warnings)
        _check_mcp_registry_urls(mcp.get("registry"), errors)
    audit = _field(data, ("security", "audit"))
    if isinstance(audit, dict):
        _validate_scanners(audit.get("scanners"), errors, warnings)

    # executables (issue #1873, Gap A): org grant/deny trust block.
    _validate_executables(data, warnings)

    return errors, warnings


def _validate_executables(data: dict, warnings: list[str]) -> None:
    """Warn on deprecated ``bin_deploy`` and the inert ``executables.enforce``."""
    if data.get("bin_deploy") is not None:
        warnings.append(deprecation_message("policy-bin-deploy"))

    execs = data.get("executables")
    if isinstance(execs, dict) and execs.get("enforce"):
        warnings.append(
            "executables.enforce is accepted but INERT in v1: it degrades to "
            "'recommend' (no force-execute; a user deny still overrides). "
            "Full mandate ships in v2."
        )


def _build_policy(data: dict) -> ApmPolicy:
    """Build an ApmPolicy from a validated dict."""
    if not data:
        return _with_authorship(ApmPolicy(), {})

    from ..core.target_detection import (
        canonical_policy_target_name,
        canonical_policy_target_names,
    )

    cache_data = data.get("cache") or {}
    cache = PolicyCache(
        ttl=cache_data.get("ttl", PolicyCache.ttl),
    )

    _raw_deps = data.get("dependencies")
    deps_data = _raw_deps if isinstance(_raw_deps, dict) else {}
    _deps_absent = _raw_deps is None
    dependencies = DependencyPolicy(
        allow=_parse_allow(deps_data.get("allow")),
        deny=None
        if (_deps_absent or "deny" not in deps_data or deps_data["deny"] is None)
        else _parse_tuple(deps_data["deny"]),
        require=None
        if (_deps_absent or "require" not in deps_data or deps_data["require"] is None)
        else _parse_tuple(deps_data["require"]),
        require_resolution=deps_data.get("require_resolution", DependencyPolicy.require_resolution),
        max_depth=deps_data.get("max_depth", DependencyPolicy.max_depth),
        require_pinned_constraint=bool(
            deps_data.get("require_pinned_constraint", DependencyPolicy.require_pinned_constraint)
        ),
    )

    mcp_data = data.get("mcp") or {}
    transport_data = mcp_data.get("transport") or {}
    registry_data = mcp_data.get("registry") or {}
    mcp = McpPolicy(
        allow=_parse_allow(mcp_data.get("allow")),
        deny=_parse_tuple(mcp_data.get("deny")),
        transport=McpTransportPolicy(
            allow=_parse_transport_allow(transport_data.get("allow")),
        ),
        registry=McpRegistryPolicy(
            allow=_parse_registry_allow(registry_data.get("allow")),
        ),
        self_defined=mcp_data.get("self_defined", McpPolicy.self_defined),
        trust_transitive=mcp_data.get("trust_transitive", McpPolicy.trust_transitive),
        require_pinned_version=bool(
            mcp_data.get("require_pinned_version", McpPolicy.require_pinned_version)
        ),
    )

    comp_data = data.get("compilation") or {}
    target_data = comp_data.get("target") or {}  # architecture-authority-exempt: policy-schema
    strategy_data = comp_data.get("strategy") or {}
    compilation = CompilationPolicy(
        target=CompilationTargetPolicy(
            allow=canonical_policy_target_names(_parse_allow(target_data.get("allow"))),
            enforce=canonical_policy_target_name(target_data.get("enforce")),
        ),
        strategy=CompilationStrategyPolicy(
            enforce=strategy_data.get("enforce"),
        ),
        source_attribution=comp_data.get(
            "source_attribution", CompilationPolicy.source_attribution
        ),
    )

    manifest_data = data.get("manifest") or {}
    manifest = ManifestPolicy(
        required_fields=_parse_tuple(manifest_data.get("required_fields")),
        scripts=manifest_data.get("scripts", ManifestPolicy.scripts),
        content_types=manifest_data.get("content_types"),
        require_explicit_includes=bool(manifest_data.get("require_explicit_includes", False)),
        require_explicit_targets=bool(manifest_data.get("require_explicit_targets", False)),
    )

    raw_uf = data.get("unmanaged_files")
    if raw_uf is None:
        unmanaged_files = UnmanagedFilesPolicy(action=None, directories=None)
    else:
        uf_data = raw_uf
        action = uf_data.get("action")
        directories = (
            None
            if ("directories" not in uf_data or uf_data["directories"] is None)
            else _parse_tuple(uf_data["directories"])
        )
        exclude = (
            None
            if ("exclude" not in uf_data or uf_data["exclude"] is None)
            else _parse_tuple(uf_data["exclude"])
        )
        unmanaged_files = UnmanagedFilesPolicy(
            action=action, directories=directories, exclude=exclude
        )

    reg_data = data.get("registry_source") or {}
    registry_source = RegistrySourcePolicy(
        require=_parse_tuple(reg_data.get("require")),
        allow_non_registry=bool(reg_data.get("allow_non_registry", True)),
    )

    marketplace = MarketplacePolicy(
        allow=_parse_allow((data.get("marketplace") or {}).get("allow"))
    )

    sec_data = data.get("security") or {}
    raw_audit = sec_data.get("audit")
    audit_data = raw_audit if isinstance(raw_audit, dict) else {}
    on_install = audit_data.get("on_install")
    if isinstance(on_install, bool):
        on_install = _YAML_BOOL_COERCE.get(on_install, str(on_install))
    raw_integrity = sec_data.get("integrity")
    integrity_data = raw_integrity if isinstance(raw_integrity, dict) else {}
    security = SecurityPolicy(
        audit=AuditPolicy(
            on_install=on_install,
            external=None
            if "external" not in audit_data or audit_data["external"] is None
            else _parse_tuple(audit_data["external"]),
            scanners=_parse_scanners(audit_data.get("scanners")),
            fail_on_drift=bool(audit_data.get("fail_on_drift", False)),
        ),
        integrity=IntegrityPolicy(
            require_hashes=bool(integrity_data.get("require_hashes", False)),
        ),
    )

    bd_data = data.get("bin_deploy") or {}
    bin_deploy = BinDeployPolicy(
        deny_all=bool(bd_data.get("deny_all", False)),
        deny=_parse_tuple(bd_data.get("deny")) if bd_data.get("deny") is not None else (),
    )

    ex_data = data.get("executables") or {}
    executables = ExecutablesPolicy(
        deny_all=bool(ex_data.get("deny_all", False)),
        deny=_parse_tuple(ex_data.get("deny")) if ex_data.get("deny") is not None else (),
        require=_parse_tuple(ex_data.get("require")) if ex_data.get("require") is not None else (),
        recommend=_parse_tuple(ex_data.get("recommend"))
        if ex_data.get("recommend") is not None
        else (),
        enforce=_parse_tuple(ex_data.get("enforce")) if ex_data.get("enforce") is not None else (),
    )

    policy = ApmPolicy(
        name=data.get("name", "") or "",
        version=data.get("version", "") or "",
        extends=data.get("extends"),
        enforcement=data.get("enforcement", ApmPolicy.enforcement),
        fetch_failure=data.get("fetch_failure", ApmPolicy.fetch_failure),
        cache=cache,
        dependencies=dependencies,
        mcp=mcp,
        compilation=compilation,
        manifest=manifest,
        unmanaged_files=unmanaged_files,
        registry_source=registry_source,
        marketplace=marketplace,
        security=security,
        bin_deploy=bin_deploy,
        executables=executables,
    )
    return _with_authorship(policy, data)


# Private, parser-owned record of the fields one document authored (#6000).
# Deliberately not a dataclass field: merge, cache serialization and equality
# never see it, and any rebuilt policy (merge, ``dataclasses.replace``) drops it.
_AUTHORED_ATTR = "_apm_authored_paths"


def _with_authorship(policy: ApmPolicy, data: dict) -> ApmPolicy:
    object.__setattr__(policy, _AUTHORED_ATTR, _authored_paths(data))
    return policy


def authored_paths(policy: ApmPolicy | None) -> frozenset[str] | None:
    """Dotted field paths *policy*'s own document set; ``None`` when unproven.

    Only a policy this parser built from a document carries them; a merged,
    rebuilt or :func:`forget_authorship` policy does not.
    """
    return getattr(policy, _AUTHORED_ATTR, None)


def forget_authorship(policy: ApmPolicy) -> ApmPolicy:
    """Drop the record for a policy parsed from canonical (fully spelled-out) YAML."""
    object.__setattr__(policy, _AUTHORED_ATTR, None)
    return policy


def _authored_paths(data: dict, prefix: str = "") -> frozenset[str]:
    """Dotted paths of every non-null field *data* sets (policy attribution, #6000)."""
    paths: set[str] = set()
    for key, value in data.items():
        # A literal dotted key (``mcp.self_defined: deny`` at top level) is an
        # ignored field; it must never impersonate the nested schema path.
        # ``$schema`` names the contract, never a rule (#6626).
        if value is None or not isinstance(key, str) or "." in key or key == "$schema":
            continue
        path = f"{prefix}{key}"
        paths.add(path)
        if isinstance(value, dict):
            paths |= _authored_paths(value, f"{path}.")
    return frozenset(paths)


def _looks_like_yaml_content(source: str) -> bool:
    """Return True when a string is more likely inline YAML than a file path.

    This avoids probing the filesystem for large YAML payloads, which can raise
    platform-specific path errors such as ENAMETOOLONG on macOS.
    """
    stripped = source.lstrip()

    if "\n" in source or "\r" in source:
        return True

    if stripped.startswith(("{", "[", "---", "- ")):
        return True

    first_line = stripped.splitlines()[0] if stripped else ""
    return ": " in first_line or first_line.endswith(":")


def load_policy(source: str | Path) -> tuple[ApmPolicy, list[str]]:
    """Load and validate an apm-policy.yml from a file path or YAML string.

    Returns (policy, warnings). Raises PolicyValidationError on invalid input.
    """
    raw: str

    if isinstance(source, Path):
        raw = source.read_text(encoding="utf-8") if source.is_file() else str(source)
    elif _looks_like_yaml_content(source):
        raw = source
    else:
        path = Path(source)
        try:
            is_file = path.is_file()
        except OSError as exc:
            if exc.errno == errno.ENAMETOOLONG:
                is_file = False
            else:
                raise

        if is_file:  # noqa: SIM108
            raw = path.read_text(encoding="utf-8")
        else:
            raw = source
    return load_policy_text(raw)


def load_policy_text(raw: str) -> tuple[ApmPolicy, list[str]]:
    """Load and validate policy YAML *text*: never read as a path, so bytes a caller
    already checked (the admin chain, #6724 R3) are the only bytes parsed."""
    try:
        data = load_yaml_str(raw)
    except yaml.YAMLError as exc:
        raise PolicyValidationError([f"YAML parse error: {exc}"]) from exc

    if data is None:
        data = {}

    if not isinstance(data, dict):
        raise PolicyValidationError(["Policy must be a YAML mapping"])

    pin_warnings: list[str] = []
    pinned = _check_schema_pin(data, pin_warnings)
    errors, warnings = validate_policy(data)
    warnings.extend(pin_warnings)
    # Strict reading first: an unknown key under a required minor always blocks.
    _check_required_reading(data, pinned)
    if errors:
        raise PolicyValidationError(errors, warnings)

    try:
        policy = _build_policy(data)
        required = data.get("schema_required") is True
        return with_policy_contract(policy, data.get("$schema"), required), warnings
    except (TypeError, AttributeError, ValueError) as exc:
        # A shape validate_policy did not foresee is still a malformed policy.
        raise PolicyValidationError([f"Policy has an invalid field: {exc}"], warnings) from exc


def _parse_allow(val: Any) -> tuple[str, ...] | None:
    """Parse an allow-list field.

    * Key absent (``val is None``) -> ``None`` ("no opinion").
    * Key present with a list      -> ``tuple(...)`` (may be empty).
    """
    if val is None:
        return None
    if isinstance(val, list):
        return tuple(val)
    return None


def _parse_transport_allow(val: Any) -> tuple[str, ...] | None:
    """Parse ``mcp.transport.allow`` into canonical transport names, once.

    ``http`` folds into ``streamable-http`` so every consumer (inheritance,
    checks, status) compares canonical names only.
    """
    allow = _parse_allow(val)
    if allow is None:
        return None
    return canonical_transport_names(str(item) for item in allow)


def _parse_registry_allow(val: Any) -> tuple[str, ...] | None:
    """Parse ``mcp.registry.allow`` into canonical registry base URLs, once.

    Entries are compared by exact equality after the same normalization an
    install applies to the registry it resolves, so inheritance, checks and
    status all see one spelling per registry. Invalid entries were already
    rejected by validation.
    """
    from .mcp_registry_allow import canonical_registry_url

    allow = _parse_allow(val)
    if allow is None:
        return None
    canonical = (canonical_registry_url(str(item)) for item in allow)
    return tuple(dict.fromkeys(url for url in canonical if url is not None))


def _check_mcp_registry_urls(registry: Any, errors: list[str]) -> None:
    """Reject ``mcp.registry.allow`` entries that cannot name a registry base URL."""
    from .mcp_registry_allow import registry_url_problem

    if not isinstance(registry, dict) or not isinstance(registry.get("allow"), list):
        return
    for position, item in enumerate(registry["allow"], start=1):
        problem = registry_url_problem(item)
        if problem is not None:
            errors.append(f"mcp.registry.allow: entry {position} {problem}")


def _ignored_hint(path: str) -> str:
    """``ignored``, plus the closest key the block reads (a typo like
    ``mcp.require_pinned_versions`` would otherwise leave its rule silently off, #5542)."""
    from difflib import get_close_matches

    parent, _, key = path.rpartition(".")
    known = _KNOWN_NESTED_KEYS.get(tuple(parent.split(".")), frozenset())
    close = get_close_matches(key, sorted(known), n=1, cutoff=0.6)
    return f"ignored; did you mean '{parent}.{close[0]}'?" if close else "ignored"


def _warn_unknown_mcp_transports(transport: Any, warnings: list[str]) -> None:
    """Warn on ``mcp.transport.allow`` entries that can never match."""
    if not isinstance(transport, dict) or not isinstance(transport.get("allow"), list):
        return
    for name in canonical_transport_names(str(item) for item in transport["allow"]):
        if name not in POLICY_TRANSPORTS:
            warnings.append(
                f"mcp.transport.allow: unknown transport '{name}' never matches; "
                f"use {', '.join(POLICY_TRANSPORTS)} (http is an alias of streamable-http)"
            )


def _parse_tuple(val: Any) -> tuple[str, ...]:
    """Parse a deny/require/directories field into a tuple."""
    if isinstance(val, list):
        return tuple(val)
    return ()


def _validate_scanners(scanners: Any, errors: list[str], warnings: list[str]) -> None:
    """Validate the optional ``security.audit.scanners`` governance mapping.

    Restrict-only: each scanner block may carry ``allow_args`` (bool). Unknown
    scanner names are a warning (forward-compat), not a hard error.
    """
    if scanners is None:
        return
    if not isinstance(scanners, dict):
        errors.append("security.audit.scanners must be a YAML mapping")
        return
    from ..security.external.registry import SUPPORTED_SCANNERS

    for name, block in scanners.items():
        if not isinstance(name, str):
            errors.append(
                f"security.audit.scanners keys must be strings (got {type(name).__name__})"
            )
            continue
        if name not in SUPPORTED_SCANNERS:
            warnings.append(
                f"security.audit.scanners: unknown scanner '{name}' "
                f"(supported: {', '.join(SUPPORTED_SCANNERS)})"
            )
        if block is None:
            continue
        if not isinstance(block, dict):
            errors.append(f"security.audit.scanners.{name} must be a YAML mapping")
            continue
        allow_args = block.get("allow_args")
        if allow_args is not None and not isinstance(allow_args, bool):
            errors.append(
                f"security.audit.scanners.{name}.allow_args must be a boolean, got '{allow_args}'"
            )


def _parse_scanners(scanners: Any) -> tuple[tuple[str, ScannerGovernance], ...] | None:
    """Build the ``AuditPolicy.scanners`` tuple-of-pairs from validated data."""
    if not isinstance(scanners, dict) or not scanners:
        return None
    pairs: list[tuple[str, ScannerGovernance]] = []
    for name, block in scanners.items():
        block_data = block if isinstance(block, dict) else {}
        allow_args = block_data.get("allow_args")
        pairs.append(
            (
                str(name),
                ScannerGovernance(allow_args=allow_args if isinstance(allow_args, bool) else None),
            )
        )
    return tuple(pairs)
