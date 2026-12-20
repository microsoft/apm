"""A packed Claude plugin the declared route installs keeps the bundle route's admission (#6823).

`apm install <bundle>` sends a bundle that needs a plugin root to the declared route.
That route must still refuse, before the bundle is declared or anything is written,
what `apm install <bundle>` refused on 1.0.0: a bundle edited after it was packed
(``pack.bundle_files``), and one whose embedded lock records a package the org
``dependencies.deny`` list blocks.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._claude_plugin_bundle_kit import (
    _PLUGIN,
    _evidence,
    _registered,
    _Scope,
    _World,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_SCOPES = pytest.mark.parametrize("scope_name", ["project", "user"])


def _unchanged(scope: _Scope, manifest: bytes | None, result) -> None:
    """Nothing was declared, copied or registered."""
    after = scope.manifest.read_bytes() if scope.manifest.is_file() else None
    assert after == manifest, _evidence(result)
    assert _registered(scope.settings) is None, _evidence(result)
    assert not (scope.root / ".agents" / "plugins" / _PLUGIN).exists(), _evidence(result)


@_SCOPES
def test_a_bundle_recording_a_denied_package_is_refused_before_it_is_declared(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """Copilot #7186 bundle_route.py:35: the packages a bundle records meet org
    ``dependencies.deny`` on the declared route as on the local-bundle route."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, _key = scope.world.pack()
    lock_path = bundle / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    lock.setdefault("dependencies", []).append(
        {"repo_url": "owner/denied-package", "resolved_commit": "abc123"}
    )
    dump_yaml(lock, lock_path)
    policy = tmp_path / "org-policy.yml"
    policy.write_text(
        "name: org\nversion: 1.0.0\nenforcement: block\ndependencies:\n  deny:\n    - owner/*\n",
        encoding="utf-8",
    )
    if scope.user:  # user scope reads the configured policy source only
        configured = scope.apm("config", "set", "policy-source", str(policy))
        assert configured.returncode == 0, _evidence(configured)
    else:
        scope.world.env["APM_POLICY_SOURCE"] = str(policy)
    manifest = scope.manifest.read_bytes() if scope.manifest.is_file() else None

    result = scope.apm("install", *scope.flags, "--target", "claude", str(bundle))

    assert result.returncode == 1, _evidence(result)
    assert "owner/denied-package" in result.stdout + result.stderr, _evidence(result)
    _unchanged(scope, manifest, result)


@_SCOPES
def test_a_bundle_edited_after_packing_is_refused_before_it_is_declared(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """Copilot #7186 bundle_route.py:36: a packed file that no longer matches
    ``pack.bundle_files`` refuses the install on the declared route too."""
    scope = _Scope(_World(tmp_path / "world", apm_binary_path), scope_name)
    bundle, _key = scope.world.pack()
    skill = bundle / "skills" / "s" / "SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8") + "Tampered.\n", encoding="utf-8")
    manifest = scope.manifest.read_bytes() if scope.manifest.is_file() else None

    result = scope.install(bundle)

    assert result.returncode == 1, _evidence(result)
    assert "integrity" in (result.stdout + result.stderr).lower(), _evidence(result)
    _unchanged(scope, manifest, result)


@pytest.mark.parametrize("form", ["folder", "archive"])
def test_a_bundle_named_without_a_leading_dot_installs_declared(
    tmp_path: Path, apm_binary_path: Path, form: str
) -> None:
    """Copilot #7186 install.py:1297: `build/x` is a local folder, never `owner/repo`,
    and a bare `x.zip` is a bundle archive, never a single-file primitive."""
    import shutil
    import zipfile

    scope = _Scope(_World(tmp_path / "world", apm_binary_path), "project")
    bundle, _key = scope.world.pack()
    local = scope.root / "build" / bundle.name
    shutil.copytree(bundle, local)
    argument = f"build/{bundle.name}"
    if form == "archive":
        archive = scope.root / f"{bundle.name}.zip"
        with zipfile.ZipFile(archive, "w") as handle:
            for path in sorted(local.rglob("*")):
                handle.write(path, Path(bundle.name) / path.relative_to(local))
        argument = archive.name

    result = scope.apm("install", "--no-policy", "--target", "claude", argument)

    assert result.returncode == 0, _evidence(result)
    assert _registered(scope.settings) == (scope.root / ".agents" / "plugins" / _PLUGIN).resolve()
    assert f"./{argument}" in scope.manifest.read_text(encoding="utf-8"), _evidence(result)
