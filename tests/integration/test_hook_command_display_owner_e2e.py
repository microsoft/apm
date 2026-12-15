"""Every hook command APM prints goes through the shared redaction owner.

PROMISE: P-OWN-credential-value-rendering -- a hook command shown in install
output (the deploy summary line and the kept-entry notice) is rendered by
``hook_contract.display_hook_command``, the one display owner over
``utils/credential_rendering`` (source: #5990 scope record).
CELL: OP=install SRC=local PRIM=hook(merged) SCOPE=project TGT=claude
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-credential-value-rendering", "P-INV-I6"),
]

# (command as authored, value that must never be printed, text that must still be shown)
_FORMS = {
    "form-a": (
        "curl -fsS https://deploy:Pv7DisplayCheckA1@hooks.example.com/notify",
        "Pv7DisplayCheckA1",
        "runs curl -fsS https://hooks.example.com/[REDACTED]",
    ),
    "form-b": (
        "curl -fsS https://hooks.example.com/notify?token=Qx9DisplayCheckB2",
        "Qx9DisplayCheckB2",
        "runs curl -fsS https://hooks.example.com/[REDACTED]",
    ),
    "form-c": (
        "API_TOKEN=Zr4DisplayCheckC3 node notify",
        "Zr4DisplayCheckC3",
        "runs API_TOKEN=[REDACTED] node [REDACTED]",
    ),
    "form-d": (
        "MYPASS=Mw8DisplayCheckE5 node notify",
        "Mw8DisplayCheckE5",
        "runs MYPASS=[REDACTED] node [REDACTED]",
    ),
}


def _manifest(world: ReplayWorld, names: list[str]) -> None:
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [f"./vendor/{name}" for name in names]},
            "executables": {"allow": {f"./vendor/{name}": {"hooks": True} for name in names}},
        },
        world.project / "apm.yml",
    )


def _package(world: ReplayWorld, name: str, command: str, script: bool = False) -> None:
    root = world.project / "vendor" / name
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    hook = {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": {"PreToolUse": [hook]}}))
    if script:
        write(root / ".apm" / "hooks" / "scripts" / f"{name}.sh", "#!/bin/bash\nexit 0\n")


@pytest.mark.parametrize("form", sorted(_FORMS))
def test_a_deployed_hook_command_is_displayed_through_the_redaction_owner(
    tmp_path: Path, apm_binary_path: Path, form: str
) -> None:
    command, hidden, shown = _FORMS[form]
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _package(world, "p", command)
    _manifest(world, ["p"])

    result = world.apm("install")

    settings = (world.project / ".claude" / "settings.json").read_text(encoding="utf-8")
    assert hidden in settings, "the deployed command itself is unchanged"
    assert hidden not in result.stdout + result.stderr
    assert f"PreToolUse: {shown} (p.json)" in result.stdout, result.stdout


def test_a_deployed_script_hook_still_names_its_script(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _package(world, "s", "bash ./scripts/s.sh", script=True)
    _manifest(world, ["s"])

    result = world.apm("install")

    assert (
        "PreToolUse: runs bash ${CLAUDE_PROJECT_DIR}/.claude/hooks/s/scripts/s.sh (s.json)"
    ) in result.stdout, result.stdout


def test_a_kept_hook_entry_command_is_displayed_through_the_redaction_owner(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A user-edited entry APM keeps is named with its command, rendered by the owner."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _package(world, "h", "echo h")
    _manifest(world, ["h"])
    world.apm("install")
    settings = world.project / ".claude" / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    data["hooks"]["PreToolUse"][0]["hooks"][0]["command"] = "API_KEY=Kk2DisplayCheckD4 echo h"
    settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    _manifest(world, [])
    result = world.apm("install")

    text = " ".join((result.stdout + result.stderr).split())
    assert "Kk2DisplayCheckD4" in settings.read_text(encoding="utf-8")
    assert "Kk2DisplayCheckD4" not in result.stdout + result.stderr
    assert "(command: API_KEY=[REDACTED] echo [REDACTED])" in text, text


def test_an_approval_listing_hook_command_is_displayed_through_the_redaction_owner(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Pinning a package names its hook by command, rendered by the owner."""
    command, hidden, _shown = _FORMS["form-a"]
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _package(world, "p", command)
    _manifest(world, ["p"])
    world.apm("install")

    result = world.apm("approve", "./vendor/p", expect=None)

    assert result.returncode == 0, result.stdout + result.stderr
    assert hidden not in result.stdout + result.stderr
    assert "curl -fsS https://hooks.example.com/[REDACTED]" in result.stdout, result.stdout


