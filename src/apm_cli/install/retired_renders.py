"""Retired APM render shapes: the one owner of the stale-render audit decision (#6382).

A newer APM can render a deployed file differently from the release that wrote
it (the flat Copilot hook shape of #6162). ``apm audit --ci`` reports such a
file as *stale*, not drift, only when BOTH hold:

* its lock content hash matches its bytes, and
* its bytes equal what a retired renderer in :data:`RETIRED_RENDERS` produces
  from the same locked inputs the drift replay rendered.

A hash match alone never proves anything: one commit can edit a file and its
lock hash together. Everything else stays a failing drift.

The drift replay records each renderer's inputs while it renders
(:func:`note_render_inputs`, a no-op outside a replay); a retired render runs
only for a drifted file whose lock hash matches, so a clean project renders
nothing extra. :data:`RETIRED_RENDERS` is add-only: an entry, once released,
is never edited or removed (``tests/unit/install/test_retired_renders.py``).
"""

from __future__ import annotations

import contextlib
import copy
import functools
import json
import os
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.drift import DriftFinding
    from apm_cli.integration.targets import TargetProfile

STALE_KIND = "stale"
STALE_CHECK = "stale-render"


@dataclass(frozen=True)
class RenderInputs:
    """What one renderer saw for one deployed file, captured during the replay."""

    target: str
    primitive: str
    values: Mapping[str, Any]


@dataclass(frozen=True)
class RetiredRender:
    """One render shape a released APM wrote and a later release replaced."""

    id: str
    target: str
    primitive: str
    # The first release that no longer writes this shape, and the change that retired it.
    retired_in: str
    retired_by: str
    render: Callable[[Mapping[str, Any]], str]


def _copilot_hooks_nested_groups(values: Mapping[str, Any]) -> str:
    """The Copilot hook file APM wrote before #6162: Claude's nested groups, events renamed."""
    payload = copy.deepcopy(dict(values["payload"]))
    hooks = copy.deepcopy(values["hooks"])
    event_map = values["event_map"]
    if isinstance(hooks, dict):
        renamed: dict[str, Any] = {}
        for raw_event_name, entries in hooks.items():
            event_name = event_map.get(raw_event_name, raw_event_name)
            if event_name in renamed and isinstance(renamed[event_name], list):
                if isinstance(entries, list):
                    renamed[event_name].extend(entries)
                    continue
            renamed[event_name] = entries
        payload["hooks"] = renamed
    payload.setdefault("version", 1)
    return json.dumps(payload, indent=2) + "\n"


# A Markdown link's target, up to a fragment, a space or the closing parenthesis.
def _link_target() -> re.Pattern[str]:
    """The link owner's target pattern (``link_resolver.LINK_PATH_TARGET``), so a link
    the renderer wrote pairs here whole, a spaced HOME included (#7410)."""
    from apm_cli.compilation.link_resolver import LINK_PATH_TARGET

    return LINK_PATH_TARGET


def _earlier_link_spelling(values: Mapping[str, Any]) -> str:
    """A skill file as an APM before #7410 wrote it: today's render with each link
    target replaced by the earlier text for it (*links*, new -> old).

    The earlier text depended on how HOME was spelled when it was written, so it is
    never re-rendered from inputs: :func:`_earlier_links` proves the pairing.
    """
    parts = _link_target().split(values["rendered"])
    links = values["links"]
    text = [parts[0]]
    for target, rest in zip(parts[1::2], parts[2::2], strict=True):
        text.append(f"]({links.get(target, target)}{rest}")
    return "".join(text)


# Add-only. Never edit or remove a released entry; append a new one.
RETIRED_RENDERS: tuple[RetiredRender, ...] = (
    RetiredRender(
        id="copilot-hooks-nested-groups",
        target="copilot",
        primitive="hooks",
        retired_in="0.41.0",
        retired_by="#6162",
        render=_copilot_hooks_nested_groups,
    ),
    RetiredRender(
        id="pre-7410-link-spelling",
        target="*",
        primitive="skills",
        retired_in="1.0.1",
        retired_by="#7410",
        render=_earlier_link_spelling,
    ),
    RetiredRender(
        id="pre-7705-parenthesised-link",
        target="*",
        primitive="skills",
        retired_in="1.0.2",
        retired_by="#7707",
        render=_earlier_link_spelling,
    ),
)
LINK_SPELLING = RETIRED_RENDERS[1]
PARENTHESISED_LINK = RETIRED_RENDERS[2]
# The files whose Markdown links the link rule renders: Markdown, Cursor rules
# (``.mdc``), and Codex agents, whose ``.toml`` embeds the agent's Markdown body (#7410).
LINK_SPELLING_SUFFIXES = frozenset({".md", ".mdc", ".toml"})

