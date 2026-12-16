"""The local image keep decision (#6704): keep only an image the copier would produce now.

``keeps_unchanged_local_image`` lets a converged install skip deleting and
recopying ``apm_modules/_local/<name>``. Keeping is safe only when the image is
exactly what the copier would write from the current source: the same files and
bytes under the framed (unambiguous) digest, no repository metadata the copier
drops, and the same copier-normalised permissions.
"""

from __future__ import annotations

import os
import stat
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.install.phases.local_content import (
    _copy_tree_dereferencing_validated,
    keeps_unchanged_local_image,
)
from apm_cli.utils.path_security import descriptor_walk_supported

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-idempotency.byte_stable")]

_KEY = "packages/noop-kit"

# Without dir_fd (Windows) the keep fails closed: every image is recopied. Cells that
# need a kept image are skipped there with this reason, never passed silently.
_KEEPS = pytest.mark.skipif(
    not descriptor_walk_supported(), reason="no dir_fd; keep fails closed to recopy"
)


@pytest.fixture
def outside_invocation() -> None:
    """A cell that runs with no invocation scope open (it opens its own, if any)."""


@pytest.fixture(autouse=True)
def _one_command(request: pytest.FixtureRequest):
    """The keep seals the image for one command, as an install runs inside one."""
    from apm_cli.core.invocation_memo import invocation_scope

    if "outside_invocation" in request.fixturenames:
        yield
        return
    with invocation_scope():
        yield


def _lock(*, framed: bool) -> SimpleNamespace:
    row = SimpleNamespace(content_hash="sha256:recorded", content_hash_framed=framed)
    return SimpleNamespace(
        framed_content_hashes=framed, get_dependency=lambda key: row if key == _KEY else None
    )


def _ctx(*, framed: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        existing_lockfile=_lock(framed=framed), update_refs=False, kept_local_images={}
    )


def _dep() -> SimpleNamespace:
    return SimpleNamespace(get_unique_key=lambda: _KEY, get_display_name=lambda: "noop-kit")


def _source(root: Path, files: dict[str, str]) -> Path:
    source = root / "source"
    for rel, text in files.items():
        path = source / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return source


def _image(root: Path, source: Path) -> Path:
    image = root / "apm_modules" / "_local" / "noop-kit"
    _copy_tree_dereferencing_validated(source, image, source)
    return image


def _age(monkeypatch: pytest.MonkeyPatch) -> None:
    """The keep and its reads happen well after the image was written (not racy):
    both mtime and ctime are old against the clock the seal reads."""
    real_time_ns = time.time_ns
    monkeypatch.setattr(time, "time_ns", lambda: real_time_ns() + 10_000_000_000)


_FILES = {"apm.yml": "name: noop-kit\nversion: 1.0.0\n", "skills/a/SKILL.md": "use a\n"}


@_KEEPS
def test_an_image_the_copier_would_write_now_is_kept(tmp_path: Path) -> None:
    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    ctx = _ctx()

    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is True
    assert _KEY in ctx.kept_local_images


def test_an_image_holding_repository_metadata_is_recopied(tmp_path: Path) -> None:
    """The copier never copies .git; an image holding one (remote URLs, credentials)
    hashes equal to the source because hashes skip .git, but must be recopied."""
    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    (image / ".git").mkdir()
    (image / ".git" / "config").write_text(
        '[remote "origin"]\n\turl = https://user:secret@example.invalid/r.git\n', encoding="utf-8"
    )
    ctx = _ctx()

    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is False
    assert ctx.kept_local_images == {}


def test_a_legacy_lock_still_compares_the_unambiguous_digest(tmp_path: Path) -> None:
    """The legacy stream concatenates path and bytes: ``a``="bc" and ``ab``="c" collide.
    Under a v1-3 lock an image holding a file the source no longer has is recopied."""
    source = _source(tmp_path, {"apm.yml": _FILES["apm.yml"], "a": "bc"})
    image = _image(tmp_path, _source(tmp_path / "old", {"apm.yml": _FILES["apm.yml"], "ab": "c"}))
    ctx = _ctx(framed=False)

    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is False
    assert ctx.kept_local_images == {}


