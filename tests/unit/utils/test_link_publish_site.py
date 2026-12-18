"""A user-scope write through a user's link lands only in the file that was judged.

``apm install -g`` writes through a link the user owns under a harness root
(#5578). The link's route may pass through a directory link (a "bridge"),
so where the bytes land depends on that route at the moment they move. The
write lands in the file its verdict judged, or is refused naming the link;
the same holds for the hook config a merge reads through such a link, and
for the target the deploy journal records.

Each cell replays one operation once per I/O call it makes (``realpath``,
``lstat``, ``stat``, ``readlink``, ``os.open``, ``io.open``, ``mkstemp``),
re-pointing the route at that call, either for good or only while that call
runs. Every interleaving is checked, not one. The other directory holds an
``apm.yml``: it is a package source, which a fresh verdict refuses (#5648).
"""

from __future__ import annotations

import contextlib
import io
import itertools
import json
import os
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from apm_cli.integration import write_seam
from apm_cli.integration.hook_ownership import merge_config_target, read_merged_hook_config
from apm_cli.integration.hook_source_cleanup import clean_source_entries
from apm_cli.utils.atomic_io import (
    STAGING_PREFIX,
    atomic_copy,
    atomic_write_text,
    link_site_scope,
)
from apm_cli.utils.path_security import (
    following_user_links,
    open_publish_site,
    publish_sites_supported,
)

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-links.scope_policy"),
    pytest.mark.skipif(os.name == "nt", reason="links are not followed on Windows"),
]

_JUDGED = b'{"src": "judged"}\n'
_OTHER = b'{"src": "other"}\n'
_NEW = '{"src": "new"}\n'
_LINK_NAME = os.path.join(".claude", "x.json")
_REAL_SYMLINK, _REAL_REPLACE = os.symlink, os.replace
_BOUNDARIES = (
    (os.path, "realpath"),
    (os, "lstat"),
    (os, "stat"),
    (os, "readlink"),
    (os, "open"),
    (io, "open"),
    (tempfile, "mkstemp"),
)
_MAX_CALLS = 5000
_UNMOVED = "unmoved"
_ALL_MOVES = ("swap", "flip", "component")


@dataclass
class _World:
    home: Path
    link: Path
    route: Path
    judged: Path
    other: Path
    recorded: list[Path] = field(default_factory=list)


def _world(base: Path, judged_bytes: bytes = _JUDGED, other_bytes: bytes = _OTHER) -> _World:
    """HOME with ``.claude/x.json -> route/x.json``, ``route -> judged``, and a package dir."""
    home = base / "home"
    root = home / ".claude"
    root.mkdir(parents=True)
    judged, other = home / "judged", home / "other"
    judged.mkdir()
    other.mkdir()
    (other / "apm.yml").write_text("name: other\nversion: 1.0.0\n", encoding="utf-8")
    (judged / "x.json").write_bytes(judged_bytes)
    (other / "x.json").write_bytes(other_bytes)
    route = home / "route"
    route.symlink_to(judged)
    link = root / "x.json"
    link.symlink_to(route / "x.json")
    return _World(home, link, route, judged, other)


def _point(route: Path, target: Path) -> None:
    fresh = route.with_name(f".{route.name}-{target.name}")
    _REAL_SYMLINK(target, fresh)
    _REAL_REPLACE(fresh, route)


def _move(world: _World, mode: str) -> None:
    """Send the followed route to the other directory: re-point ``route`` (swap,
    flip), or move the judged directory aside and put a link to the other one in its
    place (component)."""
    if mode != "component":
        _point(world.route, world.other)
        return
    moved = world.judged.with_name(f"{world.judged.name}-moved")
    os.rename(world.judged, moved)
    _REAL_SYMLINK(world.other, world.judged)
    world.judged = moved


