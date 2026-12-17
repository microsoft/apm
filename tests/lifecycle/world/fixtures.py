"""Pytest fixtures of the lifecycle world (#4094).

``lifecycle_template`` builds one template per session, which under xdist is
one per worker; ``lifecycle_world`` clones it per test and clears the egress
log, so every test starts from the same bytes and an empty log.

On Windows the world lives under a short root on the temp drive: pytest's
temp paths (``...\\AppData\\Local\\Temp\\pytest-of-<user>\\pytest-N\\popen-gwN\\``)
plus APM's resolution staging (``apm_modules\\.apm-resolution-staging\\<id>\\
replacements\\<id>\\.git``) exceed Git for Windows' path limit, so Git refuses
APM's config probe with ``fatal: '$GIT_DIR' too big``.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.lifecycle.world.builder import (
    build_template,
    keep_home_bare,
    seed_home_harnesses,
    unseed_home_harnesses,
)
from tests.lifecycle.world.clone import clone, remove_tree
from tests.lifecycle.world.contract import World

_SHORT_ROOT_ENV = "APM_LIFECYCLE_SHORT_ROOT"


def _short_parent() -> Path | None:
    """A short writable directory for world roots on Windows; None elsewhere."""
    if os.name != "nt":
        return None
    configured = os.environ.get(_SHORT_ROOT_ENV)
    root = Path(configured) if configured else Path(Path(tempfile.gettempdir()).anchor) / "lw"
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return root


@pytest.fixture
def _world_dir(tmp_path: Path) -> Iterator[Path]:
    parent = _short_parent()
    if parent is None:
        yield tmp_path / "world"
        return
    base = Path(tempfile.mkdtemp(prefix="w", dir=parent))
    try:
        yield base / "world"
    finally:
        with contextlib.suppress(OSError):
            remove_tree(base)


@pytest.fixture(scope="session")
def lifecycle_template(tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    parent = _short_parent()
    base = (
        Path(tempfile.mkdtemp(prefix="t", dir=parent))
        if parent is not None
        else tmp_path_factory.mktemp("lifecycle-template")
    )
    template = build_template(base / "world")
    try:
        yield template
    finally:
        template.services.close()
        if parent is not None:
            with contextlib.suppress(OSError):
                remove_tree(base)


@pytest.fixture
def lifecycle_world(request, lifecycle_template: World, _world_dir: Path) -> World:
    world = clone(lifecycle_template, _world_dir)
    world.services.reset()
    # A project-scope cell models a developer with no harness at home (a home
    # harness is a personal target). A cell marked home_harnesses, or a cell run at
    # user scope, keeps them from the start, so they are in its before-snapshot.
    # A bare_home cell never gets them: it proves what the product itself creates.
    bare = request.node.get_closest_marker("bare_home") is not None
    keep_home_bare(world.home, bare)
    if bare or (
        request.node.get_closest_marker("home_harnesses") is None and not _user_scope_cell(request)
    ):
        unseed_home_harnesses(world.home)
    else:
        seed_home_harnesses(world.home)  # already there: recorded as seeded
    return world


def _user_scope_cell(request) -> bool:
    callspec = getattr(request.node, "callspec", None)
    return callspec is not None and callspec.params.get("scope") == "user"
