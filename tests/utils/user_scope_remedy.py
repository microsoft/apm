"""Read the user-scope remedy an MCP skip notice prints, to follow it exactly (#6673).

The command sits alone on the line after ``run:`` and is read from the raw
output, never from joined lines, so a remedy split across lines cannot pass.
The earlier quoted form (``... with 'apm install -g'``) is read too, so the same
cell runs red against a build that prints it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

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
