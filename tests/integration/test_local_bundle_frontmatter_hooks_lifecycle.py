"""Bundle Markdown frontmatter hooks follow the bundle hook approval (#5248).

A local bundle's command ``.md`` or ``SKILL.md`` whose frontmatter declares
``hooks`` is parked like a bundle ``hooks/`` file: ``apm install <bundle>``
skips it and names it until the bundle's exact-content key is approved, then
deploys it. Markdown without frontmatter ``hooks`` deploys as before.

D6 = B (#7186): Claude targets take the native route; the loose route's contract is
proven on Copilot, so these cells install for a Copilot consumer.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path

import pytest

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.security.executables import local_bundle_approval_key
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._marketplace_pack_kit import MarketplacePackWorld, output, tree_bytes, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.e2e,
    pytest.mark.promise("P-OWN-local-bundle-hook-trust"),
]

_HOOKS = (
    "hooks:\n  PreToolUse:\n    - matcher: Bash\n      hooks:\n"
    "        - type: command\n          command: echo bundled\n"
)
_COMMAND = "---\ndescription: Run it\n{hooks}---\nRun.\n"
# Names hooks: frontmatter with neither "hooks" nor a backslash declares none unparsed.
_MALFORMED = "---\ndescription: [unclosed hooks\n---\nRun.\n"
_SKILL = "---\nname: hs\ndescription: Skill hs\n{hooks}---\n# hs\n"
_AGENT = "---\nname: helper\ndescription: Helper agent\n{hooks}---\nHelp.\n"
# Frontmatter a scan can judge without parsing: no "hooks" in any case, no backslash.
_UNMARKED = {
    "malformed-unmarked": "---\ndescription: [unclosed\n---\nRun.\n",
    "non-mapping-unmarked": "---\n- run\n- it\n---\nRun.\n",
}
_PACKED = {
    "command": "commands/run.md",
    "upper-case-key": "commands/run.md",
    **dict.fromkeys(_UNMARKED, "commands/run.md"),
    "skill": "skills/hs/SKILL.md",
    "agent": "agents/helper.agent.md",
    "malformed": "commands/run.md",
}
_DEPLOYED = {
    "command": ".github/prompts/run.prompt.md",
    "upper-case-key": ".github/prompts/run.prompt.md",
    **dict.fromkeys(_UNMARKED, ".github/prompts/run.prompt.md"),
    "skill": ".agents/skills/hs/SKILL.md",
    "agent": ".github/agents/helper.agent.md",
    "malformed": ".github/prompts/run.prompt.md",
}
_TARGET = "copilot"
_ROOTS = (".github", ".agents")  # where a Copilot loose install writes


def _tree(consumer: Path) -> dict[str, bytes]:
    """Every byte the Copilot loose route may write, keyed by consumer-relative path."""
    return {
        f"{root}/{rel}": data
        for root in _ROOTS
        for rel, data in tree_bytes(consumer / root).items()
    }


def _bundle(
    world: MarketplacePackWorld,
    tmp_path: Path,
    hooked: str | None,
    name: str = "fmpkg",
    hook_config: bool = False,
) -> tuple[Path, str]:
    """Pack a command and a skill; give *hooked*'s packed file frontmatter hooks."""
    producer = world.isolated.work_root / name
    write(
        producer / "apm.yml",
        f"name: {name}\nversion: 1.0.0\ndescription: f\nlicense: MIT\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    write(producer / ".apm" / "prompts" / "run.prompt.md", _COMMAND.format(hooks=""))
    write(producer / ".apm" / "skills" / "hs" / "SKILL.md", _SKILL.format(hooks=""))
    write(producer / ".apm" / "agents" / "helper.agent.md", _AGENT.format(hooks=""))
    if hook_config:
        config = {
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/x.sh"}]}
                ]
            }
        }
        write(producer / ".apm" / "hooks" / "hooks.json", json.dumps(config))
        write(producer / ".apm" / "hooks" / "scripts" / "x.sh", "#!/bin/sh\necho hi\n").chmod(0o755)
    (producer / ".claude").mkdir()
    world.apm(producer, "install", "--no-policy")
    world.apm(producer, "pack", "-o", str(tmp_path / "out"))
    bundle = tmp_path / "out" / f"{name}-1.0.0"
    if hooked is not None:
        text = {
            "command": _COMMAND.format(hooks=_HOOKS),
            "skill": _SKILL.format(hooks=_HOOKS),
            "agent": _AGENT.format(hooks=_HOOKS),
            "malformed": _MALFORMED,
            "malformed-agent": _MALFORMED,
            "upper-case-key": "---\ndescription: Run it\nHOOKS:\n  Stop: []\n---\nRun.\n",
            **_UNMARKED,
            "undecodable-agent": "---\nname: helper\n---\n\udcff\n",
        }[hooked]
        rel = _PACKED["agent" if hooked.endswith("-agent") else hooked]
        packed = bundle / rel
        packed.write_bytes(text.encode("utf-8", errors="surrogateescape"))
        lock = load_yaml(bundle / "apm.lock.yaml")
        lock["pack"]["bundle_files"][rel] = hashlib.sha256(packed.read_bytes()).hexdigest()
        dump_yaml(lock, bundle / "apm.lock.yaml")
    info = detect_local_bundle(bundle)
    key = local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )
    return bundle, key