@contextlib.contextmanager
def _route_moves_at(call: int, world: _World, *, mode: str) -> Iterator[dict]:
    """Move the route (:func:`_move`) on the *call*-th I/O call; a flip moves it back.

    Calls made inside another counted call (``lstat`` inside ``realpath``) are
    part of it and not counted again.
    """
    state = {"calls": 0, "fired": False, "depth": 0}

    def counted(real: Callable) -> Callable:
        def wrapped(*args, **kwargs):
            if state["depth"]:
                return real(*args, **kwargs)
            state["calls"] += 1
            moves = state["calls"] == call
            if moves:
                state["fired"] = True
                _move(world, mode)
            state["depth"] += 1
            try:
                return real(*args, **kwargs)
            finally:
                state["depth"] -= 1
                if moves and mode == "flip":
                    _point(world.route, world.judged)

        return wrapped

    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("HOME", str(world.home))
        mp.delenv("APM_HOME", raising=False)
        for owner, name in _BOUNDARIES:
            mp.setattr(owner, name, counted(getattr(owner, name)))
        yield state


def _interleavings(
    tmp_path: Path,
    operation: Callable[[_World], object],
    *contents: bytes,
    prepare: Callable[[_World], None] | None = None,
    modes: tuple[str, ...] = ("swap", "flip"),
) -> Iterator[tuple[str, _World, object, BaseException | None]]:
    """Run *operation* once per I/O call it makes, the route moving at that call."""
    for mode in modes:
        for call in itertools.count(1):
            assert call < _MAX_CALLS, "the operation never finished its I/O calls"
            world = _world(tmp_path / f"{mode}-{call}", *contents)
            if prepare is not None:
                with pytest.MonkeyPatch.context() as mp:
                    mp.setenv("HOME", str(world.home))
                    mp.delenv("APM_HOME", raising=False)
                    prepare(world)
            result: object = None
            error: BaseException | None = None
            with (
                following_user_links([world.home / ".claude"]),
                _route_moves_at(call, world, mode=mode) as state,
            ):
                try:
                    result = operation(world)
                except (OSError, ValueError) as exc:
                    error = exc
            if not state["fired"]:  # past the last call: the route never moved
                yield _UNMOVED, world, result, error
                break
            yield f"{mode} at I/O call {call}", world, result, error


def _staged_beside(directory: Path) -> list[str]:
    return sorted(name for name in os.listdir(directory) if name.startswith(STAGING_PREFIX))


def _published(world: _World) -> object:
    atomic_write_text(world.link, _NEW)
    return None


def _published_through_the_seam(world: _World) -> object:
    def recorder(path: Path, *_args, **_kwargs) -> None:
        world.recorded.append(Path(path))

    write_seam.listen(recorder, after=world.recorded.append)
    try:
        write_seam.atomic_write_text(world.link, _NEW)
    finally:
        write_seam.stop_listening(recorder)
    return None


def _written_in_place_through_the_seam(world: _World) -> object:
    def recorder(path: Path, *_args, **_kwargs) -> None:
        world.recorded.append(Path(path))

    write_seam.listen(recorder, after=world.recorded.append)
    try:
        write_seam.write_text(world.link, _NEW)
    finally:
        write_seam.stop_listening(recorder)
    return None


def _opened_through_the_seam(world: _World) -> object:
    def recorder(path: Path, *_args, **_kwargs) -> None:
        world.recorded.append(Path(path))

    write_seam.listen(recorder, after=world.recorded.append)
    try:
        with write_seam.open_for_write(world.link) as handle:
            handle.write(_NEW)
    finally:
        write_seam.stop_listening(recorder)
    return None


def _merge_read(world: _World) -> object:
    with link_site_scope():
        target = merge_config_target(world.link, user_scope=True)
        return read_merged_hook_config(target, world.home, user_scope=True)


@pytest.mark.parametrize(
    "operation",
    [
        _published,
        _published_through_the_seam,
        _written_in_place_through_the_seam,
        _opened_through_the_seam,
    ],
    ids=["atomic-write", "seam-atomic-write", "seam-write-text", "seam-open-for-write"],
)
def test_a_write_through_a_user_link_never_lands_outside_the_judged_directory(
    tmp_path: Path, operation: Callable[[_World], object]
) -> None:
    landed_elsewhere: list[str] = []
    unexplained: list[str] = []
    seen = 0
    for when, world, _result, error in _interleavings(tmp_path, operation, modes=_ALL_MOVES):
        if when == _UNMOVED:
            assert error is None
            assert (world.judged / "x.json").read_bytes() == _NEW.encode()
            continue
        seen += 1
        kept = world.other / "x.json"
        if not kept.exists() or kept.read_bytes() != _OTHER or _staged_beside(world.other):
            landed_elsewhere.append(when)
        if any(path.is_relative_to(world.other) for path in world.recorded):
            landed_elsewhere.append(f"{when}: journaled {world.recorded}")
        if error is None:
            if (
                world.judged / "x.json"
            ).read_bytes() != _NEW.encode() or not world.link.is_symlink():
                unexplained.append(f"{when}: no error, judged file not written")
        elif _LINK_NAME not in str(error):
            unexplained.append(f"{when}: {error!r}")
    assert seen > 0
    assert landed_elsewhere == []
    assert unexplained == []


