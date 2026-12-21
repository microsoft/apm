#!/usr/bin/env python3
"""CHANGELOG fragments: check, render and assemble ``changelog.d/<pr>.<section>.md``.

Each user-visible PR adds one fragment instead of editing ``## [Unreleased]``
in CHANGELOG.md, so concurrent PRs never touch the same lines. A fragment
holds exactly one bullet line in the format of
``.github/instructions/changelog.instructions.md``. ``cut-release`` assembles
the fragments, plus any legacy ``[Unreleased]`` bullets, into the version
block and deletes them.

Commands (run from the repository root, or pass ``--root``):

- ``check``: validate every fragment.
- ``render [--version X.Y.Z --date YYYY-MM-DD]``: print the release block
  (legacy ``[Unreleased]`` bullets first, then fragments by PR number).
- ``assemble --version X.Y.Z --date YYYY-MM-DD``: write that block into
  CHANGELOG.md under an empty ``## [Unreleased]`` and delete the fragments.
- ``check-unreleased --base-ref REF``: fail when CHANGELOG.md adds a net-new
  bullet under ``## [Unreleased]`` compared with the merge base with REF.
- ``release-check --version X.Y.Z [--approved-sha256 HEX |
  --approved-sha256-from-tag vX.Y.Z] [--max-bullets N] [--body-out FILE]``:
  check the final ``## [X.Y.Z] - DATE`` block against the release bar and
  print its sha256, the digest the CEO approves before the tag.
- ``release-notes --version X.Y.Z --out FILE``: write the block body (the
  published release notes) without checking the bar, for CI dry runs.

A release reads as breaking only when it is: ``Breaking changes`` holds only
``**BREAKING:**`` lines, and every ``**BREAKING:**`` line goes there. Must-act
changes that break nothing go under ``Upgrade notes`` in a minor release.

``render --version`` and ``assemble`` also enforce the release policy
(docs/src/content/docs/reference/compatibility.md, "Versions and deprecations"):

- a patch release (X.Y.Z with Z > 0) refuses ``Breaking changes``; from
  0.41.0 it carries fixes only, so it also refuses ``Added``, ``Removed``
  and ``Upgrade notes`` entries; from 1.0.0 (``RELEASE_BAR_START``) it holds
  only Highlights, Fixed and Security, so it also refuses ``Changed`` and
  ``Deprecated``: a behaviour change waits for the next minor;
- a deprecation leaves ``src/apm_cli/core/deprecations.py`` only in a minor
  release at least two minors after the one that first shipped its warning.
  A removal already announced in a release before 0.41.0 is grandfathered.
  Removals are the catalog keys present at ``--base-ref`` (default: the latest
  ``v*`` tag) and gone from the working tree; deleting the catalog removes
  every entry. A base ref that does not resolve, or a catalog that cannot be
  read there, fails the release instead of skipping the check.

``release-check`` enforces the release bar on the written block:

- no release, of any kind, has a Known issues heading (any level, text
  starting with "known issue", any case): known issues are fixed before the
  tag, never listed;
- a patch from ``RELEASE_BAR_START`` has only Highlights, Fixed and Security
  sections and at most ``--max-bullets`` (default 10) list items, Highlights
  included;
- with ``--approved-sha256``, the block digest must equal the approved one;
- with ``--approved-sha256-from-tag vX.Y.Z`` (the tag run), the approved
  digest is read from the annotated tag's message, a line
  ``approved-sha256: <64 hex>``. A missing tag, a lightweight tag, a message
  without exactly one such digest, or a tag that is not ``v<version>`` fails
  closed.

Headings and list items are read as CommonMark spells them: an ATX heading
(0-3 spaces, 1-6 ``#``, a space or tab, optional closing ``#``s), a setext
heading (a text line underlined with ``=`` or ``-``), and a list item
(``-``, ``*`` or ``+`` then a space or tab, any indent; a thematic break such
as ``* * *`` is not one).

The block runs from its ``## [X.Y.Z]`` heading line (0-3 spaces indent) up
to, not including, the next ``## [`` heading (0-3 spaces indent).
Normalization: CRLF becomes LF, trailing blank lines are dropped, and exactly
one newline (LF) is appended; the digest is the sha256 hex of that text
encoded UTF-8. The regent skill's guard computes the same digest. The body
(``--body-out``, ``release-notes``) is that block without its heading line,
leading blank lines dropped: it is the GitHub Release body, verbatim.
Without an approved digest a block that meets the bar passes with a
warning: the tag run reads the approved digest from the tag.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import re
import shutil
import subprocess
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

FRAGMENT_DIR = "changelog.d"
CHANGELOG = "CHANGELOG.md"
UNRELEASED = "## [Unreleased]"
HIGHLIGHTS = "Highlights"
BREAKING = "Breaking changes"
UPGRADE_NOTES = "Upgrade notes"
BREAKING_MARKER = "**BREAKING:**"
# Release order. PRs never write Highlights; cut-release adds them at release.
SECTIONS = (
    BREAKING,
    UPGRADE_NOTES,
    "Added",
    "Changed",
    "Deprecated",
    "Removed",
    "Fixed",
    "Security",
)
SECTION_SLUGS: Mapping[str, str] = {
    section.lower().replace(" ", "-"): section for section in SECTIONS
}
# The old combined section, still accepted from fragments and [Unreleased]:
# each line goes to Breaking changes or Upgrade notes by its marker.
LEGACY_SECTION = "Breaking changes and upgrade notes"
LEGACY_SLUG = LEGACY_SECTION.lower().replace(" ", "-")
NON_FRAGMENT_FILES = frozenset({"README.md", ".gitkeep"})

_FRAGMENT_NAME = re.compile(r"(?P<pr>[1-9][0-9]*)\.(?P<slug>[a-z-]+)\.md")
_TRAILING_REFS = re.compile(r"\(([^()]*)\)$")
# A fixed fragment may close with this one comment line: why it has no bug-ledger row.
_LEDGER_NOT_APPLICABLE = re.compile(r"<!-- ledger: n/a [ -~]+ -->")
_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+.]?[0-9A-Za-z.]+)?")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_PATCH = re.compile(r"[0-9]+\.[0-9]+\.(?P<patch>[0-9]+)")
_MINOR = re.compile(r"(?P<major>[0-9]+)\.(?P<minor>[0-9]+)")
# A patch never breaks; from POLICY_START it also carries fixes only.
PATCH_FORBIDDEN = (BREAKING, UPGRADE_NOTES, "Added", "Removed")
DEPRECATIONS = "src/apm_cli/core/deprecations.py"
# Only removal dates already announced before this minor are grandfathered.
POLICY_START = (0, 41)
# From this minor a patch holds only these sections, at most MAX_PATCH_BULLETS bullets.
RELEASE_BAR_START = (1, 0)
RELEASE_BAR_SECTIONS = (HIGHLIGHTS, "Fixed", "Security")
RELEASE_BAR_FORBIDDEN = (*PATCH_FORBIDDEN, "Changed", "Deprecated")
MAX_PATCH_BULLETS = 10
_KNOWN_ISSUE = re.compile(r"known issue", re.IGNORECASE)
_VERSION_HEADING = re.compile(r" {0,3}##[ \t]+\[")
_ATX_HEADING = re.compile(r" {0,3}#{1,6}(?:[ \t]+(?P<name>.*?))?(?:[ \t]+#+)?[ \t]*")
_SETEXT_UNDERLINE = re.compile(r" {0,3}(?:=+|-+)[ \t]*")
_THEMATIC_BREAK = re.compile(r" {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*")
_LIST_ITEM = re.compile(r"[ \t]*[-*+][ \t]")
_APPROVED_LINE = re.compile(r"approved-sha256: (?P<digest>[0-9a-f]{64})")
WARNING_MINORS = 2


class ChangelogError(ValueError):
    """The fragments or CHANGELOG.md cannot form a release block."""


@dataclass(frozen=True)
class Fragment:
    """One fragment file: the PR, its section and its single bullet line."""

    pr: int
    section: str
    line: str


def fragment_line(text: str) -> str:
    """Return the fragment body: CRLF or LF line endings, one trailing newline dropped.

    A closing ``<!-- ledger: n/a <reason> -->`` line is for the bug-ledger gate, never the
    changelog.
    """
    body = text.replace("\r\n", "\n").removesuffix("\n")
    line, newline, marker = body.partition("\n")
    return line if newline and _LEDGER_NOT_APPLICABLE.fullmatch(marker) else body


def route_section(section: str, line: str) -> str:
    """Return the release section of ``line`` filed under ``section``.

    Only the legacy combined section is rerouted, by the line's marker.
    """
    if section != LEGACY_SECTION:
        return section
    return BREAKING if line.startswith(f"- {BREAKING_MARKER} ") else UPGRADE_NOTES


def marker_problem(section: str, line: str) -> str | None:
    """Return why ``line`` cannot sit under ``section``, or None."""
    if section == BREAKING and not line.startswith(f"- {BREAKING_MARKER} "):
        return (
            f"a {BREAKING} line must start with '- {BREAKING_MARKER} '; "
            f"a must-act change that breaks nothing goes in {UPGRADE_NOTES}"
        )
    if section != BREAKING and BREAKING_MARKER in line:
        return f"a {BREAKING_MARKER} line goes only in {BREAKING}, starting with the marker"
    return None


def fragment_problems(name: str, text: str) -> list[str]:
    """Return every rule ``changelog.d/<name>`` with content ``text`` breaks.

    Line endings do not matter: an editor saving CRLF passes like one saving LF.
    """
    match = _FRAGMENT_NAME.fullmatch(name)
    if match is None:
        return [f"name must be <pr>.<section>.md, with section one of: {', '.join(SECTION_SLUGS)}"]
    problems = []
    if match["slug"] not in SECTION_SLUGS and match["slug"] != LEGACY_SLUG:
        problems.append(
            f"unknown section '{match['slug']}'; use one of: {', '.join(SECTION_SLUGS)}"
        )
    body = fragment_line(text)
    if any(not (char == "\n" or " " <= char <= "~") for char in body):
        problems.append("content must be printable ASCII")
    if not body or "\n" in body:
        return [*problems, "content must be exactly one bullet line"]
    if not body.startswith("- ") or body != body.strip() or body[2:3] == " ":
        problems.append("the line must be a single '- ' bullet without extra whitespace")
    refs = _TRAILING_REFS.search(body)
    numbers = re.findall(r"#([0-9]+)", refs.group(1)) if refs else []
    if not numbers or numbers[-1] != match["pr"]:
        problems.append(f"the line must end with the PR reference, as in '(#{match['pr']})'")
    section = LEGACY_SECTION if match["slug"] == LEGACY_SLUG else SECTION_SLUGS.get(match["slug"])
    if section is not None:
        problem = marker_problem(route_section(section, body), body)
        if problem is not None:
            problems.append(problem)
    return problems


def read_fragments(root: Path) -> list[Fragment]:
    """Read every fragment, failing with all problems found."""
    directory = root / FRAGMENT_DIR
    if not directory.is_dir():
        return []
    fragments: list[Fragment] = []
    problems: list[str] = []
    for path in sorted(directory.iterdir()):
        if path.name in NON_FRAGMENT_FILES:
            continue
        relative = f"{FRAGMENT_DIR}/{path.name}"
        if not path.is_file():
            problems.append(f"{relative}: fragments are files, not directories")
            continue
        text = path.read_bytes().decode("ascii", errors="replace")
        found = fragment_problems(path.name, text)
        if found:
            problems.extend(f"{relative}: {problem}" for problem in found)
            continue
        pr, slug = path.name.split(".")[:2]
        line = fragment_line(text)
        section = LEGACY_SECTION if slug == LEGACY_SLUG else SECTION_SLUGS[slug]
        fragments.append(Fragment(int(pr), route_section(section, line), line))
    if problems:
        raise ChangelogError("\n".join(problems))
    return sorted(fragments, key=lambda fragment: (fragment.pr, fragment.section))


def _unreleased_span(lines: Sequence[str]) -> tuple[int, int] | None:
    """Return ``(heading index, next version heading index)`` of ``[Unreleased]``."""
    for index, line in enumerate(lines):
        if line.rstrip() == UNRELEASED:
            end = next(
                (j for j in range(index + 1, len(lines)) if lines[j].startswith("## ")),
                len(lines),
            )
            return index, end
    return None


def unreleased_bullets(changelog: str) -> list[str]:
    """Return the bullet lines under ``## [Unreleased]`` (no validation)."""
    lines = changelog.splitlines()
    span = _unreleased_span(lines)
    if span is None:
        return []
    return [line.rstrip() for line in lines[span[0] + 1 : span[1]] if line.startswith("- ")]


