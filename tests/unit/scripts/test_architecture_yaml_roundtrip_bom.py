"""Every round-trip apm.yml writer renders through the BOM keeper (#6774).

``contracts-tooling-yaml-roundtrip-bom`` covers three writers. The mutation
matrix carries one case per guard (the journaled publish); these cells drive
the rule on the other two bypass shapes through source overrides.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.architecture_linter.checks.contracts_yaml_roundtrip_bom import BOM_RULE
from scripts.architecture_linter.runner import run_selected_rules

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-frontmatter-bom-bounded-yaml")]

ROOT = Path(__file__).resolve().parents[3]
_YAML_IO = "src/apm_cli/utils/yaml_io.py"
_ADOPT = "src/apm_cli/adopt/manifest_edit.py"
_DUMP_KEEPER = "    text = yaml_roundtrip_for(path, data)\n"
_ADOPT_KEEPER = "    content = yaml_roundtrip_for(path, data)\n"


def _messages(overrides: dict[str, str] | None = None) -> list[tuple[str, str]]:
    report = run_selected_rules(ROOT, (BOM_RULE,), source_overrides=overrides)
    assert report.failures == ()
    return [(v.path, v.message) for v in report.violations if v.rule_id == BOM_RULE]


def test_the_writers_render_through_the_keeper() -> None:
    source = (ROOT / _YAML_IO).read_text(encoding="utf-8")

    assert source.count(_DUMP_KEEPER) == 1
    assert _messages() == []


def test_dump_yaml_roundtrip_rendering_without_the_keeper_is_refused() -> None:
    source = (ROOT / _YAML_IO).read_text(encoding="utf-8")
    assert source.count(_DUMP_KEEPER) == 1
    bypassed = source.replace(_DUMP_KEEPER, "    text = yaml_roundtrip_to_str(data)\n")

    assert _messages({_YAML_IO: bypassed}) == [
        (_YAML_IO, "dump_yaml_roundtrip must render through yaml_io.yaml_roundtrip_for")
    ]


def test_adopt_rendering_without_the_keeper_is_refused() -> None:
    source = (ROOT / _ADOPT).read_text(encoding="utf-8")
    assert source.count(_ADOPT_KEEPER) == 1
    bypassed = source.replace(_ADOPT_KEEPER, "    content = yaml_roundtrip_to_str(data)\n")

    messages = _messages({_ADOPT: bypassed})

    assert (_ADOPT, "write_manifest must render through yaml_io.yaml_roundtrip_for") in messages
    assert {path for path, _ in messages} == {_ADOPT}
    assert any("yaml_roundtrip_to_str drops a manifest's BOM" in message for _, message in messages)
