"""Unit contracts for receipt-less skill tree adoption (#3391)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from apm_cli.integration.skill_adoption import (
    adoptable_skill_members,
    adoption_baselines,
    kept_copy_is_stale,
)
from apm_cli.utils.content_hash import compute_file_hash

pytestmark = pytest.mark.component


def _walk(source: Path):
    yield from os.walk(source, followlinks=False)


def _no_ignore(_directory: str, _contents: list[str]) -> list[str]:
    return []


def _no_links(content: str, *_args, **_kwargs) -> tuple[str, int]:
    return content, 0


def _rewrite_links(content: str, *_args, **_kwargs) -> tuple[str, int]:
    rewritten = content.replace("](sibling.md)", "](rendered/sibling.md)")
    return rewritten, int(rewritten != content)


def _tree(tmp_path: Path) -> tuple[Path, Path]:
    source = tmp_path / "source"
    (source / "references").mkdir(parents=True)
    (source / "SKILL.md").write_text("---\nname: s\n---\nSee [x](sibling.md).\n", encoding="ascii")
    (source / "references/guide.md").write_text("Guide.\n", encoding="ascii")
    destination = tmp_path / "deployed/s"
    shutil.copytree(source, destination)
    return source, destination


def _members(source: Path, destination: Path, **overrides) -> frozenset[Path]:
    options = {"walk_source": _walk, "ignore": _no_ignore, "resolve_links": _no_links}
    options.update(overrides)
    return adoptable_skill_members(source, destination, **options)


def test_identical_tree_is_adoptable(tmp_path: Path) -> None:
    source, destination = _tree(tmp_path)
    assert _members(source, destination) == {
        destination / "SKILL.md",
        destination / "references/guide.md",
    }


@pytest.mark.parametrize("change", ["extra", "missing", "edited"])
def test_any_tree_difference_blocks_adoption(tmp_path: Path, change: str) -> None:
    source, destination = _tree(tmp_path)
    if change == "extra":
        (destination / "retired.md").write_text("Old.\n", encoding="ascii")
    elif change == "missing":
        (destination / "references/guide.md").unlink()
    else:
        (destination / "references/guide.md").write_text("Edited.\n", encoding="ascii")
    assert _members(source, destination) == frozenset()


def test_ignored_source_members_are_not_expected(tmp_path: Path) -> None:
    source, destination = _tree(tmp_path)
    (source / "apm.yml").write_text("name: s\n", encoding="ascii")

    def ignore(_directory: str, contents: list[str]) -> list[str]:
        return [name for name in contents if name == "apm.yml"]

    assert destination / "SKILL.md" in _members(source, destination, ignore=ignore)


@pytest.mark.windows_compat
def test_comparison_uses_rendered_markdown(tmp_path: Path) -> None:
    source, destination = _tree(tmp_path)
    assert _members(source, destination, resolve_links=_rewrite_links) == frozenset()
    # Rendered members are deployed LF-only (write_text_lf); write_text would emit CRLF on Windows.
    (destination / "SKILL.md").write_bytes(b"---\nname: s\n---\nSee [x](rendered/sibling.md).\n")
    assert destination / "SKILL.md" in _members(source, destination, resolve_links=_rewrite_links)


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_destination_symlink_blocks_adoption(tmp_path: Path) -> None:
    source, destination = _tree(tmp_path)
    (destination / "references/guide.md").unlink()
    (destination / "references/guide.md").symlink_to(source / "references/guide.md")
    assert _members(source, destination) == frozenset()


@pytest.mark.parametrize(
    ("anchor_on_disk", "adoptable"),
    [("receipted", True), ("render", True), ("neither", False)],
)
def test_member_matches_its_own_trusted_receipt_or_the_render(
    tmp_path: Path, anchor_on_disk: str, adoptable: bool
) -> None:
    """#4230 R5: a receipted edit plus a git-restored sibling still form one APM tree."""
    source, destination = _tree(tmp_path)
    anchor = destination / "SKILL.md"
    (source / "SKILL.md").write_text("---\nname: s\n---\nEdited source.\n", encoding="ascii")
    receipted = anchor.read_bytes() if anchor_on_disk == "receipted" else b"Earlier write.\n"
    if anchor_on_disk == "render":
        anchor.write_bytes((source / "SKILL.md").read_bytes())
    elif anchor_on_disk == "neither":
        anchor.write_bytes(b"User edit.\n")
    witness = tmp_path / "receipted.md"
    witness.write_bytes(receipted)
    receipt = compute_file_hash(witness)

    def trusted(path: Path) -> str | None:
        return receipt if path == anchor else None

    on_disk = anchor.read_bytes()
    members = _members(source, destination, trusted=trusted)
    assert bool(members) is adoptable
    assert anchor.read_bytes() == on_disk


