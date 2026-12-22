"""Argv ``--`` boundary helpers shared by the install and mcp commands.

Click's ``nargs=-1`` silently swallows the ``--`` separator and merges
everything after it into the positional argument tuple.  For
``apm install --mcp foo -- npx -y srv`` we cannot distinguish that from
``apm install --mcp foo npx -y srv`` once Click is done parsing.

We therefore inspect ``sys.argv`` ourselves to detect the boundary and
extract the post-``--`` portion as the stdio command argv.  ``--`` IS
present in ``sys.argv`` even though Click strips it from the parsed
arguments.  The pre-``--`` portion is used to flag conflicts.

``_get_invocation_argv`` exists as a tiny seam so tests using
``CliRunner`` (which does not modify ``sys.argv``) can patch it without
resorting to ``monkeypatch.setattr('sys.argv', ...)``.
"""

import sys


def _get_invocation_argv():
    """Return the process invocation argv. Wrapped for test injection."""
    return sys.argv


def _split_argv_at_double_dash(argv):
    """Return ``(clean_argv, command_argv_tuple)``.

    If ``--`` is not present, ``command_argv_tuple`` is ``()``.
    """
    if "--" not in argv:
        return argv, ()
    idx = argv.index("--")
    return argv[:idx], tuple(argv[idx + 1 :])


# The install options a printed rerun keeps: what to install and where. Every other
# option (--header, --env, --url, --no-policy, --dry-run, ...) is dropped with its value.
_RERUN_OPTIONS = frozenset(
    {
        *("-g", "--global", "--target", "-t", "--runtime", "--dev", "--as"),
        *("--skill", "--only", "--exclude", "--root"),
    }
)


def invoked_install_command():
    """The ``apm install`` command this run was invoked with, safe to print as a next step:
    its package arguments (credentials stripped from a URL) and only :data:`_RERUN_OPTIONS`.
    ``None`` when this run is not an install, so a caller keeps its catalog command."""
    import shlex

    import click

    from apm_cli.install.noop_diff import invocation_argv
    from apm_cli.utils.credential_rendering import redact_url_userinfo

    ctx = click.get_current_context(silent=True)
    while ctx is not None and ctx.info_name != "install":
        ctx = ctx.parent
    raw = invocation_argv()
    if ctx is None or not raw or "install" not in raw:
        return None
    params = {opt: param for param in ctx.command.params for opt in param.opts}
    kept, rest = [], list(raw[raw.index("install") + 1 :])
    while rest:
        word = rest.pop(0)
        if word == "--":
            break  # an MCP stdio command line: never echoed
        if word == "-" or not word.startswith("-"):
            kept.append(redact_url_userinfo(word, drop_query=True))
            continue
        if not word.startswith("--") and len(word) > 2:  # -tclaude, -gtclaude
            kept += _short_cluster(word[1:], rest, params)
            continue
        name, has_value = word.split("=", 1)[0], "=" in word
        param = params.get(name)
        takes_value = param is not None and not getattr(param, "is_flag", False)
        value = [rest.pop(0)] if takes_value and not has_value and rest else []
        if name in _RERUN_OPTIONS:
            kept += [word, *value]
    return shlex.join(["apm", "install", *kept])


def as_invoked_install(remedy):
    """*remedy* run as :func:`invoked_install_command` when this run is an install."""
    command = invoked_install_command()
    return remedy if command is None else remedy.with_command(command)


def _short_cluster(letters, rest, params):
    """A short-option cluster as Click reads it: flags, then at most one option that
    takes the rest of the word (or the next word) as its value; kept options expanded."""
    kept = []
    for index, letter in enumerate(letters):
        name = f"-{letter}"
        param = params.get(name)
        if param is None:
            break
        if getattr(param, "is_flag", False) or getattr(param, "count", False):
            kept += [name] if name in _RERUN_OPTIONS else []
            continue
        value = letters[index + 1 :] or (rest.pop(0) if rest else "")
        kept += [name, value] if name in _RERUN_OPTIONS and value else []
        break
    return kept
