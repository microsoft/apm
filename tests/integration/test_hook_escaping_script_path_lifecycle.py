"""Install never deploys a hook entry whose script escapes the package (#5565).

PROMISE: P-LAW-hooks.untranslatable_fail_closed -- a hook entry whose script
path resolves outside the package root (``..``, an absolute or drive path, or
a link) is refused for every target with one warning naming the package, the
event and the path; the package's other entries deploy and the install
succeeds (source: #5565 apm-scope:v1 record). The law binds targets whose loaders
reject such items (Claude, Antigravity; R77); Copilot's .github/hooks loader ignores
unknown events, so its cell checks the refusal without claiming the law.
CELL: OP=install SRC=local PRIM=hook SCOPE=project TGT=every hook target
DEPLOYED=none|hooks UPDATE=package-content-changed
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import HookIntegrator
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._install_audit_replay_kit import (
    ReplayWorld,
    lock_bytes,
    tree_digest,
    write,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-hooks.untranslatable_fail_closed", "P-INV-I2", "P-INV-I9"),
]

_HOOK_TARGETS = sorted(name for name, t in KNOWN_TARGETS.items() if "hooks" in t.primitives)
# #5613: targets whose runners use only bash, POSIX sh or PowerShell (vendor evidence in #5600).
_SINGLE_QUOTE_TARGETS = frozenset({"copilot", "cursor", "gemini", "windsurf"})
_PARENT = "${CLAUDE_PLUGIN_ROOT}/../escape.py"
_OK = "${CLAUDE_PLUGIN_ROOT}/hooks/ok.py"
# Match-all, so every hook target renders the group; Copilot entries take no matcher (#6061).
_ANY = "*"


def _hook(command: str) -> dict:
    return {"type": "command", "command": f"python3 {command}"}


def _package(root: Path, events: dict[str, list[dict]]) -> None:
    write(root / "apm.yml", "name: p\nversion: 1.0.0\n")
    write(root / "hooks" / "ok.py", "print('ok')\n")
    hooks = {event: [{"matcher": _ANY, "hooks": entries}] for event, entries in events.items()}
    write(root / "hooks" / "hooks.json", json.dumps({"hooks": hooks}, indent=2))


def _manifest(world: ReplayWorld, targets: list[str]) -> None:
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


_WARNING = "Hook path escapes package"


def _output(result) -> str:
    """Stdout with terminal wrapping undone, so a long line compares whole."""
    return " ".join(result.stdout.split())


def _deployed_text(world: ReplayWorld, target: str) -> str:
    root = world.project / KNOWN_TARGETS[target].root_dir
    return "\n".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in sorted(root.rglob("*"))
        if path.is_file()
    )


def test_install_refuses_an_entry_whose_script_escapes_the_package(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The escaping entries go, with one warning each; the contained sibling deploys."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    outside = write(tmp_path / "outside" / "escape-abs.py", "print('outside')\n")
    _package(
        world.project / "vendor" / "p",
        {
            "PreToolUse": [_hook(_PARENT), _hook(_OK)],
            "PostToolUse": [_hook(outside.as_posix())],
        },
    )
    (world.project / ".claude").mkdir()
    _manifest(world, ["claude"])

    result = world.apm("install")

    text = _output(result)
    remedy = "Keep the path inside the package, then run 'apm install' to redeploy the hook."
    assert text.count(_WARNING) == 2, text
    assert f"[!] {_WARNING} 'p': {_PARENT} (PreToolUse entry not deployed). {remedy}" in text
    absolute = outside.as_posix()
    assert f"[!] {_WARNING} 'p': {absolute} (PostToolUse entry not deployed). {remedy}" in text
    settings = json.loads((world.project / ".claude" / "settings.json").read_text("utf-8"))
    commands = [h["command"] for g in settings["hooks"]["PreToolUse"] for h in g["hooks"]]
    assert set(settings["hooks"]) == {"PreToolUse"}
    assert len(commands) == 1 and commands[0].endswith('.claude/hooks/p/hooks/ok.py"'), commands
    assert text.count(": runs ") == 1 and "runs ${CLAUDE_PLUGIN_ROOT}/../" not in text, text
    assert "escape" not in (world.project / ".claude" / "apm-hooks.json").read_text("utf-8")

    before = ((world.project / ".claude" / "settings.json").read_bytes(), lock_bytes(world.project))
    again = world.apm("install")
    after = ((world.project / ".claude" / "settings.json").read_bytes(), lock_bytes(world.project))
    assert after == before
    assert _output(again).count(_WARNING) == 2


# Cell -> command; "keep-*" cells are contained controls (QL gate cells, #5565).
_SHAPES = {
    "parent": f"python3 {_PARENT}",
    "relative-parent": "python3 ./../../apm-escape.py",
    "absolute": "python3 /opt/apm-escape/x.py",
    "drive": "python3 C:\\apm-escape\\x.py",
    "and": f"python3 {_OK} && python3 /opt/apm-escape/and.py",
    "or": f"python3 {_OK} || python3 /opt/apm-escape/or.py",
    "semicolon": f"python3 {_OK}; python3 /opt/apm-escape/semi.py",
    "pipe": f"python3 {_OK} | python3 /opt/apm-escape/pipe.py",
    "newline": f"python3 {_OK}\npython3 /opt/apm-escape/newline.py",
    "direct-exec": "/opt/apm-escape/z.sh --fast",
    "bare-parent": "python3 ../../apm-escape/bare.py",
    "versioned": "python3.12 /opt/apm-escape/v.py",
    "option-value": "python3 -W ignore /opt/apm-escape/w.py",
    "quoted-path": 'python3 "/opt/apm-escape/quoted dir/q.py"',
    "home": "python3 ~/apm-escape/h.py",
    "wrapper": "sudo nohup python3 /opt/apm-escape/s.py",
    "substitution": 'echo "$(python3 /opt/apm-escape/sub.py)"',
    "mid-path-parent": "python3 hooks/../../../apm-escape/m.py",
    "wrapper-value": "sudo -u root python3 /opt/apm-escape/u.py",
    "escaped-quote": 'echo \\" && python3 /opt/apm-escape/eq.py',
    "here-document": "cat <<EOF\npython3 /opt/apm-escape/hd.py\nEOF",
    "eval": "eval python3 /opt/apm-escape/ev.py",
    "unknown-wrapper-option": "sudo --apm-escape python3 ./ok.py",
    "ld-preload": f"LD_PRELOAD=/opt/apm-escape/x.so python3 {_OK}",
    "node-options-attached": 'pnpm --node-options="--import /opt/apm-escape/x.mjs" dlx pkg',
    "keep-plugin-root": f"python3 {_OK}",
    "keep-compound": f"python3 {_OK} | jq . > /tmp/apm-hook.log",
    "keep-data-argument": f"python3 {_OK} /tmp/apm-input.json",
    "keep-quoted-separator": 'echo "ok; /opt/apm-quoted/tool.sh"',
    "keep-comment": "true # ; /opt/apm-quoted/comment.sh",
    "keep-env-assignment": f"env APM_QUOTED=1 python3 {_OK}",
    "keep-uv-run": f"uv run --python 3.12 {_OK}",
    "keep-package-runner": "npx prettier --check .",
}
_REFUSED = sum(not cell.startswith("keep-") for cell in _SHAPES)


@pytest.mark.parametrize("target", _HOOK_TARGETS)
def test_install_refuses_every_escaping_script_shape(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Every hook target refuses each escaping shape; the contained controls deploy."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.project / "vendor" / "p"
    write(package / "apm.yml", "name: p\nversion: 1.0.0\n")
    write(package / "hooks" / "ok.py", "print('ok')\n")
    groups = [
        {"matcher": _ANY, "hooks": [{"type": "command", "command": command}]}
        for command in _SHAPES.values()
    ]
    write(package / "hooks" / "hooks.json", json.dumps({"hooks": {"PreToolUse": groups}}))
    (world.project / KNOWN_TARGETS[target].root_dir).mkdir(parents=True, exist_ok=True)
    _manifest(world, [target])

    result = world.apm("install")

    deployed = _deployed_text(world, target)
    assert "ok.py" in deployed, f"{target}: the contained entries did not deploy"
    assert "apm-hook.log" in deployed, f"{target}: the contained compound did not deploy"
    assert "apm-input.json" in deployed, f"{target}: a data argument was taken for the script"
    assert "apm-quoted/tool.sh" in deployed, f"{target}: a quoted separator split the command"
    assert "prettier --check" in deployed, f"{target}: a registry package run was refused"
    for leaked in ("apm-escape", "escape.py"):
        assert leaked not in deployed, f"{target}: an escaping entry was written raw"
    text = _output(result)
    unverifiable = text.count("Cannot verify the script path of package 'p'")
    assert text.count(_WARNING) + unverifiable == _REFUSED, text
    assert unverifiable == 5, text  # substitution, escaped quote, here-doc, eval, wrapper
    assert text.count("(PreToolUse entry not deployed)") == _REFUSED, text
    summary = [line for line in result.stdout.splitlines() if ": runs " in line]
    assert summary and not any("escape" in line for line in summary), summary
    copied = sorted(p.as_posix() for p in world.project.rglob("*escape*") if ".git" not in p.parts)
    assert copied == [], copied


def test_a_release_whose_script_starts_escaping_retires_its_entry(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """An entry deployed while contained leaves once its next release points outside."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.project / "vendor" / "p"
    write(package / "escape.py", "print('inside')\n")
    _package(package, {"PreToolUse": [_hook("${CLAUDE_PLUGIN_ROOT}/escape.py"), _hook(_OK)]})
    (world.project / ".claude").mkdir()
    _manifest(world, ["claude"])
    world.apm("install")
    settings = world.project / ".claude" / "settings.json"
    assert "escape.py" in settings.read_text("utf-8")

    _package(package, {"PreToolUse": [_hook(_PARENT), _hook(_OK)]})
    result = world.apm("install")

    assert "escape.py" not in settings.read_text("utf-8")
    assert "ok.py" in settings.read_text("utf-8")
    assert _output(result).count(_WARNING) == 1, result.stdout


