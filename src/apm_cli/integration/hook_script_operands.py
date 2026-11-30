"""Which script a hook command runs, and whether its path lies outside the package.

A script path is the first operand of an interpreter (``python3 /opt/x.py``,
``node22 x.js``, ``source x.sh``, also behind ``sudo``, ``nohup``, ``exec``,
``env`` or ``uv run``) or a program word that names a script file
(``/opt/x.sh``). Other program words (``/usr/bin/env``) and later arguments
(``> /tmp/log``, data files) are command text. Every shell list, pipeline and
substitution segment is read; quoting, backslash escapes and comments are
honoured (#5565). The caller decides whether a script word is outside.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePosixPath

from apm_cli.utils.path_security import is_anchored_path

# Stands in for a plugin-root reference the caller already proved contained.
CONTAINED_REFERENCE = "APM_CONTAINED_SCRIPT"
OutsideCheck = Callable[[str], bool]

_INTERPRETER = re.compile(
    r"(?:bash|bun|deno|node|nodejs|perl|powershell|pwsh|python|ruby|sh|zsh)[0-9.]*|source|\."
)
_VERSION_SUFFIX = re.compile(r"[0-9.]+$")
_SCRIPT_SUFFIXES = frozenset(
    (".bash", ".bat", ".cjs", ".cmd", ".js", ".mjs", ".pl", ".ps1", ".py", ".rb", ".sh", ".ts")
)
_HOME_RELATIVE = re.compile(r"(?:~|\$HOME|\$\{HOME\})(?:[\\/]|$)")
_SEPARATORS = frozenset(";&|()\r\n")


@dataclass(frozen=True)
class _Options:
    """An option grammar: the next word is a value, a script, or an inline command."""

    values: frozenset[str] = frozenset()
    scripts: frozenset[str] = frozenset()  # preloaded scripts; the operand still follows
    script_operand: frozenset[str] = frozenset()  # the value is the script operand
    inline: frozenset[str] = frozenset()
    no_script: frozenset[str] = frozenset()
    subcommands: frozenset[str] = frozenset()
    caseless: bool = False
    assignments: bool = False


_INTERPRETERS = {
    "shell": _Options(values=frozenset(("-o", "-O", "+o", "+O")), inline=frozenset(("-c",))),
    "pwsh": _Options(
        values=frozenset(
            ("-executionpolicy", "-ep", "-ex", "-workingdirectory", "-wd", "-windowstyle")
        )
        | frozenset(("-version", "-configurationname", "-outputformat", "-inputformat")),
        script_operand=frozenset(("-file", "-f")),
        inline=frozenset(("-command", "-c")),
        caseless=True,
    ),
    "python": _Options(
        values=frozenset(("-W", "-X", "--check-hash-based-pycs")),
        no_script=frozenset(("-c", "-m")),
    ),
    "node": _Options(
        values=frozenset(("--input-type", "--title", "--inspect-port", "--conditions", "-C")),
        scripts=frozenset(("-r", "--require", "--import", "--loader", "--experimental-loader")),
        no_script=frozenset(("-e", "--eval", "-p", "--print")),
        subcommands=frozenset(("run",)),
    ),
    "ruby": _Options(values=frozenset(("-I", "-r", "-C", "-E")), no_script=frozenset(("-e",))),
    "perl": _Options(no_script=frozenset(("-e", "-E"))),
    "source": _Options(),
}
_FAMILIES = {
    "bash": "shell",
    "sh": "shell",
    "zsh": "shell",
    "pwsh": "pwsh",
    "powershell": "pwsh",
    "python": "python",
    "node": "node",
    "nodejs": "node",
    "bun": "node",
    "deno": "node",
    "ruby": "ruby",
    "perl": "perl",
    "source": "source",
    ".": "source",
}
# Wrappers run the next word as the program; these options take a value.
_WRAPPERS = {
    "command": _Options(),
    "nohup": _Options(),
    "exec": _Options(values=frozenset(("-a",))),
    "nice": _Options(values=frozenset(("-n", "--adjustment"))),
    "time": _Options(values=frozenset(("-o", "--output", "-f", "--format"))),
    "env": _Options(
        values=frozenset(("-u", "--unset", "-C", "--chdir", "-P")),
        inline=frozenset(("-S", "--split-string")),
        assignments=True,
    ),
    "sudo": _Options(
        values=frozenset(("-u", "-g", "-h", "-p", "-C", "-U", "-r", "-t", "-D", "-R", "-T"))
        | frozenset(("--user", "--group", "--host", "--prompt", "--chdir", "--other-user")),
        assignments=True,
    ),
    "uv run": _Options(
        values=frozenset(("--python", "-p", "--with", "--with-requirements", "--with-editable"))
        | frozenset(("--project", "--directory", "--env-file", "--extra", "--group"))
        | frozenset(("--package", "--index", "--default-index", "--index-url")),
    ),
}


def is_rooted_outside(word: str) -> bool:
    """Return whether *word* is anchored at a root, drive, share or home directory."""
    return is_anchored_path(word) or _HOME_RELATIVE.match(word) is not None


def _program_name(word: str) -> str:
    """Return a command word's lower-case program name without a Windows suffix."""
    name = word.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name.removesuffix(".exe")


