"""A GitLab namespace served flattened from cache keys its local ancestor (#6475).

Component cell: GitLab ancestry discovery reads the project's origin remote
through ``git``, then serves every namespace from a pre-warmed policy cache.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from apm_cli.policy import discovery, opened_files
from apm_cli.policy.parser import load_policy

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-replay.equals_full_run")]

_ALLOW = "name: {name}\nversion: 1.0.0\nenforcement: block\n"


def test_a_prewarmed_gitlab_namespace_keys_its_local_files_into_the_ancestry_cache(
    monkeypatch, tmp_path
) -> None:
    """A namespace served flattened from cache still keys its local ancestor (#6475).

    GitLab discovery reads each namespace cache before the chain walk, so a
    namespace's local files must still key the composed ancestry entry: an
    edit to that local ancestor re-resolves the chain, not stale rules.
    """
    monkeypatch.setenv("APM_CACHE_DIR", str(tmp_path / "cache"))
    project = tmp_path / "project"
    project.mkdir()
    for args in (
        ("init", "-q"),
        ("remote", "add", "origin", "https://gitlab.com/acme/team-x/app.git"),
    ):
        subprocess.run(["git", *args], cwd=project, check=True)
    local = tmp_path / "org-base.yml"
    local.write_text(_ALLOW.format(name="org-base"), encoding="utf-8")
    # Both namespaces are pre-warmed; the top one is flattened from a local file.
    discovery._write_cache(
        "gitlab.com/acme/apm-policy",
        load_policy(_ALLOW.format(name="acme"))[0],
        project,
        local_files={str(local.absolute()): opened_files.content_identity(local)},
    )
    discovery._write_cache(
        "gitlab.com/acme/team-x/apm-policy", load_policy(_ALLOW.format(name="team"))[0], project
    )

    result = discovery._discover_one_with_chain(
        project, None, None, no_cache=False, cache_only=False
    )
    assert result.found, result.error
    ancestry_ref = "gitlab.com/acme/team-x/apm-policy#ancestry"
    meta = discovery._get_cache_dir(project) / f"{discovery._cache_key(ancestry_ref)}.meta.json"
    # The composed entry on disk keys the namespace's local ancestor by content.
    assert json.loads(meta.read_text(encoding="utf-8"))["local_files"] == {
        str(local.absolute()): opened_files.content_identity(local)
    }
    assert discovery._read_cache_entry(ancestry_ref, project) is not None

    local.write_text(_ALLOW.format(name="org-base-edited"), encoding="utf-8")

    assert discovery._read_cache_entry(ancestry_ref, project) is None
