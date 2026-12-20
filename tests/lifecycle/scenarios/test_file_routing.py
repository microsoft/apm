"""File routing: deployed vs compile-staged file primitives across ops and targets (#4102).

PROMISE: P-OWN-native-instruction-projection -- an instruction deploys to a
target that has native instructions; skills deploy either way (rule E3 in
tests/lifecycle/generator/rules.py).
PROMISE: P-OWN-local-bundle-compile-staging -- a target without native
instructions gets them staged for ``apm compile``, which renders them into
its context file (source: install/services.py ``_staged = ...
"instructions" not in target.primitives``).
PROMISE: P-OWN-compiled-output-writes -- ``apm compile`` writes the context
file a staged route needs.

FILEROUTE (T-6c): ``deployed`` targets (copilot, claude, cursor) declare the
``instructions`` primitive; ``compile-staged`` targets (codex, gemini,
opencode) do not (``KNOWN_TARGETS[...].primitives``). Each row authors one
package with a skill and an instruction, runs real CLI commands through the
scenario kit with org policy on (I1-I9 after every step) and checks the
route: a deployed instruction is a target file carrying the marker; a staged
one exists only under ``apm_modules`` until ``apm compile`` renders it.
"""

from __future__ import annotations

import json
import os
import re
import zipfile
from pathlib import Path

import pytest
import yaml

from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle.scenarios._kit import Scenario, credits, skill_package
from tests.lifecycle.world import World, use_policy
from tests.lifecycle.world.builder import _pack_bundle
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-INV-I1",
        "P-INV-I2",
        "P-INV-I5",
        "P-INV-I7",
        "P-OWN-native-instruction-projection",
        "P-OWN-local-bundle-compile-staging",
        "P-OWN-compiled-output-writes",
        "P-OWN-apply-to-hidden-tool-placement",
        "P-OWN-claude-agents-md-instruction-routing",
        "P-OWN-neutral-hook-contract",
        "P-LAW-routing.authorized_targets_only",
        "P-LAW-outcome.status_matches_state",
        "P-LAW-hooks.untranslatable_fail_closed",
    ),
]

MARKER = "Route marker for the lifecycle file-routing lane."
# A file-type glob keeps a per-file rule on every deployed target; Claude routes
# '**' instructions to AGENTS.md instead (#3939).
_INSTRUCTION = f"---\napplyTo: '**/*.py'\ndescription: File routing marker.\n---\n\n{MARKER}\n"
# Route -> TGT -> (declared targets before the step, after it). TGT follows ruling #3
# (tests/lifecycle/generator/factors.py TARGET_CHANGES).
HISTORIES = {
    "deployed": {
        "single-unchanged": (("copilot",), ("copilot",)),
        "multi-unchanged": (("copilot", "claude"), ("copilot", "claude")),
        "single-widened": (("copilot",), ("copilot", "claude")),
        "single-narrowed": (("copilot",), ("claude",)),
        "multi-narrowed": (("copilot", "claude"), ("copilot",)),
        "multi-widened": (("copilot", "claude"), ("copilot", "claude", "cursor")),
    },
    "compile-staged": {
        "single-unchanged": (("codex",), ("codex",)),
        "multi-unchanged": (("codex", "gemini"), ("codex", "gemini")),
        "single-widened": (("codex",), ("codex", "gemini")),
        "single-narrowed": (("codex",), ("gemini",)),
        "multi-narrowed": (("codex", "gemini"), ("codex",)),
        "multi-widened": (("codex", "gemini"), ("codex", "gemini", "opencode")),
    },
}
_FILE_PRIMS = ("skill", "other-file")


def test_compile_routes_directory_globs_without_changing_bare_patterns(
    lifecycle_world: World,
) -> None:
    """#6304: only directory globs change placement; native filename rules still apply."""
    use_policy(lifecycle_world, "allow")
    scenario = Scenario(lifecycle_world, targets=("codex",), policy="allow")
    project = lifecycle_world.project
    files = ["src/api/b.py", "lib/a.py", r"app\pkg/c.py"]
    if os.sep == "/":
        files.append(r"literal/lib\a.py")
    for name in files:
        path = project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x = 1\n", encoding="ascii")
    instructions = project / ".apm" / "instructions"
    instructions.mkdir(parents=True, exist_ok=True)
    rules = {
        "direct": ("src/*.py", "src"),
        "recursive": ("src/**/*.py", "src/api"),
        "basename": ("*.py", "."),
        "slashless": ("src*.py", "src/api"),
        "backslash": (r"lib\*.py", "lib" if os.sep == "\\" else "literal"),
        "mixed": (r"app\pkg/*.py", Path(r"app\pkg").as_posix()),
    }
    for name, (pattern, _) in rules.items():
        (instructions / f"{name}.instructions.md").write_text(
            f"---\ndescription: {name}\napplyTo: '{pattern}'\n---\n\nRULE-{name}-6304\n",
            encoding="ascii",
        )

    step = scenario.run("compile")
    assert step.result.returncode == 0, step.output
    outputs = {
        path.parent.relative_to(project).as_posix(): path.read_text(encoding="utf-8")
        for path in project.rglob("AGENTS.md")
    }
    placed = {
        name: sorted(folder for folder, body in outputs.items() if f"RULE-{name}-6304" in body)
        for name in rules
    }
    assert placed == {name: [folder] for name, (_, folder) in rules.items()}
    assert set(outputs) == {folder for _, folder in rules.values()}
    assert {path for path in step.changed if path.startswith("project:")} == {
        f"project:{(Path(folder) / 'AGENTS.md').as_posix()}" for folder in outputs
    }
    again = scenario.run("compile")
    assert not again.changed, again.changed
    scenario.finish()


