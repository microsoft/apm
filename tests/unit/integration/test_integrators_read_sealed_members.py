"""Prompt, instruction and agent deploys read a sealed image's verified bytes.

A local package image kept this command (#5838, #6704) is sealed with the digests
its keep verified. Every deploy reader goes through the seal, so a member edited
after the keep is refused (nothing deployed under the stale digest) and is never
read straight from the disk.
"""

from __future__ import annotations

import hashlib
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-integrity.deployed_bytes_verified"),
]

_ORIGINAL = "---\ndescription: kept\n---\nUse the kept text.\n"


@pytest.fixture(autouse=True)
def _one_command():
    from apm_cli.core.invocation_memo import invocation_scope

    with invocation_scope():
        yield


def _copy_prompt(source: Path, target: Path) -> None:
    from apm_cli.integration.prompt_integrator import PromptIntegrator

    PromptIntegrator().copy_prompt(source, target)


def _copy_instruction(source: Path, target: Path) -> None:
    from apm_cli.integration.instruction_integrator import InstructionIntegrator

    InstructionIntegrator().copy_instruction(source, target)


def _copy_agent(source: Path, target: Path) -> None:
    from apm_cli.integration.agent_integrator import AgentIntegrator

    AgentIntegrator().copy_agent(source, target)


_READERS: dict[str, tuple[str, Callable[[Path, Path], None]]] = {
    "prompt": (".apm/prompts/p.prompt.md", _copy_prompt),
    "instruction": (".apm/instructions/i.instructions.md", _copy_instruction),
    "agent": (".apm/agents/a.agent.md", _copy_agent),
}


@pytest.mark.parametrize("kind", sorted(_READERS))
def test_a_member_edited_after_the_seal_is_refused_and_nothing_deploys(
    tmp_path: Path, kind: str
) -> None:
    from apm_cli.utils.sealed_files import SealedImageChangedError, seal_image

    rel, deploy = _READERS[kind]
    image = tmp_path / "apm_modules" / "_local" / "kit"
    member = image / rel
    member.parent.mkdir(parents=True)
    member.write_text(_ORIGINAL, encoding="utf-8")
    seal_image(
        image,
        {},
        {rel: hashlib.sha256(member.read_bytes()).hexdigest()},
        owner="kit",
    )
    member.write_text(_ORIGINAL + "Injected after the keep.\n", encoding="utf-8")
    target = tmp_path / "deployed" / member.name

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        deploy(member, target)
    assert not target.exists()


@pytest.mark.parametrize("kind", sorted(_READERS))
def test_an_unchanged_sealed_member_deploys_its_verified_text(tmp_path: Path, kind: str) -> None:
    from apm_cli.utils.sealed_files import seal_image

    rel, deploy = _READERS[kind]
    image = tmp_path / "apm_modules" / "_local" / "kit"
    member = image / rel
    member.parent.mkdir(parents=True)
    member.write_text(_ORIGINAL, encoding="utf-8")
    seal_image(
        image,
        {},
        {rel: hashlib.sha256(member.read_bytes()).hexdigest()},
        owner="kit",
    )
    target = tmp_path / "deployed" / member.name
    target.parent.mkdir(parents=True)

    deploy(member, target)
    assert "Use the kept text." in target.read_text(encoding="utf-8")


def _sealed(tmp_path: Path, rel: str, text: str) -> Path:
    from apm_cli.utils.sealed_files import seal_image

    image = tmp_path / "apm_modules" / "_local" / "kit"
    member = image / rel
    member.parent.mkdir(parents=True)
    member.write_bytes(text.encode("utf-8"))  # exact bytes: no CRLF translation on Windows
    seal_image(image, {}, {rel: hashlib.sha256(member.read_bytes()).hexdigest()}, owner="kit")
    return member


