"""The arguments a remedy repeats are the ones the user gave ``apm install`` (#7554)."""

from __future__ import annotations

import shlex

import pytest

from apm_cli.commands.install import install
from apm_cli.install.typed_command import bind_typed_install, typed_install_arguments


def _typed(*argv: str) -> str:
    with install.make_context("install", list(argv)) as ctx:
        bind_typed_install(ctx)
        return typed_install_arguments()


@pytest.mark.skipif("os.name == 'nt'", reason="shell words are quoted for POSIX shells")
@pytest.mark.parametrize(
    ("argv", "repeated"),
    [
        ([], []),
        (["./pkg", "--target", "claude"], ["./pkg", "--target", "claude"]),
        (["--target", "claude,cursor", "o/r"], ["o/r", "--target", "claude,cursor"]),
        (["./my pkg", "--global"], ["./my pkg", "-g"]),
        (["./{a}", "--skill", "x", "--skill", "*"], ["./{a}", "--skill", "x", "--skill", "*"]),
        (["o/r", "--no-policy", "--dev"], ["o/r", "--dev", "--no-policy"]),
        (["o/r", "--no-trust-bin", "--only", "apm"], ["o/r", "--only", "apm", "--no-trust-bin"]),
        (["--no-frozen"], ["--no-frozen"]),
        (["o/r", "--dry-run", "-v"], ["o/r"]),
        (["--policy", "org.yml"], ["--policy", "org.yml"]),
        (["--mcp", "x", "--url", "https://e.test", "--header", "Authorization=secret"], []),
    ],
)
def test_the_repeated_arguments_are_the_typed_ones(argv: list[str], repeated: list[str]) -> None:
    assert shlex.split(_typed(*argv)) == repeated


def test_a_credential_in_a_package_url_is_not_repeated() -> None:
    typed = _typed("https://user:s3cret-value@github.com/o/r")

    assert "s3cret-value" not in typed and "github.com/o/r" in typed


def test_the_arguments_end_with_the_command() -> None:
    assert _typed("o/r") == "o/r"
    assert typed_install_arguments() == ""
