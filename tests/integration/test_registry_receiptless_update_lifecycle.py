"""A receipt-less install updates committed skills of a registry dependency (#7034).

CI clones have no deployment receipts. #3625 lets an install adopt committed skill
files that hold exactly what the currently locked source renders, but only for Git
sources; a registry dependency was refused ("no trustworthy local deployment
baseline") on every version bump that changed a skill. The registry is the scripted
gateway from tests/integration/test_registry_redirect_origin_lifecycle.py.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.utils.yaml_io import dump_yaml
from tests.integration.test_registry_redirect_origin_lifecycle import (
    BASE,
    REGISTRY_HOST,
    RegistryGateway,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_github_https_fixture import openssl_executable
from tests.utils.local_package_registry import flat_registry_archive
from tests.utils.local_scripted_https_proxy import local_scripted_https_proxy

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned"),
    pytest.mark.requires_apm_binary,
    pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI required"),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX-only fixture"),
]

_PACKAGE = "acme/skills"
_REGISTRY = "fixture"
_SKILL = Path(".claude/skills/demo-skill/SKILL.md")
_STABLE = Path(".claude/skills/stable-skill/SKILL.md")
_INSTALL = ("install", "--no-policy")


def _skill(name: str, body: str) -> str:
    return f"---\nname: {name}\ndescription: {name}\n---\n{body}\n"


def _archive(version: str) -> bytes:
    return flat_registry_archive(
        [
            ("apm.yml", f"name: skills\nversion: {version}\ndescription: fixture\n"),
            (".apm/skills/demo-skill/SKILL.md", _skill("demo-skill", f"Demo {version}.")),
            (".apm/skills/stable-skill/SKILL.md", _skill("stable-skill", "Stable.")),
        ]
    )


def _default_archive(version: str) -> bytes:
    """acme/default: no content of its own, depends on acme/skills at the same version."""
    return flat_registry_archive(
        [
            (
                "apm.yml",
                f"name: default\nversion: {version}\ndescription: fixture\n"
                f"registries:\n  {_REGISTRY}:\n    url: https://{REGISTRY_HOST}{BASE}\n"
                f"  default: {_REGISTRY}\n"
                f"dependencies:\n  apm:\n    - {_PACKAGE}#{version}\n",
            ),
        ]
    )


class _Ci:
    """A consumer committed at 1.0.0, then a fresh CI clone with no receipts."""

    def __init__(self, tmp_path: Path, binary: Path, shape: str = "direct") -> None:
        self.shape = shape
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "ci", base_env=dict(os.environ))
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=180)
        self.gateway = RegistryGateway()
        for version in ("1.0.0", "2.0.0"):
            self.gateway.registry.seed(_PACKAGE, version, _archive(version))
            self.gateway.registry.seed("acme/default", version, _default_archive(version))
        self.project = self.isolated.work_root / "consumer"
        self.project.mkdir()

    def serve(self):
        return local_scripted_https_proxy(
            self.isolated.root / "tls", {REGISTRY_HOST: self.gateway.handle}
        )

    def manifest(self, version: str) -> None:
        # transitive: the consumer declares acme/default, which depends on acme/skills
        # through the default registry (the issue's shape).
        declared = _PACKAGE if self.shape == "direct" else "acme/default"
        dump_yaml(
            {
                "name": "consumer",
                "version": "0.0.0",
                "targets": ["claude"],
                "registries": {
                    _REGISTRY: {"url": f"https://{REGISTRY_HOST}{BASE}"},
                    "default": _REGISTRY,
                },
                "dependencies": {
                    "apm": [{"id": declared, "registry": _REGISTRY, "version": version}]
                },
            },
            self.project / "apm.yml",
        )

    def run(self, env: dict[str, str], *args: str, step: str) -> CommandResult:
        return self.runner.run(args, scenario_id=step, cwd=self.project, env=env)

    def fresh_clone(self) -> None:
        """What CI starts from: the committed tree; no apm_modules, receipts or cache."""
        shutil.rmtree(self.project / "apm_modules", ignore_errors=True)
        for receipts in self.isolated.root.rglob("deployment-receipts"):
            shutil.rmtree(receipts)
        shutil.rmtree(self.isolated.cache_root, ignore_errors=True)
        self.isolated.cache_root.mkdir()


def _text(result: CommandResult) -> str:
    return f"rc={result.returncode}\n{result.stdout}\n{result.stderr}"


def _bump(ci: _Ci, before_bump=None) -> CommandResult:
    """Install 1.0.0, go to a fresh receipt-less clone, run *before_bump*, install 2.0.0."""
    with ci.serve() as proxy:
        env = proxy.child_environment(ci.isolated.subprocess_env())
        env["APM_NON_INTERACTIVE"] = "1"
        enabled = ci.run(env, "experimental", "enable", "registries", step="enable")
        assert enabled.returncode == 0, _text(enabled)
        ci.manifest("1.0.0")
        first = ci.run(env, *_INSTALL, step="install-1.0.0")
        assert first.returncode == 0, _text(first)
        assert "Demo 1.0.0." in (ci.project / _SKILL).read_text(encoding="utf-8")
        locked = LockFile.read(ci.project / "apm.lock.yaml").get_dependency(_PACKAGE)
        assert locked is not None and locked.source == "registry", _text(first)
        ci.fresh_clone()
        if before_bump is not None:
            before_bump()
        ci.manifest("2.0.0")
        return ci.run(env, *_INSTALL, step="install-2.0.0")


_REFUSED = "no trustworthy local deployment baseline"


@pytest.mark.parametrize("shape", ["direct", "transitive"])
def test_a_receiptless_registry_bump_updates_the_committed_skill(
    tmp_path: Path, apm_binary_path: Path, shape: str
) -> None:
    """The committed skill holds exactly the locked 1.0.0 render: it is adopted and updated,
    whether the registry dependency is declared or a dependency's dependency."""
    ci = _Ci(tmp_path, apm_binary_path, shape)

    bumped = _bump(ci)

    assert bumped.returncode == 0, _text(bumped)
    assert _REFUSED not in _text(bumped)
    assert "Demo 2.0.0." in (ci.project / _SKILL).read_text(encoding="utf-8")
    assert (ci.project / _STABLE).read_text(encoding="utf-8") == _skill("stable-skill", "Stable.")


