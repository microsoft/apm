"""A batch ``--dev --skill '*'`` install never saves a section move of a package it refuses.

Under ``GITHUB_HOST`` apm.yml declares ``Acme/skills`` in dependencies and ``acme/skills``
in devDependencies. One batch asks for both ``Acme/skills`` (the reset) and a valid
``acme/other``. Whatever the outcome, ``Acme/skills`` stays in dependencies and
``acme/skills`` in devDependencies; a nonzero exit leaves apm.yml byte-equal.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import load_yaml
from tests.integration.test_registry_skill_pin_lifecycle import _GHES, _casing_world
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

_DECLARED = {
    "dependencies": {"apm": [{"git": "Acme/skills", "ref": "1.0.0"}]},
    "devDependencies": {"apm": [{"git": "acme/skills", "ref": "1.0.0"}]},
}


def _sections(manifest: dict) -> dict[str, list[str]]:
    """Each section's declared git spellings, in order."""
    return {
        section: [
            entry["git"] if isinstance(entry, dict) else str(entry)
            for entry in (manifest.get(section) or {}).get("apm", [])
        ]
        for section in ("dependencies", "devDependencies")
    }


def test_a_refused_reset_never_saves_its_section_move(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _casing_world(tmp_path, apm_binary_path, registries=True, sections=dict(_DECLARED))
    other = [
        ("apm.yml", "name: other\nversion: 1.0.0\ndescription: other\n"),
        ("skills/delta/SKILL.md", "---\nname: delta\ndescription: delta\n---\ndelta\n"),
    ]
    world.gateway.registry.seed("acme/other", "1.0.0", flat_registry_archive(other))
    manifest_path = world.project / "apm.yml"
    before = manifest_path.read_bytes()

    with world.serve(registries=True, GITHUB_HOST=_GHES):
        result = world.attempt(
            "install",
            "--policy",
            str(world.policy),
            "--dev",
            "Acme/skills#1.0.0",
            "acme/other#1.0.0",
            "--skill",
            "*",
        )

    output = f"{result.stdout}\n{result.stderr}"
    after = manifest_path.read_bytes()
    sections = _sections(load_yaml(manifest_path))
    print(f"SECTION-MOVE rc={result.returncode} sections={sections}")
    assert output.isascii(), output
    assert "Acme/skills" in sections["dependencies"], (sections, output)
    assert "Acme/skills" not in sections["devDependencies"], (sections, output)
    assert sections["devDependencies"].count("acme/skills") == 1, (sections, output)
    pytest.fail(
        f"SECTION-MOVE-RESULT rc={result.returncode} sections={sections} "
        f"bytes_equal={after == before} before={before!r} after={after!r} output={output!r}"
    )
