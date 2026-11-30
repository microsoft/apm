"""QL probe only (never merged): a lock written by the REAL v0.39.2 binary, replayed by the head."""

from __future__ import annotations

import hashlib
import os
from dataclasses import replace
from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.lifecycle.scenarios.test_github_host_env_shapes import (
    GHE,
    GHES,
    SLUG,
    SUBPATHS,
    TAG,
    TOKEN,
    _serve_dotted_repository,
)

OLD = os.environ.get("QL_OLD_APM", "")
SUB = SUBPATHS["dot-alpha"]

WORLDS = {
    "mixed-case-ghe": ({}, f"{GHE.replace('lifecycle', 'Lifecycle').replace('ghe.com', 'GHE.com')}/{SLUG}/{SUB}#{TAG}"),
    "dot-ghes-shorthand": ({"GITHUB_HOST": f"{GHES}.", "GITHUB_APM_PAT": TOKEN}, f"{SLUG}/{SUB}#{TAG}"),
    "dot-ghes-mixed-host": ({"GITHUB_HOST": f"{GHES}.", "GITHUB_APM_PAT": TOKEN}, f"{GHES.upper()}/{SLUG}/{SUB}#{TAG}"),
}


def _digest(root: Path) -> dict[str, str]:
    out = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and ".git" not in path.relative_to(root).parts:
            out[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    return out


def _changed(before: dict, after: dict) -> list[str]:
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


@pytest.mark.parametrize("name", sorted(WORLDS))
def test_v0_39_2_lock_upgrades_under_the_head(lifecycle_world, name) -> None:
    assert OLD and Path(OLD).exists(), f"QL_OLD_APM not set: {OLD!r}"
    extra, spec = WORLDS[name]
    _serve_dotted_repository(lifecycle_world)
    env = dict(lifecycle_world.env)
    env.pop("GITHUB_HOST", None)
    env.update(extra)
    world = replace(lifecycle_world, env=env)
    project = world.project
    log = []

    def step(label, argv, entry=None):
        before = _digest(project)
        result = driver.run(world, argv, entry_point=entry)
        after = _digest(project)
        changed = _changed(before, after)
        log.append((label, result.returncode, changed))
        print(f"EVIDENCE world={name} step={label} exit={result.returncode} changed={changed}")
        if result.returncode != 0:
            print((result.stdout + result.stderr)[-2500:])
        return result, changed

    old, _ = step("v0.39.2 install", f"install {spec}", entry=(OLD,))
    lock = project / "apm.lock.yaml"
    print("V0392-LOCK\n" + (lock.read_text(encoding="utf-8") if lock.exists() else "<none>"))
    if old.returncode != 0:
        pytest.fail(f"OLD-INSTALL-FAILED world={name}: v0.39.2 could not write the lock; log={log}")

    frozen, frozen_changed = step("head install --frozen", "install --frozen")
    audit, audit_changed = step("head audit --ci", "audit --ci")
    upgrade, upgrade_changed = step("head install", "install")
    print("HEAD-LOCK\n" + lock.read_text(encoding="utf-8"))
    rerun, rerun_changed = step("head install (rerun)", "install")

    problems = []
    for label, code, _changed_paths in log[1:]:
        if code != 0:
            problems.append(f"{label} exit {code}")
    for label, changed in (("frozen", frozen_changed), ("audit", audit_changed)):
        churn = [p for p in changed if not p.startswith("apm_modules/")]
        if churn:
            problems.append(f"{label} churn {churn}")
    rewrite = [p for p in upgrade_changed if not p.startswith("apm_modules/")]
    if rewrite and rewrite != ["apm.lock.yaml"]:
        problems.append(f"install rewrote more than the lock: {rewrite}")
    if rerun_changed:
        problems.append(f"I2 rerun changed {rerun_changed}")
    assert not problems, f"world={name}: {problems}; log={log}"
