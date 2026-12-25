"""Which script a hook command runs, and whether its path lies outside the package.

A script path is the first operand of an interpreter (``python3 /opt/x.py``,
``node22 x.js``, also behind ``sudo``, ``nohup``, ``env``, ``timeout``,
``nice`` or ``uv run``) or a program word that names a script
file (``/opt/x.sh``). Other program words (``/usr/bin/env``) and later
arguments (``> /tmp/log``, data files) are command text. Every ``&&``, ``||``,
``;``, ``|`` and newline segment is read with quoting honoured (#5565).

What this grammar cannot verify fails closed (QL R102): command substitution,
here-documents, ``eval``/``source``, escaped or unbalanced quotes, subshells,
background jobs, ``env -S``, inline ruby/perl code and unknown wrapper options
raise :class:`AmbiguousCommand`. A package runner (``npx``, ``bunx``,
``pnpm dlx``, ``yarn dlx``) running a registry package names no script path;
one running a path has that path checked.
The caller decides whether a script word is outside the package.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from apm_cli.utils.path_security import is_anchored_path

# Stands in for a plugin-root reference the caller already proved contained.
CONTAINED_REFERENCE = "APM_CONTAINED_SCRIPT"
OutsideCheck = Callable[[str], bool]


class AmbiguousCommand(ValueError):
    """The command's script path cannot be verified; *reason* names the construct."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


_INTERPRETER = re.compile(
    r"(?:bash|bun|deno|node|nodejs|perl|powershell|pwsh|python|ruby|sh|tsx|ts-node|zsh)[0-9.]*"
)
_VERSION_SUFFIX = re.compile(r"[0-9.]+$")
_RUNNERS = frozenset(("deno", "bun"))  # interpreters with a ``run`` subcommand
_SCRIPT_SUFFIXES = frozenset(
    (".bash", ".bat", ".cjs", ".cmd", ".js", ".mjs", ".pl", ".ps1", ".py", ".rb", ".sh", ".ts")
)
_HOME_RELATIVE = re.compile(r"(?:~|\$HOME|\$\{HOME\})(?:[\\/]|$)")
_UNVERIFIABLE_PROGRAMS = {
    "eval": "eval",
    "source": "source",
    ".": "source",
    "iex": "Invoke-Expression",
    "invoke-expression": "Invoke-Expression",
    **dict.fromkeys(
        ("if", "then", "elif", "else", "fi", "for", "foreach", "while", "until", "do"),
        "shell control structure",
    ),
    **dict.fromkeys(
        ("done", "case", "esac", "select", "function", "[[", "!"), "shell control structure"
    ),
}


def _set(*words: str) -> frozenset[str]:
    return frozenset(words)


@dataclass(frozen=True)
class _Options:
    """An option grammar: which options take a value, name a script, or run inline code."""

    values: frozenset[str] = frozenset()
    flags: frozenset[str] = frozenset()  # wrappers only: options known to take no value
    scripts: frozenset[str] = frozenset()  # preloaded scripts; the operand still follows
    script_operand: frozenset[str] = frozenset()  # the value is the script operand
    inline: frozenset[str] = frozenset()  # the value is a command to check
    no_script: frozenset[str] = frozenset()  # the program runs no script file
    unverifiable: frozenset[str] = frozenset()  # the value hides the command (env -S)
    positional: int = 0  # wrappers: words before the program (timeout DURATION)
    caseless: bool = False
    assignments: bool = False


