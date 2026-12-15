"""Red-team cells (RT6): how long a #5382 link-free proof may live.

A proof says "no link on this directory's path" for one command. These cells try
to keep one alive past the moment it stops being true: a nested link recreated by
an APM copy helper, user code racing a parked publish, and a directory swapped
for a new inode at the same path. Each cell runs the proof form (``k_applies``)
on any POSIX runner and checks the answers against pathlib and containment.
"""

from __future__ import annotations

import os
import shutil
import sys
import threading
from pathlib import Path

import pytest

from apm_cli.utils import realpath
from apm_cli.utils.path_security import (
    PathTraversalError,
    ensure_path_within,
    first_symlink_component,
)
from apm_cli.utils.realpath import resolve_path

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-portability.byte_deterministic"),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks; Windows keeps no proofs"),
]


@pytest.fixture
def k_applies():
    """K runs where no kernel form does: refuse the kernel form for this process."""
    realpath._reset_proof()
    realpath._proc_state["refused"] = True
    yield
    realpath._reset_proof()


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "root"
    (root / "dir" / "sub" / "inner").mkdir(parents=True)
    (root / "outside").mkdir()
    return root


def _expect_refused(tree: Path, leaf: Path, link: Path) -> None:
    assert resolve_path(leaf) == leaf.resolve() == tree / "outside" / leaf.name
    assert first_symlink_component(tree, leaf) == link
    with pytest.raises(PathTraversalError):
        ensure_path_within(leaf, tree / "dir")


@pytest.mark.usefixtures("k_applies")
def test_a_directory_copied_with_a_nested_link_drops_the_nested_proof(tree: Path) -> None:
    """R4 for a nested link: robust_copy_entry(dir) recreates links through copytree.

    The removal is unreleased, as in test_realpath's copied-link cell: the link
    creator alone must drop the proof. Here the link is one level down.
    """
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils.file_ops import robust_copy_entry

    sub, inner = tree / "dir" / "sub", tree / "dir" / "sub" / "inner"
    leaf = inner / "x.md"
    staged = tree / "dir" / "package-copy"
    staged.mkdir()
    (staged / "inner").symlink_to(tree / "outside", target_is_directory=True)
    with invocation_scope():
        assert resolve_path(leaf) == leaf
        assert realpath.proven_link_free(inner)
        shutil.rmtree(sub)  # unreleased: only the link creator can drop the proof
        robust_copy_entry(staged, sub)
        assert inner.is_symlink()
        assert not realpath.proven_link_free(inner)
        _expect_refused(tree, leaf, inner)


