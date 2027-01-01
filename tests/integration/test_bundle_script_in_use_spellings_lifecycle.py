"""Bundle uninstall keeps a script that a user hook still runs, however it is spelled (#5106).

Before removing a local bundle's hook scripts, ``apm uninstall <bundle>`` refuses
when an unowned hook still runs one of them (#4679, narrowed to handler positions
by #5136). Each cell writes one user hook that RUNS the bundle's script through a
different spelling, then checks that uninstall refuses, keeps the script and its
lock claim, and changes nothing but the pending record (#5291 owns that write).
Required cells taken from QL's #5290 draft; its other cells stay there. The
``cwd-field`` cell runs the script through the handler's ``cwd`` (#5281).
Owner: install/hook_script_refs.py and install/local_bundle_hook_cwd.py through
install/local_bundle_hook_trust.py.

The user-scope cells (#7681) install into a home folder whose path has a space and
read a backslash every way: as a path separator, a shell escape and a ``printf`` escape.
Inline code (``python -c``) may run any script, so it keeps them all.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld
from tests.integration._marketplace_pack_kit import MarketplacePackWorld, output, tree_bytes, write
from tests.integration.test_local_bundle_hooks_lifecycle import (
    _allow,
    _claims_of,
    _copilot_bundle_consumer,
    _packed_bundle,
)
from tests.integration.test_user_scope_linked_root_uninstall_lifecycle import (
    _NAME,
    _bundle_traces,
    _hooked_bundle,
    _snapshot,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-OWN-local-bundle-hook-trust", "P-INV-I7"),
]


def _handler(bash: str, **extra: str) -> dict:
    return {"version": 1, "hooks": {"preToolUse": [{"type": "command", "bash": bash, **extra}]}}


def _script_dir(script: str) -> str:
    return script.rsplit("/", 1)[0]


SPELLINGS = {
    "absolute": lambda s, root: _handler(f"{root}/{s}"),
    "backslashes": lambda s, root: _handler(s.replace("/", "\\")),
    "cd-prefix": lambda s, root: _handler(f"cd {_script_dir(s)} && ./x.sh"),
    "cwd-field": lambda s, root: _handler("./x.sh", cwd=_script_dir(s)),
    "dot-segment": lambda s, root: _handler(s.replace("/scripts/", "/scripts/./")),
    "dot-slash": lambda s, root: _handler(f"./{s}"),
    # A mention that runs nothing is judged by runs_script, which fails closed.
    "echo-mention": lambda s, root: _handler(f"echo {s}"),
    "double-slash": lambda s, root: _handler(s.replace("/scripts/", "/scripts//")),
    "quoted": lambda s, root: _handler(f'"{s}" --flag'),
    "sh-invocation": lambda s, root: _handler(f"sh {s}"),
    "sh-options": lambda s, root: _handler(f"sh -eu {s}"),
}
PENDING = "apm_modules/.local-bundle-pending.json"


def _assert_refused_unchanged(consumer: Path, before: dict, script: str) -> None:
    """Nothing changes but the pending record, whose write is #5291's."""
    after = tree_bytes(consumer)
    assert {k: v for k, v in after.items() if k != PENDING} == {
        k: v for k, v in before.items() if k != PENDING
    }
    entry = json.loads(after[PENDING])["bundles"]["hookpkg"]
    recorded = json.loads(before[PENDING])["bundles"]["hookpkg"]
    assert {k: v for k, v in entry.items() if k != "retiring"} == recorded
    assert (consumer / script).is_file()
    assert script in _claims_of(consumer)