@_KEEPS
def test_a_legacy_lock_digest_comes_from_the_bytes_the_keep_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A v1-3 lock records the legacy stream, which reads the image once more: a
    manifest edited between the keep's verified read and that pass would be recorded
    under the edited digest while the seal serves the verified bytes, so the image
    is recopied instead.

    The edit happens at the I/O boundary: the verified pass reads by descriptor
    (``os.open`` with ``dir_fd``), the legacy pass by path (``Path.read_bytes``), so
    the manifest's bytes change on disk just before that path read.
    """
    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    manifest = image / "apm.yml"
    real_read_bytes = Path.read_bytes
    edited: list[Path] = []

    def read_bytes(path: Path) -> bytes:
        if path == manifest and not edited:
            edited.append(path)
            path.write_text("name: noop-kit\nversion: 9.9.9\n", encoding="utf-8")
        return real_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    ctx = _ctx(framed=False)

    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is False
    assert edited == [manifest]  # the legacy pass ran and saw the edited bytes
    assert ctx.kept_local_images == {}


@_KEEPS
@pytest.mark.parametrize("removed", ["entrypoint", "folder"])
def test_a_kept_skill_removed_before_deploy_is_refused(tmp_path: Path, removed: str) -> None:
    """The deploy plan lists skills by walking the image: a sealed skill whose
    SKILL.md or whole folder is gone after the keep is a change after the seal, so it
    is refused, never silently left out under the kept digest."""
    import shutil

    from apm_cli.install.deployable_source_plan import DeployableSourcePlan
    from apm_cli.utils.sealed_files import SealedImageChangedError

    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    assert keeps_unchanged_local_image(_ctx(), _dep(), source, image) is True
    skill = image / "skills" / "a"
    if removed == "folder":
        shutil.rmtree(skill)
    else:
        (skill / "SKILL.md").unlink()

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        DeployableSourcePlan.create(
            SimpleNamespace(install_path=image),
            [SimpleNamespace(primitives={"skills": object()})],
            skill_subset=None,
            hooks_approved=False,
            canvas_approved=False,
            skip_bin=True,
        )


@_KEEPS
@pytest.mark.parametrize(
    ("member", "primitive", "removed"),
    [
        ("SKILL.md", "skills", "SKILL.md"),
        (".apm/prompts/p.prompt.md", "prompts", ".apm/prompts/p.prompt.md"),
        (".apm/prompts/p.prompt.md", "prompts", ".apm/prompts"),
    ],
    ids=["root-skill", "prompt-file", "prompt-folder"],
)
def test_any_kept_member_removed_before_deploy_is_refused(
    tmp_path: Path, member: str, primitive: str, removed: str
) -> None:
    """Every member the keep sealed must still be there when the deploy plan is
    built: a root SKILL.md, a prompt or its folder removed after the keep is a
    change after the seal, never silently left out under the kept digest."""
    import shutil

    from apm_cli.install.deployable_source_plan import DeployableSourcePlan
    from apm_cli.utils.sealed_files import SealedImageChangedError

    files = {"apm.yml": _FILES["apm.yml"], member: "---\nname: p\ndescription: d\n---\nBody.\n"}
    source = _source(tmp_path, files)
    image = _image(tmp_path, source)
    assert keeps_unchanged_local_image(_ctx(), _dep(), source, image) is True
    gone = image / removed
    if gone.is_dir():
        shutil.rmtree(gone)
    else:
        gone.unlink()

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        DeployableSourcePlan.create(
            SimpleNamespace(install_path=image),
            [SimpleNamespace(primitives={primitive: object()})],
            skill_subset=None,
            hooks_approved=False,
            canvas_approved=False,
            skip_bin=True,
        )


@_KEEPS
def test_a_kept_folder_swapped_for_a_link_before_deploy_is_refused(tmp_path: Path) -> None:
    """A sealed folder replaced by a link to a copy holding the same files is not the
    image the keep verified: the plan skips the linked folder, so its members must be
    refused, not proven present through the link."""
    import shutil

    from apm_cli.install.deployable_source_plan import DeployableSourcePlan
    from apm_cli.utils.sealed_files import SealedImageChangedError

    files = {"apm.yml": _FILES["apm.yml"], ".apm/prompts/p.prompt.md": "---\nd: p\n---\nB\n"}
    source = _source(tmp_path, files)
    image = _image(tmp_path, source)
    assert keeps_unchanged_local_image(_ctx(), _dep(), source, image) is True
    prompts = image / ".apm" / "prompts"
    elsewhere = tmp_path / "elsewhere"
    shutil.copytree(prompts, elsewhere)
    shutil.rmtree(prompts)
    prompts.symlink_to(elsewhere, target_is_directory=True)

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        DeployableSourcePlan.create(
            SimpleNamespace(install_path=image),
            [SimpleNamespace(primitives={"prompts": object()})],
            skill_subset=None,
            hooks_approved=False,
            canvas_approved=False,
            skip_bin=True,
        )


@_KEEPS
@pytest.mark.parametrize("swap", ["link", "folder"])
def test_a_kept_image_root_replaced_before_integrate_is_not_kept(tmp_path: Path, swap: str) -> None:
    """Integrate keeps only the very folder the keep proved: a root swapped for a link
    (to a copy missing a member) or for another folder at the same path is recopied,
    never kept under the old seal and digests."""
    import shutil

    from apm_cli.install.phases.local_content import kept_local_image

    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    ctx = _ctx()
    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is True
    assert kept_local_image(ctx, _KEY, image) is not None
    other = tmp_path / "other"
    shutil.copytree(image, other)
    (other / "skills" / "a" / "SKILL.md").unlink()
    shutil.rmtree(image)
    if swap == "link":
        image.symlink_to(other, target_is_directory=True)
    else:
        other.rename(image)

    assert kept_local_image(ctx, _KEY, image) is None


@_KEEPS
@pytest.mark.parametrize("inode", ["reused", "fresh"])
def test_a_kept_image_recreated_with_an_edited_member_never_serves_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, inode: str
) -> None:
    """The root identity check is bounded by the seal: a folder deleted and recreated
    at the same path can reuse the inode, so the keep may stand, yet every member read
    still goes through the seal and refuses the edited bytes (pin; lstat faked at the
    boundary to force the reused case)."""
    import shutil

    from apm_cli.install.phases.local_content import kept_local_image
    from apm_cli.utils.sealed_files import SealedImageChangedError, read_sealed

    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    ctx = _ctx()
    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is True
    recorded = os.lstat(image)
    # Built beside the image first, so the fresh folder has its own inode.
    rebuilt = tmp_path / "rebuilt"
    _copy_tree_dereferencing_validated(source, rebuilt, source)
    (rebuilt / "skills" / "a" / "SKILL.md").write_text("edited after the keep\n", "utf-8")
    shutil.rmtree(image)
    rebuilt.rename(image)
    member = image / "skills" / "a" / "SKILL.md"
    if inode == "reused":
        real_lstat = os.lstat

        def lstat(path, *args, **kwargs):
            status = real_lstat(path, *args, **kwargs)
            if os.fspath(path) == os.fspath(image):
                fields = list(status)
                fields[stat.ST_INO], fields[stat.ST_DEV] = recorded.st_ino, recorded.st_dev
                return os.stat_result(fields)
            return status

        monkeypatch.setattr(os, "lstat", lstat)

    kept = kept_local_image(ctx, _KEY, image)

    if inode == "fresh":
        assert kept is None  # a new folder: integrate recopies from source
    else:
        assert kept is not None  # the identity cannot tell; the seal must
        with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
            read_sealed(member)


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_a_mode_only_source_change_is_recopied(tmp_path: Path) -> None:
    """chmod +x on a source file changes what the copier writes, so the image is recopied."""
    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    script = source / "skills" / "a" / "SKILL.md"
    script.chmod(stat.S_IMODE(script.stat().st_mode) | stat.S_IXUSR)
    ctx = _ctx()

    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is False
    assert ctx.kept_local_images == {}


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="POSIX permission bits")
def test_an_image_with_an_unreadable_folder_is_recopied(tmp_path: Path) -> None:
    """A folder the walk cannot read may hide a link; nothing proves the image, so it
    is recopied."""
    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    hidden = image / "skills" / "a"
    hidden.chmod(0)
    ctx = _ctx()
    try:
        kept = keeps_unchanged_local_image(ctx, _dep(), source, image)
    finally:
        hidden.chmod(0o755)

    assert kept is False
    assert ctx.kept_local_images == {}


@pytest.mark.parametrize(
    "rel",
    ["__pycache__/helper.cpython-312.pyc", ".apm-pin"],
    ids=["pycache", "root-apm-pin"],
)
def test_an_image_differing_in_a_file_the_copier_writes_is_recopied(
    tmp_path: Path, rel: str
) -> None:
    """The copier writes __pycache__ and a root .apm-pin too; the payload digest skips
    them, so the proof must compare everything the copier writes."""
    source = _source(tmp_path, {**_FILES, rel: "source bytes\n"})
    image = _image(tmp_path, source)
    (image / rel).write_text("other bytes\n", encoding="utf-8")
    ctx = _ctx()

    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is False
    assert ctx.kept_local_images == {}


@_KEEPS
def test_an_image_equal_in_every_file_the_copier_writes_is_kept(tmp_path: Path) -> None:
    """Negative control: the same __pycache__ and .apm-pin bytes keep the image."""
    files = {**_FILES, "__pycache__/helper.cpython-312.pyc": "x\n", ".apm-pin": "pin\n"}
    source = _source(tmp_path, files)
    image = _image(tmp_path, source)
    ctx = _ctx()

    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is True


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_a_folder_mode_only_source_change_is_recopied(tmp_path: Path) -> None:
    """chmod 0700 on a source folder changes what the copier writes (copystat)."""
    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    folder = source / "skills" / "a"
    folder.chmod(0o700)
    (image / "skills" / "a").chmod(0o755)
    ctx = _ctx()

    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is False
    assert ctx.kept_local_images == {}


@_KEEPS
def test_an_image_root_with_wider_permissions_than_the_copier_gives_is_recopied(
    tmp_path: Path,
) -> None:
    """The copier creates the image root with this process's umask (mkdir); a root
    made group or world writable since then is not its output, so it is recopied."""
    from apm_cli.cache.deploy_store import process_umask

    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    created = 0o777 & ~process_umask()
    if created & 0o022 == 0o022:
        pytest.skip("this umask already lets the copier create a group/world writable root")
    assert stat.S_IMODE(image.stat().st_mode) == created
    image.chmod(created | 0o022)
    ctx = _ctx()

    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is False
    assert ctx.kept_local_images == {}


@pytest.mark.skipif(os.name == "nt", reason="POSIX links")
def test_a_file_swapped_for_a_link_during_the_walk_is_not_read_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TOCTOU: the walk stats an image file, then it becomes a link to same-byte content
    outside the image. Reading through the link would prove a linked image; the open
    refuses the link, so the image is recopied."""
    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    outside = tmp_path / "outside.md"
    outside.write_text(_FILES["skills/a/SKILL.md"], encoding="utf-8")
    swapped = image / "skills" / "a" / "SKILL.md"
    real_scandir = os.scandir
    holders = []

    class _Listing:
        """The source is listed first, then the image: swap once the image's
        folder holding SKILL.md (the second such listing) has been listed."""

        def __init__(self, directory):
            self._inner = real_scandir(directory)
            self._entries = list(self._inner)
            for entry in self._entries:
                entry.stat(follow_symlinks=False)  # the walk's stat, taken now
            if any(entry.name == "SKILL.md" for entry in self._entries):
                holders.append(directory)
                if len(holders) == 2:
                    swapped.unlink()
                    swapped.symlink_to(outside)

        def __enter__(self):
            return iter(self._entries)

        def __exit__(self, *exc):
            self._inner.close()

    monkeypatch.setattr(os, "scandir", _Listing)
    ctx = _ctx()

    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is False
    assert ctx.kept_local_images == {}


