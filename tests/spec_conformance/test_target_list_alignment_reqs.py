"""Guard: the published target lists agree with the target catalog (#5772).

The OpenAPM Section 4.2.1 canonical set is normative. The target catalog,
the targets matrix (the OpenAPM Target Registry companion) and the manifest
schema page must agree with it, and with the explicit-only enumerations in
Section 4.2.1 and Section 8.4, in both directions, so a name missing on
either side fails. The auto-detection signals are compared per target, so
two rows that swap their paths fail even when every count still matches.

These are documentation guards, not producer or consumer behavioral
evidence, so they carry no requirement marker.

`all`, aliases, the MCP-only `intellij` target and the experimental-flag
gated targets are not stable targets; each is checked on its own.
"""

from __future__ import annotations

import re

import pytest

from apm_cli.core.apm_yml import is_manifest_target
from apm_cli.core.target_catalog import DEPRECATED_TARGET_ALIASES, TARGET_CAPABILITIES
from tests.spec_conformance._manifest import EDITORS_DRAFT_PATH, REPO_ROOT, SPEC_PATH

pytestmark = [pytest.mark.component, pytest.mark.promise("req-mf-005", "req-tg-001")]

_DOCS = REPO_ROOT / "docs" / "src" / "content" / "docs" / "reference"
_MATRIX_PATH = _DOCS / "targets-matrix.md"
_MANIFEST_SCHEMA_PATH = _DOCS / "manifest-schema.md"

# A backticked enumeration such as "`a`, `b`, and `c`" or "`a`, `b` and `c`".
_ENUM = r"((?:`[a-z0-9-]+`(?:,\s+and\s+|,\s+|\s+and\s+))*`[a-z0-9-]+`)"
_NAME = re.compile(r"`([a-z0-9-]+)`")

# Census pinned by the #5772 scope record. A change here is a change to the
# registered target set and needs a matching Section 4.2.1 amendment.
_STABLE_COUNT = 14
_AUTO_DETECTED_COUNT = 10
_EXPLICIT_ONLY_COUNT = 4

_STABLE = frozenset(
    name
    for name, cap in TARGET_CAPABILITIES.items()
    if cap.experimental_flag is None and not cap.mcp_only
)
_AUTO_DETECTED = frozenset(name for name, cap in TARGET_CAPABILITIES.items() if cap.in_all)
_EXPLICIT_ONLY = frozenset(name for name in _STABLE if TARGET_CAPABILITIES[name].explicit_only)
_GATED = frozenset(
    name for name, cap in TARGET_CAPABILITIES.items() if cap.experimental_flag is not None
)
_MCP_ONLY = frozenset(name for name, cap in TARGET_CAPABILITIES.items() if cap.mcp_only)
_ALIASES = frozenset(
    {alias for cap in TARGET_CAPABILITIES.values() for alias in cap.aliases}
    | set(DEPRECATED_TARGET_ALIASES)
)


def _between(text: str, start: str, end: str) -> str:
    head = text.index(start)
    return text[head : text.index(end, head + len(start))]


def _section_421(spec: str) -> str:
    return _between(spec, "#### 4.2.1 `target`", "#### 4.2.2 ")


def _section_84(spec: str) -> str:
    return _between(spec, "### 8.4 Target detection signals", "### 8.5 ")


def _canonical_block(draft: str) -> list[str]:
    """Tokens of the Section 4.2.1 canonical-set block as proposed amendment 0.1.87 reads.

    OpenAPM v0.1 keeps its bytes (#6299), so the block the catalog must match
    is the one the editor's draft proposes.
    """
    head = draft.index("### 0.1.87 ")
    section = draft[head : draft.find("\n## ", head)]
    block = re.search(r"```\n(.*?)\n```", section, re.DOTALL)
    assert block is not None, "the 0.1.87 entry has no fenced canonical-set block"
    return [token.strip() for token in block.group(1).split(",") if token.strip()]


def _enumeration(text: str, suffix: str) -> set[str]:
    """Names in the backticked enumeration immediately followed by *suffix*."""
    matches = re.findall(_ENUM + suffix, text)
    assert len(matches) == 1, f"expected one enumeration before {suffix!r}, found {matches}"
    return set(_NAME.findall(matches[0]))


