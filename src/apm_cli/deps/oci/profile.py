"""Agent Package Spec profile validation for the OCI source (#6989 step 3).

Implements the read side of the Agent Package Specification
(github.com/NVIDIA/agent-package-spec, ``spec/agent-package.md``):

- Section 6: the OCI manifest profile (one config, one content layer, the
  skill and plugin media types) -- :func:`parse_manifest`.
- Section 8: the common Package Config ``agent.package/v1`` --
  :func:`validate_config`.
- Section 12: in-memory, bounded verification of the payload layer against
  the config inventory and the payload specification --
  :func:`extract_payload`.

No network, no filesystem. Archive safety reuses :mod:`apm_cli.utils.archive`
(bounded gzip stream, member path checks, duplicate and case-fold claims); the
in-memory read, the ``payload/`` rule and the ratio cap are local. Every
refusal raises :class:`~apm_cli.deps.oci.outcomes.OciError`.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import tarfile
import zlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit

from apm_cli.deps.oci.outcomes import OciError, OciOutcome
from apm_cli.utils.archive import (
    ArchiveError,
    _bounded_members,
    _check_archive_member,
    _MemberClaims,
    open_tar_gz,
    portable_name_problem,
)

OCI_MANIFEST_MEDIA_TYPE = "application/vnd.oci.image.manifest.v1+json"
SCHEMA_VERSION = "agent.package/v1"
PAYLOAD_ROOT = "payload"
KIND_SKILL = "agent-skill"
KIND_PLUGIN = "agent-plugin"

# Media-type namespaces accepted for the profile. The first is the APS
# provisional namespace; the second is the expected CNCF home (APS open
# question 1). Moving namespaces is a one-line change here.
MEDIA_TYPE_NAMESPACES = ("application/vnd.agentpackage", "application/vnd.cncf.agent")

_PROFILE_SUFFIXES = {
    KIND_SKILL: ("skill.v1", "skill.payload.v1.tar+gzip"),
    KIND_PLUGIN: ("plugin.v1", "plugin.payload.v1.tar+gzip"),
}


@dataclass(frozen=True)
class MediaProfile:
    """One row of the Section 6 profile table."""

    artifact_type: str
    config_media_type: str
    layer_media_type: str
    kind: str


def _build_profiles() -> Mapping[str, MediaProfile]:
    table: dict[str, MediaProfile] = {}
    for namespace in MEDIA_TYPE_NAMESPACES:
        for kind, (artifact_suffix, layer_suffix) in _PROFILE_SUFFIXES.items():
            artifact_type = f"{namespace}.{artifact_suffix}"
            table[artifact_type] = MediaProfile(
                artifact_type=artifact_type,
                config_media_type=f"{namespace}.config.v1+json",
                layer_media_type=f"{namespace}.{layer_suffix}",
                kind=kind,
            )
    return MappingProxyType(table)


PROFILES: Mapping[str, MediaProfile] = _build_profiles()

_SHA256_DIGEST_RE = re.compile(r"^sha256:[a-f0-9]{64}$")
_URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*$")
_SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_SKILL_NAME_MAX = 64
_EXECUTABLE_BITS = 0o111
# OCI manifest annotations a config annotation must not redefine (APS 7, 8.4).
_RESERVED_ANNOTATION_PREFIX = "org.opencontainers.image."


@dataclass(frozen=True)
class Descriptor:
    """Minimal OCI content descriptor (mirrors the client.py shape)."""

    media_type: str
    digest: str
    size: int
    artifact_type: str | None = None
    annotations: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class PayloadLimits:
    """Resource caps for one payload layer (APS 12; APS open question 5)."""

    max_uncompressed_bytes: int = 64 * 1024 * 1024
    max_entries: int = 10_000
    max_compression_ratio: int = 100


DEFAULT_LIMITS = PayloadLimits()


@dataclass(frozen=True)
class ApsArtifact:
    """A verified skill or plugin payload, held in memory."""

    kind: str
    payload_id: str
    spec: str
    spec_version: str
    files: dict[str, bytes]
    executable: frozenset[str]
    config: dict
    manifest: dict


PayloadValidator = Callable[[ApsArtifact], None]


def _profile_invalid(detail: str) -> OciError:
    return OciError(OciOutcome.PROFILE_INVALID, detail)


def _unsafe(detail: str) -> OciError:
    return OciError(OciOutcome.UNSAFE_ARCHIVE, detail)


class PayloadSpecRegistry:
    """Maps a trusted ``(payload.spec, payload.specVersion)`` pair to a validator.

    The installer never fetches a validator from the package-supplied URI
    (APS 12); only pairs registered here are accepted, every other pair is
    refused with ``PROFILE_INVALID``. Each entry also names the payload kinds
    it governs, so a Skill specification cannot validate a Plugin payload.

    Open question (APS section 16, question 6): how an interoperability
    profile identifies and pins a revision of an unversioned payload
    specification such as Agent Skills is not settled. Agent Skills publishes
    no numbered version; the APS example labels it ``unversioned`` and the
    NVIDIA NGC artifacts label it ``1.0``. Until the group pins a revision,
    the default registry accepts both labels as aliases for one rule set.
    """

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], tuple[frozenset[str], PayloadValidator]] = {}

    def register(
        self,
        spec_uri: str,
        versions: frozenset[str] | set[str],
        *,
        kinds: frozenset[str] | set[str],
        validator: PayloadValidator,
    ) -> None:
        """Trust *validator* for every version of *spec_uri* in *versions*."""
        for version in versions:
            self._entries[(spec_uri, version)] = (frozenset(kinds), validator)

    def lookup(self, spec_uri: str, spec_version: str, kind: str) -> PayloadValidator:
        """Return the validator for the pair, or raise ``PROFILE_INVALID``."""
        entry = self._entries.get((spec_uri, spec_version))
        if entry is None:
            raise _profile_invalid(
                f"unsupported payload specification {spec_uri!r} version {spec_version!r}"
            )
        kinds, validator = entry
        if kind not in kinds:
            raise _profile_invalid(
                f"payload specification {spec_uri!r} does not govern {kind!r} payloads"
            )
        return validator


AGENT_SKILLS_SPEC = "https://agentskills.io/specification"
AGENT_SKILLS_VERSIONS = frozenset({"1.0", "unversioned"})


def _frontmatter_name(text: str) -> str | None:
    """Return the top-level ``name`` of a YAML frontmatter block, or None.

    Stdlib only: reads plain or quoted single-line scalars, which is the form
    Agent Skills names take (lowercase letters, digits and hyphens).
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() in ("---", "..."):
            return None
        key, sep, value = line.partition(":")
        if sep and key == "name":
            value = value.split(" #", 1)[0].strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            return value
    return None