def test_missing_destination_is_not_adoptable(tmp_path: Path) -> None:
    source, destination = _tree(tmp_path)
    shutil.rmtree(destination)
    assert _members(source, destination) == frozenset()


def test_baselines_require_every_member_to_be_claimed(tmp_path: Path) -> None:
    source, destination = _tree(tmp_path)
    options = {"walk_source": _walk, "ignore": _no_ignore, "resolve_links": _no_links}
    anchor = destination / "SKILL.md"
    assert (
        adoption_baselines(source, destination, owned=lambda path: path == anchor, **options) == {}
    )
    baselines = adoption_baselines(source, destination, owned=lambda _path: True, **options)
    assert baselines == {path: compute_file_hash(path) for path in _members(source, destination)}


def _locked_update(tmp_path: Path, old_body: bytes = b"v1\n", new_body: bytes = b"v2\n"):
    """Return an integrator, plan and paths for a v1 -> v2 skill update (#3625)."""
    from types import SimpleNamespace

    from apm_cli.install.deployable_source_plan import DeployableSourcePlan
    from apm_cli.integration.skill_adoption import LockedSkillSources
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.models.apm_package import APMPackage, PackageInfo, PackageType

    def package(name: str, body: bytes, *extra: str) -> PackageInfo:
        root = tmp_path / name
        skill = root / ".apm/skills/alpha"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_bytes(b"---\nname: alpha\n---\n" + body)
        (root / "docs").mkdir()
        (root / "docs/guide.md").write_bytes(b"Guide.\n")
        for file_name in extra:
            (skill / file_name).write_bytes(b"Added.\n")
        return PackageInfo(
            package=APMPackage(name="pkg", version="1.0.0", package_path=root),
            install_path=root.resolve(),
            package_type=PackageType.APM_PACKAGE,
        )

    new = package("new", new_body, "added.md")
    old = package("old", old_body)
    destination = tmp_path / "deployed/alpha"
    shutil.copytree(old.install_path / ".apm/skills/alpha", destination)
    targets = [KNOWN_TARGETS["copilot"]]
    plan = DeployableSourcePlan.create(
        new, targets, skill_subset=None, hooks_approved=False, canvas_approved=False, skip_bin=True
    )
    fetched: list[str] = []

    def fetch(owner: str, _scratch: Path) -> PackageInfo:
        fetched.append(owner)
        return old

    integrator = SkillIntegrator()
    integrator._materialization_session = SimpleNamespace(
        baseline=lambda _path, _targets: None,
        receipt_held=lambda _path: False,
        locked_sources=LockedSkillSources(fetch),
    )
    return SimpleNamespace(
        new=new,
        integrator=integrator,
        plan=plan,
        targets=targets,
        source=new.install_path / ".apm/skills/alpha",
        destination=destination,
        fetched=fetched,
    )


def _locked_baselines(update, **overrides) -> dict[Path, str]:
    from apm_cli.integration.skill_adoption import skill_tree_baselines
    from apm_cli.integration.skill_integrator import _build_deployable_copy_ignore

    options = {
        "ignore": _build_deployable_copy_ignore(skip_bin=True, source_plan=update.plan),
        "owned": lambda _path: True,
        "force": False,
        "plan": update.plan,
        "owner": "org/pkg",
        "targets": update.targets,
    }
    options.update(overrides)
    return skill_tree_baselines(update.integrator, update.source, update.destination, **options)