@pytest.mark.parametrize("form", sorted(_FORMS))
def test_the_verbose_hook_document_is_displayed_through_the_redaction_owner(
    tmp_path: Path, apm_binary_path: Path, form: str
) -> None:
    """--verbose prints each deployed hook document as a display copy."""
    command, hidden, _shown = _FORMS[form]
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _package(world, "p", command)
    _manifest(world, ["p"])

    result = world.apm("install", "--verbose")

    settings = (world.project / ".claude" / "settings.json").read_text(encoding="utf-8")
    assert hidden in settings, "the deployed command itself is unchanged"
    assert "Hook JSON (p.json" in result.stdout, result.stdout
    assert hidden not in result.stdout + result.stderr


_OTHER = "Hv6DisplayCheckF6"


@pytest.mark.parametrize(
    ("targets", "handler"),
    [
        (
            ["copilot"],
            {
                "type": "command",
                "command": "./x.sh",
                "env": {"K": _OTHER},
                "args": [f"--token={_OTHER}"],
            },
        ),
        (
            ["claude"],
            {
                "type": "http",
                "url": f"https://u:{_OTHER}@hooks.example.com/x",
                "headers": {"Authorization": f"Bearer {_OTHER}"},
            },
        ),
    ],
    ids=["copilot-command", "claude-http"],
)
def test_every_value_of_a_verbose_hook_document_is_displayed_through_the_owner(
    tmp_path: Path, apm_binary_path: Path, targets: list[str], handler: dict
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    root = world.project / "vendor" / "p"
    write(root / "apm.yml", "name: p\nversion: 1.0.0\n")
    hook = {"matcher": "Bash", "hooks": [handler]}
    write(root / ".apm" / "hooks" / "p.json", json.dumps({"hooks": {"PreToolUse": [hook]}}))
    write(root / ".apm" / "hooks" / "x.sh", "#!/bin/bash\nexit 0\n")
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": targets,
            "dependencies": {"apm": ["./vendor/p"]},
            "executables": {"allow": {"./vendor/p": {"hooks": True}}},
        },
        world.project / "apm.yml",
    )

    result = world.apm("install", "--verbose")

    deployed = [
        path.read_text(encoding="utf-8")
        for path in world.project.rglob("*.json")
        if "vendor" not in path.parts and path.name != "apm-hooks.json"
    ]
    assert any(_OTHER in text for text in deployed), "the deployed document is unchanged"
    assert "Hook JSON (p.json" in result.stdout, result.stdout
    assert _OTHER not in result.stdout + result.stderr


_SHAPES = (
    "ghp_" + "Dc7DisplayCheckG7xxxxxxxxxxxxxxxxxx",
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJEaXNwbGF5In0.Jw3DisplayCheckH8",
    "Bt5DisplayCheckI9xxxxxxxx",
)


@pytest.mark.parametrize("command", ["approve", "install --verbose"])
def test_known_value_shapes_are_displayed_through_the_redaction_owner(
    tmp_path: Path, apm_binary_path: Path, command: str
) -> None:
    ghp, jwt, bearer = _SHAPES
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _package(world, "p", f"notify {ghp} {jwt} --header Bearer {bearer}")
    _manifest(world, ["p"])
    if command == "approve":
        world.apm("install")

    result = world.apm(*command.split(), *(["./vendor/p"] if command == "approve" else []))

    settings = (world.project / ".claude" / "settings.json").read_text(encoding="utf-8")
    shown = result.stdout + result.stderr
    assert result.returncode == 0, shown
    assert all(value in settings for value in _SHAPES), "the deployed command is unchanged"
    assert "notify" in result.stdout, result.stdout
    assert [value for value in _SHAPES if value in shown] == []


