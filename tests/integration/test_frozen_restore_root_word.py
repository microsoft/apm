"""The frozen restore tip prints --root as one literal shell word (RA-020, #6680).

A shell reads the printed word back as the same path: a double quote, $NAME or
{braces} in it neither breaks the command nor expands.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-outcome.status_matches_state")]


def _printed_restore(tip: str) -> str:
    """The command the frozen restore tip prints, exactly as printed."""
    return tip.split("then run '", 1)[1].rsplit("' to restore the locked content", 1)[0]


@pytest.mark.skipif(os.name == "nt", reason="runs the printed word through a POSIX shell")
@pytest.mark.parametrize(
    "root", ['/tmp/out"dir', "/tmp/$NAME", "/tmp/{profile}"], ids=["quote", "dollar", "braces"]
)
def test_a_root_path_prints_one_literal_word_that_runs_as_printed(tmp_path: Path, root: str):
    """A --root path is one literal shell word (shlex.quote), bound through a placeholder:
    a double quote, $NAME or {braces} neither breaks the command nor expands (RA-020)."""
    import subprocess

    from apm_cli.install.local_edits import frozen_deployed_tip

    tip = frozen_deployed_tip([object()], [], repair="Tip: repair.", root=Path(root))
    command = _printed_restore(tip)
    assert command.startswith("apm install --no-frozen --root "), tip
    word = command[len("apm install --no-frozen --root ") :]

    echoed = subprocess.run(
        ["bash", "-c", f"printf '%s' {word}"],
        cwd=tmp_path,
        env={"PATH": os.environ.get("PATH", ""), "NAME": "expanded"},
        capture_output=True,
        text=True,
        check=True,
    )

    assert echoed.stdout == root
    assert list(tmp_path.iterdir()) == []
