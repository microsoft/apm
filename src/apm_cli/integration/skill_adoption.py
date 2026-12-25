"""Cold-restore adoption of unchanged deployed skill trees (#3391, #3625, #3883).

Without a local deployment receipt trusted for the current lock claim (none
in a new worktree, or one written under another checkout's lock), an existing
skill directory is adopted only when its whole file tree equals what this
install would write: every admitted source member after final link
rendering, with no extra or missing files. When the commit being installed
differs from the locked one (``apm update``, or ``apm install`` after an
``apm.yml`` ref change), the tree may instead equal what the currently locked
version renders, materialized from its locked commit, so unchanged committed
output can be replaced by the new version. The verified on-disk hash then
stands in for the missing baseline, so the guarded write path rewrites the
files and records receipts. Lockfile hashes never grant a baseline. Any
difference returns no adoption, so the caller keeps its fail-closed refusal.
"""

from __future__ import annotations

import filecmp
import os
import tempfile
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from apm_cli.core.invocation_memo import memoized_per_invocation
from apm_cli.deps.carried_license import is_license_file_name
from apm_cli.install.deployed_paths import deployed_path_entry
from apm_cli.utils.atomic_io import normalize_crlf_to_lf
from apm_cli.utils.content_hash import compute_file_hash

if TYPE_CHECKING:
    from apm_cli.install.deployable_source_plan import DeployableSourcePlan

ResolveLinks = Callable[..., tuple[str, int]]
WalkSource = Callable[[Path], Iterator[tuple[str, list[str], list[str]]]]


def is_skill_dir_identical_to_source(dir_a: Path, dir_b: Path) -> bool:
    """Check if two directory trees have identical raw file contents."""
    return dircmp_equal(filecmp.dircmp(str(dir_a), str(dir_b)))


def dircmp_equal(dcmp) -> bool:
    """Recursively check if dircmp shows identical contents."""
    if dcmp.left_only or dcmp.right_only or dcmp.funny_files:
        return False
    _, mismatches, errors = filecmp.cmpfiles(
        dcmp.left, dcmp.right, dcmp.common_files, shallow=False
    )
    if mismatches or errors:
        return False
    return all(dircmp_equal(sub_dcmp) for sub_dcmp in dcmp.subdirs.values())


def tree_differs_from_rows(top: Path, folder: str, rows: frozenset[str]) -> bool:
    """Whether ``dircmp_equal`` would find the skill tree *top* (lock row *folder*)
    unequal to the tree the lock *rows* describe: a name no row records, or a
    folder no row lies under. Names only, with dircmp's default ignores; without
    the source tree, bytes are the drift check's (``apm audit --ci``, #7381)."""
    parents = frozenset(str(a) for row in rows for a in PurePosixPath(row).parents)
    for dirpath, dirs, files in os.walk(top):
        sub = Path(dirpath).relative_to(top).as_posix()
        rel = folder if sub == "." else f"{folder}/{sub}"
        if rel != folder and rel in rows:
            dirs.clear()
            continue
        if rel != folder and rel not in parents:
            return True
        links = [d for d in dirs if os.path.islink(os.path.join(dirpath, d))]
        dirs[:] = [d for d in dirs if d not in filecmp.DEFAULT_IGNORES and d not in links]
        names = [*(f for f in files if f not in filecmp.DEFAULT_IGNORES), *links]
        if any(f"{rel}/{name}" not in rows for name in names):
            return True
    return False


def render_skill_markdown(
    resolve_links: ResolveLinks, source_file: Path, target_file: Path, source_root: Path
) -> tuple[str, int]:
    """Return the rendered markdown text and the number of links it rewrites.

    The deployer writes the rendered text only when the count is nonzero;
    otherwise the member stays a byte copy of its source. Licence files
    (``LICENSE.md`` and friends, #3556) are never read or rewritten, so they
    deploy as uninterpreted byte copies whatever their encoding.
    """
    if is_license_file_name(source_file.name):
        return "", 0
    from apm_cli.core.scope import link_paths_cache

    cache = link_paths_cache()
    key = f"render:{source_file}\0{target_file}"
    if cache is not None and key in cache:
        return cache.pop(key)  # the frozen keep check rendered it moments ago (#7410)
    from apm_cli.utils.sealed_probe import read_package_text

    content = read_package_text(source_file)  # a sealed member's verified bytes (#5838)
    return resolve_links(content, source_file, target_file, preserved_source_root=source_root)