_INTERPRETERS = {
    "shell": _Options(values=_set("-o", "-O", "+o", "+O"), inline=_set("-c")),
    "pwsh": _Options(
        values=_set("-executionpolicy", "-ep", "-ex", "-workingdirectory", "-wd", "-windowstyle")
        | _set("-version", "-configurationname", "-outputformat", "-inputformat"),
        script_operand=_set("-file", "-f"),
        inline=_set("-command", "-c"),
        unverifiable=_set("-encodedcommand", "-enc", "-ec", "-e"),
        caseless=True,
    ),
    "python": _Options(
        values=_set("-W", "-X", "--check-hash-based-pycs"), no_script=_set("-c", "-m")
    ),
    "node": _Options(
        values=_set("--input-type", "--title", "--inspect-port", "--conditions", "-C"),
        scripts=_set("-r", "--require", "--import", "--loader", "--experimental-loader"),
        no_script=_set("-e", "--eval", "-p", "--print"),
    ),
    "ruby": _Options(
        values=_set("-C", "-E"),
        scripts=_set("-I", "-r", "--require"),
        unverifiable=_set("-e"),
    ),
    "perl": _Options(scripts=_set("-I"), unverifiable=_set("-e", "-E")),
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
    "tsx": "node",
    "ts-node": "node",
    "ruby": "ruby",
    "perl": "perl",
}
# Wrappers run a later word as the program. Every option is listed: an unknown
# one may take a value that hides the program, so it is ambiguous.
_WRAPPERS = {
    "command": _Options(flags=_set("-p"), no_script=_set("-v", "-V")),
    "nohup": _Options(),
    "exec": _Options(values=_set("-a"), flags=_set("-c", "-l")),
    "nice": _Options(values=_set("-n", "--adjustment")),
    "time": _Options(
        values=_set("-o", "--output", "-f", "--format"),
        flags=_set("-p", "-v", "--verbose", "--portability", "-a", "--append", "-q", "--quiet"),
    ),
    "timeout": _Options(
        values=_set("-s", "--signal", "-k", "--kill-after"),
        flags=_set("--preserve-status", "--foreground", "-v", "--verbose"),
        positional=1,
    ),
    "env": _Options(
        values=_set("-u", "--unset", "-C", "--chdir", "-P"),
        flags=_set("-i", "--ignore-environment", "-0", "--null", "-v", "--debug", "-"),
        unverifiable=_set("-S", "--split-string"),
        assignments=True,
    ),
    "sudo": _Options(
        values=_set("-u", "-g", "-h", "-p", "-C", "-U", "-r", "-t", "-D", "-R", "-T")
        | _set("--user", "--group", "--host", "--prompt", "--chdir", "--other-user"),
        flags=_set("-A", "-b", "-E", "-H", "-i", "-K", "-k", "-n", "-P", "-S", "-s")
        | _set("--preserve-env", "--login", "--non-interactive", "--stdin", "--shell")
        | _set("--set-home", "--background", "--askpass"),
        no_script=_set("-l", "-v", "-V", "-e", "--list", "--validate", "--edit"),
        assignments=True,
    ),
    "npx": _Options(
        values=_set("-p", "--package", "-w", "--workspace"),
        flags=_set("-y", "--yes", "--no", "-q", "--quiet", "--ignore-existing"),
        inline=_set("-c", "--call"),
    ),
    "bunx": _Options(values=_set("-p", "--package"), flags=_set("--bun", "--silent")),
    "pnpm dlx": _Options(values=_set("--package"), flags=_set("--silent", "-s")),
    "yarn dlx": _Options(values=_set("-p", "--package"), flags=_set("-q", "--quiet")),
    "uv run": _Options(
        values=_set("--python", "-p", "--with", "--with-requirements", "--with-editable")
        | _set("--project", "--directory", "--env-file", "--extra", "--group", "--package")
        | _set("--index", "--default-index", "--index-url", "--extra-index-url"),
        flags=_set("--frozen", "--locked", "--no-sync", "--isolated", "--no-project", "-q")
        | _set("--quiet", "-v", "--verbose", "--offline", "--active", "--no-dev", "--script")
        | _set("--all-extras", "--all-packages", "--no-cache", "-n", "--no-config", "--exact"),
        no_script=_set("-m", "--module"),
    ),
}
_TWO_WORD_WRAPPERS = {
    ("uv", "run"): "uv run",
    ("pnpm", "dlx"): "pnpm dlx",
    ("yarn", "dlx"): "yarn dlx",
}
# Package runners run a registry package by name, or a script by path.
_PACKAGE_RUNNERS = frozenset(("npx", "bunx", "pnpm dlx", "yarn dlx"))
_PATH_START = ("/", "\\", ".", "~", "$")