@_KEEPS
def test_an_image_edited_after_the_keep_is_refused_where_it_is_deployed(
    tmp_path: Path,
) -> None:
    """The kept digests describe the image as resolve saw it, so the lock digest must
    equal the deployed bytes' hash: a member edited before deploy reads it is refused
    by the deploy reader (nothing recorded), never deployed under the stale digest."""
    from apm_cli.utils.sealed_files import SealedImageChangedError, read_sealed

    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    ctx = _ctx()
    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is True
    unchanged = image / "apm.yml"
    edited = image / "skills" / "a" / "SKILL.md"
    edited.write_text("edited after resolve\n", encoding="utf-8")

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        read_sealed(edited)
    # Control: an unchanged member is served as verified.
    assert read_sealed(unchanged) == unchanged.read_bytes()


@_KEEPS
def test_an_unchanged_kept_member_is_served_without_hashing_it_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The keep hashed each image file once; deploy reads of an unchanged member take
    its seal stamp and make no new hash (0 hashlib.sha256 calls)."""
    import hashlib

    from apm_cli.utils.sealed_files import read_sealed

    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    _age(monkeypatch)
    ctx = _ctx()
    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is True
    made = []
    real_sha256 = hashlib.sha256

    def _counted(*args, **kwargs):
        made.append(args)
        return real_sha256(*args, **kwargs)

    monkeypatch.setattr(hashlib, "sha256", _counted)
    member = image / "skills" / "a" / "SKILL.md"

    assert read_sealed(member) == member.read_bytes()
    assert read_sealed(image / "apm.yml") == (image / "apm.yml").read_bytes()
    assert made == []


@_KEEPS
def test_a_same_size_edit_inside_one_mtime_tick_after_the_keep_is_refused(
    tmp_path: Path,
) -> None:
    """Racy stamp: a file written within 2 s of the seal is hashed before it is served,
    so an edit keeping size, inode and mtime (one coarse mtime tick) is still refused."""
    from apm_cli.utils.sealed_files import SealedImageChangedError, read_sealed

    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    ctx = _ctx()
    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is True
    member = image / "skills" / "a" / "SKILL.md"
    before = os.stat(member)
    original = member.read_bytes()
    with open(member, "r+b") as handle:  # same inode, same size
        handle.write(b"x" * len(original))
    os.utime(member, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert os.stat(member).st_mtime_ns == before.st_mtime_ns

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        read_sealed(member)


@_KEEPS
def test_an_in_place_rewrite_with_its_mtime_restored_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An old (trusted) member rewritten in place with the same size and its mtime put
    back with os.utime keeps inode, size and mtime; its ctime moves, so the stamp no
    longer matches and read_sealed refuses it."""
    from apm_cli.utils.sealed_files import SealedImageChangedError, read_sealed

    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    _age(monkeypatch)
    ctx = _ctx()
    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is True
    member = image / "skills" / "a" / "SKILL.md"
    before = os.stat(member)
    original = member.read_bytes()
    time.sleep(0.01)  # a ctime tick apart from the keep's
    with open(member, "r+b") as handle:  # same inode, same size
        handle.write(b"x" * len(original))
    os.utime(member, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = os.stat(member)
    assert (after.st_ino, after.st_size, after.st_mtime_ns) == (
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    )

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        read_sealed(member)


@pytest.mark.skipif(os.name == "nt", reason="POSIX links")
def test_a_folder_swapped_for_a_link_during_the_walk_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TOCTOU on a folder: listed as a folder, then swapped for a link to a same-content
    folder outside the image before the walk descends. Following it would prove files
    outside the image; the walk refuses, so the image is recopied."""
    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    target = image / "skills" / "a"
    outside = tmp_path / "outside-a"
    outside.mkdir()
    (outside / "SKILL.md").write_text(_FILES["skills/a/SKILL.md"], encoding="utf-8")
    real_scandir = os.scandir
    swapped = []
    parents_of_a = []

    class _Listing:
        """The source is listed first, then the image: swap when the image's
        ``skills`` folder (the second one holding ``a``) has been listed."""

        def __init__(self, directory):
            self._inner = real_scandir(directory)
            self._entries = list(self._inner)
            if any(entry.name == "a" for entry in self._entries):
                parents_of_a.append(directory)
            if not swapped and len(parents_of_a) == 2 and not target.is_symlink():
                held = tmp_path / "held-a"
                target.rename(held)
                target.symlink_to(outside, target_is_directory=True)
                swapped.append(held)

        def __enter__(self):
            return iter(self._entries)

        def __exit__(self, *exc):
            self._inner.close()

    monkeypatch.setattr(os, "scandir", _Listing)
    ctx = _ctx()

    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is False
    assert swapped, "the folder was never swapped"
    assert ctx.kept_local_images == {}


def test_without_dir_fd_the_keep_fails_closed_and_reads_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows has no dir_fd, so the walk cannot be pinned: the keep refuses before
    listing or opening anything, and the image is recopied (the behaviour before #6704)."""
    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    monkeypatch.setattr(os, "supports_dir_fd", frozenset())
    walked = []
    real_scandir = os.scandir

    def _counted(directory):
        walked.append(directory)
        return real_scandir(directory)

    monkeypatch.setattr(os, "scandir", _counted)
    ctx = _ctx()

    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is False
    assert walked == []
    assert ctx.kept_local_images == {}


@_KEEPS
def test_a_member_edited_while_it_is_read_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stamp matches before the read; an in-place same-size edit lands during it.
    The descriptor is checked again after reading, so the changed buffer is refused,
    never served under the trusted stamp."""
    from apm_cli.utils.sealed_files import SealedImageChangedError, read_sealed

    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    _age(monkeypatch)
    ctx = _ctx()
    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is True
    member = image / "skills" / "a" / "SKILL.md"
    original = member.read_bytes()
    before = os.stat(member)
    real_read = os.read
    edited = []

    def _read_during_an_edit(fd, size):
        if not edited:
            edited.append(True)
            time.sleep(0.01)
            with open(member, "r+b") as handle:  # same inode, same size
                handle.write(b"x" * len(original))
            os.utime(member, ns=(before.st_atime_ns, before.st_mtime_ns))
        return real_read(fd, size)

    monkeypatch.setattr(os, "read", _read_during_an_edit)

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        read_sealed(member)
    assert edited


@_KEEPS
def test_the_kept_manifest_is_served_from_its_verified_bytes(tmp_path: Path) -> None:
    """The keep seals the manifest's verified bytes: an edit to apm.yml after the keep
    is never parsed under the kept digest (yaml_io.sealed_bytes serves the seal)."""
    from apm_cli.utils.yaml_io import sealed_bytes

    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    ctx = _ctx()
    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is True
    manifest = image / "apm.yml"
    verified = manifest.read_bytes()
    manifest.write_text("name: changed\nversion: 9.9.9\n", encoding="utf-8")

    assert sealed_bytes(manifest) == verified


@_KEEPS
def test_a_racy_member_is_not_trusted_after_one_read_inside_its_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A member written within one timestamp tick of the seal is hashed at every read
    until the tick has passed: on a coarse-timestamp filesystem a same-size edit in
    that tick keeps the whole stamp (simulated at the os.fstat boundary)."""
    from apm_cli.utils.sealed_files import SealedImageChangedError, read_sealed

    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    ctx = _ctx()
    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is True
    member = image / "skills" / "a" / "SKILL.md"
    assert read_sealed(member) == member.read_bytes()  # racy: hashed, verified
    coarse = os.stat(member)
    original = member.read_bytes()
    with open(member, "r+b") as handle:  # same inode, same size, same tick
        handle.write(b"x" * len(original))
    real_fstat = os.fstat
    monkeypatch.setattr(os, "fstat", lambda fd: coarse if fd >= 0 else real_fstat(fd))

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        read_sealed(member)


@_KEEPS
def test_an_old_mtime_with_a_recent_ctime_is_still_racy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """copy2 keeps an old mtime while the copy's ctime is recent: a member is trusted
    only when both have aged out, so a same-size edit inside the ctime tick (coarse
    filesystem, simulated at the os.fstat boundary) is still refused."""
    from apm_cli.utils.sealed_files import SealedImageChangedError, read_sealed

    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)
    old = time.time_ns() - 10_000_000_000
    for path in image.rglob("*"):
        if path.is_file():
            os.utime(path, ns=(old, old))  # mtime old, ctime now
    ctx = _ctx()
    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is True
    member = image / "skills" / "a" / "SKILL.md"
    coarse = os.stat(member)
    original = member.read_bytes()
    with open(member, "r+b") as handle:  # same inode, same size, same ctime tick
        handle.write(b"x" * len(original))
    real_fstat = os.fstat
    monkeypatch.setattr(os, "fstat", lambda fd: coarse if fd >= 0 else real_fstat(fd))

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        read_sealed(member)