def test_a_hook_merge_never_reads_a_config_outside_the_judged_directory(tmp_path: Path) -> None:
    read_elsewhere: list[str] = []
    unexplained: list[str] = []
    seen = 0
    for when, world, result, error in _interleavings(tmp_path, _merge_read):
        if when == _UNMOVED:
            assert error is None
            assert result == json.loads(_JUDGED)
            continue
        seen += 1
        assert (world.other / "x.json").read_bytes() == _OTHER
        if result == json.loads(_OTHER):
            read_elsewhere.append(when)
        elif error is None and result != json.loads(_JUDGED):
            unexplained.append(f"{when}: read {result!r}")
        elif error is not None and _LINK_NAME not in str(error):
            unexplained.append(f"{when}: {error!r}")
    assert seen > 0
    assert read_elsewhere == []
    assert unexplained == []


def test_a_publish_site_stays_bound_to_the_judged_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path)
    monkeypatch.setenv("HOME", str(world.home))
    monkeypatch.delenv("APM_HOME", raising=False)
    with following_user_links([world.home / ".claude"]), open_publish_site(world.link) as site:
        _point(world.route, world.other)
        assert site.target == world.judged / "x.json"
        assert site.holds_judged()
        assert os.listdir(site.dir_fd) == os.listdir(world.judged)
    assert (world.other / "x.json").read_bytes() == _OTHER


def test_a_publish_site_is_never_bound_through_a_route_into_a_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path)
    _point(world.route, world.other)
    monkeypatch.setenv("HOME", str(world.home))
    monkeypatch.delenv("APM_HOME", raising=False)
    with following_user_links([world.home / ".claude"]), pytest.raises(OSError) as refused:
        open_publish_site(world.link)
    assert _LINK_NAME in str(refused.value)
    assert (world.other / "x.json").read_bytes() == _OTHER


def test_without_descriptor_writes_only_a_followed_link_write_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path)
    plain = world.home / ".claude" / "plain.json"
    monkeypatch.setenv("HOME", str(world.home))
    monkeypatch.delenv("APM_HOME", raising=False)
    without_rename = frozenset(f for f in os.supports_dir_fd if f.__name__ != "rename")
    monkeypatch.setattr(os, "supports_dir_fd", without_rename)
    with following_user_links([world.home / ".claude"]):
        atomic_write_text(plain, _NEW)
        with pytest.raises(OSError) as refused:
            atomic_write_text(world.link, _NEW)
    assert plain.read_text(encoding="utf-8") == _NEW
    assert _LINK_NAME in str(refused.value)
    assert (world.judged / "x.json").read_bytes() == _JUDGED
    assert world.link.is_symlink()


def test_this_interpreter_holds_a_link_write_to_its_directory(tmp_path: Path) -> None:
    """The exact descriptor calls a followed-link write makes work here (Linux and macOS legs)."""
    names = {call.__name__ for call in os.supports_dir_fd}
    assert {"open", "stat", "rename", "link", "unlink"} <= names
    assert os.stat in os.supports_follow_symlinks
    assert os.O_DIRECTORY and os.O_NOFOLLOW and hasattr(os, "fchmod")
    assert publish_sites_supported()
    (tmp_path / "x.json").write_bytes(_JUDGED)
    folder = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        fd = os.open(
            "staged", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder
        )
        os.write(fd, _NEW.encode())
        os.fchmod(fd, 0o644)
        os.close(fd)
        assert os.stat("staged", dir_fd=folder, follow_symlinks=False).st_size == len(_NEW)
        os.link("staged", "linked", src_dir_fd=folder, dst_dir_fd=folder)
        os.unlink("linked", dir_fd=folder)
        os.replace("staged", "x.json", src_dir_fd=folder, dst_dir_fd=folder)
    finally:
        os.close(folder)
    assert (tmp_path / "x.json").read_bytes() == _NEW.encode()
    assert sorted(os.listdir(tmp_path)) == ["x.json"]


