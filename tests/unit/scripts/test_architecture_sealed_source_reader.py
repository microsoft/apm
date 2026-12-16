"""Architecture rule install-deployment-sealed-source-reader: the exempt marker (#6704)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.architecture_linter.runner import run_selected_rules

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-integrity.deployed_bytes_verified"),
]

_ROOT = Path(__file__).resolve().parents[3]
_RULE_ID = "install-deployment-sealed-source-reader"
_PATH = "src/apm_cli/integration/prompt_integrator.py"
_OLD = "        content = read_package_text(source)\n"


def _messages(new: str) -> list[str]:
    source = (_ROOT / _PATH).read_text(encoding="utf-8")
    assert source.count(_OLD) == 1
    report = run_selected_rules(
        _ROOT, {_RULE_ID}, source_overrides={_PATH: source.replace(_OLD, new, 1)}
    )
    assert report.failures == ()
    return [v.message for v in report.violations if v.rule_id == _RULE_ID and v.path == _PATH]


def test_an_unmarked_new_raw_read_fails_and_names_both_remedies() -> None:
    messages = _messages('        content = source.read_text(encoding="utf-8")\n')
    assert len(messages) == 1
    assert "utils/sealed_probe" in messages[0]
    assert "# sealed-source-exempt: <reason>" in messages[0]


def test_a_marked_raw_read_with_a_reason_is_not_counted() -> None:
    marked = (
        '        content = source.read_text(encoding="utf-8")  # sealed-source-exempt: a test\n'
    )
    assert _messages(marked) == []


def test_a_marker_without_a_reason_fails() -> None:
    marked = '        content = source.read_text(encoding="utf-8")  # sealed-source-exempt:\n'
    assert _messages(marked) == ["sealed-source-exempt needs a reason after the colon"]


def test_a_path_open_read_of_a_package_source_fails() -> None:
    messages = _messages(
        '        with source.open(encoding="utf-8") as handle:\n'
        "            content = handle.read()\n"
    )
    assert len(messages) == 1
    assert "utils/sealed_probe" in messages[0]


@pytest.mark.parametrize(
    "imported",
    [
        "        from shutil import copyfile as clone\n"
        '        clone(source, source.with_suffix(".bak"))\n',
        '        import shutil as sh\n        sh.copyfile(source, source.with_suffix(".bak"))\n',
    ],
    ids=["from-import", "module-alias"],
)
def test_a_reader_bound_by_import_is_counted(imported: str) -> None:
    messages = _messages(imported + _OLD)
    assert len(messages) == 1
    assert "utils/sealed_probe" in messages[0]


@pytest.mark.parametrize(
    "helper",
    [
        "        from apm_cli.utils.path_security import read_regular_file\n"
        '        content = read_regular_file(source).decode("utf-8")\n',
        "        from apm_cli.utils import path_security\n"
        '        content = path_security.read_regular_file(source).decode("utf-8")\n',
    ],
    ids=["read-regular-file", "module-attribute"],
)
def test_a_package_read_through_the_regular_file_helper_is_counted(helper: str) -> None:
    messages = _messages(helper)
    assert len(messages) == 1
    assert "utils/sealed_probe" in messages[0]
