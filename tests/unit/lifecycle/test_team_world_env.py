"""Team-world environment construction: a developer is never CI (Refs #5955)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle.team_world import TeamWorld

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5", "P-INV-I7")]


def test_a_developer_is_never_ci_on_a_ci_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A runner's CI markers never reach a developer; the CI clone alone is CI."""
    from apm_cli.lens import ci_scope
    from apm_cli.lens.ci_scope import is_ci
    from apm_cli.utils.env_prompt import CI_ENV_MARKERS, ci_or_e2e_run

    markers = {*CI_ENV_MARKERS, *ci_scope._CI_PROVIDER_MARKERS}
    for marker in markers:
        monkeypatch.setenv(marker, "true")
    world = TeamWorld(tmp_path)
    ana, ci = world.dev("ana", harness="claude"), world.ci()

    assert not [marker for marker in markers if marker in ana.env], ana.env
    assert not is_ci(ana.env) and not ci_or_e2e_run({**ana.env, "APM_E2E_TESTS": ""})
    assert is_ci(ci.env) and ci.env["CI"] == "true"