def legacy_sections(changelog: str) -> dict[str, list[str]]:
    """Parse ``## [Unreleased]`` into ``{section: bullet lines}``, strictly."""
    lines = changelog.splitlines()
    span = _unreleased_span(lines)
    if span is None:
        raise ChangelogError(f"{CHANGELOG} has no '{UNRELEASED}' heading")
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in lines[span[0] + 1 : span[1]]:
        if not line.strip():
            continue
        if line.startswith("### "):
            current = line[4:].strip()
            if current not in (HIGHLIGHTS, LEGACY_SECTION, *SECTIONS):
                raise ChangelogError(f"{CHANGELOG} [Unreleased]: unknown section '{current}'")
        elif line.startswith("- ") and current is not None:
            bullet = line.rstrip()
            sections.setdefault(route_section(current, bullet), []).append(bullet)
        else:
            raise ChangelogError(f"{CHANGELOG} [Unreleased]: unexpected line: {line}")
    return sections


def merge_sections(
    legacy: Mapping[str, Sequence[str]], fragments: Sequence[Fragment]
) -> dict[str, list[str]]:
    """Legacy bullets first, then fragments by PR, in release section order."""
    merged: dict[str, list[str]] = {}
    for section in (HIGHLIGHTS, *SECTIONS):
        lines = [*legacy.get(section, ()), *(f.line for f in fragments if f.section == section)]
        if lines:
            merged[section] = lines
    return merged