# Scratch root -> {absolute rendered path -> inputs}, filled only during a replay
# (or, for the live deploy root, during a frozen install).
_CAPTURES: dict[str, dict[str, RenderInputs]] = {}


@dataclass
class _FrozenScope:
    """A frozen install's deploy root, its committed lock and the files it kept."""

    deploy_root: Path
    lock: LockFile
    user_scope: bool = False
    hashes: dict[str, list[str]] | None = None
    kept: list[tuple[str, RetiredRender]] = field(default_factory=list)


_FROZEN: list[_FrozenScope] = []


def begin_capture(scratch_root: Path) -> None:
    """Record renderer inputs for files the replay renders under *scratch_root*."""
    _CAPTURES[str(scratch_root)] = {}


def note_render_inputs(target: str, primitive: str, path: Path, **values: Any) -> None:
    """Keep *values* for *path* during a drift replay or frozen install; else a no-op.

    Only targets and primitives a retired render covers are kept, as deep
    copies: the live render may go on to mutate what it passed in.
    """
    if not _CAPTURES or not any(
        entry.target == target and entry.primitive == primitive for entry in RETIRED_RENDERS
    ):
        return
    for key in (str(path), *((str(path.resolve()),) if _FROZEN else ())):
        for root, store in _CAPTURES.items():
            if key.startswith(root + os.sep):
                store[key] = RenderInputs(target, primitive, copy.deepcopy(values))
                return


def render_retired(entry: RetiredRender, inputs: RenderInputs) -> str:
    """Render *inputs* in *entry*'s retired shape (counted by the perf harness)."""
    return entry.render(inputs.values)


def _locked_hashes(
    lock: LockFile, deployment_root: Path | None = None, external: Iterable[TargetProfile] = ()
) -> dict[str, list[str]]:
    """Locked path -> every active ledger hash recorded for it.

    A project-relative record is keyed by its project-relative path. A record
    of an *external* target (a root outside *deployment_root*, #6449) is keyed
    by the resolved live path its owning target's locator resolves to.
    """
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.core.deployment_state import LocatorKind

    owners = {target.name: target for target in external}
    hashes: dict[str, list[str]] = {}
    for record in DeploymentLedgerCodec.from_lockfile(lock).records.values():
        locator = record.locator
        if not (record.active_owner and record.content_hash):
            continue
        if locator.kind == LocatorKind.PROJECT_RELATIVE:
            hashes.setdefault(locator.value, []).append(record.content_hash)
            continue
        target = owners.get(locator.target)
        if target is None or deployment_root is None or locator.kind != LocatorKind.TARGET_RELATIVE:
            continue
        try:
            live = DeploymentLedgerCodec.resolve_locator(
                locator, project_root=deployment_root, target=target
            )
        except (OSError, RuntimeError, ValueError):
            continue  # an unresolvable or escaping locator proves nothing
        hashes.setdefault(str(live), []).append(record.content_hash)
    return hashes


def _locked_hash_matches(expected: list[str], file_path: Path) -> bool:
    """Exactly one locked hash, and it is the regular file's hash."""
    from apm_cli.utils.content_hash import compute_file_hash

    if len(expected) != 1 or file_path.is_symlink() or not file_path.is_file():
        return False
    return compute_file_hash(file_path) == expected[0]


def _retired_entry(inputs: RenderInputs, deployed: bytes) -> RetiredRender | None:
    """The retired renderer whose output *deployed* exactly is; only line endings may differ.

    Never the drift diff's ``_normalize``: it drops ``<!-- Build ID -->`` text
    anywhere, even inside a JSON hook command (#6382 review). No content
    marker is stripped.
    """
    from apm_cli.utils.normalization import _normalize_line_endings

    deployed = _normalize_line_endings(deployed)
    return next(
        (
            entry
            for entry in RETIRED_RENDERS
            if entry.target == inputs.target
            and entry.primitive == inputs.primitive
            and _normalize_line_endings(render_retired(entry, inputs).encode("utf-8")) == deployed
        ),
        None,
    )


