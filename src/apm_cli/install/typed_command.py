"""The arguments of the running ``apm install``, for a remedy that repeats it (#7554).

A refused first install leaves no apm.yml entry, so a bare ``apm install`` would not
install the package: the remedy names the packages and options the user gave.
"""

from __future__ import annotations

from typing import Any

# Bound for one command, in a plain list: the package copy runs in worker threads, which
# start with an empty context (as core.remediation's command scope, #7400).
_ARGUMENTS: list[str] = []
# A preview finishes no install, and output detail changes nothing a retry does.
_NOT_REPEATED = frozenset({"packages", "dry_run", "verbose"})


def bind_typed_install(ctx: Any) -> None:
    """Remember the install *ctx* parsed until it closes.

    ``--mcp`` is left out: its ``--env`` and ``--header`` values can hold secrets.
    """
    if ctx.params.get("mcp_name") is not None:
        return
    _ARGUMENTS.append(_typed_arguments(ctx))
    ctx.call_on_close(_ARGUMENTS.pop)


def typed_install_arguments() -> str:
    """The running install's packages and options as shell words; empty when none is bound."""
    return _ARGUMENTS[-1] if _ARGUMENTS else ""


def _typed_arguments(ctx: Any) -> str:
    import click
    from click.core import ParameterSource

    from apm_cli.install.manifest_journal import shell_words
    from apm_cli.utils.credential_rendering import redact_url_userinfo

    words = [redact_url_userinfo(package) for package in ctx.params.get("packages") or ()]
    for option in ctx.command.params:
        if (
            not isinstance(option, click.Option)
            or option.name in _NOT_REPEATED
            or ctx.get_parameter_source(option.name) is not ParameterSource.COMMANDLINE
        ):
            continue
        value = ctx.params.get(option.name)
        if option.is_flag:
            names = option.opts if value else option.secondary_opts
            # -g, the form every remedy prints; any other flag by its full name.
            words += ["-g"] if "-g" in names else names[:1]
        elif option.name == "target":
            words += ["--target", value if isinstance(value, str) else ",".join(value)]
        else:
            for item in value if isinstance(value, list | tuple) else (value,):
                words += [max(option.opts, key=len), str(item)]
    return shell_words(words)