def _route_of(targets) -> str:
    routes = {
        "deployed" if "instructions" in KNOWN_TARGETS[name].primitives else "compile-staged"
        for name in targets
    }
    assert len(routes) == 1, f"{targets} mix routes"
    return routes.pop()


def _assignments(op: str, tgt: str, route: str, prims=_FILE_PRIMS) -> list[dict[str, str]]:
    return [{"OP": op, "TGT": tgt, "PRIM": prim, "FILEROUTE": route} for prim in prims]


# pack leaves a root skills/ out of a bundle whose package has .apm/ (#4709): a
# bundle install proves only the instruction's route until that is fixed.
_BUNDLE_PRIMS = ("other-file",)


def _author(world, name: str) -> Path:
    """A local package with skill *name* and one instruction carrying MARKER."""
    root = skill_package(LocalPackageFactory(world.root / f"route-{name}"), name)
    instruction = root / ".apm" / "instructions" / f"{name}.instructions.md"
    instruction.parent.mkdir(parents=True, exist_ok=True)
    instruction.write_text(_INSTRUCTION, encoding="ascii")
    return root


def _marked(root: Path) -> set[str]:
    """Project files outside apm_modules that carry the instruction MARKER."""
    found = set()
    for path in root.rglob("*"):
        relative = path.relative_to(root).as_posix()
        if not path.is_file() or relative.startswith(("apm_modules/", ".git/")):
            continue
        if MARKER in path.read_text(encoding="utf-8", errors="replace"):
            found.add(relative)
    return found


def _instruction_root(name: str) -> str:
    target = KNOWN_TARGETS[name]
    return f"{target.root_dir}/{target.primitives['instructions'].subdir}/"


def _assert_route(
    scenario: Scenario,
    route: str,
    *,
    compiled: bool = False,
    targets: tuple[str, ...] = (),
    dropped: tuple[str, ...] = (),
) -> None:
    """The instruction follows its route; a deployed one sits under every current
    target's instruction root and under no dropped target's. Once compiled, a
    declared team's AGENTS.md carries a deployed instruction too (#5393, #6981)."""
    marked = _marked(scenario.world.project)
    staged = [
        path.relative_to(scenario.world.project).as_posix()
        for path in (scenario.world.project / "apm_modules").rglob("*.instructions.md")
    ]
    if route == "deployed":
        assert marked, "a deployed instruction is a target file carrying the marker"
        context = {name for name in marked if name.endswith(("AGENTS.md", "GEMINI.md"))}
        assert marked - context, f"no deployed copy outside a context file: {sorted(marked)}"
        if not compiled:
            assert not context, marked
        for name in targets:
            root = _instruction_root(name)
            assert any(path.startswith(root) for path in marked), (name, root, sorted(marked))
        for name in dropped:
            root = _instruction_root(name)
            assert not any(path.startswith(root) for path in marked), (name, root, sorted(marked))
        return
    assert staged, "a compile-staged instruction stays under apm_modules"
    if compiled:
        assert marked and all(name.endswith(("AGENTS.md", "GEMINI.md")) for name in marked), marked
    else:
        assert not marked, f"a staged instruction deployed before compile: {sorted(marked)}"


@pytest.mark.parametrize("route", sorted(HISTORIES))
@pytest.mark.parametrize("tgt", sorted(HISTORIES["deployed"]))
def test_install_routes_file_primitives(lifecycle_world, route, tgt) -> None:
    before, after = HISTORIES[route][tgt]
    assert _route_of(before) == _route_of(after) == route
    use_policy(lifecycle_world, "allow")
    spec = str(_author(lifecycle_world, "f-doc"))
    scenario = Scenario(
        lifecycle_world, {"f-doc": spec}, kinds={"f-doc": ["skill"]}, targets=before, policy="allow"
    )
    scenario.run("install f-doc")
    if after != before:
        scenario.set_targets(*after)
    scenario.run("install", credit=_assignments("install", tgt, route))
    scenario.assert_deployed()
    dropped = tuple(name for name in before if name not in after)
    _assert_route(scenario, route, targets=after, dropped=dropped)
    scenario.finish()


# Ops on one project per route (single target): each row exits 0 and keeps the route.
_SINGLE = "single-unchanged"


def _op_credits(route: str) -> list[dict[str, str]]:
    return [
        item
        for op in ("install", "compile", "update", "prune", "uninstall")
        for item in _assignments(op, _SINGLE, route)
    ] + _assignments("bundle-install", _SINGLE, route, _BUNDLE_PRIMS)