@contextlib.contextmanager
def frozen_scope(lockfile_path: Path) -> Iterator[None]:
    """Let a frozen install keep a file a retired renderer wrote (#6382 amendment).

    On a clean exit prints one ``[i]`` line per kept file, naming the release
    that retired its shape and the adoption step.
    """
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.policy.ci_checks import resolve_audit_scope

    lock = LockFile.read(lockfile_path) if lockfile_path.is_file() else None
    if lock is None:
        yield
        return
    deploy_root, user_scope, _targets = resolve_audit_scope(lockfile_path.parent, lock)
    scope = _FrozenScope(Path(deploy_root).resolve(), lock, bool(user_scope))
    root = str(scope.deploy_root)
    _FROZEN.append(scope)
    _CAPTURES[root] = {}
    try:
        yield
    finally:
        _FROZEN.remove(scope)
        _CAPTURES.pop(root, None)
    from apm_cli.core.remediation import STALE_RENDER_ADOPT
    from apm_cli.utils.console import _rich_info

    adopt = STALE_RENDER_ADOPT.for_scope(user_scope=scope.user_scope)
    adopt = replace(adopt, then=None) if scope.user_scope else adopt  # nothing to commit
    spelled = [path for path, entry in scope.kept if entry is LINK_SPELLING]
    for path, entry in scope.kept:
        if entry is not LINK_SPELLING:
            _rich_info(
                f"{path} was rendered by an apm older than {entry.retired_in}; kept "
                f"unchanged. {adopt.sentence()}",
                symbol="info",
            )
    if spelled:  # one line for every file an earlier link spelling kept (#7410)
        _rich_info(
            f"{', '.join(spelled)}: links written by an apm older than "
            f"{LINK_SPELLING.retired_in} reach the same files; kept unchanged. "
            f"{adopt.sentence()}",
            symbol="info",
        )


def frozen_user_scope() -> bool:
    """Whether a frozen install of the user scope is running (#7410)."""
    return bool(_FROZEN) and _FROZEN[-1].user_scope


def frozen_scope_active() -> bool:
    """Whether a frozen install (either scope) is running."""
    return bool(_FROZEN)


def keeps_link_spelling(path: Path, rendered: str, rendered_hash: str | None = None) -> bool:
    """Whether a frozen user-scope install keeps *path*, written with an earlier link
    spelling, instead of writing *rendered* (#7410). Writes nothing.

    Only when the file holds the one hash the committed lock records for it and
    differs from *rendered* only in link targets, each reaching the same file. A
    writer that already hashed *rendered* (``write_seam``) passes *rendered_hash*, so
    the check hashes nothing more; a render with no link is never a kept spelling.
    """
    if not _FROZEN or "](" not in rendered:
        return False
    scope = _FROZEN[-1]
    rel = _locked_key(path, scope.deploy_root)
    if scope.hashes is None:
        scope.hashes = _locked_hashes(scope.lock)
    expected = scope.hashes.get(rel, []) if rel is not None else []
    if len(expected) != 1:
        return False
    if rendered_hash is None:
        from apm_cli.utils.atomic_io import normalize_crlf_to_lf
        from apm_cli.utils.content_hash import content_hash_of_bytes

        rendered_hash = content_hash_of_bytes(normalize_crlf_to_lf(rendered).encode("utf-8"))
    # The frozen pre-check proved the file holds its locked hash: a render with that
    # hash is the file itself, so the common case reads and resolves nothing more.
    if rendered_hash == expected[0]:
        return False
    try:
        if path.is_symlink() or not path.is_file():
            return False
        deployed = path.read_bytes()  # sealed-source-exempt: the deployed file, not a source
        entry = _trusted_link_entry(
            rendered, deployed, path, expected, parenthesised_only=not scope.user_scope
        )
        if entry is None:
            return False
    except OSError:
        return False
    scope.kept.append((rel, entry))
    return True


def _locked_key(path: Path, deploy_root: Path) -> str | None:
    """*path*'s lock key under the resolved *deploy_root*: by HOME as spelled when the
    path is under it (no walk), else by its real path through the integration's memo."""
    from apm_cli.compilation.link_resolver import real_path
    from apm_cli.utils.paths import portable_relpath

    home = Path(os.path.abspath(Path.home()))
    try:
        if path.is_relative_to(home) and _real_home(str(home)) == deploy_root:
            return path.relative_to(home).as_posix()
        return portable_relpath(real_path(path), deploy_root)
    except (OSError, ValueError):
        return None


@functools.lru_cache(maxsize=8)
def _real_home(home: str) -> Path:
    return Path(os.path.realpath(home))


def _alias_prefixes() -> list[tuple[str, str]]:
    """``(physical, lexical)`` spellings of HOME, APM_HOME and APM_HOME's parent where
    they differ, longest physical first: the only re-spellings the proof accepts."""
    from apm_cli.core.scope import get_apm_home

    return _alias_prefixes_for(str(Path.home()), str(get_apm_home()))


@functools.lru_cache(maxsize=8)
def _alias_prefixes_for(home: str, apm_home_text: str) -> list[tuple[str, str]]:
    apm_home = Path(apm_home_text)
    pairs = {}
    for path in (Path(home), apm_home, apm_home.parent):
        lexical, physical = os.path.abspath(path), os.path.realpath(path)
        if lexical != physical:
            pairs[physical] = lexical
    return sorted(pairs.items(), key=lambda pair: -len(pair[0]))