@pytest.mark.parametrize("spelling", sorted(SPELLINGS))
def test_uninstall_bundle_keeps_a_script_a_user_hook_runs(
    spelling: str, tmp_path: Path, apm_binary_path: Path
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    consumer, _hook = _copilot_bundle_consumer(world, tmp_path, f"spelling-{spelling}")
    (script,) = [c for c in _claims_of(consumer) if c.endswith("/x.sh")]
    document = SPELLINGS[spelling](script, consumer.as_posix())
    write(consumer / ".github" / "hooks" / "user.json", json.dumps(document))
    before = tree_bytes(consumer)

    result = world.apm(consumer, "uninstall", "hookpkg", expect=None)
    text = output(result)

    assert (consumer / script).is_file(), f"uninstall removed a script a user hook runs:\n{text}"
    assert result.returncode == 1, text
    assert ".github/hooks/user.json" in text, text
    assert "Remove or repair those files, then retry" in text, text
    _assert_refused_unchanged(consumer, before, script)


def test_uninstall_bundle_keeps_a_script_a_user_hook_in_another_target_runs(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5106: a user Claude hook that runs the bundle's Copilot script keeps it."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    _producer, bundle, key = _packed_bundle(world, tmp_path)
    consumer = world.consumer("cross-target", targets=("claude", "copilot"))
    _allow(consumer, key)
    world.apm(consumer, "install", str(bundle))
    (script,) = [c for c in _claims_of(consumer) if c.startswith(".github/") and c.endswith("x.sh")]
    settings = consumer / ".claude" / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    user = {"matcher": "Write", "hooks": [{"type": "command", "command": f"./{script}"}]}
    data["hooks"]["PreToolUse"].append(user)
    settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    before = tree_bytes(consumer)

    result = world.apm(consumer, "uninstall", "hookpkg", expect=None)
    text = output(result)

    assert (consumer / script).is_file(), f"uninstall removed a script a user hook runs:\n{text}"
    assert result.returncode == 1, text
    assert ".claude/settings.json" in text, text
    _assert_refused_unchanged(consumer, before, script)


def test_uninstall_bundle_refuses_when_a_user_hook_file_carries_a_bom(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A hook file the reader cannot parse (UTF-8 BOM, CRLF lines) may still run the script."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    consumer, _hook = _copilot_bundle_consumer(world, tmp_path, "bom-consumer")
    (script,) = [c for c in _claims_of(consumer) if c.endswith("/x.sh")]
    path = consumer / ".github" / "hooks" / "user.json"
    body = json.dumps(_handler(script), indent=2).replace("\n", "\r\n")
    path.write_bytes(b"\xef\xbb\xbf" + body.encode("utf-8"))
    assert b"\r\n" in path.read_bytes()
    before = tree_bytes(consumer)

    text = output(world.apm(consumer, "uninstall", "hookpkg", expect=1))

    assert ".github/hooks/user.json" in text, text
    _assert_refused_unchanged(consumer, before, script)


def test_a_refused_bundle_uninstall_writes_nothing(tmp_path: Path, apm_binary_path: Path) -> None:
    """I7 (#5291): the in-use refusal leaves every file byte-identical, the pending record too."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    consumer, _hook = _copilot_bundle_consumer(world, tmp_path, "refused-write")
    (script,) = [c for c in _claims_of(consumer) if c.endswith("/x.sh")]
    write(consumer / ".github" / "hooks" / "user.json", json.dumps(_handler(f"./{script}")))
    before = tree_bytes(consumer)

    text = output(world.apm(consumer, "uninstall", "hookpkg", expect=1))

    assert ".github/hooks/user.json" in text, text
    assert (consumer / script).is_file()
    after = tree_bytes(consumer)
    changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
    assert changed == [], f"refused uninstall wrote {changed}: {text}"


def test_uninstall_bundle_is_not_blocked_by_a_shell_option_hook_running_another_script(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5210: ``bash -e "<other dir> <script path>"`` runs another file, so uninstall proceeds."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    consumer, _hook = _copilot_bundle_consumer(world, tmp_path, "shell-options-unrelated")
    (script,) = [c for c in _claims_of(consumer) if c.endswith("/x.sh")]
    user_hook = consumer / ".github" / "hooks" / "user.json"
    write(user_hook, json.dumps(_handler(f'bash -e "/opt/other {script}"')))
    user_bytes = user_hook.read_bytes()

    result = world.apm(consumer, "uninstall", "hookpkg", expect=None)
    text = output(result)

    assert result.returncode == 0, text
    assert "Remove or repair those files, then retry" not in text, text
    assert not (consumer / script).exists(), text
    assert script not in _claims_of(consumer), text
    assert user_hook.read_bytes() == user_bytes


@pytest.mark.windows_compat
def test_uninstall_bundle_is_not_blocked_by_a_user_hook_with_a_backslash_path(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7681: ``C:\\tools\\lint.exe`` runs no script of a project's bundle either."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    consumer, _hook = _copilot_bundle_consumer(world, tmp_path, "backslash-unrelated")
    (script,) = [c for c in _claims_of(consumer) if c.endswith("/x.sh")]
    user_hook = consumer / ".github" / "hooks" / "user.json"
    write(user_hook, json.dumps(_handler("C:\\tools\\lint.exe")))
    user_bytes = user_hook.read_bytes()

    text = output(world.apm(consumer, "uninstall", "hookpkg"))

    assert not (consumer / script).exists(), text
    assert script not in _claims_of(consumer), text
    assert user_hook.read_bytes() == user_bytes


def _beside_a_user_hook(
    tmp_path: Path, apm_binary_path: Path, spell: Callable[[str], str]
) -> tuple[ReplayWorld, Path, Path]:
    """Run ``install -g``, then add the user's own hook: *spell* of the script's path."""
    world = ReplayWorld.create(tmp_path / "John Doe", apm_binary_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude]\n")
    world.apm("install", "-g", str(_hooked_bundle(world, tmp_path)))
    script = home / ".claude/hooks" / _NAME / "scripts/start.sh"
    assert script.is_file()
    settings = home / ".claude/settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    user = {"type": "command", "command": spell(script.as_posix())}
    data["hooks"]["Stop"] = [{"hooks": [user]}]
    write(settings, json.dumps(data, indent=2) + "\n")
    return world, home, script


@pytest.mark.windows_compat
@pytest.mark.parametrize(
    "command",
    ["C:\\tools\\lint.exe", "python C:\\tools\\lint.py -c C:\\tools\\lint.toml", "printf '\\a'"],
    ids=["tool", "interpreter-without-inline-code", "bell"],
)
def test_uninstall_g_is_not_blocked_by_a_user_hook_with_a_backslash_path(
    tmp_path: Path, apm_binary_path: Path, command: str
) -> None:
    """#7681: ``C:\\tools\\lint.exe`` runs no script of the bundle."""
    world, home, script = _beside_a_user_hook(tmp_path, apm_binary_path, lambda _script: command)

    text = output(world.apm("uninstall", "-g", _NAME))

    assert not script.exists(), text
    assert _bundle_traces(home, home / ".claude") == [], text
    kept = json.loads((home / ".claude/settings.json").read_text(encoding="utf-8"))["hooks"]
    assert kept == {"Stop": [{"hooks": [{"type": "command", "command": command}]}]}


def _git_bash(path: str) -> str:
    """*path* as Git Bash spells it: ``C:/x`` is ``/c/x``, a POSIX path is itself."""
    return re.sub(r"^([A-Za-z]):", lambda drive: f"/{drive[1].lower()}", path)


@pytest.mark.windows_compat
@pytest.mark.parametrize(
    "spell",
    [
        lambda script: '"' + script.replace("/", "\\") + '"',
        lambda script: "bash " + script.replace(" ", "\\ "),
        lambda script: f'bash "{_git_bash(script)}"',
        lambda _script: "printf 'start\\x2esh' | xargs sh",
        lambda _script: "python -c \"import os; os.system('sh ' + 'st\\x61' 'rt.sh')\"",
        lambda _script: "python -c \"import os; os.system('sh ' + 'sta' + 'rt.sh')\"",
    ],
    ids=[
        "quoted-backslashes",
        "escaped-space",
        "git-bash-drive",
        "printf-escape",
        "inline-code-escape",
        "inline-code-concatenation",
    ],
)
def test_uninstall_g_keeps_a_script_a_user_hook_runs(
    tmp_path: Path, apm_binary_path: Path, spell: Callable[[str], str]
) -> None:
    """#7681: a hook that may run the script, by any reading of a backslash or in code, keeps it."""
    world, home, script = _beside_a_user_hook(tmp_path, apm_binary_path, spell)
    before = _snapshot(home, home / ".claude")

    result = world.apm("uninstall", "-g", _NAME, expect=None)
    text = output(result)

    assert script.is_file(), f"uninstall removed a script a user hook runs:\n{text}"
    assert result.returncode == 1, text
    assert "Remove or repair those files, then retry" in text, text
    assert _snapshot(home, home / ".claude") == before, text


@pytest.mark.windows_compat
@pytest.mark.parametrize("proof", ["edited", "no-recorded-hash"])
def test_uninstall_g_still_refuses_an_unproven_script_beside_a_backslash_hook(
    tmp_path: Path, apm_binary_path: Path, proof: str
) -> None:
    """#7681: clearing the user's hook leaves the script itself to be proven."""
    world, home, script = _beside_a_user_hook(
        tmp_path, apm_binary_path, lambda _script: "C:\\tools\\lint.exe"
    )
    if proof == "edited":
        script.write_text("#!/bin/sh\necho mine\n", encoding="ascii")
    else:
        lock = home / ".apm/apm.lock.yaml"
        data = load_yaml(lock)
        row = script.relative_to(home).as_posix()
        del data["local_deployed_file_hashes"][row]
        for deployment in data["deployments"]:
            if deployment["value"] == row:
                del deployment["content_hash"]
        dump_yaml(data, lock)
    before = _snapshot(home, home / ".claude")
    script_bytes = script.read_bytes()

    result = world.apm("uninstall", "-g", _NAME, expect=None)
    text = output(result)

    assert result.returncode == 1, text
    assert "start.sh" in text and "settings.json" not in text, text
    assert script.read_bytes() == script_bytes, text
    assert _snapshot(home, home / ".claude") == before, text
