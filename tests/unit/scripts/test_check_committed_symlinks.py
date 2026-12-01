"""Which committed symlink targets the Lint step refuses (#5696); the real-git run is in
tests/integration/test_committed_symlinks_lint.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-ci-validation-topology")]

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "check_committed_symlinks.py"


def _module():
    spec = importlib.util.spec_from_file_location("check_committed_symlinks", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


offence = _module().offence


@pytest.mark.parametrize(
    ("path", "target", "expected"),
    [
        ("link", "/abs/x", "absolute target"),
        ("link", "C:/Users/x", "absolute target"),
        ("link", "c:relative-to-drive", "absolute target"),
        ("link", "\\\\host\\share", "absolute target"),
        ("link", "..", "target resolves outside the repository"),
        ("a/link", "b/../../../x", "target resolves outside the repository"),
        ("a/b/link", "../../README.md", None),
        ("a/link", "./sibling", None),
        ("link", "dir/../README.md", None),
        ("link", "..\\outside", "target resolves outside the repository"),
        ("a/b/link", "..\\..\\..\\outside", "target resolves outside the repository"),
        ("a/link", "..\\../x", "target resolves outside the repository"),
        ("a/link", "b\\..\\..\\..\\x", "target resolves outside the repository"),
        ("a/b/link", "..\\README.md", None),
    ],
)
def test_absolute_and_escaping_targets_are_refused(
    path: str, target: str, expected: str | None
) -> None:
    assert offence(path, target) == expected