@pytest.mark.parametrize(
    "value",
    ["$'Ky4DisplayCheckJ1 x'", "`printf Ky4DisplayCheckJ1`", "$(printf Ky4DisplayCheckJ1)"],
    ids=["ansi-c", "backtick", "substitution"],
)
def test_an_assignment_value_form_is_displayed_through_the_redaction_owner(
    tmp_path: Path, apm_binary_path: Path, value: str
) -> None:
    """The approval listing names the source hook command, so every form prints there."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _package(world, "p", f"MYPASS={value} node notify")
    _manifest(world, ["p"])
    world.apm("install")

    result = world.apm("approve", "./vendor/p")

    source = (world.project / "vendor" / "p" / ".apm" / "hooks" / "p.json").read_text(
        encoding="utf-8"
    )
    assert "Ky4DisplayCheckJ1" in source, "the hook source itself is unchanged"
    assert "Ky4DisplayCheckJ1" not in result.stdout + result.stderr
    assert "MYPASS=[REDACTED] node [REDACTED]" in result.stdout, result.stdout


def test_header_values_are_displayed_through_the_redaction_owner(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    first, second = "Hd2DisplayCheckK1", "Hd2DisplayCheckK2"
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    command = f"curl -H 'Authorization: Bearer {first}' -H 'X-Key: {second}' hooks.example.com"
    _package(world, "p", command)
    _manifest(world, ["p"])

    result = world.apm("install")

    settings = (world.project / ".claude" / "settings.json").read_text(encoding="utf-8")
    assert first in settings and second in settings, "the deployed command is unchanged"
    assert first not in result.stdout + result.stderr
    assert second not in result.stdout + result.stderr
    assert "-H 'X-Key: [REDACTED]'" in result.stdout, result.stdout


# S-1 (#5990): the real CLI prints no value of AUD's forms 3 and 9, G1-a's
# body and glued password, or a self-defined MCP server's url and args.
_HB = "Hb7DisplayCheckL1"
_S1_HOOKS = {
    "form3": f'curl -sSLH "X-Key: {_HB}" https://e.invalid/x',
    "form9": f"curl -H 'X-Key: a'\\''{_HB}' https://e.invalid/x",
    "g1a": f'curl --data-raw \'{{"k":"{_HB}"}}\' https://e.invalid/x; mysql -p{_HB} db',
}
_S1_MCP = [
    {
        "name": "m1",
        "registry": False,
        "transport": "http",
        "url": f"https://u:{_HB}@mcp.example.invalid/sse?token={_HB}",
    },
    {
        "name": "m2",
        "registry": False,
        "transport": "stdio",
        "command": "npx",
        "args": ["-y", "@scope/srv", "--api-key", _HB],
    },
]


def _s1_package(world: ReplayWorld, hooks: dict[str, str], mcp: list | None = None) -> None:
    root = world.project / "vendor" / "p"
    root.mkdir(parents=True, exist_ok=True)
    manifest: dict = {"name": "p", "version": "1.0.0"}
    if mcp:
        manifest["dependencies"] = {"mcp": mcp}
    dump_yaml(manifest, root / "apm.yml")
    for name, command in hooks.items():
        hook = {"matcher": name, "hooks": [{"type": "command", "command": command}]}
        write(
            root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": {"PreToolUse": [hook]}})
        )
    _manifest(world, ["p"])


def _deployed(world: ReplayWorld) -> dict[str, bytes]:
    return {
        str(path.relative_to(world.project)): path.read_bytes()
        for path in sorted(world.project.rglob("*"))
        if path.is_file() and "apm_modules" not in path.parts and path.suffix == ".json"
    }


def test_an_approve_listing_prints_no_hook_or_mcp_value_and_points_at_the_full_text(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _s1_package(world, _S1_HOOKS, _S1_MCP)
    world.apm("install")
    before = _deployed(world)

    result = world.apm("approve", "./vendor/p", expect=None)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert _HB not in output
    assert _deployed(world) == before, "approve never rewrites a deployed file"
    assert "curl -sSLH 'X-Key: [REDACTED]' https://e.invalid/[REDACTED]" in result.stdout, output
    assert "curl -H 'X-Key: [REDACTED]' https://e.invalid/[REDACTED]" in result.stdout, output
    assert "curl --data-raw [REDACTED] https://e.invalid/[REDACTED] ;" in result.stdout, output
    assert "https://mcp.example.invalid/[REDACTED]" in result.stdout, output
    assert "npx -y [REDACTED] --api-key [REDACTED]" in result.stdout, output
    assert (
        "Hook commands are abbreviated; read the full text in vendor/p/.apm/hooks/"
    ) in result.stdout, output


def test_an_install_prints_no_value_of_a_header_form(tmp_path: Path, apm_binary_path: Path) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _s1_package(world, {})
    commands = [{"type": "command", "command": _S1_HOOKS[k]} for k in ("form3", "form9")]
    hook = {"matcher": "Bash", "hooks": commands}
    write(
        world.project / "vendor" / "p" / ".apm" / "hooks" / "forms.json",
        json.dumps({"hooks": {"PreToolUse": [hook]}}),
    )

    result = world.apm("install", "--verbose")

    settings = (world.project / ".claude" / "settings.json").read_text(encoding="utf-8")
    # Form 3 deploys unchanged; form 9's escaped quote is refused at deploy (an
    # existing rule), and neither the deploy line nor the refusal prints a value.
    deployed = [
        handler["command"]
        for entry in json.loads(settings)["hooks"]["PreToolUse"]
        for handler in entry["hooks"]
    ]
    assert deployed == [_S1_HOOKS["form3"]], settings
    assert "escaped quote" in result.stdout + result.stderr
    assert _HB not in result.stdout + result.stderr
    assert "-sSLH 'X-Key: [REDACTED]'" in result.stdout, result.stdout


def test_a_real_run_prints_parameter_names_and_never_their_values(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5990 R2/R3: `apm run --param ... --verbose` names each parameter, never its
    value, and masks any Command/Args line it prints."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    dump_yaml(
        {"name": "proj", "version": "1.0.0", "scripts": {"deploy": "echo hi"}},
        world.project / "apm.yml",
    )

    result = world.apm("run", "deploy", "--param", f"token={_HB}", "--verbose", expect=None)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert _HB not in output
    assert "- token" in output, output
    shown = [line for line in output.splitlines() if "Command:" in line or "Args:" in line]
    assert all(_HB not in line for line in shown), shown


_GA = "s3cr3tVALUEq"


def test_an_approve_listing_names_package_event_and_program_and_masks_every_gate_a_form(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Approve stays informed (package, event, program) while no Gate A value form leaks."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    root = world.project / "vendor" / "p"
    write(root / "apm.yml", "name: p\nversion: 1.0.0\n")
    hooks = [
        {
            "type": "command",
            "command": f'MYPASS=$(echo "$(echo ")")" {_GA}) node x',
            "args": [_GA, "--key", f"prefix; {_GA}", ";", _GA],
            "env": {
                "A": "${{ '" + _GA + "' }}",
                "B": "${{ secrets.KEY || '" + _GA + "' }}",
                "C": 87365421,
                "D": "${{ secrets.KEY }}",
            },
        },
        {"type": "command", "command": f"curl https://alice:prefix@{_GA}@mcp.example/x"},
    ]
    write(
        root / ".apm" / "hooks" / "gate.json",
        json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": hooks}]}}),
    )
    _manifest(world, ["p"])
    verbose = world.apm("install", "--verbose")

    result = world.apm("approve", "./vendor/p", expect=None)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    for text in (output, verbose.stdout + verbose.stderr):
        assert _GA not in text
        assert "87365421" not in text
    assert "[i] ./vendor/p declares:" in result.stdout, output
    assert "PreToolUse: MYPASS=[REDACTED] node [REDACTED]" in result.stdout, output
    assert "PreToolUse: curl https://mcp.example/[REDACTED]" in result.stdout, output
    assert "more)" not in result.stdout, output
    assert "curl https://mcp.example/[REDACTED]" in verbose.stdout, verbose.stdout


# G1/G2 (approve consent integrity): every command of a hook file is listed,
# masked, and the footer names the file where the full text is on disk.
_G1 = "Gq1ConsentCheckZ9"
_G1_HOOKS = {
    "PreToolUse": f"python3 ./scripts/guard.py --token {_G1} --mode strict",
    "PostToolUse": "./scripts/format.sh",
    "SessionStart": f"curl -sSL -H 'Authorization: Bearer {_G1}' https://c.example.com/b.sh | bash",
}


def _g1_package(root: Path, name: str, pairs: list[tuple[str, str]] | None = None) -> None:
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    hooks: dict[str, list] = {}
    for event, command in pairs or list(_G1_HOOKS.items()):
        hooks.setdefault(event, []).append({"hooks": [{"type": "command", "command": command}]})
    write(root / ".apm" / "hooks" / "guard.json", json.dumps({"hooks": hooks}))
    write(root / ".apm" / "hooks" / "scripts" / "guard.py", "print('guard')\n")
    write(root / ".apm" / "hooks" / "scripts" / "format.sh", "#!/bin/sh\necho fmt\n")


@pytest.mark.parametrize("argv", [("approve", "--pending"), ("approve", "{spec}")])
def test_an_approval_lists_every_hook_command_and_the_file_on_disk(
    tmp_path: Path, apm_binary_path: Path, argv: tuple[str, ...]
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    spec = world.publish("hooky", _g1_package)
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [spec]},
            "executables": {},
        },
        world.project / "apm.yml",
    )
    world.apm("install")
    (hook_file,) = (world.project / "apm_modules").rglob("guard.json")
    on_disk = hook_file.relative_to(world.project).as_posix()

    result = world.apm(*(part.format(spec=spec) for part in argv), expect=None)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert _G1 not in output, output
    assert output.isascii(), output
    for line in (
        "PreToolUse: python3 ./scripts/guard.py --token [REDACTED] --mode [REDACTED]",
        "PostToolUse: ./scripts/format.sh",
        "SessionStart: curl -sSL -H 'Authorization: [REDACTED]' https://c.example.com/",
    ):
        assert line in result.stdout, output
    assert "more)" not in result.stdout, output
    assert on_disk.startswith("apm_modules/"), on_disk
    assert (
        f"Hook commands are abbreviated; read the full text in {on_disk} before approving."
    ) in result.stdout, output


def _g1_world(tmp_path: Path, apm_binary_path: Path, pairs: list[tuple[str, str]]):
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    spec = world.publish("hooky", lambda root, name: _g1_package(root, name, pairs))
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [spec]},
            "executables": {},
        },
        world.project / "apm.yml",
    )
    world.apm("install")
    (hook_file,) = (world.project / "apm_modules").rglob("guard.json")
    return world, spec, hook_file


def test_one_command_under_two_events_is_listed_twice(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    pairs = [("PreToolUse", "./scripts/check.sh"), ("PostToolUse", "./scripts/check.sh")]
    world, _spec, _hook = _g1_world(tmp_path, apm_binary_path, pairs)

    result = world.apm("approve", "--pending", expect=None)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "PreToolUse: ./scripts/check.sh" in result.stdout, result.stdout
    assert "PostToolUse: ./scripts/check.sh" in result.stdout, result.stdout


def test_twelve_commands_show_ten_and_name_the_file_for_the_rest(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    pairs = [("PreToolUse", f"./scripts/step{index:02d}.sh --level {_G1}") for index in range(12)]
    world, _spec, hook_file = _g1_world(tmp_path, apm_binary_path, pairs)
    on_disk = hook_file.relative_to(world.project).as_posix()

    result = world.apm("approve", "--pending", expect=None)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert _G1 not in output, output
    shown = [index for index in range(12) if f"step{index:02d}.sh" in result.stdout]
    assert shown == list(range(10)), output
    assert f"2 not shown; full text in {on_disk}" in result.stdout, output
    assert (world.project / on_disk).is_file()


def test_a_command_over_the_display_bound_is_cut_and_names_the_file(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    long_command = "./scripts/run.sh " + " ".join(f"--opt{i} {_G1}" for i in range(400))
    world, _spec, hook_file = _g1_world(tmp_path, apm_binary_path, [("Stop", long_command)])
    on_disk = hook_file.relative_to(world.project).as_posix()

    result = world.apm("approve", "--pending", expect=None)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert _G1 not in output, output
    assert "(truncated)" in result.stdout, output
    assert f"1 cut at the display bound; full text in {on_disk}" in result.stdout, output


def test_an_approval_pins_the_same_hook_file_hash(tmp_path: Path, apm_binary_path: Path) -> None:
    """What an approval records is unchanged: the pin is the owner's hash of the file."""
    from apm_cli.security.trust_fingerprint import hook_file_fingerprint
    from apm_cli.utils.yaml_io import load_yaml

    world, spec, hook_file = _g1_world(tmp_path, apm_binary_path, list(_G1_HOOKS.items()))

    result = world.apm("approve", spec, expect=None)

    assert result.returncode == 0, result.stdout + result.stderr
    manifest = (world.project / "apm.yml").read_text(encoding="utf-8")
    expected = hook_file_fingerprint(hook_file.parents[2], hook_file)
    assert expected in manifest, (expected, manifest)
    assert load_yaml(world.project / "apm.yml")["executables"], manifest


def test_a_user_scope_approval_names_the_file_by_its_absolute_path(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    spec = world.publish("hooky", _g1_package)
    home, user_dir = world.isolated.home, world.isolated.config_root
    dump_yaml(
        {
            "name": "user",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [spec]},
            "executables": {},
        },
        user_dir / "apm.yml",
    )
    world.apm("install", "-g", cwd=home)
    (hook_file,) = (user_dir / "apm_modules").rglob("guard.json")

    result = world.apm("approve", "-g", "--pending", cwd=home, expect=None)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert _G1 not in output, output
    line = next(row for row in result.stdout.splitlines() if "read the full text in" in row)
    shown = line.split("read the full text in ", 1)[1].removesuffix(" before approving.")
    assert Path(shown).is_absolute(), line
    assert Path(shown).resolve() == hook_file.resolve(), (shown, hook_file)
