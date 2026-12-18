"""The MCP policy gate resolves the package pipeline's registry map (#5779).

PROMISE: P-INV-I7 -- registry_source judges an MCP-only install against the
registries an install of the same manifest resolves (apm.yml plus apm config),
with no credential in the map.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I7")]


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
