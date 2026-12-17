"""A Codex agent's derived description skips leading comments and fences (#6792).

PROMISE: P-INV-I7 -- nothing is skipped silently: a Codex agent that declares no
description gets its first heading, found past HTML comments and fenced code
blocks and kept whole, else its name; a heading below a leading comment or
fence is no longer lost (source: docs/src/content/docs/reference/targets-matrix.md).
CELL: OP=install SRC=bundle PRIM=agent TARGET=codex SCOPE=project
"""

from __future__ import annotations

import hashlib
import json
import tomllib
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.lifecycle import driver
from tests.lifecycle.world import World

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I7")]


def _bundle(root: Path, agent: str) -> Path:
    """A packed plugin bundle whose only primitive is ``agents/reviewer.md``."""
    bundle = root / "r6792-codex-bundle"
    (bundle / "agents").mkdir(parents=True)
    (bundle / "plugin.json").write_text(json.dumps({"id": "t-codex", "name": "T"}), "ascii")
    (bundle / "agents" / "reviewer.md").write_bytes(agent.encode("ascii"))
    digest = hashlib.sha256(agent.encode("ascii")).hexdigest()
    lock = {
        "pack": {
            "format": "plugin",
            "target": "all",
            "bundle_files": {"agents/reviewer.md": digest},
        },
        "dependencies": [
            {
                "repo_url": "owner/t-codex",
                "resolved_commit": "abc123",
                "deployed_files": ["agents/reviewer.md"],
                "deployed_file_hashes": {"agents/reviewer.md": digest},
            }
        ],
    }
    dump_yaml(lock, bundle / "apm.lock.yaml")
    return bundle


@pytest.mark.parametrize(
    ("agent", "description"),
    [
        ("<!-- markdownlint-disable MD041 -->\n# Code Reviewer\n\nReview.\n", "Code Reviewer"),
        ("```text\nsample\n```\n# Code Reviewer\n\nReview.\n", "Code Reviewer"),
        ("# 1. Code review\n\nReview.\n", "1. Code review"),
    ],
    ids=["heading-below-html-comment", "heading-below-code-fence", "numbered-heading-whole"],
)
def test_a_codex_agent_description_comes_from_its_first_heading(
    lifecycle_world: World, agent: str, description: str
) -> None:
    bundle = _bundle(lifecycle_world.root, agent)

    result = driver.run(lifecycle_world, ["install", str(bundle), "--target", "codex"])

    assert result.returncode == 0, result.stdout + result.stderr
    deployed = lifecycle_world.project / ".codex" / "agents" / "reviewer.toml"
    agent_toml = tomllib.loads(deployed.read_text(encoding="utf-8"))
    assert agent_toml["description"] == description