def render_sections(sections: Mapping[str, Sequence[str]]) -> str:
    """Render ``### <Section>`` blocks in cut-release format."""
    blocks = [f"### {section}\n\n" + "\n".join(lines) + "\n" for section, lines in sections.items()]
    return "\n".join(blocks)


def release_block(
    root: Path,
    version: str | None = None,
    date: str | None = None,
    base_ref: str | None = None,
) -> str:
    """Render the release block from legacy bullets and fragments."""
    changelog = (root / CHANGELOG).read_text(encoding="utf-8")
    sections = merge_sections(legacy_sections(changelog), read_fragments(root))
    if not sections:
        raise ChangelogError("nothing to release: no fragments and no [Unreleased] bullets")
    problems = [
        f"{CHANGELOG} [Unreleased] {section}: {problem}: {line}"
        for section, lines in sections.items()
        for line in lines
        if (problem := marker_problem(section, line)) is not None
    ]
    if problems:
        raise ChangelogError("\n".join(problems))
    body = render_sections(sections)
    if version is None:
        return body
    _require_version(changelog, version, date)
    problems = [
        f"{version} is a patch release but has {section}; a patch carries fixes only: "
        f"move a fix to Fixed (or Security); a behaviour change waits for the next minor"
        for section in patch_forbidden(version)
        if section in sections
    ]
    problems += removal_problems(root, version, base_ref, date)
    if problems:
        raise ChangelogError("\n".join(problems))
    return f"## [{version}] - {date}\n\n{body}"


