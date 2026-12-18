"""APS skill and plugin profile validation (#6989 step 3).

Agent Package Spec sections 6, 8 and 12: manifest profile, Package Config
schema, and in-memory payload verification. No network: payloads are built
in-test, and the NGC openfold3-nim artifact is a committed fixture.
"""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest

from apm_cli.deps.oci.outcomes import OciError, OciOutcome
from apm_cli.deps.oci.profile import (
    AGENT_SKILLS_SPEC,
    MEDIA_TYPE_NAMESPACES,
    ApsArtifact,
    PayloadLimits,
    PayloadSpecRegistry,
    extract_payload,
    parse_manifest,
    validate_config,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-SPEC-oci-aps-media-profile"),
    pytest.mark.promise("P-SPEC-oci-aps-package-config"),
    pytest.mark.promise("P-SPEC-oci-aps-safe-payload"),
]

NGC = Path(__file__).resolve().parents[3] / "fixtures" / "oci" / "ngc-openfold3-nim"
NGC_DIGESTS = {
    "manifest.json": "00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81",
    "config.json": "08ff535e70168f04b6f5aa081dabd9be6f756c397c225806b5a9d82eaae28f06",
    "payload.tar.gz": "d0a18f6bfdb0150be1173609ab88362ecdcc2bca62f65f8c73bfda0bd7ccf402",
}
NS = MEDIA_TYPE_NAMESPACES[0]
ZERO = "sha256:" + "0" * 64
SKILL_MD = b"---\nname: demo-skill\ndescription: A demo.\n---\n\n# Demo\n"


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _entry(name, data=b"", *, kind=tarfile.REGTYPE, mode=0o644, linkname="", pax=None):
    return {"name": name, "data": data, "kind": kind, "mode": mode, "link": linkname, "pax": pax}


def _tar_gz(entries) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.PAX_FORMAT) as tar:
        for e in entries:
            info = tarfile.TarInfo(e["name"])
            info.type, info.mode, info.linkname = e["kind"], e["mode"], e["link"]
            if e["pax"]:
                info.pax_headers = e["pax"]
            if e["kind"] == tarfile.REGTYPE:
                info.size = len(e["data"])
                tar.addfile(info, io.BytesIO(e["data"]))
            else:
                tar.addfile(info)
    return buf.getvalue()


def _manifest(kind="skill", namespace=NS, *, config_mt=None, layers=None, **top) -> dict:
    manifest = {
        "schemaVersion": 2,
        "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "artifactType": f"{namespace}.{kind}.v1",
        "config": {
            "mediaType": config_mt or f"{namespace}.config.v1+json",
            "digest": ZERO,
            "size": 1,
        },
        "layers": layers
        if layers is not None
        else [
            {
                "mediaType": f"{namespace}.{kind}.payload.v1.tar+gzip",
                "digest": ZERO,
                "size": 1,
            }
        ],
    }
    manifest.update(top)
    return manifest


def _config(files: dict[str, bytes], *, executable=(), kind="agent-skill", **payload) -> dict:
    return {
        "schemaVersion": "agent.package/v1",
        "payload": {
            "id": "demo-skill",
            "kind": kind,
            "spec": AGENT_SKILLS_SPEC,
            "specVersion": "1.0",
            "root": "payload",
            **payload,
        },
        "files": [
            {"path": path, "digest": _sha(data), "executable": path in executable}
            for path, data in files.items()
        ],
        "annotations": {},
        "extensions": {},
    }


def _b(obj) -> bytes:
    return json.dumps(obj).encode()


def _code(exc_info) -> OciOutcome:
    return exc_info.value.outcome


def _skill_files(**extra: bytes) -> dict[str, bytes]:
    return {"payload/SKILL.md": SKILL_MD, **extra}


