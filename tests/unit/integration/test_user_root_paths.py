"""OpenCode's XDG user root is answered once per command and re-read per command (#5844).

PROMISE: P-LAW-links.scope_policy -- an XDG_CONFIG_HOME naming the default
root keeps the default root's link policy; the per-command memo never carries
an answer for one HOME into a later command run with another HOME.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.integration.targets import configured_user_root

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-links.scope_policy")]


def test_each_command_rereads_home_for_the_default_root_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    reads: list[Path] = []
    homes = iter([first, second])

    def home() -> Path:
        reads.append(current)
        return current

    monkeypatch.setattr(Path, "home", staticmethod(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(first / ".config"))

    current = next(homes)
    with invocation_scope():
        assert configured_user_root("opencode") is None
        assert configured_user_root("opencode") is None
    assert reads == [first]

    current = next(homes)
    with invocation_scope():
        assert configured_user_root("opencode") == first / ".config" / "opencode"
    assert reads == [first, second]
