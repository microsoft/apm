"""The policy preflight resolves registries only for a registry_source.require policy (#5779).

PROMISE: P-INV-I7 -- an MCP preflight whose caller passes no registry map
reads the project's registries (apm.yml plus apm config) only when the
policy requires a registry; any other policy pays no extra manifest read.
"""

from __future__ import annotations

import pathlib
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from apm_cli.policy.discovery import PolicyFetchResult
from apm_cli.policy.install_preflight import run_policy_preflight
from apm_cli.policy.schema import ApmPolicy, RegistrySourcePolicy

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]


@pytest.mark.parametrize(("require", "probes"), [((), 1), (("corp",), 2)])
def test_manifest_is_read_for_registries_only_under_require(
    monkeypatch: pytest.MonkeyPatch, require: tuple[str, ...], probes: int
) -> None:
    """One apm.yml probe is the fetch-failure default; a second only under require."""
    root = Path("/nonexistent-apm-preflight/project")
    manifest = str(root / "apm.yml")
    seen: list[str] = []
    is_file = pathlib.Path.is_file

    def counting_is_file(self: Path, *args: object, **kwargs: object) -> bool:
        seen.append(str(self))
        return is_file(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "is_file", counting_is_file)
    policy = ApmPolicy(enforcement="warn", registry_source=RegistrySourcePolicy(require=require))
    fetch = PolicyFetchResult(policy=policy, source="org:t/.github", outcome="found")

    run_policy_preflight(
        project_root=root, apm_deps=[], mcp_deps=[], logger=MagicMock(), fetch_result=fetch
    )

    assert seen.count(manifest) == probes, seen


_PARITY_PROBE = """
import json, sys
from pathlib import Path
from apm_cli.deps.registry.config_loader import manifest_effective_registries
from apm_cli.models.apm_package import APMPackage
manifest = Path(sys.argv[1])
print(json.dumps([manifest_effective_registries(manifest), APMPackage.from_apm_yml(manifest).registries]))
"""


@pytest.mark.parametrize(
    ("project", "config"),
    [
        ({"corp": "https://project.example/apm"}, {}),
        ({}, {"corp": "https://config.example/apm"}),
        ({"corp": "https://project.example/apm"}, {"corp": "https://config.example/apm"}),
    ],
    ids=["apm-yml-only", "config-only", "both-conflicting"],
)
def test_the_mcp_registry_map_is_the_package_pipeline_map(
    tmp_path: Path, project: dict[str, str], config: dict[str, str]
) -> None:
    """#5779: the owner resolves the registries exactly as the package path loads them.

    No credential is part of the map: a token in the environment never appears in it.
    """
    import json
    import os
    import subprocess
    import sys

    home = tmp_path / "home" / ".apm"
    home.mkdir(parents=True)
    (home / "config.json").write_text(
        json.dumps(
            {
                "experimental": {"registries": True},
                "registries": {name: {"url": url} for name, url in config.items()},
            }
        ),
        encoding="utf-8",
    )
    manifest = tmp_path / "project" / "apm.yml"
    manifest.parent.mkdir()
    lines = ["name: p", "version: 1.0.0"]
    if project:
        lines.append("registries:")
        lines += [f"  {name}:\n    url: {url}" for name, url in project.items()]
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    secret = "PARITYSECRET0TOKEN"
    env = {
        **os.environ,
        "HOME": str(tmp_path / "home"),
        "APM_HOME": str(home),
        "APM_REGISTRY_TOKEN_CORP": secret,
    }

    out = subprocess.run(
        [sys.executable, "-c", _PARITY_PROBE, str(manifest)],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    ).stdout
    owner, package = json.loads(out)

    assert owner == package
    assert owner == {**config, **project}
    assert secret not in out