def _target(folder: str, link: str) -> str | None:
    """The path *link* names from *folder*, its '..' taken as written; never resolved."""
    if "://" in link or link.startswith(("/", "\\", "mailto:")):
        return None
    return os.path.normpath(os.path.join(folder, link))


def _spellings(path: str, prefixes: list[tuple[str, str]]) -> set[str]:
    """*path* and every spelling of it with a HOME or APM_HOME prefix swapped between its
    physical and lexical forms (two swaps at most, for a prefix inside another)."""
    found = {path}
    for _ in range(2):
        for known in list(found):
            for physical, lexical in prefixes:
                for old, new in ((physical, lexical), (lexical, physical)):
                    if known == old or known.startswith(old.rstrip(os.sep) + os.sep):
                        found.add(new + known[len(old) :])
    return found


def _referenced_file_exists(named: str, pinned_modules: Path | None) -> bool:
    """The file *named* (live coordinates) exists where the proof may look.

    With a pinned replay copy, a package file is checked there, not in the
    live tree: on a cold CI checkout there is no live ``apm_modules`` at
    all, and an unverified live cache must not prove the claim either
    (#7707 review). A file outside ``apm_modules`` has no pinned copy and
    is checked live, as before.
    """
    if pinned_modules is not None:
        parts = Path(named).parts
        if "apm_modules" in parts:
            index = parts.index("apm_modules")
            return pinned_modules.joinpath(*parts[index + 1 :]).is_file()
    return os.path.isfile(named)


def _earlier_links(
    rendered: str,
    deployed: str,
    live: Path,
    *,
    parenthesised_only: bool = False,
    pinned_modules: Path | None = None,
) -> tuple[dict[str, str], bool] | None:
    """``({new: old}, parenthesised)`` for each link target *deployed* spells differently
    from *rendered*; *parenthesised* says a pre-#7705 unrewritten link proved it,
    when everything else is equal and each old target is EXACTLY the text the earlier
    rule wrote: the relative path from a spelling of the file's folder to a spelling of
    the new target, where a spelling only swaps a HOME or APM_HOME prefix between its
    lexical and physical forms. Nothing is normalized: a ``dir/..`` or ``./`` the
    earlier rule never wrote, or a target through any other symbolic link, is not it.
    """
    new_parts = _link_target().split(rendered)
    old_parts = _link_target().split(deployed)
    if len(new_parts) != len(old_parts) or new_parts[::2] != old_parts[::2]:
        return None
    prefixes = _alias_prefixes()
    real = os.path.realpath(live.parent)
    folders = set()
    for folder in (os.path.abspath(live.parent), real):
        folders |= _spellings(folder, prefixes)
    links: dict[str, str] = {}
    parenthesised = False
    for position, (new, old) in enumerate(zip(new_parts[1::2], old_parts[1::2], strict=True)):
        if new == old:
            continue
        named = _target(real, new)
        if named is None or not _referenced_file_exists(named, pinned_modules):
            return None
        sources = _spellings(named, prefixes) | _spellings(os.path.realpath(named), prefixes)
        written = set()
        for source in sources:
            for folder in folders:
                with contextlib.suppress(ValueError):
                    written.add(os.path.relpath(source, folder).replace("\\", "/"))
        if parenthesised_only or old not in written:
            if not _unrewritten_parenthesised(
                old, _source_texts(named, live, pinned_modules), position, len(old_parts[1::2])
            ):
                return None
            parenthesised = True
        if links.setdefault(new, old) != old:
            return None
    return (links, parenthesised) if links else None


def _source_folders(root: Path, live: Path) -> list[tuple[Path, bool]]:
    """``(folder, root_skill)`` source folders *live* could deploy from, under *root*.

    Install rewrites links with the same pattern for every primitive, so the
    folder is rebuilt from *live*'s own layout, preserving its primitive
    directory and member subdirectory: a skill member from
    ``.apm/skills/<name>`` (or a root ``skills/`` bundle, or the package root
    itself for a root ``SKILL.md``), an agent from ``.apm/agents``, a command
    from ``.apm/prompts``, an instruction from ``.apm/instructions``.
    """
    parts = live.parts
    primitives = {
        "agents": "agents",
        "commands": "prompts",
        "prompts": "prompts",
        "instructions": "instructions",
        "rules": "instructions",
    }
    # The layout comes from the path below the deployment root: the
    # primitive directory sits directly under the harness folder
    # (.claude/commands, .agents/skills, ...), so an ancestor folder that
    # happens to be named agents/commands/... above the root is not the
    # layout (#7707 review). Without a harness folder, the last primitive
    # segment is the closest one to the file.
    anchored = [
        index
        for index in range(1, len(parts) - 1)
        if parts[index] in primitives or parts[index] == "skills"
    ]
    index = next(
        (i for i in reversed(anchored) if parts[i - 1].startswith(".")),
        anchored[-1] if anchored else None,
    )
    if index is not None and parts[index] == "skills" and index + 2 < len(parts):
        name, member = parts[index + 1], parts[index + 2 : -1]
        return [
            (root.joinpath(".apm", "skills", name, *member), False),
            (root.joinpath("skills", name, *member), False),
            (root.joinpath(*member), True),
        ]
    if index is not None and parts[index] in primitives:
        member = parts[index + 1 : -1]
        return [(root.joinpath(".apm", primitives[parts[index]], *member), False)]
    return [(root / ".apm" / "skills" / live.parent.name, False)]


