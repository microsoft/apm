"""Copilot hook files use Copilot's flat entry shape (#6061).

GitHub Copilot CLI reads ``.github/hooks/*.json`` as flat entries per event
(``{"type": "command", "command": ..., "timeoutSec": ...}``) and silently
skips Claude's nested ``{"hooks": [...]}`` groups. A package hook group is
flattened for Copilot when it has no matcher or a match-all matcher; a group
with a specific matcher is skipped for Copilot only, with one warning per
matcher, and Claude keeps it. A nested file an earlier APM wrote is rewritten
to the flat shape on the next install; an edited one is kept.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.legacy_lock import record_as_pre_037_lock
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-neutral-hook-contract"),
]

_INSTALL = ("install", "--parallel-downloads", "0")
_PACKAGE = "flat-hook-kit"
_COPILOT = f".github/hooks/{_PACKAGE}-events.json"
_CLAUDE = ".claude/settings.json"


def _group(command: str, *, matcher: str | None = None, timeout: int | None = None) -> dict:
    handler: dict[str, Any] = {"type": "command", "command": command}
    if timeout is not None:
        handler["timeout"] = timeout
    group: dict[str, Any] = {"hooks": [handler]}
    if matcher is not None:
        group["matcher"] = matcher
    return group


_DOCUMENT = {
    "hooks": {
        "SessionStart": [_group("echo start", timeout=10)],
        "PreToolUse": [
            _group("echo any-tool", matcher="*"),
            _group("echo bash-only", matcher="Bash"),
            _group("echo notebook-only", matcher="Notebook.*"),
            _group("echo notebook-too", matcher="Notebook.*"),
        ],
    }
}


def _world(tmp_path: Path):
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    sources = LocalPackageFactory(isolated.package_root)
    package = sources.create(_PACKAGE)
    sources.add_hook(package, "events", _DOCUMENT)
    consumer = LocalPackageFactory(isolated.work_root).create(
        "flat-hook-consumer",
        dependencies=({"path": str(package.root)},),
        targets=("claude", "copilot"),
    )
    return isolated.subprocess_env(), consumer.root


def _install(
    apm_binary_path: Path, env: dict[str, str], root: Path, scenario: str
) -> CommandResult:
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    return runner.run(_INSTALL, scenario_id=scenario, cwd=root, env=env)


def _copilot_hooks(root: Path) -> dict[str, list[dict[str, Any]]]:
    return json.loads((root / _COPILOT).read_text(encoding="utf-8"))["hooks"]


# The Copilot file an earlier APM wrote: the package's Claude groups, events renamed.
_EARLIER_NESTED = {
    "hooks": {
        "sessionStart": [_group("echo start", timeout=10)],
        "preToolUse": [
            _group("echo any-tool", matcher="*"),
            _group("echo bash-only", matcher="Bash"),
            _group("echo notebook-only", matcher="Notebook.*"),
            _group("echo notebook-too", matcher="Notebook.*"),
        ],
    },
    "version": 1,
}


def _write_earlier(path: Path, document: dict) -> bytes:
    content = (json.dumps(document, indent=2) + "\n").encode()
    path.write_bytes(content)
    return content


def test_copilot_hooks_are_flat_entries_and_claude_keeps_its_groups(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    env, root = _world(tmp_path)

    result = _install(apm_binary_path, env, root, "copilot-flat-hooks-install")

    assert result.returncode == 0, result.stdout + result.stderr
    hooks = _copilot_hooks(root)
    assert sorted(hooks) == ["preToolUse", "sessionStart"]
    assert all("hooks" not in entry for entries in hooks.values() for entry in entries)
    session = hooks["sessionStart"]
    assert [(e["type"], e["command"], e.get("timeoutSec")) for e in session] == [
        ("command", "echo start", 10)
    ]
    assert "timeout" not in session[0]
    # #6530: the 'Bash' guard keeps Copilot's tool names; match-all has no matcher.
    assert [(e["command"], e.get("matcher")) for e in hooks["preToolUse"]] == [
        ("echo any-tool", None),
        ("echo bash-only", "bash|powershell"),
    ]

    output = " ".join((result.stdout + result.stderr).split())
    # I9: two 'Notebook.*' groups under one event give one line, not two identical ones.
    assert output.count("matcher 'Notebook.*'") == 1, output
    assert "matcher 'Notebook.*' (2 groups) has no Copilot equivalent" in output, output
    assert "matcher 'Bash'" not in output, output
    assert "skipped for Copilot only" in output
    assert "Claude and other targets keep it" in output

    claude = json.loads((root / _CLAUDE).read_text(encoding="utf-8"))["hooks"]
    assert [group.get("matcher") for group in claude["PreToolUse"]] == [
        "*",
        "Bash",
        "Notebook.*",
        "Notebook.*",
    ]
    assert [group["hooks"][0]["command"] for group in claude["PreToolUse"]] == [
        "echo any-tool",
        "echo bash-only",
        "echo notebook-only",
        "echo notebook-too",
    ]
    assert claude["SessionStart"][0]["hooks"][0]["command"] == "echo start"


def test_a_nested_file_from_an_earlier_apm_is_rewritten_flat_unless_edited(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    env, root = _world(tmp_path)
    first = _install(apm_binary_path, env, root, "copilot-flat-hooks-first")
    assert first.returncode == 0, first.stdout + first.stderr
    generated = root / _COPILOT
    flat_bytes = generated.read_bytes()

    # An earlier APM wrote nested groups and recorded their hash in its lock.
    _write_earlier(generated, _EARLIER_NESTED)
    record_as_pre_037_lock(root / "apm.lock.yaml", root)

    upgrade = _install(apm_binary_path, env, root, "copilot-flat-hooks-upgrade")

    assert upgrade.returncode == 0, upgrade.stdout + upgrade.stderr
    assert generated.read_bytes() == flat_bytes
    output = upgrade.stdout + upgrade.stderr
    assert "collision" not in output.lower(), output
    assert _COPILOT not in output, output

    # A nested file the user edited after the earlier APM wrote it is kept and named;
    # like any edited file that blocks a new render (#4381), the install refuses.
    _write_earlier(generated, _EARLIER_NESTED)
    record_as_pre_037_lock(root / "apm.lock.yaml", root)
    user_edit = json.loads(json.dumps(_EARLIER_NESTED))
    user_edit["hooks"]["sessionStart"][0]["hooks"][0]["command"] = "echo edited-by-user"
    edited = _write_earlier(generated, user_edit)

    kept = _install(apm_binary_path, env, root, "copilot-flat-hooks-edited")

    assert kept.returncode == 1, kept.stdout + kept.stderr
    assert generated.read_bytes() == edited
    kept_output = " ".join((kept.stdout + kept.stderr).split())
    assert kept_output.count(f"Kept {_COPILOT}: it was modified since APM deployed it.") == 1
    assert "Move it aside, then run 'apm install' to restore it" in kept_output

    # The printed remedy works: moved aside, the next install writes the flat file.
    generated.rename(tmp_path / "edited-hooks.json")
    restored = _install(apm_binary_path, env, root, "copilot-flat-hooks-restored")

    assert restored.returncode == 0, restored.stdout + restored.stderr
    assert generated.read_bytes() == flat_bytes


def _record_as_039_render(env: dict[str, str], root: Path, generated: Path) -> None:
    """Seed the nested Copilot file a 0.39.x install wrote, as its lock and receipt recorded it."""
    _write_earlier(generated, _EARLIER_NESTED)
    earlier = compute_file_hash(generated)
    lock_path = root / "apm.lock.yaml"
    record_as_pre_037_lock(lock_path, root, version="0.39.4")
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    for deployment in lock.get("deployments") or []:
        if deployment.get("value") == _COPILOT:
            deployment["content_hash"] = earlier
    dump_yaml(lock, lock_path)
    apm_home = Path(env.get("APM_HOME") or Path(env["HOME"]) / ".apm")
    receipts = list((apm_home / "deployment-receipts").rglob("*.json"))
    assert receipts, apm_home
    for receipt in receipts:
        data = json.loads(receipt.read_text(encoding="utf-8"))
        for row in data.get("records") or []:
            if row.get("value") == _COPILOT:
                row["content_hash"] = earlier
        receipt.write_text(json.dumps(data), encoding="utf-8")


def test_audit_names_install_for_a_nested_file_an_earlier_apm_wrote(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6377: the drift hint for an unedited earlier render names `apm install`, then commit."""
    env, root = _world(tmp_path)
    first = _install(apm_binary_path, env, root, "copilot-flat-hooks-audit-first")
    assert first.returncode == 0, first.stdout + first.stderr
    generated = root / _COPILOT
    flat_bytes = generated.read_bytes()
    _record_as_039_render(env, root, generated)
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)

    before = runner.run(("audit", "--ci"), scenario_id="audit-earlier-render", cwd=root, env=env)

    assert before.returncode == 1, before.stdout + before.stderr
    said = " ".join((before.stdout + before.stderr).split())
    assert _COPILOT in said, said
    # No retired renderer proves this earlier render, so it is restored like an edit (RA-020).
    assert "renders them differently" not in said, said
    assert (
        "move the edited files aside, then run 'apm install' to restore the locked content"
    ) in said.lower(), said

    upgrade = _install(apm_binary_path, env, root, "copilot-flat-hooks-audit-install")
    assert upgrade.returncode == 0, upgrade.stdout + upgrade.stderr
    assert generated.read_bytes() == flat_bytes

    after = runner.run(("audit", "--ci"), scenario_id="audit-after-install", cwd=root, env=env)
    assert after.returncode == 0, after.stdout + after.stderr