@pytest.mark.windows_compat
def test_update_adopts_tree_identical_to_locked_version(tmp_path: Path) -> None:
    update = _locked_update(tmp_path)
    baselines = _locked_baselines(update)
    anchor = update.destination / "SKILL.md"
    assert baselines == {anchor: compute_file_hash(anchor)}
    assert _locked_baselines(update) == baselines
    assert update.fetched == ["org/pkg"]


@pytest.mark.windows_compat
@pytest.mark.parametrize("change", ["edited", "extra", "unclaimed", "receipt", "force"])
def test_update_never_adopts_a_differing_or_owned_elsewhere_tree(
    tmp_path: Path, change: str
) -> None:
    update = _locked_update(tmp_path)
    overrides: dict = {}
    if change == "edited":
        (update.destination / "SKILL.md").write_bytes(b"Local edits.\n")
    elif change == "extra":
        (update.destination / "personal.md").write_bytes(b"Mine.\n")
    elif change == "unclaimed":
        overrides["owned"] = lambda _path: False
    elif change == "receipt":
        # Files that all still hold their receipted bytes need no adoption.
        update.integrator._materialization_session.receipt_held = lambda _path: True
    else:
        overrides["force"] = True
    assert _locked_baselines(update, **overrides) == {}


@pytest.mark.windows_compat
def test_update_without_locked_source_keeps_refusal(tmp_path: Path) -> None:
    from apm_cli.integration.skill_adoption import LockedSkillSources

    update = _locked_update(tmp_path)

    def unavailable(_owner: str, _scratch: Path):
        raise RuntimeError("locked commit no longer reachable")

    update.integrator._materialization_session.locked_sources = LockedSkillSources(unavailable)
    assert _locked_baselines(update) == {}
    update.integrator._materialization_session.locked_sources = None
    assert _locked_baselines(update) == {}


def test_locked_sources_close_removes_private_scratch(tmp_path: Path) -> None:
    from apm_cli.integration.skill_adoption import LockedSkillSources

    update = _locked_update(tmp_path)
    scratch: list[Path] = []

    def record(_owner: str, destination: Path):
        scratch.append(destination.parent)

    sources = LockedSkillSources(record)
    assert sources.plan("org/pkg", update.plan, update.targets) is None
    assert scratch and scratch[0].is_dir()
    sources.close()
    assert not scratch[0].exists()


@pytest.mark.windows_compat
def test_locked_links_render_into_the_current_deployment_frame(tmp_path: Path) -> None:
    """Links to package assets outside the skill render like the earlier deployment."""
    link = b"See [guide](../../../docs/guide.md).\n"
    update = _locked_update(tmp_path, old_body=link, new_body=b"v2\n" + link)
    project = tmp_path / "project"
    project.mkdir()
    update.integrator.init_link_resolver(update.new, project)
    anchor = update.destination / "SKILL.md"
    rendered, count = update.integrator.resolve_links(
        anchor.read_text(encoding="utf-8"),
        update.source / "SKILL.md",
        anchor,
        preserved_source_root=update.source,
    )
    assert count == 1
    anchor.write_bytes(rendered.encode("utf-8"))
    assert _locked_baselines(update) == {anchor: compute_file_hash(anchor)}


def test_locked_sources_skip_the_download_when_installing_the_locked_commit(
    tmp_path: Path,
) -> None:
    from apm_cli.integration.skill_adoption import LockedSkillSources

    update = _locked_update(tmp_path)
    fetched: list[str] = []
    locked = "a" * 40

    def fetch(owner: str, _scratch: Path):
        fetched.append(owner)

    sources = LockedSkillSources(fetch, lambda _owner: locked)
    assert sources.plan("org/pkg", update.plan, update.targets, locked) is None
    assert fetched == []
    sources = LockedSkillSources(fetch, lambda _owner: locked)
    sources.plan("org/pkg", update.plan, update.targets, "b" * 40)
    assert fetched == ["org/pkg"]
    sources.close()