def _source_texts(named: str, live: Path, pinned_modules: Path | None = None) -> list[str]:
    """The link targets *live*'s actual source file contains, verbatim, in order.

    The source folder is rebuilt from the package root inside *named* --
    below ``apm_modules/<owner>/<package>``, or above its last ``.apm`` --
    and from the scope root above *live* (a local primitive), in each case
    at the layout :func:`_source_folders` derives from *live*. The source
    file is the single file in that folder whose name starts with the
    deployed stem plus a dot -- a command's ``x.prompt.md``, a rule's
    ``x.instructions.md`` and an agent's ``x.agent.md`` deploy as ``x.md``;
    zero or several matches claim nothing. Only targets that file actually
    wrote are returned: a bare-name link resolved through the context
    registry is claimed as written, and a computed relative path the
    source never contained is not.
    """
    parts = Path(named).parts
    roots = []
    if pinned_modules is not None:
        # Audit replayed a pinned copy in scratch because the live
        # ``apm_modules`` was rejected unverified (#7707 review): the
        # source is read from that pinned copy only, and a package the
        # pinned copy does not hold claims nothing -- never the live file.
        if "apm_modules" not in parts:
            return []
        index = parts.index("apm_modules")
        if index + 2 >= len(parts):
            return []
        roots.append(pinned_modules.joinpath(*parts[index + 1 : index + 3]))
    else:
        if "apm_modules" in parts:
            index = parts.index("apm_modules")
            roots.append(Path(*parts[: index + 3]))
        if ".apm" in parts:
            index = len(parts) - 1 - parts[::-1].index(".apm")
            roots.append(Path(*parts[:index]))
        if ".agents" in live.parts:
            roots.append(Path(*live.parts[: live.parts.index(".agents")]))
    folders = [(root, *folder) for root in roots for folder in _source_folders(root, live)]
    # Only layouts that exist on disk are real source folders: a root-skill
    # layout needs its ``SKILL.md``, the others their folder.
    real = [
        folder
        for root, folder, root_skill in folders
        if ((root / "SKILL.md").is_file() if root_skill else folder.is_dir())
    ]
    # Exactly one candidate folder must exist. More than one (e.g. a root
    # SKILL.md beside .apm/skills/<name>) means the proof is no longer
    # "only the exact earlier render"; none means an unknown layout, since
    # the proof only runs when today's render exists. Either way claim
    # nothing: a rare false drift is fine; a false claim is not.
    if len(set(real)) != 1:
        return []
    try:
        matches = [
            entry
            for entry in real[0].iterdir()
            if entry.is_file() and entry.name.startswith(f"{live.stem}.")
        ]
    except OSError:
        return []
    if len(matches) != 1:
        return []
    from apm_cli.utils.sealed_probe import read_package_text, reraise_integrity

    try:
        # A package source: read through the sealed probe, so a member
        # changed after its seal is refused instead of proving a claim
        # from edited bytes (#6704). An unreadable source claims nothing;
        # the integrity refusal itself propagates.
        text = read_package_text(matches[0])
    except (OSError, UnicodeDecodeError) as exc:
        reraise_integrity(exc)
        return []
    return _link_target().split(text)[1::2]


def _unrewritten_parenthesised(
    old: str, source_links: list[str], position: int, count: int
) -> bool:
    """*old* is a parenthesised link an APM before #7705 left as written (#7707).

    Its pattern stopped at the first ``)``, so the truncated path resolved to
    nothing and the source text deployed unchanged. Accept only that exact
    text: balanced parentheses in *old*, and *old* itself the source file's
    link target at the same *position* -- the k-th target under the same
    splitter, with the same link *count*, so swapped links are refused --
    the same exact-text rule the HOME-spelling check above applies with
    ``old in written``, so a computed spelling the source never wrote
    never passes. The locked hash is proved by the caller where it keeps
    the file.
    """
    return (
        "(" in old
        and old.count("(") == old.count(")")
        and len(source_links) == count
        and source_links[position] == old
    )