def validate_agent_skill(artifact: ApsArtifact) -> None:
    """Agent Skills rules: ``SKILL.md`` frontmatter ``name`` equals ``payload.id``."""
    payload_id = artifact.payload_id
    if len(payload_id) > _SKILL_NAME_MAX or not _SKILL_NAME_RE.match(payload_id):
        raise _profile_invalid(
            f"skill id {payload_id!r} is not an Agent Skills name "
            "(lowercase letters, digits and single hyphens, at most 64 characters)"
        )
    skill_md = artifact.files.get("SKILL.md")
    if skill_md is None:
        raise _profile_invalid("skill payload has no SKILL.md at its root")
    try:
        text = skill_md.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _profile_invalid("SKILL.md is not valid UTF-8") from exc
    name = _frontmatter_name(text)
    if name is None:
        raise _profile_invalid("SKILL.md has no frontmatter name")
    if name != payload_id:
        raise _profile_invalid(f"SKILL.md name {name!r} does not match payload.id {payload_id!r}")


def default_registry() -> PayloadSpecRegistry:
    """Return a registry trusting only the shipped payload specifications."""
    registry = PayloadSpecRegistry()
    registry.register(
        AGENT_SKILLS_SPEC,
        AGENT_SKILLS_VERSIONS,
        kinds={KIND_SKILL},
        validator=validate_agent_skill,
    )
    return registry


DEFAULT_REGISTRY = default_registry()


def _no_duplicate_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise _profile_invalid(f"duplicate JSON member {key!r}")
        obj[key] = value
    return obj


def _reject_constant(token: str) -> Any:
    raise _profile_invalid(f"non-standard JSON constant {token}")