@pytest.mark.windows_compat
def test_receipt_from_another_checkout_falls_through_to_the_render(tmp_path: Path) -> None:
    """#4229: a receipt the file no longer holds never blocks a render match."""
    update = _locked_update(tmp_path)
    anchor = update.destination / "SKILL.md"
    update.integrator._materialization_session.baseline = lambda _path, _targets: (
        "sha256:" + "b" * 64
    )
    on_disk = anchor.read_bytes()
    assert _locked_baselines(update) == {anchor: compute_file_hash(anchor)}
    assert anchor.read_bytes() == on_disk


def _depth_links(content: str, _source: Path, target: Path, **_kwargs) -> tuple[str, int]:
    """Render a destination-relative link, as the skill link resolver does."""
    rendered = content.replace("](sibling.md)", f"]({'../' * len(target.parts)}sibling.md)")
    return rendered, int(rendered != content)


def _stale(source: Path, destination: Path, recorded=(), **overrides) -> bool:
    options = {"walk_source": _walk, "ignore": _no_ignore, "resolve_links": _no_links}
    options.update(overrides)
    return kept_copy_is_stale(source, destination, recorded=recorded, **options)


def test_kept_copy_is_rendered_for_its_own_destination(tmp_path: Path) -> None:
    """#4692: a current copy at another depth is not stale; another root's bytes are."""
    source, destination = _tree(tmp_path)
    deep = tmp_path / "deeper/root/s"
    shutil.copytree(destination, deep)
    for copy in (destination, deep):
        rendered, _ = _depth_links(
            (source / "SKILL.md").read_text(encoding="ascii"), source, copy / "SKILL.md"
        )
        (copy / "SKILL.md").write_bytes(rendered.encode("ascii"))
    assert not _stale(source, deep, resolve_links=_depth_links)
    shallow = (destination / "SKILL.md").read_bytes()
    (deep / "SKILL.md").write_bytes(shallow)
    assert _stale(source, deep, resolve_links=_depth_links)
    # The probe is read-only: the kept copy keeps its bytes.
    assert (deep / "SKILL.md").read_bytes() == shallow


def test_kept_copy_missing_an_added_member_is_stale(tmp_path: Path) -> None:
    source, destination = _tree(tmp_path)
    assert not _stale(source, destination)
    (source / "references/new.md").write_text("New.\n", encoding="ascii")
    assert _stale(source, destination)
    assert not (destination / "references/new.md").exists()


def test_kept_copy_with_a_dropped_recorded_member_is_stale(tmp_path: Path) -> None:
    source, destination = _tree(tmp_path)
    user_file = destination / "notes.md"
    user_file.write_text("Mine.\n", encoding="ascii")
    assert not _stale(source, destination)
    assert _stale(source, destination, recorded=[user_file])
    assert user_file.read_text(encoding="ascii") == "Mine.\n"


@pytest.mark.parametrize(
    ("name", "text", "rewritten"),
    [
        ("LICENSE.md", "Copyright. See [x](sibling.md).\n", False),
        ("SKILL.md", "---\nname: s\n---\nSee [x](sibling.md).\n", True),
        ("notes.txt", "See [x](sibling.md).\n", False),
    ],
    ids=["license-byte-copy", "skill-rendered", "non-markdown"],
)
def test_the_preflight_plans_the_bytes_the_deployer_writes(
    tmp_path: Path, name: str, text: str, rewritten: bool
) -> None:
    """#6607 Copilot (skill_preflight:390): a kept edit's lock row records the bytes
    the preflight plans; a clean install deploys the deployer's render, which leaves
    licence files byte-identical (#3556). The two must agree, or --frozen fails."""
    from types import SimpleNamespace

    from apm_cli.integration.skill_adoption import _expected_bytes
    from apm_cli.integration.skill_preflight import _planned_bytes

    source_root = tmp_path / "source"
    source_root.mkdir()
    source = source_root / name
    source.write_bytes(text.encode("ascii"))
    target = tmp_path / "deployed" / "s" / name
    integrator = SimpleNamespace(link_resolver=None, _link_scope=None, resolve_links=_rewrite_links)

    planned = _planned_bytes(integrator, (None, None), source, target, source_root)

    assert planned == _expected_bytes(_rewrite_links, source, target, source_root)
    assert (planned == source.read_bytes()) is not rewritten, planned
    assert (b"rendered/sibling.md" in planned) is rewritten, planned