@pytest.mark.usefixtures("k_applies")
def test_a_nested_link_copied_over_a_proven_directory_is_still_contained(tree: Path) -> None:
    """The consequence of the cell above: answers, link scan and containment (no proof asserts)."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils.file_ops import robust_copy_entry

    sub, inner = tree / "dir" / "sub", tree / "dir" / "sub" / "inner"
    leaf = inner / "x.md"
    staged = tree / "dir" / "package-copy"
    staged.mkdir()
    (staged / "inner").symlink_to(tree / "outside", target_is_directory=True)
    with invocation_scope():
        assert resolve_path(leaf) == leaf
        shutil.rmtree(sub)  # unreleased: only the link creator can drop the proof
        robust_copy_entry(staged, sub)
        assert inner.is_symlink()
        _expect_refused(tree, leaf, inner)


@pytest.mark.parametrize("forget", ["forget_invocation_memos", "release_held", "forget_proofs"])
@pytest.mark.usefixtures("k_applies")
def test_a_publish_parked_across_a_forget_and_a_swap_never_lands(tree: Path, forget: str) -> None:
    """G3: the resolve observed ``sub`` before user code swapped it for a link.

    Every forget entry point must void a publish captured before it, including
    the one that orphans the memo dict (forget_invocation_memos).
    """
    from apm_cli.core import invocation_memo
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils import realpath_win

    forgetters = {
        "forget_invocation_memos": invocation_memo.forget_invocation_memos,
        "release_held": realpath_win.release_held,
        "forget_proofs": realpath.forget_proofs,
    }
    sub, leaf = tree / "dir" / "sub", tree / "dir" / "sub" / "x.md"
    observed, swapped = threading.Event(), threading.Event()

    def park() -> None:
        if not observed.is_set():
            observed.set()
            assert swapped.wait(10)

    with invocation_scope():
        assert resolve_path(tree / "dir" / "file.md") == tree / "dir" / "file.md"
        realpath._before_publish.append(park)
        try:
            worker = threading.Thread(target=resolve_path, args=(leaf,))
            worker.start()
            assert observed.wait(10)
            sub.rename(tree / "dir" / "sub-moved")  # user code: no release
            sub.symlink_to(tree / "outside", target_is_directory=True)
            forgetters[forget]()
            swapped.set()
            worker.join(10)
        finally:
            realpath._before_publish.remove(park)
        assert not worker.is_alive()
        assert not realpath.proven_link_free(sub)
        _expect_refused(tree, leaf, sub)


@pytest.mark.usefixtures("k_applies")
def test_a_swapped_in_directory_answers_as_pathlib_at_every_depth(tree: Path) -> None:
    """Same path, new inode: native plugin deploy renames a staged tree over a proven one.

    The swap is a raw rename (no release); every answer after it must match pathlib.
    """
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.native_plugins.layout import deploy_plugin

    root = tree / "dir"
    name = "sub"
    deployed = root / name
    (deployed / "inner" / "old.md").write_text("old", encoding="utf-8")
    source = tree / "source"
    (source / "inner").mkdir(parents=True)
    (source / "inner" / "new.md").write_text("new", encoding="utf-8")
    (source / "fresh").mkdir()
    (source / "fresh" / "f.md").write_text("fresh", encoding="utf-8")
    probes = [
        deployed / "inner" / "new.md",
        deployed / "inner" / "old.md",
        deployed / "fresh" / "f.md",
        deployed / "fresh" / "x.md",
    ]
    with invocation_scope():
        for probe in (deployed / "inner" / "old.md", deployed / "x.md"):
            assert resolve_path(probe) == probe
        assert realpath.proven_link_free(deployed / "inner")
        result = deploy_plugin(
            root, name, source, "fp", lambda path: "stale" if path == deployed else "fp"
        )
        assert result.changed
        assert (deployed / "inner" / "new.md").read_text(encoding="utf-8") == "new"
        assert not (deployed / "inner" / "old.md").exists()
        for _ in range(2):
            for probe in probes:
                assert str(resolve_path(probe)) == os.path.realpath(probe), probe


def _counting_lstat(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    real = os.lstat

    def lstat(path, *args, **kwargs):
        seen.append(os.fspath(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    return seen


@pytest.mark.usefixtures("k_applies")
def test_a_file_in_directories_not_yet_created_costs_one_lstat(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5838: below a proven directory, a path into not-yet-created dirs is not walked again."""
    from apm_cli.core.invocation_memo import invocation_scope

    with invocation_scope():
        assert resolve_path(tree / "dir" / "x.md") == tree / "dir" / "x.md"
        seen = _counting_lstat(monkeypatch)
        leaf = tree / "dir" / "new" / "deeper" / "x.md"
        answer = resolve_path(leaf)
        assert seen == [str(tree / "dir" / "new")]
        monkeypatch.undo()
        assert answer == leaf == leaf.resolve()