def is_patch(version: str) -> bool:
    """Return True for X.Y.Z with Z > 0."""
    match = _PATCH.match(version)
    return match is not None and int(match["patch"]) > 0


def is_policy_patch(version: str) -> bool:
    """Return True for a patch release the release policy governs (0.41.0 on)."""
    return is_patch(version) and minor_of(version) >= POLICY_START


def is_release_bar_patch(version: str) -> bool:
    """Return True for a patch the release bar governs (1.0.0 on): fixes only."""
    return is_patch(version) and minor_of(version) >= RELEASE_BAR_START


def patch_forbidden(version: str) -> tuple[str, ...]:
    """Return the sections ``version`` may not carry; none for a minor or major."""
    if is_release_bar_patch(version):
        return RELEASE_BAR_FORBIDDEN
    if is_policy_patch(version):
        return PATCH_FORBIDDEN
    return (BREAKING,) if is_patch(version) else ()


def minor_of(version: str) -> tuple[int, int]:
    """Return ``(major, minor)`` of ``X.Y`` or ``X.Y.Z``."""
    match = _MINOR.match(version)
    if match is None:
        raise ChangelogError(f"not a version: '{version}'")
    return int(match["major"]), int(match["minor"])


@dataclass(frozen=True)
class CatalogEntry:
    """A deprecation catalog entry: when its warning first shipped and when it goes."""

    key: str
    since: str | None
    removal: str | None
    removal_floor: str | None = None


def catalog_entries(source: str) -> dict[str, CatalogEntry]:
    """Read every ``Deprecation(key=..., since=..., removal=...)`` in ``source``."""
    entries: dict[str, CatalogEntry] = {}
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "Deprecation"):
            continue
        fields = {
            kw.arg: kw.value.value
            for kw in node.keywords
            if kw.arg in ("key", "since", "removal", "removal_floor")
            and isinstance(kw.value, ast.Constant)
        }
        # Positional indices follow the Deprecation dataclass constructor.
        for index, name in ((0, "key"), (5, "since"), (6, "removal"), (7, "removal_floor")):
            if index < len(node.args) and isinstance(arg := node.args[index], ast.Constant):
                fields[name] = arg.value
        if isinstance(fields.get("key"), str):
            entries[fields["key"]] = CatalogEntry(
                fields["key"],
                fields.get("since"),
                fields.get("removal"),
                fields.get("removal_floor"),
            )
    return entries