def test_audit_keeps_edit_guidance_for_an_edited_earlier_render(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6377 control: an edited 0.39.x render still gets the modified-file guidance."""
    env, root = _world(tmp_path)
    first = _install(apm_binary_path, env, root, "copilot-flat-hooks-edited-first")
    assert first.returncode == 0, first.stdout + first.stderr
    generated = root / _COPILOT
    _record_as_039_render(env, root, generated)
    user_edit = json.loads(json.dumps(_EARLIER_NESTED))
    user_edit["hooks"]["sessionStart"][0]["hooks"][0]["command"] = "echo edited-by-user"
    edited = _write_earlier(generated, user_edit)
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)

    audit = runner.run(("audit", "--ci"), scenario_id="audit-edited-render", cwd=root, env=env)

    assert audit.returncode == 1, audit.stdout + audit.stderr
    said = " ".join((audit.stdout + audit.stderr).split())
    assert f"hash-drift: {_COPILOT}" in said, said
    assert "Move the edited files aside, then run 'apm install' to restore the locked content" in (
        said
    ), said
    assert "renders them differently" not in said, said
    assert generated.read_bytes() == edited


def test_frozen_install_names_no_frozen_for_a_nested_file_an_earlier_apm_wrote(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6377: a frozen install names the one re-render step and leaves files and lock as they were."""
    env, root = _world(tmp_path)
    first = _install(apm_binary_path, env, root, "copilot-flat-hooks-frozen-first")
    assert first.returncode == 0, first.stdout + first.stderr
    generated = root / _COPILOT
    flat_bytes = generated.read_bytes()
    _record_as_039_render(env, root, generated)
    earlier = generated.read_bytes()
    lock_before = (root / "apm.lock.yaml").read_bytes()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)

    frozen = runner.run(("install", "--frozen"), scenario_id="frozen-earlier", cwd=root, env=env)

    assert frozen.returncode == 1, frozen.stdout + frozen.stderr
    said = " ".join((frozen.stdout + frozen.stderr).split())
    # No retired renderer proves this earlier render, so it is restored like an edit (RA-020).
    assert (
        "Tip: 1 file(s) differ from what the locked packages render; move the listed files "
        "aside, then run 'apm install --no-frozen' to restore the locked content, then commit "
        "the result"
    ) in said, said
    assert "were still deployed" not in said, said
    assert generated.read_bytes() == earlier
    assert (root / "apm.lock.yaml").read_bytes() == lock_before

    adopted = runner.run(("install", "--no-frozen"), scenario_id="frozen-adopt", cwd=root, env=env)
    assert adopted.returncode == 0, adopted.stdout + adopted.stderr
    assert generated.read_bytes() == flat_bytes
    again = runner.run(("install", "--frozen"), scenario_id="frozen-again", cwd=root, env=env)
    assert again.returncode == 0, again.stdout + again.stderr