@pytest.mark.parametrize("route", sorted(HISTORIES))
def test_operations_keep_the_file_route(lifecycle_world, route) -> None:
    targets = HISTORIES[route][_SINGLE][0]
    use_policy(lifecycle_world, "allow")
    specs = {name: str(_author(lifecycle_world, name)) for name in ("f-doc", "f-two")}
    kinds = {name: ["skill"] for name in specs}
    scenario = Scenario(lifecycle_world, specs, kinds=kinds, targets=targets, policy="allow")
    scenario.run("install f-doc f-two", credit=_assignments("install", _SINGLE, route))
    _assert_route(scenario, route, targets=targets)
    scenario.run("compile", credit=_assignments("compile", _SINGLE, route))
    _assert_route(scenario, route, compiled=True)
    # Both routes: the compiled AGENTS.md is complete for every reader (#5393, #6981).
    assert "AGENTS.md" in _marked(lifecycle_world.project), sorted(_marked(lifecycle_world.project))
    scenario.run("update --yes", credit=_assignments("update", _SINGLE, route))
    scenario.drop_from_manifest("f-two")
    scenario.run("prune", credit=_assignments("prune", _SINGLE, route))
    scenario.run("uninstall f-doc", credit=_assignments("uninstall", _SINGLE, route))
    scenario.assert_deployed()

    bundle_root = _author(lifecycle_world, "f-bun")
    manifest = bundle_root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"] = {"apm": []}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    bundle = _pack_bundle(bundle_root, lifecycle_world.root / "route-bundle", lifecycle_world.env)
    scenario.source_moved()
    scenario.run(
        ("install", str(bundle)),
        credit=_assignments("bundle-install", _SINGLE, route, _BUNDLE_PRIMS),
    )
    # A staged route already compiled once in this project: AGENTS.md may carry the marker.
    _assert_route(scenario, route, compiled=True)
    scenario.finish()


def test_uninstall_keeps_a_bundle_owned_instruction(lifecycle_world) -> None:
    """Required cell uninstall-keeps-a-bundle-owned-instruction (#4703).

    Uninstalling a path dependency keeps the instruction a local bundle still
    owns, so the lock stays equal to disk (I1), and never reports a package
    failure while exiting 0 (I8).
    """
    use_policy(lifecycle_world, "allow")
    bundle_root = lifecycle_world.root / "route-only" / "f-doc"
    instruction = bundle_root / ".apm" / "instructions" / "f-doc.instructions.md"
    instruction.parent.mkdir(parents=True)
    instruction.write_text(_INSTRUCTION, encoding="ascii")
    (bundle_root / "apm.yml").write_text(
        "name: f-doc\nversion: 1.0.0\ndependencies:\n  apm: []\n", encoding="ascii"
    )
    bundle = _pack_bundle(bundle_root, lifecycle_world.root / "only-bundle", lifecycle_world.env)
    spec = str(_author(lifecycle_world, "f-doc"))
    scenario = Scenario(
        lifecycle_world,
        {"f-doc": spec},
        kinds={"f-doc": ["skill"]},
        targets=("copilot",),
        policy="allow",
    )
    scenario.run(("install", str(bundle)))
    scenario.source_moved()
    scenario.run("install f-doc")
    step = scenario.run("uninstall f-doc")
    shared = scenario.world.project / ".github" / "instructions" / "f-doc.instructions.md"
    assert shared.is_file(), step.output
    assert step.result.returncode != 0 or "[x]" not in step.output, step.output
    scenario.finish()


def test_bundle_ships_root_skills_with_apm_dir(lifecycle_world) -> None:
    """A bundle of a package with .apm/ still ships its root skills (#4709)."""
    root = _author(lifecycle_world, "f-bun")
    manifest = root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"] = {"apm": []}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    bundle = _pack_bundle(root, lifecycle_world.root / "skills-bundle", lifecycle_world.env)
    assert bundle.is_file(), bundle
    names = {name.split("/", 1)[1] for name in zipfile.ZipFile(bundle).namelist()}
    assert "instructions/f-bun.instructions.md" in names, sorted(names)
    assert "skills/f-bun/SKILL.md" in names, f"the bundle drops the root skill: {sorted(names)}"


_ALWAYS_ON = "Always-on marker for the Claude AGENTS.md route."