def _segments(command: str) -> list[str]:
    """Split *command* at list, pipeline and substitution boundaries outside quotes.

    ``$(...)`` and backticks run a command even inside double quotes: they split
    there too, and quoting restarts inside them. A backslash escapes the next
    character outside single quotes, and an unquoted ``#`` starting a word
    comments out the rest of its line.
    """
    segments: list[str] = []
    current: list[str] = []
    outer: list[str] = []  # the quote each open substitution interrupted
    quote = ""
    index = 0
    while index < len(command):
        char = command[index]
        if char == "\\" and quote != "'":
            current.append(command[index : index + 2])
            index += 2
            continue
        if not quote and char == "#" and (not current or current[-1].isspace()):
            ends = [
                end for end in (command.find("\n", index), command.find("\r", index)) if end >= 0
            ]
            index = min(ends, default=len(command))
            continue
        boundary = True
        if quote != "'" and command.startswith("$(", index):
            outer.append(quote)
            quote = ""
            index += 1
        elif quote != "'" and char == "`":
            if outer and outer[-1].startswith("`"):
                quote = outer.pop()[1:]
            else:
                outer.append("`" + quote)
                quote = ""
        elif not quote and char == ")" and outer and not outer[-1].startswith("`"):
            quote = outer.pop()
        elif quote:
            quote = "" if char == quote else quote
            boundary = False
        elif char in "'\"":
            quote = char
            boundary = False
        else:
            boundary = char in _SEPARATORS
        if boundary:
            segments.append("".join(current))
            current = []
        else:
            current.append(char)
        index += 1
    segments.append("".join(current))
    return segments


def _words(segment: str) -> list[str]:
    """Return shell words with quotes removed and backslashes kept (Windows paths)."""
    lexer = shlex.shlex(segment, posix=True)
    lexer.whitespace_split = True
    lexer.escape = ""
    lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError:
        return [word.strip("\"'") for word in segment.split()]


def _scan(
    grammar: _Options, words: list[str], outside: OutsideCheck
) -> tuple[int, str | None, bool]:
    """Walk *grammar*'s options; return (operand index, outside script, decided)."""
    index = 0
    while index < len(words):
        word = words[index]
        option = word.lower() if grammar.caseless else word
        value = words[index + 1] if index + 1 < len(words) else ""
        if option in grammar.no_script:
            return len(words), None, True
        if option in grammar.inline:
            return len(words), outside_script_path(value, outside) if value else None, True
        if option in grammar.script_operand:
            return len(words), value if value and outside(value) else None, True
        if option in grammar.scripts:
            if value and outside(value):
                return len(words), value, True
            index += 2
        elif option in grammar.values:
            index += 2
        elif word.startswith(("-", "+")) or (grammar.assignments and "=" in word):
            index += 1
        else:
            return index, None, False
    return index, None, False


def _segment_script(segment: str, outside: OutsideCheck) -> str | None:
    """Return the outside script one command segment runs, if any."""
    words = _words(segment)
    while words:
        name = _program_name(words[0])
        key = "uv run" if name == "uv" and words[1:2] == ["run"] else name
        wrapper = _WRAPPERS.get(key)
        if wrapper is None:
            break
        index, script, decided = _scan(wrapper, words[2 if key == "uv run" else 1 :], outside)
        if decided:
            return script
        words = words[(2 if key == "uv run" else 1) + index :]
    if not words:
        return None
    program, name = words[0], _program_name(words[0])
    if _INTERPRETER.fullmatch(name):
        grammar = _INTERPRETERS[_FAMILIES[_VERSION_SUFFIX.sub("", name) or name]]
        rest = words[1:]
        index, script, decided = _scan(grammar, rest, outside)
        if decided:
            return script
        if index < len(rest) and rest[index] in grammar.subcommands:
            index += 1 + _scan(grammar, rest[index + 1 :], outside)[0]
        return rest[index] if index < len(rest) and outside(rest[index]) else None
    suffix = PurePosixPath(program.replace("\\", "/")).suffix.lower()
    return program if suffix in _SCRIPT_SUFFIXES and outside(program) else None


def outside_script_path(command: str, outside: OutsideCheck) -> str | None:
    """Return the first script any segment of *command* runs from outside the package."""
    for segment in _segments(command):
        script = _segment_script(segment, outside)
        if script is not None:
            return script
    return None
