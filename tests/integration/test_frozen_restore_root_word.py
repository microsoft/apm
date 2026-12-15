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


@pytest.mark.skipif(os.name == "nt", reason="runs the printed word through a POSIX shell")
@pytest.mark.parametrize(
    "root",
    ["/tmp/out dir", '/tmp/out"dir', "/tmp/$NAME", "/tmp/{profile}", "/tmp/plain"],
    ids=["space", "quote", "dollar", "braces", "plain"],
)
def test_a_root_word_never_nests_a_single_quote_in_the_tip(tmp_path: Path, root: str):
    """RA-048: the tip wraps its command in single quotes, so the --root word never adds one
    (it would print 'apm install --no-frozen --root '/a b'' and read as broken); the word
    still runs as printed, literal."""
    import re
    import subprocess

    from apm_cli.install.local_edits import frozen_deployed_tip

    tip = frozen_deployed_tip([object()], [], repair="Tip: repair.", root=Path(root))
    quoted = re.search(r"then run '([^']*)' to restore the locked content", tip)
    assert quoted is not None, tip
    word = quoted.group(1).removeprefix("apm install --no-frozen --root ")

    echoed = subprocess.run(
        ["bash", "-c", f"printf '%s' {word}"],
        cwd=tmp_path,
        env={"PATH": os.environ.get("PATH", ""), "NAME": "expanded"},
        capture_output=True,
        text=True,
        check=True,
    )

    assert echoed.stdout == root, tip
    assert list(tmp_path.iterdir()) == []