def is_rooted_outside(word: str) -> bool:
    """Return whether *word* is anchored at a root, drive, share or home directory."""
    return is_anchored_path(word) or _HOME_RELATIVE.match(word) is not None


def _program_name(word: str) -> str:
    """Return a command word's lower-case program name without a Windows suffix."""
    name = word.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name.removesuffix(".exe")


def _ampersand(command: str, index: int, *, segment_start: bool) -> str:
    """Classify ``&`` at *index*: list operator, redirection, call operator or background job.

    At the start of a segment ``&`` is PowerShell's call operator (``& "./run.ps1"``):
    the program after it is read like any other, unless it is a variable.
    """
    if command.startswith("&&", index):
        return "list"
    if segment_start:
        if command[index + 1 :].lstrip().startswith(("$", "(", "{")):
            raise AmbiguousCommand("call operator on an expression")
        return "call"
    before = command[index - 1] if index else ""
    after = command[index + 1 : index + 2]
    if (before and before in "<>") or after == ">":
        return "redirect"
    if before == "|":
        return "pipe"
    raise AmbiguousCommand("background job")


def _segments(command: str) -> list[str]:
    """Split *command* at ``&&``, ``||``, ``;``, ``|`` and newlines outside quotes.

    A backslash escapes the next character outside single quotes, and an
    unquoted ``#`` starting a word comments out the rest of its line. Anything
    the shell would expand into another command raises AmbiguousCommand.
    """
    segments: list[str] = []
    current: list[str] = []
    quote = ""
    index = 0
    while index < len(command):
        char = command[index]
        if quote != "'" and (char == "`" or command.startswith("$(", index)):
            raise AmbiguousCommand("command substitution")
        if char == "\\" and quote != "'":
            if command[index + 1 : index + 2] in ("'", '"'):
                raise AmbiguousCommand("escaped quote")
            current.append(command[index : index + 2])
            index += 2
            continue
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == "#" and (not current or current[-1].isspace()):
            ends = [
                end for end in (command.find("\n", index), command.find("\r", index)) if end >= 0
            ]
            index = min(ends, default=len(command))
            continue
        elif command.startswith("<<", index):
            raise AmbiguousCommand("here-document")
        elif char in "()":
            raise AmbiguousCommand("subshell or process substitution")
        elif char == "&":
            kind = _ampersand(
                command, index, segment_start="".join(current).isspace() or not current
            )
            if kind == "list":
                segments.append("".join(current))
                current = []
                index += 2
                continue
            if kind == "call":
                current.append(" ")
                index += 1
                continue
        elif char in ";|\r\n":
            segments.append("".join(current))
            current = []
            index += 1
            continue
        current.append(char)
        index += 1
    if quote:
        raise AmbiguousCommand("unbalanced quote")
    segments.append("".join(current))
    return segments