def keeps_earlier_link_spelling(integrator, source: Path, destination: Path, member: str) -> bool:
    """Whether a frozen install keeps *member* as an earlier link spelling
    wrote it (#7410): renders it only then, and the proof writes nothing."""
    from apm_cli.core.scope import link_paths_cache
    from apm_cli.install.retired_renders import frozen_scope_active, keeps_link_spelling

    if not frozen_scope_active() or getattr(integrator, "link_resolver", None) is None:
        return False
    target, origin = destination / member, source / member
    try:  # an admitted member; the proof itself checks the deployed file
        rendered, count = render_skill_markdown(integrator.resolve_links, origin, target, source)
    except (OSError, UnicodeDecodeError):
        return False
    if bool(count) and keeps_link_spelling(target, rendered):
        return True
    cache = link_paths_cache()
    if cache is not None:  # the copy renders this member next: hand it over, once
        cache[f"render:{origin}\0{target}"] = (rendered, count)
    return False


def _expected_bytes(
    resolve_links: ResolveLinks, source_file: Path, target_file: Path, source_root: Path
) -> bytes:
    if target_file.suffix == ".md":
        rendered, count = render_skill_markdown(
            resolve_links, source_file, target_file, source_root
        )
        if count:
            return normalize_crlf_to_lf(rendered).encode("utf-8")
    from apm_cli.utils.sealed_probe import read_package_bytes

    return read_package_bytes(source_file)


def _rendered_members(
    source: Path,
    destination: Path,
    *,
    walk_source: WalkSource,
    ignore: Callable[[str, list[str]], list[str]],
) -> dict[Path, Path]:
    """Map each destination member this install writes to its admitted source member."""
    expected: dict[Path, Path] = {}
    for directory, directories, filenames in walk_source(source):
        ignored = set(ignore(directory, [*directories, *filenames]))
        directories[:] = [name for name in directories if name not in ignored]
        for name in filenames:
            if name not in ignored:
                member = Path(directory) / name
                expected[destination / member.relative_to(source)] = member
    return expected


def keep_shipped_members(
    integrator: Any,
    source: Path,
    destination: Path,
    ignore: Callable[[str, list[str]], list[str]],
    rows: Collection[str],
) -> None:
    """Keep each shipped file of a folder kept as the user's that stays this package's (#7697).

    A member the lock records is kept, unless a personal harness writes the folder and the
    row is the team lockfile's: the team's rules decide it (the lock wins). A member
    without a row is recorded again when this installation's trusted receipt vouches
    for the bytes it holds (the trust of :func:`skill_tree_baselines`), so the lock
    claims it again. A file with neither, such as one of the user's own, is never kept
    or recorded.
    """
    from apm_cli.core.deployment_personal import team_row_under_personal_write
    from apm_cli.install.skill_winners import keeps_skipped_member

    session = integrator._materialization_session
    targets = integrator._skill_targets or ()
    owned_baseline = own_receipt_baseline(session, integrator._skill_current_owner)
    shipped = _rendered_members(
        source, destination, walk_source=integrator.walk_source_tree, ignore=ignore
    )
    for member in shipped:
        if not member.is_file() or not keeps_skipped_member(integrator, member):
            continue
        entry = integrator._skill_path_entry(member, session.root)
        if entry in rows:
            if not team_row_under_personal_write(session, entry):
                integrator._skill_member_skipped(member)
            continue
        digest = owned_baseline(member, targets)
        if digest and compute_file_hash(member) == digest:
            integrator._skill_session_hashes[entry] = digest
            integrator._skill_files.append(member)


def own_receipt_baseline(
    session: Any, owner: str | None
) -> Callable[[Path, Sequence[Any]], str | None]:
    """The session's baseline, trusted only for a receipt *owner* holds (#7982 review).

    A rowless member is recovered into the package being installed only on that
    package's own receipt: another package's receipt for the same path (two packages
    shipping one skill name) never moves the file into this package's lock row. The
    owner's receipts are read once, on the first trusted baseline.
    """
    from apm_cli.utils.realpath import resolve_path

    mine: dict[str, str] | None = None

    def baseline(path: Path, targets: Sequence[Any]) -> str | None:
        nonlocal mine
        digest = session.baseline(path, targets)
        if digest is None or owner is None:
            return None
        if mine is None:
            mine = session.receipt_hashes(owner)
        return digest if resolve_path(path).as_posix() in mine else None

    return baseline