@pytest.mark.usefixtures("k_applies")
@pytest.mark.parametrize("shape", ["link", "file", "volatile", "existing-dirs"])
def test_a_path_below_a_proven_directory_resolves_as_pathlib(tree: Path, shape: str) -> None:
    """Proving downward never answers differently from Path.resolve(), and never past a link."""
    from apm_cli.core.invocation_memo import invocation_scope

    with invocation_scope():
        assert resolve_path(tree / "dir" / "x.md") == tree / "dir" / "x.md"
        if shape == "link":
            (tree / "dir" / "via").symlink_to(tree / "outside", target_is_directory=True)
            leaf = tree / "dir" / "via" / "new" / "x.md"
        elif shape == "file":
            (tree / "dir" / "plain").write_text("x", encoding="utf-8")
            leaf = tree / "dir" / "plain" / "new" / "x.md"
        elif shape == "volatile":
            (tree / "dir" / "staging").symlink_to(tree / "outside", target_is_directory=True)
            leaf = tree / "dir" / "staging" / "x.md"
        else:
            leaf = tree / "dir" / "sub" / "inner" / "new" / "x.md"
        assert resolve_path(leaf) == leaf.resolve()
        if shape in ("link", "volatile"):
            linked = tree / "dir" / ("via" if shape == "link" else "staging")
            assert not realpath.proven_link_free(linked)
            with pytest.raises(PathTraversalError):
                ensure_path_within(leaf, tree / "dir")
        if shape == "existing-dirs":
            assert realpath.proven_link_free(tree / "dir" / "sub" / "inner")


@pytest.mark.usefixtures("k_applies")
def test_the_ledger_resolves_the_project_root_once_per_command(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5838 slice 4b (AUD B3): one root resolve per command, not one per recorded path."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.core.scope import InstallScope
    from apm_cli.integration.targets import KNOWN_TARGETS

    def locator(index: int) -> str:
        return DeploymentLedgerCodec.locator_for_path(
            tree / "dir" / f"f{index}.md",
            project_root=tree,
            target=KNOWN_TARGETS["copilot"],
            scope=InstallScope.PROJECT,
        ).value

    with invocation_scope():
        assert locator(0) == "dir/f0.md"
        seen = _counting_lstat(monkeypatch)
        values = [locator(index) for index in range(1, 21)]
        monkeypatch.undo()
    assert values == [f"dir/f{index}.md" for index in range(1, 21)]
    # Each later locator reads only its own candidate, never the root again.
    assert str(tree) not in seen, seen.count(str(tree))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
def test_a_root_apm_renames_is_resolved_again(tree: Path, tmp_path: Path) -> None:
    """AUD B3: a root replaced by a link after an APM rename is resolved afresh, not recalled."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils.realpath_win import release_held

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    with invocation_scope():
        assert realpath.resolve_root(tree) == tree.resolve()
        release_held(tree)  # every APM rename or delete releases its path first
        tree.rename(tmp_path / "moved")
        tree.symlink_to(elsewhere, target_is_directory=True)
        assert realpath.resolve_root(tree) == elsewhere.resolve()


@pytest.mark.usefixtures("k_applies")
def test_a_file_on_the_way_down_is_never_proven(tree: Path) -> None:
    """QL M2: a regular file below a proven directory falls back and is never proven."""
    from apm_cli.core.invocation_memo import invocation_scope

    plain = tree / "dir" / "plain"
    plain.write_text("x", encoding="utf-8")
    with invocation_scope():
        assert resolve_path(tree / "dir" / "x.md") == tree / "dir" / "x.md"
        leaf = plain / "new" / "x.md"
        assert resolve_path(leaf) == leaf.resolve()
        assert not realpath.proven_link_free(plain)


@pytest.mark.usefixtures("k_applies")
def test_a_volatile_directory_on_the_way_down_is_never_proven(tree: Path) -> None:
    """QL M3: APM swaps staging-like directories, so one is never proven; a later link is met."""
    from apm_cli.core.invocation_memo import invocation_scope

    volatile = tree / "dir" / "x.staging"
    volatile.mkdir()
    with invocation_scope():
        assert resolve_path(tree / "dir" / "x.md") == tree / "dir" / "x.md"
        assert resolve_path(volatile / "new" / "x.md") == volatile / "new" / "x.md"
        assert not realpath.proven_link_free(volatile)
        volatile.rmdir()  # unreleased, as a swap APM did not announce
        volatile.symlink_to(tree / "outside", target_is_directory=True)
        leaf = volatile / "x.md"
        assert resolve_path(leaf) == leaf.resolve() == tree / "outside" / "x.md"
        with pytest.raises(PathTraversalError):
            ensure_path_within(leaf, tree / "dir")


@pytest.mark.usefixtures("k_applies")
def test_an_unreadable_component_on_the_way_down_proves_nothing_below(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QL M4: an lstat error fails closed: full resolve, and nothing below it is proven."""
    from apm_cli.core.invocation_memo import invocation_scope

    locked = tree / "dir" / "locked"
    (locked / "inner").mkdir(parents=True)
    real = os.lstat

    def lstat(path, *args, **kwargs):
        if os.fspath(path) == str(locked):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *args, **kwargs)

    with invocation_scope():
        assert resolve_path(tree / "dir" / "x.md") == tree / "dir" / "x.md"
        monkeypatch.setattr(os, "lstat", lstat)
        answer = resolve_path(locked / "inner" / "new" / "x.md")
        monkeypatch.undo()
        assert answer == (locked / "inner" / "new" / "x.md").resolve()
        assert not realpath.proven_link_free(locked)
        assert not realpath.proven_link_free(locked / "inner")


