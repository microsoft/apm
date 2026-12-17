"""Journey transcript normalizers N1-N7 and the golden file format (#4110).

``test_journeys.py`` and ``regen_goldens.py`` share these helpers, so a golden
is written and compared through the same code.

- N1 ``JOURNEY_ENV`` and ``strip_ansi``; N6 is its ``COLUMNS`` (no soft wrap).
- N2-N4 ``normalize_text`` (hex ids, durations, dates, version, paths).
- N5 ``canonical`` sorts each run of package blocks, so blocks compare as a
  multiset while the lines inside one block stay ordered.
- N7 ``golden_problems`` is the refusal rule of the regen script (O3, O4).
"""

from __future__ import annotations

import os
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path, PurePath

from tests.lifecycle.world.builder import WORLD_COLUMNS

GOLDEN_SCHEMA = 1
GOLDEN_HEADER = f"# apm journey golden v{GOLDEN_SCHEMA}"
GOLDENS = Path(__file__).parent / "goldens"

# N1 / N6: the environment every journey command runs with. N6 asks for no soft
# wrap; COLUMNS=200 still wraps the longest diagnostics, so the journeys keep
# the lifecycle world's 400.
JOURNEY_ENV: Mapping[str, str] = {
    "NO_COLOR": "1",
    "TERM": "dumb",
    "COLUMNS": str(WORLD_COLUMNS),
    "LANG": "C.UTF-8",
    "APM_E2E_TESTS": "1",
}

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_SUBSTITUTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    # N3: the version line carries the build commit.
    (re.compile(r"version \d+\.\d+\.\d+\S*(?: \([0-9a-f]{7,40}\))?"), "version <VER>"),
    # N3: the running APM a self-update check names ("Current version: 0.40.4",
    # "already on the latest version: 0.40.4"); any other "version:" is content.
    (
        re.compile(r"\b(Current|the latest) version: \d+\.\d+\.\d+[^\s,;]*"),
        r"\1 version: <VER>",
    ),
    # N3: the running APM a newer-writer warning names (#5549).
    (re.compile(r"this APM \d+\.\d+\.\d+[^\s.,;]*"), "this APM <VER>"),
    # N2: hex ids.
    (re.compile(r"sha256:[0-9a-f]{64}"), "sha256:<H>"),
    (re.compile(r"sha256:[0-9a-f]{8,63}(?=\.\.\.)"), "sha256:<H>"),
    (re.compile(r"\b[0-9a-f]{40}\b"), "<SHA40>"),
    (re.compile(r"@[0-9a-f]{8}\b"), "@<SHA8>"),
    # A mutable ref's plan line: "ref: main (abc1234 -> def5678)" (served commits
    # carry each runner's own dates, so their SHAs differ across machines).
    (re.compile(r"\(([0-9a-f]{7}) -> ([0-9a-f]{7})\)"), "(<SHA7> -> <SHA7>)"),
    (re.compile(r"=[0-9a-f]{12}(?=\.\.\.)"), "=<SHA12>"),
    # N3: durations and dates.
    (re.compile(r"\b(in|after) \d+(?:\.\d+)?s\b"), r"\1 <DUR>"),
    # N3: the age of a cached policy ("cached, fetched 6s ago").
    (re.compile(r"\bfetched \d+[smhd] ago\b"), "fetched <AGE> ago"),
    (
        re.compile(
            r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?"
        ),
        "<DATE>",
    ),
)
# The engine driver's usage line names the module; the binary names itself.
_ENTRY_POINT = re.compile(r"(?:\S*python\S*|\S*/python3?) -m apm_cli\.cli")
_BLOCK_HEAD = re.compile(r"^\s*\[\+\] \S")
_BLOCK_CHILD = re.compile(r"^\s*\|--")
_RULE = re.compile(r"^[\s+\-|=_.:]*$")
_ADJACENT_TOKEN = re.compile(r"\b([A-Za-z][A-Za-z'-]*) \1\b")


_WINDOWS_SEPARATOR = re.compile(r"(?<=[\w.>~-])\\(?=[\w.<-])")


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)