def test_claude_routes_an_always_on_instruction_to_agents_md(lifecycle_world) -> None:
    """#4005: install keeps an always-on ('**') instruction as its 0.37 Claude rule.
    A declared Claude-only team's compile leaves it out of AGENTS.md, because the
    committed lock records that rule, so Claude reads it exactly once (#7014). The
    package's skill and its path-scoped instruction stay deployed across compile."""
    use_policy(lifecycle_world, "allow")
    root = skill_package(LocalPackageFactory(lifecycle_world.root / "route-always"), "f-all")
    instruction = root / ".apm" / "instructions" / "f-all.instructions.md"
    instruction.parent.mkdir(parents=True, exist_ok=True)
    instruction.write_text(
        f"---\napplyTo: '**'\ndescription: Always on.\n---\n\n{_ALWAYS_ON}\n", encoding="ascii"
    )
    scoped = instruction.with_name("f-all-py.instructions.md")
    scoped.write_text(_INSTRUCTION, encoding="ascii")
    scenario = Scenario(
        lifecycle_world,
        {"f-all": str(root)},
        kinds={"f-all": ["skill"]},
        targets=("claude",),
        policy="allow",
    )
    step = scenario.run("install f-all")
    assert "apm compile" in step.output, step.output
    project = lifecycle_world.project
    ruled = [p for p in (project / ".claude").rglob("*.md") if _ALWAYS_ON in p.read_text("utf-8")]
    assert [p.name for p in ruled] == ["f-all.md"], ruled
    scenario.assert_deployed()
    _assert_route(scenario, "deployed", targets=("claude",))
    compiled = scenario.run("compile", credit=_assignments("compile", _SINGLE, "deployed"))
    agents = project / "AGENTS.md"
    compiled_text = agents.read_text(encoding="utf-8") if agents.is_file() else ""
    assert _ALWAYS_ON not in compiled_text, compiled.output
    assert (project / ".claude" / "rules" / "f-all.md").is_file(), compiled.output
    scenario.assert_deployed()
    _assert_route(scenario, "deployed", compiled=True, targets=("claude",))
    scenario.finish()


_AGY_ALWAYS = "Always-on marker for the Antigravity rule route."


def _antigravity_package(world, name: str, matchers: dict[str, str | list[str]]) -> Path:
    """#5551 repro: an applyTo '**' rule, a scoped rule, and Claude-authored tool hooks."""
    root = skill_package(LocalPackageFactory(world.root / f"route-{name}"), name)
    instructions = root / ".apm" / "instructions"
    instructions.mkdir(parents=True, exist_ok=True)
    (instructions / f"{name}.instructions.md").write_text(
        f"---\napplyTo: '**'\ndescription: Always on.\n---\n\n{_AGY_ALWAYS}\n", encoding="ascii"
    )
    (instructions / f"{name}-py.instructions.md").write_text(_INSTRUCTION, encoding="ascii")
    hooks = root / ".apm" / "hooks"
    hooks.mkdir(parents=True)
    command = {"type": "command", "command": "./scripts/check.sh"}
    document = {
        "hooks": {
            event: [{"matcher": m, "hooks": [command]} for m in ([v] if isinstance(v, str) else v)]
            for event, v in matchers.items()
        }
    }
    (hooks / "guard.json").write_text(json.dumps(document), encoding="ascii")
    (root / "scripts").mkdir()
    (root / "scripts" / "check.sh").write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
    return root


def _frontmatter(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8").split("---\n")[1])


def test_antigravity_renders_native_rules_and_hooks(lifecycle_world) -> None:
    """#5551: a '**' rule is always_on, Claude matchers become Antigravity tool names,
    and hook commands resolve from the folder holding .agents/hooks.json."""
    use_policy(lifecycle_world, "allow")
    root = _antigravity_package(
        lifecycle_world,
        "f-agy",
        {"PreToolUse": ["Bash", "Read"], "PostToolUse": "Write|Edit"},
    )
    scenario = Scenario(
        lifecycle_world,
        {"f-agy": str(root)},
        kinds={"f-agy": ["skill", "hook"]},
        targets=("antigravity",),
        policy="allow",
    )
    scenario.run("install f-agy")
    scenario.run(
        ("approve", str(root)), requested=scenario.model.approve("f-agy", {"skill", "hook"})
    )
    step = scenario.run("install")
    agents = lifecycle_world.project / ".agents"
    rules = agents / "rules"
    assert _frontmatter(rules / "f-agy.md") == {"trigger": "always_on"}, step.output
    assert _frontmatter(rules / "f-agy-py.md") == {"trigger": "glob", "globs": "**/*.py"}
    hooks_json = agents / "hooks.json"
    assert hooks_json.is_file(), step.output
    container = json.loads(hooks_json.read_text(encoding="utf-8"))["apm"]
    (pre, read), post = container["PreToolUse"], container["PostToolUse"][0]
    # Tool names from https://antigravity.google/docs/hooks ("Supported tools", checked
    # 2026-12-10): matchers compare the active tool name verbatim, and agy fires
    # write_file/edit_file, never the retired write_to_file (#5922).
    assert pre["matcher"] == "run_command"
    assert post["matcher"] == "write_file|edit_file"
    assert read["matcher"] == "read_file"
    # A Read hook never fires on a write, and the Write|Edit hook never on a read.
    assert re.fullmatch(read["matcher"], "write_file") is None
    assert re.fullmatch(post["matcher"], "read_file") is None
    for entry in (pre, post, read):
        command = entry["hooks"][0]["command"]
        assert command == "./hooks/f-agy/scripts/check.sh", command
        assert (agents / command).is_file(), command
    deployed = {p: p.read_bytes() for p in (hooks_json, rules / "f-agy.md", rules / "f-agy-py.md")}
    scenario.run("install")
    assert {p: p.read_bytes() for p in deployed} == deployed  # I2: rerun is byte-stable
    # A hooks.json APM 0.40.0 wrote carries the retired names, in the file and in
    # its apm-hooks.json ownership sidecar; the next install rewrites each entry in
    # place, with no duplicate (I2, I9).
    for written in (hooks_json, agents / "apm-hooks.json"):
        written.write_text(
            written.read_text(encoding="utf-8")
            .replace(
                '"write_file|edit_file"',
                '"write_to_file|replace_file_content|multi_replace_file_content"',
            )
            .replace('"read_file"', '"view_file"'),
            encoding="utf-8",
        )
    scenario.source_moved()  # the 0.40.0 bytes drift the APM-owned entries
    upgraded = scenario.run("install")
    container = json.loads(hooks_json.read_text(encoding="utf-8"))["apm"]
    assert [len(container["PreToolUse"]), len(container["PostToolUse"])] == [2, 1]
    assert hooks_json.read_bytes() == deployed[hooks_json], upgraded.output
    scenario.pair()
    scenario.finish()


# Claude's .claude/settings.json for the f-skip package, generated by the v0.39.2 engine
# (tag 7c7f7993); regenerate with the command in the fixture's generate.py docstring.
_CLAUDE_V0392_GOLDEN = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "antigravity_entry_skip"
    / "claude-settings.v0.39.2.json"
)
_SKIP_NOTICE = "Hook entry not supported by Antigravity"


