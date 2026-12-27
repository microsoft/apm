"""An upstream update under a ~/.claude linked outside HOME (#7597).

PROMISE: P-INV-I1 -- the user lockfile matches what is deployed under HOME after
every user-scope command (source: docs/src/content/docs/guides/user-scope.md).
PROMISE: P-INV-I2 -- repeating a converged command changes no bytes.

~/.claude is a regular folder or a link to a dotfiles folder inside or outside HOME
(the regular and in-HOME rows are the v1.0.0 parity controls), the package's
agent, command, skill, hook script and JS hook module type change upstream, and the next ``install -g`` rewrites
each in place through the one collision owner (``BaseIntegrator.collision_verdict``,
reached by the agent/command writer, the skill preflight and writer and the hook
bundle copier): never
cleaned as stale, never skipped as the user's, every lock row kept, the user's own
file untouched; ``--frozen`` and ``audit --ci`` then agree and a rerun changes no
bytes.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.services import ORG

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.home_harnesses,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I1", "P-INV-I2"),
]

_SLUG = f"{ORG}/p-linked-update"
_FILES = {
    "agent": (".apm/agents/helper.agent.md", "---\nname: helper\ndescription: A helper.\n---\n\n"),
    "command": (".apm/prompts/do-it.prompt.md", "---\ndescription: Do it.\n---\n\n"),
    "skill": (
        ".apm/skills/linked-skill/SKILL.md",
        "---\nname: linked-skill\ndescription: S.\n---\n\n",
    ),
}
_HOOK = '{"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "sh ./portable/run.sh"}]}]}}\n'
_JS_HOOK = '{"hooks": {"PostToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "node ./js/run.js"}]}]}}\n'
_ROWS = {
    "hook script": ".claude/hooks/p-linked-update/portable/run.sh",
    "agent": ".claude/agents/helper.md",
    "command": ".claude/commands/do-it.md",
    "skill": ".claude/skills/linked-skill/SKILL.md",
}


def _said(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _bodies(version: str) -> dict[str, str]:
    bodies = {rel: f"{front}Body {version}.\n" for rel, front in _FILES.values()}
    bodies[".apm/hooks/portable.json"] = _HOOK
    bodies[".apm/hooks/portable/run.sh"] = f"#!/bin/sh\necho Body {version}.\n"
    # A JS hook: its bundle root gets a package.json naming the Node module type, and
    # the update turns that type to "module", so the copier rewrites it (#7597).
    bodies[".apm/hooks/js.json"] = _JS_HOOK
    bodies[".apm/hooks/js/run.js"] = f"console.log('Body {version}.');\n"
    if version == "two":
        bodies["package.json"] = '{"type": "module"}\n'
    return bodies


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


# What the converged install deploys at #7449 0c4bf80b and at the #7597 head alike, for
# every leg: the package's "two" sources verbatim, and the JS hooks' Node module type.
_DEPLOYED = {
    ".claude/agents/helper.md": f"{_FILES['agent'][1]}Body two.\n",
    # The command writer drops the body's final newline.
    ".claude/commands/do-it.md": f"{_FILES['command'][1]}Body two.",
    ".claude/hooks/p-linked-update/js/run.js": "console.log('Body two.');\n",
    ".claude/hooks/p-linked-update/package.json": '{\n  "type": "module"\n}\n',
    ".claude/hooks/p-linked-update/portable/run.sh": "#!/bin/sh\necho Body two.\n",
    ".claude/skills/linked-skill/SKILL.md": f"{_FILES['skill'][1]}Body two.\n",
}
_SKILL_DIR = ".claude/skills/linked-skill"
# The package's content hash at its "two" revision (sources only, never the commit).
_CONTENT_HASH = "sha256:e14ff6f6e5bddef756bf95f34c34e295595c912e6552bbb17f499e77f948a89f"


def _expected_lock(apm_version: str, resolved_commit: str) -> dict:
    """The lock the converged install writes, field for field. Only ``resolved_commit``
    is taken from the run: the world's revision commits are not date-pinned."""
    hashes = {rel: _sha(text.encode("ascii")) for rel, text in _DEPLOYED.items()}
    files = sorted([*_DEPLOYED, _SKILL_DIR])
    return {
        "lockfile_version": "4",
        "apm_version": apm_version,
        "manifest_targets": ["claude"],
        "dependencies": [
            {
                "repo_url": _SLUG,
                "name": "p-linked-update",
                "host": "github.com",
                "resolved_commit": resolved_commit,
                "resolved_ref": "main",
                "version": "1.0.0",
                "package_type": "apm_package",
                "deployed_files": files,
                "deployed_file_hashes": hashes,
                "content_hash": _CONTENT_HASH,
            }
        ],
        "deployments": [
            {
                "kind": "project-relative",
                "target": "claude",
                "value": rel,
                "runtime": None,
                "scope": "user",
                "owners": [_SLUG],
                "active_owner": _SLUG,
                "content_hash": hashes.get(rel),
            }
            for rel in files
        ],
    }