def kept_copy_is_stale(
    source: Path,
    destination: Path,
    *,
    walk_source: WalkSource,
    ignore: Callable[[str, list[str]], list[str]],
    resolve_links: ResolveLinks,
    recorded: Iterable[Path],
) -> bool:
    """Return whether a kept managed copy differs from what this install renders there (#4692).

    The current source is rendered for *destination* itself, so links stay
    destination-relative. Stale when an admitted member is missing or renders
    other bytes, or when a *recorded* member is no longer rendered.
    """
    if destination.is_symlink() or not destination.is_dir():
        return False
    expected = _rendered_members(source, destination, walk_source=walk_source, ignore=ignore)
    try:
        for target, member in expected.items():
            if target.is_symlink() or not target.is_file():
                return True
            if target.read_bytes() != _expected_bytes(resolve_links, member, target, source):
                return True
    except (OSError, UnicodeError):
        return True
    return any(path not in expected for path in recorded)


def adoptable_skill_members(
    source: Path,
    destination: Path,
    *,
    walk_source: WalkSource,
    ignore: Callable[[str, list[str]], list[str]],
    resolve_links: ResolveLinks,
    trusted: Callable[[Path], str | None] | None = None,
    earlier_spellings: bool = False,
    locked: Callable[[Path], str | None] | None = None,
) -> frozenset[Path]:
    """Return destination members when the tree equals this install's output, else empty.

    A member matches when its bytes equal the render or its own *trusted*
    receipt (bytes this installation wrote there), or, with *earlier_spellings*
    at user scope, the render with links an earlier APM spelled through a HOME or
    APM_HOME alias (``retired_renders.trusts_earlier_spelling``, #7410). Call before
    copying so earlier writes in the same pass cannot complete a tree that
    was not identical on disk.
    """
    if destination.is_symlink() or not destination.is_dir():
        return frozenset()
    expected = _rendered_members(source, destination, walk_source=walk_source, ignore=ignore)
    actual: set[Path] = set()
    for directory, directories, filenames in os.walk(destination):
        if any((Path(directory) / name).is_symlink() for name in (*directories, *filenames)):
            return frozenset()
        actual.update(Path(directory) / name for name in filenames)
    if not expected or actual != set(expected):
        return frozenset()
    try:
        for target, member in expected.items():
            if member.is_symlink() or not member.is_file() or not target.is_file():
                return frozenset()
            receipted = trusted(target) if trusted is not None else None
            if receipted is not None and compute_file_hash(target) == receipted:
                continue
            deployed = target.read_bytes()
            rendered = _expected_bytes(resolve_links, member, target, source)
            if deployed != rendered and not (
                earlier_spellings and _earlier_spelling(rendered, deployed, target, locked)
            ):
                return frozenset()
    except (OSError, UnicodeError):
        return frozenset()
    return frozenset(expected)


def _earlier_spelling(
    rendered: bytes,
    deployed: bytes,
    target: Path,
    locked: Callable[[Path], str | None] | None,
) -> bool:
    """*deployed* is *rendered* with an earlier link spelling (#7410); *locked* gives the
    lock's hash for *target*, which a parenthesised earlier render must hold (#7928)."""
    from apm_cli.install.retired_renders import trusts_earlier_spelling

    if target.suffix != ".md":
        return False
    recorded = locked(target) if locked is not None else None
    return trusts_earlier_spelling(
        rendered.decode("utf-8"), deployed, target, locked=[recorded] if recorded else []
    )


def tree_equals_install_output(
    integrator: Any, source: Path, destination: Path, ignore: Callable[[str, list[str]], list[str]]
) -> bool:
    """Return whether *destination* already holds exactly what this install writes."""
    return bool(
        adoptable_skill_members(
            source,
            destination,
            walk_source=integrator.walk_source_tree,
            ignore=ignore,
            resolve_links=integrator.resolve_links,
        )
    )