def test_antigravity_skips_an_untranslatable_hook_entry_and_keeps_claude(lifecycle_world) -> None:
    """R63 (regent 14:42): a matcher with no documented Antigravity tool skips only that
    Antigravity entry, with one warning and exit 0; Claude output equals v0.39.2."""
    use_policy(lifecycle_world, "allow")
    root = _antigravity_package(lifecycle_world, "f-skip", {"PreToolUse": ["NotebookEdit", "Bash"]})
    kinds = {"skill", "hook"}
    scenario = Scenario(
        lifecycle_world,
        {"f-skip": str(root)},
        kinds={"f-skip": sorted(kinds)},
        targets=("antigravity", "claude"),
        policy="allow",
    )
    scenario.run("install f-skip")
    scenario.run(("approve", str(root)), requested=scenario.model.approve("f-skip", kinds))
    project = lifecycle_world.project
    hooks_json = project / ".agents" / "hooks.json"
    settings = project / ".claude" / "settings.json"
    outputs = []
    for _ in range(2):  # the second run is the I2 rerun
        step = scenario.run("install")
        assert step.result.returncode == 0, step.output
        # One [!] notice per refused entry (P-INV-I7, I9), cut out of the step output.
        assert step.output.count(_SKIP_NOTICE) == 1, step.output
        start = step.output.index(f"[!] {_SKIP_NOTICE}")
        notice = step.output[start : step.output.index("#antigravity-hooks", start)]
        assert "'f-skip'" in notice and "PreToolUse" in notice, notice
        assert "'NotebookEdit'" in notice and "remove" not in notice.lower(), notice
        entries = json.loads(hooks_json.read_text(encoding="utf-8"))["apm"]["PreToolUse"]
        assert [entry["matcher"] for entry in entries] == ["run_command"]
        assert settings.read_bytes() == _CLAUDE_V0392_GOLDEN.read_bytes()
        outputs.append((hooks_json.read_bytes(), settings.read_bytes()))
    assert outputs[0] == outputs[1]
    scenario.finish()


def _hook_package(world, name: str, hooks: dict) -> Path:
    """A skill package with one hook file and the script its entries name."""
    root = skill_package(LocalPackageFactory(world.root / f"route-{name}"), name)
    (root / ".apm" / "hooks").mkdir(parents=True)
    (root / ".apm" / "hooks" / "guard.json").write_text(
        json.dumps({"hooks": hooks}), encoding="ascii"
    )
    (root / "scripts").mkdir()
    (root / "scripts" / "check.sh").write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
    return root


_ENTRY_NOTICE = "Hook entry not supported by"
_GUARD = {"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/check.sh"}]}
# A match-all sibling deploys on every hook target; Copilot entries take no matcher (#6061).
_ANY_GUARD = {**_GUARD, "matcher": "*"}


def _approved_scenario(world, name: str, root: Path, targets: tuple[str, ...]) -> Scenario:
    kinds = {"skill", "hook"}
    scenario = Scenario(
        world, {name: str(root)}, kinds={name: sorted(kinds)}, targets=targets, policy="allow"
    )
    scenario.run(f"install {name}")
    scenario.run(("approve", str(root)), requested=scenario.model.approve(name, kinds))
    return scenario


