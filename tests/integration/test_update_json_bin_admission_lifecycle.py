"""APMLifecycle: the output format never changes what is executable (#2070).

PROMISE: #2070 -- ``apm update --format json`` deploys exactly what the same
non-interactive text run deploys: an approved plugin ``bin/`` that a piped
text run withholds as not trusted is withheld too, even when stderr is a
terminal, and ``APM_NON_INTERACTIVE`` withholds it in both modes.
(source: https://github.com/microsoft/apm/issues/2070)
CELL: OP=update SRC=git-branch PRIM=plugin-bin SCOPE=project GATE=approved,no-trust-bin
      FORMAT=text,json STDOUT=pipe,tty STDERR=pipe,tty
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-DOC-json-output-shapes", "P-LAW-outcome.format_is_presentation_only"),
    pytest.mark.skipif(os.name == "nt", reason="pseudo-terminals are POSIX-only"),
]

_DEP = "git.example.invalid/org/tool"
_DEPLOYED_BIN = Path(".agents") / "plugins" / "tool" / "bin" / "tool"
_SKILL = "---\nname: tool\ndescription: bin fixture skill\n---\n# tool {}\n"


def _git(*args: str, cwd: Path, env: dict) -> None:
    subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
    )


def _world(tmp_path: Path) -> tuple[Path, Path, dict]:
    """A Claude plugin with an approved bin/ behind a local Git URL rewrite."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("GIT_", "APM_"))
        and key not in ("CI", "GITHUB_ACTIONS", "COPILOT_HOME", "CODEX_HOME", "CLAUDE_CONFIG_DIR")
    }
    tmp_path.mkdir(parents=True, exist_ok=True)
    home = tmp_path / "home"
    home.mkdir()
    env.update(
        HOME=str(home),
        APM_HOME=str(home / ".apm"),
        APM_NO_UPDATE_CHECK="1",
        COLUMNS="1000",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_ALLOW_PROTOCOL="file",
        GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0=f"url.file://{tmp_path}/.insteadOf",
        GIT_CONFIG_VALUE_0="https://git.example.invalid/org/",
        # Fixed dates: twin worlds get identical commits.
        GIT_AUTHOR_DATE="2026-01-01T00:00:00Z",
        GIT_COMMITTER_DATE="2026-01-01T00:00:00Z",
    )
    plugin = tmp_path / "tool.git"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "tool", "version": "1.0.0", "description": "bin fixture"}),
        encoding="utf-8",
    )
    (plugin / "skills" / "tool").mkdir(parents=True)
    (plugin / "skills" / "tool" / "SKILL.md").write_text(_SKILL.format(1), encoding="utf-8")
    (plugin / "bin").mkdir()
    tool = plugin / "bin" / "tool"
    tool.write_text("#!/bin/sh\necho tool\n", encoding="utf-8")
    tool.chmod(0o755)
    subprocess.run(["git", "init", "-q", "-b", "main", str(plugin)], env=env, check=True)
    _git("add", "-A", cwd=plugin, env=env)
    _git("commit", "-qm", "one", cwd=plugin, env=env)
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    (project / "apm.yml").write_text(
        "name: project\nversion: 1.0.0\ntargets: [claude]\n"
        f"dependencies:\n  apm:\n    - git: https://{_DEP}.git\n      ref: main\n"
        f"executables:\n  allow:\n    {_DEP}:\n      bin: true\n",
        encoding="utf-8",
    )
    return project, plugin, env


def _run(
    apm: Path, args: list[str], cwd: Path, env: dict, *, tty: str | None
) -> subprocess.CompletedProcess:
    """Run apm with *tty* ("stdout" or "stderr") on a pseudo-terminal, the other piped."""
    if tty is None:
        return subprocess.run(
            [str(apm), *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=300
        )
    import pty
    import selectors
    import time

    controller, terminal = pty.openpty()
    streams = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, tty: terminal}
    try:
        process = subprocess.Popen(
            [str(apm), *args], cwd=cwd, env=env, stdin=subprocess.DEVNULL, **streams
        )
    finally:
        os.close(terminal)
    piped = process.stderr if tty == "stdout" else process.stdout
    chunks: dict[str, list[bytes]] = {"tty": [], "pipe": []}
    deadline = time.monotonic() + 300
    selector = selectors.DefaultSelector()
    selector.register(controller, selectors.EVENT_READ, "tty")
    selector.register(piped.fileno(), selectors.EVENT_READ, "pipe")
    try:
        # Drain both streams together under one deadline, so neither can block the other.
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(args, 300)
            for key, _events in selector.select(remaining):
                try:
                    chunk = os.read(key.fd, 65536)
                except OSError:
                    chunk = b""
                if chunk:
                    chunks[key.data].append(chunk)
                else:
                    selector.unregister(key.fd)
        process.wait(timeout=max(deadline - time.monotonic(), 1))
    except BaseException:
        process.kill()
        process.wait()
        raise
    finally:
        selector.close()
        os.close(controller)
        piped.close()
    shown = b"".join(chunks["tty"]).decode(errors="replace")
    other = b"".join(chunks["pipe"]).decode(errors="replace")
    stdout = shown if tty == "stdout" else other
    stderr = shown if tty == "stderr" else other
    return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)


