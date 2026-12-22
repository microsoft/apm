"""APMLifecycle: a converged install of a declared local bundle writes nothing (#7602).

PROMISE: P-INV-I2 -- repeating a converged ``apm install --no-frozen`` changes no byte
and no modification time, a local bundle path declared in apm.yml included (source:
issue #7602).
CELL: OP=install(x2) SRC=local-bundle(declared path) PRIM=skill SCOPE=project
TGT=claude LOCK=present POLICY=enforcing(block) | control: the bundle re-packed with a change
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I2"),
]


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _stamps(root: Path) -> dict[str, tuple[bytes, int]]:
    """relpath -> (bytes, mtime_ns) of every file under *root*."""
    return {
        path.relative_to(root).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def test_a_converged_declared_bundle_install_rewrites_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    policy = isolated.work_root / "org-policy.yml"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(
        "name: org-policy\nversion: 1.0.0\nenforcement: block\n"
        "dependencies:\n  deny: ['blocked-org/**']\n",
        encoding="utf-8",
    )
    env = isolated.subprocess_env(overrides={"APM_POLICY_SOURCE": str(policy)})
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(cwd: Path, *args: str) -> CommandResult:
        result = runner.run(args, cwd=cwd, env=env)
        for stream in (result.stdout, result.stderr):
            assert stream.isascii(), _evidence(result)
        assert result.returncode == 0, _evidence(result)
        return result

    source = isolated.work_root / "src"
    skill = source / ".apm" / "skills" / "s" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: s\ndescription: d\n---\nOne.\n", encoding="utf-8")
    (source / "apm.yml").write_text(
        "name: nb\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
        encoding="utf-8",
    )

    def pack() -> Path:
        apm(source, "pack", "--format", "claude-plugin", "-o", str(source / "dist"))
        (bundle,) = sorted((source / "dist").iterdir())
        return bundle

    bundle = pack()
    project = isolated.work_root / "project"
    (project / ".claude").mkdir(parents=True)
    (project / "apm.yml").write_text(
        "name: c\nversion: 1.0.0\ntargets: [claude]\n"
        f"dependencies:\n  apm:\n    - path: {bundle.as_posix()}\n",
        encoding="utf-8",
    )
    apm(project, "install", "--no-frozen")
    # The bundle's apm_modules image and its deployed files; the native plugin root
    # too where the bundle is parked there.
    candidates = (".agents/plugins", "apm_modules/_local", ".claude")
    watched = tuple(project / rel for rel in candidates if (project / rel).is_dir())
    assert project / "apm_modules" / "_local" in watched, sorted(
        p.relative_to(project).as_posix() for p in project.rglob("*")
    )
    lock = (project / "apm.lock.yaml").read_bytes()
    before = {root: _stamps(root) for root in watched}

    # WHEN: the converged install runs again.
    repeat = apm(project, "install", "--no-frozen")

    # THEN: no file under the bundle's plugin root or its apm_modules image is rewritten.
    for root in watched:
        assert _stamps(root) == before[root], (root, _evidence(repeat))
    assert (project / "apm.lock.yaml").read_bytes() == lock, _evidence(repeat)

    # Control: a re-packed bundle with a change is still redeployed.
    skill.write_text("---\nname: s\ndescription: d\n---\nTwo.\n", encoding="utf-8")
    shutil.rmtree(source / "dist")
    pack()
    changed = apm(project, "install", "--no-frozen")
    deployed = [p for root in watched for p in root.rglob("SKILL.md") if p.is_file()]
    assert deployed, _evidence(changed)
    assert all("Two." in p.read_text(encoding="utf-8") for p in deployed), _evidence(changed)
