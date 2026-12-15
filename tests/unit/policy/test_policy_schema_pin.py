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
        (f"{_SCHEMAS}policy-1.0.0.schema.json", "1"),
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
    assert f"major {major}" in message and "major 0" in message, message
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
    path.write_text(_doc(f"{_SCHEMAS}policy-1.0.0.schema.json"), encoding="utf-8")
    result = _load_from_file(path)
    assert result.outcome == "unsupported_schema"
    assert result.policy is None
    assert "major 0" in (result.error or "")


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
        f"$schema: '{_SCHEMAS}policy-1.0.0.schema.json'\nname: parent\n", encoding="utf-8"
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
    lines = [line for line in (out.out + out.err).splitlines() if "newer than this apm" in line]
    assert lines == [
        "[!] policy uses schema 0.3, newer than this apm supports (0.1); "
        "unknown fields are ignored -- upgrade apm"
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
    assert "newer than this apm" not in out.out + out.err