def test_command_and_workflow_front_matter_is_read_from_the_seal(tmp_path: Path) -> None:
    """Commands and Copilot App workflows parse their source with load_frontmatter."""
    from apm_cli.utils.sealed_files import SealedImageChangedError
    from apm_cli.utils.yaml_io import load_frontmatter

    member = _sealed(tmp_path, ".apm/prompts/c.prompt.md", _ORIGINAL)
    plain = tmp_path / "plain" / member.name
    plain.parent.mkdir()
    plain.write_text(_ORIGINAL, encoding="utf-8")
    sealed_post, plain_post = load_frontmatter(str(member)), load_frontmatter(str(plain))
    # Same as the unsealed read, whatever its newline policy.
    assert (sealed_post.metadata, sealed_post.content) == (plain_post.metadata, plain_post.content)
    member.write_text(_ORIGINAL.replace("kept", "edited"), encoding="utf-8")

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        load_frontmatter(str(member))
    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        load_frontmatter(member)


def test_a_hook_file_edited_after_the_seal_is_refused(tmp_path: Path) -> None:
    import logging

    from apm_cli.integration.hook_source_selection import _parse_hook_json
    from apm_cli.utils.sealed_files import SealedImageChangedError

    member = _sealed(tmp_path, ".apm/hooks/h.json", '{"hooks": {}}')
    logger = logging.getLogger(__name__)
    assert _parse_hook_json(member, logger=logger) == {"hooks": {}}
    member.write_text('{"hooks": {"PreToolUse": []}}', encoding="utf-8")

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        _parse_hook_json(member, logger=logger)


def test_a_canvas_copied_from_an_edited_member_is_refused(tmp_path: Path) -> None:
    """Canvas deploys copy with write_seam.copyfile."""
    from apm_cli.integration import write_seam
    from apm_cli.utils.sealed_files import SealedImageChangedError

    member = _sealed(tmp_path, ".apm/canvas/c.html", "<p>kept</p>\n")
    kept = tmp_path / "deployed" / "kept.html"
    kept.parent.mkdir(parents=True)
    write_seam.copyfile(member, kept)
    assert kept.read_text(encoding="utf-8") == "<p>kept</p>\n"
    member.write_text("<p>edited</p>\n", encoding="utf-8")
    target = tmp_path / "deployed" / "c.html"

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        write_seam.copyfile(member, target)
    assert not target.exists()


def test_a_sealed_prompt_edited_to_match_a_local_target_is_refused_not_adopted(
    tmp_path: Path,
) -> None:
    """The adoption check compares the source with an existing target: it must read
    the sealed member's verified bytes, so a member edited after the keep to equal a
    locally edited target is refused, never adopted under the earlier digest."""
    from datetime import datetime

    from apm_cli.integration.prompt_integrator import PromptIntegrator
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.models.apm_package import (
        APMPackage,
        GitReferenceType,
        PackageInfo,
        ResolvedReference,
    )
    from apm_cli.utils.sealed_files import SealedImageChangedError

    member = _sealed(tmp_path, ".apm/prompts/sample.prompt.md", _ORIGINAL)
    image = member.parents[2]
    edited = _ORIGINAL.replace("kept", "locally edited")
    target = tmp_path / ".github" / "prompts" / "sample.prompt.md"
    target.parent.mkdir(parents=True)
    target.write_text(edited, encoding="utf-8")
    member.write_text(edited, encoding="utf-8")
    package = APMPackage(name="kit", version="1.0.0", package_path=image, source="./kit")
    info = PackageInfo(
        package=package,
        install_path=image,
        resolved_reference=ResolvedReference(
            original_ref="main",
            ref_type=GitReferenceType.BRANCH,
            resolved_commit="abc123",
            ref_name="main",
        ),
        installed_at=datetime.now().isoformat(),
    )

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        PromptIntegrator().integrate_prompts_for_target(
            KNOWN_TARGETS["copilot"], info, tmp_path, force=False, managed_files=None
        )
    assert target.read_text(encoding="utf-8") == edited