def unwrap_at_paths(text: str, placeholders: Iterable[str]) -> str:
    """N4: canonicalize prose wrapped around a masked path.

    APM wraps prose at a fixed width, so where a line breaks depends on the
    temporary directory's length (xdist workers, the pytest run number, short
    Windows world roots): the break can fall beside the path or several words
    later (``... and ~`` / ``(user scope)``). On one command's normalized
    stream, a path starting a line joins the previous line, a path ending a
    line joins the next prose line, and every block of prose lines (not
    indented, not a status, table or rule line) that holds a path is joined
    into one line. Block boundaries do not move with the path, so the result
    does not either, and every word keeps its order.
    """
    names = [re.escape(name) for name in placeholders]
    if not names:
        return text
    token = rf"(?:{'|'.join(names)})\S*"
    text = re.sub(rf"[ \t]*\n({token})", r" \1", text)
    text = re.sub(rf"({token})[ \t]*\n(?=[^\s\[|])", r"\1 ", text)
    found = re.compile("|".join(names))
    lines = text.split("\n")
    out: list[str] = []
    block: list[str] = []
    for line in [*lines, ""]:
        if _is_prose(line):
            block.append(line)
            continue
        if block:
            joined = any(found.search(part) for part in block)
            out.extend([" ".join(part.strip() for part in block)] if joined else block)
            block = []
        out.append(line)
    return "\n".join(out[:-1])


def _is_prose(line: str) -> bool:
    """A line wrapped prose can continue: not blank, not indented, not a status or table line."""
    return bool(line) and not line[0].isspace() and line[0] not in "[|+-=#*>$"


def normalize_text(text: str, paths: Mapping[str, Path | str]) -> str:
    """Apply N1-N4: strip ANSI, mask paths (longest first), hex ids, durations, dates."""
    text = strip_ansi(text).replace("\r\n", "\n")
    ordered = sorted(paths.items(), key=lambda item: -len(str(item[1])))
    for placeholder, path in ordered:
        # A file:// URI of the path (git remotes): file:///C:/a%20b on Windows, file:///tmp/x
        # elsewhere. Masked first, so both read file://<PLACEHOLDER> as on POSIX.
        if isinstance(path, PurePath) and path.is_absolute():
            text = text.replace(path.as_uri(), f"file://{placeholder}")
    for placeholder, path in ordered:
        raw = str(path)
        for form in {raw, raw.replace("\\", "/")}:
            text = text.replace(form, placeholder)
    if os.name == "nt":
        # APM prints native separators on Windows; goldens and key lines use "/".
        text = _WINDOWS_SEPARATOR.sub("/", text)
    text = _ENTRY_POINT.sub("apm", text)
    for pattern, replacement in _SUBSTITUTIONS:
        text = pattern.sub(replacement, text)
    return "\n".join(line.rstrip() for line in text.split("\n"))


def mask_commits(text: str, commits: Iterable[str]) -> str:
    """N2: a commit the journey made itself reads ``<COMMIT>`` in any abbreviation (7+ hex).

    Its hash follows generated content (a lockfile stamped with the running APM
    version, platform newlines), so it changes on a release bump or on Windows
    without any change in behavior. Other hashes stay literal.
    """
    for full in commits:
        # Only a true prefix of the commit is its abbreviation; a hash that shares
        # just the first seven digits is another revision and stays literal.
        text = re.sub(
            rf"\b{re.escape(full[:7])}[0-9a-f]{{0,33}}\b",
            lambda match, full=full: "<COMMIT>" if full.startswith(match[0]) else match[0],
            text,
        )
    return text


def is_block_line(line: str) -> bool:
    return bool(_BLOCK_HEAD.match(line) or _BLOCK_CHILD.match(line))


def package_blocks(lines: Iterable[str]) -> list[list[str]]:
    """N5: every ``[+]`` header line with its ``|--`` children."""
    blocks: list[list[str]] = []
    for line in lines:
        if _BLOCK_HEAD.match(line):
            blocks.append([line])
        elif _BLOCK_CHILD.match(line) and blocks:
            blocks[-1].append(line)
    return [block for block in blocks if len(block) > 1]


# Dependencies resolve concurrently, so their progress lines arrive in any order.
_RESOLVING = "[>] Resolving "


