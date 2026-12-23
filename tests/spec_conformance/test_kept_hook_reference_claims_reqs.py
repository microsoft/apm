"""A kept merged hook entry claims the script it runs in every #7711 spelling.

req-lk-024: "a file such a kept configuration still references counts as
claimed". Under a spaced HOME, APM writes a user-scope hook path as one
POSIX shell word: ``"$HOME"/...`` for a home-anchored target, or an escaped
absolute path. An entry the user edited is kept, so the script it runs must
stay claimed in either spelling. The oracle drives the claim owner
(``hook_merge_keeps.kept_script_claims``) directly.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from apm_cli.integration.hook_merge_keeps import kept_script_claims
from apm_cli.integration.targets import KNOWN_TARGETS, posix_shell_word
from tests.spec_conformance._helpers import assert_spec_contains

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]

_SCRIPT = ".claude/hooks/p/scripts/start.sh"


@pytest.mark.req("req-lk-024")
def test_spec_names_a_referenced_file_as_claimed() -> None:
    assert_spec_contains("such a kept configuration still references counts as claimed")


@pytest.mark.req("req-lk-024")
@pytest.mark.skipif(sys.platform == "win32", reason="the POSIX shell spellings of #7711")
@pytest.mark.parametrize("spelling", ["home-anchored", "escaped-absolute"])
def test_an_edited_entry_under_a_spaced_home_keeps_its_script_claimed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
) -> None:
    home = tmp_path / "John Doe"
    monkeypatch.setenv("HOME", str(home))
    target = KNOWN_TARGETS["claude"].for_scope(user_scope=True)
    script = home / _SCRIPT
    script.parent.mkdir(parents=True)
    script.write_text("echo ran\n", encoding="utf-8")
    prefix = '"$HOME"' if spelling == "home-anchored" else posix_shell_word(str(home))
    edited = {"hooks": [{"type": "command", "command": f"{prefix}/{_SCRIPT} --edited"}]}
    (home / ".claude" / "settings.json").write_text(
        json.dumps({"hooks": {"SessionStart": [edited]}}), encoding="utf-8"
    )

    held = kept_script_claims(home, target, "p", {"p"}, {_SCRIPT})

    assert held.target_paths == [script]
