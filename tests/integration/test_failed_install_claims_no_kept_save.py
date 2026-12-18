"""A failed ``apm install <pkg>`` that never wrote apm.yml claims no kept save (#6342 step R).

An install journals apm.yml before it validates the package or parses the file;
when it fails before writing apm.yml, the bytes on disk are still the ones it
found, so there is no save of the user's to keep and nothing to say about one.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.utils.apm_launcher import apm_command
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.windows_compat,
    pytest.mark.promise("P-INV-I7", "P-INV-I9"),
]


@pytest.mark.parametrize(
    "manifest",
    (
        "name: app\nversion: 1.0.0\ntargets: [claude]\n",
        "name: app\nname: dup\nversion: 1.0.0\n",
    ),
    ids=["valid-apm-yml", "duplicate-key-apm-yml"],
)
def test_a_failed_install_that_never_wrote_apm_yml_claims_no_kept_save(
    tmp_path: Path, manifest: str
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=os.environ)
    project = isolated.work_root / "app"
    project.mkdir(parents=True)
    (project / "apm.yml").write_text(manifest, encoding="ascii")
    before = (project / "apm.yml").read_bytes()

    failed = ApmLifecycleRunner(apm_command()).run(
        ("install", "--no-policy", "./does-not-exist"),
        scenario_id="failed-install-no-write",
        cwd=project,
        env=isolated.subprocess_env(),
    )

    output = " ".join((failed.stdout + failed.stderr).split())
    assert "does-not-exist" in output or "twice" in output, output
    assert "your save was kept" not in output, output
    assert "changed while this command ran" not in output, output
    assert (project / "apm.yml").read_bytes() == before, output
