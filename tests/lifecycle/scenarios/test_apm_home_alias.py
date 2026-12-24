"""A symlinked APM home folder works without extra flags (#7284).

PROMISE: P-OWN-apm-home-alias -- when APM's home folder is reached through a
link (``~/.apm`` a link with ``APM_HOME`` unset, ``APM_HOME`` naming a link,
relative or absolute, or a path through a linked folder), ``apm install`` at
project scope and with ``-g`` exits 0 and writes through the alias, as
``docs/src/content/docs/reference/cli/install.md`` documents ("HOME or
APM_HOME directory symlink aliases work without extra flags"). A link BELOW
the home folder, the lifecycle lock file or the deployment receipts folder,
is still refused, and the tree stays byte-identical.
CELL: OP=install SRC=local PRIM=skill+hook SCOPE=project,user TGT=claude

Every cell runs under an org policy with ``enforcement: block`` and runs each
``apm ...`` command the output tells the user to run.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-INV-I1", "P-INV-I2", "P-INV-I5", "P-INV-I7", "P-LAW-links.scope_policy"),
]

_POLICY = (
    'name: org\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    allow:\n      - claude\n"
)
_HOOK = {
    "hooks": {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo guard"}]}]
    }
}
# Every layout but "none" reaches APM home through a link. On main the links at
# or directly above the home folder refuse every install; "through-linked-folder"
# (the link two levels up) already worked and stays a control, like "none".
_LAYOUTS = (
    "none",
    "home-link",
    "home-relative-link",
    "apm-home-link",
    "apm-home-relative-link",
    "through-linked-folder",
)


def _alias(world: World, layout: str) -> tuple[Path, Path | None]:
    """Move APM home behind *layout*; return (real folder, the alias link or None)."""
    apm_home = world.apm_home
    assert apm_home == world.home / ".apm", apm_home
    if layout == "none":
        return apm_home, None
    if layout in {"home-link", "home-relative-link"}:
        # A dotfiles checkout beside HOME (the lifecycle oracles own HOME's tree).
        real = world.root / "dotfiles" / "apm"
        real.parent.mkdir(parents=True)
        shutil.move(apm_home, real)
        relative = os.path.relpath(real, world.home)
        target = relative if layout == "home-relative-link" else real
        os.symlink(target, apm_home)
        world.env.pop("APM_HOME", None)
        return real, apm_home
    if layout == "through-linked-folder":
        real_dir = world.root / "real-dir"
        real_dir.mkdir()
        shutil.move(apm_home, real_dir / "apm")
        (world.root / "linked-dir").symlink_to(real_dir)
        world.env["APM_HOME"] = str(world.root / "linked-dir" / "apm")
        return real_dir / "apm", world.root / "linked-dir"
    real = world.root / "apm-real"
    shutil.move(apm_home, real)
    # Beside the project and the user-scope cwd, so "../apm-link" names it from both.
    link = world.project.parent / "apm-link"
    link.symlink_to(real)
    relative = layout == "apm-home-relative-link"
    world.env["APM_HOME"] = os.path.join("..", "apm-link") if relative else str(link)
    return real, link


def _package(world: World) -> Path:
    factory = LocalPackageFactory(world.root / "alias-packages")
    package = factory.create("t-alias", version="1.0.0")
    factory.add_skill(package, "t-alias", "---\nname: t-alias\ndescription: Alias.\n---\n\nUse.\n")
    factory.add_hook(package, "guard", _HOOK)
    return package.root


def _world(world: World, layout: str) -> tuple[Path, Path | None, Path]:
    policy = world.root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="utf-8")
    world.env["APM_POLICY_SOURCE"] = str(policy)
    manifest_path = world.project / "apm.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    (world.project / ".claude").mkdir(exist_ok=True)
    real, link = _alias(world, layout)
    return real, link, _package(world)


def _ok(world: World, argv: list[str], scope: str = "project") -> str:
    result = driver.run(world, argv, scope=scope)
    text = " ".join(f"{result.stdout} {result.stderr}".split())
    assert result.returncode == 0, f"{argv}: {text}"
    assert "no enforcement applied" not in text, text
    return text


def _run_hints(world: World, text: str, scope: str) -> None:
    """Run every ``apm ...`` command *text* tells the user to run; each succeeds."""
    for hint in sorted(set(re.findall(r"Run '(apm [^']+)'", text))):
        argv = shlex.split(hint)[1:]
        hint_scope = "user" if "-g" in argv or "--global" in argv else scope
        _ok(world, [a for a in argv if a not in {"-g", "--global"}], hint_scope)


def _tree(*roots: Path) -> dict[str, bytes]:
    """Every regular file's bytes under *roots*, followed through no link."""
    files = {}
    for root in roots:
        for dirpath, _dirs, names in os.walk(root):
            for name in names:
                path = Path(dirpath) / name
                if not path.is_symlink():
                    files[path.as_posix()] = path.read_bytes()
    return files


