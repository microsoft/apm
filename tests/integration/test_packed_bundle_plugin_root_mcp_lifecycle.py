"""A packed plugin-root MCP server is refused, never reported installed (#6823).

PROMISE: P-OWN-pack-plugin-manifests -- ``apm install <bundle>`` does not report
success while a packed Claude plugin's MCP server would start from an unresolved
``${CLAUDE_PLUGIN_ROOT}``; it exits 1, names the server, writes nothing, and
prints steps that install the plugin whole through the declared-path route.
CELL: OP=install SRC=local packed bundle PRIM=skill+mcp SCOPE=project|user
FORM=folder|archive TGT=claude POLICY=enforcing(block)
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-pack-plugin-manifests"),
    pytest.mark.promise("P-OWN-remediation-advice"),
]

_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)


def _world(tmp_path: Path, binary: Path, policy_text: str = _POLICY):
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    producer = isolated.work_root / "producer"
    consumer = isolated.work_root / "consumer"
    producer.mkdir()
    consumer.mkdir()
    policy = isolated.work_root / "org-policy.yml"
    policy.write_text(policy_text, encoding="ascii")
    env = isolated.subprocess_env()
    env["APM_POLICY_SOURCE"] = str(policy)
    env.pop("CLAUDE_PLUGIN_ROOT", None)
    return ApmLifecycleRunner((str(binary),)), env, producer, consumer


def _pack(
    runner: ApmLifecycleRunner,
    producer: Path,
    env: dict[str, str],
    *,
    archive: bool,
    plugin_root_server: bool = True,
    command: str = "${CLAUDE_PLUGIN_ROOT}/skills/hello/server",
    args: tuple[str, ...] | None = None,
    script_relpath: str = "skills/hello/server",
    script_text: str = "#!/bin/sh\nexit 0\n",
) -> Path:
    if plugin_root_server:
        server = (
            "    - name: repro\n      registry: false\n      transport: stdio\n"
            f"      command: {json.dumps(command)}\n"
        )
        if args is not None:
            server += f"      args: {json.dumps(list(args))}\n"
    else:
        server = (
            "    - name: repro\n      registry: false\n      transport: http\n"
            "      url: https://example.test/mcp\n"
        )
    producer.joinpath("apm.yml").write_text(
        "name: my-plugin\nversion: 1.0.0\ndescription: p\nauthor: a\nlicense: MIT\n"
        "targets: [claude]\ndependencies:\n  apm: []\n  mcp:\n" + server,
        encoding="utf-8",
    )
    skill = producer / "skills" / "hello" / "SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text("---\nname: hello\ndescription: hi\n---\n# hi\n", encoding="utf-8")
    script = producer / script_relpath
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(script_text, encoding="utf-8")
    script.chmod(0o755)
    args = ("pack", "--format", "claude-plugin", *(("--archive",) if archive else ()))
    result = runner.run(args, cwd=producer, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    (bundle,) = sorted((producer / "build").iterdir())
    return bundle


def _snapshot(paths: tuple[Path, ...]) -> dict[str, bytes | None]:
    return {str(path): path.read_bytes() if path.is_file() else None for path in paths}


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("archive", [False, True], ids=["folder", "archive"])
def test_plugin_root_mcp_bundle_is_refused_with_working_steps(
    tmp_path: Path, apm_binary_path: Path, scope: str, archive: bool
) -> None:
    runner, env, producer, consumer = _world(tmp_path, apm_binary_path)
    bundle = _pack(runner, producer, env, archive=archive)
    received = consumer / bundle.name
    if bundle.is_dir():
        shutil.copytree(bundle, received)
    else:
        shutil.copy2(bundle, received)

    home = Path(env["HOME"])
    (home / ".claude").mkdir(exist_ok=True)
    if scope == "project":
        manifest = consumer / "apm.yml"
        lock = consumer / "apm.lock.yaml"
        config = consumer / ".mcp.json"
        skill = consumer / ".claude" / "skills" / "hello" / "SKILL.md"
        install_args = ("install", "--target", "claude", f"./{received.name}")
    else:
        manifest = home / ".apm" / "apm.yml"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        lock = home / ".apm" / "apm.lock.yaml"
        config = home / ".claude.json"
        skill = home / ".claude" / "skills" / "hello" / "SKILL.md"
        configured = runner.run(
            ("config", "set", "policy-source", env["APM_POLICY_SOURCE"]),
            cwd=consumer,
            env=env,
        )
        assert configured.returncode == 0, configured.stdout + configured.stderr
        install_args = ("install", "-g", "--target", "claude", f"./{received.name}")
    manifest.write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm: []\n",
        encoding="utf-8",
    )
    watched = (manifest, lock, config, skill)
    before = _snapshot(watched)

    # A dry run previews the same refusal, never a successful install.
    preview = runner.run((*install_args, "--dry-run"), cwd=consumer, env=env)
    assert preview.returncode == 1, preview.stdout + preview.stderr
    assert _snapshot(watched) == before

    refused = runner.run(install_args, cwd=consumer, env=env)
    output = refused.stdout + refused.stderr
    assert refused.returncode == 1, output
    assert output.isascii(), output
    assert "repro" in output and "${CLAUDE_PLUGIN_ROOT}" in output, output
    assert "Nothing was installed" in output, output
    assert _snapshot(watched) == before

    # Run the printed steps exactly: extract an archive, restore the server's
    # executable bit, declare the folder, then the printed apm install command.
    if archive:
        match = re.search(r"'(python3 -m zipfile -e [^']+)'", output)
        assert match, output
        extracted = subprocess.run(
            shlex.split(match.group(1)),
            cwd=consumer,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        assert extracted.returncode == 0, extracted.stdout + extracted.stderr
        chmod = re.search(r"'(chmod \+x [^']+)'", output)
        assert chmod, output
        made_executable = subprocess.run(
            shlex.split(chmod.group(1)),
            cwd=consumer,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        assert made_executable.returncode == 0, made_executable.stdout + made_executable.stderr
    declared = re.search(r"- path: (\".*?\")'", output)
    assert declared, output
    document = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    document["dependencies"]["apm"] = [{"path": json.loads(declared.group(1))}]
    manifest.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    remedy = re.search(r"'(apm install [^']+)' to install the plugin whole", output)
    assert remedy, output
    installed = runner.run(tuple(shlex.split(remedy.group(1))[1:]), cwd=consumer, env=env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert skill.is_file()
    servers = json.loads(config.read_text(encoding="utf-8"))["mcpServers"]
    command = servers["repro"]["command"]
    assert "${CLAUDE_PLUGIN_ROOT}" not in command
    server_path = Path(command.replace("${CLAUDE_PROJECT_DIR:-.}", str(consumer)))
    assert server_path.is_file(), command
    if os.name == "posix":
        assert os.access(server_path, os.X_OK), command


def test_bundle_without_plugin_root_mcp_installs_as_today(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    runner, env, producer, consumer = _world(tmp_path, apm_binary_path)
    bundle = _pack(runner, producer, env, archive=False, plugin_root_server=False)
    consumer.joinpath("apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm: []\n",
        encoding="utf-8",
    )
    result = runner.run(("install", "--target", "claude", str(bundle)), cwd=consumer, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    servers = json.loads((consumer / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert servers["repro"]["url"] == "https://example.test/mcp"


def test_policy_blocked_dry_run_shows_only_the_policy_refusal(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Policy already prevents every MCP write, so its dry-run preview names
    only the policy refusal, never the plugin-root recovery steps."""
    runner, env, producer, consumer = _world(
        tmp_path, apm_binary_path, _POLICY + "mcp:\n  deny:\n    - repro\n"
    )
    bundle = _pack(runner, producer, env, archive=False)
    shutil.copytree(bundle, consumer / bundle.name)
    manifest = consumer / "apm.yml"
    manifest.write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm: []\n",
        encoding="utf-8",
    )
    watched = (manifest, consumer / "apm.lock.yaml", consumer / ".mcp.json")
    before = _snapshot(watched)

    preview = runner.run(
        ("install", "--target", "claude", f"./{bundle.name}", "--dry-run"),
        cwd=consumer,
        env=env,
    )
    output = preview.stdout + preview.stderr
    assert preview.returncode == 0, output
    assert "Would be blocked by policy: repro" in output, output
    assert "${CLAUDE_PLUGIN_ROOT}" not in output, output
    assert "- path:" not in output, output
    assert _snapshot(watched) == before