def _bump(plugin: Path, env: dict) -> None:
    (plugin / "skills" / "tool" / "SKILL.md").write_text(_SKILL.format(2), encoding="utf-8")
    _git("commit", "-qam", "two", cwd=plugin, env=env)


@pytest.mark.parametrize(
    ("form", "tty", "non_interactive"),
    [
        ("json", "stderr", False),
        ("json", "stderr", True),
        ("text", "stdout", True),
    ],
    ids=["json-stderr-tty", "json-non-interactive", "text-tty-non-interactive"],
)
def test_update_withholds_an_untrusted_bin_whatever_the_output_format(
    tmp_path, apm_binary_path, form, tty, non_interactive
) -> None:
    project, plugin, env = _world(tmp_path)
    installed = _run(apm_binary_path, ["install"], project, env, tty=None)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert not (project / _DEPLOYED_BIN).exists()
    _bump(plugin, env)
    if non_interactive:
        env["APM_NON_INTERACTIVE"] = "1"
    args = ["update", "--yes", *(["--format", "json"] if form == "json" else [])]

    result = _run(apm_binary_path, args, project, env, tty=tty)

    evidence = f"exit={result.returncode}\nstdout={result.stdout}\nstderr={result.stderr}"
    assert result.returncode == 0, evidence
    if form == "json":
        assert json.loads(result.stdout)["data"]["observed"]["applied"] == 1, evidence
    assert "bin/ executables are not trusted in this run" in result.stdout + result.stderr, evidence
    assert not (project / _DEPLOYED_BIN).exists(), evidence


def test_an_interactive_text_update_deploys_the_bin_the_oracle_watches(
    tmp_path, apm_binary_path
) -> None:
    """Negative control: on a terminal the same update deploys bin/, so the
    absence oracle above can see a deployment."""
    project, plugin, env = _world(tmp_path)
    installed = _run(apm_binary_path, ["install"], project, env, tty=None)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    _bump(plugin, env)

    result = _run(apm_binary_path, ["update", "--yes"], project, env, tty="stdout")

    assert result.returncode == 0, result.stdout + result.stderr
    assert (project / _DEPLOYED_BIN).is_file(), result.stdout + result.stderr


def _durable_state(project: Path) -> dict[str, bytes]:
    """Every file the project holds, with the world's own path written as <root>."""
    root = str(project.parent).encode()
    return {
        path.relative_to(project).as_posix(): path.read_bytes().replace(root, b"<root>")
        for path in sorted(project.rglob("*"))
        if path.is_file()
    }


def test_text_and_json_updates_leave_identical_durable_state(tmp_path, apm_binary_path) -> None:
    """Twin worlds: the same update as text and as --format json (stderr on a
    terminal) leaves byte-identical deployed files, lockfile and receipts."""
    states = {}
    for form, tty in (("text", None), ("json", "stderr")):
        project, plugin, env = _world(tmp_path / form)
        installed = _run(apm_binary_path, ["install"], project, env, tty=None)
        assert installed.returncode == 0, installed.stdout + installed.stderr
        _bump(plugin, env)
        args = ["update", "--yes", *(["--format", "json"] if form == "json" else [])]
        result = _run(apm_binary_path, args, project, env, tty=tty)
        assert result.returncode == 0, result.stdout + result.stderr
        assert not (project / _DEPLOYED_BIN).exists(), result.stdout + result.stderr
        states[form] = _durable_state(project)

    assert "apm.lock.yaml" in states["text"]
    assert states["json"] == states["text"]