def trusts_earlier_spelling(
    rendered: str,
    deployed: bytes,
    live: Path,
    expected: list[str] | None = None,
    *,
    parenthesised_only: bool = False,
    pinned_modules: Path | None = None,
) -> bool:
    """The one owner of "is *deployed* APM's own render, written with an earlier link
    spelling?" (#7410). Frozen install, install's baseline and audit all ask it.

    *deployed* (the file at *live*) must differ from *rendered*, today's render, only
    in link targets that name the same file with a HOME or APM_HOME prefix re-spelled.
    A frozen install or an audit, which keep the file rather than rewrite it, pass the
    lock's *expected* hashes: the file must also hold the one recorded hash. An install
    that rewrites it with *rendered* passes none: equal content is all it needs.
    """
    return (
        _trusted_link_entry(
            rendered,
            deployed,
            live,
            expected,
            parenthesised_only=parenthesised_only,
            pinned_modules=pinned_modules,
        )
        is not None
    )


def _trusted_link_entry(
    rendered: str,
    deployed: bytes,
    live: Path,
    expected: list[str] | None = None,
    *,
    parenthesised_only: bool = False,
    pinned_modules: Path | None = None,
) -> RetiredRender | None:
    """The retired entry proving *deployed*, or ``None``: :data:`LINK_SPELLING` for an
    earlier HOME/APM_HOME spelling, :data:`PARENTHESISED_LINK` when a parenthesised
    link an APM before #7705 left as written is part of the proof (#7707)."""
    from apm_cli.utils.normalization import _normalize_line_endings

    if _normalize_line_endings(deployed) == _normalize_line_endings(rendered.encode("utf-8")):
        return None
    if expected is not None and not _locked_hash_matches(expected, live):
        return None
    try:
        # Line endings aside, as every other comparison here: a CRLF checkout of the
        # earlier render pairs like its LF bytes (QL 09:55, #7410).
        text = _normalize_line_endings(deployed).decode("utf-8")
    except UnicodeDecodeError:
        return None
    found = _earlier_links(
        rendered.replace("\r\n", "\n"),
        text,
        live,
        parenthesised_only=parenthesised_only,
        pinned_modules=pinned_modules,
    )
    if found is None:
        return None
    links, parenthesised = found
    entry = PARENTHESISED_LINK if parenthesised else LINK_SPELLING
    if _normalize_line_endings(
        entry.render({"rendered": rendered, "links": links}).encode("utf-8")
    ) != _normalize_line_endings(deployed):
        return None
    return entry


def keeps_stale_render(path: Path, rendered: str) -> bool:
    """Whether a frozen install keeps *path*, a retired render, instead of writing *rendered*.

    Only when the file differs from *rendered*, its hash is the one hash the
    committed lock records for it, and its bytes equal a retired render of the
    inputs this install captured (line endings aside). Writes nothing.
    """
    if not _FROZEN or not path.is_file() or path.is_symlink():
        return False
    from apm_cli.utils.normalization import _normalize_line_endings
    from apm_cli.utils.paths import portable_relpath

    scope = _FROZEN[-1]
    path = path.resolve()  # the scope root is resolved; so is the captured key
    inputs = _CAPTURES.get(str(scope.deploy_root), {}).get(str(path))
    try:
        deployed = path.read_bytes()
    except OSError:
        return False  # unreadable: the install's own checks report it
    if inputs is None or _normalize_line_endings(deployed) == _normalize_line_endings(
        rendered.encode("utf-8")
    ):
        return False
    rel = portable_relpath(path, scope.deploy_root)
    if scope.hashes is None:
        scope.hashes = _locked_hashes(scope.lock)
    try:
        if not _locked_hash_matches(scope.hashes.get(rel, []), path):
            return False
    except OSError:
        return False
    entry = _retired_entry(inputs, deployed)
    if entry is None:
        return False
    scope.kept.append((rel, entry))
    return True


_INDEXED: dict[int, tuple[Any, dict[str, list[str]]]] = {}


def _hashes_for(lock: LockFile) -> dict[str, list[str]]:
    """The locked-hash index for *lock*, built once per lock object."""
    cached = _INDEXED.get(id(lock))
    if cached is None or cached[0] is not lock:
        cached = _INDEXED[id(lock)] = (lock, _locked_hashes(lock))
    return cached[1]


_PROVEN_ATTR = "_earlier_spellings_proven"


def _proven_for(lock: LockFile) -> set[tuple[str, str, bytes]]:
    """The ``(claim, real path, deployed bytes)`` triples :func:`earlier_spelling_owned` proved for
    *lock*, held on that lock object (never serialized), so they last one command; a copy of
    *lock* starts empty."""
    held = getattr(lock, _PROVEN_ATTR, None)
    if held is None or held[0] != id(lock):
        held = (id(lock), set())
        setattr(lock, _PROVEN_ATTR, held)
    return held[1]