@pytest.mark.parametrize("plugin_root_server", [True, False], ids=["plugin-root", "http"])
def test_no_mcp_capable_target_gets_no_plugin_root_refusal(
    tmp_path: Path, apm_binary_path: Path, plugin_root_server: bool
) -> None:
    """grok-build never receives MCP config, so no plugin-root refusal fires:
    the install ends exactly as a bundle with any MCP server ends today,
    with the existing no-MCP-target warning."""
    runner, env, producer, consumer = _world(tmp_path, apm_binary_path)
    bundle = _pack(runner, producer, env, archive=False, plugin_root_server=plugin_root_server)
    shutil.copytree(bundle, consumer / bundle.name)
    manifest = consumer / "apm.yml"
    manifest.write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [grok-build]\ndependencies:\n  apm: []\n",
        encoding="utf-8",
    )
    watched = (manifest, consumer / "apm.lock.yaml")
    before = _snapshot(watched)
    result = runner.run(
        ("install", "--target", "grok-build", f"./{bundle.name}"), cwd=consumer, env=env
    )
    output = result.stdout + result.stderr
    assert "No selected target supports MCP" in output, output
    assert "packed Claude bundle" not in output, output
    assert "- path:" not in output, output
    assert result.returncode == 1, output
    assert "no effective target can accept" in output, output
    assert _snapshot(watched) == before