def _warning_minors(
    root: Path, base_ref: str, entry: CatalogEntry, start: tuple[int, int], stop: tuple[int, int]
) -> set[tuple[int, int]]:
    """Collect distinct reachable minors with the same notice, up to the policy threshold."""
    tags = _git(root, "tag", "--merged", base_ref, "--sort=-v:refname", "--list", "v[0-9]*")
    if tags.returncode:
        raise ChangelogError(f"cannot check warning history at {base_ref}: {tags.stderr.strip()}")
    warned: set[tuple[int, int]] = set()
    for tag in tags.stdout.splitlines():
        if not _PATCH.fullmatch(tag[1:]):
            continue
        minor = minor_of(tag[1:])
        if minor in warned or not start <= minor < stop:
            continue
        prior = catalog_entries(base_catalog(root, tag) or "").get(entry.key)
        if prior is not None and prior.removal == entry.removal:
            warned.add(minor)
            if len(warned) == WARNING_MINORS or (entry.removal and minor < POLICY_START):
                break
    return warned


def removal_problem(
    root: Path, base_ref: str, entry: CatalogEntry, version: str, date: str | None = None
) -> str | None:
    """Return why ``version`` (released on ``date``) may not remove ``entry``, or None."""
    where = f"{version} removes deprecation '{entry.key}'"
    if is_policy_patch(version):
        return f"{where}, but removals ship only in minor releases"
    release = minor_of(version)
    if entry.removal is not None and release < minor_of(entry.removal):
        return f"{where} before its announced removal in {entry.removal}"
    if entry.removal_floor and (date is None or date < entry.removal_floor):
        return (
            f"{where} dated {date}, but its removal was announced as not before "
            f"{entry.removal_floor}"
        )
    if entry.since is None:
        if entry.removal and _warning_minors(root, base_ref, entry, (0, 0), POLICY_START):
            return None
        return f"{where}, but its catalog entry has no 'since'; the warning's age is unknown"
    since = minor_of(entry.since)
    # 'since' bounds the search; it is not evidence that the notice shipped.
    warned = _warning_minors(root, base_ref, entry, since, release)
    if entry.removal is not None and any(minor < POLICY_START for minor in warned):
        return None
    earliest = (since[0], since[1] + WARNING_MINORS)
    if release < earliest:
        return (
            f"{where}, but its warning first shipped in {entry.since}; it must warn for "
            f"{WARNING_MINORS} minor releases first (earliest removal: "
            f"{earliest[0]}.{earliest[1]}.0)"
        )
    if len(warned) < WARNING_MINORS:
        return (
            f"{where}, but it must warn for {WARNING_MINORS} minor releases; "
            f"distinct earlier minors with matching tagged notices: {len(warned)}"
        )
    return None


def _previous_release(root: Path) -> str:
    described = _git(root, "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*", "HEAD")
    if described.returncode != 0:
        raise ChangelogError(
            f"cannot find the previous release tag to check removals; pass --base-ref "
            f"({described.stderr.strip()})"
        )
    return described.stdout.strip()


def base_catalog(root: Path, base_ref: str) -> str | None:
    """Return the catalog source at ``base_ref``, or None when it has no catalog.

    Anything else -- a ref that does not resolve, an unreadable tree -- raises,
    so a typo or a shallow clone cannot skip the removal check.
    """
    resolved = _git(root, "rev-parse", "--verify", "--quiet", f"{base_ref}^{{commit}}")
    if resolved.returncode != 0:
        raise ChangelogError(
            f"cannot check removals: --base-ref '{base_ref}' is not a commit here "
            f"(fetch it, or pass an existing ref)"
        )
    commit = resolved.stdout.strip()
    listed = _git(root, "ls-tree", "--name-only", commit, "--", DEPRECATIONS)
    if listed.returncode != 0:
        raise ChangelogError(
            f"cannot check removals: cannot list {DEPRECATIONS} at {base_ref}: "
            f"{listed.stderr.strip()}"
        )
    if not listed.stdout.strip():
        return None
    shown = _git(root, "show", f"{commit}:{DEPRECATIONS}")
    if shown.returncode != 0:
        raise ChangelogError(
            f"cannot check removals: cannot read {DEPRECATIONS} at {base_ref}: "
            f"{shown.stderr.strip()}"
        )
    return shown.stdout