def _layer_for(files: dict[str, bytes], executable=()) -> bytes:
    return _tar_gz(
        [_entry("payload/", kind=tarfile.DIRTYPE, mode=0o755)]
        + [_entry(p, d, mode=0o755 if p in executable else 0o644) for p, d in sorted(files.items())]
    )


def _extract(layer: bytes, config: dict, limits: PayloadLimits | None = None, **kw):
    manifest = _manifest()
    validated = validate_config(_b(config), manifest, **kw)
    if limits is None:
        return extract_payload(layer, validated, manifest=manifest, **kw)
    return extract_payload(layer, validated, limits, manifest=manifest, **kw)


# --- positive controls ------------------------------------------------------


def test_ngc_openfold3_skill_verifies_end_to_end():
    raw = {name: (NGC / name).read_bytes() for name in NGC_DIGESTS}
    assert {n: hashlib.sha256(b).hexdigest() for n, b in raw.items()} == NGC_DIGESTS

    manifest, config_desc, layer_desc = parse_manifest(raw["manifest.json"])
    config = validate_config(raw["config.json"], manifest)
    artifact = extract_payload(raw["payload.tar.gz"], config, manifest=manifest)

    assert (config_desc.digest, config_desc.size) == ("sha256:" + NGC_DIGESTS["config.json"], 1906)
    assert (layer_desc.digest, layer_desc.size) == (
        "sha256:" + NGC_DIGESTS["payload.tar.gz"],
        19764,
    )
    assert (artifact.kind, artifact.payload_id, artifact.spec_version) == (
        "agent-skill",
        "openfold3-nim",
        "1.0",
    )
    assert len(artifact.files) == 12
    assert "SKILL.md" in artifact.files
    assert artifact.executable == frozenset()
    assert artifact.manifest["artifactType"] == "application/vnd.agentpackage.skill.v1"


def test_the_known_profile_namespaces_are_a_closed_list():
    """req-oci-008: only the agentpackage namespace; another one is media-type-rejected."""
    assert MEDIA_TYPE_NAMESPACES == ("application/vnd.agentpackage",)
    with pytest.raises(OciError) as err:
        parse_manifest(_b(_manifest("skill", "application/vnd.cncf.agent")))
    assert err.value.outcome is OciOutcome.MEDIA_TYPE_REJECTED


@pytest.mark.parametrize("namespace", MEDIA_TYPE_NAMESPACES)
def test_skill_profile_accepted_in_every_namespace(namespace):
    files = _skill_files(**{"payload/scripts/run.sh": b"#!/bin/sh\n"})
    manifest, _, layer = parse_manifest(_b(_manifest("skill", namespace)))
    config = validate_config(_b(_config(files, executable={"payload/scripts/run.sh"})), manifest)

    artifact = extract_payload(
        _layer_for(files, executable={"payload/scripts/run.sh"}), config, manifest=manifest
    )

    assert isinstance(artifact, ApsArtifact)
    assert layer.media_type == f"{namespace}.skill.payload.v1.tar+gzip"
    assert artifact.files == {"SKILL.md": SKILL_MD, "scripts/run.sh": b"#!/bin/sh\n"}
    assert artifact.executable == frozenset({"scripts/run.sh"})


def test_plugin_profile_parses_and_runs_a_registered_validator():
    seen: list[str] = []
    registry = PayloadSpecRegistry()
    registry.register(
        "https://example.org/plugin.schema.json",
        {"1.0.0"},
        kinds={"agent-plugin"},
        validator=lambda artifact: seen.append(artifact.payload_id),
    )
    files = {"payload/plugin.json": b"{}"}
    manifest, _, layer = parse_manifest(_b(_manifest("plugin")))
    cfg = _config(
        files,
        kind="agent-plugin",
        id="ops",
        spec="https://example.org/plugin.schema.json",
        specVersion="1.0.0",
    )
    config = validate_config(_b(cfg), manifest, registry=registry)

    artifact = extract_payload(_layer_for(files), config, manifest=manifest, registry=registry)

    assert layer.media_type == f"{NS}.plugin.payload.v1.tar+gzip"
    assert (artifact.kind, seen) == ("agent-plugin", ["ops"])