@_KEEPS
def test_a_member_is_judged_racy_at_its_own_hash_not_at_the_seal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A member written just before it was hashed stays racy even when the rest of the
    image takes longer than the racy window to hash before the seal: its stamp's age
    is judged at its own hash, so a same-size edit inside its tick (coarse
    filesystem, simulated at os.fstat) is refused, never served under the seal."""
    from apm_cli.utils.sealed_files import SealedImageChangedError, read_sealed

    source = _source(tmp_path, _FILES)
    image = _image(tmp_path, source)  # written now: every member is fresh
    real_time_ns = time.time_ns

    def clock() -> int:  # the seal (and every seal read) runs 10 s after the hashing
        caller = sys._getframe(1).f_globals.get("__name__", "")
        late = caller == "apm_cli.utils.sealed_files"
        return real_time_ns() + (10_000_000_000 if late else 0)

    monkeypatch.setattr(time, "time_ns", clock)
    ctx = _ctx()
    assert keeps_unchanged_local_image(ctx, _dep(), source, image) is True
    member = image / "skills" / "a" / "SKILL.md"
    coarse = os.stat(member)
    original = member.read_bytes()
    with open(member, "r+b") as handle:  # same inode, same size, same tick
        handle.write(b"x" * len(original))
    real_fstat = os.fstat
    monkeypatch.setattr(os, "fstat", lambda fd: coarse if fd >= 0 else real_fstat(fd))

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        read_sealed(member)


def _sealed_member(tmp_path: Path, ctime_is_change_time: bool) -> Path:
    """One image member sealed with an aged stat token under the stated ctime rule."""
    import hashlib

    from apm_cli.utils.sealed_files import seal_image
    from apm_cli.utils.stat_token import stamp_of

    image = tmp_path / "image"
    member = image / "skills" / "a" / "SKILL.md"
    member.parent.mkdir(parents=True)
    member.write_bytes(b"---\nname: a\n---\n")
    rel = "skills/a/SKILL.md"
    seal_image(
        image,
        {},
        {rel: hashlib.sha256(member.read_bytes()).hexdigest()},
        owner="probe",
        stamps={rel: stamp_of(os.stat(member))},
        verified_at={rel: time.time_ns() + 10_000_000_000},
        ctime_is_change_time=ctime_is_change_time,
    )
    return member


def test_where_ctime_is_the_creation_time_a_sealed_member_is_always_hashed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows rule (ctime_is_change_time=False): a same-size in-place edit with its
    mtime restored keeps the whole stat token, so the token is never trusted and the
    read hashes and refuses the changed bytes."""
    from apm_cli.utils.sealed_files import SealedImageChangedError, read_sealed

    member = _sealed_member(tmp_path, ctime_is_change_time=False)
    coarse = os.stat(member)
    original = member.read_bytes()
    with open(member, "r+b") as handle:  # same inode, same size; Windows ctime stays
        handle.write(b"x" * len(original))
    real_fstat = os.fstat
    monkeypatch.setattr(os, "fstat", lambda fd: coarse if fd >= 0 else real_fstat(fd))

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        read_sealed(member, ctime_is_change_time=False)


