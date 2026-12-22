"""``apm install owner/repo#<version> --skill <name>`` through a default registry.

The skill pin is saved as an object entry. It was saved as ``git:``, so the install
left the default registry and contacted the Git host instead.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration.test_registry_redirect_origin_lifecycle import (
    BASE,
    REGISTRY_HOST,
    RegistryGateway,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_github_https_fixture import openssl_executable
from tests.utils.local_package_registry import flat_registry_archive
from tests.utils.local_scripted_https_proxy import local_scripted_https_proxy

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-OWN-consumer-manifest-rewrite"),
    pytest.mark.requires_apm_binary,
    pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI required"),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX-only fixture"),
]

_PACKAGE = "acme/skills"


def test_skill_pins_install_from_the_default_registry(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A new pin, an added pin and a frozen replay all resolve from the registry."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "pin", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    gateway = RegistryGateway()
    files = [("apm.yml", "name: skills\nversion: 1.0.0\ndescription: fixture\n")]
    for name in ("alpha", "beta", "gamma"):
        body = f"---\nname: {name}\ndescription: {name}\n---\n{name}\n"
        files.append((f"skills/{name}/SKILL.md", body))
    gateway.registry.seed(_PACKAGE, "1.0.0", flat_registry_archive(files))
    project = isolated.work_root / "consumer"
    project.mkdir()
    dump_yaml(
        {
            "name": "consumer",
            "version": "0.0.0",
            "targets": ["claude"],
            "registries": {
                "fixture": {"url": f"https://{REGISTRY_HOST}{BASE}"},
                "default": "fixture",
            },
            "dependencies": {"apm": []},
        },
        project / "apm.yml",
    )

    with local_scripted_https_proxy(
        isolated.root / "tls", {REGISTRY_HOST: gateway.handle}
    ) as proxy:
        env = proxy.child_environment(isolated.subprocess_env())
        env["APM_NON_INTERACTIVE"] = "1"

        def run(*args: str) -> None:
            result = runner.run(args, scenario_id="-".join(args[:1]), cwd=project, env=env)
            assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"

        run("experimental", "enable", "registries")
        run("install", "--no-policy", f"{_PACKAGE}#^1.0.0", "--skill", "alpha")
        run("install", "--no-policy", f"{_PACKAGE}#^1.0.0", "--skill", "beta")
        run("install", "--no-policy", "--frozen")

    assert load_yaml(project / "apm.yml")["dependencies"]["apm"] == [
        {"id": _PACKAGE, "version": "^1.0.0", "skills": ["alpha", "beta"]}
    ]
    locked = LockFile.read(project / "apm.lock.yaml").get_dependency(_PACKAGE)
    assert locked is not None
    assert locked.source == "registry"
    assert locked.skill_subset == ["alpha", "beta"]
    deployed = {path.name for path in (project / ".claude" / "skills").iterdir()}
    assert deployed == {"alpha", "beta"}
