"""The policy load owner reads ``$schema``, the policy contract pin (#6626).

Table-driven at the owner (``policy/parser.py`` ``load_policy``), never patched:
an unpinned or known pin enforces exactly as the same document without it, a
later minor of the supported major loads with one warning, and an unknown major
or a foreign identity refuses to load. Discovery turns that refusal into the
always-blocking ``unsupported_schema`` outcome, and the pin survives the policy
cache and an ``extends:`` merge for ``apm policy status``.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from apm_cli.core.command_logger import InstallLogger
from apm_cli.policy import discovery
from apm_cli.policy.discovery import (
    _load_from_file,
    _read_cache_entry,
    _serialize_policy,
    _write_cache,
    discover_policy_with_chain,
)
from apm_cli.policy.outcome_routing import (
    POLICY_DISCOVERY_OUTCOMES,
    classify_discovery_outcome,
    route_discovery_outcome,
)
from apm_cli.policy.parser import (
    PolicyValidationError,
    UnsupportedPolicySchemaError,
    load_policy,
    policy_schema_pin,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-DOC-policy-schema-pin")]

_SCHEMAS = "https://microsoft.github.io/apm/specs/schemas/"
KNOWN = f"{_SCHEMAS}policy-v0.1.schema.json"
_BODY = textwrap.dedent(
    """\
    name: pinned
    enforcement: block
    unknown_future_block: {a: 1}
    dependencies:
      deny: [evil/*]
    mcp:
      deny: [bad-mcp]
    """
)


def _doc(schema: object | None) -> str:
    # JSON is YAML: the pin is spelled exactly, whatever its type.
    return _BODY if schema is None else f"$schema: {json.dumps(schema)}\n{_BODY}"


@pytest.fixture
def cache_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(discovery, "get_cache_root", lambda *a, **k: tmp_path / "cache")
    return tmp_path / "project"


def _unpinned():
    return load_policy(_doc(None))


@pytest.mark.parametrize(
    "schema",
    [KNOWN, f"{_SCHEMAS}policy-v0.1.0.schema.json", f"{_SCHEMAS}policy-0.1.2.schema.json"],
)
def test_a_known_pin_loads_exactly_as_the_unpinned_document(schema: str) -> None:
    policy, warnings = load_policy(_doc(schema))
    base_policy, base_warnings = _unpinned()
    assert policy == base_policy
    assert warnings == base_warnings
    assert _serialize_policy(policy) == _serialize_policy(base_policy)
    assert policy_schema_pin(policy) == schema
    assert policy_schema_pin(base_policy) is None


@pytest.mark.parametrize(
    ("schema", "newer"),
    [
        (f"{_SCHEMAS}policy-v0.2.schema.json", "0.2"),
        (f"{_SCHEMAS}policy-0.9.0.schema.json", "0.9"),
    ],
)
def test_a_later_minor_pin_loads_with_one_warning(schema: str, newer: str) -> None:
    policy, warnings = load_policy(_doc(schema))
    base_policy, base_warnings = _unpinned()
    assert policy == base_policy
    extra = [w for w in warnings if w not in base_warnings]
    assert len(extra) == 1, warnings
    assert newer in extra[0] and "0.1" in extra[0], extra
    assert policy_schema_pin(policy) == schema


@pytest.mark.parametrize(
    ("schema", "major"),
    [
        (f"{_SCHEMAS}policy-2.0.0.schema.json", "2"),
        (f"{_SCHEMAS}policy-v2.0.schema.json", "2"),
        (f"{_SCHEMAS}policy-10.3.1.schema.json", "10"),
    ],
)
def test_an_unknown_major_refuses_to_load_naming_the_supported_major(
    schema: str, major: str
) -> None:
    with pytest.raises(UnsupportedPolicySchemaError) as caught:
        load_policy(_doc(schema))
    message = str(caught.value)
    assert f"major {major}" in message and "major 0 or major 1" in message, message
    assert "upgrade apm" in message.lower(), message
    assert isinstance(caught.value, PolicyValidationError)


@pytest.mark.parametrize(
    "schema",
    [
        "https://example.com/policy-v0.1.schema.json",
        "http://microsoft.github.io/apm/specs/schemas/policy-v0.1.schema.json",
        f"{_SCHEMAS}manifest-v0.1.schema.json",
        f"{_SCHEMAS}policy-v0.1.schema.json#frag",
        "policy-v0.1.schema.json",
        "",
        7,
        ["x"],
    ],
)
def test_a_foreign_or_malformed_pin_refuses_to_load(schema: object) -> None:
    with pytest.raises(UnsupportedPolicySchemaError) as caught:
        load_policy(_doc(schema))
    assert "major 0" in str(caught.value), str(caught.value)


def test_unsupported_schema_is_a_closed_outcome_that_always_blocks() -> None:
    assert "unsupported_schema" in POLICY_DISCOVERY_OUTCOMES
    result = discovery.PolicyFetchResult(
        outcome="unsupported_schema", source="org:o/.github", error="major 1; major 0"
    )
    for knob in ("warn", "block"):
        route = classify_discovery_outcome(result, fetch_failure_default=knob)
        assert route.blocks, knob
        assert route.policy is None
        assert "major 0" in (route.block_reason or "")
        assert not route.from_fetch_failure_default


def test_a_local_policy_with_an_unknown_major_is_unsupported_schema(
    tmp_path: Path, cache_root: Path
) -> None:
    path = tmp_path / "apm-policy.yml"
    path.write_text(_doc(f"{_SCHEMAS}policy-2.0.0.schema.json"), encoding="utf-8")
    result = _load_from_file(path)
    assert result.outcome == "unsupported_schema"
    assert result.policy is None
    assert "major 0 or major 1" in (result.error or "")


def test_the_pin_survives_the_policy_cache(cache_root: Path) -> None:
    policy, warnings = load_policy(_doc(KNOWN))
    _write_cache("contoso/.github", policy, cache_root, warnings=warnings)
    entry = _read_cache_entry("contoso/.github", cache_root)
    assert entry is not None
    assert policy_schema_pin(entry.policy) == KNOWN


def test_an_unpinned_cache_entry_carries_no_pin(cache_root: Path) -> None:
    """Control: an unpinned entry's sidecar keys are exactly those main writes."""
    policy, warnings = _unpinned()
    _write_cache("contoso/.github", policy, cache_root, warnings=warnings)
    entry = _read_cache_entry("contoso/.github", cache_root)
    assert entry is not None
    assert policy_schema_pin(entry.policy) is None
    key = discovery._cache_key("contoso/.github")
    meta = json.loads((discovery._get_cache_dir(cache_root) / f"{key}.meta.json").read_text())
    assert "policy_schema" not in meta


def test_the_leaf_pin_survives_an_extends_merge(tmp_path: Path, cache_root: Path) -> None:
    parent = tmp_path / "parent.yml"
    parent.write_text("name: parent\ndependencies:\n  deny: [old/*]\n", encoding="utf-8")
    leaf = tmp_path / "leaf.yml"
    leaf.write_text(f"$schema: '{KNOWN}'\nname: leaf\nextends: '{parent}'\n", encoding="utf-8")
    result = discover_policy_with_chain(tmp_path, policy_override=str(leaf), no_cache=True)
    assert result.outcome == "found", result
    assert "old/*" in (result.policy.dependencies.deny or ())
    assert policy_schema_pin(result.policy) == KNOWN


def test_a_parent_with_an_unknown_major_blocks_the_chain(tmp_path: Path, cache_root: Path) -> None:
    parent = tmp_path / "parent.yml"
    parent.write_text(
        f"$schema: '{_SCHEMAS}policy-2.0.0.schema.json'\nname: parent\n", encoding="utf-8"
    )
    leaf = tmp_path / "leaf.yml"
    leaf.write_text(f"name: leaf\nextends: '{parent}'\n", encoding="utf-8")
    result = discover_policy_with_chain(tmp_path, policy_override=str(leaf), no_cache=True)
    assert result.policy is None
    route = classify_discovery_outcome(result, fetch_failure_default="warn")
    assert route.blocks


def test_a_newer_minor_is_announced_once_across_extends_and_phases(
    tmp_path: Path, cache_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Leaf pins 0.2, its parent 0.3: one ``[!]`` line naming 0.3, even routed twice."""
    parent = tmp_path / "parent.yml"
    parent.write_text(
        f"$schema: '{_SCHEMAS}policy-v0.3.schema.json'\nname: parent\n"
        "dependencies:\n  deny: [old/*]\n",
        encoding="utf-8",
    )
    leaf = tmp_path / "leaf.yml"
    leaf.write_text(
        f"$schema: '{_SCHEMAS}policy-v0.2.schema.json'\nname: leaf\nextends: '{parent}'\n",
        encoding="utf-8",
    )
    result = discover_policy_with_chain(tmp_path, policy_override=str(leaf), no_cache=True)
    assert result.outcome == "found", result
    logger = InstallLogger()
    for _phase in ("packages", "mcp"):
        policy = route_discovery_outcome(result, logger=logger, fetch_failure_default="warn")
        assert policy is not None
    out = capsys.readouterr()
    lines = [line for line in (out.out + out.err).splitlines() if "newer than this APM" in line]
    assert lines == [
        "[!] policy uses schema 0.3, newer than this APM supports (0.1); "
        "unknown fields are ignored. Upgrade APM to a release that reads "
        "OpenAPM policy schema 0.3, or set $schema to "
        "https://microsoft.github.io/apm/specs/schemas/policy-v0.1.schema.json, "
        "a published policy schema this APM reads."
    ], out


def test_a_known_pin_announces_nothing(
    tmp_path: Path, cache_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Control: a known pin routes with no schema notice."""
    leaf = tmp_path / "leaf.yml"
    leaf.write_text(f"$schema: '{KNOWN}'\nname: leaf\ndependencies:\n  deny: [x/*]\n")
    result = discover_policy_with_chain(tmp_path, policy_override=str(leaf), no_cache=True)
    route_discovery_outcome(result, logger=InstallLogger(), fetch_failure_default="warn")
    out = capsys.readouterr()
    assert "newer than this APM" not in out.out + out.err


# -- #6638 slice (record 7748858145): required minor and nested unknown keys ------

_NESTED_BLOCKS = [
    "cache",
    "dependencies",
    "mcp",
    "mcp.transport",
    "compilation",
    "compilation.target",
    "compilation.strategy",
    "manifest",
    "manifest.content_types",
    "unmanaged_files",
    "registry_source",
    "marketplace",
    "security",
    "security.audit",
    "security.integrity",
    "bin_deploy",
    "executables",
    "security.audit.scanners.trivy",
]


def _nest(path: str, leaf: dict) -> dict:
    node: dict = leaf
    for part in reversed(path.split(".")):
        node = {part: node}
    return node


def _merge(base: dict, extra: dict) -> dict:
    merged = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _yaml(document: dict) -> str:
    return json.dumps(document)


_PLAIN = {"name": "strict", "dependencies": {"deny": ["evil/*"]}}


@pytest.mark.parametrize("block", _NESTED_BLOCKS)
def test_an_unknown_nested_key_warns_once(block: str) -> None:
    document = _merge(_PLAIN, _nest(block, {"zz_unknown": 1}))
    _policy, warnings = load_policy(_yaml(document))
    named = [w for w in warnings if f"{block}.zz_unknown" in w]
    assert named == [f"Unknown policy key: '{block}.zz_unknown' (ignored)"], warnings


@pytest.mark.parametrize("block", ["mcp", "security.audit", "security.audit.scanners.trivy"])
def test_a_nested_vendor_key_stays_silent(block: str) -> None:
    document = _merge(_PLAIN, _nest(block, {"x-acme-owner": "sec"}))
    _policy, warnings = load_policy(_yaml(document))
    assert not [w for w in warnings if "x-acme-owner" in w], warnings


def test_a_policy_without_unknown_keys_gains_no_warning() -> None:
    """Control: the canonical cache document and a plain policy stay warning-free."""
    policy, warnings = load_policy(_yaml(_PLAIN))
    assert warnings == []
    _cached, cached_warnings = load_policy(_serialize_policy(policy))
    assert cached_warnings == []


def _required(schema: str, extra: dict | None = None) -> str:
    return _yaml(_merge({"$schema": schema, "schema_required": True, **_PLAIN}, extra or {}))


def test_a_required_known_minor_loads_exactly_as_unpinned() -> None:
    policy, warnings = load_policy(_required(KNOWN))
    base, base_warnings = load_policy(_yaml(_PLAIN))
    assert policy == base
    assert warnings == base_warnings
    assert policy_schema_pin(policy) == KNOWN


def test_a_required_newer_minor_refuses_naming_the_minor_and_the_upgrade() -> None:
    with pytest.raises(UnsupportedPolicySchemaError) as caught:
        load_policy(_required(f"{_SCHEMAS}policy-v0.9.schema.json"))
    message = str(caught.value)
    assert "policy 'strict' requires OpenAPM policy schema 0.9" in message, message
    assert "this APM reads 0.1" in message, message
    assert "Upgrade APM to a release that reads OpenAPM policy schema 0.9." in message, message
    assert " -- " not in message, message


def test_an_unrequired_newer_minor_still_loads_with_its_notice() -> None:
    document = _yaml({"$schema": f"{_SCHEMAS}policy-v0.9.schema.json", **_PLAIN})
    policy, warnings = load_policy(document)
    assert policy == load_policy(_yaml(_PLAIN))[0]
    assert len(warnings) == 1 and "0.9" in warnings[0], warnings


@pytest.mark.parametrize("block", [*_NESTED_BLOCKS, ""])
def test_a_required_policy_refuses_an_unknown_key(block: str) -> None:
    extra = _nest(block, {"zz_unknown": 1}) if block else {"zz_unknown": 1}
    with pytest.raises(UnsupportedPolicySchemaError) as caught:
        load_policy(_required(KNOWN, extra))
    key = f"{block}.zz_unknown" if block else "zz_unknown"
    assert f"'{key}'" in str(caught.value), str(caught.value)


def test_a_required_policy_keeps_vendor_keys_silent() -> None:
    extra = {"x-top": 1, "mcp": {"x-nested": 1}}
    policy, warnings = load_policy(_required(KNOWN, extra))
    assert warnings == []
    assert policy == load_policy(_yaml(_PLAIN))[0]


@pytest.mark.parametrize("value", [True, False])
def test_schema_required_without_schema_is_invalid(value: bool) -> None:
    with pytest.raises(PolicyValidationError) as caught:
        load_policy(_yaml({"schema_required": value, **_PLAIN}))
    assert "schema_required" in str(caught.value)
    assert not isinstance(caught.value, UnsupportedPolicySchemaError)


def test_schema_required_must_be_a_boolean() -> None:
    with pytest.raises(PolicyValidationError) as caught:
        load_policy(_yaml({"$schema": KNOWN, "schema_required": "yes", **_PLAIN}))
    assert "schema_required must be a boolean" in str(caught.value)


# -- L1/Copilot review folds on 56c678e9 ------------------------------------------


def test_a_required_policy_refuses_an_unknown_scanner_name() -> None:
    """(3) A misspelled scanner would silently lose its restriction."""
    extra = {"security": {"audit": {"scanners": {"skillspecor": {"allow_args": False}}}}}
    with pytest.raises(UnsupportedPolicySchemaError) as caught:
        load_policy(_required(KNOWN, extra))
    assert "'security.audit.scanners.skillspecor'" in str(caught.value), str(caught.value)


def test_an_unrequired_unknown_scanner_keeps_its_single_warning() -> None:
    """Control: no second warning for a non-required policy."""
    extra = {"security": {"audit": {"scanners": {"skillspecor": {"allow_args": False}}}}}
    _policy, warnings = load_policy(_yaml(_merge(_PLAIN, extra)))
    assert [w for w in warnings if "skillspecor" in w] == [
        w for w in warnings if w.startswith("security.audit.scanners: unknown scanner")
    ]
    assert len([w for w in warnings if "skillspecor" in w]) == 1, warnings


@pytest.mark.parametrize(
    "extra",
    [
        "mcp:\n  7:\n    deny: [bad]\n",
        "security:\n  audit:\n    scanners:\n      trivy:\n        8: true\n",
        "9: top\n",
    ],
)
def test_a_required_policy_refuses_a_non_string_key(extra: str) -> None:
    """(4) A non-string key never escapes strict reading."""
    document = f"$schema: '{KNOWN}'\nschema_required: true\nname: strict\n{extra}"
    with pytest.raises(UnsupportedPolicySchemaError):
        load_policy(document)


def test_an_unrequired_nested_non_string_key_warns() -> None:
    _policy, warnings = load_policy("name: plain\nmcp:\n  7:\n    deny: [bad]\n")
    assert "Unknown policy key: 'mcp.7' (ignored)" in warnings, warnings


def _required_cache_document(schema: str) -> str:
    """The canonical cache document a reader writes for a required policy."""
    policy, _warnings = load_policy(_yaml({"$schema": schema, "schema_required": True, **_PLAIN}))
    return discovery.contract_header(policy) + discovery._serialize_policy(policy)


def test_the_cache_document_keeps_a_required_contract(cache_root: Path) -> None:
    """(2) A cached required policy is re-validated through the parser on reload."""
    policy, warnings = load_policy(_required(KNOWN))
    _write_cache("contoso/.github", policy, cache_root, warnings=warnings)
    key = discovery._cache_key("contoso/.github")
    text = (discovery._get_cache_dir(cache_root) / f"{key}.yml").read_text("utf-8")
    assert "schema_required: true" in text, text
    assert KNOWN in text, text
    entry = _read_cache_entry("contoso/.github", cache_root)
    assert entry is not None
    assert policy_schema_pin(entry.policy) == KNOWN


def test_a_cached_contract_this_reader_cannot_read_is_never_served(cache_root: Path) -> None:
    """(2) A cache written under a newer required minor is rejected on reload, offline."""
    policy, warnings = load_policy(_required(KNOWN))
    _write_cache("contoso/.github", policy, cache_root, warnings=warnings)
    key = discovery._cache_key("contoso/.github")
    cache_dir = discovery._get_cache_dir(cache_root)
    newer = f"{_SCHEMAS}policy-v0.9.schema.json"
    document = (cache_dir / f"{key}.yml").read_text("utf-8").replace(KNOWN, newer)
    (cache_dir / f"{key}.yml").write_text(document, encoding="utf-8")
    meta_path = cache_dir / f"{key}.meta.json"
    meta = json.loads(meta_path.read_text("utf-8"))
    meta["fingerprint"] = discovery._policy_fingerprint(document)
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(UnsupportedPolicySchemaError):
        _read_cache_entry("contoso/.github", cache_root)


def test_the_effective_fingerprint_ignores_the_contract() -> None:
    """Control: a known pin, required or not, keeps the unpinned policy fingerprint."""
    from apm_cli.policy.outcome_routing import effective_policy_fingerprint

    pinned = load_policy(_required(KNOWN))[0]
    plain = load_policy(_yaml(_PLAIN))[0]

    def _fp(policy):
        return effective_policy_fingerprint(
            discovery.PolicyFetchResult(policy=policy, outcome="found", source="org:o/.github")
        )

    assert _fp(pinned) == _fp(plain)


def test_a_required_ancestor_contract_survives_the_merge(tmp_path: Path, cache_root: Path) -> None:
    """(2) The strictest required contract of the chain labels the effective policy."""
    parent = tmp_path / "parent.yml"
    parent.write_text(
        f"$schema: '{KNOWN}'\nschema_required: true\nname: parent\n"
        "dependencies:\n  deny: [old/*]\n",
        encoding="utf-8",
    )
    leaf = tmp_path / "leaf.yml"
    leaf.write_text(f"name: leaf\nextends: '{parent}'\n", encoding="utf-8")
    result = discover_policy_with_chain(tmp_path, policy_override=str(leaf), no_cache=True)
    assert result.outcome == "found", result
    assert "schema_required: true" in discovery.contract_header(result.policy)


def test_status_shows_one_newest_notice_across_extends(tmp_path: Path, cache_root: Path) -> None:
    """(6) Leaf 0.2, parent 0.3: the fetch result carries ONE notice, naming 0.3."""
    parent = tmp_path / "parent.yml"
    parent.write_text(
        f"$schema: '{_SCHEMAS}policy-v0.3.schema.json'\nname: parent\n", encoding="utf-8"
    )
    leaf = tmp_path / "leaf.yml"
    leaf.write_text(
        f"$schema: '{_SCHEMAS}policy-v0.2.schema.json'\nname: leaf\nextends: '{parent}'\n",
        encoding="utf-8",
    )
    result = discover_policy_with_chain(tmp_path, policy_override=str(leaf), no_cache=True)
    notices = [w for w in result.warnings if "newer than this APM" in w]
    assert notices == [
        "policy uses schema 0.3, newer than this APM supports (0.1); "
        "unknown fields are ignored. Upgrade APM to a release that reads "
        "OpenAPM policy schema 0.3, or set $schema to "
        "https://microsoft.github.io/apm/specs/schemas/policy-v0.1.schema.json, "
        "a published policy schema this APM reads."
    ], result.warnings


def test_a_trust_reader_announces_the_newer_minor_once(
    tmp_path: Path, cache_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """(5) approve/compile route through resolve_trust_policy: the notice still shows."""
    from apm_cli.policy.outcome_routing import resolve_trust_policy

    leaf = tmp_path / "leaf.yml"
    leaf.write_text(
        f"$schema: '{_SCHEMAS}policy-v0.9.schema.json'\nname: leaf\ndependencies:\n  deny: [x/*]\n",
        encoding="utf-8",
    )
    fetch = discover_policy_with_chain(tmp_path, policy_override=str(leaf), no_cache=True)
    logger = InstallLogger()
    for _reader in ("approve", "compile"):
        resolve_trust_policy(tmp_path, logger=logger, fetch_result=fetch)
    out = capsys.readouterr()
    lines = [line for line in (out.out + out.err).splitlines() if "newer than this APM" in line]
    assert lines == [
        "[!] policy uses schema 0.9, newer than this APM supports (0.1); "
        "unknown fields are ignored. Upgrade APM to a release that reads "
        "OpenAPM policy schema 0.9, or set $schema to "
        "https://microsoft.github.io/apm/specs/schemas/policy-v0.1.schema.json, "
        "a published policy schema this APM reads."
    ], out


# -- second review round on 62ae2800 ----------------------------------------------


def test_an_explicit_null_schema_is_refused() -> None:
    """(1) Only an absent $schema is unpinned; a supplied null is not a schema URL."""
    with pytest.raises(UnsupportedPolicySchemaError):
        load_policy("$schema: null\nname: plain\n")


def test_a_null_schema_required_is_invalid() -> None:
    """(6) A malformed strictness declaration never silently disables strict reading."""
    with pytest.raises(PolicyValidationError) as caught:
        load_policy(f"$schema: '{KNOWN}'\nschema_required: null\nname: plain\n")
    assert "schema_required" in str(caught.value)


def test_a_vendor_scanner_entry_is_opaque_under_strict_reading() -> None:
    """(4) Extension payloads are never inspected, at any level."""
    extra = {"security": {"audit": {"scanners": {"x-acme": {"setting": True}}}}}
    _policy, warnings = load_policy(_required(KNOWN, extra))
    # Loads (no refusal); the payload key is never named. The scanner registry's
    # own unknown-name warning is unchanged.
    assert not [w for w in warnings if "x-acme.setting" in w], warnings


def test_an_integer_scanner_key_refuses_as_unsupported_when_required() -> None:
    """(7) Strict reading runs before generic validation errors are raised."""
    document = (
        f"$schema: '{KNOWN}'\nschema_required: true\nname: strict\n"
        "security:\n  audit:\n    scanners:\n      7:\n        allow_args: false\n"
    )
    with pytest.raises(UnsupportedPolicySchemaError):
        load_policy(document)


def test_an_unreadable_cached_contract_blocks_discovery(tmp_path: Path, cache_root: Path) -> None:
    """(3) A cached required 0.9 contract is never a cache miss: discovery blocks."""
    policy, warnings = load_policy(_required(KNOWN))
    ref = "https://policies.example.test/apm-policy.yml"
    _write_cache(ref, policy, cache_root, warnings=warnings)
    key = discovery._cache_key(ref)
    cache_dir = discovery._get_cache_dir(cache_root)
    newer = f"{_SCHEMAS}policy-v0.9.schema.json"
    document = (cache_dir / f"{key}.yml").read_text("utf-8").replace(KNOWN, newer)
    (cache_dir / f"{key}.yml").write_text(document, encoding="utf-8")
    meta_path = cache_dir / f"{key}.meta.json"
    meta = json.loads(meta_path.read_text("utf-8"))
    meta["fingerprint"] = discovery._policy_fingerprint(document)
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    result = discovery.discover_policy(cache_root, policy_override=ref, cache_only=True)

    assert result.outcome == "unsupported_schema", result
    assert result.policy is None
    assert "requires OpenAPM policy schema 0.9" in (result.error or "")
    route = classify_discovery_outcome(result, fetch_failure_default="warn")
    assert route.blocks


def test_install_routing_names_a_nested_unknown_key_once(
    tmp_path: Path, cache_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """(5) The nested-key warning is printed by every policy-enforcing command."""
    leaf = tmp_path / "leaf.yml"
    leaf.write_text(
        "name: leaf\ndependencies:\n  deny: [x/*]\nmcp:\n  transpot:\n    allow: [stdio]\n",
        encoding="utf-8",
    )
    result = discover_policy_with_chain(tmp_path, policy_override=str(leaf), no_cache=True)
    logger = InstallLogger()
    for _phase in ("packages", "mcp"):
        route_discovery_outcome(result, logger=logger, fetch_failure_default="warn")
    out = capsys.readouterr()
    lines = [line for line in (out.out + out.err).splitlines() if "mcp.transpot" in line]
    assert lines == [
        "[!] Unknown policy key: 'mcp.transpot' (ignored; did you mean 'mcp.transport'?)"
    ], out


# -- third review round (T-A #6716) -----------------------------------------------


@pytest.mark.parametrize("key", ["a\n[x] forged", "caf\u00e9", "bell\x07"])
def test_an_unknown_key_is_rendered_escaped(key: str) -> None:
    """(3) A key never forges a line, a terminal control or non-ASCII output."""
    _policy, warnings = load_policy(json.dumps({"name": "p", "mcp": {key: 1}}))
    named = [w for w in warnings if w.startswith("Unknown policy key")]
    assert len(named) == 1, warnings
    assert "\n" not in named[0] and named[0].isascii(), named
    assert all(" " <= ch <= "~" for ch in named[0]), named


def test_a_plain_unknown_key_is_rendered_verbatim() -> None:
    """Control: an ordinary key keeps its exact name."""
    _policy, warnings = load_policy(json.dumps({"name": "p", "mcp": {"transpot": 1}}))
    assert "Unknown policy key: 'mcp.transpot' (ignored; did you mean 'mcp.transport'?)" in warnings


def test_a_policy_whose_only_rule_is_misspelled_still_names_the_key(
    tmp_path: Path, cache_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """(2) An empty-by-typo policy is exactly when the warning matters."""
    leaf = tmp_path / "leaf.yml"
    leaf.write_text("name: leaf\nmcp:\n  transpot:\n    allow: [stdio]\n", encoding="utf-8")
    result = discover_policy_with_chain(tmp_path, policy_override=str(leaf), no_cache=True)
    assert result.outcome == "empty", result
    route_discovery_outcome(result, logger=InstallLogger(), fetch_failure_default="warn")
    out = capsys.readouterr()
    lines = [line for line in (out.out + out.err).splitlines() if "mcp.transpot" in line]
    assert lines == [
        "[!] Unknown policy key: 'mcp.transpot' (ignored; did you mean 'mcp.transport'?)"
    ], out


def test_an_empty_policy_without_unknown_keys_names_nothing(
    tmp_path: Path, cache_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Control: an empty policy with only known keys prints no key warning."""
    leaf = tmp_path / "leaf.yml"
    leaf.write_text("name: leaf\n", encoding="utf-8")
    result = discover_policy_with_chain(tmp_path, policy_override=str(leaf), no_cache=True)
    route_discovery_outcome(result, logger=InstallLogger(), fetch_failure_default="warn")
    out = capsys.readouterr()
    assert "Unknown policy key" not in out.out + out.err


def test_audit_prints_each_load_warning_once(capsys: pytest.CaptureFixture[str]) -> None:
    """(4) A parent and leaf naming the same key print it once."""
    from apm_cli.commands.audit import _announce_policy_load_notices

    warning = "Unknown policy key: 'mcp.transpot' (ignored; did you mean 'mcp.transport'?)"
    fetch = discovery.PolicyFetchResult(
        policy=load_policy(_yaml(_PLAIN))[0], outcome="found", warnings=[warning, warning]
    )
    _announce_policy_load_notices(fetch)
    out = capsys.readouterr()
    assert out.err.splitlines() == [f"[!] {warning}"], out
    assert out.out == ""


def test_one_mcp_typo_gives_exactly_one_warning_on_parse() -> None:
    """One owner: an mcp typo is named once, with its hint (#6627 + #6636)."""
    _policy, warnings = load_policy("name: p\nmcp:\n  require_pinned_versions: true\n")
    named = [w for w in warnings if "require_pinned_versions" in w]
    assert named == [
        "Unknown policy key: 'mcp.require_pinned_versions' "
        "(ignored; did you mean 'mcp.require_pinned_version'?)"
    ], warnings


def test_a_valid_mcp_block_warns_nothing() -> None:
    """Control: every key the mcp block reads stays silent."""
    _policy, warnings = load_policy(
        "name: p\nmcp:\n  require_pinned_version: true\n  self_defined: deny\n"
        "  transport:\n    allow: [stdio]\n"
    )
    assert warnings == [], warnings


def test_an_overlong_numeric_pin_refuses_instead_of_crashing() -> None:
    """A 5000-digit patch is not a published id: unsupported_schema, never a traceback."""
    with pytest.raises(
        UnsupportedPolicySchemaError, match="is not a published OpenAPM policy schema"
    ):
        load_policy(_doc(f"{_SCHEMAS}policy-v0.1.{'9' * 5000}.schema.json"))


def test_a_cached_chain_keeps_its_policy_contract() -> None:
    # #7210 review: restoring the cached rule's origin keeps the $schema / schema_required
    # contract the parser recorded on the cached policy, as a chain with no floors did.
    from apm_cli.policy.attribution import with_cached_unmanaged
    from apm_cli.policy.parser import load_policy, policy_schema_pin, policy_schema_required

    cached, _warnings = load_policy(
        f"$schema: '{KNOWN}'\nschema_required: true\nname: org\n"
        "unmanaged_files:\n  action: deny\n  directories: [docs]\n"
    )
    reread = with_cached_unmanaged(cached, {"unmanaged_origin": "file:/p/org.yml"})

    assert reread.unmanaged_files.origin == "file:/p/org.yml"
    assert policy_schema_pin(reread) == KNOWN
    assert policy_schema_required(reread) is True