@pytest.mark.parametrize("shape", ["direct", "transitive"])
def test_control_an_edited_committed_skill_still_refuses(
    tmp_path: Path, apm_binary_path: Path, shape: str
) -> None:
    """Negative control: a committed file the user edited matches no render; it is kept."""
    ci = _Ci(tmp_path, apm_binary_path, shape)
    edited = _skill("demo-skill", "Demo 1.0.0, edited by the team.")

    bumped = _bump(ci, lambda: (ci.project / _SKILL).write_text(edited, encoding="utf-8"))

    assert bumped.returncode == 1, _text(bumped)
    assert _REFUSED in _text(bumped)
    assert (ci.project / _SKILL).read_text(encoding="utf-8") == edited


def test_a_substituted_locked_archive_is_no_baseline(tmp_path: Path, apm_binary_path: Path) -> None:
    """The registry now serves other bytes as 1.0.0 (same skill, extra file): the archive no
    longer hashes to the locked resolved_hash, so it renders no baseline and the bump refuses."""
    ci = _Ci(tmp_path, apm_binary_path)

    def substitute() -> None:
        ci.gateway.registry.seed(
            _PACKAGE,
            "1.0.0",
            flat_registry_archive(
                [
                    ("apm.yml", "name: skills\nversion: 1.0.0\ndescription: fixture\n"),
                    (".apm/skills/demo-skill/SKILL.md", _skill("demo-skill", "Demo 1.0.0.")),
                    (".apm/skills/stable-skill/SKILL.md", _skill("stable-skill", "Stable.")),
                    ("NOTICE", "substituted\n"),
                ]
            ),
        )

    bumped = _bump(ci, substitute)

    assert bumped.returncode == 1, _text(bumped)
    assert _REFUSED in _text(bumped)
    assert "Demo 1.0.0." in (ci.project / _SKILL).read_text(encoding="utf-8")