def removal_problems(
    root: Path, version: str, base_ref: str | None, date: str | None = None
) -> list[str]:
    """Check every catalog key removed since ``base_ref`` against the policy.

    A deleted catalog removes every entry the base release shipped. ``date`` is
    the release date, held against each entry's announced removal floor.
    """
    base_ref = base_ref or _previous_release(root)
    source = base_catalog(root, base_ref)
    if source is None:
        return []
    before = catalog_entries(source)
    current = root / DEPRECATIONS
    after = catalog_entries(current.read_text(encoding="utf-8")) if current.is_file() else {}
    return [
        problem
        for key in sorted(before.keys() - after.keys())
        if (problem := removal_problem(root, base_ref, before[key], version, date)) is not None
    ]


def assemble(root: Path, version: str, date: str, base_ref: str | None = None) -> list[Path]:
    """Write the version block into CHANGELOG.md and delete the fragments."""
    block = release_block(root, version, date, base_ref)
    path = root / CHANGELOG
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    span = _unreleased_span(lines)
    if span is None:
        raise ChangelogError(f"{CHANGELOG} has no '{UNRELEASED}' heading")
    tail = lines[span[1] :]
    updated = [*lines[: span[0] + 1], "\n", block, *(["\n", *tail] if tail else [])]
    path.write_text("".join(updated), encoding="utf-8", newline="\n")
    removed = [
        path
        for path in sorted((root / FRAGMENT_DIR).glob("*.md"))
        if path.name not in NON_FRAGMENT_FILES
    ]
    for fragment in removed:
        fragment.unlink()
    return removed


def _require_version(changelog: str, version: str, date: str | None) -> None:
    if _VERSION.fullmatch(version) is None:
        raise ChangelogError(f"version must look like X.Y.Z, got '{version}'")
    if date is None or _DATE.fullmatch(date) is None:
        raise ChangelogError(f"date must be YYYY-MM-DD, got '{date}'")
    if f"## [{version}]" in changelog:
        raise ChangelogError(f"{CHANGELOG} already has a '## [{version}]' block")


def new_unreleased_bullets(base: str, head: str) -> list[str]:
    """Return the bullets ``head`` adds under ``[Unreleased]``, net of removals.

    Editing or rewording an existing bullet (one removed, one added) passes;
    so does moving bullets out at release. Only a net-new bullet is reported.
    """
    before, after = Counter(unreleased_bullets(base)), Counter(unreleased_bullets(head))
    added = list((after - before).elements())
    removed = sum((before - after).values())
    return added if len(added) > removed else []


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    executable = shutil.which("git")
    if executable is None:
        raise ChangelogError("git is required")
    return subprocess.run(  # noqa: S603 - resolved executable, argument vector, no shell
        [executable, *args], cwd=root, capture_output=True, text=True, check=False
    )


def check_unreleased(root: Path, base_ref: str) -> list[str]:
    """Return net-new ``[Unreleased]`` bullets in the working tree vs the merge base."""
    merge_base = _git(root, "merge-base", base_ref, "HEAD")
    # A shallow CI checkout of a PR merge commit has no merge base; its first
    # parent is the base ref itself.
    base = merge_base.stdout.strip() if merge_base.returncode == 0 else base_ref
    shown = _git(root, "show", f"{base}:{CHANGELOG}")
    if shown.returncode != 0:
        raise ChangelogError(f"cannot read {CHANGELOG} at {base}: {shown.stderr.strip()}")
    head = (root / CHANGELOG).read_text(encoding="utf-8")
    return new_unreleased_bullets(shown.stdout, head)


def version_block(changelog: str, version: str) -> str | None:
    """Return the normalized ``## [version]`` block, or None when it is missing.

    CRLF becomes LF, trailing blank lines are dropped, one ``\\n`` ends it.
    """
    lines = changelog.replace("\r\n", "\n").split("\n")
    heading = re.compile(rf" {{0,3}}##[ \t]+\[{re.escape(version)}\][ \t]")
    start = next((index for index, line in enumerate(lines) if heading.match(line)), None)
    if start is None:
        return None
    end = next(
        (index for index in range(start + 1, len(lines)) if _VERSION_HEADING.match(lines[index])),
        len(lines),
    )
    block = lines[start:end]
    while block and not block[-1].strip():
        block.pop()
    return "\n".join(block) + "\n"


def version_body(block: str) -> str:
    """Return the block without its heading line or leading blank lines: the Release body."""
    lines = block.splitlines()[1:]
    while lines and not lines[0].strip():
        lines.pop(0)
    return "\n".join(lines) + "\n"


def block_digest(block: str) -> str:
    """Return the sha256 hex of a normalized block, the digest the CEO approves."""
    return hashlib.sha256(block.encode("utf-8")).hexdigest()