def test_a_sealed_agent_turned_invalid_utf8_is_refused_not_skipped(tmp_path: Path) -> None:
    """Agent discovery classifies each source by reading it: a sealed agent edited
    after the keep (here into invalid UTF-8) must raise the sealed-image refusal,
    never be skipped with a warning so the install omits it under the kept digest."""
    from datetime import datetime

    from apm_cli.integration.agent_integrator import AgentIntegrator
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.models.apm_package import (
        APMPackage,
        GitReferenceType,
        PackageInfo,
        ResolvedReference,
    )
    from apm_cli.utils.sealed_files import SealedImageChangedError

    member = _sealed(tmp_path, ".apm/agents/a.agent.md", _ORIGINAL)
    image = member.parents[2]
    member.write_bytes(b"---\ndescription: x\n---\n\xff\xfe not utf-8\n")
    package = APMPackage(name="kit", version="1.0.0", package_path=image, source="./kit")
    info = PackageInfo(
        package=package,
        install_path=image,
        resolved_reference=ResolvedReference(
            original_ref="main",
            ref_type=GitReferenceType.BRANCH,
            resolved_commit="abc123",
            ref_name="main",
        ),
        installed_at=datetime.now().isoformat(),
    )

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        AgentIntegrator().integrate_agents_for_target(
            KNOWN_TARGETS["copilot"], info, tmp_path, force=False, managed_files=None
        )


def test_a_plugin_file_edited_to_match_its_target_is_refused_not_skipped(tmp_path: Path) -> None:
    """The hash gate that skips an identical plugin file compares the sealed
    member's verified bytes, so an edit made to equal the deployed target is
    refused, never skipped under the kept digest."""
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.utils.sealed_files import SealedImageChangedError

    member = _sealed(tmp_path, "skills/a/SKILL.md", _ORIGINAL)
    edited = _ORIGINAL.replace("kept", "edited")
    member.write_text(edited, encoding="utf-8")
    target = tmp_path / ".claude" / "skills" / "a" / "SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_text(edited, encoding="utf-8")

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        SkillIntegrator()._copy_plugin_file(
            member, target, force=False, make_executable=False, logger=None, rel_label="a"
        )
    assert target.read_text(encoding="utf-8") == edited


def test_a_skills_config_edited_after_the_seal_is_refused_not_ignored(tmp_path: Path) -> None:
    """Discovery reads a package's skills config to choose what deploys: a sealed
    config edited after the keep is refused, never read raw or warned past."""
    from apm_cli.integration.skill_discovery import discover_skills
    from apm_cli.utils.sealed_files import SealedImageChangedError

    member = _sealed(tmp_path, "skills.sh.json", '{"paths": ["skills"]}')
    member.write_text('{"paths": ["elsewhere"]}', encoding="utf-8")

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        discover_skills(member.parent)


def test_a_skill_front_matter_edited_after_the_seal_is_refused_at_selection(
    tmp_path: Path,
) -> None:
    """Discovery reads SKILL.md's front matter to name and select the skill."""
    from apm_cli.integration.skill_discovery import read_frontmatter_prefix
    from apm_cli.utils.sealed_files import SealedImageChangedError

    member = _sealed(tmp_path, "skills/a/SKILL.md", "---\nname: a\n---\nbody\n")
    assert read_frontmatter_prefix(member, 4096) == "---\nname: a\n---\n"
    member.write_text("---\nname: b\n---\nbody\n", encoding="utf-8")

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        read_frontmatter_prefix(member, 4096)


def test_two_skill_folders_are_compared_in_their_sealed_bytes(tmp_path: Path) -> None:
    """Discovery dedupes two folders of one package only when their bytes match: a
    member edited to equal its twin is refused, never deduped under the kept digest."""
    from apm_cli.integration.skill_discovery import _same_bytes
    from apm_cli.utils.sealed_files import SealedImageChangedError, seal_image

    image = tmp_path / "apm_modules" / "_local" / "kit"
    first, second = image / "a" / "SKILL.md", image / "b" / "SKILL.md"
    for path, data in ((first, b"one\n"), (second, b"two\n")):
        path.parent.mkdir(parents=True)
        path.write_bytes(data)
    digests = {
        rel: hashlib.sha256((image / rel).read_bytes()).hexdigest()
        for rel in ("a/SKILL.md", "b/SKILL.md")
    }
    seal_image(image, {}, digests, owner="kit")
    second.write_bytes(b"one\n")

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        _same_bytes(first, second, 4)