def canonical(lines: list[str]) -> list[str]:
    """N5: sort each run of consecutive package blocks or resolve-progress lines.

    Other lines keep their order.
    """
    out: list[str] = []
    index = 0
    while index < len(lines):
        progress: list[str] = []
        while index < len(lines) and lines[index].startswith(_RESOLVING):
            progress.append(lines[index])
            index += 1
        if progress:
            out.extend(sorted(progress))
            continue
        run: list[list[str]] = []
        while index < len(lines) and _BLOCK_HEAD.match(lines[index]):
            block = [lines[index]]
            index += 1
            while index < len(lines) and _BLOCK_CHILD.match(lines[index]):
                block.append(lines[index])
                index += 1
            run.append(block)
        if run:
            for block in sorted(run):
                out.extend(block)
            continue
        out.append(lines[index])
        index += 1
    return out


def render_command(display: str, exit_code: int, stdout: str, stderr: str) -> list[str]:
    """One command of a step transcript (already normalized streams)."""
    lines = [f"$ {display}", f"[exit {exit_code}]", "--- stdout"]
    lines += canonical(stdout.strip("\n").split("\n")) if stdout.strip() else []
    lines.append("--- stderr")
    lines += canonical(stderr.strip("\n").split("\n")) if stderr.strip() else []
    return lines


def render_golden(journey: str, step: int, commands: list[list[str]]) -> str:
    body = [f"{GOLDEN_HEADER}: {journey} step {step}"]
    for command in commands:
        body.extend(command)
    return "\n".join(body) + "\n"


def golden_path(journey: str, step: int, root: Path = GOLDENS) -> Path:
    return root / journey / f"{step:02d}.txt"


def is_json_document(text: str) -> bool:
    """Whether *text* is exactly one JSON document (O4 scope, ruling on #6734).

    "No duplicate output lines" is a human-output law: a JSON document legitimately
    repeats ``{``, ``}`` and keys. Mixed output (a human line beside JSON) is not one
    document and stays fully checked.
    """
    import json

    if not text.strip():
        return False
    try:
        json.loads(text)
    except ValueError:
        return False
    return True


def duplicate_lines(lines: Iterable[str], allow: Iterable[str] = ()) -> list[str]:
    """O4 (i): non-blank lines printed twice; block children and table rules are per-item."""
    allowed = set(allow)
    counted = Counter(
        line.strip()
        for line in lines
        if line.strip() and not _BLOCK_CHILD.match(line) and not _RULE.match(line)
    )
    return sorted(line for line, count in counted.items() if count > 1 and line not in allowed)


def adjacent_tokens(lines: Iterable[str]) -> list[str]:
    """O4 (iii): a word repeated back to back ("the the")."""
    return sorted({m.group(0) for line in lines for m in _ADJACENT_TOKEN.finditer(line)})


def asks_apm_help(args: Sequence[str]) -> bool:
    """Whether APM itself is asked for help (O4, N7, help checks).

    A ``--help`` after ``--`` belongs to the forwarded command
    (``apm install --mcp demo -- server --help``), so APM's output is still checked.
    """
    own = list(args)
    if "--" in own:
        own = own[: own.index("--")]
    return "--help" in own


def golden_problems(text: str, allow: Iterable[str] = ()) -> list[str]:
    """N7: a golden must keep O3 (ASCII) and O4 (no duplicate line within one command).

    *allow* is the journey's ``allow_repeat`` list, the same exemption O4 applies.
    Help output wraps prose freely, so a ``--help`` command is exempt, as in O4.
    """
    problems = []
    if not text.isascii():
        bad = sorted({hex(ord(char)) for char in text if ord(char) > 0x7E})[:5]
        problems.append(f"non-ASCII characters {bad}")
    streams: dict[str, list[str]] = {"stdout": [], "stderr": []}
    stream = "stdout"
    helps = False
    for line in [*text.split("\n"), "$ <end>"]:
        if line.startswith("$ "):
            # A whole-JSON stdout is machine output (#6734 ruling A); stderr stays checked.
            out, err = streams["stdout"], streams["stderr"]
            checked = err if is_json_document("\n".join(out)) else out + err
            if not helps:
                problems.extend(
                    f"duplicate line {dup!r}" for dup in duplicate_lines(checked, allow)
                )
            streams, stream = {"stdout": [], "stderr": []}, "stdout"
            helps = asks_apm_help(line.split())
        elif line in ("--- stdout", "--- stderr"):
            stream = line[4:]
        elif not line.startswith(("--- ", "[exit ", "#")):
            streams[stream].append(line)
    return problems