def test_where_ctime_is_a_change_time_an_aged_member_is_served_without_a_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POSIX control: where ctime is a change time the aged, unchanged token is trusted.
    It runs under this platform's rule: on Windows (ctime is the creation time, and a
    path stat and a descriptor stat can differ) no token is trusted, so it hashes once."""
    import hashlib

    from apm_cli.utils.sealed_files import read_sealed
    from apm_cli.utils.stat_token import platform_ctime_is_change_time

    rule = platform_ctime_is_change_time()
    member = _sealed_member(tmp_path, ctime_is_change_time=rule)
    hashes: list[int] = []
    real_sha256 = hashlib.sha256
    monkeypatch.setattr(hashlib, "sha256", lambda *a: hashes.append(1) or real_sha256(*a))

    assert read_sealed(member, ctime_is_change_time=rule) == member.read_bytes()
    assert hashes == ([] if rule else [1])


_AT = 1_700_000_000 * 1_000_000_000  # a whole even second


def _token(ctime_ns: int) -> tuple[int, int, int, int, int]:
    """A stat token whose mtime is old and whose ctime is *ctime_ns*."""
    return (1, 2, 3, ctime_ns - 10_000_000_000, ctime_ns)


def test_on_a_nanosecond_grain_a_stamp_ages_out_after_the_short_window() -> None:
    """A sub-millisecond ctime marks a fine-grained filesystem: the token is trusted
    once the short window has passed, so a back-to-back re-install hashes nothing."""
    from apm_cli.utils.stat_token import FINE_RACY_NS, RACY_NS, trusted

    stamp = _token(_AT + 123_457)
    assert trusted(stamp, stamp[4] + FINE_RACY_NS, ctime_is_change_time=True, host_clock=True)
    assert FINE_RACY_NS < RACY_NS


def test_on_a_two_second_grain_a_stamp_keeps_the_full_window() -> None:
    """A ctime on a whole second (FAT, HFS+, exFAT) keeps the 2 s window."""
    from apm_cli.utils.stat_token import FINE_RACY_NS, RACY_NS, trusted

    stamp = _token(_AT)
    assert not trusted(stamp, _AT + FINE_RACY_NS, ctime_is_change_time=True, host_clock=True)
    assert not trusted(stamp, _AT + RACY_NS - 1, ctime_is_change_time=True, host_clock=True)
    assert trusted(stamp, _AT + RACY_NS, ctime_is_change_time=True, host_clock=True)


def test_a_same_tick_edit_inside_the_short_window_is_still_hashed() -> None:
    """On a fine grain a token verified inside the short window stays racy: a
    same-size edit in that tick could keep the whole token."""
    from apm_cli.utils.stat_token import FINE_RACY_NS, trusted

    stamp = _token(_AT + 123_457)
    assert not trusted(
        stamp, stamp[4] + FINE_RACY_NS - 1, ctime_is_change_time=True, host_clock=True
    )
    assert not trusted(stamp, stamp[4], ctime_is_change_time=True, host_clock=True)


def test_a_back_to_back_reseal_on_a_fine_grain_serves_without_a_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A member copied just before the previous run, verified once the short window
    has passed, is served without hashing it again (the re-install's steady state).
    The host clock is stated and the ctime rule is this platform's: the grain is what is
    judged. On Windows (a path stat and a descriptor stat can differ) it hashes once."""
    import hashlib

    from apm_cli.utils.sealed_files import read_sealed, seal_image
    from apm_cli.utils.stat_token import FINE_RACY_NS, platform_ctime_is_change_time, stamp_of

    rule = platform_ctime_is_change_time()
    image = tmp_path / "image"
    member = image / "skills" / "a" / "SKILL.md"
    member.parent.mkdir(parents=True)
    member.write_bytes(b"---\nname: a\n---\n")
    if os.stat(member).st_ctime_ns % 1_000_000 == 0:
        pytest.skip("this filesystem's ctime has a coarse grain")
    time.sleep(FINE_RACY_NS * 1.5 / 1e9)
    rel = "skills/a/SKILL.md"
    verified_at = time.time_ns()
    seal_image(
        image,
        {},
        {rel: hashlib.sha256(member.read_bytes()).hexdigest()},
        owner="probe",
        stamps={rel: stamp_of(os.stat(member))},
        verified_at={rel: verified_at},
        ctime_is_change_time=rule,
        host_clock=True,
    )
    hashes: list[int] = []
    real_sha256 = hashlib.sha256
    monkeypatch.setattr(hashlib, "sha256", lambda *a: hashes.append(1) or real_sha256(*a))

    assert read_sealed(member, ctime_is_change_time=rule) == member.read_bytes()
    assert hashes == ([] if rule else [1])


