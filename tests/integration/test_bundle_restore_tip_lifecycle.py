"""A frozen refusal over an edited local-bundle file names a step that restores it (#7522).

PROMISE: P-LAW-outcome.printed_remedy_converges -- when ``apm install -g --frozen``
refuses because a file a local bundle deployed was edited, its tip, followed as
printed, restores the locked content: ``apm install -g`` never redeploys a bundle
(it is not a manifest dependency), and APM records no bundle install arguments, so
the tip asks for the install command the user ran for that bundle. It never prints a
placeholder or a command that cannot restore the file (I3: audit --ci says the same).

CELL: OP=install(frozen) SRC=local-bundle PRIM=hooks SCOPE=user TGT=copilot GATE=allow
OWNER: install/local_edits.edited_bundle_clause (frozen tip, audit, drift report).
Policy stays on.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.integration._marketplace_pack_kit import MarketplacePackWorld, output
from tests.integration.test_copilot_home_bundle_hooks_lifecycle import _HOOK_FILE, _user_world

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-outcome.printed_remedy_converges"),
]

_STEP = "rerun the install command you used for that bundle to restore them"


def _user_state(world: MarketplacePackWorld) -> dict[str, bytes]:
    """Every file under HOME (APM_HOME included), by bytes."""
    home = world.isolated.home
    return {
        path.relative_to(home).as_posix(): path.read_bytes()
        for path in sorted(home.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def test_an_edited_bundle_hook_file_names_the_bundle_reinstall_and_converges(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The edited Copilot hook file of a user-scope bundle: --frozen refuses with the
    bundle-reinstall step (main: 'apm install -g', which leaves the file missing);
    audit --ci prints the same step; followed as printed, frozen and audit exit 0
    and a second frozen run changes no byte."""
    world, bundle = _user_world(tmp_path, apm_binary_path)
    world.env.pop("COPILOT_HOME", None)
    cwd = world.isolated.work_root
    world.apm(cwd, "install", "-g", str(bundle))
    hook = world.isolated.home / ".copilot" / _HOOK_FILE
    locked = hook.read_bytes()
    hook.write_bytes(locked.replace(b"{", b'{"note": "mine", ', 1))
    before = _user_state(world)

    refused = world.apm(cwd, "install", "-g", "--frozen", expect=1)

    text = " ".join(output(refused).split())
    assert _user_state(world) == before, text  # the refusal writes nothing
    assert _STEP in text, text
    assert not re.search(r"<\w[\w-]*>", text), text
    assert "run 'apm install -g' to restore" not in text, text
    audit = world.apm(world.isolated.home / ".apm", "audit", "--ci", expect=1)
    assert _STEP in " ".join(output(audit).split()), output(audit)

    # The step as printed: move the edited file aside, rerun the bundle's install.
    hook.rename(hook.with_name(hook.name + ".aside"))
    world.apm(cwd, "install", "-g", str(bundle))

    assert hook.read_bytes() == locked
    world.apm(cwd, "install", "-g", "--frozen")
    world.apm(world.isolated.home / ".apm", "audit", "--ci")
    converged = _user_state(world)
    world.apm(cwd, "install", "-g", "--frozen")
    assert _user_state(world) == converged


def test_an_unresolved_dependency_path_beside_a_bundle_edit_names_both_steps(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7522 review: a frozen refusal with an edited bundle file AND a manifest
    dependency's deployed file it cannot resolve (replaced by a link) names the
    bundle step and the general steps; followed as printed, --frozen exits 0."""
    from tests.integration._marketplace_pack_kit import write

    world, bundle = _user_world(tmp_path, apm_binary_path)
    world.env.pop("COPILOT_HOME", None)
    cwd = world.isolated.work_root
    home = world.isolated.home
    dep = cwd / "dep-pkg"
    write(dep / "apm.yml", "name: dep-pkg\nversion: 1.0.0\n")
    skill_text = "---\nname: dep-skill\ndescription: d\n---\nBody\n"
    write(dep / ".apm" / "skills" / "dep-skill" / "SKILL.md", skill_text)
    manifest = home / ".apm" / "apm.yml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8") + f"dependencies:\n  apm:\n    - {dep}\n",
        encoding="utf-8",
    )
    world.apm(cwd, "install", "-g")
    world.apm(cwd, "install", "-g", str(bundle))
    hook = home / ".copilot" / _HOOK_FILE
    locked = hook.read_bytes()
    hook.write_bytes(locked.replace(b"{", b'{"note": "mine", ', 1))
    skill = home / ".agents" / "skills" / "dep-skill" / "SKILL.md"
    elsewhere = tmp_path / "elsewhere.md"
    elsewhere.write_bytes(skill.read_bytes())
    skill.unlink()
    skill.symlink_to(elsewhere)

    refused = world.apm(cwd, "install", "-g", "--frozen", expect=1)

    text = " ".join(output(refused).split())
    assert ".agents/skills/dep-skill/SKILL.md: unsafe or unresolved deployed path" in text, text
    assert "Move the edited files aside, then run 'apm install -g'" in text, text
    assert _STEP in text, text
    # Both steps as printed: move the files aside, run 'apm install -g', rerun the bundle.
    skill.rename(skill.with_name("SKILL.md.aside"))
    hook.rename(hook.with_name(hook.name + ".aside"))
    world.apm(cwd, "install", "-g")
    world.apm(cwd, "install", "-g", str(bundle))
    assert hook.read_bytes() == locked
    assert not skill.is_symlink() and skill.read_text(encoding="utf-8") == skill_text
    world.apm(cwd, "install", "-g", "--frozen")