def _table_rows(text: str, heading: str) -> dict[str, str]:
    """``{first cell: rest of row}`` for the first Markdown table under *heading*."""
    lines = text[text.index(heading) :].splitlines()[1:]
    rows: dict[str, str] = {}
    for line in lines:
        if not line.startswith("|"):
            if rows:
                break
            continue
        first, _, rest = line.strip("|").partition("|")
        name = first.strip()
        if name in {"Target", ""} or set(name) <= set("-:"):
            continue
        assert name not in rows, f"duplicate row {name!r} under {heading!r}"
        rows[name] = rest
    return rows


def _signals(cell: str) -> set[tuple[str, str]]:
    """``(kind, path)`` pairs from a whitelist cell such as "`.x/` directory, or `X.md` file".

    Each backticked path takes the kind of the next "file" or "directory" word.
    """
    pairs: set[tuple[str, str]] = set()
    pending: list[str] = []
    for match in re.finditer(r"`([^`]+)`|\b(file|directory)\b", cell):
        path, word = match.groups()
        if path is not None:
            pending.append(path)
            continue
        kind = "dir" if word == "directory" else "file"
        pairs.update((kind, p.rstrip("/")) for p in pending)
        pending.clear()
    assert not pending, f"signal paths without a kind in {cell!r}: {pending}"
    return pairs


def _assert_same(label: str, published: set[str], catalog: frozenset[str]) -> None:
    missing = sorted(catalog - published)
    extra = sorted(published - catalog)
    assert not missing and not extra, (
        f"{label} disagrees with the target catalog: "
        f"missing from {label}: {missing}; not stable in the catalog: {extra}"
    )


def _check_catalog_census() -> None:
    """14 stable targets: 10 auto-detected plus 4 explicit-only, disjoint."""
    assert len(_STABLE) == _STABLE_COUNT, sorted(_STABLE)
    assert len(_AUTO_DETECTED) == _AUTO_DETECTED_COUNT, sorted(_AUTO_DETECTED)
    assert len(_EXPLICIT_ONLY) == _EXPLICIT_ONLY_COUNT, sorted(_EXPLICIT_ONLY)
    assert _AUTO_DETECTED.isdisjoint(_EXPLICIT_ONLY)
    assert _AUTO_DETECTED | _EXPLICIT_ONLY == _STABLE
    for name in _AUTO_DETECTED:
        detection = TARGET_CAPABILITIES[name].detection
        assert detection is not None and detection.detection_signals, name
    for name in _EXPLICIT_ONLY:
        detection = TARGET_CAPABILITIES[name].detection
        assert detection is None or not detection.detection_signals, name


def test_section_421_block_names_exactly_the_stable_targets() -> None:
    """The 4.2.1 block minus one `all` equals the stable catalog and the matrix rows."""
    _check_catalog_census()
    tokens = _canonical_block(EDITORS_DRAFT_PATH.read_text(encoding="utf-8"))
    assert tokens.count("all") == 1, f"4.2.1 block must name `all` exactly once: {tokens}"
    names = [token for token in tokens if token != "all"]
    assert len(names) == len(set(names)), f"4.2.1 block repeats a target: {names}"
    _assert_same("Section 4.2.1 block", set(names), _STABLE)

    matrix = _MATRIX_PATH.read_text(encoding="utf-8")
    matrix_rows = set(_table_rows(matrix, "## Summary")) - _MCP_ONLY
    _assert_same("targets matrix Summary table", matrix_rows, _STABLE)
    assert set(names) == matrix_rows
    assert len(names) == len(matrix_rows) == _STABLE_COUNT


def test_section_421_block_excludes_aliases_mcp_only_and_gated_targets() -> None:
    """Aliases, `intellij` and the experimental targets are not canonical names."""
    tokens = set(_canonical_block(EDITORS_DRAFT_PATH.read_text(encoding="utf-8")))
    assert tokens.isdisjoint(_ALIASES), sorted(tokens & _ALIASES)
    assert tokens.isdisjoint(_MCP_ONLY), sorted(tokens & _MCP_ONLY)
    assert tokens.isdisjoint(_GATED), sorted(tokens & _GATED)
    assert "minimal" not in tokens