def test_a_filesystem_not_stamped_by_this_host_is_always_hashed() -> None:
    """A network server stamps with its own clock, and a skew can make a fresh write
    look old by any amount: without host_clock no stamp is trusted at any age, so
    every read hashes. The host clock keeps the window (control)."""
    from apm_cli.utils.stat_token import RACY_NS, trusted

    for stamp in (_token(_AT + 123_457), _token(_AT)):
        for age in (RACY_NS, 1_000 * RACY_NS):
            assert not trusted(stamp, stamp[4] + age, ctime_is_change_time=True)
            assert not trusted(stamp, stamp[4] + age, ctime_is_change_time=True, host_clock=False)
        assert trusted(stamp, stamp[4] + RACY_NS, ctime_is_change_time=True, host_clock=True)


@pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="statfs allowlist")
def test_this_hosts_temporary_folder_is_stamped_by_its_clock(tmp_path: Path) -> None:
    from apm_cli.utils.stat_token import clock_is_host

    assert clock_is_host(tmp_path) is True


@pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="statfs allowlist")
@pytest.mark.parametrize("f_type", [0x6969, 0xFE534D42, 0x12345678], ids=["nfs", "smb2", "unknown"])
def test_a_network_or_unknown_filesystem_keeps_the_full_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, f_type: int
) -> None:
    """statfs (faked at the ctypes boundary) reports nfs, smb2 or an unknown type, or
    no MNT_LOCAL on macOS: the seal judges the host clock absent, so a fine-grained
    member copied past the short window is still racy and hashed."""
    import ctypes
    import hashlib

    from apm_cli.utils.sealed_files import read_sealed, seal_image
    from apm_cli.utils.stat_token import FINE_RACY_NS, clock_is_host, stamp_of

    class _Libc:
        def __getitem__(self, name: str):
            raise AttributeError(name)

        @staticmethod
        def statfs(path: bytes, buffer) -> int:
            if sys.platform == "darwin":
                buffer[64:68] = (0).to_bytes(4, sys.byteorder)
            else:
                width = ctypes.sizeof(ctypes.c_long)
                buffer[0:width] = f_type.to_bytes(width, sys.byteorder)
            return 0

    monkeypatch.setattr(ctypes, "CDLL", lambda *a, **k: _Libc())
    assert clock_is_host(tmp_path) is False

    image = tmp_path / "image"
    member = image / "skills" / "a" / "SKILL.md"
    member.parent.mkdir(parents=True)
    member.write_bytes(b"---\nname: a\n---\n")
    if os.stat(member).st_ctime_ns % 1_000_000 == 0:
        pytest.skip("this filesystem's ctime has a coarse grain")
    time.sleep(FINE_RACY_NS * 1.5 / 1e9)
    rel = "skills/a/SKILL.md"
    seal_image(
        image,
        {},
        {rel: hashlib.sha256(member.read_bytes()).hexdigest()},
        owner="probe",
        stamps={rel: stamp_of(os.stat(member))},
        verified_at={rel: time.time_ns()},
        ctime_is_change_time=True,
    )
    hashes: list[int] = []
    real_sha256 = hashlib.sha256
    monkeypatch.setattr(hashlib, "sha256", lambda *a: hashes.append(1) or real_sha256(*a))

    assert read_sealed(member, ctime_is_change_time=True) == member.read_bytes()
    assert hashes == [1]