@pytest.mark.usefixtures("k_applies")
def test_a_root_resolve_parked_across_a_forget_and_a_swap_never_lands(
    tree: Path, tmp_path: Path
) -> None:
    """QL M6: a root resolved before a forget is never recalled after it."""
    from apm_cli.core.invocation_memo import invocation_scope

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    swapped: list[bool] = []

    def forget_and_swap() -> None:
        if swapped:
            return
        swapped.append(True)
        realpath.forget_proofs(tree)
        tree.rename(tmp_path / "moved")
        tree.symlink_to(elsewhere, target_is_directory=True)

    with invocation_scope():
        assert resolve_path(tree.parent / "x.md") == tree.parent / "x.md"
        realpath._before_publish.append(forget_and_swap)
        try:
            stale = realpath.resolve_root(tree)
        finally:
            realpath._before_publish.remove(forget_and_swap)
        assert swapped, "the root resolve never reached a publish"
        assert stale == tree  # observed before the swap
        assert realpath.resolve_root(tree) == elsewhere.resolve()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
def test_a_relative_root_is_not_recalled_after_a_chdir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AUD nit: the root memo keys on the absolute path, so a relative spelling is never shared."""
    from apm_cli.core.invocation_memo import invocation_scope

    for name in ("one", "two"):
        (tmp_path / name / "root").mkdir(parents=True)
    with invocation_scope():
        monkeypatch.chdir(tmp_path / "one")
        assert realpath.resolve_root(Path("root")) == (tmp_path / "one" / "root").resolve()
        monkeypatch.chdir(tmp_path / "two")
        assert realpath.resolve_root(Path("root")) == (tmp_path / "two" / "root").resolve()


@pytest.mark.usefixtures("k_applies")
def test_a_linked_plugin_source_is_refused_before_any_swap(tree: Path) -> None:
    """Native deploy refuses a source with a link, so no link is swapped under a proof."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.native_plugins.layout import NativeLayoutError, deploy_plugin

    root = tree / "dir"
    deployed = root / "sub"
    (deployed / "inner" / "old.md").write_text("old", encoding="utf-8")
    source = tree / "source"
    source.mkdir()
    (source / "linked").symlink_to(tree / "outside", target_is_directory=True)
    with invocation_scope():
        assert resolve_path(deployed / "inner" / "old.md") == deployed / "inner" / "old.md"
        with pytest.raises((NativeLayoutError, PathTraversalError)):
            deploy_plugin(
                root, "sub", source, "fp", lambda path: "stale" if path == deployed else "fp"
            )
        assert (deployed / "inner" / "old.md").read_text(encoding="utf-8") == "old"