def test_explicit_only_enumerations_match_the_catalog() -> None:
    """Section 4.2.1, Section 8.4 and the matrix name the same explicit-only set."""
    spec = SPEC_PATH.read_text(encoding="utf-8")
    matrix = _MATRIX_PATH.read_text(encoding="utf-8")
    explicit_421 = _enumeration(_section_421(spec), r",\s+so\s+`all`\s+excludes")
    explicit_84 = _enumeration(_section_84(spec), r"\.\s+When no detection signal fires")
    explicit_matrix = _enumeration(matrix, r"\s+are\s+stable\s+explicit-only")
    _assert_same("Section 4.2.1 explicit-only list", explicit_421, _EXPLICIT_ONLY)
    _assert_same("Section 8.4 explicit-only list", explicit_84, _EXPLICIT_ONLY)
    _assert_same("targets matrix explicit-only list", explicit_matrix, _EXPLICIT_ONLY)


def test_matrix_detection_signals_match_the_catalog_per_target() -> None:
    """Every auto-detected target's signal kinds and paths match its matrix row."""
    matrix = _MATRIX_PATH.read_text(encoding="utf-8")
    rows = _table_rows(matrix, "### Detection signal whitelist")
    assert set(_MCP_ONLY) <= set(rows), "the MCP-only discovery row is documented separately"
    detected_rows = {name: cell for name, cell in rows.items() if name not in _MCP_ONLY}
    _assert_same("matrix detection whitelist", set(detected_rows), _AUTO_DETECTED)
    for name in sorted(_AUTO_DETECTED):
        detection = TARGET_CAPABILITIES[name].detection
        assert detection is not None
        catalog_signals = set(detection.detection_signals)
        assert _signals(detected_rows[name]) == catalog_signals, (
            f"matrix whitelist row for {name!r} disagrees with the catalog signals "
            f"{sorted(catalog_signals)}"
        )


def test_mcp_only_and_gated_targets_are_documented_apart() -> None:
    """`intellij` and the experimental targets are not stable matrix rows."""
    matrix = _MATRIX_PATH.read_text(encoding="utf-8")
    assert set(_table_rows(matrix, "## Summary")) & _GATED == set()
    gated = _enumeration(matrix, r"\s+are\s+experimental\s+targets")
    assert gated == set(_GATED), f"matrix gated list {sorted(gated)} != {sorted(_GATED)}"
    for name in _MCP_ONLY:
        cap = TARGET_CAPABILITIES[name]
        assert not cap.in_all and not cap.explicit_only and cap.experimental_flag is None


def test_matrix_states_enabled_experimental_targets_are_manifest_targets() -> None:
    """The matrix must not deny what the manifest parser accepts (#5815)."""
    from apm_cli.core import experimental

    flags = sorted({TARGET_CAPABILITIES[name].experimental_flag for name in _GATED})
    for flag in flags:
        experimental.enable(flag)
    try:
        accepted = sorted(name for name in _GATED if is_manifest_target(name))
    finally:
        for flag in flags:
            experimental.disable(flag)
    assert accepted == sorted(_GATED)
    matrix = _MATRIX_PATH.read_text(encoding="utf-8")
    paragraph = _between(matrix, "experimental targets that require", "\n\n")
    assert "cannot be listed in `apm.yml`" not in paragraph, paragraph
    assert "`apm.yml`" in paragraph, paragraph


def test_manifest_schema_page_lists_every_stable_target() -> None:
    """The manifest schema page names the same stable and experimental targets."""
    page = _MANIFEST_SCHEMA_PATH.read_text(encoding="utf-8")
    allowed = re.search(r"^\| \*\*Allowed values\*\* \| (.+) \|$", page, re.MULTILINE)
    assert allowed is not None
    _assert_same("manifest schema Allowed values", set(_NAME.findall(allowed.group(1))), _STABLE)
    stable = re.search(r"Stable: (.+?)\. Experimental: (.+?)\.", page)
    assert stable is not None
    _assert_same("manifest schema dependency targets", set(_NAME.findall(stable.group(1))), _STABLE)
    assert set(_NAME.findall(stable.group(2))) == set(_GATED)
