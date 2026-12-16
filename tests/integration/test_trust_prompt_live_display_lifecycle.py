"""The executable trust question is visible during ``apm install`` (#6802).

PROMISE: P-INV-I7 -- nothing is skipped silently: when an install reaches the
trust gate in an interactive terminal, the question ``Trust <package>? [y/N]``
stays on screen until it is answered (the live progress display is paused,
not repainted over it), the install then completes, a "yes" deploys the
approved hook in the same run with the definition the approval pins, and a
"no" parks it (source: docs/src/content/docs/guides/approve-executables.md).
CELL: OP=install SRC=git PRIM=hook GATE=interactive-prompt TGT=claude SCOPE=project
"""

from __future__ import annotations

import hashlib
import json
import os
import pty
import select
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7"),
]

_HOOK = '{"hooks":{"PreToolUse":[{"matcher":"Bash","hooks":[{"type":"command","command":"echo guard"}]}]}}\n'
_QUESTION = b"[y/N]"
_HOLD_S = 3.0  # the question stays up this long before it is answered
_CURSOR_UP = b"\x1b[1A"  # a live-display repaint moves the cursor up over the question


@dataclass(frozen=True)
class _Run:
    code: int
    held: bytes  # everything printed between the question and the answer
    output: bytes


def _world(tmp_path: Path) -> tuple[Path, dict[str, str], bytes]:
    """A project depending on ``acme/hooky#v1.0.0``, a git package with one hook."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    for name in ("CI", "APM_NON_INTERACTIVE", "APM_PROGRESS", "GITHUB_ACTIONS"):
        env.pop(name, None)
    env.update({"TERM": "xterm-256color", "COLUMNS": "120", "LINES": "40"})

    package = LocalPackageFactory(isolated.package_root).create("hooky", version="1.0.0")
    hooks = package.root / ".apm" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    (hooks / "guard.json").write_bytes(_HOOK.encode("ascii"))
    repositories = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    repository = repositories.create("hooky", source_tree=package.root)
    repositories.tag(repository, "v1.0.0", repositories.commit(repository, message="hooky 1.0.0"))
    env = repositories.url_rewrite_subprocess_env_many(
        ((repository, "https://github.com/acme/hooky"),)
    )

    project = isolated.work_root / "project"
    (project / ".claude").mkdir(parents=True)
    dump_yaml(
        {
            "name": "project",
            "version": "1.0.0",
            "targets": ["claude"],
            # The trust gate is opt-in: an executables block turns it on.
            "executables": {"allow": {}},
            "dependencies": {"apm": ["acme/hooky#v1.0.0"]},
        },
        project / "apm.yml",
    )
    return project, env, _HOOK.encode("ascii")


def _install_answering(binary: Path, project: Path, env: dict[str, str], answer: bytes) -> _Run:
    """``apm install`` on a pseudo-terminal; answer the trust question after a hold."""
    controller, worker = pty.openpty()
    proc = subprocess.Popen(
        (str(binary), "install"),
        cwd=project,
        env=env,
        stdin=worker,
        stdout=worker,
        stderr=worker,
        close_fds=True,
    )
    os.close(worker)
    output, held = bytearray(), None
    asked_at = answered_at = None
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        ready, _, _ = select.select([controller], [], [], 0.1)
        if ready:
            try:
                chunk = os.read(controller, 65536)
            except OSError:
                break
            if not chunk:
                break
            output += chunk
        if asked_at is None and _QUESTION in output:
            asked_at, start = time.monotonic(), output.index(_QUESTION) + len(_QUESTION)
        if asked_at is not None and answered_at is None and time.monotonic() - asked_at >= _HOLD_S:
            held = bytes(output[start:])
            os.write(controller, answer)
            answered_at = time.monotonic()
        if not ready and proc.poll() is not None:
            break
    if proc.poll() is None:
        proc.kill()
    os.close(controller)
    assert asked_at is not None, output.decode("utf-8", "replace")
    return _Run(proc.wait(timeout=30), held or b"", bytes(output))


def _deployed_hook_commands(project: Path) -> list[str]:
    settings = project / ".claude" / "settings.json"
    if not settings.is_file():
        return []
    data = json.loads(settings.read_text(encoding="utf-8"))
    return [
        hook["command"]
        for entries in data.get("hooks", {}).values()
        for entry in entries
        for hook in entry.get("hooks", [])
    ]


def test_a_yes_keeps_the_question_visible_and_deploys_the_approved_hook(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project, env, hook_bytes = _world(tmp_path)

    run = _install_answering(apm_binary_path, project, env, b"y\n")

    assert run.held.count(_CURSOR_UP) == 0, run.held  # nothing repainted over the question
    assert b"integrate" not in run.held, run.held
    assert run.code == 0, run.output.decode("utf-8", "replace")
    config = json.loads((Path(env["APM_HOME"]) / "config.json").read_text(encoding="utf-8"))
    pinned = config["executables"]["allow"]["acme/hooky"]["hooks"][".apm/hooks/guard.json"]
    assert pinned == "sha256:" + hashlib.sha256(hook_bytes).hexdigest()
    # Deployed in the same run, not on the next install.
    assert _deployed_hook_commands(project) == ["echo guard"], run.output.decode()


def test_a_no_keeps_the_question_visible_and_parks_the_hook(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project, env, _ = _world(tmp_path)

    run = _install_answering(apm_binary_path, project, env, b"n\n")

    assert run.held.count(_CURSOR_UP) == 0, run.held
    assert b"integrate" not in run.held, run.held
    assert run.code == 0, run.output.decode("utf-8", "replace")
    assert _deployed_hook_commands(project) == []
    assert b"left parked" in run.output
