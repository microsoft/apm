"""``bundle/pack_lock.py`` names a declared dependency the lock does not record (#7443)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apm_cli.bundle.pack_lock import unlocked_dependency_warnings
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]

_PROXY = "art.example.test/artifactory/github/acme/tools#v1.0.0"


def _package(*specs: str) -> SimpleNamespace:
    refs = [DependencyReference.parse(spec) for spec in specs]
    return SimpleNamespace(get_apm_dependencies=lambda: refs)


def _locked(*specs: str) -> LockFile:
    lock = LockFile()
    for spec in specs:
        ref = DependencyReference.parse(spec)
        lock.add_dependency(LockedDependency.from_dependency_ref(ref, "a" * 40, 1, None))
    return lock


@pytest.mark.parametrize("spec", [_PROXY, "acme/tools#v1.0.0"], ids=["explicit-proxy", "plain"])
def test_a_dependency_locked_as_install_writes_it_is_not_named(spec: str) -> None:
    """An explicit-proxy row is keyed by its host while the declaration key is bare;
    the lookup finds it the way install wrote it, so a complete lock names nothing."""
    lock = _locked(spec)

    assert unlocked_dependency_warnings(_package(spec), lock) == []


def test_a_dependency_the_lock_does_not_record_is_named_once() -> None:
    warnings = unlocked_dependency_warnings(_package(_PROXY, "acme/other#v1"), _locked(_PROXY))

    assert len(warnings) == 1, warnings
    assert warnings[0].startswith("Not packed: github.com/acme/other#v1 --"), warnings
    assert "run 'apm install'" in warnings[0], warnings
