"""A frozen install recomputes each local entry's anchor and fails closed on a mismatch.

OpenAPM req-mf-016 (h), amendment 0.1.93 (#7048): ``apm install --frozen``
recomputes a local lock entry's ``anchored_local_path`` from its ``local_path``
and its ``declaring_parent``'s source directory (the project root without one).
When the anchor cannot be recomputed, or differs from the recorded one, the
install fails closed: non-zero exit, the entry named, nothing written.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.lens.ci_scope import CI_ENV_VARS
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshot
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-SPEC-amendment-0193-local-path-trust"),
]

_ENTRY = "local:packages/shared"
_PARENT = "declaring_parent: ./packages/team-kit"
_INSTRUCTION = '---\napplyTo: "**"\n---\n{body}\n'


def _evidence(result: CommandResult) -> str:
    return f"exit={result.returncode}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


def _package(root: Path, name: str, deps: str = "") -> None:
    (root / ".apm" / "instructions").mkdir(parents=True)
    (root / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\n{deps}", encoding="utf-8")
    (root / ".apm" / "instructions" / f"{name}.instructions.md").write_text(
        _INSTRUCTION.format(body=name), encoding="utf-8"
    )


@pytest.mark.parametrize(
    ("edit", "refused"),
    [
        ("", None),
        ("stale-declaring-parent", None),
        (
            "declaring-parent-elsewhere",
            "recomputes to tools/shared, but apm.lock.yaml records anchored_local_path",
        ),
    ],
    ids=["matching-anchor", "stale-declaring-parent", "declaring-parent-elsewhere"],
)
def test_a_frozen_install_recomputes_each_local_anchor_and_fails_closed(
    tmp_path: Path, apm_binary_path: Path, edit: str, refused: str | None
) -> None:
    """req-mf-016 (h): a team kit declares ``../shared``; the lock records its anchor
    ``packages/shared`` under ``declaring_parent ./packages/team-kit``. A lock whose
    declaring parent names another local package (``./tools/other-kit``, so the anchor
    recomputes to ``tools/shared``) refuses with the entry named and nothing written.
    The matching lock installs as before, and so does one whose declaring_parent names a
    row a 1.0.0 prune removed: its resolved_by chain still anchors it."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    for name in CI_ENV_VARS:
        env.pop(name, None)
    env.update(APM_NON_INTERACTIVE="1", COLUMNS="200")
    project = isolated.work_root / "proj"
    _package(
        project / "packages" / "team-kit", "team-kit", "dependencies:\n  apm:\n    - ../shared\n"
    )
    _package(project / "packages" / "shared", "shared")
    _package(project / "tools" / "other-kit", "other-kit")
    (project / "apm.yml").write_text(
        "name: root\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - ./packages/team-kit\n    - ./tools/other-kit\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q"], cwd=project, env=env, check=True)
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str) -> CommandResult:
        return runner.run(args, cwd=project, env=env, scenario_id=" ".join(args))

    installed = apm("install", "--no-policy")
    assert installed.returncode == 0, _evidence(installed)
    lock = project / "apm.lock.yaml"
    text = lock.read_text(encoding="utf-8")
    assert _PARENT in text and "anchored_local_path: packages/shared" in text, text
    if edit == "stale-declaring-parent":
        text = text.replace(_PARENT, "declaring_parent: ./packages/ghost")
    elif edit == "declaring-parent-elsewhere":
        text = text.replace(_PARENT, "declaring_parent: ./tools/other-kit")
    lock.write_text(text, encoding="utf-8")
    before = ArtifactSnapshot.capture(project)

    frozen = apm("install", "--frozen", "--no-policy")

    out = " ".join((frozen.stdout + frozen.stderr).split())
    if refused is None:
        assert frozen.returncode == 0, _evidence(frozen)
        assert "anchors differ" not in out, _evidence(frozen)
        return
    assert frozen.returncode == 1, _evidence(frozen)
    assert "--frozen: local dependency anchors differ from apm.lock.yaml." in out, out
    assert f"{_ENTRY}: " in out and refused in out, out
    changed = before.diff(ArtifactSnapshot.capture(project))
    assert not (changed.added or changed.removed or changed.changed), changed