def test_mixed_mcp_and_non_mcp_targets_still_refuse(tmp_path: Path, apm_binary_path: Path) -> None:
    runner, env, producer, consumer = _world(tmp_path, apm_binary_path)
    bundle = _pack(runner, producer, env, archive=False)
    shutil.copytree(bundle, consumer / bundle.name)
    manifest = consumer / "apm.yml"
    manifest.write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [grok-build, claude]\ndependencies:\n  apm: []\n",
        encoding="utf-8",
    )
    watched = (manifest, consumer / "apm.lock.yaml", consumer / ".mcp.json")
    before = _snapshot(watched)
    result = runner.run(
        ("install", "--target", "grok-build,claude", f"./{bundle.name}"),
        cwd=consumer,
        env=env,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "repro" in output and "${CLAUDE_PLUGIN_ROOT}" in output, output
    assert _snapshot(watched) == before


def test_flat_archive_steps_extract_into_the_declared_folder(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """plugin.json at the ZIP root: the printed steps extract into a folder
    named after the archive and declare that folder, never a temporary name."""
    import zipfile

    runner, env, producer, consumer = _world(tmp_path, apm_binary_path)
    bundle = _pack(runner, producer, env, archive=False)
    archive = consumer / "flat-plugin.zip"
    with zipfile.ZipFile(archive, "w") as packed:
        for path in sorted(bundle.rglob("*")):
            if not path.is_file():
                continue
            info = zipfile.ZipInfo(path.relative_to(bundle).as_posix())
            info.external_attr = (0o755 if path.name == "server" else 0o644) << 16
            packed.writestr(info, path.read_bytes())
    manifest = consumer / "apm.yml"
    manifest.write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm: []\n",
        encoding="utf-8",
    )

    refused = runner.run(
        ("install", "--target", "claude", "./flat-plugin.zip"), cwd=consumer, env=env
    )
    output = refused.stdout + refused.stderr
    assert refused.returncode == 1, output
    assert "apm-local-bundle-" not in output, output
    extract = re.search(r"'(python3 -m zipfile -e [^']+)'", output)
    assert extract and extract.group(1).endswith(" flat-plugin"), output
    chmod = re.search(r"'(chmod \+x [^']+)'", output)
    assert chmod, output
    declared = re.search(r"- path: (\".*?\")'", output)
    assert declared and json.loads(declared.group(1)) == "./flat-plugin", output

    for command in (extract.group(1), chmod.group(1)):
        ran = subprocess.run(
            shlex.split(command),
            cwd=consumer,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        assert ran.returncode == 0, ran.stdout + ran.stderr
    server = consumer / "flat-plugin" / "skills" / "hello" / "server"
    assert server.is_file(), output
    if os.name == "posix":
        assert os.access(server, os.X_OK), output

    document = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    document["dependencies"]["apm"] = [{"path": json.loads(declared.group(1))}]
    manifest.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    remedy = re.search(r"'(apm install [^']+)' to install the plugin whole", output)
    assert remedy, output
    installed = runner.run(tuple(shlex.split(remedy.group(1))[1:]), cwd=consumer, env=env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert (consumer / ".claude" / "skills" / "hello" / "SKILL.md").is_file()
    servers = json.loads((consumer / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert "${CLAUDE_PLUGIN_ROOT}" not in servers["repro"]["command"]


def _printed_step(output: str, prefix: str) -> str | None:
    """The printed '<prefix> ...' step, in whichever quote delimiter wraps it."""
    match = re.search(r"""(['"])(""" + re.escape(prefix) + r""" .*?)\1(?=, then)""", output)
    return match.group(2) if match else None


def _run_printed(command: str, cwd: Path, env: dict[str, str]) -> None:
    ran = subprocess.run(
        shlex.split(command), cwd=cwd, env=env, text=True, capture_output=True, check=False
    )
    assert ran.returncode == 0, ran.stdout + ran.stderr


@pytest.mark.parametrize(
    ("command", "args", "script_relpath", "script_text", "expected_chmod"),
    [
        pytest.param(
            "${CLAUDE_PLUGIN_ROOT}/skills/hello/server",
            None,
            "skills/hello/server",
            "#!/bin/sh\nexit 0\n",
            "chmod +x my-plugin-1.0.0/skills/hello/server",
            id="command-path",
        ),
        pytest.param(
            "${CLAUDE_PLUGIN_ROOT}/skills/hello/server",
            ("${CLAUDE_PLUGIN_ROOT}/data/missing.txt",),
            "skills/hello/server",
            "#!/bin/sh\nexit 0\n",
            "chmod +x my-plugin-1.0.0/skills/hello/server",
            id="missing-data-arg",
        ),
        pytest.param(
            "node",
            ("${CLAUDE_PLUGIN_ROOT}/skills/hello/server.js",),
            "skills/hello/server.js",
            "process.exit(0);\n",
            None,
            id="interpreter-script-arg",
        ),
        pytest.param(
            "${CLAUDE_PLUGIN_ROOT}/skills/hello/server file",
            # A space in the command path is a deliberate single path only
            # alongside args; without them the command reads as two words.
            ("--serve",),
            "skills/hello/server file",
            "#!/bin/sh\nexit 0\n",
            "chmod +x 'my-plugin-1.0.0/skills/hello/server file'",
            id="space-in-command-name",
        ),
    ],
)
def test_printed_chmod_names_only_the_command_path(
    tmp_path: Path,
    apm_binary_path: Path,
    command: str,
    args: tuple[str, ...] | None,
    script_relpath: str,
    script_text: str,
    expected_chmod: str | None,
) -> None:
    """The printed chmod restores the executed command file only (#8055 review).

    An arg is read, not executed, so neither a missing data arg nor an
    interpreter's script arg is named; a command file name holding a space is
    named whole, quoted so the step runs exactly as printed.
    """
    runner, env, producer, consumer = _world(tmp_path, apm_binary_path)
    bundle = _pack(
        runner,
        producer,
        env,
        archive=True,
        command=command,
        args=args,
        script_relpath=script_relpath,
        script_text=script_text,
    )
    shutil.copy2(bundle, consumer / bundle.name)
    manifest = consumer / "apm.yml"
    manifest.write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm: []\n",
        encoding="utf-8",
    )

    refused = runner.run(
        ("install", "--target", "claude", f"./{bundle.name}"), cwd=consumer, env=env
    )
    output = refused.stdout + refused.stderr
    assert refused.returncode == 1, output
    assert "Nothing was installed" in output, output

    extract = _printed_step(output, "python3 -m zipfile -e")
    assert extract, output
    _run_printed(extract, consumer, env)
    chmod = _printed_step(output, "chmod +x")
    assert chmod == expected_chmod, output
    if chmod is not None:
        _run_printed(chmod, consumer, env)

    declared = re.search(r"- path: (\".*?\")'", output)
    assert declared, output
    document = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    document["dependencies"]["apm"] = [{"path": json.loads(declared.group(1))}]
    manifest.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    remedy = re.search(r"'(apm install [^']+)' to install the plugin whole", output)
    assert remedy, output
    installed = runner.run(tuple(shlex.split(remedy.group(1))[1:]), cwd=consumer, env=env)
    assert installed.returncode == 0, installed.stdout + installed.stderr

    entry = json.loads((consumer / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["repro"]
    assert "${CLAUDE_PLUGIN_ROOT}" not in json.dumps(entry), entry
    if command == "node":
        assert entry["command"] == "node", entry
        (script_arg,) = entry["args"]
        script_path = Path(script_arg.replace("${CLAUDE_PROJECT_DIR:-.}", str(consumer)))
        assert script_path.is_file(), entry
        return
    server_path = Path(entry["command"].replace("${CLAUDE_PROJECT_DIR:-.}", str(consumer)))
    assert server_path.is_file(), entry
    if os.name == "posix":
        assert os.access(server_path, os.X_OK), entry
        started = subprocess.run(
            [str(server_path)], cwd=consumer, env=env, text=True, capture_output=True, check=False
        )
        assert started.returncode == 0, started.stdout + started.stderr


@pytest.mark.parametrize(
    ("case", "targets_step"),
    [
        ("git-explicit-copilot", "add 'claude' to targets in apm.yml"),
        ("git-inferred-copilot", "add 'targets: [copilot, claude]' to apm.yml"),
        ("git-inferred-empty", "add 'targets: [claude]' to apm.yml"),
        ("git-explicit-claude", None),
        ("user-scope", None),
    ],
)
def test_printed_steps_install_whole_for_every_team_shape(
    tmp_path: Path, apm_binary_path: Path, case: str, targets_step: str | None
) -> None:
    """Every printed step, run as printed, installs the plugin whole (#8055).

    In a git checkout whose team -- declared in apm.yml or inferred from
    what git records -- omits claude, the overlay drops the printed
    ``--target claude`` from the MCP write, so the steps must add claude
    to the team first (the whole line when the team is inferred). With
    claude already a team target, and in user scope, no targets step is
    printed and none is needed.
    """
    runner, env, producer, consumer = _world(tmp_path, apm_binary_path)
    bundle = _pack(runner, producer, env, archive=False)
    shutil.copytree(bundle, consumer / bundle.name)
    home = Path(env["HOME"])
    (home / ".claude").mkdir(exist_ok=True)

    if case == "user-scope":
        manifest = home / ".apm" / "apm.yml"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(
            "name: consumer\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n  apm: []\n",
            encoding="utf-8",
        )
        config = home / ".claude.json"
        skill = home / ".claude" / "skills" / "hello" / "SKILL.md"
        configured = runner.run(
            ("config", "set", "policy-source", env["APM_POLICY_SOURCE"]),
            cwd=consumer,
            env=env,
        )
        assert configured.returncode == 0, configured.stdout + configured.stderr
        install_args = ("install", "-g", "--target", "claude", f"./{bundle.name}")
    else:
        subprocess.run(["git", "init", "--quiet", str(consumer)], check=True)
        manifest = consumer / "apm.yml"
        if case in ("git-inferred-copilot", "git-inferred-empty"):
            (consumer / "apm.lock.yaml").write_text("lockfile_version: '1'\n", encoding="utf-8")
            if case == "git-inferred-copilot":
                marker = consumer / ".github" / "prompts" / "x.prompt.md"
                marker.parent.mkdir(parents=True)
                marker.write_text("x\n", encoding="utf-8")
                subprocess.run(
                    ["git", "-C", str(consumer), "add", ".github/prompts/x.prompt.md"],
                    check=True,
                )
            manifest.write_text(
                "name: consumer\nversion: 1.0.0\ndependencies:\n  apm: []\n", encoding="utf-8"
            )
        else:
            declared_targets = "[copilot]" if case == "git-explicit-copilot" else "[claude]"
            manifest.write_text(
                f"name: consumer\nversion: 1.0.0\ntargets: {declared_targets}\n"
                "dependencies:\n  apm: []\n",
                encoding="utf-8",
            )
        config = consumer / ".mcp.json"
        skill = consumer / ".claude" / "skills" / "hello" / "SKILL.md"
        install_args = ("install", "--target", "claude", f"./{bundle.name}")
    before = manifest.read_bytes()

    refused = runner.run(install_args, cwd=consumer, env=env)
    output = refused.stdout + refused.stderr
    assert refused.returncode == 1, output
    assert "Nothing was installed" in output, output
    assert manifest.read_bytes() == before, output
    assert not config.exists(), output
    if targets_step is None:
        assert "to targets in apm.yml" not in output, output
        assert "add 'targets:" not in output, output
    else:
        assert targets_step in output, output

    # Run every printed step exactly: extract/chmod when printed, the
    # manifest edits (declare the folder, join the team), then the
    # printed apm install command.
    for prefix in ("python3 -m zipfile -e", "chmod +x"):
        printed = _printed_step(output, prefix)
        if printed is not None:
            _run_printed(printed, consumer, env)
    declared = re.search(r"- path: (\".*?\")'", output)
    assert declared, output
    document = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    document["dependencies"]["apm"] = [{"path": json.loads(declared.group(1))}]
    if "add 'claude' to targets in apm.yml" in output:
        document["targets"] = [*document["targets"], "claude"]
    else:
        whole_line = re.search(r"add '(targets: \[[^\]]+\])' to apm\.yml", output)
        if whole_line:
            document["targets"] = yaml.safe_load(whole_line.group(1))["targets"]
    manifest.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    remedy = re.search(r"'(apm install [^']+)' to install the plugin whole", output)
    assert remedy, output
    installed = runner.run(tuple(shlex.split(remedy.group(1))[1:]), cwd=consumer, env=env)
    assert installed.returncode == 0, installed.stdout + installed.stderr

    assert skill.is_file(), installed.stdout + installed.stderr
    servers = json.loads(config.read_text(encoding="utf-8"))["mcpServers"]
    assert "${CLAUDE_PLUGIN_ROOT}" not in json.dumps(servers["repro"]), servers
    server_path = Path(
        servers["repro"]["command"].replace("${CLAUDE_PROJECT_DIR:-.}", str(consumer))
    )
    assert server_path.is_file(), servers
    if case in ("git-explicit-copilot", "git-inferred-copilot"):
        final = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        assert final["targets"] == ["copilot", "claude"], final
    if case == "git-inferred-empty":
        final = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        assert final["targets"] == ["claude"], final