def trusted_output(
    integrator: Any,
    source: Path,
    destination: Path,
    ignore: Callable[[str, list[str]], list[str]],
    rows: Collection[str] | None,
    targets: Sequence[Any] | None = None,
    **scope: Any,
) -> bool:
    """Whether *destination* holds this install's output and its copy would accept it (#7697).

    Besides equal bytes, every member a lock *row* claims needs the baseline the copy
    path trusts: this installation's receipt naming its current bytes, or the whole-tree
    adoption of :func:`skill_tree_baselines`. Without one (a fresh clone with rows
    missing) the folder is kept rather than refused; an unclaimed equal tree is adopted
    (#3994).
    """
    if not tree_equals_install_output(integrator, source, destination, ignore):
        return False
    session = integrator._materialization_session
    if session is None or rows is None:
        return True
    root, wanted = session.root, targets or integrator._skill_targets or ()

    def encode(path: Path) -> str:
        # Preflight runs before the integrator holds its targets; use the caller's.
        if wanted:
            return deployed_path_entry(path, root, wanted)
        return integrator._skill_path_entry(path, root)

    folder = encode(destination)

    def claimed(path: Path) -> bool:
        member = encode(path)
        return member in rows or (path == destination / "SKILL.md" and folder in rows)

    adopted = skill_tree_baselines(
        integrator,
        source,
        destination,
        ignore=ignore,
        owned=claimed,
        force=False,
        targets=targets,
        **scope,
    )
    shipped = _rendered_members(
        source, destination, walk_source=integrator.walk_source_tree, ignore=ignore
    )
    return all(
        not claimed(path)
        or path in adopted
        or session.baseline(path, wanted) == compute_file_hash(path)
        for path in shipped
    )


def adoption_baselines(
    source: Path,
    destination: Path,
    *,
    walk_source: WalkSource,
    ignore: Callable[[str, list[str]], list[str]],
    resolve_links: ResolveLinks,
    owned: Callable[[Path], bool],
    trusted: Callable[[Path], str | None] | None = None,
    earlier_spellings: bool = False,
    locked: Callable[[Path], str | None] | None = None,
) -> dict[Path, str]:
    """Map adoptable members to verified on-disk hashes when every member is claimed.

    Identical files without an ownership claim never gain local authority. At user
    scope (*earlier_spellings*) a member an earlier APM wrote with another spelling of
    HOME or APM_HOME in its links is adopted too, so install rewrites it (#7410).
    """
    members = adoptable_skill_members(
        source,
        destination,
        walk_source=walk_source,
        ignore=ignore,
        resolve_links=resolve_links,
        trusted=trusted,
        earlier_spellings=earlier_spellings,
        locked=locked,
    )
    if not all(owned(path) for path in members):
        return {}
    return {path: compute_file_hash(path) for path in members}


def all_files_receipted(
    destination: Path, held: Callable[[Path], bool], files: list[Path] | None = None
) -> bool:
    """Return whether every file under *destination* still holds its receipted bytes.

    *files*, when given, collects the files the one walk visits.
    """
    if destination.is_symlink() or not destination.is_dir():
        return True
    for directory, _directories, filenames in os.walk(destination):
        for name in filenames:
            path = Path(directory) / name
            if path.is_symlink() or not held(path):
                return False
            if files is not None:
                files.append(path)
    return True


def installing_commit(package_info: Any) -> str | None:
    """Return the commit this install materializes for *package_info*, when known."""
    return getattr(getattr(package_info, "resolved_reference", None), "resolved_commit", None)


class LockedSkillSources:
    """Materialize each changed package's currently locked source at most once (#3625).

    *fetch* downloads the locked commit of one owner into a private scratch
    directory and returns its package info, or ``None`` when the lockfile has
    no immutable remote pin for it. *locked_commit* names that commit, so an
    install of the same commit skips the redundant download. Any failure
    yields no plan, so callers keep their refusal.
    """

    def __init__(
        self,
        fetch: Callable[[str, Path], Any],
        locked_commit: Callable[[str], str | None] | None = None,
    ) -> None:
        self._fetch = fetch
        self._locked_commit = locked_commit
        self._scratch: Path | None = None
        self._plans: dict[str, tuple[DeployableSourcePlan, Any] | None] = {}

    def plan(
        self,
        owner: str,
        current: DeployableSourcePlan,
        targets: Sequence[Any],
        installing: str | None = None,
    ) -> DeployableSourcePlan | None:
        """Return the locked source authorized like *current*, or ``None``.

        ``None`` too when *installing* is the locked commit: its render is
        the current source's, which the caller already compared.
        """
        if owner not in self._plans:
            unchanged = (
                installing is not None
                and self._locked_commit is not None
                and self._locked_commit(owner) == installing
            )
            self._plans[owner] = None if unchanged else self._materialize(owner, current, targets)
        materialized = self._plans[owner]
        return materialized[0] if materialized is not None else None

    def package(self, owner: str) -> Any | None:
        """Return the materialized locked package info, once planned."""
        materialized = self._plans.get(owner)
        return materialized[1] if materialized is not None else None

    def _materialize(
        self, owner: str, current: DeployableSourcePlan, targets: Sequence[Any]
    ) -> tuple[DeployableSourcePlan, Any] | None:
        from apm_cli.config import get_apm_temp_dir
        from apm_cli.install.deployable_source_plan import DeployableSourcePlan

        try:
            if self._scratch is None:
                self._scratch = Path(
                    tempfile.mkdtemp(prefix="apm-locked-source-", dir=get_apm_temp_dir())
                )
            package = self._fetch(owner, self._scratch / str(len(self._plans)))
            if package is None:
                return None
            names = current.selected_skill_names
            plan = DeployableSourcePlan.create(
                package,
                list(targets),
                skill_subset=tuple(sorted(names)) if names is not None else None,
                hooks_approved=False,
                canvas_approved=False,
                skip_bin=False,
                package_name=owner,
            )
            return plan, package
        except (OSError, RuntimeError, ValueError):
            return None

    def close(self) -> None:
        """Remove the private scratch directory."""
        from apm_cli.utils.file_ops import robust_rmtree  # write-seam-exempt: scratch

        if self._scratch is not None:
            robust_rmtree(self._scratch, ignore_errors=True)  # write-seam-exempt: scratch
            self._scratch = None


