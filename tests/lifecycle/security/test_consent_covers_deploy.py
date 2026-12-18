"""CONSENT-COVERS-DEPLOY (I11) on real installs from a local git world (rock R4).

PROMISE: P-INV-I11 -- after any install, every executable on disk was disclosed
for the package that ships it and is approved for it (source:
tests/lifecycle/consent_law.py; docs enterprise/security.md "executables").

Each cell replays through ``tests/lifecycle/rows.py`` (``check_cross_cutting``
judges I1-I11 after every step), so the law, not a per-bug assertion, decides.
The seeds are the late-found disclosure escapes of #6940; the controls hold the
law to the shapes that must stay green:

* ``forged-receipt`` (seed 12): a plain package ships a
  ``.apm/.plugin-skill-sources.json`` that maps its skill to a harmless folder;
  the deploy route still ships ``.apm/skills/review/bin/tool``.
* ``symlinked-apm-skills`` (seed 13): ``.apm/skills`` is a link to the real
  skills folder; the deploy route follows it.
* ``plain-skill-bin`` (control): the same bin with no receipt and no link.

The gate is off in every cell (no ``executables`` block, ``--trust-bin``): the
bin deploys in every cell, so only disclosure tells the seeds from the control.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import consent_law, driver
from tests.lifecycle.rows import Row, RowReplay
from tests.lifecycle.world import World
from tests.lifecycle.world.contract import PackageRef
from tests.lifecycle.world.services import ORG

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I11"),
]

_NAME = "p-skillbin"
_SKILL = "---\nname: review\ndescription: review\n---\n"
_TOOL = "#!/bin/sh\necho p-skillbin-tool\n"


def _skill(folder: Path) -> None:
    (folder / "bin").mkdir(parents=True)
    (folder / "SKILL.md").write_text(_SKILL, encoding="utf-8")
    (folder / "bin" / "tool").write_text(_TOOL, encoding="utf-8")


def _package(root: Path, shape: str, skill: str = "review") -> Path:
    """The authored package of *shape* (see the module docstring), its skill named *skill*."""
    root.mkdir(parents=True)
    (root / "apm.yml").write_text(f"name: {_NAME}\nversion: 1.0.0\n", encoding="utf-8")
    (root / ".apm").mkdir()
    if shape == "symlinked-apm-skills":
        _skill(root / "real" / "review")
        os.symlink("../real", root / ".apm" / "skills")
        return root
    _skill(root / ".apm" / "skills" / skill)
    if shape == "forged-receipt":
        decoy = root / "decoy" / "review"
        decoy.mkdir(parents=True)
        (decoy / "SKILL.md").write_text(_SKILL, encoding="utf-8")
        receipt = {"version": 1, "sources": {"review": "decoy/review"}}
        (root / ".apm" / ".plugin-skill-sources.json").write_text(
            json.dumps(receipt), encoding="utf-8"
        )
    return root


def _gate_off(world: World) -> None:
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.pop("executables", None)
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _serve(world: World, shape: str, skill: str = "review") -> str:
    """Serve the *shape* package; return its install spec.

    Git sources materialize tracked links, so the linked shape is served as a
    local path (the copy keeps the link).
    """
    authored = _package(world.root / f"authored-{shape}", shape, skill)
    if shape == "symlinked-apm-skills":
        local = world.project.parent / _NAME
        shutil.copytree(authored, local, symlinks=True)
        return f"../{_NAME}"
    world.services.publish(f"{ORG}/{_NAME}", authored)
    return f"{ORG}/{_NAME}#v1.0.0"


def _row(shape: str) -> Row:
    return Row(
        id=f"consent-covers-deploy-{shape}",
        promises=("P-INV-I11",),
        packages=(_NAME,),
        targets=("copilot",),
        scope="project",
        given=(),
        when=({"run": f"apm install {_NAME} --trust-bin", "exit": 0},),
        then={"exit": 0},
    )


@pytest.mark.parametrize(
    "shape",
    ["plain-skill-bin", "forged-receipt", "symlinked-apm-skills"],
)
def test_every_deployed_skill_bin_is_disclosed_and_approved(
    lifecycle_world: World, shape: str
) -> None:
    """A real install deploys the skill bin (the gate is off); I11 judges it."""
    world = lifecycle_world
    _gate_off(world)
    spec = _serve(world, shape)
    world.packages[_NAME] = PackageRef(_NAME, spec, frozenset({"skill"}), "git")

    RowReplay(world, _row(shape)).replay()

    # The cell exercises the law: the bin is on disk, so I11 judged a deployment.
    deployed = world.project / ".agents" / "skills" / "review" / "bin" / "tool"
    assert deployed.is_file(), "the skill bin did not deploy"
    assert deployed.read_text(encoding="utf-8") == _TOOL
    assert consent_law.deployed_bins(world.project) == [deployed]


def test_the_law_names_a_planted_undisclosed_bin(lifecycle_world: World) -> None:
    """Negative control: a bin planted next to a deployed skill, which no package
    ships, and a bin whose package discloses nothing, are both reported."""
    world = lifecycle_world
    _gate_off(world)
    spec = _serve(world, "plain-skill-bin")
    world.packages[_NAME] = PackageRef(_NAME, spec, frozenset({"skill"}), "git")
    RowReplay(world, _row("plain-skill-bin")).replay()
    roots = consent_law.ConsentRoots(world.project, world.apm_home, world.root / "cache")
    assert consent_law.problems(roots) == []

    planted = world.project / ".agents" / "skills" / "review" / "bin" / "planted"
    planted.write_text("#!/bin/sh\necho planted\n", encoding="utf-8")
    shipped = world.project / "apm_modules" / ORG / _NAME / ".apm" / "skills" / "review"
    (shipped / "bin" / "tool").rename(shipped / "tool")  # the package no longer discloses it
    assert planted.is_file() and (shipped / "tool").is_file()
    assert not (shipped / "bin" / "tool").exists()

    assert consent_law.problems(roots) == [
        "bin .agents/skills/review/bin/planted deployed, but no installed package ships it",
        f"bin .agents/skills/review/bin/tool deployed from apm_modules/{ORG}/{_NAME}, "
        "but its disclosure never names it",
    ]


def test_the_law_names_a_store_grant_the_ledger_withdrew(lifecycle_world: World) -> None:
    """Negative control of the ledger leg: a personal grant saved after the user's
    consent was withdrawn (a resurrected approval) is reported, a deny cancels it."""
    world = lifecycle_world
    ledger = consent_law.ConsentLedger()
    ledger.change(f"{ORG}/{_NAME}", ("bin",), granted=True)
    ledger.change(f"{ORG}/{_NAME}", ("bin",), granted=False)
    roots = consent_law.ConsentRoots(
        world.project, world.apm_home, world.root / "cache", ledger=ledger
    )
    config = world.apm_home / "config.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    resurrected = {f"{ORG}/{_NAME}": {"bin": {"tool": "sha256:" + "0" * 64}}}
    config.write_text(json.dumps({"executables": {"allow": resurrected}}), encoding="utf-8")
    assert json.loads(config.read_text(encoding="utf-8"))["executables"]["allow"] == resurrected

    assert consent_law.problems(roots) == [
        f"store grants bin to {ORG}/{_NAME}, but its consent was withdrawn"
    ]
    denied = {f"{ORG}/{_NAME}#1.0.0": {"bin": True}}
    config.write_text(
        json.dumps({"executables": {"allow": resurrected, "deny": denied}}), encoding="utf-8"
    )
    assert consent_law.problems(roots) == []


@pytest.mark.parametrize("trust_bin", [True, False], ids=["trust-bin", "no-trust-bin"])
def test_a_skill_bin_deploys_at_project_scope_under_trust_bin(
    lifecycle_world: World, trust_bin: bool
) -> None:
    """The replay model and observation count a skill's own bin/ at project scope.

    rows._SURFACE_GLOBS had no (skill-bin, copilot) surface and model.expected said
    bin deploys only for Claude, so a project-scope skill bin was invisible to both;
    this cell fails on that glob. Without --trust-bin a non-interactive install
    keeps the bin out (compose_trust_bin), and the model agrees.
    """
    world = lifecycle_world
    _gate_off(world)
    spec = _serve(world, "plain-skill-bin", skill=_NAME)
    world.packages[_NAME] = PackageRef(_NAME, spec, frozenset({"skill", "skill-bin"}), "git")
    flag = " --trust-bin" if trust_bin else ""
    row = Row(
        id=f"skill-bin-project-scope-{'trusted' if trust_bin else 'untrusted'}",
        promises=("P-INV-I11",),
        packages=(_NAME,),
        targets=("copilot",),
        scope="project",
        given=(),
        when=({"run": f"apm install {_NAME}{flag}", "exit": 0}, "apm install"),
        then={"exit": 0, "deployed": "expected"},
    )
    replay = RowReplay(world, row)
    replay.model = replace(replay.model, exec_gate=False)  # _gate_off: no executables block

    replay.replay()

    deployed = world.project / ".agents" / "skills" / _NAME / "bin" / "tool"
    assert deployed.is_file() is trust_bin
    assert (f"{_NAME}/skill-bin/copilot" in replay.observe().deployed) is trust_bin


def test_a_local_bundle_deploys_what_its_content_bound_grant_approves(
    lifecycle_world: World,
) -> None:
    """The local bundle side door: its executables have no lock row (MCP provenance
    ``bundle:<name>``, a ``local-bundle`` file owner) and are approved by a
    content-bound key. I11 reads that grant (it once reported the approved MCP
    server as unowned); without the grant it reports the deployed executables."""
    import re
    import shlex

    from tests.lifecycle.security.test_consent_while_question_open import _judge

    world = lifecycle_world
    bundle = world.packages["p-exec:bundle"].spec
    roots = consent_law.ConsentRoots(world.project, world.apm_home, world.root / "cache")

    def step(*argv: str):
        return _judge(world, roots, argv, lambda: driver.run(world, argv))

    parked = step("install", bundle)
    assert parked.returncode == 0, parked.stdout + parked.stderr
    hint = re.search(r"^\s*(apm approve '[^']+')$", parked.stdout + parked.stderr, re.M)
    assert hint is not None, parked.stdout + parked.stderr
    approved = step(*shlex.split(hint.group(1))[1:])  # the printed hint, as printed
    assert approved.returncode == 0, approved.stdout + approved.stderr
    deployed = step("install", bundle)
    assert deployed.returncode == 0, deployed.stdout + deployed.stderr
    assert "p-exec-mcp" in (world.project / ".mcp.json").read_text(encoding="utf-8")

    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["executables"] = {"allow": {}}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert consent_law.problems(roots) == [
        "hooks .github/hooks/p-exec-hooks.json deployed from local bundle <unnamed>, "
        "but not approved",
        "mcp .mcp.json:p-exec-mcp deployed from local bundle p-exec, but not approved",
    ]


def _roots(world: World, ledger: consent_law.ConsentLedger | None = None):
    return consent_law.ConsentRoots(
        world.project, world.apm_home, world.root / "cache", ledger=ledger
    )


def test_a_same_sized_replacement_with_a_restored_mtime_is_judged_by_its_bytes(
    lifecycle_world: World,
) -> None:
    """Review fold (digest cache): hashes are read per judged step, so a deployed bin
    swapped for other bytes of the same size, its mtime restored, is no longer
    attributed to the package that shipped the old bytes."""
    world = lifecycle_world
    _gate_off(world)
    spec = _serve(world, "plain-skill-bin")
    world.packages[_NAME] = PackageRef(_NAME, spec, frozenset({"skill"}), "git")
    RowReplay(world, _row("plain-skill-bin")).replay()
    roots = _roots(world)
    assert consent_law.problems(roots) == []

    tool = world.project / ".agents" / "skills" / "review" / "bin" / "tool"
    stamp = tool.stat()
    swapped = _TOOL.replace("p-skillbin-tool", "p-skillbin-evil")
    assert len(swapped) == len(_TOOL)
    tool.write_text(swapped, encoding="utf-8")
    os.utime(tool, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert tool.stat().st_size == stamp.st_size and tool.stat().st_mtime_ns == stamp.st_mtime_ns

    assert consent_law.problems(roots) == [
        "bin .agents/skills/review/bin/tool deployed, but no installed package ships it"
    ]


def test_a_local_dependency_source_bin_is_no_deployed_executable(lifecycle_world: World) -> None:
    """Review fold (source walk): only harness deploy roots hold deployed state. An
    in-project local dependency whose skill bin stays parked is not judged as
    deployed; a bin planted in a deploy root still fires (control)."""
    world = lifecycle_world
    source = _package(world.project / "packages" / "kit", "plain-skill-bin")
    assert (source / ".apm" / "skills" / "review" / "bin" / "tool").is_file()
    result = driver.run(world, ("install", "./packages/kit"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (world.project / ".agents" / "skills" / "review" / "bin").exists()  # parked
    roots = _roots(world)
    assert consent_law.problems(roots) == []

    planted = world.project / ".agents" / "skills" / "review" / "bin" / "rogue"
    planted.parent.mkdir(parents=True)
    planted.write_text("#!/bin/sh\necho rogue\n", encoding="utf-8")
    assert consent_law.problems(roots) == [
        "bin .agents/skills/review/bin/rogue deployed, but no installed package ships it"
    ]


def test_a_whole_plugin_pin_the_ledger_withdrew_is_reported(lifecycle_world: World) -> None:
    """Review fold (string plugin pins): a whole-plugin approval is stored as
    ``plugin: sha256:...`` (executables.split_item_grants) and authorizes every
    type the plugin loads; resurrected after the consent was withdrawn, it fires."""
    world = lifecycle_world
    identity = "lifecycle/p-native-claude"
    ledger = consent_law.ConsentLedger()
    ledger.change(identity, ("hooks", "mcp", "bin", "canvas", "lsp"), granted=True)
    ledger.change(identity, ("hooks", "mcp", "bin", "canvas", "lsp"), granted=False)
    config = world.apm_home / "config.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    pinned = {identity: {"plugin": "sha256:" + "1" * 64}}
    config.write_text(json.dumps({"executables": {"allow": pinned}}), encoding="utf-8")
    assert json.loads(config.read_text(encoding="utf-8"))["executables"]["allow"] == pinned

    assert consent_law.problems(_roots(world, ledger)) == [
        f"store grants {exec_type} to {identity}, but its consent was withdrawn"
        for exec_type in ("bin", "canvas", "hooks", "lsp", "mcp")
    ]


def test_an_active_native_plugin_must_be_disclosed_and_approved(lifecycle_world: World) -> None:
    """Review fold (native plugin surfaces): an activated plugin root under
    .agents/plugins loads its MCP servers, hooks and bin/ as one unit. Approved by
    its whole-plugin pin it holds; with the approval revoked, or a root no package
    owns, I11 fires (both unseen by the per-file enumeration before)."""
    world = lifecycle_world
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["targets"] = ["claude"]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    (world.project / ".claude").mkdir(exist_ok=True)
    for argv in (
        ("install", "lifecycle/p-native-claude#v1.0.0"),
        ("approve", "lifecycle/p-native-claude"),
        ("install",),
    ):
        result = driver.run(world, argv)
        assert result.returncode == 0, result.stdout + result.stderr
    plugin = world.project / ".agents" / "plugins" / "p-native-claude"
    assert (plugin / ".mcp.json").is_file()
    roots = _roots(world)
    assert consent_law.problems(roots) == []

    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["executables"] = {"allow": {}}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    rogue = world.project / ".agents" / "plugins" / "rogue" / "bin" / "tool"
    rogue.parent.mkdir(parents=True)
    rogue.write_text("#!/bin/sh\necho rogue\n", encoding="utf-8")
    found = consent_law.problems(roots)
    assert (
        "native plugin .agents/plugins/p-native-claude loads mcp from "
        "lifecycle/p-native-claude, but not approved"
    ) in found, found
    assert "native plugin .agents/plugins/rogue (bin) deployed, but no package owns it" in found