_OWNED_HOOKS = {"hooks": {"Stop": [{"_apm_source": "pkg", "command": "x"}, {"command": "user"}]}}
_HOOKS_JUDGED = json.dumps(_OWNED_HOOKS).encode()
_HOOKS_OTHER = json.dumps({**_OWNED_HOOKS, "src": "other"}).encode()


def _cleaned(world: _World) -> object:
    stats: dict = {"files_removed": 0, "errors": 0}
    clean_source_entries(
        world.link,
        frozenset({"pkg"}),
        stats,
        container="hooks",
        sidecar_path=world.home / ".claude" / "apm-hooks.json",
        root=world.home / ".claude",
        user_scope=True,
    )
    return stats


def test_a_hook_cleanup_never_rewrites_a_config_outside_the_judged_directory(
    tmp_path: Path,
) -> None:
    rewritten_elsewhere: list[str] = []
    seen = 0
    for when, world, _stats, _error in _interleavings(
        tmp_path, _cleaned, _HOOKS_JUDGED, _HOOKS_OTHER
    ):
        judged = json.loads((world.judged / "x.json").read_bytes())
        if when == _UNMOVED:
            assert judged == {"hooks": {"Stop": [{"command": "user"}]}}
            assert world.link.is_symlink()
            continue
        seen += 1
        assert judged in (_OWNED_HOOKS, {"hooks": {"Stop": [{"command": "user"}]}})
        assert world.link.is_symlink()
        if (world.other / "x.json").read_bytes() != _HOOKS_OTHER or _staged_beside(world.other):
            rewritten_elsewhere.append(when)
    assert seen > 0
    assert rewritten_elsewhere == []


_KILLED = b'{"src": "killed"}\n'


def _killed_write_through_the_link(world: _World) -> None:
    """A -g install wrote through the link, journaled as the seam does, and died."""
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.integration.config_file_provenance import recorded_config_write

    root = world.home / ".claude"
    journal = DeployJournal(world.home / ".apm" / "install-snapshots", root=root)
    target = Path(os.path.realpath(world.link))
    with following_user_links([root]):
        journal.record(world.link)
        journal.record(target)
        with recorded_config_write(world.link, manifest_root=root):
            target.write_bytes(_KILLED)
        journal.after_write(world.link)
        journal.after_write(target)


def _replayed(world: _World) -> object:
    from apm_cli.install.deploy_snapshot import JournalReplayError, replay_abandoned_journals

    apm = world.home / ".apm"
    try:
        return replay_abandoned_journals(
            apm / "install-snapshots",
            world.home / ".claude",
            dict,
            receipts=apm / "deployment-receipts",
        )
    except JournalReplayError as kept:
        return kept


def test_a_replay_never_restores_a_link_target_outside_the_judged_directory(
    tmp_path: Path,
) -> None:
    restored_elsewhere: list[str] = []
    seen = 0
    for when, world, outcome, error in _interleavings(
        tmp_path, _replayed, prepare=_killed_write_through_the_link, modes=_ALL_MOVES
    ):
        judged = (world.judged / "x.json").read_bytes()
        if when == _UNMOVED:
            assert error is None and getattr(outcome, "restored", None) == 1
            assert judged == _JUDGED
            continue
        seen += 1
        assert judged in (_JUDGED, _KILLED)
        assert world.link.is_symlink()
        kept = world.other / "x.json"
        other = sorted(os.listdir(world.other))
        if not kept.exists() or kept.read_bytes() != _OTHER or other != ["apm.yml", "x.json"]:
            restored_elsewhere.append(when)
    assert seen > 0
    assert restored_elsewhere == []


def test_a_user_owned_link_is_written_in_place_under_user_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path)
    monkeypatch.setenv("HOME", str(world.home))
    monkeypatch.delenv("APM_HOME", raising=False)
    with following_user_links([world.home / ".claude"]):
        write_seam.write_text(world.link, _NEW)
    assert (world.judged / "x.json").read_text(encoding="utf-8") == _NEW
    assert world.link.is_symlink()