@pytest.mark.parametrize(
    "target", sorted(n for n, t in KNOWN_TARGETS.items() if "hooks" in t.primitives)
)
def test_bare_string_hook_entry_is_never_written_to_any_target(lifecycle_world, target) -> None:
    """#5577: on every hook target a bare-string entry is skipped with one [!] naming the
    package and event; the sibling deploys and no file holds an unexpanded
    ${CLAUDE_PLUGIN_ROOT}; the rerun is byte-identical (I2)."""
    use_policy(lifecycle_world, "allow")
    bare = "${CLAUDE_PLUGIN_ROOT}/scripts/check.sh"
    root = _hook_package(lifecycle_world, "f-bare", {"PreToolUse": [bare, _ANY_GUARD]})
    project = lifecycle_world.project
    tree = project / KNOWN_TARGETS[target].root_dir
    tree.mkdir(parents=True, exist_ok=True)
    scenario = _approved_scenario(lifecycle_world, "f-bare", root, (target,))
    outputs = []
    for _ in range(2):  # the second run is the I2 rerun
        step = scenario.run("install")
        assert step.result.returncode == 0, step.output
        assert step.output.count(f"[!] {_ENTRY_NOTICE}") == 1, step.output
        start = step.output.index(_ENTRY_NOTICE)
        notice = step.output[start : step.output.index("unaffected", start)]
        assert "'f-bare'" in notice and "PreToolUse" in notice and "check.sh" in notice
        files = {p: p.read_bytes() for p in sorted(tree.rglob("*")) if p.is_file()}
        texts = [data.decode("utf-8", "replace") for data in files.values()]
        assert not any("CLAUDE_PLUGIN_ROOT" in text for text in texts), target
        assert any("check.sh" in text for text in texts), target  # the sibling deployed
        outputs.append(files)
    assert outputs[0] == outputs[1]
    scenario.finish()


def test_unknown_claude_event_never_retires_the_deployed_entries(lifecycle_world) -> None:
    """#5584 record, DEPLOYED=prior: adding PreToolUseX to a package already deployed for
    Claude prints one [!], and settings.json and apm-hooks.json keep their bytes."""
    use_policy(lifecycle_world, "allow")
    root = _hook_package(lifecycle_world, "f-prior", {"PreToolUse": [_GUARD]})
    scenario = _approved_scenario(lifecycle_world, "f-prior", root, ("claude",))
    assert scenario.run("install").result.returncode == 0
    claude = lifecycle_world.project / ".claude"
    before = {name: (claude / name).read_bytes() for name in ("settings.json", "apm-hooks.json")}
    hooks = {"PreToolUse": [_GUARD], "PreToolUseX": [_GUARD]}
    (root / ".apm" / "hooks" / "guard.json").write_text(
        json.dumps({"hooks": hooks}), encoding="ascii"
    )
    scenario.source_moved()  # the package source changed: this install is not a no-op
    # The approval is content-bound: the edited hooks need a fresh approve, as a user does.
    kinds = {"skill", "hook"}
    scenario.run(("approve", str(root)), requested=scenario.model.approve("f-prior", kinds))
    step = scenario.run("install")
    assert step.result.returncode == 0, step.output
    assert step.output.count(f"[!] {_ENTRY_NOTICE} Claude Code:") == 1, step.output
    assert "event 'PreToolUseX'" in step.output
    after = {name: (claude / name).read_bytes() for name in before}
    assert after == before
    rerun = scenario.run("install")  # converged: I2 holds (no byte or receipt rewrite)
    assert rerun.result.returncode == 0, rerun.output
    assert rerun.output.count(f"[!] {_ENTRY_NOTICE} Claude Code:") == 1, rerun.output
    scenario.finish()


_USER_STOP = [{"hooks": [{"type": "command", "command": "mine"}]}]


def _older_unknown_event_entry(claude: Path) -> None:
    """The owned PreToolUseX entry an older APM wrote, beside the user's own Stop entry."""
    settings = json.loads((claude / "settings.json").read_text(encoding="utf-8"))
    sidecar = json.loads((claude / "apm-hooks.json").read_text(encoding="utf-8"))
    settings["hooks"]["PreToolUseX"] = [dict(settings["hooks"]["PreToolUse"][0])]
    settings["hooks"]["Stop"] = _USER_STOP
    sidecar["PreToolUseX"] = [dict(sidecar["PreToolUse"][0])]
    (claude / "settings.json").write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    (claude / "apm-hooks.json").write_text(json.dumps(sidecar, indent=2) + "\n", encoding="utf-8")


@pytest.mark.parametrize("op", ["install", "uninstall"])
def test_an_owned_unknown_event_entry_the_package_no_longer_ships_is_retired(
    lifecycle_world, op
) -> None:
    """G1 (R132b, QL): an owned entry under an event the package no longer declares is
    retired as S1 by install (a) and by uninstall of its package (b): exit 0, no Kept or
    [!] line, no preflight refusal, and the user's Stop entry is byte-identical."""
    use_policy(lifecycle_world, "allow")
    root = _hook_package(lifecycle_world, "f-g1", {"PreToolUse": [_GUARD]})
    scenario = _approved_scenario(lifecycle_world, "f-g1", root, ("claude",))
    assert scenario.run("install").result.returncode == 0
    claude = lifecycle_world.project / ".claude"
    _older_unknown_event_entry(claude)
    scenario.source_moved()

    step = scenario.run("install" if op == "install" else "uninstall f-g1")

    assert step.result.returncode == 0, step.output
    text = " ".join(step.output.split())
    assert "Kept" not in text and "[!] Hook entry" not in text, text
    assert "refus" not in text.lower(), text
    hooks = json.loads((claude / "settings.json").read_text(encoding="utf-8"))["hooks"]
    assert hooks["Stop"] == _USER_STOP and "PreToolUseX" not in hooks, hooks
    assert ("PreToolUse" in hooks) == (op == "install"), hooks
    sidecar = claude / "apm-hooks.json"
    rows = json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.exists() else {}
    assert "PreToolUseX" not in rows, rows
    scenario.finish()