def shell_words(command: str) -> list[str]:
    """*command*'s POSIX shell words, each unquoted operator its own word.

    ``shlex.split`` glues an operator to the path beside it (``true&&"$HOME"/a``
    reads ``true&&$HOME/a``), so a kept entry would not claim the script it runs.
    A quoted or escaped operator stays inside its word; a ``#`` is literal, as in
    ``shlex.split``. ValueError when no reading parses (the caller keeps every script).

    A backslash-newline continuation is joined as the shell joins it.
    """
    command = _join_line_continuations(command)
    lexer = shlex.shlex(_double_quote_escapes(command), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    return list(lexer)


def _join_line_continuations(command: str) -> str:
    """Join a backslash-newline continuation as the shell does (outside single quotes)."""
    kept: list[str] = []
    quote = ""
    index = 0
    while index < len(command):
        char = command[index]
        if char == "\\" and quote != "'":
            nxt = command[index + 1 : index + 2]
            if nxt in ("\n", "\r"):
                index += 1
                if command[index : index + 1] == "\r":
                    index += 1
                if command[index : index + 1] == "\n":
                    index += 1
                continue
        if char in "'\"" and quote in ("", char):
            quote = "" if quote else char
        kept.append(char)
        index += 1
    return "".join(kept)


def _double_quote_escapes(command: str) -> str:
    """*command* with ``\\$``, ``\\``` and backslash-newline decoded inside double quotes.

    POSIX drops those backslashes there; ``shlex`` drops only the ones before ``"`` and
    ``\\``, so ``"/John \\$Doe/a.sh"``, as APM writes it, would keep a backslash.
    """
    kept: list[str] = []
    quote = ""
    index = 0
    while index < len(command):
        char, pair = command[index], command[index : index + 2]
        if char == "\\" and quote != "'":
            decoded = quote == '"' and pair in ("\\$", "\\`", "\\\n")
            kept.append(("" if pair == "\\\n" else pair[1]) if decoded else pair)
            index += 2
            continue
        if char in "'\"" and quote in ("", char):
            quote = "" if quote else char
        kept.append(char)
        index += 1
    return "".join(kept)


def strip_comments(command: str) -> str:
    """Drop unquoted ``#`` comments (a ``#`` starting a word, to the end of its line)."""
    kept: list[str] = []
    quote = ""
    index = 0
    while index < len(command):
        char = command[index]
        if char == "\\" and quote != "'":
            kept.append(command[index : index + 2])
            index += 2
            continue
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == "#" and (not kept or kept[-1][-1:].isspace()):
            ends = [
                end for end in (command.find("\n", index), command.find("\r", index)) if end >= 0
            ]
            index = min(ends, default=len(command))
            continue
        kept.append(char)
        index += 1
    return "".join(kept)


def _words(segment: str) -> list[str]:
    """Return shell words with quotes removed and backslashes kept (Windows paths)."""
    lexer = shlex.shlex(segment, posix=True)
    lexer.whitespace_split = True
    lexer.escape = ""
    lexer.commenters = ""
    return list(lexer)


def _option_name(word: str, grammar: _Options) -> str:
    """Return the option a word spells (``--user=root`` is ``--user``)."""
    option = word.split("=", 1)[0] if word.startswith("--") else word
    return option.lower() if grammar.caseless else option


_KINDS = ("no_script", "unverifiable", "inline", "script_operand", "scripts", "values")
_SHORT_CLUSTER = re.compile(r"-[A-Za-z]")


def _kind(grammar: _Options, option: str) -> str | None:
    """Return what *option* does in *grammar*, or ``None`` for a plain flag."""
    return next((kind for kind in _KINDS if option in getattr(grammar, kind)), None)


def _short_cluster(
    grammar: _Options, word: str, wrapper: str
) -> tuple[str, str | None, str | None]:
    """Read ``-ec`` or ``-r/opt/x.js``: return (option, kind, attached value)."""
    for position, letter in enumerate(word[1:], start=1):
        option = "-" + letter
        kind = _kind(grammar, option)
        if kind is None:
            if wrapper and option not in grammar.flags:
                raise AmbiguousCommand(f"unknown {wrapper} option {word}")
            continue
        rest = word[position + 1 :]
        if kind in ("no_script", "unverifiable", "inline"):
            return option, kind, None
        return option, kind, rest or None
    return word, None, None


def _scan(
    grammar: _Options, words: list[str], outside: OutsideCheck, *, wrapper: str = ""
) -> tuple[int, str | None, bool]:
    """Walk *grammar*'s options; return (operand index, outside script, decided)."""
    index = 0
    while index < len(words):
        word = words[index]
        if grammar.assignments and _ASSIGNMENT.match(word):
            script = _assignment(word, outside)
            if script is not None:
                return len(words), script, True
            index += 1
            continue
        if word == "--":
            index += 1
            while grammar.assignments and index < len(words) and "=" in words[index]:
                index += 1
            return index, None, False
        if not word.startswith(("-", "+")) or len(word) == 1:
            return index, None, False
        option, attached = _option_name(word, grammar), None
        if word.startswith("--") and "=" in word:
            attached = word.split("=", 1)[1]
        kind = _kind(grammar, option)
        if kind is None and not grammar.caseless and _SHORT_CLUSTER.match(word) and len(word) > 2:
            option, kind, attached = _short_cluster(grammar, word, wrapper)
        value = attached if attached is not None else (words[index + 1 : index + 2] or [""])[0]
        step = 1 if attached is not None else 2
        if kind == "no_script":
            return len(words), None, True
        if kind == "unverifiable":
            raise AmbiguousCommand(f"{wrapper or 'option'} {option}")
        if kind == "inline":
            if grammar.caseless and "&" in value:
                raise AmbiguousCommand(f"call operator inside {option}")
            return len(words), outside_script_path(value, outside) if value else None, True
        if kind == "script_operand":
            return len(words), value if value and outside(value) else None, True
        if kind == "scripts" and value and outside(value):
            return len(words), value, True
        if kind in ("scripts", "values"):
            index += step
            continue
        if wrapper and option not in grammar.flags and not word[1:].isdigit():
            if not _SHORT_CLUSTER.match(word) or len(word) == 2:
                raise AmbiguousCommand(f"unknown {wrapper} option {word}")
        index += 1
    return index, None, False


_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
# Variables whose value makes the next program load code (QL R102j).
_NODE_OPTION_VARIABLES = frozenset(("NODE_OPTIONS", "BUN_OPTIONS"))
_PATH_VARIABLES = frozenset(
    {
        "PYTHONPATH",
        "PYTHONSTARTUP",
        "PERL5LIB",
        "RUBYLIB",
        "NODE_PATH",
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
    }
)
_OPAQUE_VARIABLES = frozenset(("PERL5OPT", "RUBYOPT"))
_PACKAGE_MANAGERS = frozenset(("pnpm", "yarn", "npm"))


def _node_options(value: str, outside: OutsideCheck) -> str | None:
    """Check a ``--node-options`` or ``NODE_OPTIONS`` string with node's grammar."""
    return _scan(_INTERPRETERS["node"], _words(value), outside)[1]


def _assignment(word: str, outside: OutsideCheck) -> str | None:
    """Check ``NAME=value``: a variable that loads code has its value checked."""
    name, value = word.split("=", 1)
    if name in _NODE_OPTION_VARIABLES:
        return _node_options(value, outside)
    if name in _PATH_VARIABLES or name.startswith("DYLD_"):
        entries = [entry for entry in re.split(r"[:;]", value) if entry]
        return next((entry for entry in entries if outside(entry)), None)
    if name in _OPAQUE_VARIABLES or name.startswith("DENO_"):
        raise AmbiguousCommand(f"code-loading variable {name}")
    return None


def _package_manager_prelude(
    words: list[str], outside: OutsideCheck
) -> tuple[list[str], str | None]:
    """Read ``pnpm --node-options=... dlx``: check the node options, drop the prelude."""
    index = 1
    while index < len(words) and words[index].startswith("-"):
        word = words[index]
        if word.startswith("--node-options"):
            if "=" in word:
                value, step = word.split("=", 1)[1], 1
            else:
                value, step = (words[index + 1] if index + 1 < len(words) else ""), 2
            script = _node_options(value, outside)
            if script is not None:
                return [], script
            index += step
            continue
        index += 1
    return [words[0], *words[index:]], None


def _unwrap(words: list[str], outside: OutsideCheck) -> tuple[list[str], str | None, bool]:
    """Strip assignments and wrappers; return (program words, outside script, decided)."""
    while words and _ASSIGNMENT.match(words[0]):
        script = _assignment(words[0], outside)
        if script is not None:
            return [], script, True
        words = words[1:]
    if words and _program_name(words[0]) in _PACKAGE_MANAGERS:
        words, script = _package_manager_prelude(words, outside)
        if script is not None:
            return [], script, True
    while words:
        name = _program_name(words[0])
        key = _TWO_WORD_WRAPPERS.get((name, words[1] if len(words) > 1 else ""), name)
        grammar = _WRAPPERS.get(key)
        if grammar is None:
            return words, None, False
        width = 2 if " " in key else 1
        index, script, decided = _scan(grammar, words[width:], outside, wrapper=key)
        if decided:
            return [], script, True
        words = words[width + index + grammar.positional :]
        if key in _PACKAGE_RUNNERS and words:
            return _package_runner_program(words, outside)
    return words, None, False


def _package_runner_program(
    words: list[str], outside: OutsideCheck
) -> tuple[list[str], str | None, bool]:
    """A runner's first word is a script path (checked), an interpreter, or a package name."""
    target = words[0]
    if target.startswith(_PATH_START) or "/" in target or "\\" in target:
        return [], target if outside(target) else None, True
    if _INTERPRETER.fullmatch(_program_name(target)):
        return words, None, False
    return [], None, True  # a registry package names no script path


def _segment_script(segment: str, outside: OutsideCheck) -> str | None:
    """Return the outside script one command segment runs, if any."""
    raw_words = _words(segment)
    if raw_words and raw_words[0][:1] in ("{", "}"):
        raise AmbiguousCommand("brace group or script block")
    words, script, decided = _unwrap(raw_words, outside)
    if decided or not words:
        return script
    program, name = words[0], _program_name(words[0])
    if name in _UNVERIFIABLE_PROGRAMS:
        raise AmbiguousCommand(_UNVERIFIABLE_PROGRAMS[name])
    if _INTERPRETER.fullmatch(name):
        grammar = _INTERPRETERS[_FAMILIES[_VERSION_SUFFIX.sub("", name)]]
        rest = words[1:]
        index, script, decided = _scan(grammar, rest, outside)
        if decided:
            return script
        if index < len(rest) and rest[index] == "run" and _VERSION_SUFFIX.sub("", name) in _RUNNERS:
            after, script, decided = _scan(grammar, rest[index + 1 :], outside)
            if decided:
                return script
            index += 1 + after
        return rest[index] if index < len(rest) and outside(rest[index]) else None
    suffix = PurePosixPath(program.replace("\\", "/")).suffix.lower()
    return program if suffix in _SCRIPT_SUFFIXES and outside(program) else None


def outside_script_path(command: str, outside: OutsideCheck) -> str | None:
    """Return the first script any segment of *command* runs from outside the package.

    Backslash-newline continuations are joined first. Raises AmbiguousCommand
    when the script path cannot be verified.
    """
    command = re.sub(r"\\\r?\n", "", command)
    for segment in _segments(command):
        script = _segment_script(segment, outside)
        if script is not None:
            return script
    return None


@dataclass(frozen=True)
class EarlierHomeSpelling:
    """*home*'s hook path spelling as an APM before #7711 wrote it: no shell-word escapes,
    home unquoted. A render of the package source through it respells only the paths
    APM rewrites; an author's literal keeps its bytes, even under APM's own path.
    With *prefix*, every path APM wrote under home is spelled ``<prefix>/<relative>``,
    or bare relative when *prefix* is empty (the forms 0.12.0, 0.13.0 and 0.24.1 wrote).
    """

    home: Any
    prefix: str | None = None

    def for_handler(self, handler: Any) -> EarlierHomeSpelling | None:
        return self if self.prefix is not None or self.home.for_handler(handler) else None

    def anchor(self, path: Path, selector: str | None, *, quote: str) -> str:
        try:
            relative = path.relative_to(Path.home().resolve()).as_posix()
        except ValueError:
            return str(path)
        if self.prefix is not None:
            return f"{self.prefix}/{relative}" if self.prefix else relative
        reference = self.home.reference_for(selector or "command", quote=quote)
        return str(path) if reference is None else f"{reference}/{relative}"