def test_a_link_user_scope_does_not_follow_is_refused_with_its_remedy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.core.remediation import LINK_NOT_FOLLOWED_REMEDY

    world = _world(tmp_path)
    _point(world.route, world.other)
    monkeypatch.setenv("HOME", str(world.home))
    monkeypatch.delenv("APM_HOME", raising=False)
    with following_user_links([world.home / ".claude"]), pytest.raises(OSError) as refused:
        write_seam.write_text(world.link, _NEW)
    assert _LINK_NAME in str(refused.value)
    assert LINK_NOT_FOLLOWED_REMEDY in str(refused.value)
    assert (world.other / "x.json").read_bytes() == _OTHER
    assert world.link.is_symlink()


@pytest.mark.parametrize("followed", [True, False], ids=["followed", "not-followed"])
def test_the_gitignore_update_writes_through_only_a_followed_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, followed: bool
) -> None:
    from types import SimpleNamespace

    from apm_cli.core.remediation import LINK_NOT_FOLLOWED_REMEDY
    from apm_cli.install.helpers.gitignore import update_gitignore_for_apm_modules

    world = _world(tmp_path, b"node_modules/\n", b"dist/\n")
    root = world.home / ".claude"
    (root / ".gitignore").symlink_to(world.route / "x.json")
    if not followed:
        _point(world.route, world.other)
    monkeypatch.setenv("HOME", str(world.home))
    monkeypatch.delenv("APM_HOME", raising=False)
    monkeypatch.chdir(root)
    said: list[str] = []
    logger = SimpleNamespace(warning=said.append, progress=said.append)
    with following_user_links([root]):
        update_gitignore_for_apm_modules(logger)
    assert (root / ".gitignore").is_symlink()
    assert (world.other / "x.json").read_bytes() == b"dist/\n"
    if followed:
        assert "apm_modules/" in (world.judged / "x.json").read_text(encoding="utf-8")
    else:
        assert (world.judged / "x.json").read_bytes() == b"node_modules/\n"
        assert any(LINK_NOT_FOLLOWED_REMEDY in line and ".gitignore" in line for line in said)


@pytest.mark.parametrize("followed", [True, False], ids=["followed", "not-followed"])
def test_hook_module_metadata_is_never_written_through_a_final_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, followed: bool
) -> None:
    from dataclasses import replace

    from apm_cli.integration.hook_bundle import copy_deployed_hook_bundle
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.integration.targets import KNOWN_TARGETS

    world = _world(tmp_path, b"{}\n", b"{}\n")
    package = world.home / ".apm"
    script = package / "hooks" / "scripts" / "g.js"
    script.parent.mkdir(parents=True)
    script.write_text("console.log('guard')\n", encoding="utf-8")
    root = world.home / ".claude"
    deployed = root / "hooks" / "local"
    deployed.mkdir(parents=True)
    (deployed / "package.json").symlink_to(world.route / "x.json")
    if not followed:
        _point(world.route, world.other)
    monkeypatch.setenv("HOME", str(world.home))
    monkeypatch.delenv("APM_HOME", raising=False)
    target = replace(KNOWN_TARGETS["claude"], root_dir=root.as_posix(), user_scope=True)
    error: BaseException | None = None
    with following_user_links([root]):
        try:
            copy_deployed_hook_bundle(
                HookIntegrator(),
                package_path=package,
                hook_file_dir=script.parent.parent,
                project_root=world.home,
                scripts=[(script, f"{deployed.as_posix()}/scripts/g.js")],
                managed_files=set(),
                force=True,
                target_paths=[],
                selected_bundle_files=frozenset({script}),
                target=target,
            )
        except (OSError, ValueError) as exc:
            error = exc
    # The per-file hook reader refuses a linked destination before any write (R81).
    assert error is not None and "package.json" in str(error)
    assert (deployed / "package.json").is_symlink()
    assert (world.other / "x.json").read_bytes() == b"{}\n"
    assert (world.judged / "x.json").read_bytes() == b"{}\n"


def _hook_bundle_into(folder: Path, home: Path) -> None:
    from dataclasses import replace

    from apm_cli.integration.hook_bundle import copy_deployed_hook_bundle
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.integration.targets import KNOWN_TARGETS

    package = home / ".apm"
    script = package / "hooks" / "scripts" / "g.js"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("console.log('guard')\n", encoding="utf-8")
    root = home / ".claude"
    target = replace(KNOWN_TARGETS["claude"], root_dir=root.as_posix(), user_scope=True)
    copy_deployed_hook_bundle(
        HookIntegrator(),
        package_path=package,
        hook_file_dir=script.parent.parent,
        project_root=home,
        scripts=[(script, f"{folder.as_posix()}/hooks/scripts/g.js")],
        managed_files=set(),
        force=True,
        target_paths=[],
        selected_bundle_files=frozenset({script}),
        target=target,
    )