def test_an_edited_unapproved_hook_source_retires_its_entries(lifecycle_world) -> None:
    """Sibling of the re-approve cell (QL): when the package's hook source changes and
    is NOT re-approved, the content-bound approval no longer admits it, so install
    names the skip once with the approve hint and retires the deployed entries and
    script (I4: a withdrawn approval never keeps hooks running); exit 0."""
    use_policy(lifecycle_world, "allow")
    root = _hook_package(lifecycle_world, "f-gate", {"PreToolUse": [_GUARD]})
    scenario = _approved_scenario(lifecycle_world, "f-gate", root, ("claude",))
    assert scenario.run("install").result.returncode == 0
    claude = lifecycle_world.project / ".claude"
    assert "check.sh" in (claude / "settings.json").read_text(encoding="utf-8")
    hooks = {"PreToolUse": [_GUARD], "PreToolUseX": [_GUARD]}
    (root / ".apm" / "hooks" / "guard.json").write_text(
        json.dumps({"hooks": hooks}), encoding="ascii"
    )
    scenario.source_moved()

    step = scenario.run("install", requested=scenario.model.revoke("f-gate", {"hook"}))

    assert step.result.returncode == 0, step.output
    text = " ".join(step.output.split())
    assert text.count("hooks skipped (not approved in executables.allow)") == 1, text
    assert "Run 'apm approve" in text, text
    assert "Hook entry not supported by Claude Code" not in text, text  # never rendered
    settings = claude / "settings.json"
    deployed = settings.read_text(encoding="utf-8") if settings.exists() else ""
    assert "check.sh" not in deployed and "PreToolUseX" not in deployed, deployed
    assert not list((claude / "hooks").rglob("check.sh")) if (claude / "hooks").exists() else True
    scenario.finish()


def test_unknown_claude_event_is_skipped_and_other_targets_keep_their_bytes(
    lifecycle_world,
) -> None:
    """#5584: PreToolUseX never reaches .claude/settings.json, PreToolUse still deploys,
    one [!] names the package and event, and adding claude leaves Antigravity's bytes."""
    use_policy(lifecycle_world, "allow")
    hooks = {"PreToolUse": [_GUARD], "PreToolUseX": [_GUARD]}
    root = _hook_package(lifecycle_world, "f-event", hooks)
    scenario = _approved_scenario(lifecycle_world, "f-event", root, ("antigravity",))
    project = lifecycle_world.project
    agy = project / ".agents" / "hooks.json"
    settings = project / ".claude" / "settings.json"
    assert scenario.run("install").result.returncode == 0
    agy_only = agy.read_bytes()
    scenario.set_targets("antigravity", "claude")
    outputs = []
    for _ in range(2):  # the second run is the I2 rerun
        step = scenario.run("install")
        assert step.result.returncode == 0, step.output
        # Claude and Antigravity each document their events (#5584, #6694): one notice apiece.
        assert step.output.count(f"[!] {_ENTRY_NOTICE}") == 2, step.output
        for harness in ("Claude Code", "Antigravity"):
            assert step.output.count(f"[!] {_ENTRY_NOTICE} {harness}:") == 1, step.output
            start = step.output.index(f"{_ENTRY_NOTICE} {harness}:")
            notice = step.output[start : step.output.index("unaffected", start)]
            assert "'f-event'" in notice and "event 'PreToolUseX'" in notice, notice
        claude = json.loads(settings.read_text(encoding="utf-8"))["hooks"]
        assert set(claude) == {"PreToolUse"}
        assert "PreToolUseX" not in settings.read_text(encoding="utf-8")
        assert agy.read_bytes() == agy_only
        outputs.append(settings.read_bytes())
    assert outputs[0] == outputs[1]
    scenario.finish()


# #7270: authored matcher -> the matcher .gemini/settings.json carries. The mapping is
# Gemini CLI's own Claude migration (TOOL_NAME_MAPPING in its hooks/migrate.ts);
# '*', an unknown name and an empty matcher (null, as on main) render as authored.
_GEMINI_MATCHERS = {
    "Bash": "run_shell_command",
    "Edit": "replace",
    "Read": "read_file",
    "Write": "write_file",
    "Glob": "glob",
    "Grep": "grep",
    "LS": "ls",
    "Bash|Edit": "run_shell_command|replace",
    "*": "*",
    "": None,
    "NotebookEdit": "NotebookEdit",
}
_HOOK_TARGETS = tuple(sorted(n for n, t in KNOWN_TARGETS.items() if "hooks" in t.primitives))
# Each other hook target's files for the f-match package, as main (162f34ac) wrote them.
# Regenerate: run the control cell on main with APM_REGENERATE_GEMINI_CONTROL=1.
_GEMINI_CONTROL_GOLDENS = Path(__file__).resolve().parents[2] / "fixtures" / "gemini_tool_matchers"


def _matcher_package(world, name: str, matchers=tuple(_GEMINI_MATCHERS)) -> Path:
    command = {"type": "command", "command": "./scripts/check.sh"}
    return _hook_package(
        world,
        name,
        {
            "PreToolUse": [{"matcher": m, "hooks": [command]} for m in matchers],
            "PostToolUse": [{"matcher": "Write|Edit", "hooks": [command]}],
        },
    )


