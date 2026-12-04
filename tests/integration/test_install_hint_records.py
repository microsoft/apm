"""The install -g hint record is advisory: forging it changes only the hint line (#5838 3d)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from apm_cli.cache.deploy_store import DeployStore, instruction_record_key
from tests.fixtures.perf import serve_offline
from tests.fixtures.perf.counters import run_counted

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_e2e_mode,
    pytest.mark.promise("P-PERF-count-budgets"),
]

_HINT = "Applicable instructions are available"
_TARGET = ("--target", "opencode")


def _package(root: Path, name: str, instruction: str | None) -> Path:
    (root / ".apm" / "prompts").mkdir(parents=True)
    (root / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\n", encoding="utf-8")
    (root / ".apm" / "prompts" / f"{name}.prompt.md").write_text(
        "---\ndescription: d\n---\nDo it.\n", encoding="utf-8"
    )
    if instruction:
        (root / ".apm" / "instructions").mkdir(parents=True)
        (root / ".apm" / "instructions" / f"{instruction}.instructions.md").write_text(
            "---\ndescription: d\n---\nBody\n", encoding="utf-8"
        )
    return root


def _deployed(home: Path, modules: Path) -> dict[str, bytes]:
    roots = (home / ".config" / "opencode", home / ".agents", modules)
    return {
        path.relative_to(home).as_posix(): path.read_bytes()
        for root in roots
        if root.is_dir()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _scenario(work: Path, apm: list[str], *, forge: bool) -> tuple[Any, dict[str, bytes]]:
    """Install a (global instruction), then b, then c; optionally forge a's record before c."""
    from apm_cli.deps.lockfile import LockFile

    with serve_offline((), work / "world") as world:
        isolated = world.isolated
        (isolated.home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
        env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}
        packages = {
            name: _package(isolated.package_root / name, name, instruction)
            for name, instruction in (("hint-a", "style"), ("hint-b", None), ("hint-c", None))
        }
        outputs = []
        for name in packages:
            if forge and name == "hint-c":
                lock = LockFile.read(isolated.config_root / "apm.lock.yaml")
                dep_key, dep = next((k, d) for k, d in lock.dependencies.items() if "hint-a" in k)
                store = DeployStore(isolated.cache_root)
                key = instruction_record_key(dep_key, dep.content_hash)
                assert store.instruction_record(key) == [["style", True]]
                store._record_path(key).write_text(
                    json.dumps({"v": 1, "kind": "instructions", "instructions": []}),
                    encoding="ascii",
                )
            result, _ = run_counted(
                [*apm, "install", "-g", *_TARGET, str(packages[name])],
                cwd=isolated.home,
                env=env,
                log=work / f"{name}.jsonl",
                fs=False,
            )
            assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
            outputs.append(result)
        assert all(_HINT in run.stdout for run in outputs[:2]), [r.stdout for r in outputs]
        return outputs[2], _deployed(isolated.home, isolated.config_root / "apm_modules")


def test_a_forged_hint_record_changes_only_the_hint_line(
    tmp_path: Path, apm_engine_command
) -> None:
    """AUD P4: hint-a is not re-integrated by later installs, so its record answers for it.
    Forging it hides the hint line and changes no deployed byte."""
    honest_run, honest = _scenario(tmp_path / "honest", list(apm_engine_command), forge=False)
    forged_run, forged = _scenario(tmp_path / "forged", list(apm_engine_command), forge=True)
    assert honest_run.returncode == 0 and forged_run.returncode == 0
    assert _HINT in honest_run.stdout
    assert _HINT not in forged_run.stdout + forged_run.stderr
    assert forged == honest