def _source(home: Path) -> Path:
    source = home / "source.json"
    source.write_bytes(_NEW.encode())
    return source


_PARENT_WRITERS: dict[str, Callable[[Path, Path], object]] = {
    "atomic-write": lambda d, h: atomic_write_text(d / "x.json", _NEW),
    "atomic-copy": lambda d, h: atomic_copy(_source(h), d / "x.json"),
    "seam-atomic-write": lambda d, h: write_seam.atomic_write_text(d / "x.json", _NEW),
    "seam-write-text": lambda d, h: write_seam.write_text(d / "x.json", _NEW),
    "seam-write-text-lf": lambda d, h: write_seam.write_text_lf(d / "x.json", _NEW),
    "seam-json-config": lambda d, h: write_seam.write_json_config(
        d / "x.json", {"a": 1}, default_trailing_newline=True
    ),
    "seam-copy2": lambda d, h: write_seam.copy2(_source(h), d / "x.json"),
    "seam-copyfile": lambda d, h: write_seam.copyfile(_source(h), d / "x.json"),
    "seam-open-for-write": lambda d, h: write_seam.open_for_write(d / "x.json").close(),
    "seam-mkdir": lambda d, h: write_seam.mkdir(d / "new", parents=True),
    "hook-bundle": _hook_bundle_into,
}


@pytest.mark.parametrize("rejected", ["package-source", "foreign"])
@pytest.mark.parametrize("writer", sorted(_PARENT_WRITERS))
def test_no_writer_writes_through_a_parent_link_user_scope_rejects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, writer: str, rejected: str
) -> None:
    world = _world(tmp_path)
    parent = world.home / ".claude" / "sub"
    if rejected == "package-source":
        parent.symlink_to(world.other)
        guarded = world.other
    else:
        parent.symlink_to(world.judged)
        guarded = world.judged
        monkeypatch.setenv("APM_TEST_FOREIGN_OWNED", str(world.judged))
    before = {p.name: p.read_bytes() for p in guarded.iterdir()}
    monkeypatch.setenv("HOME", str(world.home))
    monkeypatch.delenv("APM_HOME", raising=False)
    with following_user_links([world.home / ".claude"]), pytest.raises((OSError, ValueError)):
        _PARENT_WRITERS[writer](parent, world.home)
    assert {p.name: p.read_bytes() for p in guarded.iterdir()} == before
    assert parent.is_symlink()


def _parent_link_to_the_route(world: _World) -> None:
    (world.home / ".claude" / "sub").symlink_to(world.route)


def _hook_bundle_under_the_followed_parent(world: _World) -> object:
    _hook_bundle_into(world.home / ".claude" / "sub", world.home)
    return None


def test_a_resolved_path_write_under_a_followed_parent_link_is_the_known_residual(
    tmp_path: Path,
) -> None:
    """Known limit, kept for a follow-up: a writer that resolves its destination first
    (hook_bundle) writes by that path, so under a followed parent link it writes where
    the resolved path names at write time. Pinned by value: the script's exact bytes are
    found in the other directory at some interleavings, nowhere else. When parent links
    are held by descriptor too this cell fails: then assert ``== {}``."""
    elsewhere: dict[str, bytes] = {}
    for when, world, _result, error in _interleavings(
        tmp_path,
        _hook_bundle_under_the_followed_parent,
        prepare=_parent_link_to_the_route,
        modes=("component",),
    ):
        landed = world.other / "hooks" / "scripts" / "g.js"
        if when == _UNMOVED:
            assert error is None
            assert (world.judged / "hooks" / "scripts" / "g.js").exists()
            continue
        assert (world.other / "x.json").read_bytes() == _OTHER
        if landed.exists():
            elsewhere[when] = landed.read_bytes()
    assert elsewhere
    assert set(elsewhere.values()) == {b"console.log('guard')\n"}