# --- section 6: manifest profile -------------------------------------------


@pytest.mark.parametrize(
    "manifest",
    [
        _manifest(mediaType="application/vnd.docker.distribution.manifest.v2+json"),
        _manifest(artifactType="application/vnd.example.other.v1"),
        _manifest(artifactType=None),
        _manifest(config_mt="application/vnd.oci.image.config.v1+json"),
        _manifest(config_mt="application/vnd.cncf.agent.config.v1+json"),
        _manifest(layers=[]),
        _manifest(layers=_manifest()["layers"] * 2),
        _manifest(layers=_manifest("plugin")["layers"]),
        _manifest(layers=[{"digest": ZERO, "size": 1}]),
    ],
    ids=[
        "manifest-media-type",
        "unknown-artifact-type",
        "no-artifact-type",
        "image-config",
        "mixed-namespace-config",
        "no-layer",
        "two-layers",
        "plugin-layer-in-skill",
        "layer-without-media-type",
    ],
)
def test_manifest_outside_the_profile_is_media_type_rejected(manifest):
    with pytest.raises(OciError) as exc:
        parse_manifest(_b(manifest))

    assert _code(exc) is OciOutcome.MEDIA_TYPE_REJECTED


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b'{"schemaVersion": 2, "schemaVersion": 2}',
        _b(_manifest(schemaVersion=1)),
        _b(_manifest(schemaVersion=True)),
        _b(_manifest(config={"mediaType": f"{NS}.config.v1+json", "digest": "md5:x", "size": 1})),
        _b(_manifest(annotations={"a": 1})),
        b"[]",
    ],
    ids=[
        "not-json",
        "duplicate",
        "schema-1",
        "schema-bool",
        "bad-digest",
        "annotation-type",
        "array",
    ],
)
def test_malformed_manifest_is_profile_invalid(raw):
    with pytest.raises(OciError) as exc:
        parse_manifest(raw)

    assert _code(exc) is OciOutcome.PROFILE_INVALID


# --- section 8: package config ----------------------------------------------


def _mutated(mutate) -> bytes:
    config = _config(_skill_files())
    mutate(config)
    return _b(config)


@pytest.mark.parametrize(
    "raw",
    [
        b'{"schemaVersion": "agent.package/v1", "schemaVersion": "agent.package/v1"}',
        _b(_config(_skill_files())).replace(b'"id": ', b'"id": "x", "id": ', 1),
        b'{"schemaVersion": NaN}',
        _mutated(lambda c: c.update(schemaVersion="agent.package/v2")),
        _mutated(lambda c: c["payload"].pop("id")),
        _mutated(lambda c: c["payload"].update(specVersion="")),
        _mutated(lambda c: c["payload"].update(root="content")),
        _mutated(lambda c: c["payload"].update(kind="agent-plugin")),
        _mutated(lambda c: c["payload"].update(id="../escape")),
        _mutated(lambda c: c["payload"].update(spec="agentskills.io/specification")),
        _mutated(lambda c: c.update(files={})),
        _mutated(lambda c: c["files"][0].update(executable="no")),
        _mutated(lambda c: c["files"][0].update(digest=c["files"][0]["digest"].upper())),
        _mutated(lambda c: c["files"][0].update(path="payload\\SKILL.md")),
        _mutated(lambda c: c["files"][0].update(path="SKILL.md")),
        _mutated(lambda c: c["files"][0].update(path="payload/../SKILL.md")),
        _mutated(lambda c: c["files"].append(dict(c["files"][0], path="payload/skill.md"))),
        _mutated(lambda c: c.pop("annotations")),
        _mutated(lambda c: c.update(extensions=[])),
        _mutated(lambda c: c.update(annotations={"x": 1})),
        _mutated(lambda c: c.update(annotations={"org.opencontainers.image.source": "x"})),
    ],
    ids=[
        "duplicate-member",
        "duplicate-nested-member",
        "nan",
        "schema-version",
        "no-id",
        "empty-spec-version",
        "root",
        "kind-artifact-type-mismatch",
        "unsafe-id",
        "relative-spec-uri",
        "files-not-array",
        "executable-type",
        "digest-case",
        "backslash-path",
        "path-outside-payload",
        "dotdot-path",
        "case-fold-duplicate-path",
        "no-annotations",
        "extensions-type",
        "annotation-value-type",
        "reserved-annotation",
    ],
)
def test_config_schema_violation_is_profile_invalid(raw):
    with pytest.raises(OciError) as exc:
        validate_config(raw, _manifest())

    assert _code(exc) is OciOutcome.PROFILE_INVALID


