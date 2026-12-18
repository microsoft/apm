"""Team-world environment construction: a developer is never CI (Refs #5955)."""

from __future__ import annotations

import pytest

from tests.lifecycle.team_world import without_ci

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5", "P-INV-I7")]


def test_a_developer_is_never_ci_on_a_ci_runner() -> None:
    """A runner's CI markers never reach a developer; the CI clone alone is CI."""
    from apm_cli.lens import ci_scope
    from apm_cli.lens.ci_scope import is_ci
    from apm_cli.utils.env_prompt import CI_ENV_MARKERS, ci_or_e2e_run

    markers = {*CI_ENV_MARKERS, *ci_scope._CI_PROVIDER_MARKERS}
    runner = {"PATH": "/usr/bin", "HOME": "/home/dev", **dict.fromkeys(markers, "true")}

    developer, ci = without_ci(runner), without_ci(runner, ci=True)

    assert not [marker for marker in markers if marker in developer], developer
    assert developer["PATH"] == "/usr/bin" and developer["HOME"] == "/home/dev"
    assert not is_ci(developer) and not ci_or_e2e_run({**developer, "APM_E2E_TESTS": ""})
    assert is_ci(ci) and ci["CI"] == "true"
    assert [key for key in ci if key in markers] == ["CI"], ci
