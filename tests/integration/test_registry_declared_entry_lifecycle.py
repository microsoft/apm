"""A declared registry entry: what ``path:`` deploys, and repeating its install.

#7643: ``id:`` + ``path:`` names "a single file or sub-directory inside a published
package" (docs reference/registries.md), so only that path is deployed and a missing
path fails the install, as for the same ``path:`` on a ``git:`` entry.

#7646: with a default registry, ``apm install <pkg>`` for a package apm.yml already
declares with a version reports it as already declared and keeps the declaration
(docs reference/cli/install.md); ``--skill`` adds to the declared selection. A
package that is not declared still needs a version.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration.test_registry_skill_pin_lifecycle import (
    _casing_world,
    _git_source,
    _share_git_rewrites,
    _World,
)
from tests.utils.local_github_https_fixture import openssl_executable
from tests.utils.local_package_registry import flat_registry_archive

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-OWN-consumer-manifest-rewrite"),
    pytest.mark.requires_apm_binary,
    pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI required"),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX-only fixture"),
]

_SELECTION_PACKAGE = "acme/pkg"
_SELECTION_FILES = (
    ("apm.yml", "name: pkg\nversion: 1.0.0\ndescription: fixture\n"),
    (".apm/skills/alpha/SKILL.md", "---\nname: alpha\ndescription: a\n---\nalpha-body\n"),
    (".apm/skills/beta/SKILL.md", "---\nname: beta\ndescription: b\n---\nbeta-body\n"),
    (
        ".apm/instructions/i.instructions.md",
        "---\ndescription: i\napplyTo: '**'\n---\ninstruction-body\n",
    ),
)
_MARKERS = ("alpha-body", "beta-body", "instruction-body")


def _project_files(project: Path) -> dict[str, bytes]:
    """Every project file APM can deploy to, by relative path (no apm_modules)."""
    return {
        path.relative_to(project).as_posix(): path.read_bytes()
        for path in sorted(project.rglob("*"))
        if path.is_file() and "apm_modules" not in path.relative_to(project).parts
    }


def _deployed_markers(files: dict[str, bytes]) -> set[str]:
    """Which package bodies reached a deployed (non-manifest, non-lock) file."""
    deployed = {k: v for k, v in files.items() if k not in ("apm.yml", "apm.lock.yaml")}
    return {m for m in _MARKERS if any(m.encode() in body for body in deployed.values())}


@pytest.mark.parametrize(
    ("selected", "expected"),
    [
        (".apm/skills/alpha", {"alpha-body"}),
        (".apm/instructions/i.instructions.md", {"instruction-body"}),
        (".apm/instructions/missing.instructions.md", None),
    ],
    ids=["directory", "file", "missing-file"],
)
def test_a_registry_path_entry_deploys_only_the_selected_path(
    tmp_path: Path, apm_binary_path: Path, selected: str, expected: set[str] | None
) -> None:
    """#7643: exit 0 deploys only *selected*; a missing path exits non-zero and
    leaves the project byte-equal."""
    world = _World(tmp_path, apm_binary_path, "acme/unused")
    world.gateway.registry.seed(
        _SELECTION_PACKAGE, "1.0.0", flat_registry_archive(_SELECTION_FILES)
    )
    manifest = load_yaml(world.project / "apm.yml")
    manifest["dependencies"]["apm"] = [
        {"id": _SELECTION_PACKAGE, "version": "1.0.0", "path": selected}
    ]
    dump_yaml(manifest, world.project / "apm.yml")
    before = _project_files(world.project)

    with world.serve():
        result = world.attempt("install", "--policy", str(world.policy))
    after = _project_files(world.project)
    output = f"{result.stdout}\n{result.stderr}"
    evidence = f"rc={result.returncode} deployed={sorted(_deployed_markers(after))}\n{output}"

    assert output.isascii(), evidence
    if expected is None:
        assert result.returncode != 0, evidence
        assert after == before, evidence
    else:
        assert result.returncode == 0, evidence
        assert _deployed_markers(after) == expected, evidence
        assert (world.project / "apm.lock.yaml").exists(), evidence
        assert selected in (world.project / "apm.lock.yaml").read_text(encoding="utf-8"), evidence


_DECLARED_FORMS = {
    "id": {"id": "acme/skills", "version": "1.0.0", "skills": ["alpha"]},
    "string": "acme/skills#1.0.0",
    "git": {"git": "acme/skills", "ref": "1.0.0", "skills": ["alpha"]},
}


@pytest.mark.parametrize("form", sorted(_DECLARED_FORMS))
@pytest.mark.parametrize("skill", [None, "beta"], ids=["plain", "skill-beta"])
def test_installing_a_declared_package_by_name_keeps_its_declaration(
    tmp_path: Path, apm_binary_path: Path, form: str, skill: str | None
) -> None:
    """#7646: with a default registry, ``apm install acme/skills`` (no version) for a
    declared package exits 0. Plain keeps apm.yml byte-equal; ``--skill beta`` adds
    beta to the one declared entry and deploys it."""
    declared = _DECLARED_FORMS[form]
    world = _casing_world(
        tmp_path, apm_binary_path, registries=True, sections={"dependencies": {"apm": [declared]}}
    )
    request = ("acme/skills",) + (("--skill", skill) if skill else ())

    with world.serve():
        converge = world.attempt("install", "--policy", str(world.policy))
        manifest_before = (world.project / "apm.yml").read_bytes()
        result = world.attempt("install", "--policy", str(world.policy), *request)
    output = f"{result.stdout}\n{result.stderr}"
    entries = load_yaml(world.project / "apm.yml")["dependencies"]["apm"]
    deployed = {p.name for p in (world.project / ".claude" / "skills").iterdir()}
    evidence = f"rc={result.returncode} entries={entries} deployed={sorted(deployed)}\n{output}"

    assert converge.returncode == 0, converge.stdout + converge.stderr
    assert output.isascii(), evidence
    assert result.returncode == 0, evidence
    assert len(entries) == 1, evidence
    if skill is None:
        assert (world.project / "apm.yml").read_bytes() == manifest_before, evidence
    else:
        assert "beta" in deployed, evidence
        assert "beta" in (world.project / "apm.lock.yaml").read_text(encoding="utf-8"), evidence


def test_control_an_undeclared_package_still_needs_a_version(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7646 control: a package apm.yml does not declare still needs ``#<version>``
    under a default registry; the refusal leaves apm.yml byte-equal."""
    world = _World(tmp_path, apm_binary_path, "acme/skills")
    _git_source(world, "acme", "skills")
    _share_git_rewrites(world)
    manifest_before = (world.project / "apm.yml").read_bytes()

    with world.serve():
        result = world.attempt("install", "--policy", str(world.policy), "acme/skills")
    output = f"{result.stdout}\n{result.stderr}"

    assert result.returncode != 0, output
    assert "version selector required" in output, output
    assert (world.project / "apm.yml").read_bytes() == manifest_before, output