def test_the_drift_replay_reads_a_kept_member_in_its_sealed_bytes(tmp_path: Path) -> None:
    from apm_cli.install.drift_records import _plain_bytes
    from apm_cli.utils.sealed_files import SealedImageChangedError

    member = _sealed(tmp_path, ".apm/prompts/p.prompt.md", _ORIGINAL)
    image = member.parents[2]
    assert _plain_bytes(member, image) == _ORIGINAL.encode()
    member.write_text(_ORIGINAL.replace("kept", "edited"), encoding="utf-8")

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        _plain_bytes(member, image)


@pytest.mark.parametrize("layout", ["skills/a/SKILL.md", ".apm/skills/a/SKILL.md"])
def test_an_edited_sealed_skill_is_refused_by_discovery_and_selection_not_skipped(
    tmp_path: Path, layout: str
) -> None:
    """Discovery and APM-layout selection tolerate an unreadable SKILL.md: the
    sealed-image refusal must pass through, never skip the skill or drop its name."""
    from apm_cli.integration.skill_discovery import discover_skills
    from apm_cli.integration.skill_selection import _apm_layout_skills
    from apm_cli.utils.sealed_files import SealedImageChangedError

    member = _sealed(tmp_path, layout, "---\nname: a\ndescription: kept\n---\nbody\n")
    image = tmp_path / "apm_modules" / "_local" / "kit"
    member.write_text("---\nname: b\ndescription: kept\n---\nbody\n", encoding="utf-8")

    read = discover_skills if layout.startswith("skills/") else _apm_layout_skills
    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        read(image)


def test_a_skills_config_edited_past_the_size_limit_is_refused_not_ignored(
    tmp_path: Path,
) -> None:
    """The size guard must not answer before the seal does: an oversized edit of a
    sealed config is refused, never ignored so its skill paths silently drop."""
    from apm_cli.integration.skill_discovery import DEFAULT_LIMITS, discover_skills
    from apm_cli.utils.sealed_files import SealedImageChangedError

    member = _sealed(tmp_path, "skills.sh.json", '{"paths": ["skills"]}')
    padding = " " * (DEFAULT_LIMITS.max_config_bytes + 1)
    member.write_text('{"paths": ["elsewhere"]}' + padding, encoding="utf-8")

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        discover_skills(member.parent)


_SKILL = b"---\nname: x\ndescription: custom\n---\nbody\n"
_CONFIG = '{"paths": ["custom"]}'
# One row per encoding or shape a sealed read could take differently from the plain
# read. A new parity bug is a new row here, never a new test.
_TWIN_CORPUS = {
    "plain": {"skills.sh.json": _CONFIG.encode()},
    "utf8-bom-config": {"skills.sh.json": b"\xef\xbb\xbf" + _CONFIG.encode()},
    "utf16-config": {"skills.sh.json": _CONFIG.encode("utf-16")},
    "invalid-utf8-config": {"skills.sh.json": b'{"paths": ["\xff"]}'},
    "oversized-config": {"skills.sh.json": _CONFIG.encode() + b" " * (64 * 1024 + 1)},
    "empty-config": {"skills.sh.json": b""},
    "crlf-config": {"skills.sh.json": b'{\r\n"paths": ["custom"]\r\n}\r\n'},
    "crlf-skill": {"custom/x/SKILL.md": _SKILL.replace(b"\n", b"\r\n")},
    "utf8-bom-skill": {"custom/x/SKILL.md": b"\xef\xbb\xbf" + _SKILL},
    "invalid-utf8-skill": {"custom/x/SKILL.md": _SKILL.replace(b"body", b"\xff\xfe")},
}


def _outcome(read, path: Path):
    try:
        return ("ok", read(path))
    except Exception as exc:  # the refusal or error class is part of the contract
        return ("error", type(exc).__name__)