def test_an_escaping_entry_an_earlier_release_deployed_is_retired_and_named(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """DEPLOYED=prior: a raw entry v0.39.2 wrote (config and sidecar) goes, and is named."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.project / "vendor" / "p"
    write(package / "apm.yml", "name: p\nversion: 1.0.0\n")
    write(package / "hooks" / "ok.py", "print('ok')\n")
    groups = [{"matcher": matcher, "hooks": [_hook(_OK)]} for matcher in ("Bash", "Edit")]
    write(package / "hooks" / "hooks.json", json.dumps({"hooks": {"PreToolUse": groups}}))
    (world.project / ".claude").mkdir()
    _manifest(world, ["claude"])
    world.apm("install")
    # Rewrite the Edit entry as v0.39.2 deployed it: raw text, recorded as APM's.
    for name in ("settings.json", "apm-hooks.json"):
        path = world.project / ".claude" / name
        data = json.loads(path.read_text("utf-8"))
        events = data["hooks"] if name == "settings.json" else data
        for group in events["PreToolUse"]:
            if group["matcher"] == "Edit":
                group["hooks"][0]["command"] = f"python3 {_PARENT}"
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    groups[1]["hooks"] = [_hook(_PARENT)]
    write(package / "hooks" / "hooks.json", json.dumps({"hooks": {"PreToolUse": groups}}))

    result = world.apm("install")

    for name in ("settings.json", "apm-hooks.json"):
        text = (world.project / ".claude" / name).read_text("utf-8")
        assert "escape.py" not in text, (name, text)
        assert "ok.py" in text, (name, text)
    assert f"{_WARNING} 'p': {_PARENT} (PreToolUse entry not deployed)" in _output(result)


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_a_script_linked_out_of_the_package_is_never_written_raw(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A git package whose hook script links out of the package fails closed at acquisition.

    Git materialization refuses a link that escapes the commit tree before any
    write (git_sparse.materialize_tracked_symlinks, strict), so install exits 1
    naming the link and deploys nothing; the owner's link check is the second line.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    outside = write(tmp_path / "outside" / "linked.py", "print('outside')\n")

    def author(root: Path, name: str) -> None:
        link = "${CLAUDE_PLUGIN_ROOT}/hooks/linked.py"
        _package(root, {"PreToolUse": [_hook(link), _hook(_OK)]})
        os.symlink(outside, root / "hooks" / "linked.py")

    spec = world.publish("p", author)
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [spec]},
            "executables": {"allow": {spec: {"hooks": True}}},
        },
        world.project / "apm.yml",
    )
    (world.project / ".claude").mkdir()
    before = tree_digest(world.project)

    result = world.apm("install", expect=1)

    output = _output(result) + " " + " ".join(result.stderr.split())
    assert "Symlink 'hooks/linked.py' targets" in output, output
    assert "which resolves outside the repository's checked-out commit" in output, output
    assert tree_digest(world.project) == before
    assert not (world.project / "apm.lock.yaml").exists()
    assert not (world.project / "apm_modules" / "test" / "p").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
@pytest.mark.parametrize("target", _HOOK_TARGETS)
def test_a_project_hook_linked_out_of_the_project_reaches_the_owner(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """The project's own .apm hooks are read in place, so a link out reaches the owner check."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    outside = write(tmp_path / "outside" / "linked.py", "print('outside')\n")
    hooks = world.project / ".apm" / "hooks"
    write(hooks / "ok.py", "print('ok')\n")
    os.symlink(outside, hooks / "linked.py")
    entries = [_hook("./linked.py"), _hook("./ok.py")]
    write(
        hooks / "hooks.json",
        json.dumps({"hooks": {"PreToolUse": [{"matcher": _ANY, "hooks": entries}]}}),
    )
    dump_yaml({"name": "proj", "version": "1.0.0", "targets": [target]}, world.project / "apm.yml")
    (world.project / KNOWN_TARGETS[target].root_dir).mkdir(parents=True, exist_ok=True)

    result = world.apm("install")

    deployed = _deployed_text(world, target)
    assert "ok.py" in deployed, f"{target}: the contained sibling did not deploy"
    assert "linked.py" not in deployed, f"{target}: the linked entry was written"
    assert outside.read_text(encoding="utf-8") == "print('outside')\n"
    text = _output(result)
    assert text.count(f"{_WARNING} 'proj': ./linked.py (PreToolUse entry not deployed)") == 1, text


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
@pytest.mark.parametrize("target", _HOOK_TARGETS)
def test_a_local_package_linked_out_of_the_package_fails_closed(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """A local-path package whose hook script links out is refused at copy, on every target."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    outside = write(tmp_path / "outside" / "linked.py", "print('outside')\n")
    package = world.project / "vendor" / "p"
    _package(package, {"PreToolUse": [_hook("${CLAUDE_PLUGIN_ROOT}/hooks/linked.py"), _hook(_OK)]})
    os.symlink(outside, package / "hooks" / "linked.py")
    (world.project / KNOWN_TARGETS[target].root_dir).mkdir(parents=True, exist_ok=True)
    _manifest(world, [target])
    before = tree_digest(world.project)

    result = world.apm("install", expect=1)

    output = _output(result) + " " + " ".join(result.stderr.split())
    assert "linked.py' resolves to" in output and "which escapes the package root" in output, output
    assert "Local install aborted." in output, output
    assert tree_digest(world.project) == before
    assert not (world.project / "apm.lock.yaml").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="needs $ and backticks in file names")
@pytest.mark.parametrize("target", _HOOK_TARGETS)
def test_a_script_name_a_shell_would_expand_is_never_rendered(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """#5613: quoted where every runner shell keeps it literal, else skipped; Claude rejects."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.project / "vendor" / "p"
    entries = [_hook("./run$APM.sh"), _hook("./run`id`.sh"), _hook(_OK)]
    _package(package, {"PreToolUse": entries})
    for name in ("run$APM.sh", "run`id`.sh"):
        write(package / "hooks" / name, "exit 0\n")
    (world.project / KNOWN_TARGETS[target].root_dir).mkdir(parents=True, exist_ok=True)
    _manifest(world, [target])

    if target == "claude":
        before = tree_digest(world.project)
        result = world.apm("install", expect=1)
        assert "shell expansion characters" in _output(result) + " " + result.stderr
        assert tree_digest(world.project) == before
        assert not (world.project / "apm.lock.yaml").exists()
        return
    result = world.apm("install")

    deployed = _deployed_text(world, target)
    assert "ok.py" in deployed, f"{target}: the sibling did not deploy"
    text = _output(result)
    for name in ("run$APM.sh", "run`id`.sh"):
        line = f"would be expanded by the shell: ./{name} (PreToolUse entry not deployed)"
        if target in _SINGLE_QUOTE_TARGETS:  # bash, POSIX sh and PowerShell keep it literal
            quoted = re.findall(rf"'[^'\s]*/{re.escape(name)}'", deployed)
            assert quoted and deployed.count(name) == len(quoted), (target, deployed)
            assert line not in text, text
        else:  # Codex runs cmd.exe on Windows; Kiro and Antigravity document no shell
            assert name not in deployed, (target, deployed)
            assert text.count(line) == 1, text


@pytest.mark.skipif(sys.platform == "win32" or not shutil.which("sh"), reason="POSIX shell")
def test_a_quoted_script_name_runs_in_every_runner_shell(tmp_path: Path) -> None:
    """Execute the rendered command in sh, and in pwsh where installed (#5613)."""
    package, project = tmp_path / "pkg", tmp_path / "project"
    (package / "hooks").mkdir(parents=True)
    script = package / "hooks" / "run$APM.sh"
    script.write_text('echo ran > "$1"\n', encoding="utf-8")
    data = {"hooks": {"Stop": [{"hooks": [{"command": "sh ./run$APM.sh marker"}]}]}}
    rendered, scripts = HookIntegrator()._rewrite_hooks_data(
        data, package, "p", "cursor", hook_file_dir=package / "hooks"
    )
    command = rendered["hooks"]["Stop"][0]["hooks"][0]["command"]
    for source, target_rel in scripts:
        (project / target_rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, project / target_rel)
    shells = [["sh", "-c"]]
    if shutil.which("pwsh"):
        shells.append(["pwsh", "-NoProfile", "-NonInteractive", "-Command"])

    for shell in shells:
        (project / "marker").unlink(missing_ok=True)
        subprocess.run([*shell, command], cwd=project, check=True, timeout=60)
        assert (project / "marker").read_text(encoding="utf-8").strip() == "ran", shell


def test_gemini_hooks_land_on_the_events_gemini_cli_runs(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6644: through the installed CLI, UserPromptSubmit, PreCompact and Stop deploy as
    Gemini CLI's BeforeAgent, PreCompress and per-turn AfterAgent; an event with no
    Gemini equivalent (SubagentStop) is skipped with one warning, never a dead key."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    events = ("UserPromptSubmit", "PreCompact", "Stop", "SubagentStop")
    _package(world.project / "vendor" / "p", {event: [_hook(_OK)] for event in events})
    (world.project / ".gemini").mkdir()
    _manifest(world, ["gemini"])

    result = world.apm("install")

    text = _output(result)
    assert result.returncode == 0, text
    settings = json.loads((world.project / ".gemini" / "settings.json").read_text("utf-8"))
    assert sorted(settings["hooks"]) == ["AfterAgent", "BeforeAgent", "PreCompress"], settings
    assert text.count("event 'SubagentStop' is not a Gemini CLI hook event") == 1, text