def test_gemini_translates_claude_tool_matchers(lifecycle_world) -> None:
    """#7270: a Claude tool matcher becomes Gemini CLI's tool name in BeforeTool and
    AfterTool, part by part in an alternation; the rerun changes no bytes (I2) and
    uninstall removes every entry."""
    use_policy(lifecycle_world, "allow")
    root = _matcher_package(lifecycle_world, "f-gem")
    (lifecycle_world.project / ".gemini").mkdir(parents=True, exist_ok=True)
    scenario = _approved_scenario(lifecycle_world, "f-gem", root, ("gemini",))
    settings = lifecycle_world.project / ".gemini" / "settings.json"
    outputs = []
    for _ in range(2):  # the second run is the I2 rerun
        step = scenario.run("install")
        assert step.result.returncode == 0, step.output
        hooks = json.loads(settings.read_text(encoding="utf-8"))["hooks"]
        before = [entry.get("matcher") for entry in hooks["BeforeTool"]]
        assert before == list(_GEMINI_MATCHERS.values()), before
        assert [entry["matcher"] for entry in hooks["AfterTool"]] == ["write_file|replace"]
        outputs.append(settings.read_bytes())
    assert outputs[0] == outputs[1]
    # A settings.json APM 1.0.0 wrote carries the Claude names, in the file and in its
    # apm-hooks.json ownership sidecar; the next install rewrites each entry in place,
    # with no duplicate (I2, I9).
    for written in (settings, settings.with_name("apm-hooks.json")):
        text = written.read_text(encoding="utf-8")
        for claude, gemini in _GEMINI_MATCHERS.items():
            if gemini and claude != gemini:
                text = text.replace(f'"matcher": "{gemini}"', f'"matcher": "{claude}"')
        written.write_text(text.replace('"write_file|replace"', '"Write|Edit"'), encoding="utf-8")
    assert '"matcher": "Bash"' in settings.read_text(encoding="utf-8")
    scenario.source_moved()  # the 1.0.0 bytes drift the APM-owned entries
    upgraded = scenario.run("install")
    assert upgraded.result.returncode == 0, upgraded.output
    assert settings.read_bytes() == outputs[0], upgraded.output
    paired = scenario.pair()  # I3: audit --ci agrees with install --frozen on the result
    assert paired.result.returncode == 0, paired.output
    rerun = scenario.run("install")
    assert rerun.result.returncode == 0, rerun.output
    assert settings.read_bytes() == outputs[0], rerun.output  # I2 after the upgrade
    step = scenario.run("uninstall f-gem")
    assert step.result.returncode == 0, step.output
    left = json.loads(settings.read_text(encoding="utf-8")) if settings.exists() else {}
    assert not set(left.get("hooks") or {}) & {"BeforeTool", "AfterTool"}, left
    assert "check.sh" not in (settings.read_text(encoding="utf-8") if settings.exists() else "")
    scenario.finish()


@pytest.mark.parametrize("target", [name for name in _HOOK_TARGETS if name != "gemini"])
def test_gemini_matcher_translation_leaves_other_hook_targets_as_on_main(
    lifecycle_world, target
) -> None:
    """#7270 control: every other hook target writes exactly the files main wrote for
    the same package. Cursor refuses a whole package holding a matcher it cannot
    express (Glob, LS, Edit without Write), so the control ships matchers every hook
    target installs."""
    use_policy(lifecycle_world, "allow")
    root = _matcher_package(
        lifecycle_world, "f-match", ("Bash", "Read", "Grep", "Edit|Write", "*", "")
    )
    project = lifecycle_world.project
    tree = project / KNOWN_TARGETS[target].root_dir
    tree.mkdir(parents=True, exist_ok=True)
    scenario = _approved_scenario(lifecycle_world, "f-match", root, (target,))
    step = scenario.run("install")
    assert step.result.returncode == 0, step.output
    observed = {
        path.relative_to(project).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(p for p in tree.rglob("*") if p.is_file())
    }
    golden_path = _GEMINI_CONTROL_GOLDENS / f"{target}.main-162f34ac.json"
    if os.environ.get("APM_REGENERATE_GEMINI_CONTROL") == "1":
        golden_path.parent.mkdir(parents=True, exist_ok=True)
        golden_path.write_text(
            json.dumps(observed, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    golden = json.loads(golden_path.read_text(encoding="utf-8"))
    assert sorted(observed) == sorted(golden), step.output
    for path, text in golden.items():
        assert observed[path] == text, path
    scenario.finish()


CREDITS = credits(
    __file__,
    {
        "test_claude_routes_an_always_on_instruction_to_agents_md": _assignments(
            "compile", _SINGLE, "deployed"
        ),
        **{
            f"test_install_routes_file_primitives[{tgt}-{route}]": _assignments(
                "install", tgt, route
            )
            for route, histories in HISTORIES.items()
            for tgt in histories
        },
        **{
            f"test_operations_keep_the_file_route[{route}]": _op_credits(route)
            for route in HISTORIES
        },
    },
)
