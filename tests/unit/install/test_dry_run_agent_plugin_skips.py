"""Dry-run Agent Plugin skips: keys, counts and anchored paths (#5781).

The preview's per-dependency skip decision for req-tg-011 lives on
``ProspectiveInstallPlan``; the read-only preflight finds the packages.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.models.apm_package import APMPackage
from apm_cli.models.dependency import DependencyReference
from tests.unit.install.test_agent_plugin_deployment_boundary import (
    _write_adversarial_agent_plugin,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]


def _local_ref(local_path: str, *, anchored: str | None = None, parent: str | None = None):
    ref = DependencyReference.parse(local_path)
    ref.anchored_local_path = anchored
    ref.declaring_parent = parent
    return ref


def _plan(dependencies, updated: frozenset[str] = frozenset()):
    from apm_cli.install.dry_run_plan import ProspectiveInstallPlan

    return ProspectiveInstallPlan(
        apm_dependencies=tuple(dependencies),
        dev_apm_dependencies=(),
        selected_apm_dependencies=tuple(dependencies),
        mcp_dependencies=(),
        should_install_apm=True,
        should_install_mcp=False,
        only_packages=None,
        updated_apm_identities=updated,
    )


def test_dry_run_skip_marks_only_the_excluded_package_of_a_shared_identity() -> None:
    """#5781: a root plugin and a nested ordinary ``./shared`` keep distinct decisions."""
    plugin = _local_ref("./shared", anchored="shared")
    ordinary = _local_ref("./shared", anchored="parent/shared", parent="local:parent")
    assert plugin.get_identity() == ordinary.get_identity()
    assert plugin.get_unique_key() != ordinary.get_unique_key()
    plan = _plan([plugin, ordinary]).with_agent_plugin_skips(
        {plugin.get_unique_key(): ("./shared", "excluded")}
    )

    assert plan.skips(plugin) is not None
    assert plan.skips(ordinary) is None
    assert plan.apm_dependency_count == 1


def test_dry_run_update_count_leaves_out_a_skipped_plugin() -> None:
    """#5781: an excluded plugin whose ref changed is not a previewed update."""
    plugin = DependencyReference.parse("owner/plugin#v2")
    ordinary = DependencyReference.parse("owner/ordinary")
    plan = _plan([plugin, ordinary], updated=frozenset({plugin.get_identity()}))
    skipped = plan.with_agent_plugin_skips({plugin.get_unique_key(): ("owner/plugin", "x")})

    assert plan.updated_apm_dependency_count == 1
    assert skipped.updated_apm_dependency_count == 0
    assert skipped.apm_dependency_count == 1


def test_dry_run_preflight_finds_a_relative_transitive_plugin_at_its_anchor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5781: ``../native`` declared by ``packages/parent`` resolves at ``packages/native``."""
    from apm_cli.install.template import preflight_agent_plugin_dry_run

    app = tmp_path / "app"
    app.mkdir()
    native = tmp_path / "packages" / "native"
    _write_adversarial_agent_plugin(native, tmp_path / "outside.txt")
    (native / "skills" / "native" / "nested" / "outside-link").unlink()
    (app / "apm.yml").write_text("name: app\nversion: 1.0.0\ntarget: claude\n", encoding="ascii")
    package = APMPackage.from_apm_yml(app / "apm.yml")
    dependency = _local_ref(
        "../native", anchored="../packages/native", parent="local:../packages/parent"
    )
    ctx = SimpleNamespace(
        project_root=app,
        scope=None,
        target="claude",
        create_config=False,
        targets=None,
        skill_subset=None,
    )
    monkeypatch.chdir(app)

    skips = preflight_agent_plugin_dry_run(ctx, [dependency], apm_package=package)

    assert list(skips) == [dependency.get_unique_key()]