def test_without_descriptor_writes_a_user_scope_hook_config_link_is_read_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path)
    monkeypatch.setenv("HOME", str(world.home))
    monkeypatch.delenv("APM_HOME", raising=False)
    without_rename = frozenset(f for f in os.supports_dir_fd if f.__name__ != "rename")
    monkeypatch.setattr(os, "supports_dir_fd", without_rename)

    target = merge_config_target(world.link, user_scope=True)
    read = read_merged_hook_config(world.link, world.home, user_scope=True)

    assert target == world.judged / "x.json"
    assert read == json.loads(_JUDGED)
    assert world.link.is_symlink()


def _without_descriptor_sites(monkeypatch: pytest.MonkeyPatch) -> None:
    without_rename = frozenset(f for f in os.supports_dir_fd if f.__name__ != "rename")
    monkeypatch.setattr(os, "supports_dir_fd", without_rename)


def _rejected_route(world: _World, rejected: str, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make the link's route one user scope does not follow; return the file it names."""
    if rejected == "package-source":
        _point(world.route, world.other)
        return world.other / "x.json"
    if rejected == "apm-home":
        apm_home = world.home / ".apm"
        apm_home.mkdir(exist_ok=True)
        (apm_home / "x.json").write_bytes(_OTHER)
        _point(world.route, apm_home)
        monkeypatch.setenv("APM_HOME", str(apm_home))
        return apm_home / "x.json"
    monkeypatch.setenv("APM_TEST_FOREIGN_OWNED", str(world.judged))
    return world.judged / "x.json"


@pytest.mark.parametrize("rejected", ["package-source", "apm-home", "foreign"])
def test_without_descriptor_writes_a_rejected_hook_config_link_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rejected: str
) -> None:
    from apm_cli.utils.path_security import PathTraversalError

    world = _world(tmp_path)
    monkeypatch.setenv("HOME", str(world.home))
    monkeypatch.delenv("APM_HOME", raising=False)
    named = _rejected_route(world, rejected, monkeypatch)
    before = named.read_bytes()
    _without_descriptor_sites(monkeypatch)

    with pytest.raises(PathTraversalError) as refused:
        read_merged_hook_config(world.link, world.home, user_scope=True)

    assert "link you do not own" in str(refused.value)
    assert named.read_bytes() == before
    assert world.link.is_symlink()


@pytest.mark.parametrize("rejected", ["package-source", "foreign"])
def test_without_descriptor_writes_a_rejected_journaled_link_is_never_replayed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rejected: str
) -> None:
    world = _world(tmp_path)
    monkeypatch.setenv("HOME", str(world.home))
    monkeypatch.delenv("APM_HOME", raising=False)
    _killed_write_through_the_link(world)
    named = _rejected_route(world, rejected, monkeypatch)
    before = named.read_bytes()
    _without_descriptor_sites(monkeypatch)

    outcome = _replayed(world)

    assert not hasattr(outcome, "restored")
    assert "x.json" in {path for path, _ in outcome.issues}  # keyed below the .claude root
    assert named.read_bytes() == before
    assert (world.other / "x.json").read_bytes() == _OTHER
    assert world.link.is_symlink()


def test_an_owned_publish_site_judges_the_source_check_on_the_keyed_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5648: the link reaches a file in APM's cache. Only the nested owner and source
    checks see a safe target; the site's key is passed down, so the source check judges
    the cached file and the site is refused, with nothing written in the cache."""
    from tests.unit.core.test_concurrent_fills import _readlink_seen_from

    cache = tmp_path / "apm-cache"
    cache.mkdir()
    cached = cache / "x.json"
    cached.write_bytes(_JUDGED)
    safe = tmp_path / "safe" / "x.json"
    safe.parent.mkdir()
    safe.write_bytes(_OTHER)
    link = tmp_path / "link.json"
    link.symlink_to(cached)
    monkeypatch.setenv("APM_CACHE_DIR", str(cache))
    nested = {"_reaches_apm_or_package_source", "_apm_or_package_source"}
    _readlink_seen_from(monkeypatch, link, safe, nested)

    with pytest.raises(OSError) as refused:
        open_publish_site(link, followed=False)

    assert "link.json" in str(refused.value)
    assert sorted(os.listdir(cache)) == ["x.json"]
    assert cached.read_bytes() == _JUDGED
