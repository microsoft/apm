"""The options typed on the running install, as a printed retry repeats them (#7593).

One owner decides which ``apm install`` options a retry names. Every option is listed
below, in :data:`REPEATED` or, with the reason, in :data:`NOT_REPEATED`; a unit test
fails for an option in neither, so a new one cannot be dropped unnoticed.
"""

from __future__ import annotations

from types import MappingProxyType

# Each changes what the install does and applies to this command only.
REPEATED = (
    "target",
    "runtime",
    "exclude",
    "only",
    "alias",
    "legacy_skill_paths",
    "policy_source",
    "no_policy",
    "audit_mode",
    "no_audit",
    "force",
    "trust_bin",
    "trust_transitive_mcp",
    "update",
    "refresh",
    "accept_ref_change",
    "use_ssh",
    "use_https",
    "allow_protocol_fallback",
    "auth_first",
    "allow_insecure",
    "allow_insecure_hosts",
)

_MCP_ENTRY = "describes the server --mcp adds, which installs no bundle"
_PACKAGE = "applies to the package arguments; typed_install_packages repeats it with them"
NOT_REPEATED = MappingProxyType(
    {
        "global_": "core/remediation.py adds the command's scope to every remedy",
        "root": "core/remediation.py adds the command's --root to every remedy",
        "frozen": "a fresh copy may need a new lock record; core/remediation.py adds "
        "--no-frozen where CI freezes installs",
        "dry_run": "the step installs",
        "verbose": "changes only what is printed",
        "parallel_downloads": "changes only the speed",
        "dev": _PACKAGE,
        "skill_names": _PACKAGE,
        "mcp_name": _MCP_ENTRY,
        "transport": _MCP_ENTRY,
        "url": _MCP_ENTRY,
        "env_pairs": _MCP_ENTRY,
        "header_pairs": _MCP_ENTRY,
        "mcp_version": _MCP_ENTRY,
        "registry_url": _MCP_ENTRY,
    }
)


def typed_install_options() -> list[tuple[str, str | None]] | None:
    """``(option, value)`` for each :data:`REPEATED` option the running command was given.

    A flag has the value ``None``. The policy is the source the command enforces, never
    with a credential. ``None`` outside an install or update, such as in a worker thread.
    """
    import click

    from ..policy.explicit_source import printable_explicit_policy_source

    ctx = click.get_current_context(silent=True)
    if ctx is None or ctx.command.name not in ("install", "update"):
        return None
    params = {param.name: param for param in ctx.command.params}
    typed: list[tuple[str, str | None]] = []
    for name in REPEATED:
        value = ctx.params.get(name)
        if name == "policy_source":
            value = printable_explicit_policy_source()
        elif name == "target" and isinstance(value, list | tuple):
            value = ",".join(value)
        if name not in params or value is None:
            continue
        option, off = params[name].opts[0], params[name].secondary_opts
        if isinstance(value, bool):
            if value or off:
                typed.append((option if value else off[0], None))
        elif isinstance(value, list | tuple):
            typed.extend((option, str(item)) for item in value)
        elif value:
            typed.append((option, str(value)))
    return typed


def typed_install_packages() -> list[str] | None:
    """The package arguments of the running ``apm install`` with the options that apply to
    them (``--dev``, ``--skill``), as a retry repeats them (5047455894).

    ``[]`` for ``apm update`` or an install with no package argument; ``None`` outside an
    install or update, such as in a worker thread.
    """
    import click

    ctx = click.get_current_context(silent=True)
    if ctx is None or ctx.command.name not in ("install", "update"):
        return None
    packages = [str(p) for p in ctx.params.get("packages") or ()]
    if ctx.command.name != "install" or not packages:
        return []
    # A leading dash would read as an option in the printed command.
    words = [f"./{p}" if p.startswith("-") else p for p in packages]
    if ctx.params.get("dev"):
        words.append("--dev")
    for skill in ctx.params.get("skill_names") or ():
        words += ["--skill", str(skill)]
    return words
