"""A looping CODEX_HOME / COPILOT_HOME is refused by name; other errors surface (#5648).

PROMISE: P-LAW-links.scope_policy -- a configured user root that is a symlink
loop is refused with the one named loop refusal; an unreadable root is not
reported as a loop.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from apm_cli.integration.targets import _resolve_configured_root
from apm_cli.utils.path_security import SymlinkedDeployError, strip_extended_prefix_text

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-links.scope_policy"),
    pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink"),
]

_LOOP = "It is a symlink loop: point it at a real directory or file, or remove it, then retry."


def test_a_looping_configured_root_is_refused_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    root = tmp_path / ".codex"
    (tmp_path / "a").symlink_to(tmp_path / "b")
    (tmp_path / "b").symlink_to(tmp_path / "a")
    root.symlink_to(tmp_path / "a")

    with pytest.raises(SymlinkedDeployError) as refused:
        _resolve_configured_root(root)

    assert str(refused.value) == (
        f"Refusing deployment through a symlinked path component: .codex -> {strip_extended_prefix_text(os.readlink(root))}. {_LOOP}"
    )


def test_an_unreadable_configured_root_is_not_reported_as_a_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AUD: EACCES (and any OSError but ELOOP) surfaces as before, never as a loop."""
    monkeypatch.setenv("HOME", str(tmp_path))

    def denied(self: Path, strict: bool = False) -> Path:
        raise PermissionError(errno.EACCES, "Permission denied", str(self))

    monkeypatch.setattr(Path, "resolve", denied)

    with pytest.raises(PermissionError) as raised:
        _resolve_configured_root(tmp_path / ".codex")

    assert raised.value.errno == errno.EACCES
    assert "symlink loop" not in str(raised.value)
