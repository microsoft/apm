"""An answered prompt during ``apm install`` exits 0 under the shipped ``apm`` (#6802).

PROMISE: P-INV-I8 -- the documented exit contract holds: an interactive install
that completes exits 0 after the user answers a question (here the executable
trust question), with no traceback, while the shipped entrypoint records the
run's output. Click probes a stream with ``write(b"")`` before a prompt; the
output recorder must never fail on it (source:
docs/src/content/docs/consumer/approve-executables.mdx).
CELL: OP=install SRC=git PRIM=hook GATE=interactive-prompt TGT=claude SCOPE=project
"""

from __future__ import annotations

import os
import select
import subprocess
import time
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
    pytest.mark.promise("P-INV-I8"),
]

pty = pytest.importorskip("pty")  # no pseudo-terminals on Windows

_HOOK = b'{"hooks":{"PreToolUse":[{"command":"echo guard","matcher":"Bash"}]}}\n'


def _world(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """A project whose git dependency ships one hook behind the trust gate."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "isolated", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    # As for a user at a terminal: no CI marker and no CA directory, so the
    # shipped entrypoint records the install's output.
    for name in ("CI", "APM_NON_INTERACTIVE", "APM_PROGRESS", "GITHUB_ACTIONS", "SSL_CERT_DIR"):
        env.pop(name, None)
    env.update({"TERM": "xterm-256color", "COLUMNS": "120", "LINES": "40"})

    package = LocalPackageFactory(isolated.package_root).create("hooky", version="1.0.0")
    (package.root / ".apm" / "hooks").mkdir(parents=True, exist_ok=True)
    (package.root / ".apm" / "hooks" / "guard.json").write_bytes(_HOOK)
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
            "executables": {"allow": {}},  # the trust gate is opt-in
            "dependencies": {"apm": ["acme/hooky#v1.0.0"]},
        },
        project / "apm.yml",
    )
    return project, env


def test_answering_the_trust_question_exits_0_without_a_traceback(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project, env = _world(tmp_path)
    controller, worker = pty.openpty()
    proc = subprocess.Popen(
        (str(apm_binary_path), "install"),
        cwd=project,
        env=env,
        stdin=worker,
        stdout=worker,
        stderr=worker,
        close_fds=True,
    )
    os.close(worker)
    output, answered = bytearray(), False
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
        if not answered and b"[y/N]" in output:
            os.write(controller, b"n\n")
            answered = True
        if not ready and proc.poll() is not None:
            break
    if proc.poll() is None:
        proc.kill()
    os.close(controller)
    proc.wait(timeout=30)

    shown = output.decode("utf-8", "replace")
    assert answered, shown
    assert "Traceback" not in shown, shown
    assert proc.returncode == 0, shown
    assert "Installed 1 APM dependency" in shown
    assert (project / "apm.lock.yaml").exists()  # the install completed and committed
    # "n" declined the hook: nothing of it reached the target.
    settings = project / ".claude" / "settings.json"
    assert not settings.exists() or "echo guard" not in settings.read_text(encoding="utf-8")
