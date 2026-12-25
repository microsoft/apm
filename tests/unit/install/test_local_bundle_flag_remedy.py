"""The local-bundle flag refusal prints its command in this platform's quoting (#7538)."""

from __future__ import annotations

import os

import click
import pytest

from apm_cli.commands.install import install
from apm_cli.install.local_bundle_flags import without_flags_remedy

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-outcome.printed_remedy_converges")]


@pytest.mark.parametrize(
    ("system", "printed"),
    [
        ("nt", "apm install --target claude .\\dist\\my-pkg.zip"),
        ("posix", "apm install --target claude '.\\dist\\my-pkg.zip'"),
    ],
    ids=["windows", "posix"],
)
def test_the_printed_command_quotes_words_for_this_platform_s_shell(
    monkeypatch: pytest.MonkeyPatch, system: str, printed: str
) -> None:
    """#7538 review: cmd.exe takes single quotes literally, so on Windows the bundle
    path prints as cmd reads it (the one quoting rule, manifest_journal.shell_words);
    a POSIX shell gets it single-quoted."""
    with click.Context(install, info_name="install") as ctx:
        ctx.meta["apm_raw_args"] = [
            "install",
            "--target",
            "claude",
            ".\\dist\\my-pkg.zip",
            "--update",
        ]
        monkeypatch.setattr(os, "name", system)
        remedy = without_flags_remedy(["--update"])
        monkeypatch.undo()

    assert f"'{printed}'" in remedy or f'"{printed}"' in remedy, remedy
