"""A parked hooked skill waits as a whole folder on the local bundle route (#7197).

With the executables gate on, a packed skill whose ``SKILL.md`` frontmatter declares
``hooks`` waits for the bundle's approval like a bundle hook file: nothing from its
folder deploys (its scripts included) until the exact-content key is approved, at
project scope and with ``-g``. Approval deploys the whole folder; a later change to
any of its bytes parks it again and keeps the approved bytes. A skill without hooks
deploys as usual. With a Claude target the packed plugin loads natively (#7186): the
whole plugin waits, approval registers it with the hooked skill's folder in its root,
and a changed byte retires it, as a native plugin with hook files is retired.
"""

from __future__ import annotations

import hashlib
import json
import re
import stat
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._marketplace_pack_kit import MarketplacePackWorld, output, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-OWN-local-bundle-hook-trust"),
]

_HOOKS = (
    "hooks:\n  PreToolUse:\n    - matcher: Bash\n      hooks:\n"
    "        - type: command\n          command: sh run.sh\n"
)
_SCRIPT = b"#!/bin/sh\necho hi\n"
_HOOKED = ("SKILL.md", "run.sh", "ref/notes.md")
_PLAIN = ("SKILL.md", "helper.sh")
_TARGETS = {"copilot": ("copilot",), "claude-copilot": ("claude", "copilot")}


