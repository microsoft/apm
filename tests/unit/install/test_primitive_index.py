"""The update plan's package index: confined, deterministic, offline (#6331)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from apm_cli.install.plan import diff_primitives, render_plan_text
from apm_cli.install.primitive_index import package_primitive_index

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-outcome.status_matches_state")]


def _package(root: Path) -> Path:
    (root / ".apm" / "instructions").mkdir(parents=True)
    (root / ".apm" / "instructions" / "rules.instructions.md").write_text(
        "---\napplyTo: '**'\n---\n# rules\n", encoding="utf-8"
    )
    (root / ".apm" / "skills" / "keep").mkdir(parents=True)
    (root / ".apm" / "skills" / "keep" / "SKILL.md").write_text(
        "---\nname: keep\ndescription: k\n---\n# keep\n", encoding="utf-8"
    )
    (root / "apm.yml").write_text(
        "name: p\nversion: 1.0.0\ndependencies:\n  mcp:\n    - name: srv\n      url: https://x\n",
        encoding="utf-8",
    )
    return root


def test_the_same_tree_indexes_identically_wherever_it_lies(tmp_path: Path) -> None:
    first = _package(tmp_path / "a" / "pkg")
    second = tmp_path / "b" / "pkg"
    shutil.copytree(first, second)

    index = package_primitive_index(first, "pkg")

    assert set(index) == {("instruction", "rules"), ("skill", "keep"), ("mcp", "srv")}
    assert package_primitive_index(second, "pkg") == index
    assert diff_primitives(index, package_primitive_index(second, "pkg")).changed == ()


@pytest.mark.skipif(os.name == "nt", reason="creating links needs privileges on Windows")
def test_a_link_out_of_the_package_is_indexed_without_reading_its_target(tmp_path: Path) -> None:
    outside = tmp_path / "secret.instructions.md"
    outside.write_text("first", encoding="utf-8")
    package = _package(tmp_path / "pkg")
    (package / ".apm" / "skills" / "keep" / "linked.md").symlink_to(outside)

    before = package_primitive_index(package, "pkg")
    outside.write_text("second", encoding="utf-8")

    assert package_primitive_index(package, "pkg") == before


def test_without_an_old_copy_skills_and_agents_compare_by_name_and_mcp_does_not() -> None:
    new = {("skill", "keep"): "1", ("skill", "new"): "2", ("mcp", "srv"): "3"}

    changes = diff_primitives(None, new, {("skill", "keep"), ("agent", "gone")})

    assert changes.added == (("skill", "new"),)
    assert changes.removed == (("agent", "gone"),)
    assert changes.changed == ()
    assert changes.compared is False
    assert changes.uncompared == ("mcp",)


def _agents_linked_to(package: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    (target / "outside.agent.md").write_text("---\nname: outside\n---\n# o\n", encoding="utf-8")
    (package / "top.agent.md").write_text("---\nname: top\n---\n# top\n", encoding="utf-8")
    (package / ".apm" / "agents").symlink_to(target, target_is_directory=True)


@pytest.mark.skipif(os.name == "nt", reason="creating links needs privileges on Windows")
@pytest.mark.parametrize("inward", [False, True], ids=["outward", "inward"])
def test_an_agents_folder_linked_out_of_the_package_is_never_read(
    inward: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    package = _package(tmp_path / "pkg")
    target = package / "agents-src" if inward else tmp_path / "elsewhere"
    _agents_linked_to(package, target)
    read: list[Path] = []
    real_read_text = Path.read_text

    def spy(self: Path, *args, **kwargs):
        read.append(self.resolve())
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy)
    # Package reads go through the seal probe's regular-file reader, which opens with
    # os.open: spy that I/O boundary too, so "never read" covers both read paths.
    real_open = os.open

    def open_spy(path, flags, *args, **kwargs):
        if kwargs.get("dir_fd") is None and isinstance(path, (str, os.PathLike)):
            read.append(Path(path).resolve())
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", open_spy)

    index = package_primitive_index(package, "pkg")
    shown = capsys.readouterr()

    assert ("agent", "top") in index
    outside = (target / "outside.agent.md").resolve()
    if inward:
        assert ("agent", "outside") in index and outside in read
        assert "[!]" not in shown.out + shown.err
    else:
        assert ("agent", "outside") not in index and outside not in read
        warned = [line for line in (shown.out + shown.err).splitlines() if "[!]" in line]
        assert len(warned) == 1 and ".apm/agents" in warned[0]


def test_a_moved_revision_pin_lists_its_primitives_in_its_own_section() -> None:
    from apm_cli.deps.revision_pins import RevisionPinUpdate, render_revision_pin_update_plan
    from apm_cli.install.plan import (
        PlanEntry,
        PrimitiveChanges,
        UpdatePlan,
        primitive_change_details,
    )

    changes = PrimitiveChanges(added=(("skill", "new"),), removed=(("agent", "gone"),))
    plan = UpdatePlan(entries=(PlanEntry("owner/tool", "update", primitive_changes=changes),))
    update = RevisionPinUpdate("owner/tool", "a" * 40, "b" * 40, "v2.0.0", "owner/tool")

    rendered = render_revision_pin_update_plan([update], primitive_change_details(plan))

    assert "      skills: +new" in rendered.splitlines()
    assert "      agents: -gone" in rendered.splitlines()
    assert "owner/tool" not in render_plan_text(plan.excluding(["owner/tool"]))


@pytest.mark.parametrize(
    ("selection", "kept"),
    [(["*"], True), (["keep"], True), ([".apm/skills/keep"], True), (["other"], False)],
    ids=["wildcard", "name", "source-relative", "unselected"],
)
def test_the_skills_selection_owner_decides_which_skills_are_listed(
    selection: list[str], kept: bool, tmp_path: Path
) -> None:
    index = package_primitive_index(_package(tmp_path / "pkg"), "pkg", selection)

    assert (("skill", "keep") in index) is kept
    assert ("instruction", "rules") in index


def test_a_by_name_listing_never_claims_a_hook_was_added_or_removed() -> None:
    from apm_cli.install.plan import PlanEntry, UpdatePlan

    new = {("hook", "events"): "1", ("skill", "keep"): "2"}

    changes = diff_primitives(None, new, {("hook", "toolkit-events"), ("skill", "keep")})
    entry = PlanEntry("owner/toolkit", "update", primitive_changes=changes)
    rendered = render_plan_text(UpdatePlan(entries=(entry,))).splitlines()

    assert (changes.added, changes.removed, changes.uncompared) == ((), (), ("hook",))
    assert "      hooks: not compared (no lockfile name to match)" in rendered
    assert not [line for line in rendered if "events" in line]


def test_a_skill_repository_lists_the_skills_its_bundle_deploys(tmp_path: Path) -> None:
    repo = tmp_path / "skills-repo"
    (repo / ".claude" / "skills" / "review").mkdir(parents=True)
    (repo / ".claude" / "skills" / "review" / "SKILL.md").write_text(
        "---\nname: review\ndescription: r\n---\n# review\n", encoding="utf-8"
    )

    assert ("skill", "review") in package_primitive_index(repo, "skills-repo")


def _hook_package(root: Path, script: str) -> Path:
    import json

    (root / ".apm" / "hooks").mkdir(parents=True)
    (root / "scripts").mkdir()
    (root / "scripts" / "check.sh").write_text(script, encoding="utf-8")
    entry = {"hooks": [{"type": "command", "command": "./scripts/check.sh"}]}
    (root / ".apm" / "hooks" / "guard.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [entry]}}), encoding="utf-8"
    )
    return root


def test_a_hook_whose_script_changed_is_a_changed_hook(tmp_path: Path) -> None:
    old = package_primitive_index(_hook_package(tmp_path / "a" / "pkg", "#!/bin/sh\n"), "pkg")
    new = package_primitive_index(
        _hook_package(tmp_path / "b" / "pkg", "#!/bin/sh\nexit 1\n"), "pkg"
    )
    same = package_primitive_index(_hook_package(tmp_path / "c" / "pkg", "#!/bin/sh\n"), "pkg")

    assert diff_primitives(old, new).changed == (("hook", "guard"),)
    assert diff_primitives(old, same).changed == ()


def _native_skill_package(root: Path, children: tuple[str, ...]) -> Path:
    root.mkdir(parents=True)
    (root / "SKILL.md").write_text("---\nname: pkg\ndescription: p\n---\n# p\n", encoding="utf-8")
    for child in children:
        (root / ".apm" / "skills" / child).mkdir(parents=True)
        (root / ".apm" / "skills" / child / "SKILL.md").write_text(
            f"---\nname: {child}\ndescription: c\n---\n# {child}\n", encoding="utf-8"
        )
    return root


def test_a_native_skill_lists_its_promoted_children_as_their_own_skills(tmp_path: Path) -> None:
    old = package_primitive_index(_native_skill_package(tmp_path / "a" / "pkg", ("one",)), "pkg")
    new = package_primitive_index(
        _native_skill_package(tmp_path / "b" / "pkg", ("one", "two")), "pkg"
    )

    changes = diff_primitives(old, new)

    assert ("skill", "one") in old and ("skill", "pkg") in old
    assert (changes.added, changes.changed) == ((("skill", "two"),), ())


def test_a_by_name_listing_adds_the_first_primitive_of_a_new_kind() -> None:
    new = {("skill", "keep"): "1", ("agent", "first"): "2"}

    changes = diff_primitives(None, new, {("skill", "keep")})

    assert changes.added == (("agent", "first"),)
    assert changes.uncompared == ()


def _walked_skill(repo: Path, relative: str, extra: str = "") -> None:
    folder = repo / relative
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {folder.name}\ndescription: s\n{extra}---\n# {folder.name}\n",
        encoding="utf-8",
    )


def test_a_walked_bundle_resolves_a_named_internal_skill_as_deployment_does(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "skills-repo"
    _walked_skill(repo, ".agents/skills/ready")
    _walked_skill(repo, ".agents/skills/wip", "metadata:\n  internal: true\n")

    assert set(package_primitive_index(repo, "skills-repo")) == {("skill", "ready")}
    assert set(package_primitive_index(repo, "skills-repo", ["wip"])) == {("skill", "wip")}


def test_a_walked_bundle_replays_the_skill_set_its_lock_row_recorded(tmp_path: Path) -> None:
    repo = tmp_path / "skills-repo"
    _walked_skill(repo, ".claude/skills/review")
    _walked_skill(repo, ".claude/skills/later")

    recorded = {"review": ".claude/skills/review"}
    index = package_primitive_index(repo, "skills-repo", None, recorded)

    assert set(index) == {("skill", "review")}
    assert set(package_primitive_index(repo, "skills-repo")) == {
        ("skill", "review"),
        ("skill", "later"),
    }


def test_a_native_skill_ignores_a_child_selection_as_deployment_does(tmp_path: Path) -> None:
    package = _native_skill_package(tmp_path / "pkg", ("one", "two"))

    index = package_primitive_index(package, "pkg", ["one"])

    assert {("skill", "pkg"), ("skill", "one"), ("skill", "two")} <= set(index)


def _js_hook_package(root: Path, module_type: str) -> Path:
    import json

    (root / ".apm" / "hooks").mkdir(parents=True)
    (root / ".apm" / "hooks" / "check.js").write_text("console.log(1)\n", encoding="utf-8")
    entry = {"hooks": [{"type": "command", "command": "node ./check.js"}]}
    (root / ".apm" / "hooks" / "guard.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [entry]}}), encoding="utf-8"
    )
    (root / "package.json").write_text(json.dumps({"type": module_type}), encoding="utf-8")
    return root


def test_a_js_hook_whose_module_type_changed_is_a_changed_hook(tmp_path: Path) -> None:
    old = package_primitive_index(_js_hook_package(tmp_path / "a" / "pkg", "commonjs"), "pkg")
    new = package_primitive_index(_js_hook_package(tmp_path / "b" / "pkg", "module"), "pkg")
    same = package_primitive_index(_js_hook_package(tmp_path / "c" / "pkg", "commonjs"), "pkg")

    assert ("hook", "guard") in old
    assert diff_primitives(old, new).changed == (("hook", "guard"),)
    assert diff_primitives(old, same).changed == ()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
def test_a_fifo_hook_descriptor_is_refused_without_blocking(tmp_path: Path) -> None:
    package = _hook_package(tmp_path / "pkg", "#!/bin/sh\n")
    descriptor = package / ".apm" / "hooks" / "guard.json"
    descriptor.unlink()
    os.mkfifo(descriptor)

    assert ("hook", "guard") not in package_primitive_index(package, "pkg")


@pytest.mark.skipif(os.name == "nt", reason="creating links needs privileges on Windows")
@pytest.mark.parametrize("inward", [False, True], ids=["outward", "inward"])
def test_a_linked_package_json_is_contained_not_refused_in_preview_and_deploy(
    inward: bool, tmp_path: Path, capsys
) -> None:
    import json

    from apm_cli.integration.hook_bundle import _hook_module_type
    from apm_cli.security.trust_fingerprint import hook_file_fingerprint

    plain = _js_hook_package(tmp_path / "a" / "pkg", "module")
    linked = _js_hook_package(tmp_path / "b" / "pkg", "commonjs")
    target = linked / "meta" / "package.json" if inward else tmp_path / "outside.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"type": "module"}), encoding="utf-8")
    (linked / "package.json").unlink()
    (linked / "package.json").symlink_to(target)

    changed = diff_primitives(
        package_primitive_index(plain, "pkg"), package_primitive_index(linked, "pkg")
    ).changed
    shown = capsys.readouterr()
    warned = [line for line in (shown.out + shown.err).splitlines() if "[!]" in line]
    hooks = linked / ".apm" / "hooks"
    deployed_type = _hook_module_type(linked, hooks)
    same_pin = hook_file_fingerprint(
        plain, plain / ".apm" / "hooks" / "guard.json"
    ) == hook_file_fingerprint(linked, hooks / "guard.json")

    if inward:
        assert (changed, deployed_type, same_pin, warned) == ((), "module", True, [])
    else:
        assert (changed, deployed_type, same_pin) == ((("hook", "guard"),), "commonjs", False)
        assert len(warned) == 1 and "pkg: package.json points outside the package" in warned[0]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
def test_a_fifo_package_json_reads_as_absent_without_blocking(tmp_path: Path) -> None:
    from apm_cli.integration.hook_bundle import _hook_module_type

    package = _js_hook_package(tmp_path / "pkg", "module")
    (package / "package.json").unlink()
    os.mkfifo(package / "package.json")

    assert _hook_module_type(package, package / ".apm" / "hooks") == "commonjs"
    assert ("hook", "guard") in package_primitive_index(package, "pkg")


def test_a_hook_script_under_a_non_ascii_folder_is_indexed(tmp_path: Path) -> None:
    import json

    package = tmp_path / "pkg"
    folder = package / "scripts-\u00fc"
    (package / ".apm" / "hooks").mkdir(parents=True)
    folder.mkdir()
    (folder / "check.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    entry = {"hooks": [{"type": "command", "command": "./scripts-\u00fc/check.sh"}]}
    (package / ".apm" / "hooks" / "guard.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [entry]}}), encoding="utf-8"
    )

    assert ("hook", "guard") in package_primitive_index(package, "pkg")


def test_a_dependency_resolve_kept_is_skipped_without_hashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib
    from types import SimpleNamespace

    from apm_cli.install.helpers import plan_inputs

    modules = tmp_path / "apm_modules"
    path = _package(modules / "owner" / "pkg")
    dependency = SimpleNamespace(
        get_unique_key=lambda: "owner/pkg", get_install_path=lambda _modules: path
    )
    staging = SimpleNamespace(owns_path=lambda _path: False, prior_copy=lambda _path: None)
    ctx = SimpleNamespace(
        apm_modules_dir=modules,
        transaction=SimpleNamespace(resolution=staging),
        scope=None,
        deps_to_install=[dependency],
    )
    from apm_cli.utils.content_hash import compute_package_hash

    # The lock records this very copy: hashing it would prove resolve kept it.
    locked = SimpleNamespace(
        content_hash=compute_package_hash(path, framed=True),
        content_hash_framed=True,
        carried_licenses=(),
        deployed_files=[],
        skill_subset=None,
        skill_paths={},
    )
    lockfile = SimpleNamespace(dependencies={"owner/pkg": locked})
    plan = SimpleNamespace(entries=(SimpleNamespace(dep_key="owner/pkg", action="update"),))
    hashed: list[object] = []
    real_sha256 = hashlib.sha256

    def counted(*args, **kwargs):
        hashed.append(args)
        return real_sha256(*args, **kwargs)

    monkeypatch.setattr(hashlib, "sha256", counted)

    assert plan_inputs._primitive_changes(ctx, lockfile, plan) == {}
    assert hashed == []