def locked_skill_sources(ctx: Any) -> LockedSkillSources | None:
    """Fetch currently locked sources on demand whenever an install has a lockfile (#3883)."""
    if ctx.existing_lockfile is None or ctx.downloader is None:
        return None
    from apm_cli.drift import build_download_ref

    lockfile = ctx.existing_lockfile
    downloader = ctx.downloader

    def fetch(owner: str, destination: Path) -> Any:
        locked = lockfile.get_dependency(owner)
        if locked is None or locked.source == "local":
            return None
        if locked.source == "registry":
            return _fetch_locked_registry(ctx, locked, destination)
        reference = build_download_ref(
            locked.to_dependency_ref(),
            lockfile,
            update_refs=False,
            ref_changed=False,
            require_locked=True,
        )
        if reference.reference != locked.resolved_commit:
            return None
        return downloader.download_package(reference, destination)

    def locked_commit(owner: str) -> str | None:
        locked = lockfile.get_dependency(owner)
        return locked.resolved_commit if locked is not None else None

    return LockedSkillSources(fetch, locked_commit)


def _fetch_locked_registry(ctx: Any, locked: Any, destination: Path) -> Any:
    """The locked registry version, verified against the lock's ``resolved_hash`` (#7034).

    A registry row has no commit; its immutable pin is the exact version plus the
    archive digest. The archive is fetched from the locked URL and must hash to the
    locked digest before it is extracted (``download_from_lockfile``), so a moved
    version or a substituted archive yields no adoption plan. The install's own
    resolution of this dependency is put back: this fetch only renders a baseline.
    Cost: one archive download and hash per receipt-less registry dependency whose
    committed skill files differ from the version being installed.
    """
    from apm_cli.deps.registry.auth import dependency_ref_with_registry_name_from_lockfile
    from apm_cli.drift import has_complete_registry_pin
    from apm_cli.install.registry_wiring import get_registry_resolver, replay_locked_package

    resolver = get_registry_resolver(ctx)
    if resolver is None or not has_complete_registry_pin(locked):
        return None
    registries = getattr(getattr(ctx, "apm_package", None), "registries", None) or {}
    reference = dependency_ref_with_registry_name_from_lockfile(
        locked.to_dependency_ref(), registries, locked_dep=locked
    )
    key = reference.get_unique_key()
    held = resolver.last_resolutions.get(key)
    try:
        return replay_locked_package(
            resolver, reference, destination, locked, ctx.existing_lockfile
        )
    except Exception:
        return None
    finally:
        if held is None:
            resolver.last_resolutions.pop(key, None)
        else:
            resolver.last_resolutions[key] = held


