"""Read the user-scope remedy an MCP skip notice prints, to follow it exactly (#6673).

The command sits alone on the line after ``run:`` and is read from the raw
output, never from joined lines, so a remedy split across lines cannot pass.
The earlier quoted form (``... with 'apm install -g'``) is read too, so the same
cell runs red against a build that prints it.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from urllib.parse import ParseResult, urlparse

_LEAD = re.compile(
    r"to install it at user scope, "
    r"(?:set (?P<variables>.+?) in the environment, (?:then )?)?"
    r"(?:copy the server's declaration under dependencies\.mcp into (?P<manifest>\S+), then )?"
    r"run:$"
)
_EARLIER = re.compile(
    r"(?:to install it at user scope, run|install it at user scope with) '(?P<command>apm [^']+)'",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PrintedRemedy:
    command: str
    manifest: str | None = None
    variables: str | None = None


def printed_user_scope_remedies(output: str) -> list[PrintedRemedy]:
    """Every user-scope remedy in *output* (stdout plus stderr, as printed).

    The lead may wrap; the command is the whole next physical line.
    """
    lines = output.splitlines()
    found = []
    for at, line in enumerate(lines[:-1]):
        if not line.rstrip().endswith("run:"):
            continue
        lead = _LEAD.search(" ".join(" ".join(lines[max(0, at - 6) : at + 1]).split()))
        command = lines[at + 1].strip()
        if lead and command.startswith("apm "):
            found.append(PrintedRemedy(command, lead["manifest"], lead["variables"]))
    if found:
        return found
    return [PrintedRemedy(m["command"]) for m in _EARLIER.finditer(" ".join(output.split()))]


# Stands in for the printed registry URL, so argv keeps every token in place.
REGISTRY_SLOT = "<registry>"


def registry_flag(command: str) -> tuple[ParseResult, list[str]]:
    """The parsed ``--registry`` URL of a printed remedy and its argv with the URL slotted.

    The URL is compared apart (:func:`same_registry`); its value becomes
    :data:`REGISTRY_SLOT` in place, so the argv oracle still sees where the flag
    sits and a misplaced one (``--target --registry URL codex``) cannot pass (#6738).
    ``--registry`` is an ``install`` option, so the remedy must start ``apm install``
    and name it after the subcommand; anything else raises ``ValueError``.
    """
    argv = shlex.split(command)
    if argv[:2] != ["apm", "install"] or "--registry" not in argv[2:-1]:
        raise ValueError(f"not an 'apm install ... --registry URL' remedy: {command!r}")
    at = argv.index("--registry", 2)
    return urlparse(argv[at + 1]), [*argv[: at + 1], REGISTRY_SLOT, *argv[at + 2 :]]


def same_registry(printed: ParseResult, expected: str) -> bool:
    """Whether *printed* names the registry *expected*, compared on parsed components.

    Userinfo, path parameters, query and fragment are compared too, so a printed
    credential or a different endpoint never matches.
    """

    def parts(url: ParseResult) -> tuple:
        return (
            url.scheme,
            url.username,
            url.password,
            url.hostname,
            url.port,
            url.path.rstrip("/"),
            url.params,
            url.query,
            url.fragment,
        )

    return parts(printed) == parts(urlparse(expected))