@pytest.mark.parametrize("row", sorted(_TWIN_CORPUS))
def test_a_sealed_tree_reads_exactly_as_its_unsealed_twin(tmp_path: Path, row: str) -> None:
    """Class oracle: a kept (sealed) image and the plain bytes it was copied from give
    identical discovery results, warnings and deploy-read bytes, for every row."""
    from apm_cli.integration.skill_discovery import discover_skills, read_frontmatter_prefix
    from apm_cli.utils.sealed_files import seal_image
    from apm_cli.utils.sealed_probe import read_package_bytes, read_package_text

    files = {"custom/x/SKILL.md": _SKILL, **_TWIN_CORPUS[row]}
    roots = []
    for base in ("apm_modules/_local/kit", "plain/kit"):
        root = tmp_path / base
        for rel, data in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes(data)
        roots.append(root)
    seal_image(
        roots[0], {}, {rel: hashlib.sha256(d).hexdigest() for rel, d in files.items()}, owner="kit"
    )

    def observed(root: Path):
        found = discover_skills(root)
        reads = {
            rel: (
                _outcome(read_package_bytes, root / rel),
                _outcome(read_package_text, root / rel),
                _outcome(lambda p: read_frontmatter_prefix(p, 4096), root / rel),
            )
            for rel in sorted(files)
        }
        text = repr((found.subpaths(), found.warnings, found.skipped, reads))
        return text.replace(str(root), "<root>")

    assert observed(roots[0]) == observed(roots[1])


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows-only")
def test_a_sealed_folder_swapped_for_a_junction_is_refused(tmp_path: Path) -> None:
    """A junction is a link the listing's is_symlink misses: a sealed folder swapped
    for one is refused by the presence proof, never walked through."""
    import _winapi  # type: ignore[import-not-found]

    from apm_cli.install.deployable_source_plan import _require_sealed_members_present
    from apm_cli.utils.sealed_files import SealedImageChangedError

    member = _sealed(tmp_path, "docs/notes.md", "kept\n")
    image = member.parents[1]
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "notes.md").write_bytes(b"kept\n")
    shutil.rmtree(image / "docs")
    _winapi.CreateJunction(str(elsewhere), str(image / "docs"))

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        _require_sealed_members_present(image, [], image)


@pytest.mark.skipif(sys.platform == "win32", reason="creating links needs privileges on Windows")
def test_a_kept_root_swapped_for_a_link_to_another_sealed_image_is_refused(
    tmp_path: Path,
) -> None:
    """Image A swapped for a link to sealed image B resolves to a sealed folder, but
    not A's seal: the plan refuses rather than deploy B's bytes under A's digest."""
    from apm_cli.install.deployable_source_plan import _require_sealed_members_present
    from apm_cli.utils.sealed_files import SealedImageChangedError, seal_image

    modules = tmp_path / "apm_modules" / "_local"
    for name in ("a", "b"):
        member = modules / name / "skills" / "x" / "SKILL.md"
        member.parent.mkdir(parents=True)
        member.write_bytes(f"---\nname: x\ndescription: {name}\n---\n".encode())
        digest = hashlib.sha256(member.read_bytes()).hexdigest()
        seal_image(modules / name, {}, {"skills/x/SKILL.md": digest}, owner=name)
    shutil.rmtree(modules / "a")
    (modules / "a").symlink_to(modules / "b", target_is_directory=True)

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        _require_sealed_members_present((modules / "a").resolve(), [], modules / "a")


def _sealed_tree(tmp_path: Path, files: dict[str, bytes]) -> Path:
    from apm_cli.utils.sealed_files import seal_image

    image = tmp_path / "apm_modules" / "_local" / "kit"
    for rel, data in files.items():
        (image / rel).parent.mkdir(parents=True, exist_ok=True)
        (image / rel).write_bytes(data)
    digests = {rel: hashlib.sha256(data).hexdigest() for rel, data in files.items()}
    seal_image(image, {}, digests, owner="kit")
    return image


_PRESENCE_TREE = {
    "skills/x/SKILL.md": b"---\nname: x\ndescription: x\n---\n",
    "docs/a.md": b"a\n",
    "docs/deep/b.md": b"b\n",
}


_FOLDERS = ("", "docs", "docs/deep", "skills", "skills/x")


def _age_past_the_racy_window(image: Path) -> None:
    """Sleep until every folder's stamp is older than its racy window."""
    import os
    import time

    from apm_cli.utils.stat_token import clock_is_host, racy_window_ns, stamp_of

    host = clock_is_host(image)
    window = max(
        racy_window_ns(stamp_of(os.lstat(image / f if f else image)), host_clock=host)
        for f in _FOLDERS
    )
    time.sleep(window / 1e9 + 0.05)