def reclaimed_members(
    integrator: Any,
    source: Path,
    destination: Path,
    *,
    ignore: Callable[[str, list[str]], list[str]],
    owner: str | None,
) -> dict[Path, str]:
    """Members a restored older lock no longer claims, still as *owner* wrote them (#5399).

    Only this installation's own receipt for the deploying owner counts
    (:mod:`apm_cli.core.deployment_reclaim`), and only when the bytes also equal
    what this install renders there. A hand-made file has no such receipt, so it
    keeps the unmanaged handling; nothing is reclaimed when no receipt qualifies.
    Only the project's own writer (``.``) reclaims: remote packages are out of scope.
    Each member qualifies on its own, so an unrelated sibling never blocks it.
    """
    from apm_cli.core.deployment_reclaim import has_unclaimed_receipts, own_unclaimed_receipt

    session = integrator._materialization_session
    if owner != "." or not has_unclaimed_receipts(session, owner):
        return {}
    found: dict[Path, str] = {}
    expected = _rendered_members(
        source, destination, walk_source=integrator.walk_source_tree, ignore=ignore
    )
    try:
        for target, member in expected.items():
            if target.is_symlink() or not target.is_file():
                continue
            receipted = own_unclaimed_receipt(session, target, owner)
            if receipted is not None and target.read_bytes() == _expected_bytes(
                integrator.resolve_links, member, target, source
            ):
                found[target] = receipted
    except (OSError, UnicodeError):
        return {}
    return found


def self_owned(prev_owner: str | None, parent_name: str, writer: Any, target: Path) -> bool:
    """Whether the package writing a skill directory also wrote what is there (#5399).

    The lock's owner map names a dependency by its key and the project's own
    skills by ``PROJECT_SKILLS`` (``build_skill_ownership_maps``), the receipt
    owner ``.``; either spelling of the current writer is a self-overwrite,
    never "another package".
    """
    from apm_cli.integration.skill_support import PROJECT_SKILLS

    # A package that already wrote this directory in this run is its owner now.
    prev_owner = writer._native_skill_session_owners.get(target.resolve(), prev_owner)
    if prev_owner is None:
        return False
    if prev_owner == PROJECT_SKILLS:
        return getattr(writer, "_skill_current_owner", None) == "."
    return prev_owner == parent_name


def skill_tree_baselines(
    integrator: Any,
    source: Path,
    destination: Path,
    *,
    ignore: Callable[[str, list[str]], list[str]],
    owned: Callable[[Path], bool],
    force: bool,
    plan: DeployableSourcePlan | None = None,
    owner: str | None = None,
    targets: Sequence[Any] | None = None,
    commit: str | None = None,
) -> dict[Path, str]:
    """Return adoption baselines for members of a skill tree without a trusted receipt.

    The single decision shared by skill preflight and materialization: compare
    with the source being installed first, then, when *commit* (the one being
    installed) differs from the lock, with the currently locked source
    rendered under the same copy filter. *plan*, *owner*, *targets* and
    *commit* default to the integrator's current package. A tree whose files
    all still hold the bytes this installation receipted needs no adoption;
    the session's baseline decides it. A missing, or no longer held, receipt
    (another worktree or checkout) falls through to the renders, where a
    member matches its trusted receipt or the render, so bytes equal to what
    APM renders are never refused or kept.
    """
    session = integrator._materialization_session
    if session is None or force:
        return {}
    plan = plan or integrator._skill_source_plan
    if owner is None:
        owner, commit = integrator._skill_current_owner, integrator._skill_current_commit
    targets = targets if targets is not None else integrator._skill_targets or ()

    def trusted(path: Path) -> str | None:
        return session.baseline(path, targets)

    reclaimed = reclaimed_members(integrator, source, destination, ignore=ignore, owner=owner)
    receipted: list[Path] = []
    if all_files_receipted(destination, session.receipt_held, receipted):
        # A shipped member the deployments ledger still vouches for stays this
        # package's, even when its deployed_files row is gone (#7697).
        rowless = [path for path in receipted if not owned(path)]
        if rowless:
            shipped = _rendered_members(
                source, destination, walk_source=integrator.walk_source_tree, ignore=ignore
            )
            own = own_receipt_baseline(session, owner)
            vouched = {path: own(path, targets) for path in rowless if path in shipped}
            reclaimed = {path: digest for path, digest in vouched.items() if digest} | reclaimed
        return reclaimed
    return {
        **_render_baselines(
            integrator, source, destination, ignore, owned, owner, commit, plan, targets, trusted
        ),
        **reclaimed,
    }