def test_unknown_config_fields_are_ignored():
    config = _config(_skill_files())
    config["x-future"] = {"anything": True}

    assert validate_config(_b(config), _manifest())["x-future"] == {"anything": True}


# --- payload specification registry -----------------------------------------


@pytest.mark.parametrize("version", ["1.0", "unversioned"])
def test_agent_skills_accepts_its_version_aliases(version):
    files = _skill_files()

    artifact = _extract(_layer_for(files), _config(files, specVersion=version))

    assert artifact.spec_version == version


@pytest.mark.parametrize(
    ("spec", "version", "kind_manifest"),
    [
        (AGENT_SKILLS_SPEC, "2.0", "skill"),
        ("https://example.org/other-spec", "1.0", "skill"),
        (AGENT_SKILLS_SPEC, "1.0", "plugin"),
    ],
    ids=["unknown-version", "unknown-spec", "skill-spec-for-plugin"],
)
def test_unregistered_payload_spec_pair_is_profile_invalid(spec, version, kind_manifest):
    kind = f"agent-{kind_manifest}"
    config = _config(_skill_files(), kind=kind, spec=spec, specVersion=version)

    with pytest.raises(OciError) as exc:
        validate_config(_b(config), _manifest(kind_manifest))

    assert _code(exc) is OciOutcome.PROFILE_INVALID


@pytest.mark.parametrize(
    "skill_md",
    [
        b"---\nname: other-skill\n---\n",
        b"# no frontmatter\n",
        b"---\ndescription: x\n---\n",
        b"\xff\xfe",
    ],
    ids=["name-mismatch", "no-frontmatter", "no-name", "not-utf8"],
)
def test_skill_md_name_must_equal_payload_id(skill_md):
    files = {"payload/SKILL.md": skill_md}

    with pytest.raises(OciError) as exc:
        _extract(_layer_for(files), _config(files))

    assert _code(exc) is OciOutcome.PROFILE_INVALID


def test_skill_without_skill_md_is_profile_invalid():
    files = {"payload/README.md": b"hi"}

    with pytest.raises(OciError) as exc:
        _extract(_layer_for(files), _config(files))

    assert _code(exc) is OciOutcome.PROFILE_INVALID


def test_quoted_frontmatter_name_matches():
    files = {"payload/SKILL.md": b"---\nname: 'demo-skill'  # comment\n---\n"}

    assert _extract(_layer_for(files), _config(files)).payload_id == "demo-skill"


# --- section 8.3: archive safety ---------------------------------------------

_OK = _entry("payload/SKILL.md", SKILL_MD)


