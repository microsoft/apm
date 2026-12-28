"""APMLifecycle: install --frozen after a deny agrees with audit --ci for a local bundle (#7605).

PROMISE: P-INV-I3 -- ``apm install --frozen`` and ``apm audit --ci`` agree.
After a local bundle installed by path is denied by its content key,
``apm install --frozen`` run before any plain install refuses with the reason
audit reports and writes nothing; the plain ``apm install`` it names
converges, after which ``--frozen`` and ``audit --ci`` both pass and a repeat
install writes nothing.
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

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.lifecycle.world.builder import (
    keep_home_bare,
    seed_home_harnesses,
    unseed_home_harnesses,
)
from tests.lifecycle.world.clone import clone
from tests.lifecycle.world.fixtures import (  # noqa: F401
    _world_dir,
    lifecycle_template,
    lifecycle_world,
)
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I3"),
    pytest.mark.promise("P-INV-I7"),
]

_BUNDLE = "p-exec:bundle"
_HOOK_MANIFEST = {
    "name": "p-hook",
    "version": "1.0.0",
    "license": "MIT",
    "dependencies": {"apm": []},
}
_SESSION_HOOK = {
    "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo p-hook"}]}]}
}


# A skill whose frontmatter declares the same hook (#7761).
_HOOKED_SKILL = (
    "---\nname: hs\ndescription: Skill hs\nhooks:\n  SessionStart:\n    - hooks:\n"
    "        - type: command\n          command: echo p-hook\n---\n# hs\n"
)


def _hook_only_bundle(
    world: World,
    rel: str = "hooks/session.json",
    text: str = json.dumps(_SESSION_HOOK, indent=2) + "\n",
) -> str:
    """Pack a local package whose only executable is one hook; return the archive."""
    root = world.root / "authored" / "p-hook"
    (root / ".apm" / rel).parent.mkdir(parents=True)
    (root / "apm.yml").write_text(yaml.safe_dump(_HOOK_MANIFEST), encoding="utf-8")
    (root / ".apm" / rel).write_text(text, encoding="ascii")
    out = world.root / "dist-p-hook"
    packed = subprocess.run(
        [*driver.driver_command("binary"), "pack", "--archive", "-o", str(out)],
        cwd=root,
        env=world.env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert packed.returncode == 0, packed.stdout + packed.stderr
    (bundle,) = sorted(out.iterdir())
    return str(bundle)


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _apm(world: World, *args: str, scope: str = "project") -> CommandResult:
    return driver.run(world, list(args), scope=scope, entry_point=driver.driver_command("binary"))


def _audit_scope(scope: str) -> str:
    """``apm audit`` has no -g: at user scope it runs from APM_HOME."""
    return "apm-home" if scope == "user" else scope


def _ok(world: World, *args: str, scope: str = "project") -> CommandResult:
    result = _apm(world, *args, scope=scope)
    assert result.returncode == 0, _evidence(result)
    return result


def _state(*roots: Path) -> dict[str, tuple[bytes, int]]:
    """Bytes and modification time of every file under *roots*."""
    return {
        path.as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for root in roots
        for path in sorted(root.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(root).parts
    }


def _roots(world: World, scope: str) -> tuple[Path, ...]:
    if scope == "project":
        return (world.project,)
    return (world.apm_home, world.home / ".copilot")


def _audit_check(result: CommandResult, name: str) -> dict:
    checks = json.loads(result.stdout)["checks"]
    (check,) = [check for check in checks if check["name"] == name]
    return check


def _text(result: CommandResult) -> str:
    return " ".join(f"{result.stdout} {result.stderr}".split())


def _manifest(world: World, scope: str) -> Path:
    return world.project / "apm.yml" if scope == "project" else world.apm_home / "apm.yml"


def _allow_then_deny(world: World, scope: str, *where: str) -> None:
    """Install the hook-only bundle by path, allow its key, reinstall, then deny it.

    *where* is the installs' deploy option (``--root DIR``), if any.
    """
    spec = _hook_only_bundle(world)
    first = _apm(world, "install", *where, spec, scope=scope)
    key = re.search(r'"(p-hook#[^"]+@sha256:[0-9a-f]+)"', first.stdout)
    assert key, _evidence(first)
    manifest = _manifest(world, scope)
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data.setdefault("executables", {}).setdefault("allow", {})[key.group(1)] = {
        "hooks": True,
    }
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    _ok(world, "install", *where, spec, scope=scope)
    _ok(world, "deny", key.group(1), scope=scope)


@pytest.mark.parametrize("scope", ["project", "user"])
def test_frozen_after_a_bundle_deny_agrees_with_audit(
    lifecycle_world: World,  # noqa: F811
    scope: str,
) -> None:
    world = lifecycle_world
    _allow_then_deny(world, scope)

    roots = _roots(world, scope)
    before = _state(*roots)
    audit = _apm(world, "audit", "--ci", "-f", "json", scope=_audit_scope(scope))
    frozen = _apm(world, "install", "--frozen", scope=scope)
    assert audit.returncode == 1, _evidence(audit)
    assert frozen.returncode == 1, "I3: --frozen passed a denied bundle\n" + _evidence(frozen)
    assert _state(*roots) == before, "I7: refused --frozen changed durable state"

    # One verdict and one remedy: frozen prints audit's, word for word.
    check = _audit_check(audit, "local-bundle-hooks")
    text = _text(frozen)
    assert f"[x] --frozen: {check['message']}." in text, _evidence(frozen)
    for detail in check["details"]:
        assert f"- {detail}" in text, _evidence(frozen)
    assert "--no-frozen" not in text, _evidence(frozen)
    remedy = re.search(r"run '(apm install[^'<]*)' to retire", _text(frozen))
    assert remedy, _evidence(frozen)

    printed = shlex.split(remedy.group(1))
    # The driver adds --global at user scope; the printed remedy must carry it itself.
    assert ("-g" in printed or "--global" in printed) == (scope == "user"), _evidence(frozen)
    # Refusing leaves the denied hooks live; the refusal says so and points at that remedy.
    assert "hooks stay deployed and active until the install named above" in text, _evidence(frozen)

    # The printed remedy, run exactly as printed, converges.
    _ok(world, *printed[1:], scope=scope)
    _ok(world, "install", "--frozen", scope=scope)
    _ok(world, "audit", "--ci", scope=_audit_scope(scope))
    settled = _state(*roots)
    _ok(world, "install", scope=scope)
    assert _state(*roots) == settled, "a converged repeat install wrote bytes"


# Where the printed remedy must act: each row's install option and the hook config root.
_REMEDY_ROWS = {
    "project": ((), "project"),
    "user": ((), "user"),
    "root": (("--root",), "project"),
}


def _hook_config_root(world: World, row: str, deploy: Path) -> Path:
    return {"project": world.project, "user": world.home, "root": deploy}[row] / (
        ".copilot" if row == "user" else ".github"
    )


def _hook_live(config_root: Path) -> bool:
    return any(
        b"echo p-hook" in path.read_bytes() for path in config_root.rglob("*") if path.is_file()
    )


@pytest.mark.parametrize(
    "row",
    [
        "project",
        "user",
        pytest.param(
            "root",
            marks=pytest.mark.skipif(
                os.name == "nt", reason="parses the printed --root word as POSIX shell words"
            ),
        ),
    ],
)
def test_the_frozen_refusal_remedy_runs_as_printed_in_the_invocation_scope(
    lifecycle_world: World,  # noqa: F811
    row: str,
) -> None:
    """The remedy the refusal prints carries this install's scope (#7721).

    Run exactly as printed from the cwd, it retires the denied hooks where this
    install deploys: the project, the user installation (-g) or ``--root DIR``,
    and leaves the cwd project byte-same under ``--root``. DIR carries its own
    apm.yml, which is where a ``--root`` install reads the hooks' trust.
    """
    world = lifecycle_world
    options, scope = _REMEDY_ROWS[row]
    deploy = world.root / "deploy dir"
    where = (*options, str(deploy)) if options else ()
    _allow_then_deny(world, scope, *where)
    if row == "root":
        shutil.copyfile(world.project / "apm.yml", deploy / "apm.yml")
    config_root = _hook_config_root(world, row, deploy)
    assert _hook_live(config_root), "the denied hook was never deployed"

    roots = (*_roots(world, scope), deploy) if row == "root" else _roots(world, scope)
    before = _state(*roots)
    frozen = _apm(world, "install", *where, "--frozen", scope=scope)
    assert frozen.returncode == 1, "I3: --frozen passed a denied bundle\n" + _evidence(frozen)
    assert _state(*roots) == before, "I7: refused --frozen changed durable state"
    # Delimited in single quotes, or double quotes around a quoted path word.
    remedy = re.search(r"run (['\"])(apm install.*?)\1 to retire", _text(frozen))
    assert remedy, _evidence(frozen)
    printed = shlex.split(remedy.group(2))

    # Run exactly as printed, from the cwd this install ran in.
    cwd_before = _state(world.project)
    _ok(world, *printed[1:], scope=scope)
    assert not _hook_live(config_root), (
        f"the printed {remedy.group(2)!r} left the denied hooks live in {config_root}"
    )
    if row == "root":
        assert _state(world.project) == cwd_before, "the printed remedy changed the cwd project"
    assert ("-g" in printed or "--global" in printed) == (row == "user"), printed
    assert ("--root" in printed) == (row == "root"), printed
    if row == "root":
        assert printed[printed.index("--root") + 1] == str(deploy.resolve()), printed
    _ok(world, "install", *where, "--frozen", scope=scope)


@pytest.fixture
def accented_world(lifecycle_template: World, tmp_path: Path) -> World:  # noqa: F811
    """A world whose root, so its project and HOME, sits under a non-ASCII folder."""
    world = clone(lifecycle_template, tmp_path / "caf\u00e9" / "world")
    world.services.reset()
    keep_home_bare(world.home, False)
    return world


# Each row's install options, the scope and the deploy root, under an accented world.
_ACCENTED_ROWS = {
    "accented-parent": ("--root", "project", ("deploy dir",)),
    "accented-root": ("--root", "project", ("..", "..", "na\u00efve deploy")),
    "accented-home": (None, "user", ()),
}


@pytest.mark.skipif(os.name == "nt", reason="parses the printed remedy as POSIX shell words")
@pytest.mark.parametrize("row", sorted(_ACCENTED_ROWS))
def test_the_frozen_refusal_remedy_never_prints_a_lossy_root(
    accented_world: World,
    row: str,
) -> None:
    """Output is printable ASCII, so a lossy path never sits in a printed command (#7721).

    A --root under a non-ASCII parent prints the root relative to the cwd: run as
    printed there, it retires DIR's hooks and leaves the cwd project byte-same. A root
    whose own name is not ASCII prints a <deploy-root> placeholder, and the step before
    it names the root; filled in as that step says, it converges. -g names no path.
    """
    world = accented_world
    option, scope, parts = _ACCENTED_ROWS[row]
    # As lifecycle_world: a user-scope cell starts with the home harnesses.
    (seed_home_harnesses if scope == "user" else unseed_home_harnesses)(world.home)
    deploy = world.root.joinpath(*parts).resolve() if option else world.home
    where = (option, str(deploy)) if option else ()
    _allow_then_deny(world, scope, *where)
    if option:
        shutil.copyfile(world.project / "apm.yml", deploy / "apm.yml")
    config_root = deploy / (".github" if option else ".copilot")
    assert _hook_live(config_root), "the denied hook was never deployed"
    roots = (world.project, deploy) if option else _roots(world, scope)
    before = _state(*roots)
    frozen = _apm(world, "install", *where, "--frozen", scope=scope)
    assert frozen.returncode == 1, _evidence(frozen)
    assert _state(*roots) == before, "I7: refused --frozen changed durable state"
    text = _text(frozen)
    assert text.isascii(), text
    remedy = re.search(r"run (['\"])(apm install.*?)\1 to retire", text)
    assert remedy, _evidence(frozen)
    printed = shlex.split(remedy.group(2))
    assert "?" not in remedy.group(2), f"a lossy path in the printed {remedy.group(2)!r}"
    if row == "accented-root":
        shown = re.escape("replace <deploy-root> with the path of ")
        assert re.search(shown + r"\S*na\?ve deploy", text), text
        printed = [str(deploy) if word == "<deploy-root>" else word for word in printed]
    cwd_before = _state(world.project)
    _ok(world, *printed[1:], scope=scope)
    assert not _hook_live(config_root), f"{remedy.group(2)!r} left the denied hooks live"
    if option:
        assert _state(world.project) == cwd_before, "the printed remedy changed the cwd"
    _ok(world, "install", *where, "--frozen", scope=scope)


def test_control_an_allowed_bundle_passes_frozen_and_audit(
    lifecycle_world: World,  # noqa: F811
) -> None:
    world = lifecycle_world
    spec = world.packages[_BUNDLE].spec
    _ok(world, "install", spec)
    before = _state(world.project)
    frozen = _apm(world, "install", "--frozen")
    audit = _apm(world, "audit", "--ci")
    assert frozen.returncode == 0, _evidence(frozen)
    assert audit.returncode == 0, _evidence(audit)
    assert _state(world.project) == before, "an allowed --frozen install wrote bytes"


@pytest.mark.parametrize("scope", ["project", "user"])
def test_frozen_refuses_a_denied_bundle_that_claims_no_file(
    lifecycle_world: World,  # noqa: F811
    scope: str,
) -> None:
    """A Claude bundle's hooks live only in merged settings and its sidecar.

    It claims no file in a lock an earlier install wrote, so only the sidecar
    names it; --frozen must still ask audit's question and keep the hooks.
    """
    world = lifecycle_world
    plain = world.root / "authored" / "p-plain"
    (plain / ".apm" / "skills" / "plain").mkdir(parents=True)
    (plain / "apm.yml").write_text(
        yaml.safe_dump({**_HOOK_MANIFEST, "name": "p-plain"}), encoding="utf-8"
    )
    (plain / ".apm" / "skills" / "plain" / "SKILL.md").write_text(
        "---\nname: plain\ndescription: plain\n---\nPlain.\n", encoding="ascii"
    )
    manifest = _manifest(world, scope)
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data["targets"] = ["claude"]
    data.setdefault("dependencies", {})["apm"] = [str(plain)]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    _ok(world, "install", scope=scope)
    _allow_then_deny(world, scope)

    home = world.project if scope == "project" else world.home
    settings = home / ".claude" / "settings.json"
    lock = yaml.safe_load((manifest.parent / "apm.lock.yaml").read_text(encoding="utf-8"))
    assert not lock.get("local_deployed_files"), lock
    assert "echo p-hook" in settings.read_text(encoding="utf-8")
    roots = (manifest.parent, home / ".claude")
    before = _state(*roots)
    audit = _apm(world, "audit", "--ci", scope=_audit_scope(scope))
    frozen = _apm(world, "install", "--frozen", scope=scope)
    assert audit.returncode == 1, _evidence(audit)
    assert frozen.returncode == 1, "I3: --frozen passed a denied bundle\n" + _evidence(frozen)
    assert _state(*roots) == before, "I7: refused --frozen changed durable state"
    text = _text(frozen)
    assert "approval no longer granted" in text, _evidence(frozen)
    assert "hooks stay deployed and active until the install named above" in text, _evidence(frozen)
    assert "echo p-hook" in settings.read_text(encoding="utf-8")


# How a bundle carries its hook: the target it installs for, the packed file that
# declares it (the hook config unless named), what the shared verdict calls it and how
# the verdict names the bundle.
_CARRIERS = {
    # Claude merges the hook into settings.json; the bundle claims no file in the lock.
    "merged-settings": ("claude", (), "hooks", "p-hook: "),
    # Copilot keeps one hook file per bundle, admitted by its apm-hooks.json sidecar.
    "sidecar": ("copilot", (), "hooks", "p-hook: "),
    "markdown-frontmatter": (
        "claude",
        ("skills/hs/SKILL.md", _HOOKED_SKILL),
        "Markdown files with frontmatter hooks",
        "p-hook: .claude/skills/hs/SKILL.md: ",
    ),
}
_COMMANDS = {"frozen": ("install", "--frozen"), "audit": ("audit", "--ci")}


def _cell(world: World, scope: str, args: tuple[str, ...]) -> CommandResult:
    return _apm(world, *args, scope=_audit_scope(scope) if args[0] == "audit" else scope)


def _install_approved(world: World, scope: str, carrier: str) -> str:
    """Install *carrier*'s bundle for its target with its hook approved; return its key.

    A plain local package is locked first, so every carrier has a lockfile.
    """
    target, packed, _kind, _named = _CARRIERS[carrier]
    plain = world.root / "authored" / "p-plain"
    (plain / ".apm" / "skills" / "plain").mkdir(parents=True)
    (plain / "apm.yml").write_text(
        yaml.safe_dump({**_HOOK_MANIFEST, "name": "p-plain"}), encoding="utf-8"
    )
    (plain / ".apm" / "skills" / "plain" / "SKILL.md").write_text(
        "---\nname: plain\ndescription: plain\n---\nPlain.\n", encoding="ascii"
    )
    manifest = _manifest(world, scope)
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data["targets"] = [target]
    data.setdefault("dependencies", {})["apm"] = [str(plain)]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    _ok(world, "install", scope=scope)
    spec = _hook_only_bundle(world, *packed)
    _ok(world, "install", spec, scope=scope)
    pending = _ok(world, "approve", "--pending", scope=scope)
    key = re.search(r"apm approve (?:-g )?'(p-hook#[^']+)'", pending.stdout)
    assert key, _evidence(pending)
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data.setdefault("executables", {}).setdefault("allow", {})[key.group(1)] = {"hooks": True}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    _ok(world, "install", spec, scope=scope)
    return key.group(1)


@pytest.mark.parametrize("command", sorted(_COMMANDS))
@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("carrier", sorted(_CARRIERS))
def test_frozen_and_audit_refuse_a_denied_bundle_whatever_carries_its_hooks(
    lifecycle_world: World,  # noqa: F811
    carrier: str,
    scope: str,
    command: str,
) -> None:
    """One admission verdict for every hook carrier, scope and command (#7761).

    While the bundle is approved the command passes and writes nothing. Once it
    is denied the command fails with the shared verdict and every file, the
    lockfile included, keeps its bytes; the plain install the verdict names
    retires the hook, after which the command passes.
    """
    world = lifecycle_world
    target, _packed, kind, named = _CARRIERS[carrier]
    key = _install_approved(world, scope, carrier)
    args = _COMMANDS[command]
    ran = "apm " + " ".join(args)
    home, copilot = (world.project, ".github") if scope == "project" else (world.home, ".copilot")
    harness = home / (".claude" if target == "claude" else copilot)
    # The manifest's folder holds apm.lock.yaml; the harness root holds the deployed hook.
    roots = (_manifest(world, scope).parent, harness)
    assert (roots[0] / "apm.lock.yaml").is_file(), "the install wrote no lockfile"
    assert _hook_live(harness), "the approved hook was never deployed"

    admitted = _state(*roots)
    allowed = _cell(world, scope, args)
    assert allowed.returncode == 0, "an approved bundle was refused\n" + _evidence(allowed)
    assert _state(*roots) == admitted, f"{ran} wrote bytes for an approved bundle"

    _ok(world, "deny", key, scope=scope)
    before = _state(*roots)
    refused = _cell(world, scope, args)
    assert refused.returncode == 1, f"I3: {ran} passed a denied bundle\n" + _evidence(refused)
    assert _state(*roots) == before, f"I7: a refused {ran} changed durable state"
    text = _text(refused)
    assert text.isascii(), text
    verdict = f"1 local bundle(s) have {kind} the current executables trust does not admit"
    assert verdict in text, _evidence(refused)
    assert f"- {named}approval no longer granted" in text, _evidence(refused)
    remedy = re.search(r"run '(apm install[^'<]*)' to retire", text)
    assert remedy, _evidence(refused)

    # The printed remedy, run exactly as printed, converges.
    _ok(world, *shlex.split(remedy.group(1))[1:], scope=scope)
    assert not _hook_live(harness), f"{remedy.group(1)!r} left the denied hook live"
    settled = _cell(world, scope, args)
    assert settled.returncode == 0, _evidence(settled)