@pytest.mark.parametrize("dotfiles", ("regular", "in-home", "outside-home"))
def test_an_upstream_update_under_a_linked_claude_rewrites_every_primitive_in_place(
    lifecycle_world, monkeypatch, dotfiles
) -> None:
    world = lifecycle_world
    # The user's own setup: ~/.claude is found by name, not named in CLAUDE_CONFIG_DIR.
    monkeypatch.delitem(world.env, "CLAUDE_CONFIG_DIR", raising=False)
    use_policy(world, "allow")
    source = world.root / "p-linked-update"
    for rel, body in {
        **_bodies("one"),
        "apm.yml": "name: p-linked-update\nversion: 1.0.0\n",
    }.items():
        (source / rel).parent.mkdir(parents=True, exist_ok=True)
        (source / rel).write_text(body, encoding="ascii")
    world.services.publish(_SLUG, source, tag=None)
    (world.apm_home / "apm.yml").write_text(
        "name: user\nversion: 1.0.0\ntargets: [claude]\n", encoding="ascii"
    )
    driver.seed_world_homes(world)
    claude = world.home / ".claude"
    dots = (world.home / "dots" if dotfiles == "in-home" else world.root / "dotfiles") / "claude"
    if dotfiles == "regular":
        dots = claude
        dots.mkdir(exist_ok=True)
    else:
        dots.parent.mkdir(exist_ok=True)
        if claude.exists():
            shutil.move(str(claude), dots)
        else:
            dots.mkdir()
        claude.symlink_to(dots, target_is_directory=True)

    first = driver.run(world, ("install", f"{_SLUG}#main"), scope="user")
    assert first.returncode == 0, _said(first)
    for kind, rel in _ROWS.items():
        assert "Body one." in (world.home / rel).read_text(encoding="ascii"), kind
    mine = claude / "agents" / "mine.md"
    mine.write_bytes(b"# mine\n")

    world.services.publish_revision(_SLUG, _bodies("two"))
    updated = driver.run(world, ("install", "--update"), scope="user")
    said = _said(updated)
    assert updated.returncode == 0, said
    assert "Cleaned" not in said and "not managed by APM" not in said, said
    assert "skipped" not in said.lower(), said
    lock = (world.apm_home / "apm.lock.yaml").read_text(encoding="utf-8")
    for kind, rel in _ROWS.items():
        assert "Body two." in (world.home / rel).read_text(encoding="ascii"), kind
        assert (dots / Path(rel).relative_to(".claude")).is_file(), kind
        assert f"{rel}: sha256:" in lock, f"{kind} lost its lock row:\n{lock}"
    assert mine.read_bytes() == b"# mine\n"
    (metadata,) = re.findall(r"(\.claude/hooks/\S*package\.json): sha256:", lock)
    assert json.loads((world.home / metadata).read_text(encoding="ascii")) == {"type": "module"}

    frozen = driver.run(world, ("install", "--frozen"), scope="user")
    audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert frozen.returncode == 0, _said(frozen)
    assert audited.returncode == 0, _said(audited)
    before = [(world.home / rel).read_bytes() for rel in (*_ROWS.values(), metadata)]
    before.append((world.apm_home / "apm.lock.yaml").read_bytes())
    rerun = driver.run(world, ("install",), scope="user")
    assert rerun.returncode == 0, _said(rerun)
    after = [(world.home / rel).read_bytes() for rel in (*_ROWS.values(), metadata)]
    after.append((world.apm_home / "apm.lock.yaml").read_bytes())
    assert after == before

    # The control oracle (QL 13:59): every leg, linked or not, converges on exactly the
    # bytes and the lock #7449 0c4bf80b writes for the regular and in-HOME layouts.
    for rel, text in _DEPLOYED.items():
        assert (world.home / rel).read_bytes() == text.encode("ascii"), rel
    version = driver.run(world, ("--version",), scope="apm-home")
    assert version.returncode == 0, _said(version)
    reported = re.search(r"CLI version (\S+)", _said(version))
    assert reported, _said(version)
    apm_version = reported.group(1)
    written = yaml.safe_load((world.apm_home / "apm.lock.yaml").read_text(encoding="utf-8"))
    resolved_commit = written["dependencies"][0]["resolved_commit"]
    assert re.fullmatch(r"[0-9a-f]{40}", resolved_commit), resolved_commit
    assert written == _expected_lock(apm_version, resolved_commit)