def test_frozen_install_keeps_edit_advice_for_an_edited_earlier_render(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6377 control: under --frozen an edited 0.39.x render keeps the edited-file advice."""
    env, root = _world(tmp_path)
    first = _install(apm_binary_path, env, root, "copilot-flat-hooks-frozen-edit-first")
    assert first.returncode == 0, first.stdout + first.stderr
    generated = root / _COPILOT
    _record_as_039_render(env, root, generated)
    user_edit = json.loads(json.dumps(_EARLIER_NESTED))
    user_edit["hooks"]["sessionStart"][0]["hooks"][0]["command"] = "echo edited-by-user"
    edited = _write_earlier(generated, user_edit)
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)

    frozen = runner.run(("install", "--frozen"), scenario_id="frozen-edited", cwd=root, env=env)

    assert frozen.returncode == 1, frozen.stdout + frozen.stderr
    said = " ".join((frozen.stdout + frozen.stderr).split())
    assert "Move the edited files aside, then run 'apm install'" in said, said
    assert "renders them differently" not in said, said
    assert generated.read_bytes() == edited


_ALL_SKIPPED = {"hooks": {"PreToolUse": [_group("echo notebook-only", matcher="Notebook.*")]}}


def _all_skipped_world(tmp_path: Path, document: dict):
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    sources = LocalPackageFactory(isolated.package_root)
    package = sources.create(_PACKAGE)
    hook = sources.add_hook(package, "events", document)
    consumer = LocalPackageFactory(isolated.work_root).create(
        "flat-hook-consumer",
        dependencies=({"path": str(package.root)},),
        targets=("claude", "copilot"),
    )
    return isolated.subprocess_env(), consumer.root, hook


def _lock_rows(root: Path) -> list[str]:
    lock = yaml.safe_load((root / "apm.lock.yaml").read_text(encoding="utf-8"))
    return [
        row
        for dep in lock.get("dependencies", [])
        for row in dep.get("deployed_files", [])
        if row.startswith(".github/hooks/")
    ]


def test_a_package_whose_copilot_groups_are_all_skipped_gets_no_copilot_file(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6261: nothing left to deploy for Copilot writes no empty hook file."""
    env, root, _ = _all_skipped_world(tmp_path, _ALL_SKIPPED)

    result = _install(apm_binary_path, env, root, "copilot-all-skipped-install")

    assert result.returncode == 0, result.stdout + result.stderr
    assert not (root / _COPILOT).exists()
    assert _lock_rows(root) == []
    output = " ".join((result.stdout + result.stderr).split())
    assert output.count("matcher 'Notebook.*' has no Copilot equivalent") == 1, output
    claude = json.loads((root / _CLAUDE).read_text(encoding="utf-8"))["hooks"]
    assert claude["PreToolUse"][0]["matcher"] == "Notebook.*"

    # Converged: the unchanged package does not warn again (#6261 item 4).
    again = _install(apm_binary_path, env, root, "copilot-all-skipped-repeat")
    assert again.returncode == 0, again.stdout + again.stderr
    assert "skipped for Copilot only" not in again.stdout + again.stderr
    assert not (root / _COPILOT).exists()


def test_an_earlier_copilot_file_is_retired_once_every_group_is_skipped(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6261: a package edited down to skipped groups retires its Copilot file."""
    env, root, hook = _all_skipped_world(tmp_path, _DOCUMENT)
    first = _install(apm_binary_path, env, root, "copilot-all-skipped-first")
    assert first.returncode == 0, first.stdout + first.stderr
    assert (root / _COPILOT).is_file()
    hook.write_text(json.dumps(_ALL_SKIPPED), encoding="utf-8")

    result = _install(apm_binary_path, env, root, "copilot-all-skipped-retire")

    assert result.returncode == 0, result.stdout + result.stderr
    assert not (root / _COPILOT).exists()
    assert _lock_rows(root) == []
    output = " ".join((result.stdout + result.stderr).split())
    assert output.count("matcher 'Notebook.*' has no Copilot equivalent") == 1, output


def test_a_matcher_only_edit_announces_the_new_skipped_set_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6261 item 4: the warning follows the skipped set, not only a file rewrite."""
    env, root, hook = _all_skipped_world(tmp_path, _DOCUMENT)
    first = _install(apm_binary_path, env, root, "copilot-skip-set-first")
    assert first.returncode == 0, first.stdout + first.stderr
    rendered = (root / _COPILOT).read_bytes()
    edited = json.loads(hook.read_text(encoding="utf-8"))
    for group in edited["hooks"]["PreToolUse"]:
        if group.get("matcher") == "Notebook.*":
            group["matcher"] = "Notebook.+"
    hook.write_text(json.dumps(edited), encoding="utf-8")

    result = _install(apm_binary_path, env, root, "copilot-skip-set-edit")

    assert result.returncode == 0, result.stdout + result.stderr
    assert (root / _COPILOT).read_bytes() == rendered
    output = " ".join((result.stdout + result.stderr).split())
    assert output.count("matcher 'Notebook.+' (2 groups) has no Copilot equivalent") == 1, output
    again = _install(apm_binary_path, env, root, "copilot-skip-set-repeat")
    assert "skipped for Copilot only" not in again.stdout + again.stderr


def test_a_partial_skip_that_becomes_all_skipped_retires_the_file_and_warns_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6261 item 4: an unchanged lock row with a new skipped set (a translator change)."""
    from apm_cli.utils.content_hash import compute_package_hash

    env, root, hook = _all_skipped_world(tmp_path, _DOCUMENT)
    first = _install(apm_binary_path, env, root, "copilot-translator-first")
    assert first.returncode == 0, first.stdout + first.stderr
    hook.write_text(json.dumps(_ALL_SKIPPED, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    lock_path = root / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    for dep in lock["dependencies"]:
        if dep.get("content_hash"):
            dep["content_hash"] = compute_package_hash(hook.parents[2], framed=True)
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")

    result = _install(apm_binary_path, env, root, "copilot-translator-retire")

    assert result.returncode == 0, result.stdout + result.stderr
    assert not (root / _COPILOT).exists()
    output = " ".join((result.stdout + result.stderr).split())
    assert output.count("matcher 'Notebook.*' has no Copilot equivalent") == 1, output


def test_an_edited_copilot_file_keeps_its_script_once_every_group_is_skipped(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6261: the all-skipped retirement passes the edit gate; a kept file keeps its script."""
    scripted = {"hooks": {"PreToolUse": [_group("bash ./scripts/gate.sh", matcher="*")]}}
    env, root, hook = _all_skipped_world(tmp_path, scripted)
    script = hook.parent / "scripts" / "gate.sh"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    first = _install(apm_binary_path, env, root, "copilot-edited-all-skipped-first")
    assert first.returncode == 0, first.stdout + first.stderr
    deployed = [p for p in (root / ".github").rglob("gate.sh") if p.is_file()]
    assert deployed, "the Copilot hook script was not deployed"
    config = root / _COPILOT
    edited = config.read_bytes().replace(b'"version": 1', b'"version": 1, "note": "mine"')
    assert edited != config.read_bytes()
    config.write_bytes(edited)
    skipped = {"hooks": {"PreToolUse": [_group("bash ./scripts/gate.sh", matcher="Notebook.*")]}}
    hook.write_text(json.dumps(skipped), encoding="utf-8")

    result = _install(apm_binary_path, env, root, "copilot-edited-all-skipped-keep")

    assert result.returncode == 1, result.stdout + result.stderr
    output = " ".join((result.stdout + result.stderr).split())
    assert output.count(f"Kept {_COPILOT}: it was modified since APM deployed it.") == 1, output
    assert config.read_bytes() == edited
    assert all(path.is_file() for path in deployed), deployed
    rows = _lock_rows(root)
    assert _COPILOT in rows, rows
    assert all(portable in rows for portable in (p.relative_to(root).as_posix() for p in deployed))


def test_an_empty_event_beside_skipped_groups_writes_no_copilot_file(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6261: an empty event array is no handler; the file is not written."""
    document = {"hooks": {"SessionStart": [], **_ALL_SKIPPED["hooks"]}}
    env, root, _ = _all_skipped_world(tmp_path, document)

    result = _install(apm_binary_path, env, root, "copilot-empty-event-install")

    assert result.returncode == 0, result.stdout + result.stderr
    assert not (root / _COPILOT).exists()
    assert _lock_rows(root) == []


def test_adding_copilot_to_an_unchanged_package_announces_its_skips_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6261: a newly selected Copilot target is not an announced skip set."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    sources = LocalPackageFactory(isolated.package_root)
    package = sources.create(_PACKAGE)
    sources.add_hook(package, "events", _ALL_SKIPPED)
    sources.add_instruction(package, "style", "---\napplyTo: '**'\n---\nKeep it short.\n")
    consumers = LocalPackageFactory(isolated.work_root)
    consumer = consumers.create(
        "flat-hook-consumer", dependencies=({"path": str(package.root)},), targets=("claude",)
    )
    env, root = isolated.subprocess_env(), consumer.root
    claude_only = _install(apm_binary_path, env, root, "copilot-added-claude-only")
    assert claude_only.returncode == 0, claude_only.stdout + claude_only.stderr
    assert "no Copilot equivalent" not in claude_only.stdout + claude_only.stderr
    consumers.set_targets(consumer, ("claude", "copilot"))

    added = _install(apm_binary_path, env, root, "copilot-added-announce")

    assert added.returncode == 0, added.stdout + added.stderr
    output = " ".join((added.stdout + added.stderr).split())
    assert output.count("matcher 'Notebook.*' has no Copilot equivalent") == 1, output
    assert not (root / _COPILOT).exists()
    again = _install(apm_binary_path, env, root, "copilot-added-repeat")
    assert again.returncode == 0, again.stdout + again.stderr
    assert "skipped for Copilot only" not in again.stdout + again.stderr


def test_the_frozen_restore_tip_runs_as_printed_under_ci(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """RA-020: the frozen tip's restore runs as printed with CI=true still set (plain
    'apm install' would re-enter frozen mode and refuse) and restores the package render."""
    import re
    import shlex

    env, root = _world(tmp_path)
    first = _install(apm_binary_path, env, root, "copilot-flat-hooks-ci-first")
    assert first.returncode == 0, first.stdout + first.stderr
    generated = root / _COPILOT
    flat_bytes = generated.read_bytes()
    _record_as_039_render(env, root, generated)
    env = {**env, "CI": "true"}
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)

    frozen = runner.run(("install",), scenario_id="ci-frozen", cwd=root, env=env)

    assert frozen.returncode == 1, frozen.stdout + frozen.stderr
    said = " ".join((frozen.stdout + frozen.stderr).split())
    printed = re.search(r"move the listed files aside, then run '([^']+)'", said)
    assert printed is not None, said
    argv = shlex.split(printed.group(1))
    assert argv[:3] == ["apm", "install", "--no-frozen"], argv
    aside = tmp_path / "aside"
    aside.mkdir()
    shutil.move(str(generated), str(aside / generated.name))  # the remedy, as printed

    restored = runner.run(tuple(argv[1:]), scenario_id="ci-restore", cwd=root, env=env)

    assert restored.returncode == 0, restored.stdout + restored.stderr
    assert generated.read_bytes() == flat_bytes
    clean = runner.run(("audit", "--ci"), scenario_id="ci-audit", cwd=root, env=env)
    assert clean.returncode == 0, clean.stdout + clean.stderr


def _hook_only_world(tmp_path: Path, *, targets: tuple[str, ...], dep_targets=None):
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    sources = LocalPackageFactory(isolated.package_root)
    package = sources.create(_PACKAGE)
    sources.add_hook(package, "events", _ALL_SKIPPED)
    dependency: dict[str, Any] = {"path": str(package.root)}
    if dep_targets is not None:
        dependency["targets"] = list(dep_targets)
    consumers = LocalPackageFactory(isolated.work_root)
    consumer = consumers.create("flat-hook-consumer", dependencies=(dependency,), targets=targets)
    return isolated.subprocess_env(), consumer.root


def _run(apm_binary_path: Path, env: dict[str, str], root: Path, args: tuple, scenario: str):
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    return runner.run(args, scenario_id=scenario, cwd=root, env=env)


_SKIP_LINE = "matcher 'Notebook.*' has no Copilot equivalent"


@pytest.mark.parametrize("explicit", [True, False], ids=["target-flag", "auto-detected"])
def test_an_unchanged_all_skipped_package_warns_once_without_declared_targets(
    tmp_path: Path, apm_binary_path: Path, explicit: bool
) -> None:
    """#6261: no targets: declared and nothing deployed for Copilot still settles."""
    env, root = _hook_only_world(tmp_path, targets=())
    (root / ".github" / "hooks").mkdir(parents=True, exist_ok=True)
    args = (*_INSTALL, "--target", "copilot") if explicit else _INSTALL
    outputs = []
    for attempt in ("first", "again", "third"):
        result = _run(apm_binary_path, env, root, args, f"copilot-undeclared-{attempt}")
        assert result.returncode == 0, result.stdout + result.stderr
        outputs.append(" ".join((result.stdout + result.stderr).split()))
    assert outputs[0].count(_SKIP_LINE) == 1, outputs[0]
    assert _SKIP_LINE not in outputs[1] and _SKIP_LINE not in outputs[2], outputs[1:]
    assert not (root / _COPILOT).exists()


def test_widening_a_dependency_to_copilot_announces_its_skips_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6261: the dependency's own targets: subset gaining Copilot is a new skip set."""
    env, root = _hook_only_world(tmp_path, targets=("claude", "copilot"), dep_targets=("claude",))
    first = _install(apm_binary_path, env, root, "copilot-widen-claude-only")
    assert first.returncode == 0, first.stdout + first.stderr
    assert _SKIP_LINE not in " ".join((first.stdout + first.stderr).split())
    manifest = root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"][0]["targets"] = ["claude", "copilot"]
    dump_yaml(data, manifest)

    widened = _install(apm_binary_path, env, root, "copilot-widen-announce")

    assert widened.returncode == 0, widened.stdout + widened.stderr
    assert " ".join((widened.stdout + widened.stderr).split()).count(_SKIP_LINE) == 1
    again = _install(apm_binary_path, env, root, "copilot-widen-repeat")
    assert again.returncode == 0, again.stdout + again.stderr
    assert _SKIP_LINE not in again.stdout + again.stderr