def _render_baselines(
    integrator: Any,
    source: Path,
    destination: Path,
    ignore: Callable[[str, list[str]], list[str]],
    owned: Callable[[Path], bool],
    owner: str | None,
    commit: str | None,
    plan: DeployableSourcePlan | None,
    targets: Sequence[Any],
    trusted: Callable[[Path], str | None],
) -> dict[Path, str]:
    """Whole-tree adoption against the current render, then the locked source's."""
    session = integrator._materialization_session
    lock_hashes: list[Mapping[str, str]] = []

    def locked(path: Path) -> str | None:
        if not lock_hashes:  # read once, only when a member differs from the render
            lock_hashes.append(_scope_lock_hashes(integrator, session))
        return lock_hashes[0].get(integrator._skill_path_entry(path, session.root))

    compare = partial(
        adoption_baselines,
        walk_source=integrator.walk_source_tree,
        owned=owned,
        trusted=trusted,
        earlier_spellings=integrator.install_user_scope(),
        locked=locked,
    )
    adopted = compare(source, destination, ignore=ignore, resolve_links=integrator.resolve_links)
    legacy = integrator.legacy_resolve_links()
    if not adopted and legacy is not None:
        # Output of an APM release before #5733 linked deployed siblings through apm_modules.
        adopted = compare(source, destination, ignore=ignore, resolve_links=legacy)
    locked_sources: LockedSkillSources | None = session.locked_sources
    rebased = getattr(ignore, "rebased", None)
    if adopted or locked_sources is None or plan is None or owner is None or rebased is None:
        return adopted
    try:
        relative = source.resolve().relative_to(plan.source_root)
    except ValueError:
        return {}
    locked = locked_sources.plan(owner, plan, targets, commit)
    locked_source = locked.source_root / relative if locked is not None else None
    if locked_source is None or locked_source.is_symlink() or not locked_source.is_dir():
        return {}
    # Render as the earlier deployment did: locked links, current deployment
    # frame, with sibling links in the earlier (apm_modules) or current form.
    for deployed_links in (False, True):
        resolve_links = integrator.projected_resolve_links(
            locked_sources.package(owner), deployed_links=deployed_links, source_plan=locked
        )
        if deployed_links and resolve_links is None:
            break
        adopted = compare(
            locked_source,
            destination,
            ignore=rebased(locked),
            resolve_links=resolve_links or integrator.resolve_links,
        )
        if adopted:
            break
    return adopted


_NON_SKILL_MEMBERS = frozenset({"bin", ".claude-plugin"})


def _inactive_skill_roots(
    integrator: Any, project_root: Path, holds: Callable[[Path], bool] = lambda _root: True
) -> Iterator[tuple[Any, Path, bool]]:
    """Yield (profile, skills root, legacy layout) for skill targets outside this install.

    Only roots *holds* admits are resolved and yielded, so a caller that
    skips roots without its entry pays no resolution for them.
    """
    from apm_cli.install.helpers.reconciliation_scope import (
        _scoped_known_targets_for_reconciliation,
    )
    from apm_cli.integration.skill_layout import resolve_skill_layout
    from apm_cli.utils.realpath import resolve_path

    targets = list(integrator._skill_targets or ())
    # A harness a native plugin route serves is not outside this install (#5036).
    active_names = {target.name for target in targets} | set(
        getattr(integrator, "_skill_native_harnesses", frozenset())
    )
    active_roots: set[Path] | None = None
    profiles = _scoped_known_targets_for_reconciliation(
        user_scope=integrator.install_user_scope(), active_targets=targets, declared_targets=None
    )
    for name, profile in profiles.items():
        if name in active_names or not profile.supports("skills"):
            continue
        for candidate, legacy in (
            (profile, False),
            (resolve_skill_layout([profile], legacy_skill_paths=True)[0], True),
        ):
            if legacy and candidate is profile:
                continue
            root = candidate.skills_deploy_path(project_root)
            if not holds(root):
                continue
            if active_roots is None:
                active_roots = {
                    resolve_path(target.skills_deploy_path(project_root))
                    for target in targets
                    if target.supports("skills")
                }
            if resolve_path(root) not in active_roots:
                yield candidate, root, legacy


@memoized_per_invocation("skill-adoption-manifest-targets", keep=lambda _names: True)
def _manifest_target_names(manifest_root: Path) -> frozenset[str] | None:
    """The harnesses ``targets:`` names in *manifest_root*'s apm.yml; None when it
    declares none (auto-detect), so every inactive root is a narrowed run's. A declared
    ``targets: []`` (the empty team) is an empty set: every root is a dropped one.

    Read once per command and manifest root, and only once a skill has a copy in an
    inactive root: a converged install never parses apm.yml here."""
    from apm_cli.core.errors import TargetResolutionError
    from apm_cli.core.scope import manifest_file
    from apm_cli.core.target_catalog import normalize_target_name
    from apm_cli.models import manifest_targets as mt

    declaration = mt.read_manifest_target_declaration(manifest_file(manifest_root), lenient=True)
    try:
        names = declaration.restriction() if declaration is not None else None
    except TargetResolutionError:
        return None
    return None if names is None else frozenset(map(normalize_target_name, names))