def _count_folder_io(monkeypatch: pytest.MonkeyPatch, image: Path) -> dict[str, list[str]]:
    import os

    folders = {
        os.fspath(image.resolve() / f) if f else os.fspath(image.resolve()) for f in _FOLDERS
    }
    seen: dict[str, list[str]] = {"scandir": [], "lstat": []}
    real = {"scandir": os.scandir, "lstat": os.lstat}

    def spy(name):
        def call(path, *args, **kwargs):
            if os.fspath(path) in folders:
                seen[name].append(os.fspath(path))
            return real[name](path, *args, **kwargs)

        return call

    monkeypatch.setattr(os, "scandir", spy("scandir"))
    monkeypatch.setattr(os, "lstat", spy("lstat"))
    return seen


_TRUSTS_STAMPS = pytest.mark.skipif(
    sys.platform == "win32", reason="Windows ctime is creation time: no stamp is trusted"
)


@_TRUSTS_STAMPS
def test_plan_builds_of_an_unchanged_sealed_image_list_each_folder_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A package's deploy plan is built at several sites: each folder of an unchanged
    sealed image is listed once per install and stat'ed once per build."""
    from apm_cli.install.deployable_source_plan import _require_sealed_members_present

    image = _sealed_tree(tmp_path, _PRESENCE_TREE)
    _age_past_the_racy_window(image)
    root = image.resolve()  # resolving lstats the root: before the spy
    seen = _count_folder_io(monkeypatch, image)
    for _build in range(2):
        _require_sealed_members_present(root, [], image)

    assert len(seen["scandir"]) == 5 and len(set(seen["scandir"])) == 5, seen
    assert len(seen["lstat"]) == 10 and len(set(seen["lstat"])) == 5, seen


def test_a_member_removed_between_plan_builds_is_refused(tmp_path: Path) -> None:
    """Not an APM write: a member deleted between two builds moves its folder's stamp,
    so the cached listing is not reused and the plan refuses. It holds on every
    platform: where no stamp is trusted (Windows) every build lists again."""
    from apm_cli.install.deployable_source_plan import _require_sealed_members_present
    from apm_cli.utils.sealed_files import SealedImageChangedError

    image = _sealed_tree(tmp_path, _PRESENCE_TREE)
    _age_past_the_racy_window(image)
    _require_sealed_members_present(image.resolve(), [], image)
    (image / "docs" / "a.md").unlink()

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        _require_sealed_members_present(image.resolve(), [], image)


def test_a_racy_folder_stamp_is_listed_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder written inside its racy window is never vouched for by an earlier
    listing: each build lists it again."""
    import os
    import time

    from apm_cli.install.deployable_source_plan import _require_sealed_members_present
    from apm_cli.utils.stat_token import stamp_of, written_at

    image = _sealed_tree(tmp_path, _PRESENCE_TREE)
    root = image.resolve()  # resolving lstats the root: before the spy
    # Freeze the clock at the folders' newest write: every listing is then taken
    # inside its racy window, however long the scheduler pauses.
    newest = max(written_at(stamp_of(os.lstat(root / f if f else root))) for f in _FOLDERS)
    monkeypatch.setattr(time, "time_ns", lambda: newest)
    seen = _count_folder_io(monkeypatch, image)
    for _build in range(2):
        _require_sealed_members_present(root, [], image)

    assert len(seen["scandir"]) == 10, seen


def test_a_member_deleted_after_its_image_is_resealed_is_still_refused(tmp_path: Path) -> None:
    """The shared listings belong to one seal: an APM write reseals the image, so a
    listing taken under the earlier seal never vouches for a member deleted since."""
    from apm_cli.install.deployable_source_plan import _require_sealed_members_present
    from apm_cli.utils.sealed_files import SealedImageChangedError, seal_image

    image = _sealed_tree(tmp_path, _PRESENCE_TREE)
    _require_sealed_members_present(image.resolve(), [], image)
    digests = {rel: hashlib.sha256(data).hexdigest() for rel, data in _PRESENCE_TREE.items()}
    seal_image(image, {}, digests, owner="kit")
    (image / "docs" / "a.md").unlink()

    with pytest.raises(SealedImageChangedError, match=r"nothing was recorded"):
        _require_sealed_members_present(image.resolve(), [], image)
