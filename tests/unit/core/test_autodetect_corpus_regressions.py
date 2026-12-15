"""#5955 corpus regression cells that need no option-A record (QL S2, green on main).

MATCH rows: a project whose root carries one harness's markers (or explicit
apm.yml targets) selects exactly that harness, and resolving writes nothing.
CONTROL rows: workflow files and prose about harnesses are not markers.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from apm_cli.core.errors import NoHarnessError
from apm_cli.core.target_detection import resolve_targets
from tests.lifecycle.scenarios._autodetect_corpus import load_corpus, materialize

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-effective-install-target-selection"),
]

_BY_ID = {entry.id: entry for entry in load_corpus()}
_MATCH = [_BY_ID[i] for i in ("C02", "C06", "C07", "C08", "C09", "C10", "C12", "C17")]
_CONTROL = [_BY_ID[i] for i in ("C03", "C19")]


def _declared_targets(project: Path) -> list[str] | None:
    manifest = project / "apm.yml"
    if not manifest.is_file():
        return None
    return (yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}).get("targets")


@pytest.mark.parametrize("entry", _MATCH, ids=[e.id for e in _MATCH])
def test_a_single_harness_project_selects_exactly_that_harness(tmp_path: Path, entry) -> None:
    project = tmp_path / "project"
    materialize(entry, project, tmp_path / "home")
    before = sorted(os.walk(project))

    resolved = resolve_targets(project, yaml_targets=_declared_targets(project))

    assert resolved.targets == list(entry.expected.targets)
    assert sorted(os.walk(project)) == before


@pytest.mark.parametrize("entry", _CONTROL, ids=[e.id for e in _CONTROL])
def test_workflows_and_prose_are_never_harness_markers(tmp_path: Path, entry) -> None:
    project = tmp_path / "project"
    materialize(entry, project, tmp_path / "home")
    before = sorted(os.walk(project))

    with pytest.raises(NoHarnessError):
        resolve_targets(project, yaml_targets=_declared_targets(project))

    assert sorted(os.walk(project)) == before