@pytest.mark.lifecycle_smoke  # record cells run in PR CI (#7284)
@pytest.mark.parametrize("layout", _LAYOUTS)
def test_install_writes_through_a_linked_apm_home_folder(
    lifecycle_world: World, layout: str
) -> None:
    world = lifecycle_world
    real, link, package = _world(world, layout)

    text = _ok(world, ["install", str(package)])
    _run_hints(world, text, "project")
    _ok(world, ["install"])
    claude = world.project / ".claude"
    assert (claude / "skills" / "t-alias" / "SKILL.md").is_file()
    assert "echo guard" in (claude / "settings.json").read_text(encoding="utf-8")
    # Written through the alias: the link is still a link and the real folder holds
    # APM's state (I5: nothing replaced the user's link with a folder).
    if link is not None:
        assert link.is_symlink(), link
    assert (real / ".apm-lifecycle.lock").is_file()
    assert any((real / "deployment-receipts").glob("*.json"))
    _ok(world, ["audit", "--ci"])  # I1: the lockfile matches what is deployed

    before = _tree(world.project, real)
    _ok(world, ["install"])
    assert _tree(world.project, real) == before  # I2

    text = _ok(world, ["install", str(package)], "user")
    _run_hints(world, text, "user")
    _ok(world, ["install"], "user")
    user_manifest = yaml.safe_load((real / "apm.yml").read_text(encoding="utf-8"))
    assert str(package) in str(user_manifest["dependencies"]["apm"]), user_manifest
    assert "t-alias" in (real / "apm.lock.yaml").read_text(encoding="utf-8")
    # -g deploys under HOME (.claude/skills, settings.json): those bytes hold too.
    before = _tree(world.project, real, world.home)
    _ok(world, ["install"], "user")
    assert _tree(world.project, real, world.home) == before  # I2 at user scope


@pytest.mark.lifecycle_smoke  # record cells run in PR CI (#7284)
@pytest.mark.parametrize(
    ("below", "refusal"),
    [
        (".apm-lifecycle.lock", "Refusing symlinked lifecycle lock path"),
        ("deployment-receipts", "Refusing symlinked materialization evidence"),
    ],
    ids=["lifecycle-lock", "deployment-receipts"],
)
def test_a_link_below_a_linked_apm_home_folder_is_still_refused(
    lifecycle_world: World, below: str, refusal: str
) -> None:
    """Negative control: only the home folder may be an alias; a link below it is
    refused at both scopes and every byte stays as it was (I7)."""
    world = lifecycle_world
    real, _, package = _world(world, "apm-home-link")
    decoy = real / "decoy"
    if below == ".apm-lifecycle.lock":
        decoy.write_bytes(b"not a lock\n")
    else:
        decoy.mkdir()
        (decoy / "kept.txt").write_bytes(b"not a receipt\n")
    existing = real / below
    if existing.is_dir() and not existing.is_symlink():
        shutil.rmtree(existing)
    existing.unlink(missing_ok=True)
    existing.symlink_to(decoy)
    before = _tree(world.project, world.home, real)

    for scope in ("project", "user"):
        result = driver.run(world, ["install", str(package)], scope=scope)
        text = " ".join(f"{result.stdout} {result.stderr}".split())
        assert result.returncode == 1, text
        assert refusal in text, text
        assert _tree(world.project, world.home, real) == before
        assert (real / below).is_symlink()


def test_a_receipts_link_below_a_dotfiles_apm_home_names_that_link(lifecycle_world: World) -> None:
    """Cloud B's world: ``~/.apm -> dotfiles/apm`` under HOME, its ``deployment-receipts``
    a link to ``~/elsewhere``. The refusal names that link and the regular-directory fix,
    never the supported home alias or the user manifest as "an APM package" (#7284)."""
    world = lifecycle_world
    policy = world.root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="utf-8")
    world.env["APM_POLICY_SOURCE"] = str(policy)
    real = world.home / "dotfiles" / "apm"
    real.parent.mkdir(parents=True)
    shutil.move(world.apm_home, real)
    os.symlink(os.path.join("dotfiles", "apm"), world.apm_home)
    world.env.pop("APM_HOME", None)
    elsewhere = world.home / "elsewhere"
    elsewhere.mkdir()
    receipts = real / "deployment-receipts"
    if receipts.is_dir() and not receipts.is_symlink():
        shutil.rmtree(receipts)
    receipts.symlink_to(elsewhere)
    package = _package(world)

    result = driver.run(world, ["install", str(package)], scope="user")

    text = " ".join(f"{result.stdout} {result.stderr}".split())
    assert result.returncode == 1, text
    assert (
        f"deployment-receipts -> {elsewhere} is a link. "
        "Replace it with a regular directory, then retry."
    ) in text, text
    assert "APM package" not in text and ".apm -> dotfiles/apm" not in text, text
    assert list(elsewhere.iterdir()) == []