def _load_json_object(raw: bytes, what: str) -> dict[str, Any]:
    """Parse UTF-8 JSON, refusing duplicate members and NaN/Infinity."""
    try:
        text = raw.decode("utf-8")
        value = json.loads(
            text, object_pairs_hook=_no_duplicate_members, parse_constant=_reject_constant
        )
    except (ValueError, RecursionError) as exc:
        raise _profile_invalid(f"{what} is not valid UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise _profile_invalid(f"{what} is not a JSON object")
    return value


def _string_map(value: Any, what: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(isinstance(v, str) for v in value.values()):
        raise _profile_invalid(f"{what} must be an object of strings")
    return dict(value)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_descriptor(value: Any, what: str) -> Descriptor:
    if not isinstance(value, dict):
        raise _profile_invalid(f"{what} descriptor is not an object")
    media_type = value.get("mediaType")
    digest = value.get("digest")
    size = value.get("size")
    if not isinstance(media_type, str) or not media_type:
        raise OciError(OciOutcome.MEDIA_TYPE_REJECTED, f"{what} descriptor has no mediaType")
    if not isinstance(digest, str) or not _SHA256_DIGEST_RE.match(digest):
        raise _profile_invalid(f"{what} descriptor digest is not sha256:<64 lowercase hex>")
    if not _is_int(size) or size < 0:
        raise _profile_invalid(f"{what} descriptor size is not a non-negative integer")
    artifact_type = value.get("artifactType")
    if artifact_type is not None and not isinstance(artifact_type, str):
        raise _profile_invalid(f"{what} descriptor artifactType is not a string")
    annotations = _string_map(value.get("annotations"), f"{what} annotations")
    return Descriptor(media_type, digest, size, artifact_type, annotations)


def profile_for(manifest: Mapping[str, Any]) -> MediaProfile:
    """Return the profile row for *manifest*'s ``artifactType``."""
    artifact_type = manifest.get("artifactType")
    profile = PROFILES.get(artifact_type) if isinstance(artifact_type, str) else None
    if profile is None:
        raise OciError(
            OciOutcome.MEDIA_TYPE_REJECTED,
            f"artifactType {artifact_type!r} is not an agent skill or plugin profile",
        )
    return profile


def parse_manifest(manifest_bytes: bytes) -> tuple[dict[str, Any], Descriptor, Descriptor]:
    """Check the APS Section 6 profile; return (manifest, config, layer).

    Digest and size verification of the manifest and blobs belong to the
    client; this checks structure and media types only.
    """
    manifest = _load_json_object(manifest_bytes, "manifest")
    if not _is_int(manifest.get("schemaVersion")) or manifest["schemaVersion"] != 2:
        raise _profile_invalid("manifest schemaVersion must be 2")
    if manifest.get("mediaType") != OCI_MANIFEST_MEDIA_TYPE:
        raise OciError(
            OciOutcome.MEDIA_TYPE_REJECTED,
            f"manifest mediaType {manifest.get('mediaType')!r} is not {OCI_MANIFEST_MEDIA_TYPE}",
        )
    profile = profile_for(manifest)
    _string_map(manifest.get("annotations"), "manifest annotations")
    config = _parse_descriptor(manifest.get("config"), "config")
    if config.media_type != profile.config_media_type:
        raise OciError(
            OciOutcome.MEDIA_TYPE_REJECTED,
            f"config mediaType {config.media_type!r} is not {profile.config_media_type}",
        )
    layers = manifest.get("layers")
    if not isinstance(layers, list) or len(layers) != 1:
        count = len(layers) if isinstance(layers, list) else 0
        raise OciError(
            OciOutcome.MEDIA_TYPE_REJECTED,
            f"manifest must carry exactly one content layer, found {count}",
        )
    layer = _parse_descriptor(layers[0], "layer")
    if layer.media_type != profile.layer_media_type:
        raise OciError(
            OciOutcome.MEDIA_TYPE_REJECTED,
            f"layer mediaType {layer.media_type!r} is not {profile.layer_media_type}",
        )
    return manifest, config, layer


def _path_problem(path: str, *, is_dir: bool = False) -> str | None:
    """Why *path* breaks the APS 8.3 path rules, or None."""
    if "\\" in path:
        return "a backslash"
    try:
        _check_archive_member(path)
    except ArchiveError as exc:
        return str(exc)
    segments = path.split("/")
    if any(segment in ("", ".") for segment in segments):
        return "an empty or '.' component"
    problem = portable_name_problem(path)
    if problem is not None:
        return problem
    if is_dir and path == PAYLOAD_ROOT:
        return None
    if not path.startswith(f"{PAYLOAD_ROOT}/"):
        return f"a path outside {PAYLOAD_ROOT}/"
    return None


def _nonempty_str(obj: Mapping[str, Any], key: str, what: str) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value:
        raise _profile_invalid(f"{what}.{key} must be a nonempty string")
    return value


def _check_payload(payload: Any, profile: MediaProfile) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise _profile_invalid("payload must be an object")
    for key in ("id", "kind", "spec", "specVersion", "root"):
        _nonempty_str(payload, key, "payload")
    if payload["root"] != PAYLOAD_ROOT:
        raise _profile_invalid(f"payload.root must be {PAYLOAD_ROOT!r}")
    if payload["kind"] != profile.kind:
        raise _profile_invalid(
            f"payload.kind {payload['kind']!r} does not match artifactType "
            f"{profile.artifact_type} ({profile.kind})"
        )
    payload_id = payload["id"]
    if "/" in payload_id or "\\" in payload_id or portable_name_problem(payload_id):
        raise _profile_invalid(f"payload.id {payload_id!r} is not a portable directory name")
    scheme = urlsplit(payload["spec"]).scheme
    if not _URI_SCHEME_RE.match(scheme):
        raise _profile_invalid(f"payload.spec {payload['spec']!r} is not an absolute URI")
    return payload


def _check_files(files: Any) -> None:
    if not isinstance(files, list):
        raise _profile_invalid("files must be an array")
    seen: set[str] = set()
    for index, entry in enumerate(files):
        what = f"files[{index}]"
        if not isinstance(entry, dict):
            raise _profile_invalid(f"{what} must be an object")
        path = _nonempty_str(entry, "path", what)
        digest = _nonempty_str(entry, "digest", what)
        if not _SHA256_DIGEST_RE.match(digest):
            raise _profile_invalid(f"{what}.digest is not sha256:<64 lowercase hex>")
        if "executable" in entry and not isinstance(entry["executable"], bool):
            raise _profile_invalid(f"{what}.executable must be a boolean")
        problem = _path_problem(path)
        if problem is not None:
            raise _profile_invalid(f"{what}.path {path!r} is unsafe: {problem}")
        key = path.casefold()
        if key in seen:
            raise _profile_invalid(f"{what}.path {path!r} is listed twice")
        seen.add(key)


def validate_config(
    config_bytes: bytes,
    manifest: Mapping[str, Any],
    *,
    registry: PayloadSpecRegistry | None = None,
) -> dict[str, Any]:
    """Validate the Package Config (APS 8) against *manifest*; return it.

    Unknown top-level fields are kept and ignored (APS open question 7).
    The ``(payload.spec, payload.specVersion)`` pair must be trusted by
    *registry* so an unsupported payload is refused before its layer is read.
    """
    profile = profile_for(manifest)
    config = _load_json_object(config_bytes, "package config")
    if config.get("schemaVersion") != SCHEMA_VERSION:
        raise _profile_invalid(f"package config schemaVersion must be {SCHEMA_VERSION!r}")
    payload = _check_payload(config.get("payload"), profile)
    _check_files(config.get("files"))
    for key in ("annotations", "extensions"):
        if not isinstance(config.get(key), dict):
            raise _profile_invalid(f"package config {key} must be an object")
    annotations = _string_map(config["annotations"], "package config annotations")
    reserved = sorted(k for k in annotations if k.startswith(_RESERVED_ANNOTATION_PREFIX))
    if reserved:
        raise _profile_invalid(f"package config annotations redefine OCI annotations: {reserved}")
    (registry or DEFAULT_REGISTRY).lookup(payload["spec"], payload["specVersion"], payload["kind"])
    return config


class _LimitHit(Exception):
    """Archive limit raised by the shared archive helpers."""


class _UnsafeHit(Exception):
    """Unsafe member raised by the shared archive helpers."""


def _byte_cap(layer_size: int, limits: PayloadLimits) -> tuple[int, str]:
    ratio_cap = layer_size * limits.max_compression_ratio
    if ratio_cap < limits.max_uncompressed_bytes:
        return ratio_cap, f"compression ratio {limits.max_compression_ratio}:1"
    return limits.max_uncompressed_bytes, f"{limits.max_uncompressed_bytes} uncompressed bytes"


def _check_member_kind(member: tarfile.TarInfo) -> None:
    if member.issym() or member.islnk():
        raise _unsafe(f"payload entry {member.name!r} is a link")
    if not (member.isdir() or member.isreg()):
        raise _unsafe(f"payload entry {member.name!r} is a device, FIFO or special file")
    if member.size < 0:
        raise _unsafe(f"payload entry {member.name!r} has a negative size")


def _read_members(
    tar: tarfile.TarFile, cap: tuple[int, str], limits: PayloadLimits
) -> tuple[dict[str, bytes], set[str]]:
    """Walk *tar* once, refusing unsafe entries; return file bytes and executables."""
    byte_cap, cap_label = cap
    claims = _MemberClaims()
    files: dict[str, bytes] = {}
    executable: set[str] = set()
    total = 0
    for count, member in enumerate(_bounded_members(tar, _LimitHit), start=1):
        if count > limits.max_entries:
            raise OciError(
                OciOutcome.LIMIT_EXCEEDED, f"payload has more than {limits.max_entries} entries"
            )
        _check_member_kind(member)
        problem = _path_problem(member.name, is_dir=member.isdir())
        if problem is not None:
            raise _unsafe(f"payload entry {member.name!r} is unsafe: {problem}")
        claims.claim(member.name, is_dir=member.isdir(), error_type=_UnsafeHit)
        if member.isdir():
            continue
        total += member.size
        if total > byte_cap:
            raise OciError(OciOutcome.LIMIT_EXCEEDED, f"payload exceeds {cap_label}")
        handle = tar.extractfile(member)
        data = handle.read() if handle is not None else b""
        if len(data) != member.size:
            raise _unsafe(f"payload entry {member.name!r} is truncated")
        files[member.name] = data
        if member.mode & _EXECUTABLE_BITS:
            executable.add(member.name)
    return files, executable


def _open_and_read(layer_bytes: bytes, limits: PayloadLimits) -> tuple[dict[str, bytes], set[str]]:
    cap = _byte_cap(len(layer_bytes), limits)
    try:
        with open_tar_gz(
            fileobj=io.BytesIO(layer_bytes), max_uncompressed=cap[0], error_type=_LimitHit
        ) as tar:
            return _read_members(tar, cap, limits)
    except _LimitHit as exc:
        raise OciError(OciOutcome.LIMIT_EXCEEDED, f"payload exceeds {cap[1]}: {exc}") from exc
    except _UnsafeHit as exc:
        raise _unsafe(str(exc)) from exc
    except (tarfile.TarError, OSError, EOFError, zlib.error) as exc:
        raise _unsafe(f"payload layer is not a readable tar+gzip archive: {exc}") from exc


def _verify_inventory(
    config: Mapping[str, Any], files: dict[str, bytes], executable: set[str]
) -> None:
    declared = {entry["path"]: entry for entry in config["files"]}
    missing = sorted(set(declared) - set(files))
    extra = sorted(set(files) - set(declared))
    if missing or extra:
        raise OciError(
            OciOutcome.DIGEST_MISMATCH,
            f"payload inventory differs from config files: missing {missing}, extra {extra}",
        )
    for path, entry in sorted(declared.items()):
        actual = "sha256:" + hashlib.sha256(files[path]).hexdigest()
        if actual != entry["digest"]:
            raise OciError(
                OciOutcome.DIGEST_MISMATCH,
                f"{path} digest {actual} does not match config {entry['digest']}",
            )
        if entry.get("executable", False) != (path in executable):
            raise OciError(
                OciOutcome.DIGEST_MISMATCH, f"{path} executable bit does not match config"
            )


def extract_payload(
    layer_bytes: bytes,
    config: Mapping[str, Any],
    limits: PayloadLimits = DEFAULT_LIMITS,
    *,
    manifest: Mapping[str, Any] | None = None,
    registry: PayloadSpecRegistry | None = None,
) -> ApsArtifact:
    """Read the payload layer in memory, verify it, return the artifact.

    *config* must come from :func:`validate_config`. The layer is gunzipped
    and untarred once through the shared bounded stream; nothing is written.
    Paths in the result are relative to the payload root.
    """
    files, executable = _open_and_read(layer_bytes, limits)
    _verify_inventory(config, files, executable)
    prefix = f"{PAYLOAD_ROOT}/"
    payload = config["payload"]
    artifact = ApsArtifact(
        kind=payload["kind"],
        payload_id=payload["id"],
        spec=payload["spec"],
        spec_version=payload["specVersion"],
        files={path.removeprefix(prefix): data for path, data in sorted(files.items())},
        executable=frozenset(path.removeprefix(prefix) for path in executable),
        config=dict(config),
        manifest=dict(manifest or {}),
    )
    validator = (registry or DEFAULT_REGISTRY).lookup(
        artifact.spec, artifact.spec_version, artifact.kind
    )
    validator(artifact)
    return artifact