def retired_render_owned(
    rendered: Iterable[Path], physical: Path, lock: LockFile | None, claim: str
) -> bool:
    """Overwrite evidence: *physical* is a retired render of a locked render's inputs (#6382).

    For the overwrite-evidence owner (``render_verdict``): one of *rendered*
    (the locked render's scratch files) has captured renderer inputs, the file
    holds the one hash the lock records for *claim*, and its bytes equal a
    retired renderer's output for those inputs, line endings aside. Reads
    *physical* only when a capture applies.
    """
    if lock is None:
        return False
    deployed: bytes | None = None
    for path in rendered:
        key = str(path)
        root = next((root for root in _CAPTURES if key.startswith(root + os.sep)), None)
        inputs = _CAPTURES[root].get(key) if root is not None else None
        if inputs is None:
            continue
        if deployed is None:  # one hash check and one read, whatever the candidates
            if not _locked_hash_matches(_hashes_for(lock).get(claim, []), physical):
                return False
            deployed = physical.read_bytes()
        if _retired_entry(inputs, deployed) is not None:
            return True  # any owning render may prove it, not only the first
    return False


def earlier_spelling_owned(
    rendered: Iterable[Path],
    physical: Path,
    lock: LockFile | None,
    claim: str,
    *,
    parenthesised_only: bool = False,
) -> bool:
    """Overwrite evidence: *physical* is a locked render an earlier APM wrote with another
    spelling of HOME or APM_HOME in its links (#7410, #7597).

    For the overwrite-evidence owner (``render_verdict``) at user scope: the file holds
    the one hash the lock records for *claim*, and :func:`trusts_earlier_spelling`
    proves one of *rendered* (the locked render's scratch files) differs from it only
    in those links. Reads *physical* only after its hash matches.

    A proof stands for the rest of the command while the bytes stay the same:
    uninstall proves it before the package source goes, then asks again to delete
    the file after the link targets are gone (#7703).
    """
    if lock is None or physical.suffix not in LINK_SPELLING_SUFFIXES:
        return False
    expected = _hashes_for(lock).get(claim, [])
    if not expected or not _locked_hash_matches(expected, physical):
        return False
    deployed = physical.read_bytes()  # sealed-source-exempt: the deployed file, not a source
    proven, key = _proven_for(lock), (claim, os.path.realpath(physical), deployed)
    if key in proven:
        return True
    for path in rendered:
        try:
            text = path.read_text(encoding="utf-8")  # sealed-source-exempt: locked render
        except UnicodeDecodeError:
            continue
        if trusts_earlier_spelling(text, deployed, physical, parenthesised_only=parenthesised_only):
            proven.add(key)
            return True
    return False


def _proves_stale(inputs: RenderInputs, expected: list[str], file_path: Path) -> bool:
    """Both proofs; an unreadable file proves nothing and keeps its drift finding."""
    try:
        return (
            _locked_hash_matches(expected, file_path)
            and _retired_entry(inputs, file_path.read_bytes()) is not None
        )
    except OSError:
        return False


def _claim(path: str, frame) -> tuple[Path, str, Path] | None:
    """``(replayed file, locked-hash key, live file)`` for a finding's *path*.

    A relative path sits under the frame's live deployment root. An absolute path
    names a file under an external target's live root (#6449); the replay frame
    says where its render was replayed (#7481).
    """
    scratch_root, deployment_root = frame
    live = Path(path)
    if not live.is_absolute():
        return scratch_root / path, path, deployment_root / path
    from apm_cli.utils.path_security import resolve_for_containment

    replayed = frame.to_replay(live)
    if replayed is None:
        return None
    try:
        key = str(resolve_for_containment(live))  # as the target's locator resolves
    except (OSError, RuntimeError, ValueError):
        return None
    return replayed, key, live


def mark_stale(
    findings: Iterable[DriftFinding],
    scratch_root: Path,
    deployment_root: Path,
    lock: LockFile,
    targets: Iterable[TargetProfile] = (),
    user_scope: bool = False,
    pinned_modules: Path | None = None,
) -> list[DriftFinding]:
    """Re-kind each ``modified`` finding a retired renderer proves stale.

    A finding for a target whose root lies outside *deployment_root* (a
    *targets* profile with a managed deploy root) names the absolute live path;
    its render was replayed under the target's scratch projection (#6449).
    *pinned_modules* is the replay's pinned ``apm_modules`` copy when audit
    rejected the live tree unverified: the link proof then reads its source
    from that copy only, never the live file (#7707 review). Without one,
    the live tree was the verified replay source, as before.
    """
    from apm_cli.install.audit_target_roots import deployment_frame

    scratch = scratch_root.resolve()
    captured = _CAPTURES.get(str(scratch), {})
    external = [target for target in targets if target.managed_deploy_root is not None]
    frame = deployment_frame(scratch, deployment_root, external)
    locked: dict[str, list[str]] | None = None
    marked: list[DriftFinding] = []
    for finding in findings:
        claim = _claim(finding.path, frame) if finding.kind == "modified" else None
        inputs = captured.get(str(claim[0])) if claim is not None else None
        spelled = claim is not None and claim[2].suffix in LINK_SPELLING_SUFFIXES
        if (inputs is not None or spelled) and locked is None:
            # Once per audit, only when a capture or a user-scope Markdown file applies.
            locked = _locked_hashes(lock, deployment_root, external)
        if (inputs is not None and _proves_stale(inputs, locked.get(claim[1], []), claim[2])) or (
            spelled
            and _replay_proves_link_spelling(
                claim,
                locked.get(claim[1], []),
                parenthesised_only=not user_scope,
                pinned_modules=pinned_modules,
            )
        ):
            finding = replace(finding, kind=STALE_KIND, inline_diff="")
        marked.append(finding)
    return marked


