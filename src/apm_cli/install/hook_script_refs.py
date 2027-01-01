"""Whether a hook command may run a bundle's script, however it is spelled (#5106).

``apm uninstall <bundle>`` keeps a bundle's hook scripts while a hook it does
not own still runs one of them. Shell spellings are open-ended (``cd``,
substitutions, globs, assignments, nested shells), so the decision is
default-deny: a command that names a script's file name runs it, unless every
such word is a plain path that certainly resolves to another file.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Collection, Iterator, Sequence
from pathlib import Path
from typing import Any

from ..utils.paths import caseless

# Variables a deployed hook command anchors its paths at.
_ANCHOR_VARIABLES = re.compile(
    r"\$\{(CLAUDE_PROJECT_DIR|HOME)\}|\$env:(CLAUDE_PROJECT_DIR|HOME)\b|\$(CLAUDE_PROJECT_DIR|HOME)\b"
)
_ASSIGNED_ANCHOR = re.compile(r"\b(CLAUDE_PROJECT_DIR|HOME)\s*=")
_DRIVE = re.compile(r"^[A-Za-z]:/")
# Characters that make a word more than a plain path: expansion, globbing,
# assignment, quoting or a command separator.
_NOT_PLAIN = re.compile(r"[$`*?\[\]{}~=;&|()<>'\"\\\n]")
# Words that change the working directory relative paths resolve from.
_DIRECTORY_CHANGES = frozenset({"cd", "pushd", "popd"})
# Left after anchor substitution, these may spell a name the text never shows:
# expansion, command substitution, globbing, a line continuation, brace lists or
# ranges, and cmd.exe ``%NAME%`` or delayed ``!NAME!`` expansion (``+%Y`` is no name)
# or its loop variable (``for %i in (x)``).
_HIDES_A_NAME = re.compile(
    r"[$`*?\[]|\\\n|\{[^{}]*(?:,|\.\.)[^{}]*\}|%[A-Za-z_]\w*%|![A-Za-z_]\w*!"
    r"|%\S\s+(?i:in)\s*\("
)
# In a command with a backslash, what leaves a script's folder uncertain (#7681): a path
# that starts with one (a network share, a device or the current drive), with ``//server/``
# or with ``..``, a short name (``JOHNDO~1``), and a drive as WSL or Cygwin mounts it
# (``/mnt/c/``).
_UNCERTAIN_FOLDER = re.compile(
    r"(?:^|[\s\"';&|(<>])(?:\\|/[\"']*/[^\s\\/\"':]+[\\/])|(?<![\\/])\.\.[\\/]|~\d"
    r"|/(?:mnt|cygdrive)/[a-z]/",
    re.IGNORECASE,
)
# A path from a drive with neither: certain wherever the command runs it from.
_DRIVE_PATH = re.compile(
    r"([\"'])[A-Za-z]:/[^\"'~%]*\1"
    r"|(?<![\w/.-])[A-Za-z]:/[^\s\"'~%;&|()<>]*(?=[\s\"';&|()<>]|$)"
)
# A directory change in cmd.exe or PowerShell, not a folder of that name.
_CHANGES_DIRECTORY = re.compile(
    r"(?<![\w\\/.-])(?:cd|chdir|pushd|popd|sl)\b|\b(?:set|push|pop)-location\b", re.IGNORECASE
)
# What cmd.exe runs may be glued to its switch: ``cmd /c"a\x.cmd"``.
_GLUED_TO_CMD = re.compile(
    r"(?<![\w.-])(cmd(?:\.exe)?[\"']?(?:\s*/[a-z](?::\w+)?)*?\s*/[ck])(?=\S)", re.IGNORECASE
)
# What decodes the escapes in its arguments: a name may be in pieces there, so any
# backslash may spell one (#7681). ``$'...'`` hides a name already.
_DECODES_ESCAPES = re.compile(
    r"(?<![\w.-])(?:printf(?:\.exe)?(?![\w\\/.-])|echo(?:\.exe)?\s+(?:-[neE]+\s+)*-[nE]*e)"
)
# Where a command may read the decoded text: a pipe, parentheses, an input, a variable
# (``printf -v``), or a file with a command after it. Else ``printf '\\a'`` rings a bell.
_READS_THE_TEXT = re.compile(
    r"(?<!\|)\|(?!\|)|[()<]|printf(?:\.exe)?\s+-v"
    r"|(?<!>)>>?(?!>|\s*(?:&\d|/dev/(?:tty|null|stdout|stderr)\b)).*(?:[;|\n]|(?<!>)&)\s*\S",
    re.DOTALL,
)
# An interpreter handed code, not a file: ``py -3 -c``, ``node --eval``, ``python - <<EOF``,
# ``echo ... | perl``. An option may stand before the code, with its value (``-W ignore -c``);
# a script or a module may not. Code can build a name in ways no text shows (``'x' + '.sh'``).
_PYTHON = r"(?i:py|python(?:w|\d[\d.]*t?)?)"
_NODE = r"(?i:node|bun|perl|ruby)"


def _options(valued: str) -> str:
    """The options before the code; what follows a *valued* one is never a script."""
    return (
        rf"(?:\s+-(?:(?:{valued})\s+(?:\"[^\"]*\"|'[^']*'|\S+)|(?!(?:{valued})\s|\w*m\b)\S+"
        r"(?:\s+(?![A-Za-z]:|\S+\.(?:py|[cm]?[jt]s|php|pl|rb)\b)[^\s\"'\\-][^\s\\]*)?)){0,19}?"
    )


_RUNS_CODE = re.compile(
    r"(?<![\w.-])(?:"
    rf"{_PYTHON}(?i:\.exe)?[\"']?{_options('[WX]')}(?:\s+-(?:\w*c)?(?![\w-])|\s*<<)"
    rf"|{_NODE}(?i:\.exe)?[\"']?{_options('[Ir]|-require|-import')}"
    r"(?:\s+-(?:\w*[eEp]|-eval|-print)?(?![\w-])|\s*<<)"
    rf"|(?i:php(?:\.exe)?)[\"']?{_options('[cdz]|-define|-php-ini|-zend-extension')}"
    r"\s+-(?:[aCeHhilmnqsvw]*[rBRE]|-run\b|-process-)"
    r"|(?i:deno(?:\.exe)?)[\"']?(?:\s+-(?:(?:L|-log-level)\s+)?[^\s-]\S*|\s+--\S+)*\s+eval\b"
    r"|(?i:[gmn]?awk(?:\.exe)?)[\"']?(?:\s+-(?:[vF]\s+\S+|(?!f|-file|[vF]\s)\S+))*\s+(?![-&|;<>)]))"
    # At the end of a pipe, by its name or its path, with no script after it.
    r"|(?<!\|)(?:\s\|\s*|\|\s+)(?:&\s*)?"
    rf"(?:([\"'])(?:[^\"']*[\\/])?(?:{_PYTHON}|{_NODE})(?i:\.exe)?\1"
    rf"|(?:[^\s\"'|;&]*[\\/])?(?:{_PYTHON}|{_NODE})(?i:\.exe)?)"
    rf"{_options('r')}(?:\s*(?:$|[|;&)<>\n]|\d>)|[\"'])"
)
# A pipe needs no space beside it, but one in quotes may be a pattern's (``'npm|node'``).
_PIPE = re.compile(r"((?<!\\)\"(?:\\.|[^\"\\])*\"|'[^']*')|(?<![|\\])\|(?!\|)")
# PowerShell puts a string together with an operator or one of the string's methods, or takes
# code in base64 (its own ``-e``, not one of the script it runs).
_BUILDS_A_NAME = re.compile(
    r"[^\s\"'][\"']\)*(?:\s*\+\s*\(*\\*[\"'][^\s\"']|\s*-(?:join|[ci]?replace)\b"
    r"|\.(?:insert|pad\w+|remove|replace|substring|trim\w*)\()"
    r"|\{0[^{}]*\}|(?<![\w.-])(?:powershell|pwsh)(?:\.exe)?[\"']?"
    r"(?:\s+-(?![cf])\w+(?:\s+(?:\"[^\"]*\"|'[^']*'|[^\s\"'-]\S*))?){0,9}?\s+-e(?:c|n\w*)?\s",
    re.IGNORECASE,
)
# An ASCII character by its number, or white space, as sed, jq, the ``echo`` of some shells
# and other programs decode it.
_DECODED = re.compile(
    r"\\+(?:[xuU]\{?(?:00)*([0-9A-Fa-f]{2})\}?|0?([0-3][0-7]{2}|[0-7]{2})|[tnrfv])"
)
# Git Bash spells the drive ``C:/`` as ``/c/``.
_GIT_BASH_DRIVE = re.compile(r"^/([A-Za-z])(?=/)")
_DRIVE_LETTER = re.compile(r"(?<![\w.-])([A-Za-z]):(?=[\\/])")
_QUOTING = re.compile(r"[\"'\\]")
_HANDS_TO_SHELL = re.compile(r"^(?:-.*|/[A-Za-z]|eval|exec|source|\.|<+)$")
# A POSIX shell run on a script file with only options that take no command
# string (#5210): ``sh -e``, ``bash -eu``, ``sh -o errexit -x``. ``-c``, ``-s``,
# long options and any other option keep the rescan (fail closed).
_SHELLS = frozenset({"sh", "bash", "dash", "ksh", "zsh"})
_SHELL_FLAGS = re.compile(r"^[-+][abCefhmnuvxBEHPT]+$")
_SHELL_OPTION_NAME = re.compile(r"^[a-z][a-z-]*$")
_SEPARATORS = frozenset({";", "&", "&&", "|", "||", "(", ")"})


def script_refs(
    project_root: Path, scripts: Collection[str]
) -> tuple[frozenset, frozenset, frozenset]:
    """The caseless keys of a bundle's script names and absolute paths, and its files (#5106).

    Every spelling compares by the one shared caseless key on every OS: a
    case-insensitive volume (default macOS, Windows) runs ``Run.sh`` or its
    NFD form as ``run.sh``. On a case-sensitive volume that over-refuses,
    which fails closed.
    """
    files = frozenset(
        Path(value) if Path(value).is_absolute() else project_root / value for value in scripts
    )
    return (
        frozenset(caseless(file.name) for file in files),
        frozenset(_normalized(file.as_posix()) for file in files),
        files,
    )


def _normalized(path: str) -> str:
    return caseless(posixpath.normpath(path))


def _words(command: str, *, comments: bool = True) -> list[str] | None:
    """Shell words of *command*, quoted words kept whole; ``None`` when unparsable.

    The lexer drops what follows any ``#``, even inside a word (``C:/logs#1``). Without
    *comments* it is a letter.
    """
    import shlex

    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()<>")
    lexer.whitespace_split = True
    if not comments:
        lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError:
        return None


def _name_pattern(names: Collection[str]) -> re.Pattern[str]:
    """A caseless file name standing alone, not inside a longer one (``max.sh`` is not ``x.sh``)."""
    alternatives = "|".join(re.escape(name) for name in sorted(names))
    return re.compile(rf"(?<![\w.-])(?:{alternatives})(?![\w.-])")


def _mentions(command: str, pattern: re.Pattern[str]) -> bool:
    """Whether *command* names a script, as written or as the shell decodes its quoting.

    ``./'x'.sh`` and ``"x"".sh"`` run ``x.sh``. A backslash is an escape here, so the
    raw text of ``tools\\x.sh`` names nothing.
    """
    folded = caseless(command)
    return bool(
        ("\\" not in command and pattern.search(folded))
        or pattern.search(_QUOTING.sub("", folded))
        or any(pattern.search(caseless(word)) for word in _words(command) or ())
    )


def runs_script(
    command: str,
    refs: tuple[frozenset, frozenset, frozenset],
    bases: Collection[Path],
    project_root: Path,
    *,
    from_cwd: bool = False,
) -> bool:
    """Whether *command* may run a bundle script, in any target and spelling (#5106).

    Default-deny: a command naming a script's file name runs it, unless every
    word naming it is a plain path (no expansion, glob, assignment, quote or
    separator) that certainly resolves elsewhere. An absolute path resolves
    as written; a relative one from every base in *bases*, and only when the
    command never changes directory. ``${CLAUDE_PROJECT_DIR}`` and ``$HOME``
    count as plain anchors unless the command assigns them. With *from_cwd*
    the bases are the handler's declared working directory, so ``./name``
    resolves from it (#5332); otherwise a bare name may be any directory's.
    A backslash is read as a path separator, as a shell escape and as a program
    decodes it, and code handed to an interpreter runs every script (#7681).
    """
    names, paths, files = refs
    pattern = _name_pattern(names)
    text = command
    if not _ASSIGNED_ANCHOR.search(command):
        home = Path.home().as_posix()

        def anchor(match: re.Match) -> str:
            name = next(group for group in match.groups() if group)
            return home if name == "HOME" else project_root.as_posix()

        text = _ANCHOR_VARIABLES.sub(anchor, command)
    escapes = "\\" in text
    piped = _PIPE.sub(lambda match: match[1] or " | ", text)
    # An expansion left after the anchors may spell a name anywhere: fail closed,
    # even beside a literal path to another file of that name.
    if (
        _HIDES_A_NAME.search(text)
        or _BUILDS_A_NAME.search(text)
        or any(
            _RUNS_CODE.search(form)
            or (escapes and _DECODES_ESCAPES.search(form) and _READS_THE_TEXT.search(form))
            for form in (piped, _QUOTING.sub("", piped))
        )
    ):
        return True
    if not escapes and not _mentions(command, pattern):
        return False
    return _may_run(text, pattern, paths, tuple(bases), moved=False, from_cwd=from_cwd) or (
        escapes and _names_the_same_file(text, files, bases)
    )


def _read_by_windows(text: str) -> tuple[str, str]:
    """*text* as cmd.exe and PowerShell take it, for both meanings of a backslash before a quote.

    It escapes the quote (``sh -c "sh \\"a\\""``) or separates two quoted parts
    (``"a"\\"b"``). cmd.exe drops ``^``, its own escape. A drive of another machine
    is read as the share it is: no path on it is looked up.
    """

    def share(drive: re.Match[str]) -> str:
        return f"//{drive[1]}" if _asks_a_server(drive[0]) else drive[0]

    parted = _GLUED_TO_CMD.sub(r"\1 ", text.replace("^", ""))
    parted = _DRIVE_LETTER.sub(share, parted)
    return re.sub(r"\\(?=[\"'])", "", parted), parted


def _decode(escape: re.Match[str]) -> str:
    """The character *escape* stands for, or NUL for white space.

    ``scripts\\test.cmd`` holds no tab, so what looks like one ends no path.
    """
    hexadecimal, octal = escape.groups()
    if hexadecimal:
        return chr(int(hexadecimal, 16))
    return chr(int(octal, 8)) if octal else "\0"


def _times_named(text: str, pattern: re.Pattern[str]) -> int:
    """How often *text* names a script, quotes left out."""
    return len(pattern.findall(_QUOTING.sub("", caseless(text))))


def _may_run(
    text: str,
    pattern: re.Pattern[str],
    paths: frozenset,
    bases: tuple,
    *,
    moved: bool,
    from_cwd: bool,
) -> bool:
    """Whether *text* may run a script under any reading of its backslashes (#7681).

    cmd.exe and PowerShell read a backslash as a path separator, a POSIX shell
    (Git Bash included) as an escape. The command does not say which shell runs
    it, so a script either reading reaches is in use. So is one that shows only once
    the escapes a program decodes (``x\\x2esh``) are decoded.
    """
    if "\\" not in text:
        return _runs(text, pattern, paths, bases, moved=moved, from_cwd=from_cwd)
    escaped, parted = _read_by_windows(text)
    moved = moved or bool(_CHANGES_DIRECTORY.search(escaped))
    uncertain = bool(_UNCERTAIN_FOLDER.search(escaped))
    separated, joined, decoded = (
        form.replace("\\", "/") for form in (escaped, parted, _DECODED.sub(_decode, parted))
    )
    unescaped = re.sub(r"\\(.)", r"\1", text)
    if _times_named(decoded, pattern) > _times_named(joined, pattern) or any(
        _spells_a_script(reading, paths, bases, anywhere=uncertain or moved)
        for reading in {separated, joined, decoded, unescaped}
    ):
        return True
    # Where the folder is uncertain the name decides, except in a path from a drive.
    if uncertain and any(
        _mentions(_DRIVE_PATH.sub(" ", reading), pattern) for reading in {separated, joined}
    ):
        return True
    return any(
        _mentions(reading, pattern)
        and _runs(reading, pattern, paths, bases, moved=moved, from_cwd=from_cwd, comments=False)
        for reading in (separated, text)
    )


def _own_folders(script: Sequence[str], roots: Collection[Sequence[str]]) -> range:
    """Where to cut *script*'s path for each folder that is its bundle's alone.

    All hooks share the folder right below a base (``.claude/hooks``).
    """
    below = [len(root) for root in roots if script[: len(root)] == root]
    return range(min(max(below, default=len(script)) + 2, len(script) - 1), len(script))


def _spells_a_script(command: str, paths: frozenset, bases: tuple, *, anywhere: bool) -> bool:
    """Whether *command* spells a folder of the bundle's, or the script's path in steps (#7681).

    The text is searched, not its words: cmd.exe and PowerShell split them by other
    rules than the lexer (``cmd /c"a\\x.cmd"``, ``a\\x.cmd,arg``). A folder is enough
    where no name follows it, and the name counts without its extension, as cmd.exe
    runs it, and as a module (``python -m scripts.x``). A directory change or an option
    cuts the path into steps: ``cd a && b\\x``, ``start /d a b\\x.cmd``. A path counts
    from its root, from a base or after ``..``; with *anywhere*, also below any other folder.
    """

    def names(value: str) -> list[str]:
        return re.sub(r"/(?:\.?/)+", "/", re.sub(r"[\"'^]", "", caseless(value))).split("/")

    # Git Bash spells ``c:/`` as ``/c/``.
    text = re.sub(r"(?<![^\s=:;&|(])/([a-z])/", r"\1:/", "/".join(names(command)))
    # Not inside a longer name, unless glued to a switch or to PowerShell's sourcing dot.
    start = r"(?:(?<![\w-])(?<![\w-]\.)|(?<=[/-][a-z]))"
    if not anywhere:
        start = rf"(?:{start}(?<!/)(?:[.~]/)*|(?<=\.\./))"

    def stands(step: list[str], end: str = r"(?![\w.-])") -> bool:
        if not any(step) or not all(part in text for part in step):
            return False
        return bool(re.search(start + "[/.]".join(map(re.escape, step)) + end, text))

    roots = [names(base.as_posix().rstrip("/")) for base in bases]
    for path in paths:
        stem, extension = posixpath.splitext(path)
        script = names(stem)
        reached = {0, *(len(root) for root in roots if script[: len(root)] == root)}
        if any(
            stands(script[at:end], r"(?!/?[\w.-]|\0)")
            for end in _own_folders(script, roots)
            for at in reached
        ):
            return True
        for end in range(1, len(script)):
            if any(stands(script[at:end]) for at in reached if at < end):
                reached.add(end)
        name_end = rf"(?:{re.escape(extension)})?(?![\w.-])"
        if any(stands(script[at:], name_end) for at in reached):
            return True
    return False


def _names_the_same_file(text: str, files: Collection[Path], bases: Collection[Path]) -> bool:
    """Whether a word of *text* is a script, or a folder of the bundle's, by another path.

    A link, a short name or a ``subst`` drive leads there too (#7681).
    """
    if any(map(_leads_to_a_server, files)):
        return True
    roots = [base.parts for base in bases]
    own = {Path(*file.parts[:end]) for file in files for end in _own_folders(file.parts, roots)}
    identities = {_identity(path) for path in {*files, *own}} - {None}
    escaped, parted = _read_by_windows(text)
    # cmd.exe pairs quotes by its own rules (``cmd /c ""a b\x" c"``), so what stands
    # between any two of them may be a path too.
    words = {
        part.replace("\\", "/").strip()
        for reading in (escaped.replace("\\", "/"), parted.replace("\\", "/"), text)
        for word in (*_every_word(reading), *re.split(r"[\"']", reading))
        for part in (word, word.partition("=")[2])
    }
    paths = {path for word in words for path in _absolute_paths(word) or (word,)}
    paths = {path for path in paths if Path(path) != Path() and not _asks_a_server(path)}
    # cmd.exe runs ``x.cmd`` as ``x``.
    paths |= {path + file.suffix for path in paths for file in files}
    return bool(identities) and _names_identity(paths, identities, bases, certain=False)


def _every_word(command: str) -> Iterator[str]:
    """The words of *command*, and those inside a quoted one (``sh -c 'a b'``)."""
    for word in _words(command, comments=False) or ():
        yield word
        if word != command:
            yield from _every_word(word)


def _asks_a_server(path: str) -> bool:
    """Whether looking *path* up on Windows may contact a server, and sign in to it (#7681)."""
    import os

    from ..utils.stat_token import filesystem_is_local

    if os.name != "nt":
        return False
    drive = os.path.splitdrive(path)[0]
    return path.startswith("//") or (drive != "" and not filesystem_is_local(f"{drive}/"))


def _leads_to_a_server(path: Path) -> bool:
    """Whether a link on *path* may lead to a server on Windows (#7681).

    Each link is read, never followed: following one to a share signs in there.
    """
    import os

    from ..utils.path_security import is_link_stat

    if os.name != "nt":
        return False
    for _ in range(63):  # Windows follows no more links than this on one path
        path = Path(os.path.abspath(path))
        for end in range(2, len(path.parts) + 1):
            link = Path(*path.parts[:end])
            try:
                if not is_link_stat(os.lstat(link)):
                    continue
            except (OSError, ValueError) as error:
                # What may not be looked at may be a link; else nothing is there to follow.
                return isinstance(error, PermissionError)
            try:
                target = os.readlink(link)
            except (OSError, ValueError):
                return True  # a link nobody can read may lead anywhere
            if not re.fullmatch(r"\\\\\?\\Volume\{[^\\]*\}\\?", target):
                break  # not a disk mounted in a folder
        else:
            return False
        # ``\\?\C:\x`` is on a drive; what else starts that way counts as a server's.
        target = re.sub(r"^\\\\\?\\(?=\w:)", "", target)
        path = link.parent.joinpath(target, *path.parts[end:])
        if _asks_a_server(path.as_posix()):
            return True
    return True


def resolves_to_script(command: str, scripts: Collection[Path], bases: Collection[Path]) -> bool:
    """Whether *command* certainly executes one of *scripts*, links followed (#5667).

    The positive counterpart of :func:`runs_script`. The rule: an entry runs a
    script when a word the shell executes (a command word, or the script operand
    of a shell, an interpreter or ``source``), or any word inside a command
    substitution, is the same file as a bundle script. A data argument
    (``echo <path>``) does not count. Words are plain paths after the
    ``${CLAUDE_PROJECT_DIR}``, ``$HOME`` and ``~`` anchors; identity is
    (device, inode), so ``../x.sh``, a same-named sibling, a case-distinct file
    or a byte-identical copy never matches, while a link or hard link does.
    """
    identities = {_identity(Path(path)) for path in scripts} - {None}
    if not identities:
        return False
    text = _anchored(command, Path(next(iter(bases), Path.cwd())))
    inner = [
        m.group(0)[2:-1] if m.group(0).startswith("$(") else m.group(0)[1:-1]
        for m in _SUBSTITUTIONS.finditer(text)
    ]
    outer = _SUBSTITUTIONS.sub(" ", text)
    if "$(" in outer or "`" in outer:
        # Nested or unbalanced: any word naming the script may run it.
        return _names_identity(_words(outer) or [], identities, bases)
    return _names_identity(_executed_words(_words(outer) or []), identities, bases) or any(
        _names_identity(_words(part) or [], identities, bases) for part in inner
    )


def _anchored(command: str, project_root: Path) -> str:
    """*command* with ``${CLAUDE_PROJECT_DIR}`` and ``$HOME`` spelled out, unless assigned."""
    if _ASSIGNED_ANCHOR.search(command):
        return command
    home = Path.home().as_posix()
    project = project_root.as_posix()
    return _ANCHOR_VARIABLES.sub(lambda m: home if "HOME" in m.groups() else project, command)


def _names_identity(
    words, identities: set, bases: Collection[Path], *, certain: bool = True
) -> bool:
    """Whether one of *words* names a file of *identities*.

    When it must be *certain*, only a plain path counts. Otherwise so does a path that
    may lead there and cannot be looked up.
    """
    for word in words:
        if word.startswith("~/"):
            word = Path.home().as_posix() + word[1:]
        if word in _SEPARATORS or (certain and _NOT_PLAIN.search(word.replace(" ", ""))):
            continue
        anchored = word.startswith("/") or _DRIVE.match(word)
        candidates = [Path(word)] if anchored else [Path(base) / word for base in bases]
        if not certain and any(map(_leads_to_a_server, candidates)):
            return True
        if any(_identity(candidate) in identities for candidate in candidates):
            return True
    return False


# One level of command substitution: set aside, the words around it still count.
_SUBSTITUTIONS = re.compile(r"\$\([^()`]*\)|`[^`]*`")
_INTERPRETERS = frozenset(
    {*_SHELLS, "python", "python3", "node", "ruby", "perl", "pwsh", "powershell", "source", "."}
)


# An interpreter or launcher runs anyone's script: never provenance by itself.
_LAUNCHERS = frozenset({*_INTERPRETERS, "env"})


def _executed_words(words: list[str]) -> Iterator[str]:
    """The words a shell executes: each command word and an interpreter's script operand."""
    start = True
    interpreter = False
    for word in words:
        if word in _SEPARATORS:
            start, interpreter = True, False
            continue
        if start and "=" in word and not word.startswith(("/", ".", "~")):
            continue  # an assignment before the command word
        if start:
            start = False
            interpreter = posixpath.basename(word) in _INTERPRETERS
            yield word
        elif interpreter and not word.startswith(("-", "+")):
            interpreter = False
            yield word


def executed_paths(command: str) -> frozenset[str]:
    """The scripts *command* executes (a command word or script operand with a ``/``).

    Provenance for an edited entry (R151): an added argument keeps the script it
    runs, while a bare command word (``echo``, ``bash``) is anyone's. An
    interpreter or launcher (``/bin/bash``, ``/usr/bin/env``) is anyone's too,
    even spelled as a path: only the script it runs counts.
    """
    return frozenset(_normalized(word) for word in executed_script_words(command))


def executed_script_words(command: str) -> tuple[str, ...]:
    """:func:`executed_paths` as spelled (``/`` separators, case kept), for a resolver.

    On Windows a backslash is a path separator, never a shell escape: it becomes
    ``/`` before splitting, so ``C:\\Users\\...`` stays one absolute path.
    """
    import os

    words = _words(command.replace("\\", "/") if os.name == "nt" else command) or ()
    return tuple(
        word.replace("\\", "/")
        for word in _executed_words(list(words))
        if "/" in word.replace("\\", "/")
        and posixpath.basename(word.replace("\\", "/")) not in _LAUNCHERS
    )


def _identity(path: Path) -> tuple[int, int] | None:
    """The file *path* names, links followed, as (device, inode); ``None`` when absent."""
    import os

    try:
        stat = os.stat(path)
    except (OSError, ValueError):
        return None
    return (stat.st_dev, stat.st_ino)


def _runs(
    text: str,
    pattern: re.Pattern[str],
    paths: frozenset,
    bases: tuple,
    *,
    moved: bool,
    from_cwd: bool = False,
    comments: bool = True,
) -> bool:
    if "$(" in text or "`" in text:
        return True  # a command substitution may build the path around the name
    words = _words(text, comments=comments)
    if words is None:
        return True
    moved = moved or any(word in _DIRECTORY_CHANGES for word in words)
    operands, options = _script_operands(words)
    # An option, ``eval`` or a redirection may hand a quoted word to a shell
    # (``sh -c``, ``cmd /c``, ``pwsh -Command``, ``bash <<<``): rescan it.
    nested = any(_HANDS_TO_SHELL.match(w) for i, w in enumerate(words) if i not in options)
    named = [
        (i, word)
        for i, word in enumerate(words)
        if pattern.search(caseless(word)) or ("\\" in word and _mentions(word, pattern))
    ]
    if not named:
        return True  # the name sits in syntax the words lost: fail closed
    for index, word in named:
        # A backslash the shell left in the word was quoted: a path separator.
        path = word.replace("\\", "/")
        if index in operands:
            # A shell's script operand is one path, judged whole (#5210), from
            # the handler's cwd when it declares one (#5332).
            if not _certainly_elsewhere(path, paths, bases, moved, from_cwd):
                return True
        elif nested and any(mark in word for mark in " \t\\"):
            # The intact word may itself be a script path with a space in it.
            if _names_a_script(path, paths, bases, moved) or _may_run(
                word, pattern, paths, bases, moved=moved, from_cwd=from_cwd
            ):
                return True
        elif not _certainly_elsewhere(path, paths, bases, moved, from_cwd):
            return True
        elif (
            "\\" in word
            and not _absolute_paths(path)
            and _may_run(word, pattern, paths, bases, moved=moved, from_cwd=from_cwd)
        ):
            return True  # a shell the word is piped to reads the quoted escape again
    return False


def _script_operands(words: list[str]) -> tuple[set[int], set[int]]:
    """Indices of shell script operands and of the known options before them (#5210).

    Only a shell word that starts a command, followed by at least one known option
    and then a word that is no option or separator, counts; anything else is left
    to the rescan.
    """
    operands: set[int] = set()
    options: set[int] = set()
    for start, word in enumerate(words):
        if start and words[start - 1] not in _SEPARATORS:
            continue
        if posixpath.basename(word) not in _SHELLS:
            continue
        seen: list[int] = []
        at = start + 1
        while at < len(words):
            if words[at] in ("-o", "+o") and at + 1 < len(words):
                if not _SHELL_OPTION_NAME.match(words[at + 1]):
                    break
                seen += [at, at + 1]
                at += 2
            elif _SHELL_FLAGS.match(words[at]):
                seen.append(at)
                at += 1
            else:
                break
        if seen and at < len(words) and not words[at].startswith(("-", "+")):
            if words[at] not in _SEPARATORS:
                operands.add(at)
                options.update(seen)
    return operands, options


def _absolute_paths(word: str) -> tuple[str, ...]:
    """The absolute paths *word* may name: none, itself, or for ``/c/x`` also ``c:/x`` (#7681)."""
    if _GIT_BASH_DRIVE.match(word):
        return word, _GIT_BASH_DRIVE.sub(r"\1:", word)
    return (word,) if word.startswith("/") or _DRIVE.match(word) else ()


def _names_a_script(word: str, paths: frozenset, bases: tuple, moved: bool) -> bool:
    """Whether *word*, read whole as a path, resolves to a recorded script."""
    if absolute := _absolute_paths(word):
        return any(_normalized(path) in paths for path in absolute)
    relative = posixpath.normpath(word)
    return not moved and any(
        _normalized(f"{base.as_posix()}/{relative}") in paths for base in bases
    )


def _certainly_elsewhere(
    word: str, paths: frozenset, bases: tuple, moved: bool, from_cwd: bool = False
) -> bool:
    """Whether *word* is a plain path that resolves, with certainty, to no script."""
    if _NOT_PLAIN.search(word.replace(" ", "")):
        return False
    if absolute := _absolute_paths(word):
        # ``/n/x`` is looked up as written; the drive Git Bash means may be a server's.
        if any(
            _linked_below(Path(Path(path).anchor or "/"), path)
            for path in absolute
            if path == word or not _asks_a_server(path)
        ):
            return False  # a link may alias the bundle script: identity is not certain
        return all(_normalized(path) not in paths for path in absolute)
    relative = posixpath.normpath(word)
    qualified = "/" in relative or (from_cwd and word.startswith("./"))
    if moved or not qualified or relative.startswith(".."):
        return False  # a bare name, or a directory that is not certain
    if any(_linked_below(base, relative) for base in bases):
        return False  # a link may alias the bundle script: identity is not certain
    return all(_normalized(f"{base.as_posix()}/{relative}") not in paths for base in bases)


def _linked_below(base: Path, relative: str) -> bool:
    """Whether an existing *relative* below *base* goes through a link (or cannot be proven not to).

    A link or junction anywhere on the path may alias a bundle script, so a
    lexical mismatch proves nothing there (fail closed).
    """
    from ..utils.path_security import has_symlink_component

    candidate = Path(base) / relative
    return has_symlink_component(Path(base), candidate) and (
        _leads_to_a_server(candidate) or candidate.is_symlink() or candidate.exists()
    )


def hook_commands(document: Any) -> list[str]:
    """Commands a per-file hook document runs, read from handler positions only (#5136).

    The shared hook grammar locates the handlers, so metadata that merely names
    a script (``env.command``) runs nothing. A shape the grammar does not
    recognize (a Kiro action list, a malformed entry) is scanned whole, as
    before, so it still fails closed.
    """
    from apm_cli.hook_contract import HookContractError, parse_hook_source

    try:
        commands = [declared.command for declared in parse_hook_source(document).commands]
    except HookContractError:
        commands = list(every_hook_command_field(document))
    # Raw text: the matcher reads backslash escapes (#5106).
    return commands


def every_hook_command_field(node: Any) -> Iterator[str]:
    """Every hook command field anywhere in a document the grammar cannot read."""
    from apm_cli.hook_contract import HOOK_COMMAND_KEYS

    if isinstance(node, dict):
        for key, value in node.items():
            if key in HOOK_COMMAND_KEYS and isinstance(value, str):
                yield value
            else:
                yield from every_hook_command_field(value)
    elif isinstance(node, list):
        for item in node:
            yield from every_hook_command_field(item)
