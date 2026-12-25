"""Local bundle install: refuse resolver flags and name the command to run (#7538).

A local bundle is an imperative deploy, so the resolver flags do not apply.
The refusal prints this command line without them, from the remediation
catalog, so the next step converges.
"""

from __future__ import annotations

from typing import Any

import click

from ..core import remediation
from ..utils.credential_rendering import redact_url_userinfo
from .errors import LocalBundleFlagRefusal
from .manifest_journal import shell_words
from .noop_diff import invocation_argv


def refuse_rejected_flags(rejected_flags: dict[str, Any], bundle_arg: str) -> None:
    """Refuse the flags a local bundle install does not take, naming what to run (#7538).

    One consolidated error, in CLI declaration order (not alphabetised) -- M-cli-3.
    """
    bad = [name for name, value in rejected_flags.items() if value]
    if bad:
        raise LocalBundleFlagRefusal(
            "The following flag(s) are not valid with a local bundle install "
            f"({bundle_arg}): {', '.join(bad)}.\n"
            "Local-bundle install is an imperative deploy and does not "
            "interact with the dependency resolver or registry machinery; "
            "bundle .mcp.json metadata is handled separately.\n" + without_flags_remedy(bad)
        )


def without_flags_remedy(bad: list[str]) -> str:
    """The refusal's next step: this command line without the *bad* flags (#7538).

    Built from the install arguments the root group parsed, so ``-g`` and
    ``--target`` stay as typed; each rejected option is dropped with its value, and
    a kept option keeps its value even when it reads like a flag. Words print as
    typed, in this platform's quoting; only a URL loses its credentials and query.
    """
    hint = "\nTo pick skills, declare the package in apm.yml with a skills: selection."
    hint = hint if "--skill" in bad else ""
    argv = invocation_argv()
    ctx = click.get_current_context(silent=True)
    if not argv or "install" not in argv or ctx is None:
        return f"Run the same command without {', '.join(bad)}.{hint}"
    options = {
        name: param
        for param in ctx.command.params
        if isinstance(param, click.Option) and any(flag in param.opts for flag in bad)
        for name in (*param.opts, *param.secondary_opts)
    }
    kept: list[str] = []
    words = iter(argv[argv.index("install") + 1 :])
    for word in words:
        if word == "--":
            kept += [word, *words]
            break
        param = options.get(word.split("=", 1)[0])
        takes = param is not None and "=" not in word and not (param.is_flag or param.count)
        values = [next(words, None) for _ in range(param.nargs)] if takes else []
        values = [value for value in values if value is not None]
        if param is None or not any(flag in param.opts for flag in bad):
            kept += [word, *values]
    shown = shell_words([_shown(word) for word in kept])
    remedy = remediation.LOCAL_BUNDLE_WITHOUT_FLAGS.bind(args=shown, flags=", ".join(bad))
    return f"{remedy.sentence()}{hint}"


def _shown(word: str) -> str:
    """A URL without its credentials and query; any other word (a path) as typed."""
    return redact_url_userinfo(word, drop_query=True) if "://" in word else word
