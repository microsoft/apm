"""A user-scope hook entry an earlier release recorded under the package's last name
segment is matched through the lock that owns the package.

PROMISE: P-INV-I4 -- once the executables gate withholds a package's hooks (no
approval, ``apm deny``, an approval withdrawn), the next ``apm install -g`` removes
the entry an earlier release merged into ``~/.claude/settings.json`` for that package,
and its script, and says so; ``apm uninstall -g`` does the same. That release recorded
the entry in ``~/.claude/apm-hooks.json`` under the plain package name, which is
proven unambiguous by the user lock in ``$APM_HOME`` (source: hook_ownership.py,
``legacy_source_marker_is_unambiguous``).
PROMISE: P-INV-I2 -- a repeat ``apm install -g`` never adds an entry beside the one
an earlier release wrote, and changes no bytes once converged.
PROMISE: P-INV-I7 -- an entry APM cannot prove it wrote (the user's own hook, an
edited entry, a name two user dependencies share, a project rooted at HOME) is kept.
CELL: OP=install,approve,deny,uninstall SCOPE=user SRC=git PRIM=hook TGT=claude
DEPLOYED=earlier-release-record GATE={withheld,denied,withdrawn,approved,off}
"""

from __future__ import annotations

import json

import pytest

from apm_cli.hook_contract import display_hook_command
from tests.lifecycle import driver
from tests.lifecycle.world import World, use_policy
from tests.lifecycle.world.services import ORG

pytestmark = [pytest.mark.e2e, pytest.mark.promise("P-INV-I4", "P-INV-I2", "P-INV-I7")]

_LEAF = "p-hookrec"
_PACKAGE = f"{ORG}/{_LEAF}"
_SCRIPT = f".claude/hooks/{_LEAF}/scripts/hello.sh"
_INLINE = f"echo {_LEAF}"
_TWIN = f"twinorg/{_LEAF}"
_USER_HOOK = {"matcher": "Edit", "hooks": [{"type": "command", "command": "echo mine"}]}
_GATES = {
    "off": "",
    # Turned on after the earlier release deployed the hook, nothing approved.
    "withheld": "executables:\n  allow: {}\n",
    # An approval the earlier release honoured, since taken out of apm.yml.
    "withdrawn": "executables: {}\n",
    # That approval still in apm.yml, for `apm deny` to override.
    "approved-before": f"allowExecutables:\n  {_PACKAGE}:\n    hooks: true\n",
    # Only the second dependency sharing the plain name is approved.
    "twin-allowed": f"executables:\n  allow:\n    {_TWIN}: {{hooks: true}}\n",
}


def _publish(world: World, kind: str, owner: str = ORG, command: str = _INLINE) -> str:
    """Serve ``<owner>/p-hookrec`` with one PreToolUse hook (inline or a script)."""
    src = _package(world.root / f"{owner}-{_LEAF}", kind, command)
    world.services.publish(f"{owner}/{_LEAF}", src)
    return f"{owner}/{_LEAF}"


def _package(src, kind: str, command: str = _INLINE):
    (src / ".apm" / "hooks").mkdir(parents=True)
    if kind == "script":
        (src / "scripts").mkdir()
        (src / "scripts" / "hello.sh").write_text("#!/bin/sh\necho hello\n", encoding="ascii")
        (src / "scripts" / "hello.sh").chmod(0o755)
        command = "${CLAUDE_PLUGIN_ROOT}/scripts/hello.sh"
    hook = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]}
    (src / ".apm" / "hooks" / "session.json").write_text(
        json.dumps({"hooks": hook}), encoding="ascii"
    )
    (src / "apm.yml").write_text(f"name: {_LEAF}\nversion: 1.0.0\n", encoding="ascii")
    return src


def _manifest(world: World) -> None:
    world.apm_home.mkdir(parents=True, exist_ok=True)
    (world.apm_home / "apm.yml").write_text(
        "name: user\nversion: 1.0.0\ntargets: [claude]\n", encoding="ascii"
    )


def _entry(command: str) -> dict:
    return {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}


def _write_record(world: World, entries: list[dict], records: list[tuple[dict, str]]) -> None:
    """Write ``~/.claude/settings.json`` as the earlier release left it: the user's
    setting and own hook, then *entries* with no marker; and the ``apm-hooks.json``
    sidecar holding *records* (entry, the owner name it was recorded under)."""
    claude = world.home / ".claude"
    claude.mkdir(exist_ok=True)
    settings = {"theme": "dark", "hooks": {"PreToolUse": [_USER_HOOK, *entries]}}
    (claude / "settings.json").write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    sidecar = {"PreToolUse": [{**entry, "_apm_source": owner} for entry, owner in records]}
    (claude / "apm-hooks.json").write_text(json.dumps(sidecar, indent=2) + "\n", encoding="utf-8")


def _commands(world: World) -> list[str]:
    settings = world.home / ".claude" / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8")) if settings.is_file() else {}
    return [
        hook["command"]
        for entries in (data.get("hooks") or {}).values()
        for entry in entries
        for hook in entry.get("hooks", [])
    ]