def _paragraph_text(line: str) -> bool:
    """Return True when a setext underline below ``line`` makes it a heading."""
    return bool(
        line.strip()
        and not line.startswith("    ")
        and not _ATX_HEADING.fullmatch(line)
        and not _LIST_ITEM.match(line)
        and not _THEMATIC_BREAK.fullmatch(line)
        and not _SETEXT_UNDERLINE.fullmatch(line)
    )


def block_headings(lines: Sequence[str]) -> list[str]:
    """Return the text of every ATX or setext heading after the version heading."""
    headings = []
    previous = ""
    for line in lines[1:]:
        atx = _ATX_HEADING.fullmatch(line)
        if atx:
            headings.append((atx["name"] or "").strip())
        elif _SETEXT_UNDERLINE.fullmatch(line) and _paragraph_text(previous):
            headings.append(previous.strip())
        previous = line
    return headings


def block_list_items(lines: Sequence[str]) -> int:
    """Count ``-``, ``*`` and ``+`` list items; a thematic break is not one."""
    return sum(
        1 for line in lines if _LIST_ITEM.match(line) and not _THEMATIC_BREAK.fullmatch(line)
    )


@dataclass(frozen=True)
class ReleaseCheck:
    """The release bar verdict on one version block."""

    digest: str | None
    sections: tuple[str, ...]
    bullets: int
    problems: tuple[str, ...]
    body: str | None = None


def _bar_problems(
    version: str, sections: Sequence[str], bullets: int, max_bullets: int
) -> list[str]:
    problems = []
    if any(_KNOWN_ISSUE.match(section) for section in sections):
        problems.append(
            f"{version} lists known issues: known issues are fixed before the tag, never listed"
        )
    if is_release_bar_patch(version):
        problems += [
            f"{version} is a patch but has {section or 'an empty heading'}; a patch has only "
            f"{', '.join(RELEASE_BAR_SECTIONS)}: a behaviour change waits for the next minor"
            for section in sections
            if section not in RELEASE_BAR_SECTIONS and not _KNOWN_ISSUE.match(section)
        ]
        if bullets > max_bullets:
            problems.append(
                f"{version} has {bullets} bullets; a patch has at most {max_bullets}: "
                f"group fixes into user-visible themes"
            )
    return problems


def release_check(
    changelog: str,
    version: str,
    approved_sha256: str | None = None,
    max_bullets: int = MAX_PATCH_BULLETS,
    approved_source: str = "the approved",
) -> ReleaseCheck:
    """Check the final ``## [version]`` block against the release bar."""
    if _VERSION.fullmatch(version) is None:
        raise ChangelogError(f"version must look like X.Y.Z, got '{version}'")
    block = version_block(changelog, version)
    if block is None:
        return ReleaseCheck(None, (), 0, (f"{CHANGELOG} has no '## [{version}] - DATE' block",))
    lines = block.splitlines()
    sections = tuple(block_headings(lines))
    bullets = block_list_items(lines)
    digest = block_digest(block)
    problems = _bar_problems(version, sections, bullets, max_bullets)
    if approved_sha256 is not None and approved_sha256.strip().lower() != digest:
        problems.append(
            f"{version} block sha256 {digest} differs from {approved_source} {approved_sha256}: "
            f"the CEO approves the exact text"
        )
    return ReleaseCheck(digest, sections, bullets, tuple(problems), version_body(block))


def tag_approved_digest(root: Path, tag: str, version: str) -> tuple[str | None, str | None]:
    """Return ``(digest, None)`` from an annotated tag's message, or ``(None, problem)``."""
    if tag != f"v{version}":
        return None, f"tag {tag} is not v{version}"
    shown = _git(root, "for-each-ref", f"refs/tags/{tag}", "--format=%(objecttype)%00%(contents)")
    if shown.returncode != 0:
        return None, f"cannot read tag {tag}: {shown.stderr.strip()}"
    kind, _, message = shown.stdout.partition("\0")
    if not kind.strip():
        return None, f"tag {tag} does not exist"
    if kind.strip() != "tag":
        return None, f"tag {tag} is lightweight; the approved digest travels in an annotated tag"
    digests = {
        match["digest"]
        for line in message.splitlines()
        if (match := _APPROVED_LINE.fullmatch(line.strip()))
    }
    if len(digests) != 1:
        return None, f"tag {tag} message needs exactly one line 'approved-sha256: <64 hex>'"
    return digests.pop(), None