def test_a_reseal_without_stamps_drops_the_old_seals_trust(tmp_path: Path) -> None:
    """A member trusted under an earlier seal is judged afresh when the same root is
    sealed again: resealed with a new digest and no stamps, the read hashes and
    refuses bytes that no longer match, never serving them on the old trust."""
    from apm_cli.utils.sealed_files import SealedImageChangedError, read_sealed, seal_image

    member = _sealed_member(tmp_path, ctime_is_change_time=True)
    assert read_sealed(member, ctime_is_change_time=True) == member.read_bytes()

    rel = "skills/a/SKILL.md"
    seal_image(tmp_path / "image", {}, {rel: "0" * 64}, owner="probe")

    with pytest.raises(SealedImageChangedError):
        read_sealed(member, ctime_is_change_time=True)


def _trusted_image(tmp_path: Path, names: tuple[str, ...]) -> tuple[Path, dict[str, Path]]:
    """An image whose members are sealed with aged stamps, so every read trusts them."""
    import hashlib

    from apm_cli.utils.sealed_files import seal_image
    from apm_cli.utils.stat_token import stamp_of

    image = tmp_path / "image"
    members = {f"skills/{n}/SKILL.md": image / "skills" / n / "SKILL.md" for n in names}
    for rel, path in members.items():
        path.parent.mkdir(parents=True)
        path.write_bytes(f"---\nname: {rel}\n---\n".encode())
    seal_image(
        image,
        {},
        {rel: hashlib.sha256(p.read_bytes()).hexdigest() for rel, p in members.items()},
        owner="probe",
        stamps={rel: stamp_of(os.stat(p)) for rel, p in members.items()},
        verified_at={rel: time.time_ns() + 10_000_000_000 for rel in members},
        ctime_is_change_time=True,
    )
    return image, members