def _bundle(world: MarketplacePackWorld, tmp_path: Path) -> Path:
    """Pack a hooked skill ``hs`` (a script and a nested file) and a plain skill ``ps``."""
    producer = world.isolated.work_root / "producer"
    write(
        producer / "apm.yml",
        "name: fmpkg\nversion: 1.0.0\ndescription: f\nlicense: MIT\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    skills = producer / ".apm" / "skills"
    write(skills / "hs" / "SKILL.md", f"---\nname: hs\ndescription: Skill hs\n{_HOOKS}---\n# hs\n")
    write(skills / "hs" / "run.sh", _SCRIPT.decode()).chmod(0o755)
    write(skills / "hs" / "ref" / "notes.md", "notes\n")
    write(skills / "ps" / "SKILL.md", "---\nname: ps\ndescription: Skill ps\n---\n# ps\n")
    write(skills / "ps" / "helper.sh", "#!/bin/sh\necho ps\n").chmod(0o755)
    world.apm(producer, "install", "--no-policy")
    world.apm(producer, "pack", "-o", str(tmp_path / "out"))
    bundle = tmp_path / "out" / "fmpkg-1.0.0"
    assert "hooks:" in (bundle / "skills" / "hs" / "SKILL.md").read_text(encoding="utf-8")
    return bundle


def _reseal(bundle: Path, rel: str, data: bytes) -> None:
    """Change one packed file and re-seal it (a republished bundle)."""
    (bundle / rel).write_bytes(data)
    lock = load_yaml(bundle / "apm.lock.yaml")
    lock["pack"]["bundle_files"][rel] = hashlib.sha256(data).hexdigest()
    dump_yaml(lock, bundle / "apm.lock.yaml")


class _Scope:
    """Project scope (a consumer) or user scope (``-g``) with the gate on."""

    def __init__(
        self,
        world: MarketplacePackWorld,
        scope: str,
        targets: tuple[str, ...],
        *,
        gated: bool = True,
    ):
        self.world = world
        self.user = scope == "user"
        self.flags = ("-g",) if self.user else ()
        if self.user:
            self.root = world.isolated.home
            self.cwd = world.isolated.work_root
            manifest = {"name": "user", "version": "0.1.0", "targets": list(targets)}
            self.manifest = self.root / ".apm" / "apm.yml"
            self.manifest.parent.mkdir(parents=True, exist_ok=True)
            dump_yaml(manifest, self.manifest)
            for marker in (".claude", ".copilot"):
                (self.root / marker).mkdir(exist_ok=True)
        else:
            self.root = self.cwd = world.consumer("consumer", targets=targets)
            self.manifest = self.root / "apm.yml"
        if gated:
            manifest = load_yaml(self.manifest)
            manifest["executables"] = {}
            dump_yaml(manifest, self.manifest)

    def apm(self, *args: str):
        return self.world.apm(self.cwd, *args, expect=None)

    def install(self, bundle: Path):
        return self.apm("install", *self.flags, str(bundle), "--no-policy")


def _deployed(scope: _Scope, skill: str) -> dict[str, list[Path]]:
    """Each file of *skill*'s folder deployed under the scope root, outside APM's stores."""
    found: dict[str, list[Path]] = {}
    for path in sorted(scope.root.rglob("*")):
        rel = path.relative_to(scope.root)
        if not path.is_file() or {"apm_modules", ".apm-local", ".git"} & set(rel.parts):
            continue
        posix = rel.as_posix()
        marker = f"skills/{skill}/"
        if marker in posix:
            found.setdefault(posix.split(marker, 1)[1], []).append(path)
    return found


def _native(targets: str) -> bool:
    """Whether a Claude target loads the packed plugin natively (#7186)."""
    return "claude" in _TARGETS[targets]


def _claude_enabled(scope: _Scope) -> list[str]:
    settings = scope.root / ".claude" / "settings.json"
    if not settings.is_file():
        return []
    enabled = json.loads(settings.read_text(encoding="utf-8")).get("enabledPlugins") or {}
    return [key for key, on in enabled.items() if key.startswith("fmpkg@") and on]


def _approve(scope: _Scope, bundle: Path, native: bool) -> None:
    """Approve the bundle as the CLI says: by path for a native plugin, else by key."""
    if native:
        approved = scope.apm("approve", *scope.flags, str(bundle))
    else:
        pending = scope.apm("approve", *scope.flags, "--pending")
        (key,) = re.findall(r"apm approve (?:-g )?'([^']+)'", pending.stdout)
        approved = scope.apm("approve", *scope.flags, key)
    assert approved.returncode == 0, output(approved)


_CELLS = pytest.mark.parametrize(
    ("scope_name", "targets"),
    [(s, t) for s in ("project", "user") for t in sorted(_TARGETS)],
)


@_CELLS
def test_a_parked_hooked_skill_deploys_nothing_from_its_folder(
    tmp_path: Path, apm_binary_path: Path, scope_name: str, targets: str
) -> None:
    """(a) Parked: no file of the hooked skill's folder lands anywhere outside APM's
    stores, its script included. On the loose route each withheld file is named once
    and the skill without hooks deploys whole, byte for byte; a native plugin waits
    whole, named once and registered nowhere."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle = _bundle(world, tmp_path)
    scope = _Scope(world, scope_name, _TARGETS[targets])

    result = scope.install(bundle)

    text = output(result)
    assert result.returncode == 0, text
    assert _deployed(scope, "hs") == {}, text
    if _native(targets):
        assert text.count("Parked native plugin") == 1, text
        assert "Skipped packed bundle" not in text, text
        assert _claude_enabled(scope) == [], text
        assert not (scope.root / ".agents" / "plugins" / "fmpkg").exists(), text
        # Copilot may still load the plain skill loose (with -g); never the hooked one.
        for member, copies in _deployed(scope, "ps").items():
            for copy in copies:
                assert copy.read_bytes() == (bundle / "skills" / "ps" / member).read_bytes()
        return
    assert text.count("Skipped packed bundle hooks file 'skills/hs/SKILL.md'") == 1, text
    for member in ("run.sh", "ref/notes.md"):
        assert text.count(f"'skills/hs/{member}'") == 1, text
    plain = _deployed(scope, "ps")
    assert sorted(plain) == sorted(_PLAIN), plain
    for member, copies in plain.items():
        for copy in copies:
            assert copy.read_bytes() == (bundle / "skills" / "ps" / member).read_bytes()


@_CELLS
def test_an_approved_hooked_skill_deploys_its_whole_folder(
    tmp_path: Path, apm_binary_path: Path, scope_name: str, targets: str
) -> None:
    """(b) After `apm approve`, the next install deploys every file of the hooked
    skill's folder with the approved bytes, the script still executable; a native
    plugin is registered with that folder in its root."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle = _bundle(world, tmp_path)
    scope = _Scope(world, scope_name, _TARGETS[targets])
    scope.install(bundle)
    _approve(scope, bundle, _native(targets))

    result = scope.install(bundle)

    text = output(result)
    assert result.returncode == 0, text
    assert "Skipped packed bundle" not in text, text
    assert len(_claude_enabled(scope)) == (1 if _native(targets) else 0), text
    deployed = _deployed(scope, "hs")
    assert sorted(deployed) == sorted(_HOOKED), deployed
    for member, copies in deployed.items():
        for copy in copies:
            assert copy.read_bytes() == (bundle / "skills" / "hs" / member).read_bytes()
    for copy in deployed["run.sh"]:
        assert copy.stat().st_mode & stat.S_IXUSR, copy


@_CELLS
def test_a_hooked_skill_script_changed_after_approval_is_parked_again(
    tmp_path: Path, apm_binary_path: Path, scope_name: str, targets: str
) -> None:
    """(c) A republished bundle whose hooked skill script changed is a new exact
    content: it parks again and the changed bytes land nowhere. On the loose route the
    approved copy already deployed keeps its bytes; a native plugin is retired whole and
    unregistered, as one with hook files is."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle = _bundle(world, tmp_path)
    scope = _Scope(world, scope_name, _TARGETS[targets])
    scope.install(bundle)
    _approve(scope, bundle, _native(targets))
    scope.install(bundle)
    approved = {m: (bundle / "skills" / "hs" / m).read_bytes() for m in _HOOKED}
    _reseal(bundle, "skills/hs/run.sh", b"#!/bin/sh\necho changed\n")

    result = scope.install(bundle)

    text = output(result)
    assert result.returncode == 0, text
    pending = output(scope.apm("approve", *scope.flags, "--pending"))
    assert "fmpkg" in pending, pending
    deployed = _deployed(scope, "hs")
    if _native(targets):
        assert deployed == {}, text
        assert _claude_enabled(scope) == [], text
        return
    assert sorted(deployed) == sorted(_HOOKED), deployed
    for member, copies in deployed.items():
        for copy in copies:
            assert b"changed" not in copy.read_bytes(), copy
            assert copy.read_bytes() == approved[member], copy


@_CELLS
def test_with_the_gate_off_a_hooked_skill_deploys_its_whole_folder(
    tmp_path: Path, apm_binary_path: Path, scope_name: str, targets: str
) -> None:
    """Gate off: nothing waits; every file of both skill folders deploys with its bytes."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle = _bundle(world, tmp_path)
    scope = _Scope(world, scope_name, _TARGETS[targets], gated=False)

    result = scope.install(bundle)

    text = output(result)
    assert result.returncode == 0, text
    assert "Skipped packed bundle" not in text, text
    for skill, members in (("hs", _HOOKED), ("ps", _PLAIN)):
        deployed = _deployed(scope, skill)
        assert sorted(deployed) == sorted(members), deployed
        for member, copies in deployed.items():
            for copy in copies:
                assert copy.read_bytes() == (bundle / "skills" / skill / member).read_bytes()


@pytest.mark.parametrize("scope_name", ["project", "user"])
def test_a_bundle_listing_a_second_spelling_of_a_file_is_refused(
    tmp_path: Path, apm_binary_path: Path, scope_name: str
) -> None:
    """A pack list naming one file two ways fails the integrity check: the install
    exits non-zero and deploys nothing from the bundle."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    bundle = _bundle(world, tmp_path)
    lock = load_yaml(bundle / "apm.lock.yaml")
    files = lock["pack"]["bundle_files"]
    files["skills//hs/run.sh"] = files["skills/hs/run.sh"]
    dump_yaml(lock, bundle / "apm.lock.yaml")
    scope = _Scope(world, scope_name, _TARGETS["claude-copilot"])

    result = scope.install(bundle)

    text = output(result)
    assert result.returncode != 0, text
    assert "Bundle integrity check failed" in text and "skills//hs/run.sh" in text, text
    assert _deployed(scope, "hs") == {} and _deployed(scope, "ps") == {}, text