def _write_body(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8", newline="\n")


def _release_check_command(root: Path, args: argparse.Namespace) -> int:
    changelog = (root / CHANGELOG).read_text(encoding="utf-8")
    approved, source, tag_problem = args.approved_sha256, "the approved", None
    if args.approved_sha256_from_tag is not None:
        tag = args.approved_sha256_from_tag
        approved, tag_problem = tag_approved_digest(root, tag, args.version)
        source = f"the digest approved in tag {tag}"
    result = release_check(changelog, args.version, approved, args.max_bullets, source)
    problems = [*result.problems, *([tag_problem] if tag_problem else [])]
    for problem in problems:
        print(f"[x] {problem}")
    if not problems:
        print(
            f"[+] {args.version}: release bar met ({result.bullets} bullets, "
            f"sections: {', '.join(result.sections) or 'none'})"
        )
        if args.body_out is not None and result.body is not None:
            _write_body(args.body_out, result.body)
            print(f"[+] wrote the release notes body to {args.body_out}")
    if result.digest is not None:
        print(f"[i] sha256 {result.digest}")
    if args.approved_sha256 is None and args.approved_sha256_from_tag is None:
        print("[!] no --approved-sha256: the CEO has not approved this exact text")
    return 1 if problems else 0


def _release_notes_command(root: Path, args: argparse.Namespace) -> int:
    changelog = (root / CHANGELOG).read_text(encoding="utf-8")
    block = version_block(changelog, args.version)
    if block is None:
        raise ChangelogError(f"{CHANGELOG} has no '## [{args.version}] - DATE' block")
    _write_body(args.out, version_body(block))
    print(f"[+] wrote the [{args.version}] release notes body to {args.out}")
    print(f"[i] sha256 {block_digest(block)}")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="repository root")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="validate every fragment")
    render = commands.add_parser("render", help="print the release block (dry run)")
    render.add_argument("--version")
    render.add_argument("--date")
    render.add_argument("--base-ref", help="previous release for the removal check")
    assemble_cmd = commands.add_parser("assemble", help="write the version block")
    assemble_cmd.add_argument("--version", required=True)
    assemble_cmd.add_argument("--date", required=True)
    assemble_cmd.add_argument("--base-ref", help="previous release for the removal check")
    unreleased = commands.add_parser("check-unreleased", help="reject new [Unreleased] bullets")
    unreleased.add_argument("--base-ref", required=True)
    bar = commands.add_parser("release-check", help="check a version block against the bar")
    bar.add_argument("--version", required=True)
    approval = bar.add_mutually_exclusive_group()
    approval.add_argument("--approved-sha256", help="the block digest the CEO approved")
    approval.add_argument(
        "--approved-sha256-from-tag",
        metavar="TAG",
        help="read the approved digest from this annotated tag's message",
    )
    bar.add_argument("--max-bullets", type=int, default=MAX_PATCH_BULLETS)
    bar.add_argument(
        "--body-out", type=Path, help="write the release notes body when the bar is met"
    )
    notes = commands.add_parser("release-notes", help="write a version block's body (no bar)")
    notes.add_argument("--version", required=True)
    notes.add_argument("--out", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command; print ``[x]`` diagnostics and return 1 on failure."""
    args = _parser().parse_args(argv)
    root: Path = args.root
    try:
        if args.command == "check":
            count = len(read_fragments(root))
            print(f"[+] {count} changelog fragment(s) valid")
        elif args.command == "render":
            if (args.version is None) != (args.date is None):
                raise ChangelogError("pass --version and --date together")
            sys.stdout.write(release_block(root, args.version, args.date, args.base_ref))
        elif args.command == "assemble":
            removed = assemble(root, args.version, args.date, args.base_ref)
            print(f"[+] wrote [{args.version}] to {CHANGELOG}; removed {len(removed)} fragment(s)")
        elif args.command == "release-check":
            return _release_check_command(root, args)
        elif args.command == "release-notes":
            return _release_notes_command(root, args)
        else:
            added = check_unreleased(root, args.base_ref)
            if added:
                print(f"[x] new bullets under {UNRELEASED} in {CHANGELOG}:")
                for line in added:
                    print(f"    {line}")
                print(
                    f"[i] Move each one to {FRAGMENT_DIR}/<pr>.<section>.md "
                    f"(see {FRAGMENT_DIR}/README.md); editing an existing bullet is fine."
                )
                return 1
            print(f"[+] no new bullets under {UNRELEASED}")
    except ChangelogError as exc:
        for line in str(exc).splitlines():
            print(f"[x] {line}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