@pytest.mark.parametrize(
    "entries",
    [
        [_OK, _entry("payload/link", kind=tarfile.SYMTYPE, linkname="SKILL.md")],
        [_OK, _entry("payload/hard", kind=tarfile.LNKTYPE, linkname="payload/SKILL.md")],
        [_OK, _entry("payload/dev", kind=tarfile.CHRTYPE)],
        [_OK, _entry("payload/blk", kind=tarfile.BLKTYPE)],
        [_OK, _entry("payload/fifo", kind=tarfile.FIFOTYPE)],
        [_OK, _entry("/payload/abs", b"x")],
        [_OK, _entry("payload/../escape", b"x")],
        [_OK, _entry("payload/a\\b", b"x")],
        [_OK, _entry("payload/nul", b"x", pax={"path": "payload/a\x00b"})],
        [_OK, _entry("payload/./SKILL2.md", b"x")],
        [_OK, _entry("payload/SKILL.md", SKILL_MD)],
        [_OK, _entry("payload/skill.MD", b"x")],
        [_OK, _entry("payload/sub", b"x"), _entry("payload/sub/f", b"x")],
        [_OK, _entry("payload/sub/f", b"x"), _entry("payload/sub", b"x")],
        [_OK, _entry("other", kind=tarfile.DIRTYPE)],
        [_OK, _entry("README.md", b"x")],
        [_OK, _entry("payload/aux.txt", b"x")],
    ],
    ids=[
        "symlink",
        "hardlink",
        "char-device",
        "block-device",
        "fifo",
        "absolute",
        "dotdot",
        "backslash",
        "nul",
        "dot-component",
        "duplicate",
        "case-fold-collision",
        "file-then-dir",
        "dir-then-file",
        "dir-outside-payload",
        "file-outside-payload",
        "reserved-device-name",
    ],
)
def test_unsafe_archive_entry_is_refused(entries):
    with pytest.raises(OciError) as exc:
        _extract(_tar_gz(entries), _config(_skill_files()))

    assert _code(exc) is OciOutcome.UNSAFE_ARCHIVE


@pytest.mark.parametrize(
    "layer",
    [b"not gzip at all", _layer_for(_skill_files())[:40]],
    ids=["not-gzip", "truncated"],
)
def test_unreadable_layer_is_unsafe_archive(layer):
    with pytest.raises(OciError) as exc:
        _extract(layer, _config(_skill_files()))

    assert _code(exc) is OciOutcome.UNSAFE_ARCHIVE


# --- section 8.3: inventory --------------------------------------------------


@pytest.mark.parametrize(
    ("archive_files", "config_files", "archive_exec", "config_exec"),
    [
        (_skill_files(), _skill_files(**{"payload/b.md": b"b"}), (), ()),
        (_skill_files(**{"payload/b.md": b"b"}), _skill_files(), (), ()),
        (_skill_files(**{"payload/b.md": b"b"}), _skill_files(**{"payload/b.md": b"B"}), (), ()),
        (_skill_files(), _skill_files(), {"payload/SKILL.md"}, ()),
        (_skill_files(), _skill_files(), (), {"payload/SKILL.md"}),
    ],
    ids=["missing", "extra", "digest", "unexpected-exec", "missing-exec"],
)
def test_inventory_must_match_config_exactly(
    archive_files, config_files, archive_exec, config_exec
):
    layer = _layer_for(archive_files, executable=archive_exec)

    with pytest.raises(OciError) as exc:
        _extract(layer, _config(config_files, executable=config_exec))

    assert _code(exc) is OciOutcome.DIGEST_MISMATCH


# --- section 12: limits -------------------------------------------------------


@pytest.mark.parametrize(
    ("files", "limits"),
    [
        (_skill_files(**{"payload/a": b"a", "payload/b": b"b"}), PayloadLimits(max_entries=3)),
        (_skill_files(**{"payload/big": b"x" * 4096}), PayloadLimits(max_uncompressed_bytes=2048)),
        (_skill_files(**{"payload/zeros": b"\0" * 200_000}), PayloadLimits()),
    ],
    ids=["entries", "uncompressed-bytes", "compression-ratio"],
)
def test_payload_limits_are_enforced(files, limits):
    with pytest.raises(OciError) as exc:
        _extract(_layer_for(files), _config(files), limits)

    assert _code(exc) is OciOutcome.LIMIT_EXCEEDED