def report_stale_kept_copies(
    integrator: Any,
    source: Path,
    destination: Path,
    project_root: Path,
    *,
    ignore: Callable[[str, list[str]], list[str]],
    diagnostics: Any,
) -> None:
    """Name each recorded copy of this skill, in a target outside this install, left stale.

    A ``--target``-narrowed install keeps another target's managed copy
    without writing it; when that copy no longer equals what the current
    source renders there, say so with the refreshing command (#4692).
    """
    from apm_cli.utils.paths import portable_relpath

    owner = integrator._skill_current_owner
    if owner is None or diagnostics is None:
        return
    from apm_cli.core import remediation
    from apm_cli.core.scope import InstallScope, get_apm_dir

    user_scope = integrator.install_user_scope()
    lockfile_root = get_apm_dir(InstallScope.USER) if user_scope else project_root
    _, recorded_owners = integrator._ownership_maps(lockfile_root)
    for profile, root, legacy in _inactive_skill_roots(
        integrator, project_root, lambda root: (root / destination.name).is_dir()
    ):
        declared = _manifest_target_names(lockfile_root)  # only past an inactive root
        if declared is not None and profile.name not in declared:
            # Dropped from targets:, not narrowed by --target: the cleanup names an
            # edited copy once, and re-adding the harness is never the remedy (J37).
            continue
        kept = root / destination.name
        if not kept.is_dir() or kept in integrator._stale_kept_reported:
            continue
        entry = portable_relpath(kept, project_root)
        if recorded_owners.get(entry) != owner:
            continue
        values = [
            value
            for value, value_owner in recorded_owners.items()
            if value_owner == owner
            and value.startswith(f"{entry}/")
            and value[len(entry) + 1 :].split("/", 1)[0] not in _NON_SKILL_MEMBERS
            and (project_root / value).is_file()
        ]
        recorded = [project_root / value for value in values]
        if not kept_copy_is_stale(
            source,
            kept,
            walk_source=integrator.walk_source_tree,
            ignore=ignore,
            resolve_links=integrator.resolve_links,
            recorded=recorded,
        ):
            continue
        integrator._stale_kept_reported.add(kept)
        shown = f"{'~/' if user_scope else ''}{entry}"
        names = ",".join(
            dict.fromkeys([*(t.name for t in integrator._skill_targets), profile.name])
        )
        # The recorded entry's root fixes the target and layout that redeploy this copy.
        command = (
            f"apm install{' -g' if user_scope else ''} --target {names}"
            f"{' --legacy-skill-paths' if legacy else ''}"
        )
        if _holds_edits(project_root, values, integrator._skill_recorded_hashes):
            # A refresh keeps an edited copy, so re-adding the harness never converges
            # (#6979): name it as every kept edit is named, restoring into this root.
            from apm_cli.integration.base_integrator import kept_edit_message

            diagnostics.warn(
                kept_edit_message(shown, user_scope=user_scope, proven_edit=True, command=command)
            )
            continue
        remedy = remediation.KEPT_SKILL_REFRESH.bind(targets=names).with_command(command)
        diagnostics.warn(
            remediation.kept_file_message(
                f"stale skill copy {shown}",
                f"target '{profile.name}' is not part of this install, so it was not refreshed",
                remedy,
            )
        )


def _scope_lock_hashes(integrator: Any, session: Any) -> Mapping[str, str]:
    """The lock's recorded hash of each file the session's scope deployed, read once per
    command through the integrator's snapshot; empty when the lock cannot be read."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.core.scope import get_apm_dir
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    root = get_apm_dir(session.scope)
    snapshots = integrator._hash_snapshots if integrator._hash_snapshots is not None else {}
    if root not in snapshots:
        try:
            lockfile = LockFile.read(get_lockfile_path(root))
        except (OSError, ValueError):
            return {}
        snapshots[root] = DeploymentLedgerCodec.deployed_file_hashes(lockfile) if lockfile else {}
    return snapshots[root]


def _holds_edits(project_root: Path, values: list[str], recorded: Mapping[str, str]) -> bool:
    """Whether a recorded member of a kept copy no longer has the bytes APM recorded."""
    from apm_cli.utils.content_hash import compute_file_hash

    for value in values:
        expected = recorded.get(value)
        if expected is None:
            continue
        try:
            if compute_file_hash(project_root / value) != expected:
                return True
        except OSError:
            return True
    return False