def _user_content(world: World) -> dict:
    """settings.json without the package's entries: the user's setting and hook."""
    data = json.loads((world.home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    hooks = data.get("hooks") or {}
    return {
        "theme": data.get("theme"),
        "user_hooks": [e for entries in hooks.values() for e in entries if e == _USER_HOOK],
    }


_USER_CONTENT = {"theme": "dark", "user_hooks": [_USER_HOOK]}


def _said(result) -> str:
    return f"rc={result.returncode}\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"


def _settings_bytes(world: World) -> bytes:
    return (world.home / ".claude" / "settings.json").read_bytes()


def _start(world: World, kind: str, gate: str, copies: int = 1, twin: bool = False) -> str:
    """Deploy the package as the earlier release did, then leave its state on disk:
    *copies* identical entries in settings.json, the first recorded in the sidecar
    under the plain package name and any further one under the full name, and the
    lock row (with the hook script) in ``$APM_HOME``. *gate* then governs apm.yml.
    With *twin*, a second user dependency ``twinorg/p-hookrec`` (its own command)
    is installed too.
    Returns the entry's command."""
    use_policy(world, "allow")
    packages = [_publish(world, kind)]
    if twin:
        packages.append(_publish(world, "inline", owner="twinorg", command="echo twinorg"))
    _manifest(world)
    for package in packages:
        installed = driver.run(world, ("install", f"{package}#v1.0.0"), scope="user")
        assert installed.returncode == 0, _said(installed)
    manifest = world.apm_home / "apm.yml"
    manifest.write_text(manifest.read_text(encoding="utf-8") + _GATES[gate], encoding="utf-8")
    command = _INLINE
    if kind == "script":
        command = str((world.home / _SCRIPT).resolve())
    entry = _entry(command)
    records = [(entry, _LEAF), (entry, _PACKAGE)][: min(copies, 2)]
    _write_record(world, [entry] * copies, records)
    return command


def _run(world: World, *argv: str):
    result = driver.run(world, argv, scope="user")
    assert result.returncode == 0, _said(result)
    return result


_RETIRED = f"Retired 1 hook entry that {_PACKAGE} no longer ships"
_RETIRED_WHERE = "~/.claude/settings.json: PreToolUse (matcher Bash)"


@pytest.mark.parametrize(
    "kind,gate", [("inline", "withheld"), ("script", "withheld"), ("inline", "withdrawn")]
)
def test_a_withheld_package_loses_the_entry_recorded_under_its_plain_name(
    lifecycle_world: World, kind: str, gate: str
) -> None:
    world = lifecycle_world
    command = _start(world, kind, gate)
    assert _commands(world).count(command) == 1
    assert (world.home / _SCRIPT).is_file() is (kind == "script")

    retired = driver.run(world, ("install",), scope="user")

    assert retired.returncode == 0, _said(retired)
    assert _commands(world).count(command) == 0, _said(retired)
    assert _RETIRED in retired.stdout, _said(retired)
    assert _RETIRED_WHERE in retired.stdout, _said(retired)
    assert _user_content(world) == _USER_CONTENT
    assert not (world.home / _SCRIPT).exists()
    converged = _settings_bytes(world)
    again = driver.run(world, ("install",), scope="user")
    assert again.returncode == 0, _said(again)
    assert _settings_bytes(world) == converged
    assert "Retired" not in again.stdout, _said(again)


@pytest.mark.parametrize("gate", ["withheld", "approved-before"])
def test_deny_retires_the_entry_recorded_under_the_plain_name(
    lifecycle_world: World, gate: str
) -> None:
    world = lifecycle_world
    command = _start(world, "inline", gate)
    assert _commands(world).count(command) == 1

    _run(world, "deny", _PACKAGE)
    retired = driver.run(world, ("install",), scope="user")

    assert retired.returncode == 0, _said(retired)
    assert _commands(world).count(command) == 0, _said(retired)
    assert _RETIRED in retired.stdout, _said(retired)
    assert _user_content(world) == _USER_CONTENT


def test_approve_keeps_one_entry_and_a_later_deny_removes_it(lifecycle_world: World) -> None:
    world = lifecycle_world
    command = _start(world, "inline", "withheld")
    assert _commands(world).count(command) == 1

    _run(world, "approve", _PACKAGE)
    approved = driver.run(world, ("install",), scope="user")
    assert approved.returncode == 0, _said(approved)
    assert _commands(world).count(command) == 1, _said(approved)
    converged = _settings_bytes(world)
    again = driver.run(world, ("install",), scope="user")
    assert again.returncode == 0, _said(again)
    assert _settings_bytes(world) == converged

    _run(world, "deny", _PACKAGE)
    denied = driver.run(world, ("install",), scope="user")

    assert denied.returncode == 0, _said(denied)
    assert _commands(world).count(command) == 0, _said(denied)
    assert _RETIRED in denied.stdout, _said(denied)
    assert _user_content(world) == _USER_CONTENT


def test_approve_then_uninstall_leaves_no_entry(lifecycle_world: World) -> None:
    world = lifecycle_world
    command = _start(world, "inline", "withheld")
    assert _commands(world).count(command) == 1
    _run(world, "approve", _PACKAGE)
    _run(world, "install")

    removed = driver.run(world, ("uninstall", _PACKAGE), scope="user")

    assert removed.returncode == 0, _said(removed)
    assert _commands(world).count(command) == 0, _said(removed)
    assert "Kept" not in removed.stdout, _said(removed)
    assert _user_content(world) == _USER_CONTENT


@pytest.mark.parametrize("copies", [1, 2, 3])
def test_a_repeat_install_never_adds_an_entry(lifecycle_world: World, copies: int) -> None:
    world = lifecycle_world
    command = _start(world, "inline", "off", copies=copies)
    assert _commands(world).count(command) == copies

    counts = []
    for _ in range(3):
        installed = driver.run(world, ("install",), scope="user")
        assert installed.returncode == 0, _said(installed)
        counts.append(_commands(world).count(command))
    settled = _settings_bytes(world)
    last = driver.run(world, ("install",), scope="user")

    assert last.returncode == 0, _said(last)
    assert max(counts) <= copies, counts
    assert counts[-1] >= 1, counts
    if copies == 1:
        assert counts == [1, 1, 1], counts
    assert _settings_bytes(world) == settled
    assert _user_content(world) == _USER_CONTENT


def test_three_identical_entries_lose_only_the_one_the_record_proves(
    lifecycle_world: World,
) -> None:
    """One of the three may be the user's own copy: the two sidecar records name one
    package, so a withheld install removes exactly one entry."""
    world = lifecycle_world
    command = _start(world, "inline", "withheld", copies=3)
    assert _commands(world).count(command) == 3

    retired = driver.run(world, ("install",), scope="user")

    assert retired.returncode == 0, _said(retired)
    assert _commands(world).count(command) == 2, _said(retired)
    assert _user_content(world) == _USER_CONTENT


def test_an_edited_entry_is_kept(lifecycle_world: World) -> None:
    """The record no longer matches the entry on disk, so APM cannot prove it wrote it."""
    world = lifecycle_world
    _start(world, "inline", "withheld")
    edited = _entry(f"{_INLINE} --edited")
    _write_record(world, [edited], [(_entry(_INLINE), _LEAF)])
    assert _commands(world).count(f"{_INLINE} --edited") == 1

    kept = driver.run(world, ("install",), scope="user")

    assert kept.returncode == 0, _said(kept)
    assert _commands(world).count(f"{_INLINE} --edited") == 1, _said(kept)
    assert "Retired" not in kept.stdout, _said(kept)
    assert _user_content(world) == _USER_CONTENT


def test_a_plain_name_two_user_dependencies_share_stays_unattributed(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    command = _start(world, "inline", "twin-allowed", twin=True)
    assert _commands(world).count(command) == 1

    kept = driver.run(world, ("install",), scope="user")

    assert kept.returncode == 0, _said(kept)
    assert _commands(world).count(command) == 1, _said(kept)
    assert "Retired" not in kept.stdout, _said(kept)
    assert "settings.json" in kept.stdout, _said(kept)
    assert _user_content(world) == _USER_CONTENT


def test_a_home_folder_project_record_under_the_same_plain_name_is_kept(
    lifecycle_world: World,
) -> None:
    """A project rooted at HOME shares ``~/.claude``; its dependency
    ``homeorg/p-hookrec`` recorded its own entry under the same plain name."""
    world = lifecycle_world
    command = _start(world, "inline", "withheld")
    (world.home / "apm.lock.yaml").write_text(
        "lockfile_version: '1'\ndependencies:\n- repo_url: homeorg/p-hookrec\n",
        encoding="ascii",
    )
    ours = _entry(command)
    theirs = _entry("${CLAUDE_PROJECT_DIR}/.claude/hooks/p-hookrec/run.sh")
    _write_record(world, [ours, theirs], [(ours, _LEAF), (theirs, _LEAF)])
    lock_before = (world.home / "apm.lock.yaml").read_bytes()
    assert _commands(world).count(theirs["hooks"][0]["command"]) == 1

    kept = driver.run(world, ("install",), scope="user")

    assert kept.returncode == 0, _said(kept)
    assert _commands(world).count(theirs["hooks"][0]["command"]) == 1, _said(kept)
    assert (world.home / "apm.lock.yaml").read_bytes() == lock_before
    assert _user_content(world) == _USER_CONTENT


# An earlier release wrote the marker inline: 0.12.0 and 0.13.0 put the plain
# package name on the entry itself and kept no sidecar; tools that keep their
# markers on disk still do, beside the sidecar record. Such an entry is APM's
# only while its content is what APM recorded or installs for the package now.
_MINE = "echo mine2"
_PATHS = {
    # (gate apm.yml holds, commands run before the install under test)
    "withheld": ("withheld", ()),
    "deny": ("approved-before", (("deny", _PACKAGE),)),
    "approved": ("approved-before", ()),
    "off": ("off", ()),
}


def _marked(entry: dict) -> dict:
    return {**entry, "_apm_source": _LEAF}


def _content(entries: list[dict]) -> list[dict]:
    """The entries as they run: the ``_apm_source`` marker may move to the sidecar."""
    return [{k: v for k, v in e.items() if k != "_apm_source"} for e in entries]


def _timed(entry: dict) -> dict:
    return {**entry, "hooks": [{**entry["hooks"][0], "timeout": 30}]}


def _start_marked(world: World, path: str, on_disk: dict, record: dict | None) -> None:
    """The package as installed, then settings.json holding *on_disk* with the plain
    name inline; the sidecar holds *record* under that name, or nothing."""
    gate, steps = _PATHS[path]
    _start(world, "inline", gate)
    _write_record(world, [_marked(on_disk)], [(record, _LEAF)] if record else [])
    for step in steps:
        _run(world, *step)


def _flat(stdout: str) -> str:
    return " ".join(stdout.split())


def _kept_lines(stdout: str, command: str) -> list[str]:
    lines = _flat(stdout).replace("Kept ", "\nKept ").split("\n")
    return [line for line in lines if line.startswith("Kept") and command in line]


_GATE = "the executables gate withholds"


def _withheld_lines(stdout: str, event: str) -> list[str]:
    """The kept line for an entry that matches the withheld package's hook."""
    lines = _flat(stdout).replace("Kept ", "\nKept ").split("\n")
    mark = f"settings.json: {event}: it matches {_LEAF}'s hook"
    return [line for line in lines if line.startswith("Kept") and mark in line]


def _naming(command: str) -> str:
    return (
        "Kept a hook entry in ~/.claude/settings.json marked for "
        f"{_PACKAGE} (PreToolUse, matcher Bash: {command}): it does not match what "
        f"{_PACKAGE} would install now, so APM left it in place, and it may still "
        "run. If you do not want it to run, remove it from ~/.claude/settings.json."
    )


def _assert_kept_and_named(world: World, result, command: str, before: bytes) -> None:
    assert result.returncode == 0, _said(result)
    assert "Retired" not in result.stdout, _said(result)
    assert _settings_bytes(world) == before, _said(result)
    assert _flat(result.stdout).count(_naming(command)) == 1, _said(result)
    assert len(_kept_lines(result.stdout, command)) == 1, _said(result)
    # One line per kept entry: never also the line for an entry APM has no record of.
    assert "APM has no record of writing this entry" not in result.stdout, _said(result)


@pytest.mark.parametrize(
    "path,change,record",
    [
        ("withheld", "command", True),
        ("deny", "command", True),
        ("withheld", "timeout", True),
        ("deny", "command", False),
        ("withheld", "timeout", False),
    ],
)
def test_a_changed_entry_marked_with_the_plain_name_is_kept_and_named(
    lifecycle_world: World, path: str, change: str, record: bool
) -> None:
    world = lifecycle_world
    recorded = _entry(_INLINE)
    on_disk = _entry(_MINE) if change == "command" else _timed(recorded)
    _start_marked(world, path, on_disk, recorded if record else None)
    before = _settings_bytes(world)
    command = on_disk["hooks"][0]["command"]

    kept = driver.run(world, ("install",), scope="user")

    _assert_kept_and_named(world, kept, command, before)
    again = driver.run(world, ("install",), scope="user")
    _assert_kept_and_named(world, again, command, before)


@pytest.mark.parametrize("path", ["approved", "off"])
@pytest.mark.parametrize("record", [True, False])
def test_an_install_keeps_a_changed_entry_beside_the_package_entry(
    lifecycle_world: World, path: str, record: bool
) -> None:
    """As 1.0.0 does: the user's change stays and the package's entry is added once."""
    world = lifecycle_world
    recorded = _entry(_INLINE)
    _start_marked(world, path, _entry(_MINE), recorded if record else None)

    installed = driver.run(world, ("install",), scope="user")

    assert installed.returncode == 0, _said(installed)
    assert _commands(world).count(_MINE) == 1, _said(installed)
    assert _commands(world).count(_INLINE) == 1, _said(installed)
    assert "Retired" not in installed.stdout, _said(installed)
    assert len(_kept_lines(installed.stdout, _MINE)) == 1, _said(installed)
    assert _user_content(world) == _USER_CONTENT
    settled = _settings_bytes(world)
    again = driver.run(world, ("install",), scope="user")
    assert again.returncode == 0, _said(again)
    assert _settings_bytes(world) == settled, _said(again)
    assert _commands(world).count(_MINE) == 1, _said(again)


def test_an_entry_from_an_older_package_version_is_kept_and_named(
    lifecycle_world: World,
) -> None:
    """No record, and not what the package installs now: APM cannot show it wrote it."""
    world = lifecycle_world
    older = _entry("echo p-hookrec-0.9")
    _start_marked(world, "withheld", older, None)
    before = _settings_bytes(world)

    kept = driver.run(world, ("install",), scope="user")

    _assert_kept_and_named(world, kept, "echo p-hookrec-0.9", before)
    # The printed step works: once the entry is gone, nothing is kept or named.
    data = json.loads(before)
    data["hooks"]["PreToolUse"] = [_USER_HOOK]
    (world.home / ".claude" / "settings.json").write_text(json.dumps(data), encoding="utf-8")
    quiet = driver.run(world, ("install",), scope="user")
    assert quiet.returncode == 0, _said(quiet)
    assert not _kept_lines(quiet.stdout, "p-hookrec"), _said(quiet)


@pytest.mark.parametrize("record", [True, False])
def test_an_unchanged_entry_marked_with_the_plain_name_is_retired(
    lifecycle_world: World, record: bool
) -> None:
    world = lifecycle_world
    recorded = _entry(_INLINE)
    _start_marked(world, "withheld", recorded, recorded if record else None)

    retired = driver.run(world, ("install",), scope="user")

    assert retired.returncode == 0, _said(retired)
    assert _commands(world).count(_INLINE) == 0, _said(retired)
    assert _RETIRED in retired.stdout, _said(retired)
    assert not _kept_lines(retired.stdout, _INLINE), _said(retired)
    assert _user_content(world) == _USER_CONTENT


# 0.12.0 and 0.13.0 kept no sidecar, and wrote APM's own script path relative to HOME.
_OLD_SCRIPT = f".claude/hooks/{_LEAF}/scripts/hello.sh"


def _start_early(world: World, kind: str, path: str, on_disk: dict) -> None:
    """The package as installed, then settings.json as 0.12.0 left it: *on_disk*
    with the plain name inline, and no ``apm-hooks.json``."""
    gate, steps = _PATHS[path]
    _start(world, kind, gate)
    _write_record(world, [_marked(on_disk)], [])
    (world.home / ".claude" / "apm-hooks.json").unlink()
    for step in steps:
        _run(world, *step)


@pytest.mark.parametrize("path", ["withheld", "deny"])
@pytest.mark.parametrize("kind", ["inline", "script"])
def test_an_unchanged_entry_an_early_release_wrote_is_retired(
    lifecycle_world: World, kind: str, path: str
) -> None:
    world = lifecycle_world
    command = _OLD_SCRIPT if kind == "script" else _INLINE
    _start_early(world, kind, path, _entry(command))

    retired = driver.run(world, ("install",), scope="user")

    assert retired.returncode == 0, _said(retired)
    assert _commands(world).count(command) == 0, _said(retired)
    assert _RETIRED in retired.stdout, _said(retired)
    assert not _kept_lines(retired.stdout, command), _said(retired)
    assert _user_content(world) == _USER_CONTENT
    converged = _settings_bytes(world)
    again = driver.run(world, ("install",), scope="user")
    assert again.returncode == 0, _said(again)
    assert _settings_bytes(world) == converged, _said(again)
    assert "Retired" not in again.stdout, _said(again)


@pytest.mark.parametrize(
    "path,change",
    [
        ("withheld", "timeout"),
        ("withheld", "argument"),
        ("withheld", "own-script"),
        ("withheld", "tilde"),
        ("deny", "argument"),
    ],
)
def test_a_changed_script_entry_an_early_release_wrote_is_kept_and_named(
    lifecycle_world: World, path: str, change: str
) -> None:
    world = lifecycle_world
    on_disk = {
        "timeout": _timed(_entry(_OLD_SCRIPT)),
        "argument": _entry(f"{_OLD_SCRIPT} --verbose"),
        "own-script": _entry(".claude/hooks/mine/scripts/hello.sh"),
        "tilde": _entry(f"~/{_OLD_SCRIPT}"),
    }[change]
    _start_early(world, "script", path, on_disk)
    before = _settings_bytes(world)
    command = on_disk["hooks"][0]["command"]
    # The line shows the owner's display form: an argument or a home path is masked.
    shown = display_hook_command(command)

    kept = driver.run(world, ("install",), scope="user")

    _assert_kept_and_named(world, kept, shown, before)
    assert _commands(world).count(command) == 1, _said(kept)
    assert _commands(world).count(_OLD_SCRIPT) == (1 if change == "timeout" else 0), _said(kept)
    again = driver.run(world, ("install",), scope="user")
    _assert_kept_and_named(world, again, shown, before)


@pytest.mark.parametrize("edited", [True, False])
def test_two_approved_installs_leave_one_package_entry(
    lifecycle_world: World, edited: bool
) -> None:
    """An edit stays beside ONE fresh entry; an unchanged entry ends as ONE entry."""
    world = lifecycle_world
    command = f"{_OLD_SCRIPT} --verbose" if edited else _OLD_SCRIPT
    _start_early(world, "script", "approved", _entry(command))

    first = driver.run(world, ("install",), scope="user")
    second = driver.run(world, ("install",), scope="user")

    assert first.returncode == 0, _said(first)
    assert second.returncode == 0, _said(second)
    scripts = [c for c in _commands(world) if c.endswith("/scripts/hello.sh")]
    assert len(scripts) == 1, _said(second)
    assert _commands(world).count(command) == (1 if edited else 0), _said(second)
    shown = display_hook_command(command)
    assert len(_kept_lines(first.stdout, shown)) == (1 if edited else 0), _said(first)
    assert _user_content(world) == _USER_CONTENT


def test_a_changed_entry_marked_with_the_full_name_is_still_retired(
    lifecycle_world: World,
) -> None:
    """Only the plain name needs the content check: the full name stays as before."""
    world = lifecycle_world
    _start(world, "inline", "withheld")
    on_disk = {**_entry(_MINE), "_apm_source": _PACKAGE}
    _write_record(world, [on_disk], [(_entry(_INLINE), _PACKAGE)])

    retired = driver.run(world, ("install",), scope="user")

    assert retired.returncode == 0, _said(retired)
    assert _commands(world).count(_MINE) == 0, _said(retired)
    assert not _kept_lines(retired.stdout, _MINE), _said(retired)
    assert _user_content(world) == _USER_CONTENT


def _write_events(world: World, events: dict[str, list[dict]], records: list[dict]) -> None:
    """settings.json holding *events* (plain name inline); sidecar records under PreToolUse."""
    claude = world.home / ".claude"
    hooks = {"PreToolUse": [_USER_HOOK]}
    for event, entries in events.items():
        hooks.setdefault(event, []).extend(_marked(e) for e in entries)
    settings = {"theme": "dark", "hooks": hooks}
    (claude / "settings.json").write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    sidecar = {"PreToolUse": [{**r, "_apm_source": _LEAF} for r in records]}
    (claude / "apm-hooks.json").write_text(json.dumps(sidecar, indent=2) + "\n", encoding="utf-8")


def _slot_lines(stdout: str, slot: str) -> list[str]:
    return [line for line in _kept_lines(stdout, _INLINE) if f"({slot}, matcher Bash:" in line]


@pytest.mark.parametrize("path", ["withheld", "deny", "approved"])
def test_an_entry_moved_to_another_event_is_kept_and_named(
    lifecycle_world: World, path: str
) -> None:
    """The record proves the entry only under the event it was recorded for."""
    world = lifecycle_world
    gate, steps = _PATHS[path]
    _start(world, "inline", gate)
    _write_events(world, {"PostToolUse": [_entry(_INLINE)]}, [_entry(_INLINE)])
    for step in steps:
        _run(world, *step)
    before = json.loads(_settings_bytes(world))["hooks"]["PostToolUse"]

    result = driver.run(world, ("install",), scope="user")

    assert result.returncode == 0, _said(result)
    after = json.loads(_settings_bytes(world))
    assert _content(after["hooks"]["PostToolUse"]) == _content(before), _said(result)
    # The marker may move to the sidecar, but none is added to an entry (C13 gate a).
    assert all("_apm_source" not in e or e in before for e in after["hooks"]["PostToolUse"])
    assert len(_slot_lines(result.stdout, "PostToolUse")) == 1, _said(result)
    assert len(_kept_lines(result.stdout, _INLINE)) == 1, _said(result)
    pre = [e for e in after["hooks"].get("PreToolUse", []) if e != _USER_HOOK]
    assert len(pre) == (1 if path == "approved" else 0), _said(result)
    assert _user_content(world) == _USER_CONTENT


def test_identical_copies_under_two_events_are_decided_per_event(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _start(world, "inline", "approved-before")
    copy = _entry(_INLINE)
    _write_events(world, {"PreToolUse": [copy], "PostToolUse": [copy]}, [copy])
    post = json.loads(_settings_bytes(world))["hooks"]["PostToolUse"]

    result = driver.run(world, ("install",), scope="user")

    assert result.returncode == 0, _said(result)
    after = json.loads(_settings_bytes(world))["hooks"]
    assert _content(after["PostToolUse"]) == _content(post), _said(result)
    assert all("_apm_source" not in e or e in post for e in after["PostToolUse"]), _said(result)
    pre = [e for e in after["PreToolUse"] if e != _USER_HOOK]
    assert [h["command"] for e in pre for h in e["hooks"]] == [_INLINE], _said(result)
    assert len(_slot_lines(result.stdout, "PostToolUse")) == 1, _said(result)
    assert not _slot_lines(result.stdout, "PreToolUse"), _said(result)


_UNREADABLE = (
    "Kept the hook entries in .claude/settings.json: .claude/apm-hooks.json is unreadable, "
    "so APM cannot prove which hook entries APM wrote in .claude/settings.json; all kept."
)


def test_unreadable_hook_records_neither_prove_nor_block_the_current_render(
    lifecycle_world: World,
) -> None:
    """With the records unreadable, APM keeps every entry without comparing any: the
    entry equal to the current render stays beside the edited one, and the run says
    once that it kept them all."""
    world = lifecycle_world
    _start_marked(world, "deny", _entry(_INLINE), _entry(_INLINE))
    data = json.loads(_settings_bytes(world))
    data["hooks"]["PreToolUse"].append(_marked(_entry(_MINE)))
    (world.home / ".claude" / "settings.json").write_text(json.dumps(data), encoding="utf-8")
    sidecar = world.home / ".claude" / "apm-hooks.json"
    sidecar.unlink()
    sidecar.mkdir()

    result = driver.run(world, ("install",), scope="user")

    assert result.returncode == 0, _said(result)
    assert _commands(world).count(_INLINE) == 1, _said(result)
    assert _commands(world).count(_MINE) == 1, _said(result)
    assert "Retired" not in result.stdout, _said(result)
    assert not _kept_lines(result.stdout, _INLINE), _said(result)
    assert _flat(result.stdout).count(_UNREADABLE) == 1, _said(result)
    # Unreadable records: nothing is compared, so no entry is called a mismatch.
    assert _naming(_MINE) not in _flat(result.stdout), _said(result)
    assert "does not match" not in _flat(result.stdout), _said(result)
    assert _user_content(world) == _USER_CONTENT


@pytest.mark.parametrize("path", ["deny", "approved"])
def test_an_entry_equal_to_the_current_render_is_proven_beside_an_older_record(
    lifecycle_world: World, path: str
) -> None:
    """Records add proof and never block one: the render alone proves the entry."""
    world = lifecycle_world
    _start_marked(world, path, _entry(_INLINE), _entry("echo p-hookrec-0.9"))

    first = driver.run(world, ("install",), scope="user")
    second = driver.run(world, ("install",), scope="user")

    assert first.returncode == 0, _said(first)
    assert second.returncode == 0, _said(second)
    assert _commands(world).count(_INLINE) == (1 if path == "approved" else 0), _said(second)
    assert not _kept_lines(first.stdout, _INLINE), _said(first)
    if path == "deny":
        assert _RETIRED in first.stdout, _said(first)
    assert _user_content(world) == _USER_CONTENT


@pytest.mark.parametrize("argv", [("install", "--dry-run"), ("audit",)])
def test_a_command_that_only_looks_names_no_kept_entry(
    lifecycle_world: World, argv: tuple[str, ...]
) -> None:
    world = lifecycle_world
    _start_marked(world, "withheld", _entry(_MINE), _entry(_INLINE))
    before = _settings_bytes(world)

    # apm audit has no -g form: it reads the user manifest from APM_HOME (#7497).
    looked = driver.run(world, argv, scope="apm-home" if argv[0] == "audit" else "user")

    assert _settings_bytes(world) == before, _said(looked)
    assert "marked for" not in looked.stdout + looked.stderr, _said(looked)
    assert "incomplete" not in (looked.stdout + looked.stderr).lower(), _said(looked)
    real = driver.run(world, ("install",), scope="user")
    _assert_kept_and_named(world, real, _MINE, before)


def test_an_early_release_entry_goes_after_an_approved_install_then_deny(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _start_early(world, "script", "approved", _entry(_OLD_SCRIPT))

    _run(world, "install")
    _run(world, "deny", _PACKAGE)
    retired = driver.run(world, ("install",), scope="user")

    assert retired.returncode == 0, _said(retired)
    assert not [c for c in _commands(world) if c.endswith("/scripts/hello.sh")], _said(retired)
    assert not _kept_lines(retired.stdout, "hello.sh"), _said(retired)
    assert _user_content(world) == _USER_CONTENT


def test_an_early_entry_for_a_tool_the_package_no_longer_renders_for_still_goes(
    lifecycle_world: World,
) -> None:
    """Windsurf: today's build deploys nothing for the package there, so its 0.12.0
    entry is not gated and goes on deny + install, as in 1.0.0."""
    world = lifecycle_world
    _start(world, "inline", "approved-before")
    manifest = world.apm_home / "apm.yml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace("[claude]", "[claude, windsurf]"),
        encoding="utf-8",
    )
    windsurf = world.home / ".codeium" / "windsurf"
    windsurf.mkdir(parents=True, exist_ok=True)
    hooks = windsurf / "hooks.json"
    hooks.write_text(
        json.dumps({"hooks": {"PreToolUse": [_marked(_entry(_INLINE))]}}, indent=2) + "\n",
        encoding="utf-8",
    )
    _run(world, "deny", _PACKAGE)

    retired = driver.run(world, ("install",), scope="user")

    assert retired.returncode == 0, _said(retired)
    text = hooks.read_text(encoding="utf-8") if hooks.exists() else ""
    assert _INLINE not in text, _said(retired)
    assert not _kept_lines(retired.stdout, _INLINE), _said(retired)


def _gemini_commands(world: World) -> list[str]:
    settings = world.home / ".gemini" / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8")) if settings.is_file() else {}
    return [
        hook.get("command")
        for entries in (data.get("hooks") or {}).values()
        for entry in entries
        for hook in entry.get("hooks", [])
    ]


def test_an_early_gemini_entry_adds_no_copy_beyond_the_release_before(
    lifecycle_world: World,
) -> None:
    """Gemini 0.24.1 wrote matcher ``Bash``; today's render writes ``run_shell_command``.
    The old entry is kept and named, and repeated approved installs leave no more
    copies than 1.0.0 did (two: the old entry and the package's own)."""
    world = lifecycle_world
    _start(world, "inline", "approved-before")
    manifest = world.apm_home / "apm.yml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace("[claude]", "[claude, gemini]"),
        encoding="utf-8",
    )
    gemini = world.home / ".gemini"
    gemini.mkdir(parents=True, exist_ok=True)
    settings = gemini / "settings.json"
    settings.write_text(
        json.dumps({"hooks": {"BeforeTool": [_marked(_entry(_INLINE))]}}, indent=2) + "\n",
        encoding="utf-8",
    )

    first = driver.run(world, ("install",), scope="user")
    second = driver.run(world, ("install",), scope="user")

    assert first.returncode == 0, _said(first)
    assert second.returncode == 0, _said(second)
    assert _gemini_commands(world).count(_INLINE) <= 2, _said(second)
    assert '"matcher": "Bash"' in settings.read_text(encoding="utf-8"), _said(second)
    named = [line for line in _kept_lines(first.stdout, _INLINE) if "~/.gemini/" in line]
    assert len(named) == 1, _said(first)
    assert "BeforeTool, matcher Bash" in named[0], _said(first)
    assert "and it may still run" in named[0], _said(first)


def test_an_entry_is_kept_and_named_when_the_package_cannot_be_read(
    lifecycle_world: World,
) -> None:
    """With no record and the package's hook file unreadable, nothing proves the
    entry: it stays byte-same and the line says APM could not read the package. The
    lock carries the hash of the broken tree, so install does not download it again."""
    from apm_cli.utils.content_hash import compute_package_hash

    world = lifecycle_world
    _start_marked(world, "deny", _entry(_INLINE), None)
    package_dir = world.apm_home / "apm_modules" / ORG / _LEAF
    source = package_dir / ".apm" / "hooks" / "session.json"
    assert source.is_file()
    lock = world.apm_home / "apm.lock.yaml"
    locked = compute_package_hash(package_dir)
    assert locked in lock.read_text(encoding="utf-8")
    source.write_text("{", encoding="ascii")
    lock.write_text(
        lock.read_text(encoding="utf-8").replace(locked, compute_package_hash(package_dir)),
        encoding="utf-8",
    )
    before = _settings_bytes(world)

    kept = driver.run(world, ("install",), scope="user")

    assert kept.returncode == 0, _said(kept)
    assert _settings_bytes(world) == before, _said(kept)
    lines = _kept_lines(kept.stdout, _INLINE)
    assert len(lines) == 1, _said(kept)
    assert f"APM could not read {_PACKAGE} to see what it would install now" in lines[0]


_OWN = "echo own-root-hook"


@pytest.mark.parametrize("path", ["withheld", "deny", "approved"])
def test_the_user_s_own_root_hooks_never_go_with_a_dependency_named_local(
    lifecycle_world: World, path: str
) -> None:
    """A dependency ``<org>/_local`` at ``-g``: the user's own root hooks marked
    ``_local``, even with the same content, stay as in 1.0.0, silently."""
    world = lifecycle_world
    use_policy(world, "allow")
    src = world.root / "local-dep"
    (src / ".apm" / "hooks").mkdir(parents=True)
    hook = {"PreToolUse": [_entry(_OWN)]}
    (src / ".apm" / "hooks" / "session.json").write_text(json.dumps({"hooks": hook}), "ascii")
    (src / "apm.yml").write_text("name: _local\nversion: 1.0.0\n", encoding="ascii")
    package = f"{ORG}/_local"
    world.services.publish(package, src)
    _manifest(world)
    _run(world, "install", f"{package}#v1.0.0")
    gates = {
        "withheld": "executables:\n  allow: {}\n",
        "deny": f"allowExecutables:\n  {package}:\n    hooks: true\n",
        "approved": f"allowExecutables:\n  {package}:\n    hooks: true\n",
    }
    manifest = world.apm_home / "apm.yml"
    manifest.write_text(manifest.read_text(encoding="utf-8") + gates[path], encoding="utf-8")
    own = {**_entry(_OWN), "_apm_source": "_local"}
    _write_record(world, [own], [(own, "_local")])
    if path == "deny":
        _run(world, "deny", package)
    before = _settings_bytes(world)

    result = driver.run(world, ("install",), scope="user")

    assert result.returncode == 0, _said(result)
    data = json.loads(_settings_bytes(world))
    # The marker may move to apm-hooks.json: count by content. Approved, the
    # dependency's render sits beside the user's own entry.
    copies = _content(data["hooks"]["PreToolUse"]).count(_entry(_OWN))
    assert copies == (2 if path == "approved" else 1), _said(result)
    sidecar = json.loads((world.home / ".claude" / "apm-hooks.json").read_text("utf-8"))
    assert {**_entry(_OWN), "_apm_source": "_local"} in sidecar["PreToolUse"], _said(result)
    assert not _kept_lines(result.stdout, _OWN), _said(result)
    if path != "approved":
        assert _settings_bytes(world) == before, _said(result)


def _pre_tool_use(world: World) -> list[dict]:
    data = json.loads(_settings_bytes(world))
    return [{k: v for k, v in e.items() if k != "_apm_source"} for e in data["hooks"]["PreToolUse"]]


@pytest.mark.parametrize("path", ["approved", "deny"])
def test_a_record_of_an_edited_early_entry_never_proves_it(
    lifecycle_world: World, path: str
) -> None:
    """0.12.0 left two plain-name entries and the user changed one's timeout; 1.0.0's
    approved install then recorded every marked entry, the edit included, and took the
    markers off. That record proves nothing: on every run the edit stays and is named,
    and the unchanged copy goes because it is what the package installs now."""
    world = lifecycle_world
    _start(world, "inline", "approved-before")
    fresh = _entry(_INLINE)
    edited = _timed(fresh)
    _write_record(
        world, [edited, fresh, fresh], [(edited, _LEAF), (fresh, _LEAF), (fresh, _PACKAGE)]
    )
    if path == "deny":
        denied = _run(world, "deny", _PACKAGE)
        assert _pre_tool_use(world).count(edited) == 1, _said(denied)

    for _ in range(2):
        result = driver.run(world, ("install",), scope="user")

        assert result.returncode == 0, _said(result)
        copies = _pre_tool_use(world)
        assert copies.count(edited) == 1, _said(result)
        raw = json.loads(_settings_bytes(world))["hooks"]["PreToolUse"]
        assert raw.count(edited) == 1, _said(result)  # E stays byte-same and unmarked
        assert raw.count(_USER_HOOK) == 1, _said(result)
        named = [
            line
            for line in _kept_lines(result.stdout, _INLINE)
            if f"for {_PACKAGE} (PreToolUse, matcher Bash: {_INLINE})" in line
        ]
        assert len(named) == 1, _said(result)
        withheld = _withheld_lines(result.stdout, "PreToolUse")
        if path == "deny":
            # Every copy left is named: the seam line names the fresh-equal copy, H1 names E.
            assert copies.count(fresh) == 1, _said(result)
            assert raw.count(fresh) == 1, _said(result)  # the kept copy, byte for byte
            assert len(withheld) == 1 and _GATE in withheld[0], _said(result)
            assert _flat(result.stdout).count("Kept ") == 2, _said(result)
        else:
            # The extra unedited copy may stay unnamed (1.0.0 leaves 2, unnamed).
            assert 1 <= copies.count(fresh) <= 2, _said(result)
            assert not withheld and _GATE not in _flat(result.stdout), _said(result)
            assert _flat(result.stdout).count("Kept ") == 1, _said(result)
        assert _user_content(world) == _USER_CONTENT


def _start_edited(
    world: World, source: str, era: str, gate: str = "approve"
) -> tuple[str, dict, dict]:
    """The package (git or a local path) installed and approved, then settings.json as
    an earlier release left it once the user raised the timeout: 0.12.0 marked the entry
    inline with the plain name and kept no record; 0.24.1 left it unmarked and recorded
    the unedited entry under the plain name."""
    use_policy(world, "allow")
    _manifest(world)
    if source == "git":
        package = _publish(world, "inline")
        spec = f"{package}#v1.0.0"
    else:
        package = f"_local/{_LEAF}"
        spec = str(_package(world.root / "local" / _LEAF, "inline"))
    _run(world, "install", spec)
    if gate == "approve":
        _run(world, "approve", package)
    else:
        manifest = world.apm_home / "apm.yml"
        manifest.write_text(manifest.read_text(encoding="utf-8") + _GATES[gate], encoding="utf-8")
    fresh = _entry(_INLINE)
    edited = _timed(fresh)
    if era == "0.12.0":
        _write_record(world, [_marked(edited)], [])
        (world.home / ".claude" / "apm-hooks.json").unlink()
    elif era == "0.20.0":
        _write_record(world, [_marked(edited)], [(fresh, _LEAF)])
    else:
        _write_record(world, [edited], [(fresh, _LEAF)])
    return package, fresh, edited


@pytest.mark.parametrize("era", ["0.12.0", "0.24.1"])
@pytest.mark.parametrize("source", ["git", "local"])
def test_an_edited_entry_stays_on_every_install_and_after_a_deny(
    lifecycle_world: World, source: str, era: str
) -> None:
    """Copies per step as 1.0.0 leaves them: the edit and one package entry after each
    approved install, the edit alone after a deny. A repeat run changes no bytes, and
    the edit is named on every run that checks it."""
    world = lifecycle_world
    package, fresh, edited = _start_edited(world, source, era)
    settled = None
    for step, live in (("install", 1), ("install", 1), ("deny", 0), ("install", 0), ("install", 0)):
        if step == "deny":
            _run(world, "deny", package)
            settled = None
            continue
        result = driver.run(world, ("install",), scope="user")

        assert result.returncode == 0, _said(result)
        assert _pre_tool_use(world).count(edited) == 1, _said(result)
        assert _pre_tool_use(world).count(fresh) == live, _said(result)
        assert len(_kept_lines(result.stdout, _INLINE)) == 1, _said(result)
        assert _user_content(world) == _USER_CONTENT
        if settled is not None:
            assert _settings_bytes(world) == settled, _said(result)
        settled = _settings_bytes(world)


def _sidecar_bytes(world: World) -> bytes | None:
    sidecar = world.home / ".claude" / "apm-hooks.json"
    return sidecar.read_bytes() if sidecar.is_file() else None


@pytest.mark.parametrize("era", ["0.12.0", "0.20.0", "0.24.1"])
@pytest.mark.parametrize("source", ["git", "local"])
def test_a_denied_package_s_edited_entry_keeps_its_record_and_is_named_every_run(
    lifecycle_world: World, source: str, era: str
) -> None:
    """Gate on, ``apm deny``, then two installs: the edit stays with what names it as
    the package's (its inline marker, its record in apm-hooks.json, or both), so each
    run finds it again and names it, and neither file changes."""
    world = lifecycle_world
    package, fresh, edited = _start_edited(world, source, era, gate="withheld")
    denied = _run(world, "deny", package)
    if era != "0.12.0":
        sidecar = json.loads(_sidecar_bytes(world) or b"{}")
        assert {**fresh, "_apm_source": _LEAF} in sidecar.get("PreToolUse", []), _said(denied)
    before = (_settings_bytes(world), _sidecar_bytes(world))
    for _ in range(2):
        result = driver.run(world, ("install",), scope="user")

        assert result.returncode == 0, _said(result)
        assert _pre_tool_use(world).count(edited) == 1, _said(result)
        assert _pre_tool_use(world).count(fresh) == 0, _said(result)
        assert len(_kept_lines(result.stdout, _INLINE)) == 1, _said(result)
        assert (_settings_bytes(world), _sidecar_bytes(world)) == before, _said(result)


@pytest.mark.parametrize("path", ["approved", "deny"])
@pytest.mark.parametrize("edited", [True, False])
def test_an_early_entry_after_a_1_0_0_approved_install_is_never_proven_by_its_record(
    lifecycle_world: World, path: str, edited: bool
) -> None:
    """The state 1.0.0's approved install leaves from a 0.12.0 entry (the user's
    timeout edit, or none): the markers taken off both entries, the old one recorded
    under the plain name as it stood, the new one under the full name. Copies per
    install as 1.0.0 leaves them or fewer: two after each approved install, one after
    a deny. A kept edit is named on every run; the plain-name record never proves it."""
    world = lifecycle_world
    _start(world, "inline", "approved-before")
    fresh = _entry(_INLINE)
    early = _timed(fresh) if edited else fresh
    _write_record(world, [early, fresh], [(early, _LEAF), (fresh, _PACKAGE)])
    if path == "deny":
        denied = _run(world, "deny", _PACKAGE)
        assert len(_pre_tool_use(world)) == 3, _said(denied)

    settled = None
    for _ in range(2):
        result = driver.run(world, ("install",), scope="user")

        assert result.returncode == 0, _said(result)
        copies = _pre_tool_use(world)
        live = len(copies) - 1
        kept = _kept_lines(result.stdout, _INLINE)
        if edited:
            assert copies.count(early) == 1, _said(result)
            assert live == (2 if path == "approved" else 1), _said(result)
            assert len(kept) == 1, _said(result)
            assert f"(PreToolUse, matcher Bash: {_INLINE})" in kept[0]
        else:
            assert live <= (2 if path == "approved" else 1), _said(result)
            if path == "deny":
                withheld = _withheld_lines(result.stdout, "PreToolUse")
                assert len(kept) + len(withheld) == live, _said(result)
                # By elimination: a seam line names the one fresh-equal copy, with the gate.
                assert all(_GATE in line for line in withheld), _said(result)
                assert not withheld or copies.count(fresh) == 1, _said(result)
                assert _flat(result.stdout).count("Kept ") == live, _said(result)
                raw = json.loads(_settings_bytes(world))["hooks"]["PreToolUse"]
                assert raw.count(fresh) == live, _said(result)  # each kept copy unchanged
            else:
                assert _GATE not in _flat(result.stdout), _said(result)
        assert _user_content(world) == _USER_CONTENT
        if settled is not None:
            assert _settings_bytes(world) == settled, _said(result)
        settled = _settings_bytes(world)


@pytest.mark.parametrize("era", ["0.12.0", "0.24.1"])
def test_a_withdrawn_package_loses_its_unchanged_entry_and_keeps_its_edit(
    lifecycle_world: World, era: str
) -> None:
    """An approval withdrawn from apm.yml, with one entry as the package installs it
    now and one the user edited: the first install retires the unchanged one and names
    the edit; the second changes no bytes and names the edit again."""
    world = lifecycle_world
    _start(world, "inline", "withdrawn")
    fresh = _entry(_INLINE)
    edited = _timed(fresh)
    if era == "0.12.0":
        _write_record(world, [_marked(fresh), _marked(edited)], [])
    else:
        _write_record(world, [fresh, edited], [(fresh, _LEAF)])

    settled = None
    for run in range(2):
        result = driver.run(world, ("install",), scope="user")

        assert result.returncode == 0, _said(result)
        assert _pre_tool_use(world).count(edited) == 1, _said(result)
        assert _pre_tool_use(world).count(fresh) == 0, _said(result)
        assert len(_kept_lines(result.stdout, _INLINE)) == 1, _said(result)
        assert ("Retired" in result.stdout) == (run == 0), _said(result)
        assert _user_content(world) == _USER_CONTENT
        if settled is not None:
            assert _settings_bytes(world) == settled, _said(result)
        settled = _settings_bytes(world)