def test_a_reseal_with_fewer_stamps_reverifies_the_members_it_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Resealed with a stamp for one member only, the other is hashed on its next
    read: its trust belonged to the earlier seal. Under this platform's ctime rule: on
    Windows (a path stat and a descriptor stat can differ) the stamped one hashes too."""
    import hashlib

    from apm_cli.utils.sealed_files import read_sealed, seal_image
    from apm_cli.utils.stat_token import platform_ctime_is_change_time, stamp_of

    rule = platform_ctime_is_change_time()
    image, members = _trusted_image(tmp_path, ("a", "b"))
    a, b = members["skills/a/SKILL.md"], members["skills/b/SKILL.md"]
    seal_image(
        image,
        {},
        {rel: hashlib.sha256(p.read_bytes()).hexdigest() for rel, p in members.items()},
        owner="probe",
        stamps={"skills/a/SKILL.md": stamp_of(os.stat(a))},
        verified_at={"skills/a/SKILL.md": time.time_ns() + 10_000_000_000},
        ctime_is_change_time=rule,
    )
    hashes: list[int] = []
    real_sha256 = hashlib.sha256
    monkeypatch.setattr(hashlib, "sha256", lambda *x: hashes.append(1) or real_sha256(*x))

    assert read_sealed(a, ctime_is_change_time=rule) == a.read_bytes()
    assert hashes == ([] if rule else [1])
    assert read_sealed(b, ctime_is_change_time=rule) == b.read_bytes()
    assert hashes == ([1] if rule else [1, 1])


def test_a_member_tampered_after_a_stampless_reseal_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a reseal with no stamps, a same-size edit that keeps the old stamp (a
    coarse filesystem, simulated at os.fstat) is hashed and refused."""
    import hashlib

    from apm_cli.utils.sealed_files import SealedImageChangedError, read_sealed, seal_image

    image, members = _trusted_image(tmp_path, ("a",))
    member = members["skills/a/SKILL.md"]
    seal_image(
        image,
        {},
        {"skills/a/SKILL.md": hashlib.sha256(member.read_bytes()).hexdigest()},
        owner="probe",
    )
    coarse = os.stat(member)
    original = member.read_bytes()
    with open(member, "r+b") as handle:
        handle.write(b"x" * len(original))
    real_fstat = os.fstat
    monkeypatch.setattr(os, "fstat", lambda fd: coarse if fd >= 0 else real_fstat(fd))

    with pytest.raises(SealedImageChangedError):
        read_sealed(member, ctime_is_change_time=True)


def test_outside_an_invocation_a_seal_trusts_no_stamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outside_invocation: None
) -> None:
    """Stamp trust lives on the invocation scope: a seal made outside one (a direct
    API caller) trusts nothing, so every read hashes (fail safe)."""
    import hashlib

    from apm_cli.utils.sealed_files import read_sealed

    _, members = _trusted_image(tmp_path, ("a",))
    member = members["skills/a/SKILL.md"]
    hashes: list[int] = []
    real_sha256 = hashlib.sha256
    monkeypatch.setattr(hashlib, "sha256", lambda *x: hashes.append(1) or real_sha256(*x))

    assert read_sealed(member, ctime_is_change_time=True) == member.read_bytes()
    assert read_sealed(member, ctime_is_change_time=True) == member.read_bytes()
    assert hashes == [1, 1]


def _trust_evidence(member: Path) -> dict:
    """What a read saw, for a failure message only (nothing here is patched)."""
    from apm_cli.core import invocation_memo
    from apm_cli.utils import sealed_files
    from apm_cli.utils.stat_token import stamp_of

    trust = sealed_files._trust()
    key = sealed_files._key(member)
    return {
        "depth": invocation_memo._depth,
        "overlapped": invocation_memo._overlapped,
        "trust": trust is not None,
        "stamped": trust is not None and key in trust[0],
        "trusted": trust is not None and key in trust[1],
        "stamp": trust[0].get(key) if trust is not None else None,
        "stat": stamp_of(os.stat(member)),
        "key": key,
    }


def test_two_invocations_in_one_process_share_no_seal_trust(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outside_invocation: None
) -> None:
    """Each command's invocation scope starts with no seal and no trust: a second
    invocation in the same process (CliRunner, repeated invoke()) hashes again.
    The first scope runs under this platform's ctime rule, as production does: the
    cross-invocation trust property is proven on POSIX, and is vacuous on Windows,
    where ctime is the creation time and no stamp is ever trusted (its read hashes
    once). On Windows a path stat and a descriptor stat can differ too."""
    import hashlib

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils.sealed_files import member_digest, read_sealed, seal_image
    from apm_cli.utils.stat_token import platform_ctime_is_change_time, stamp_of

    hashes: list[int] = []
    real_sha256 = hashlib.sha256
    monkeypatch.setattr(hashlib, "sha256", lambda *x: hashes.append(1) or real_sha256(*x))
    rule = platform_ctime_is_change_time()
    with invocation_scope():
        image, members = _trusted_image(tmp_path, ("a",))
        member = members["skills/a/SKILL.md"]
        assert read_sealed(member, ctime_is_change_time=rule) == member.read_bytes()
        # Stamped once the file has settled, so the trusted read below is deterministic.
        seal_image(
            image,
            {},
            {"skills/a/SKILL.md": real_sha256(member.read_bytes()).hexdigest()},
            owner="probe",
            stamps={"skills/a/SKILL.md": stamp_of(os.stat(member))},
            verified_at={"skills/a/SKILL.md": time.time_ns() + 10_000_000_000},
            ctime_is_change_time=rule,
        )
        hashes.clear()
        assert read_sealed(member, ctime_is_change_time=rule) == member.read_bytes()
        assert hashes == ([] if rule else [1]), _trust_evidence(member)
    with invocation_scope():
        assert member_digest(member) is None
        seal_image(
            image,
            {},
            {"skills/a/SKILL.md": real_sha256(member.read_bytes()).hexdigest()},
            owner="probe",
        )
        hashes.clear()
        assert read_sealed(member, ctime_is_change_time=True) == member.read_bytes()
        assert hashes == [1]