# -- a refused -g --frozen under a dotfiles ~/.apm writes nothing (#7473) ----------------


def _linked_skill_package(world: World) -> Path:
    """A skill that links outside its folder: its deployed text follows the spelling
    of the APM home path, so moving ~/.apm behind a link drifts its locked hash."""
    root = world.root / "alias-packages" / "t-linked"
    skill = root / ".apm" / "skills" / "t-linked" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        "---\nname: t-linked\ndescription: Links out.\n---\n\n"
        "Read [the guide](../../../docs/guide.md) first.\n",
        encoding="ascii",
    )
    (root / "docs").mkdir()
    (root / "docs" / "guide.md").write_text("# Guide\n", encoding="ascii")
    (root / "apm.yml").write_text("name: t-linked\nversion: 1.0.0\n", encoding="ascii")
    return root


def _dotfiles(world: World) -> Path:
    """The dotfiles move: ~/.apm becomes a link to a dotfiles checkout beside HOME
    (the lifecycle oracles own HOME's tree), with APM_HOME unset."""
    real = world.root / "dotfiles" / "apm"
    real.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(world.apm_home, real)
    os.symlink(real, world.apm_home)
    world.env.pop("APM_HOME", None)
    return real


def _undo_dotfiles(world: World, real: Path) -> None:
    """Back to a plain ~/.apm folder: the control, where no link sits above a receipt."""
    world.apm_home.unlink()
    shutil.move(real, world.apm_home)


_DRIFT = re.compile(r"^\s*- (\S+): expected sha256:\S+, observed sha256:\S+$", re.MULTILINE)
_TIP = "Move the edited files aside, then run 'apm install -g' to restore the locked content."
_ADVICE = ("could not be restored", "Close programs", "Deploy restore path")


@pytest.mark.lifecycle_smoke  # record cells run in PR CI (#7473)
@pytest.mark.parametrize("move", ["into-dotfiles", "out-of-dotfiles"])
def test_a_refused_user_frozen_install_under_a_linked_apm_home_writes_nothing(
    lifecycle_world: World, move: str
) -> None:
    """PROMISE: P-INV-I7 -- moving ~/.apm into (or out of) a dotfiles link after
    install keeps ``apm install -g --frozen`` green: rc 0, no byte under HOME, the
    dotfiles target or the project changes, and no restore advice. A genuine edit to a
    deployed file is then refused with rc 1, again changing no byte and printing no
    restore advice; its tip, run as printed, converges and a second ``--frozen``
    changes no byte (I2, I8). ``out-of-dotfiles`` is the plain ``~/.apm`` control."""
    world = lifecycle_world
    policy = world.root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="utf-8")
    world.env["APM_POLICY_SOURCE"] = str(policy)
    package = _linked_skill_package(world)
    real = _dotfiles(world) if move == "out-of-dotfiles" else None
    _ok(world, ["install", str(package)], "user")
    if real is None:
        _dotfiles(world)
    else:
        _undo_dotfiles(world, real)
    roots = (world.project, world.home, world.root / "dotfiles")
    before = _tree(*roots)

    for _ in range(3):  # the moved home renders the locked bytes: verified, nothing written
        frozen = driver.run(world, ["install", "--frozen"], scope="user")
        said = f"{frozen.stdout}\n{frozen.stderr}"
        text = " ".join(said.split())
        assert frozen.returncode == 0, text
        assert said.isascii(), said
        assert "Deployed files verified against apm.lock.yaml." in text, text
        assert not any(line in text for line in _ADVICE), text
        assert _tree(*roots) == before

    (deployed,) = [
        path
        for path in world.home.rglob("SKILL.md")
        if "t-linked" in path.parts and ".apm" not in path.relative_to(world.home).parts
    ]
    deployed.write_bytes(deployed.read_bytes() + b"My own note.\n")
    edited = _tree(*roots)
    for _ in range(3):  # a refusal never accumulates state (receipts, markers, copies)
        refused = driver.run(world, ["install", "--frozen"], scope="user")
        said = f"{refused.stdout}\n{refused.stderr}"
        text = " ".join(said.split())
        assert refused.returncode == 1, text
        assert said.isascii(), said
        assert "deployed files do not match the hashes recorded in apm.lock.yaml" in text, text
        assert not any(line in text for line in _ADVICE), text
        assert _tree(*roots) == edited

    drifted = _DRIFT.findall(said)
    assert drifted and _TIP in text, said
    aside = world.root / "aside"
    for rel in drifted:  # the tip, as printed: move the edited files aside ...
        (aside / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.move(world.home / rel, aside / rel)
    _ok(world, ["install"], "user")  # ... then run the named command
    _ok(world, ["install", "--frozen"], "user")
    converged = _tree(*roots)
    _ok(world, ["install", "--frozen"], "user")
    assert _tree(*roots) == converged
