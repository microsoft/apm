"""The OpenAPM 1.0.0 migration ledger is final and true to the text (#6299).

The ledger in the editor's draft must list every requirement of the 1.0.0
requirements manifest once, use the closed disposition vocabulary, keep its
totals, and call a row revised exactly when the 1.0.0 statement text differs
from v0.1 (after the cut's version-name substitutions).
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pytest
import yaml

from tests.spec_conformance.release_ledger import REPO_ROOT

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-SPEC-release-file-set-immutable")]

SPECS = REPO_ROOT / "docs" / "src" / "content" / "docs" / "specs"
MANIFEST = REPO_ROOT / "docs" / "public" / "specs" / "manifests" / "openapm-v1.0.0.requirements.yml"
HEADING = "## OpenAPM 1.0.0 cut: migration ledger (final)"
CARRIED = {"carried unchanged", "carried; verdict note"}
CHANGED = {"revised", "revised at the cut", "new"}
VOCABULARY = CARRIED | CHANGED | {"experimental appendix"}


def ledger_section(draft: str) -> str:
    start = draft.index(HEADING)
    end = re.search(r"\n(## |### 0\.1\.89 adoption)", draft[start + len(HEADING) :])
    return draft[start : start + len(HEADING) + (end.start() if end else len(draft))]


def ledger_rows(section: str) -> dict[str, list[str]]:
    rows: dict[str, list[str]] = {}
    for line in section.splitlines():
        if re.match(r"^\| \[?req-", line):
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            req = re.search(r"req-[a-z]+-\d+", cells[0])
            assert req is not None
            assert req.group(0) not in rows, f"{req.group(0)} is listed twice"
            rows[req.group(0)] = cells
    return rows


def statements(prose: str) -> dict[str, str]:
    """Each requirement's statement text, normalized for the cut's renames."""
    parts = re.split(r'<a id="(req-[a-z]+-\d+)"></a>', prose)
    out: dict[str, str] = {}
    for index in range(1, len(parts), 2):
        body = re.split(r"\n(?=#{1,6} )|\n\n(?=\*\*\[req-)|\n---", parts[index + 1])[0]
        body = "\n".join(line for line in body.splitlines() if not line.lstrip().startswith(">"))
        body = re.sub(r"\]\([^)]*\)", "]", body)
        body = re.sub(r"\(Amendment [^)]*\)", "", body)
        body = re.sub(r"\b(a )?later[- ]version|v0\.2", "LATER", body)
        out[parts[index]] = re.sub(r"\s+", " ", body.replace("v0.1", "1.0.0")).strip()
    return out


def disposition_problems(
    rows: dict[str, list[str]], before: dict[str, str], after: dict[str, str]
) -> list[str]:
    problems: list[str] = []
    for req, cells in rows.items():
        disposition = cells[6]
        if disposition not in VOCABULARY:
            problems.append(f"{req}: disposition {disposition!r} is outside the vocabulary")
            continue
        if disposition == "experimental appendix":
            continue
        changed = req not in before or before[req] != after.get(req)
        if changed and disposition in CARRIED:
            problems.append(
                f"{req}: its text changed at the cut, but the ledger says {disposition!r}"
            )
        if not changed and disposition in CHANGED:
            problems.append(f"{req}: its text is unchanged, but the ledger says {disposition!r}")
    return problems


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def section() -> str:
    return ledger_section(_read(SPECS / "openapm-editors-draft.md"))


def test_every_1_0_0_requirement_has_exactly_one_row(section: str) -> None:
    manifest = yaml.safe_load(_read(MANIFEST))["requirements"]

    assert list(ledger_rows(section)) == [entry["id"] for entry in manifest]


def test_each_row_keeps_its_1_0_0_keyword_and_class(section: str) -> None:
    """The manifest's class leads the row's class cell (req-sid-* also bind governance)."""
    manifest = {entry["id"]: entry for entry in yaml.safe_load(_read(MANIFEST))["requirements"]}

    mismatched = [
        req
        for req, cells in ledger_rows(section).items()
        if cells[1] != manifest[req]["keyword"]
        or cells[3].split(",")[0].strip() != manifest[req]["conformance_class"]
    ]

    assert mismatched == []


def test_the_final_totals_match_the_rows(section: str) -> None:
    counted = Counter(cells[6] for cells in ledger_rows(section).values())
    stated = dict(
        re.findall(r"^\| ([A-Za-z;' ]+?) \| (\d+) \|$", section.split("Final totals:", 1)[1], re.M)
    )

    assert {key: int(value) for key, value in stated.items() if int(value)} == {
        **counted,
        "Total": sum(counted.values()),
    }


def test_a_row_is_revised_exactly_when_its_text_changed(section: str) -> None:
    before = statements(_read(SPECS / "openapm-v0.1.md"))
    after = statements(_read(SPECS / "openapm-v1.0.0.md"))

    assert disposition_problems(ledger_rows(section), before, after) == []


def test_a_carried_row_whose_text_changed_is_caught() -> None:
    rows = {"req-pl-005": ["", "MUST", "6.5", "governance", "-", "-", "carried unchanged"]}

    assert disposition_problems(rows, {"req-pl-005": "old"}, {"req-pl-005": "new"}) == [
        "req-pl-005: its text changed at the cut, but the ledger says 'carried unchanged'"
    ]


def test_a_revised_row_whose_text_is_unchanged_is_caught() -> None:
    rows = {"req-mf-001": ["", "MUST", "4.1", "producer", "-", "-", "revised"]}

    assert disposition_problems(rows, {"req-mf-001": "same"}, {"req-mf-001": "same"}) == [
        "req-mf-001: its text is unchanged, but the ledger says 'revised'"
    ]


def test_the_cut_renames_are_not_a_revision() -> None:
    before = statements('<a id="req-x-001"></a>\nThe v0.1 rule; v0.2 may change it.\n')
    after = statements('<a id="req-x-001"></a>\nThe 1.0.0 rule; a later version may change it.\n')

    assert before == after
