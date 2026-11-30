"""Which script a hook command runs, and whether its path lies outside any package.

A script path is the first operand of an interpreter (``python3 /opt/x.py``,
``node22 x.js``, ``source x.sh``, also behind ``sudo``, ``nohup``, ``exec``,
``env`` or ``uv run``) or a program word that names a script file
(``/opt/x.sh``). Other program words (``/usr/bin/env``) and later arguments
(``> /tmp/log``, data files) are command text. Every shell list, pipeline and
substitution segment is read; quoting is honoured (#5565).
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import PurePosixPath

from apm_cli.utils.path_security import is_anchored_path

# Stands in for a plugin-root reference the caller already proved contained.
CONTAINED_REFERENCE = "APM_CONTAINED_SCRIPT"
_INTERPRETER = re.compile(
    r"(?:bash|bun|deno|node|nodejs|perl|powershell|pwsh|python|ruby|sh|zsh)[0-9.]*|source|\."
)
_WRAPPERS = frozenset(("command", "env", "exec", "nice", "nohup", "sudo", "time"))
_SCRIPT_SUFFIXES = frozenset(
    (".bash", ".bat", ".cjs", ".cmd", ".js", ".mjs", ".pl", ".ps1", ".py", ".rb", ".sh", ".ts")
)
# Interpreter options by family: the next word is a value, a script, or an
# inline command; some options mean the interpreter runs no script file.
_SHELLS = frozenset(("bash", "sh", "zsh"))


@dataclass(frozen=True)
class _Options:
    values: frozenset[str] = frozenset()
    scripts: frozenset[str] = frozenset()
    inline: frozenset[str] = frozenset()
    no_script: frozenset[str] = frozenset()


_SHELL_OPTIONS = _Options(values=frozenset(("-o", "-O", "+o", "+O")), inline=frozenset(("-c",)))
_PWSH_OPTIONS = _Options(
    values=frozenset(
        ("-executionpolicy", "-ep", "-ex", "-workingdirectory", "-wd", "-windowstyle", "-version")
    ),
    scripts=frozenset(("-file", "-f")),
    inline=frozenset(("-command", "-c")),
)
_OTHER_OPTIONS = _Options(
    values=frozenset(("-W", "-X", "-I", "--env-file", "--input-type", "--title")),
    scripts=frozenset(("-r", "--require", "--import", "--loader")),
    no_script=frozenset(("-c", "-m", "-e", "--eval", "-p", "--print")),
)
_HOME_RELATIVE = re.compile(r"(?:~|\$HOME|\$\{HOME\})(?:[\\/]|$)")
_PARENT_RELATIVE = re.compile(r"\.\.(?:[\\/]|$)")
_SEPARATORS = frozenset(";&|()\r\n")


def _program_name(word: str) -> str:
    """Return a command word's lower-case program name without a Windows suffix."""
    name = word.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name.removesuffix(".exe")


def _outside(word: str) -> bool:
    """Return whether a script word names a path outside any package."""
    return (
        is_anchored_path(word)
        or _HOME_RELATIVE.match(word) is not None
        or _PARENT_RELATIVE.match(word) is not None
    )


def _segments(command: str) -> list[str]:
    """Split *command* at list, pipeline and substitution boundaries outside quotes.

    ``$(...)`` and backticks run a command even inside double quotes: they split
    there too, and quoting restarts inside them. Nothing splits inside single
    quotes.
    """
    segments: list[str] = []
    current: list[str] = []
    outer: list[str] = []  # the quote each open substitution interrupted
    quote = ""
    index = 0
    while index < len(command):
        char = command[index]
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


def _program_index(words: list[str]) -> int:
    """Skip wrappers, their options and environment assignments."""
    index = 0
    while index < len(words):
        name = _program_name(words[index])
        if name == "uv" and words[index + 1 : index + 2] == ["run"]:
            index += 2
        elif name in _WRAPPERS:
            index += 1
        else:
            return index
        while index < len(words) and ("=" in words[index] or words[index].startswith("-")):
            index += 1
    return index


def _options(interpreter: str) -> _Options:
    """Return the option grammar of an interpreter family."""
    family = interpreter.rstrip("0123456789.")
    if family in _SHELLS:
        return _SHELL_OPTIONS
    if family in ("pwsh", "powershell"):
        return _PWSH_OPTIONS
    return _OTHER_OPTIONS


def _interpreter_script(interpreter: str, words: list[str]) -> str | None:
    """Return the outside script an interpreter runs, given its arguments."""
    grammar = _options(interpreter)
    index = 0
    while index < len(words):
        word = words[index]
        option = word.lower() if grammar is _PWSH_OPTIONS else word
        value = words[index + 1] if index + 1 < len(words) else ""
        if option in grammar.no_script:
            return None
        if option in grammar.inline:
            return outside_script_path(value) if value else None
        if option in grammar.scripts:
            if value and _outside(value):
                return value
            index += 2
        elif option in grammar.values:
            index += 2
        elif word.startswith(("-", "+")):
            index += 1
        else:
            return word if _outside(word) else None
    return None


def _segment_script(segment: str) -> str | None:
    """Return the outside script one command segment runs, if any."""
    words = _words(segment)
    index = _program_index(words)
    if index >= len(words):
        return None
    program = words[index]
    name = _program_name(program)
    if _INTERPRETER.fullmatch(name):
        return _interpreter_script(name, words[index + 1 :])
    suffix = PurePosixPath(program.replace("\\", "/")).suffix.lower()
    return program if suffix in _SCRIPT_SUFFIXES and _outside(program) else None


def outside_script_path(command: str) -> str | None:
    """Return the first script any segment of *command* runs from outside a package."""
    for segment in _segments(command):
        script = _segment_script(segment)
        if script is not None:
            return script
    return None