def _consumer(world: MarketplacePackWorld, name: str, target: str = _TARGET) -> Path:
    consumer = world.consumer(name, targets=(target,))
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {}
    dump_yaml(manifest, consumer / "apm.yml")
    return consumer


# Frontmatter that cannot be parsed counts as declaring hooks (fail closed).
@pytest.mark.parametrize("hooked", ["command", "skill", "agent", "malformed", "upper-case-key"])
def test_bundle_markdown_with_frontmatter_hooks_is_parked_until_approved(
    tmp_path: Path, apm_binary_path: Path, hooked: str
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _bundle(world, tmp_path, hooked)
    consumer = _consumer(world, f"{hooked}-consumer")
    other = "command" if hooked == "skill" else "skill"

    text = output(world.apm(consumer, "install", str(bundle), "--no-policy"))

    assert f"Skipped packed bundle hooks file '{_PACKED[hooked]}'" in text, text
    assert not (consumer / _DEPLOYED[hooked]).exists()
    assert (consumer / _DEPLOYED[other]).is_file()
    assert _DEPLOYED[hooked] not in world.lock(consumer).get("local_deployed_files", [])
    pending = world.apm(consumer, "approve", "--pending")
    commands = re.findall(r"apm approve '([^']+)'", pending.stdout)
    assert commands == [key], pending.stdout
    approved = output(world.apm(consumer, "approve", commands[0]))
    assert "[+] Approved local bundle 'fmpkg': hooks" in approved, approved
    before = _tree(consumer)
    world.apm(consumer, "install", str(bundle), "--no-policy", "--dry-run")
    assert _tree(consumer) == before

    world.apm(consumer, "install", str(bundle), "--no-policy")

    pending = output(world.apm(consumer, "approve", "--pending"))
    assert "All packages with executables are approved." in pending, pending
    deployed = consumer / _DEPLOYED[hooked]
    assert deployed.read_bytes() == (bundle / _PACKED[hooked]).read_bytes()
    assert _DEPLOYED[hooked] in world.lock(consumer)["local_deployed_files"]
    world.apm(consumer, "audit", "--ci", "--no-policy")


# Frontmatter naming neither "hooks" nor an escape cannot declare a hooks key,
# whether or not it parses as a mapping.
@pytest.mark.parametrize("unmarked", [None, *_UNMARKED])
def test_bundle_markdown_without_frontmatter_hooks_deploys_unapproved(
    tmp_path: Path, apm_binary_path: Path, unmarked: str | None
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, _key = _bundle(world, tmp_path, unmarked)
    consumer = _consumer(world, "plain-consumer")

    text = output(world.apm(consumer, "install", str(bundle), "--no-policy"))

    assert "Skipped packed bundle hooks file" not in text, text
    for kind in ("command", "skill", "agent"):
        assert (consumer / _DEPLOYED[kind]).read_bytes() == (bundle / _PACKED[kind]).read_bytes()


@pytest.mark.parametrize(
    ("hooked", "reported"),
    [
        pytest.param(
            "agent", "Skipped packed bundle hooks file 'agents/helper.agent.md'", id="hooks"
        ),
        # A rendered agent's YAML is the renderer's to judge: invalid YAML is
        # ignored with its warning (so no hooks reach the TOML). Undecodable bytes
        # fail the hooks scan closed before any render.
        pytest.param("malformed-agent", "invalid YAML frontmatter was ignored", id="bad-yaml"),
        pytest.param(
            "undecodable-agent",
            "Skipped packed bundle hooks file 'agents/helper.agent.md'",
            id="bad-bytes",
        ),
    ],
)
def test_rendered_bundle_agent_frontmatter_is_judged_by_hooks_then_renderer(
    tmp_path: Path, apm_binary_path: Path, hooked: str, reported: str
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, _key = _bundle(world, tmp_path, hooked)
    consumer = world.consumer("codex-consumer", targets=("codex",))
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {}
    dump_yaml(manifest, consumer / "apm.yml")

    text = output(world.apm(consumer, "install", str(bundle), "--no-policy"))

    assert reported in text, text
    rendered = consumer / ".codex" / "agents" / "helper.toml"
    if hooked == "malformed-agent":
        assert "Skipped packed bundle hooks file" not in text, text
        assert "echo bundled" not in rendered.read_text(encoding="utf-8")
        assert ".codex/agents/helper.toml" in world.lock(consumer)["local_deployed_files"]
    else:
        assert not rendered.exists()
        lock = world.lock(consumer) if (consumer / "apm.lock.yaml").exists() else {}
        assert ".codex/agents/helper.toml" not in ((lock or {}).get("local_deployed_files") or [])


_RULE = "---\napplyTo: '**'\ndescription: Style\n---\nUse tabs.\n"
_BAD_RULES = {
    "bad-utf8": b"---\napplyTo: '**'\nnote: \xff\n---\nUse tabs.\n",
    "bad-yaml": b"---\napplyTo: [unclosed\n---\nUse tabs.\n",
}


@pytest.mark.parametrize("approved", [False, True], ids=["unapproved", "approved"])
@pytest.mark.parametrize("bad", sorted(_BAD_RULES))
def test_converted_instruction_with_unreadable_frontmatter_deploys_nothing(
    tmp_path: Path, apm_binary_path: Path, bad: str, approved: bool
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = world.isolated.work_root / "rulepkg"
    write(
        producer / "apm.yml",
        "name: rulepkg\nversion: 1.0.0\ndescription: r\nlicense: MIT\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    write(producer / ".apm" / "instructions" / "style.instructions.md", _RULE)
    (producer / ".claude").mkdir()
    world.apm(producer, "install", "--no-policy")
    world.apm(producer, "pack", "-o", str(tmp_path / "out"))
    bundle = tmp_path / "out" / "rulepkg-1.0.0"
    (packed,) = [
        rel
        for rel in load_yaml(bundle / "apm.lock.yaml")["pack"]["bundle_files"]
        if rel.endswith(".md")
    ]
    (bundle / packed).write_bytes(_BAD_RULES[bad])
    lock = load_yaml(bundle / "apm.lock.yaml")
    lock["pack"]["bundle_files"][packed] = hashlib.sha256(_BAD_RULES[bad]).hexdigest()
    dump_yaml(lock, bundle / "apm.lock.yaml")
    # Copilot deploys instructions verbatim; Cursor converts them (frontmatter read).
    consumer = _consumer(world, "rule-consumer", target="cursor")
    if approved:
        info = detect_local_bundle(bundle)
        key = local_bundle_approval_key(
            info.package_id,
            str(info.plugin_json.get("version") or ""),
            info.source_dir,
            info.lockfile,
        )
        manifest = load_yaml(consumer / "apm.yml")
        manifest["executables"] = {"allow": {key: {"hooks": True}}}
        dump_yaml(manifest, consumer / "apm.yml")

    text = output(world.apm(consumer, "install", str(bundle), "--no-policy"))

    assert "Skipped" in text and "style" in text, text
    assert list((consumer / ".cursor").rglob("style*")) == []
    lock_path = consumer / "apm.lock.yaml"
    rows = (
        (load_yaml(lock_path) or {}).get("local_deployed_files") or [] if lock_path.exists() else []
    )
    assert not any("style" in str(row) for row in rows), rows


def test_bundle_txt_command_with_frontmatter_hooks_is_parked(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A packed command lowered to Markdown is checked whatever its packed suffix."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, _key = _bundle(world, tmp_path, None)
    text_command = _COMMAND.format(hooks=_HOOKS).encode("utf-8")
    (bundle / "commands" / "run.txt").write_bytes(text_command)
    lock = load_yaml(bundle / "apm.lock.yaml")
    lock["pack"]["bundle_files"]["commands/run.txt"] = hashlib.sha256(text_command).hexdigest()
    dump_yaml(lock, bundle / "apm.lock.yaml")
    consumer = _consumer(world, "txt-consumer")

    text = output(world.apm(consumer, "install", str(bundle), "--no-policy"))

    assert "Skipped packed bundle hooks file 'commands/run.txt'" in text, text
    assert list((consumer / ".github" / "prompts").glob("run.txt*")) == []
    rows = world.lock(consumer).get("local_deployed_files") or []
    assert not any("run.txt" in str(row) for row in rows), rows


@pytest.mark.parametrize("withdrawal", ["revoked", "denied"])
def test_withdrawn_approval_retires_deployed_markdown_with_frontmatter_hooks(
    tmp_path: Path, apm_binary_path: Path, withdrawal: str
) -> None:
    """#5254: the next install retires hooked Markdown a withdrawn key admitted."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _bundle(world, tmp_path, "command")
    consumer = _consumer(world, "retire-consumer")
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {"allow": {key: {"hooks": True}}}
    dump_yaml(manifest, consumer / "apm.yml")
    world.apm(consumer, "install", str(bundle), "--no-policy")
    hooked, plain = consumer / _DEPLOYED["command"], consumer / _DEPLOYED["skill"]
    assert hooked.is_file() and plain.is_file()
    before = _tree(consumer)

    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {} if withdrawal == "revoked" else {"deny": {key: {"hooks": True}}}
    dump_yaml(manifest, consumer / "apm.yml")
    text = output(world.apm(consumer, "install", "--no-policy"))

    assert "Retired 1 Markdown file(s) with frontmatter hooks from local bundle 'fmpkg'" in text
    assert not hooked.exists()
    after = _tree(consumer)
    # Only the retired file and its emptied approval record leave the target roots.
    record = ".github/apm-bundle-markdown-hooks.json"
    assert record in before and record not in after
    assert {
        rel: data for rel, data in before.items() if rel not in {_DEPLOYED["command"], record}
    } == after
    lock = world.lock(consumer)
    assert _DEPLOYED["command"] not in lock["local_deployed_files"]
    assert _DEPLOYED["skill"] in lock["local_deployed_files"]

    # Converged: the next install retires nothing more and changes no bytes.
    again = output(world.apm(consumer, "install", "--no-policy"))
    assert "Retired" not in again, again
    assert _tree(consumer) == after


@pytest.mark.parametrize(
    "command",
    [("install", "--no-policy"), ("update", "--yes")],
    ids=["install", "update"],
)
def test_a_refused_manifest_retires_no_bundle_hooks(
    tmp_path: Path, apm_binary_path: Path, command: tuple[str, ...]
) -> None:
    """#5455: a manifest refused for a duplicate local spelling retires nothing.

    The approval is withdrawn, so a completed install would retire the hooked
    Markdown; the refusal comes first and leaves every byte in place.
    """
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _bundle(world, tmp_path, "command")
    consumer = _consumer(world, "refused-consumer")
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {"allow": {key: {"hooks": True}}}
    dump_yaml(manifest, consumer / "apm.yml")
    world.apm(consumer, "install", str(bundle), "--no-policy")
    write(consumer / "vendor" / "a" / "apm.yml", "name: a\nversion: 1.0.0\n")
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {}
    manifest.setdefault("dependencies", {})["apm"] = ["./vendor/a", "./vendor/a/"]
    dump_yaml(manifest, consumer / "apm.yml")
    before = _tree(consumer)
    lock_before = (consumer / "apm.lock.yaml").read_bytes()

    result = world.apm(consumer, *command, expect=1)

    assert "declares the same local dependency directory twice" in output(result)
    assert (consumer / _DEPLOYED["command"]).is_file()
    assert _tree(consumer) == before
    assert (consumer / "apm.lock.yaml").read_bytes() == lock_before


def test_withdrawn_approval_keeps_hooked_markdown_edited_outside_apm(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _bundle(world, tmp_path, "command")
    consumer = _consumer(world, "edited-consumer")
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {"allow": {key: {"hooks": True}}}
    dump_yaml(manifest, consumer / "apm.yml")
    world.apm(consumer, "install", str(bundle), "--no-policy")
    hooked = consumer / _DEPLOYED["command"]
    edited = hooked.read_bytes() + b"Edited by hand.\n"
    hooked.write_bytes(edited)

    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {}
    dump_yaml(manifest, consumer / "apm.yml")
    text = output(world.apm(consumer, "install", "--no-policy"))

    assert "Kept 1 Markdown file(s) with frontmatter hooks" in text, text
    assert "edited, unreadable or have no recorded hash" in text, text
    assert _DEPLOYED["command"] in text, text
    assert hooked.read_bytes() == edited
    assert _DEPLOYED["command"] in world.lock(consumer)["local_deployed_files"]


@pytest.mark.parametrize("withdrawn", [False, True], ids=["still-approved", "withdrawn"])
def test_fresh_clone_without_apm_modules_keeps_or_retires_by_the_committed_record(
    tmp_path: Path, apm_binary_path: Path, withdrawn: bool
) -> None:
    """#5254 R3: the approval record is committed, so a fresh clone needs no apm_modules."""
    import shutil

    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _bundle(world, tmp_path, "command")
    consumer = _consumer(world, "clone-consumer")
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {"allow": {key: {"hooks": True}}}
    dump_yaml(manifest, consumer / "apm.yml")
    world.apm(consumer, "install", str(bundle), "--no-policy")
    shutil.rmtree(consumer / "apm_modules", ignore_errors=True)
    hooked = consumer / _DEPLOYED["command"]
    if withdrawn:
        manifest["executables"] = {}
        dump_yaml(manifest, consumer / "apm.yml")

    text = output(world.apm(consumer, "install", "--no-policy"))

    assert hooked.exists() is not withdrawn, text
    assert ("Retired 1 Markdown file(s) with frontmatter hooks" in text) is withdrawn, text
    assert (consumer / _DEPLOYED["skill"]).is_file()


@pytest.mark.parametrize("withdrawal", ["revoked", "denied"])
def test_a_shared_hooked_file_follows_the_other_grant_unless_denied(
    tmp_path: Path, apm_binary_path: Path, withdrawal: str
) -> None:
    """#5254: a revoked bundle keeps a path another granted bundle records; a deny wins."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    first, first_key = _bundle(world, tmp_path, "command")
    second, second_key = _bundle(world, tmp_path, "command", name="otherpkg")
    consumer = _consumer(world, "shared-consumer")
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {"allow": {first_key: {"hooks": True}, second_key: {"hooks": True}}}
    dump_yaml(manifest, consumer / "apm.yml")
    world.apm(consumer, "install", str(first), "--no-policy")
    world.apm(consumer, "install", str(second), "--no-policy")
    hooked = consumer / _DEPLOYED["command"]
    assert hooked.is_file()

    manifest = load_yaml(consumer / "apm.yml")
    del manifest["executables"]["allow"][first_key]
    if withdrawal == "denied":
        manifest["executables"]["deny"] = {first_key: {"hooks": True}}
    dump_yaml(manifest, consumer / "apm.yml")
    text = output(world.apm(consumer, "install", "--no-policy"))

    assert hooked.exists() is (withdrawal == "revoked"), text
    assert ("Retired 1 Markdown file(s) with frontmatter hooks" in text) is (
        withdrawal == "denied"
    ), text


@pytest.mark.parametrize("command", ["install", "update", "prune"])
def test_an_unreadable_record_in_another_target_refuses_before_any_change(
    tmp_path: Path, apm_binary_path: Path, command: str
) -> None:
    """#5254 R4/R6: every record is read before anything is retired, by every command."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _bundle(world, tmp_path, "command")
    consumer = world.consumer("two-target-consumer", targets=("cursor", "copilot"))
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {"allow": {key: {"hooks": True}}}
    dump_yaml(manifest, consumer / "apm.yml")
    world.apm(consumer, "install", str(bundle), "--no-policy")
    broken = consumer / ".github" / "apm-bundle-markdown-hooks.json"
    broken.write_text("{not json\n", encoding="utf-8")
    manifest["executables"] = {}
    dump_yaml(manifest, consumer / "apm.yml")
    before = {root: tree_bytes(consumer / root) for root in (".cursor", ".github")}
    lock_before = (consumer / "apm.lock.yaml").read_bytes()

    args = (command, "--no-policy") if command == "install" else (command,)
    result = world.apm(consumer, *args, expect=1)

    text = output(result)
    assert "Traceback" not in result.stdout + result.stderr, text
    assert ".github/apm-bundle-markdown-hooks.json" in text, text
    assert {root: tree_bytes(consumer / root) for root in (".cursor", ".github")} == before
    assert (consumer / "apm.lock.yaml").read_bytes() == lock_before


def test_an_unreadable_record_refuses_before_bundle_hooks_are_retired(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5254 R5: the record preflight runs before the hook and canvas re-checks."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _bundle(world, tmp_path, "command", hook_config=True)
    consumer = _consumer(world, "preflight-consumer")
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {"allow": {key: {"hooks": True}}}
    dump_yaml(manifest, consumer / "apm.yml")
    world.apm(consumer, "install", str(bundle), "--no-policy")
    assert (consumer / ".github" / "hooks" / "fmpkg-hooks.json").is_file()
    (consumer / ".github" / "apm-bundle-markdown-hooks.json").write_text("{not json\n")
    manifest["executables"] = {}
    dump_yaml(manifest, consumer / "apm.yml")
    before = _tree(consumer)
    lock_before = (consumer / "apm.lock.yaml").read_bytes()

    result = world.apm(consumer, "install", "--no-policy", expect=1)

    assert ".github/apm-bundle-markdown-hooks.json" in output(result), output(result)
    assert _tree(consumer) == before
    assert (consumer / "apm.lock.yaml").read_bytes() == lock_before


def test_retirement_stays_within_its_scope(tmp_path: Path, apm_binary_path: Path) -> None:
    """#5254: a project re-check never touches user-scope files, and the reverse."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _bundle(world, tmp_path, "command")
    home = world.isolated.home
    write(home / ".apm" / "apm.yml", f"name: user\nversion: 0.1.0\ntargets: [{_TARGET}]\n")
    for manifest_path in (home / ".apm" / "apm.yml",):
        manifest = load_yaml(manifest_path)
        manifest["executables"] = {"allow": {key: {"hooks": True}}}
        dump_yaml(manifest, manifest_path)
    world.apm(world.isolated.work_root, "install", "-g", str(bundle), "--no-policy")
    consumer = _consumer(world, "scope-consumer")
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {"allow": {key: {"hooks": True}}}
    dump_yaml(manifest, consumer / "apm.yml")
    world.apm(consumer, "install", str(bundle), "--no-policy")
    user_file = home / ".copilot" / "prompts" / "run.prompt.md"
    project_file = consumer / _DEPLOYED["command"]
    assert user_file.is_file() and project_file.is_file()

    user_manifest = load_yaml(home / ".apm" / "apm.yml")
    user_manifest["executables"] = {}
    dump_yaml(user_manifest, home / ".apm" / "apm.yml")
    world.apm(world.isolated.work_root, "install", "-g", "--no-policy")
    assert not user_file.exists()
    assert project_file.is_file()

    user_manifest["executables"] = {"allow": {key: {"hooks": True}}}
    dump_yaml(user_manifest, home / ".apm" / "apm.yml")
    world.apm(world.isolated.work_root, "install", "-g", str(bundle), "--no-policy")
    assert user_file.is_file()
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {}
    dump_yaml(manifest, consumer / "apm.yml")
    world.apm(consumer, "install", "--no-policy")
    assert not project_file.exists()
    assert user_file.is_file()


@pytest.mark.parametrize(
    ("install_targets", "after_targets", "hooked", "deployed"),
    [
        pytest.param(["codex"], ["codex"], "skill", ".agents/skills/hs/SKILL.md", id="codex-skill"),
        pytest.param(
            ["copilot"], ["codex"], "command", ".github/prompts/run.prompt.md", id="retargeted"
        ),
    ],
)
def test_withdrawal_reaches_deploy_roots_and_dropped_targets(
    tmp_path: Path,
    apm_binary_path: Path,
    install_targets: list[str],
    after_targets: list[str],
    hooked: str,
    deployed: str,
) -> None:
    """#5254 T2/T3: a primitive deploy_root and a no-longer-named target are re-checked."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _bundle(world, tmp_path, hooked)
    consumer = world.consumer("roots-consumer", targets=tuple(install_targets))
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {"allow": {key: {"hooks": True}}}
    dump_yaml(manifest, consumer / "apm.yml")
    world.apm(consumer, "install", str(bundle), "--no-policy")
    assert (consumer / deployed).is_file()

    manifest["executables"] = {}
    manifest["targets"] = after_targets
    dump_yaml(manifest, consumer / "apm.yml")
    for marker in {"copilot": ".github", "codex": ".codex"}.values():
        (consumer / marker).mkdir(exist_ok=True)
    text = output(world.apm(consumer, "install", "--no-policy"))

    assert not (consumer / deployed).exists(), text
    assert "Retired 1 Markdown file(s) with frontmatter hooks" in text, text


def test_an_edited_hooked_file_under_a_granted_bundle_is_named_as_kept(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5254 N1: no "Retired 0" with a revocation reason while the approval holds."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _bundle(world, tmp_path, "command")
    consumer = _consumer(world, "granted-edit-consumer")
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {"allow": {key: {"hooks": True}}}
    dump_yaml(manifest, consumer / "apm.yml")
    world.apm(consumer, "install", str(bundle), "--no-policy")
    hooked = consumer / _DEPLOYED["command"]
    edited = hooked.read_bytes() + b"Edited by hand.\n"
    hooked.write_bytes(edited)

    text = output(world.apm(consumer, "install", "--no-policy"))

    assert "Retired" not in text, text
    assert "approval no longer granted" not in text, text
    assert "Kept 1 Markdown file(s) with frontmatter hooks" in text, text
    assert _DEPLOYED["command"] in text, text
    assert hooked.read_bytes() == edited


def test_an_unresolvable_user_root_is_named_and_leaves_other_bundles_alone(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5254: a root the scope cannot resolve (two OneDrive mounts) is skipped and named."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _bundle(world, tmp_path, "command")
    home = world.isolated.home
    (home / ".copilot").mkdir(exist_ok=True)
    write(home / ".apm" / "apm.yml", f"name: user\nversion: 0.1.0\ntargets: [{_TARGET}]\n")
    manifest = load_yaml(home / ".apm" / "apm.yml")
    manifest["executables"] = {"allow": {key: {"hooks": True}}}
    dump_yaml(manifest, home / ".apm" / "apm.yml")
    world.apm(world.isolated.work_root, "install", "-g", str(bundle), "--no-policy")
    user_file = home / ".copilot" / "prompts" / "run.prompt.md"
    assert user_file.is_file()
    for mount in ("OneDrive-Org", "OneDrive-SharedLibraries-Team"):
        (home / "Library" / "CloudStorage" / mount).mkdir(parents=True)

    result = world.apm(world.isolated.work_root, "install", "-g", "--no-policy", "--verbose")

    text = output(result)
    assert "Skipped target copilot-cowork for the bundle Markdown hook re-check" in text, text
    assert user_file.is_file()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_a_fifo_in_the_pack_list_is_refused_by_name_without_blocking(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5268: a named pipe listed as a packed file never blocks install and is never read.

    The pack integrity check names it first; the frontmatter reader's own refusal is
    pinned at the owner in tests/unit/utils/test_regular_file_reads.py.
    """
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, _key = _bundle(world, tmp_path, None)
    packed = bundle / _PACKED["command"]
    packed.unlink()
    os.mkfifo(packed)
    consumer = _consumer(world, "fifo-consumer")
    before = tree_bytes(consumer)

    result = world.apm(consumer, "install", str(bundle), "--no-policy", expect=None)
    text = output(result)

    assert result.returncode != 0, text
    assert _PACKED["command"] in text, text
    assert "Traceback" not in text, text
    assert tree_bytes(consumer) == before
    assert stat.S_ISFIFO(packed.lstat().st_mode)


def test_withdrawal_retires_hooked_markdown_under_a_relocated_copilot_root(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5289: user scope with COPILOT_HOME outside HOME records absolute rows;
    the re-check keeps a granted file and retires a revoked one, dropping its row."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _bundle(world, tmp_path, "command")
    copilot_root = tmp_path / "relocated-copilot"
    copilot_root.mkdir()
    world.env["COPILOT_HOME"] = str(copilot_root)
    home = world.isolated.home
    user_manifest_path = home / ".apm" / "apm.yml"
    write(user_manifest_path, f"name: user\nversion: 0.1.0\ntargets: [{_TARGET}]\n")
    user_manifest = load_yaml(user_manifest_path)
    user_manifest["executables"] = {"allow": {key: {"hooks": True}}}
    dump_yaml(user_manifest, user_manifest_path)
    world.apm(world.isolated.work_root, "install", "-g", str(bundle), "--no-policy")
    hooked = copilot_root / "prompts" / "run.prompt.md"
    plain = copilot_root / "agents" / "helper.agent.md"
    assert hooked.is_file() and plain.is_file()
    lock_path = home / ".apm" / "apm.lock.yaml"
    assert hooked.as_posix() in (load_yaml(lock_path).get("local_deployed_files") or [])

    granted = output(world.apm(world.isolated.work_root, "install", "-g", "--no-policy"))
    assert "Retired" not in granted, granted
    assert hooked.is_file()

    user_manifest["executables"] = {}
    dump_yaml(user_manifest, user_manifest_path)
    text = output(world.apm(world.isolated.work_root, "install", "-g", "--no-policy"))

    assert "Retired 1 Markdown file(s) with frontmatter hooks" in text, text
    assert not hooked.exists()
    assert plain.is_file()
    rows = load_yaml(lock_path).get("local_deployed_files") or []
    assert hooked.as_posix() not in rows, rows
    assert plain.as_posix() in rows, rows


@pytest.mark.parametrize("withdrawal", ["revoked", "denied"])
def test_an_explicit_bundle_reinstall_retires_hooked_markdown_a_withdrawn_key_admitted(
    tmp_path: Path, apm_binary_path: Path, withdrawal: str
) -> None:
    """#5308 review: ``apm install <bundle>`` retires as a plain install does."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _bundle(world, tmp_path, "command")
    consumer = _consumer(world, "explicit-retire-consumer")
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {"allow": {key: {"hooks": True}}}
    dump_yaml(manifest, consumer / "apm.yml")
    world.apm(consumer, "install", str(bundle), "--no-policy")
    hooked, plain = consumer / _DEPLOYED["command"], consumer / _DEPLOYED["skill"]
    assert hooked.is_file() and plain.is_file()

    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {} if withdrawal == "revoked" else {"deny": {key: {"hooks": True}}}
    dump_yaml(manifest, consumer / "apm.yml")
    text = output(world.apm(consumer, "install", str(bundle), "--no-policy"))

    assert "Retired 1 Markdown file(s) with frontmatter hooks from local bundle 'fmpkg'" in text
    assert not hooked.exists()
    assert plain.is_file()
    lock = world.lock(consumer)
    assert _DEPLOYED["command"] not in lock["local_deployed_files"]
    assert _DEPLOYED["skill"] in lock["local_deployed_files"]


@pytest.mark.parametrize("mode", ["kept", "dry-run"])
def test_an_explicit_bundle_reinstall_reports_each_markdown_retirement_once(
    tmp_path: Path, apm_binary_path: Path, mode: str
) -> None:
    """#6469 (I9): the bundle Markdown hook re-check runs once per bundle install.

    A withdrawn key leaves one hooked Markdown file to retire. Edited outside
    APM, it is kept and named once; under ``--dry-run`` the preview is printed once.
    """
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _bundle(world, tmp_path, "command")
    consumer = _consumer(world, f"once-{mode}-consumer")
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {"allow": {key: {"hooks": True}}}
    dump_yaml(manifest, consumer / "apm.yml")
    world.apm(consumer, "install", str(bundle))
    hooked = consumer / _DEPLOYED["command"]
    if mode == "kept":
        hooked.write_bytes(hooked.read_bytes() + b"Edited by hand.\n")
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {}
    dump_yaml(manifest, consumer / "apm.yml")
    before = tree_bytes(consumer / ".claude")
    lock_before = (consumer / "apm.lock.yaml").read_bytes()

    extra = ("--dry-run",) if mode == "dry-run" else ()
    text = output(world.apm(consumer, "install", str(bundle), *extra))

    line = {
        "kept": "Kept 1 Markdown file(s) with frontmatter hooks from local bundle 'fmpkg'",
        "dry-run": "Would retire 1 Markdown file(s) with frontmatter hooks from local bundle",
    }[mode]
    assert text.count(line) == 1, text
    assert hooked.is_file()
    if mode == "dry-run":
        assert tree_bytes(consumer / ".claude") == before
        assert (consumer / "apm.lock.yaml").read_bytes() == lock_before
    else:
        assert _DEPLOYED["command"] in world.lock(consumer)["local_deployed_files"]


_ROOT_HOOKS = _HOOKS.replace("echo bundled", "${CLAUDE_PLUGIN_ROOT}/scripts/x.sh")


@pytest.mark.parametrize("hooked", ["command", "skill"])
def test_an_approved_bundle_file_that_needs_the_plugin_root_is_never_written(
    tmp_path: Path, apm_binary_path: Path, hooked: str
) -> None:
    """FU-6826a (#6826 Copilot local_bundle_hook_roots:150): the loose bundle route sets
    no ${CLAUDE_PLUGIN_ROOT} and rewrites no Markdown, so an approved Markdown file
    that runs a command from it would deploy broken. It is skipped and named with the
    declared route; the bundle's other files still deploy."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, key = _bundle(world, tmp_path, hooked)
    packed = bundle / _PACKED[hooked]
    packed.write_text(packed.read_text(encoding="utf-8").replace(_HOOKS, _ROOT_HOOKS), "utf-8")
    lock = load_yaml(bundle / "apm.lock.yaml")
    lock["pack"]["bundle_files"][_PACKED[hooked]] = hashlib.sha256(packed.read_bytes()).hexdigest()
    dump_yaml(lock, bundle / "apm.lock.yaml")
    info = detect_local_bundle(bundle)
    key = local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )
    consumer = _consumer(world, f"root-{hooked}-consumer")
    other = "command" if hooked == "skill" else "skill"
    world.apm(consumer, "install", str(bundle), "--no-policy")
    approved = output(world.apm(consumer, "approve", key))
    assert "[+] Approved local bundle 'fmpkg': hooks" in approved, approved

    text = output(world.apm(consumer, "install", str(bundle), "--no-policy"))

    assert not (consumer / _DEPLOYED[hooked]).exists(), text
    assert _DEPLOYED[hooked] not in world.lock(consumer).get("local_deployed_files", [])
    named = [line for line in text.splitlines() if _PACKED[hooked] in line and "Skipped" in line]
    assert len(named) == 1 and "${CLAUDE_PLUGIN_ROOT}" in named[0], text
    assert (
        "Install it for a Claude target (add claude to targets, with no skills: selection)"
        in named[0]
    ), text
    assert (consumer / _DEPLOYED[other]).is_file(), text


def test_a_declared_bundle_skill_whose_hook_needs_the_plugin_root_is_withheld_at_project(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL (A) for #7186: a project install with a skills: selection loads a packed
    bundle with a root plugin.json loose (D6 = B: otherwise it is a native plugin),
    where nothing sets ${CLAUDE_PLUGIN_ROOT}; a skill whose frontmatter hook runs
    from it is withheld and named once with the Claude route, so no deployed file
    carries the literal variable. The rest still installs."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, _ = _bundle(world, tmp_path, "skill")
    packed = bundle / _PACKED["skill"]
    packed.write_text(packed.read_text(encoding="utf-8").replace(_HOOKS, _ROOT_HOOKS), "utf-8")
    lock = load_yaml(bundle / "apm.lock.yaml")
    lock["pack"]["bundle_files"][_PACKED["skill"]] = hashlib.sha256(packed.read_bytes()).hexdigest()
    dump_yaml(lock, bundle / "apm.lock.yaml")
    consumer = world.consumer("declared-root-skill", targets=(_TARGET,))
    manifest = load_yaml(consumer / "apm.yml")
    manifest["dependencies"] = {"apm": [{"path": str(bundle), "skills": ["*"]}]}
    dump_yaml(manifest, consumer / "apm.yml")

    result = world.apm(consumer, "install")

    text = result.stdout + result.stderr
    warned = [line for line in text.splitlines() if line.lstrip().startswith("[!]")]
    assert len(warned) == 1, text
    assert "Skipped skill 'hs'" in warned[0] and "${CLAUDE_PLUGIN_ROOT}" in warned[0], text
    assert (
        "Install it for a Claude target (add claude to targets, with no skills: selection)"
        in warned[0]
    ), text
    assert not (consumer / _DEPLOYED["skill"]).exists(), text
    assert (consumer / _DEPLOYED["command"]).is_file(), text
    literal = [
        path.relative_to(consumer).as_posix()
        for path in consumer.rglob("*")
        if path.is_file()
        and not {"apm_modules", ".git"} & set(path.relative_to(consumer).parts)
        and "${CLAUDE_PLUGIN_ROOT}" in path.read_text(encoding="utf-8", errors="replace")
    ]
    assert literal == [], literal


_PENDING_KEY = re.compile(r"^\s*apm approve (?:-g )?'([^']+)'\s*$", re.M)


@pytest.mark.parametrize("hooked", ["command", "skill"])
def test_a_user_scope_plugin_root_frontmatter_hook_installs_the_bundle_declared(
    tmp_path: Path, apm_binary_path: Path, hooked: str
) -> None:
    """Copilot #7186 local_bundle_inventory.py:73: no route rewrites Markdown, so at -g
    a packed command or skill whose frontmatter hook runs from ${CLAUDE_PLUGIN_ROOT}
    routes an approved bundle to the declared route, which loads the plugin whole.
    Held at its first install, it takes 1.0.0's local-bundle route (#7186): the
    hooked file is skipped, never loose, and the pending exact-content key, once
    approved, loads it natively on the next ``apm install -g <bundle>``."""

    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle, _ = _bundle(world, tmp_path, hooked)
    packed = bundle / _PACKED[hooked]
    packed.write_text(packed.read_text(encoding="utf-8").replace(_HOOKS, _ROOT_HOOKS), "utf-8")
    lock = load_yaml(bundle / "apm.lock.yaml")
    lock["pack"]["bundle_files"][_PACKED[hooked]] = hashlib.sha256(packed.read_bytes()).hexdigest()
    dump_yaml(lock, bundle / "apm.lock.yaml")
    home, cwd = world.isolated.home, world.isolated.work_root
    (home / ".claude").mkdir(exist_ok=True)
    user_manifest = write(
        home / ".apm" / "apm.yml",
        "name: user\nversion: 0.1.0\ntargets: [claude]\nexecutables: {}\n",
    )

    first = world.apm(cwd, "install", "-g", str(bundle), "--no-policy")

    # Held at its first install (#7186 rule (e)): 1.0.0's local-bundle route, nothing
    # declared; the hooked file is skipped and the exact-content key is pending.
    text = output(first)
    assert f"Skipped packed bundle hooks file '{_PACKED[hooked]}'" in text, text
    assert str(bundle) not in user_manifest.read_text(encoding="utf-8"), text
    assert not (home / _DEPLOYED[hooked]).exists(), text  # parked: nothing loose
    pending = world.apm(cwd, "approve", "-g", "--pending")
    (key,) = _PENDING_KEY.findall(pending.stdout)
    assert key.startswith("fmpkg#1.0.0@sha256:"), output(pending)
    approved = world.apm(cwd, "approve", "-g", key)  # the key as printed
    assert "Approved" in output(approved), output(approved)

    world.apm(cwd, "install", "-g", str(bundle), "--no-policy")

    assert str(bundle) in user_manifest.read_text(encoding="utf-8")  # declared natively
    settings = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    enabled = [k for k, v in (settings.get("enabledPlugins") or {}).items() if v is True]
    assert [k.split("@", 1)[0] for k in enabled] == ["fmpkg"], settings
    plugin = home / ".agents" / "plugins" / "fmpkg"
    assert "${CLAUDE_PLUGIN_ROOT}/scripts/x.sh" in (plugin / _PACKED[hooked]).read_text("utf-8")
    assert not (home / _DEPLOYED[hooked]).exists()  # loaded from the plugin, not loose