def _replay_proves_link_spelling(
    claim: tuple[Path, str, Path],
    expected: list[str],
    *,
    parenthesised_only: bool = False,
    pinned_modules: Path | None = None,
) -> bool:
    """A user-scope Markdown file the replay rendered with today's links (#7410)."""
    replayed, _key, live = claim
    try:
        if live.is_symlink() or not live.is_file():
            return False
        rendered = replayed.read_text(encoding="utf-8")  # sealed-source-exempt: replay output
        deployed = live.read_bytes()  # sealed-source-exempt: the deployed file, not a source
        return trusts_earlier_spelling(
            rendered,
            deployed,
            live,
            expected,
            parenthesised_only=parenthesised_only,
            pinned_modules=pinned_modules,
        )
    except (OSError, UnicodeDecodeError):
        return False


def _refresh(user_scope: bool = False) -> Any:
    """The refresh remedy, in the ``-g`` form for a user-scope audit (#6449)."""
    from apm_cli.core.remediation import STALE_RENDER_REFRESH

    return (
        STALE_RENDER_REFRESH.with_command("apm install -g") if user_scope else STALE_RENDER_REFRESH
    )


def split_stale(findings: Iterable[DriftFinding]) -> tuple[list[DriftFinding], list[str]]:
    """Drift findings without stale ones, and the path of each stale file."""
    drift: list[DriftFinding] = []
    stale: list[str] = []
    for finding in findings:
        if finding.kind == STALE_KIND:
            stale.append(finding.path)
        else:
            drift.append(finding)
    return drift, stale


def stale_line(path: str, user_scope: bool = False) -> str:
    """The one report line for a stale file."""
    return f"{path}: rendered by an older apm; {_refresh(user_scope).clause()}"


def add_checks(ci_result: Any, drift_check: Any, findings: list, user_scope: bool = False) -> list:
    """``apm audit --ci``: append the drift check, then a warned stale-render check.

    Returns the drift findings without stale files, which never fail the run.
    """
    drift, stale = split_stale(findings)
    ci_result.checks.append(drift_check)
    if (stale_render := stale_check(stale, user_scope)) is not None:
        ci_result.checks.append(stale_render)  # warned, never failing (#6382)
    return drift


def warn_stale_files(findings: list, user_scope: bool = False) -> list:
    """Bare ``apm audit``: name each stale file on stderr; return the drift findings."""
    import click

    from apm_cli.utils.console import STATUS_SYMBOLS

    drift, stale = split_stale(findings)
    for path in stale:
        click.echo(f"{STATUS_SYMBOLS['warning']} {stale_line(path, user_scope)}", err=True)
    return drift


def split_warned(checks: Iterable[Any]) -> tuple[int, int]:
    """``(stale files, warn-mode violations)`` of a passing run; advisory checks count neither."""
    checks = list(checks)
    stale = sum(len(c.details) for c in checks if c.warned and c.name == STALE_CHECK)
    warned = sum(1 for c in checks if c.warned and not c.advisory and c.name != STALE_CHECK)
    return stale, warned


def report_stale_files(stale: int, total: int, warn: Callable[[str], Any]) -> None:
    """The passing run's stale-file line, through the caller's warning writer."""
    if stale:
        warn(f"{total} check(s) passed; {stale} stale file(s) from an older apm.")


def stale_check(paths: list[str], user_scope: bool = False) -> Any:
    """The warned ``stale-render`` check for *paths*, or ``None`` when there are none."""
    if not paths:
        return None
    from apm_cli.policy.models import CheckResult

    return CheckResult(
        name=STALE_CHECK,
        passed=True,
        warned=True,
        message=f"{len(paths)} file(s) rendered by an older apm",
        details=[stale_line(path, user_scope) for path in paths],
        remediations=(_refresh(user_scope),),
        # A stale render is valid output: never a SARIF result, even opted in (#6532).
        sarif_reportable=False,
    )
