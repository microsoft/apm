"""Shared semantic helpers for GitHub Actions workflow contracts."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

WorkflowNode = dict[str, Any]

_ENV_REFERENCE = re.compile(r"^\$\{\{\s*env\.([A-Za-z_][A-Za-z0-9_]*)\s*\}\}$")


# Git Bash on Windows starts each child process far slower than a POSIX
# shell; 30s flaked there on the owner-surface steps, so Windows gets 4x.
BASH_TIMEOUT_S = 30
WINDOWS_BASH_TIMEOUT_S = 120


def run_bash(script: str, *, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Execute an extracted workflow step with its declared test environment."""
    # Windows' ambient bash.exe can be the WSL launcher, not Git Bash.
    search_path = None
    if sys.platform == "win32":
        program_files = os.environ.get("PROGRAMFILES")
        if not program_files:
            raise FileNotFoundError(
                "Workflow contract tests require PROGRAMFILES to locate Git for Windows Bash"
            )
        search_path = str(Path(program_files) / "Git" / "bin")
    executable = shutil.which("bash", path=search_path)
    if executable is None:
        recovery = "install Git for Windows" if sys.platform == "win32" else "install bash on PATH"
        raise FileNotFoundError(f"Workflow contract tests require native Bash; {recovery}")
    return subprocess.run(
        (executable, "-c", script),
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, **env},
        timeout=WINDOWS_BASH_TIMEOUT_S if sys.platform == "win32" else BASH_TIMEOUT_S,
    )


def load_workflow(path: Path) -> WorkflowNode:
    """Parse a workflow while normalizing YAML 1.1's boolean ``on`` key."""
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise AssertionError(f"workflow root must be a mapping: {path}")
    if True in loaded and "on" not in loaded:
        loaded["on"] = loaded.pop(True)
    return loaded


def workflow_job(workflow: WorkflowNode, name: str) -> WorkflowNode:
    """Return one named job mapping."""
    jobs = workflow.get("jobs")
    if not isinstance(jobs, dict) or not isinstance(jobs.get(name), dict):
        raise AssertionError(f"workflow job not found: {name}")
    return jobs[name]


def load_action_steps(path: Path) -> list[WorkflowNode]:
    """Return a local composite action's steps."""
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    runs = loaded.get("runs") if isinstance(loaded, dict) else None
    if not isinstance(runs, dict) or runs.get("using") != "composite":
        raise AssertionError(f"local action must be a composite action: {path}")
    steps = runs.get("steps")
    if not isinstance(steps, list):
        raise AssertionError(f"composite action steps must be a list: {path}")
    return steps


def expand_local_actions(job: WorkflowNode, root: Path) -> WorkflowNode:
    """Copy a job with each ``uses: ./<path>`` step replaced by that action's steps."""
    steps: list[Any] = []
    for step in job.get("steps") or []:
        uses = step.get("uses") if isinstance(step, dict) else None
        if isinstance(uses, str) and uses.startswith("./"):
            steps.extend(load_action_steps(root / uses / "action.yml"))
        else:
            steps.append(step)
    return {**job, "steps": steps}


def workflow_step(job: WorkflowNode, name: str) -> WorkflowNode:
    """Return one named step mapping."""
    steps = job.get("steps")
    if not isinstance(steps, list):
        raise AssertionError("workflow job steps must be a list")
    matches = [step for step in steps if isinstance(step, dict) and step.get("name") == name]
    if len(matches) != 1:
        raise AssertionError(f"expected exactly one workflow step named {name!r}")
    return matches[0]


def workflow_step_index(job: WorkflowNode, name: str) -> int:
    """Return the list index of one named step."""
    steps = job.get("steps")
    if not isinstance(steps, list):
        raise AssertionError("workflow job steps must be a list")
    for index, step in enumerate(steps):
        if isinstance(step, dict) and step.get("name") == name:
            return index
    raise AssertionError(f"workflow step not found: {name}")


def effective_env(
    workflow: WorkflowNode,
    job: WorkflowNode,
    step: WorkflowNode,
) -> dict[str, Any]:
    """Merge workflow, job, and step environments using Actions precedence.

    A value that is exactly ``${{ env.NAME }}`` resolves against the scopes
    above it, as Actions does, so contracts see the effective string.
    """
    merged: dict[str, Any] = {}
    for node in (workflow, job, step):
        env = node.get("env", {})
        if not isinstance(env, dict):
            raise AssertionError("workflow env must be a mapping")
        outer = dict(merged)
        for key, value in env.items():
            reference = _ENV_REFERENCE.match(value) if isinstance(value, str) else None
            merged[key] = outer.get(reference.group(1), value) if reference else value
    return merged


def shell_tokens(step: WorkflowNode) -> list[str]:
    """Tokenize a run step while treating commented commands as absent."""
    return [token for command in shell_commands(step) for token in command]


def shell_commands(step: WorkflowNode) -> list[list[str]]:
    """Tokenize each shell command after joining line continuations."""
    command = step.get("run")
    if not isinstance(command, str):
        raise AssertionError("workflow step must contain a run command")
    logical = command.replace("\\\n", " ")
    return [
        tokens
        for line in logical.splitlines()
        if (tokens := shlex.split(line, comments=True, posix=True))
    ]


def assert_exact_command(
    commands: list[list[str]],
    expected: list[str],
    *,
    label: str,
) -> None:
    """Require one complete shell command to match exactly."""
    if expected not in commands:
        raise AssertionError(f"{label} must contain exact command: {expected!r}")


def assert_unconditional(node: WorkflowNode, *, label: str) -> None:
    """Require a job or step to have no conditional gate."""
    if "if" in node:
        raise AssertionError(f"{label} must be unconditional, got if={node['if']!r}")
