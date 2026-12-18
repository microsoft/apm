"""Real-CLI lifecycle: a pull that drops a package no longer orphans its files (#3188).

A teammate's commit removes ``beta`` from both ``apm.yml`` and
``apm.lock.yaml``. No lock entry names beta's deployed skill any more, but
this installation's deployment receipt still does. A complete, successful,
full install or prune removes the receipted file when it still holds the
receipted bytes; ``apm audit --ci`` reports it read-only. Everything without
that evidence (an edit, no receipt, another owner's claim, a moved checkout,
a failed or narrowed install) keeps its files and receipts (req-lk-024).
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
import yaml

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_github_https_fixture import openssl_executable
from tests.utils.skill_selection_world import SkillSelectionWorld

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-deployment-provenance-state"),
]

_BETA = ".claude/skills/beta/SKILL.md"
_ALPHA = ".claude/skills/alpha/SKILL.md"
_SIBLING = ".claude/skills/beta/NOTES.md"
_EXTRA = ".claude/skills/beta-extra/SKILL.md"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _manifest(*packages: str) -> str:
    lines = "".join(f"    - ./pkgs/{name}\n" for name in packages)
    return f"name: consumer\nversion: 0.1.0\ntarget: claude\ndependencies:\n  apm:\n{lines}"


def _package(project: Path, name: str, *skills: str) -> None:
    _write(project / "pkgs" / name / "apm.yml", f"name: {name}\nversion: 0.1.0\n")
    for skill in skills:
        _write(
            project / "pkgs" / name / ".apm" / "skills" / skill / "SKILL.md",
            f"---\nname: {skill}\ndescription: {skill} skill\n---\n{skill.title()}.\n",
        )


def _evidence(result: CommandResult) -> str:
    return f"command={result.command!r}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


class _World:
    """One consumer project that installed alpha and beta, before the pull."""

    def __init__(
        self, tmp_path: Path, apm_binary_path: Path, *packages: str, beta=("beta",)
    ) -> None:
        isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        self.env = isolated.subprocess_env()
        # A developer workstation: a truthy CI would make install --frozen.
        self.env.pop("CI", None)
        self.receipts_dir = isolated.config_root / "deployment-receipts"
        self.root = isolated.work_root / "consumer"
        self._runner = ApmLifecycleRunner((str(apm_binary_path),))
        _package(self.root, "alpha", "alpha")
        _package(self.root, "beta", *beta)
        _write(self.root / "apm.yml", _manifest(*packages))

    def run(self, *args: str, cwd: Path | None = None, ok: bool = True) -> CommandResult:
        result = self._runner.run(args, scenario_id="3188", cwd=cwd or self.root, env=self.env)
        if ok:
            assert result.returncode == 0, _evidence(result)
        return result

    def pull(self, root: Path | None = None) -> None:
        """Rewrite apm.yml and apm.lock.yaml as a teammate's commit without beta does."""
        root = root or self.root
        _write(root / "apm.yml", _manifest("alpha"))
        lock = yaml.safe_load((root / "apm.lock.yaml").read_text(encoding="utf-8"))
        lock["dependencies"] = [dep for dep in lock["dependencies"] if dep["name"] != "beta"]
        lock["deployments"] = [
            row for row in lock["deployments"] if "./pkgs/beta" not in row["owners"]
        ]
        _write(root / "apm.lock.yaml", yaml.safe_dump(lock, sort_keys=False))

    def destinations(self, root: Path | None = None) -> set[str]:
        """Receipted paths, relative to *root*, of the receipt recorded for *root*."""
        root = (root or self.root).resolve()
        for path in self.receipts_dir.glob("*.json"):
            data = json.loads(path.read_text(encoding="utf-8"))
            if data["root"] == root.as_posix():
                return {
                    Path(dest).relative_to(root).as_posix()
                    for dest in data["destinations"].values()
                }
        return set()

    def receipts(self) -> dict[str, bytes]:
        return {path.name: path.read_bytes() for path in sorted(self.receipts_dir.glob("*.json"))}

    def tree(self, root: Path | None = None) -> dict[str, bytes]:
        root = root or self.root
        return {
            path.relative_to(root).as_posix(): path.read_bytes() if path.is_file() else b"<dir>"
            for path in sorted(root.rglob("*"))
        }


def _installed(tmp_path: Path, apm_binary_path: Path, *beta: str) -> _World:
    world = _World(tmp_path, apm_binary_path, "alpha", "beta", beta=beta or ("beta",))
    world.run("install")
    assert world.destinations() == {_ALPHA, _BETA} | ({_EXTRA} if beta else set())
    return world


def test_audit_ci_reports_the_unclaimed_receipted_file_read_only(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _installed(tmp_path, apm_binary_path)
    world.pull()
    tree, receipts = world.tree(), world.receipts()

    result = world.run("audit", "--ci", ok=False)

    assert result.returncode != 0, _evidence(result)
    assert f"orphaned: {_BETA}" in result.stdout + result.stderr, _evidence(result)
    assert world.tree() == tree
    assert world.receipts() == receipts


@pytest.mark.parametrize("sibling", [True, False], ids=["unreceipted-sibling", "alone"])
def test_install_after_pull_removes_the_receipted_file_and_is_stable(
    tmp_path: Path, apm_binary_path: Path, sibling: bool
) -> None:
    world = _installed(tmp_path, apm_binary_path)
    if sibling:
        _write(world.root / _SIBLING, "My notes.\n")
    alpha = (world.root / _ALPHA).read_bytes()
    world.pull()
    lock = (world.root / "apm.lock.yaml").read_bytes()

    result = world.run("install")

    assert _BETA in result.stdout, _evidence(result)
    assert not (world.root / _BETA).exists()
    assert (world.root / _ALPHA).read_bytes() == alpha
    assert (world.root / ".claude/skills/beta").is_dir() is sibling
    assert (world.root / ".claude/skills/alpha").is_dir()
    if sibling:
        assert (world.root / _SIBLING).read_text(encoding="utf-8") == "My notes.\n"
    assert world.destinations() == {_ALPHA}
    assert (world.root / "apm.lock.yaml").read_bytes() == lock

    tree, receipts = world.tree(), world.receipts()
    world.run("install")
    assert world.tree() == tree
    assert world.receipts() == receipts
    if not sibling:
        world.run("audit", "--ci")


@pytest.mark.parametrize("checkout", [True, False], ids=["with-checkout", "checkout-gone"])
def test_prune_alone_removes_the_receipted_file(
    tmp_path: Path, apm_binary_path: Path, checkout: bool
) -> None:
    world = _installed(tmp_path, apm_binary_path)
    _write(world.root / _SIBLING, "My notes.\n")
    world.pull()
    if not checkout:
        shutil.rmtree(world.root / "apm_modules" / "_local" / "beta")

    result = world.run("prune")

    assert _BETA in result.stdout, _evidence(result)
    assert not (world.root / _BETA).exists()
    assert (world.root / _SIBLING).read_text(encoding="utf-8") == "My notes.\n"
    assert (world.root / _ALPHA).is_file()
    assert world.destinations() == {_ALPHA}
    assert not (world.root / "apm_modules" / "_local" / "beta").exists()


def test_edited_unclaimed_file_is_kept_and_named_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _installed(tmp_path, apm_binary_path)
    world.pull()
    _write(world.root / _BETA, "My edit.\n")

    result = world.run("install")

    assert (world.root / _BETA).read_text(encoding="utf-8") == "My edit.\n"
    assert world.destinations() == {_ALPHA, _BETA}
    output = result.stdout + result.stderr
    named = [line for line in output.splitlines() if _BETA in line]
    assert len(named) == 1, _evidence(result)
    assert "Move it aside or restore it" in output, _evidence(result)

    # The next install changes nothing and names only the one kept file again.
    tree = world.tree()
    again = world.run("install")
    assert world.tree() == tree
    again_output = again.stdout + again.stderr
    assert [line for line in again_output.splitlines() if _BETA in line] == named
    assert "Cleaned" not in again_output, _evidence(again)
    # I3: the edit is the user's, so neither gate counts it as a leftover.
    frozen = world.run("install", "--frozen", ok=False)
    audit = world.run("audit", "--ci", ok=False)
    assert frozen.returncode == audit.returncode == 0, (_evidence(frozen), _evidence(audit))
    assert f"orphaned: {_BETA}" not in frozen.stdout + frozen.stderr + audit.stdout + audit.stderr
    assert world.tree() == tree


@pytest.mark.parametrize("pulled", ["survivor", "last-dependency"])
def test_a_file_moved_aside_then_restored_by_the_user_is_kept(
    tmp_path: Path, apm_binary_path: Path, pulled: str
) -> None:
    """I1: once the user moves an edited leftover aside, its receipt goes stale and is retired.

    ``last-dependency`` leaves nothing held: every leftover is moved aside, so
    retiring the stale receipts is the install's only work.
    """
    world = _installed(tmp_path, apm_binary_path)
    moved = [_BETA] if pulled == "survivor" else [_ALPHA, _BETA]
    originals = {rel: (world.root / rel).read_bytes() for rel in moved}
    if pulled == "survivor":
        world.pull()
    else:
        _write(world.root / "apm.yml", _manifest_for("claude"))
        lock = yaml.safe_load((world.root / "apm.lock.yaml").read_text(encoding="utf-8"))
        lock["dependencies"] = []
        lock["deployments"] = []
        _write(world.root / "apm.lock.yaml", yaml.safe_dump(lock, sort_keys=False))
    for rel in moved:
        _write(world.root / rel, "My edit.\n")
    world.run("install")
    for rel in moved:
        (world.root / rel).unlink()  # the printed remedy: move it aside

    world.run("install")
    assert world.destinations().isdisjoint(moved)
    for rel, original in originals.items():
        (world.root / rel).write_bytes(original)  # the user's own copy, same bytes
    result = world.run("install")

    for rel, original in originals.items():
        assert (world.root / rel).read_bytes() == original, _evidence(result)


def test_frozen_and_audit_agree_on_a_receipted_leftover(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """I3: --frozen deletes nothing but fails like audit --ci, with the same path and remedy."""
    world = _installed(tmp_path, apm_binary_path)
    world.pull()
    tree = world.tree()

    frozen = world.run("install", "--frozen", ok=False)
    audit = world.run("audit", "--ci", ok=False)

    assert frozen.returncode == audit.returncode == 1, (_evidence(frozen), _evidence(audit))
    assert world.tree() == tree
    remedy = "Run 'apm install' to re-sync deployed files with the lockfile."
    for result in (frozen, audit):
        text = " ".join((result.stdout + result.stderr).split())
        assert f"orphaned: {_BETA}" in text, _evidence(result)
        assert remedy in text, _evidence(result)
    world.run("install")
    assert world.run("install", "--frozen").returncode == 0
    assert world.run("audit", "--ci").returncode == 0


def test_unreceipted_identical_skill_is_kept(tmp_path: Path, apm_binary_path: Path) -> None:
    world = _installed(tmp_path, apm_binary_path)
    beta = (world.root / _BETA).read_bytes()
    copy = world.root / ".claude/skills/beta-copy/SKILL.md"
    copy.parent.mkdir(parents=True)
    copy.write_bytes(beta)
    world.pull()

    world.run("install")

    # Identical bytes without a receipt are no evidence; the receipted beta goes.
    assert copy.read_bytes() == beta
    assert not (world.root / _BETA).exists()
    assert world.destinations() == {_ALPHA}


def test_path_another_dependency_claims_is_kept(tmp_path: Path, apm_binary_path: Path) -> None:
    world = _installed(tmp_path, apm_binary_path, "beta", "beta-extra")
    beta = (world.root / _BETA).read_bytes()
    # The teammate moved one skill into a new package; their lock claims its path.
    teammate = world.root.parent / "teammate"
    shutil.copytree(world.root / "pkgs", teammate / "pkgs")
    shutil.copytree(teammate / "pkgs" / "beta", teammate / "pkgs" / "gamma")
    shutil.rmtree(teammate / "pkgs" / "gamma" / ".apm" / "skills" / "beta-extra")
    _write(teammate / "pkgs" / "gamma" / "apm.yml", "name: gamma\nversion: 0.1.0\n")
    _write(teammate / "apm.yml", _manifest("alpha", "gamma"))
    world.run("install", cwd=teammate)
    shutil.copytree(teammate / "pkgs" / "gamma", world.root / "pkgs" / "gamma")
    for name in ("apm.yml", "apm.lock.yaml"):
        shutil.copyfile(teammate / name, world.root / name)

    world.run("prune")

    assert (world.root / _BETA).read_bytes() == beta
    assert world.destinations() == {_ALPHA, _BETA}
    assert not (world.root / _EXTRA).exists()

    world.run("install")

    assert (world.root / _BETA).read_bytes() == beta
    assert _BETA in world.destinations()


def test_moved_checkout_keeps_files_and_receipts(tmp_path: Path, apm_binary_path: Path) -> None:
    world = _installed(tmp_path, apm_binary_path)
    moved = world.root.parent / "moved"
    shutil.copytree(world.root, moved)
    world.pull(moved)
    receipt = world.receipts()

    world.run("prune", cwd=moved)
    world.run("install", cwd=moved)

    assert (moved / _BETA).is_file()
    assert _BETA not in world.destinations(moved)
    assert {name: data for name, data in world.receipts().items() if name in receipt} == receipt

    # The receipt still binds the original checkout, where the same pull cleans up.
    world.pull()
    world.run("install")
    assert not (world.root / _BETA).exists()


@pytest.mark.parametrize(
    "operation",
    [
        "failed-install",
        "narrowed-install",
        "only-apm-install",
        "dry-run",
        "frozen",
        "lock",
        "lost-lock",
    ],
)
def test_failed_or_narrowed_install_keeps_files_and_receipts(
    tmp_path: Path, apm_binary_path: Path, operation: str
) -> None:
    world = _installed(tmp_path, apm_binary_path)
    world.pull()
    beta = (world.root / _BETA).read_bytes()
    if operation == "failed-install":
        _write(world.root / "apm.yml", _manifest("alpha", "missing"))
        result = world.run("install", ok=False)
        assert result.returncode != 0, _evidence(result)
    elif operation == "narrowed-install":
        world.run("install", "./pkgs/alpha")
    elif operation == "only-apm-install":
        world.run("install", "--only=apm")
    elif operation == "dry-run":
        world.run("install", "--dry-run")
    elif operation == "frozen":
        # Deletes nothing; fails like audit --ci (see the frozen-and-audit cell).
        assert world.run("install", "--frozen", ok=False).returncode == 1
    elif operation == "lost-lock":
        # No baseline: the install adopts what is deployed and deletes nothing.
        (world.root / "apm.lock.yaml").unlink()
        world.run("install")
    else:
        world.run("lock")

    assert (world.root / _BETA).read_bytes() == beta
    assert world.destinations() == {_ALPHA, _BETA}

    # The next complete, successful, full install removes it.
    _write(world.root / "apm.yml", _manifest("alpha"))
    world.run("install")
    assert not (world.root / _BETA).exists()
    assert world.destinations() == {_ALPHA}


def _manifest_for(targets: str, *packages: str) -> str:
    lines = "".join(f"    - ./pkgs/{name}\n" for name in packages)
    deps = f"dependencies:\n  apm:\n{lines}" if packages else "dependencies:\n  apm: []\n"
    return f"name: consumer\nversion: 0.1.0\ntargets: [{targets}]\n{deps}"


@pytest.mark.parametrize("pulled", ["empty-lock", "teammate-uninstall", "deleted-lock"])
def test_removing_the_last_dependency_still_cleans_up(
    tmp_path: Path, apm_binary_path: Path, pulled: str
) -> None:
    """Done-when 4: a pull that drops every dependency converges in one install.

    ``teammate-uninstall`` pulls a real commit: the teammate's ``apm uninstall``
    of the last dependencies keeps an empty apm.lock.yaml (it used to delete
    it), and a file the user edited here is kept. ``deleted-lock`` removes the
    lockfile by hand: nothing proves APM owns the files, so they are named and
    kept.
    """
    world = _installed(tmp_path, apm_binary_path)
    alpha = world.root / _ALPHA
    if pulled == "empty-lock":
        _write(world.root / "apm.yml", _manifest_for("claude"))
        lock = yaml.safe_load((world.root / "apm.lock.yaml").read_text(encoding="utf-8"))
        lock["dependencies"] = []
        lock["deployments"] = []
        _write(world.root / "apm.lock.yaml", yaml.safe_dump(lock, sort_keys=False))
    else:
        teammate = world.root.parent / "teammate"
        shutil.copytree(world.root, teammate, ignore=shutil.ignore_patterns(".claude"))
        world.run("install", cwd=teammate)
        world.run("uninstall", "./pkgs/alpha", "./pkgs/beta", cwd=teammate)
        kept_lock = yaml.safe_load((teammate / "apm.lock.yaml").read_text(encoding="utf-8"))
        assert not kept_lock.get("dependencies") and not kept_lock.get("deployments")
        assert world.run("install", "--frozen", cwd=teammate).returncode == 0
        assert world.run("audit", "--ci", cwd=teammate).returncode == 0
        shutil.copyfile(teammate / "apm.yml", world.root / "apm.yml")
        if pulled == "teammate-uninstall":
            shutil.copyfile(teammate / "apm.lock.yaml", world.root / "apm.lock.yaml")
            alpha.write_text("My own alpha.\n", encoding="utf-8")
        else:
            (world.root / "apm.lock.yaml").unlink()

    result = world.run("install")

    if pulled == "deleted-lock":
        assert (world.root / _BETA).is_file() and alpha.is_file(), _evidence(result)
        assert "no apm.lock.yaml proves APM still owns them" in result.stdout, _evidence(result)
        assert f"- {_BETA}" in result.stdout, _evidence(result)
        assert world.run("audit", "--ci").returncode == 0
        return
    assert not (world.root / _BETA).exists(), _evidence(result)
    if pulled == "teammate-uninstall":
        assert alpha.read_text(encoding="utf-8") == "My own alpha.\n", _evidence(result)
    else:
        assert not alpha.exists(), _evidence(result)
        assert world.destinations() == set()
    tree = world.tree()
    again = world.run("install")
    assert world.tree() == tree
    assert "Cleaned" not in again.stdout, _evidence(again)
    assert world.run("audit", "--ci").returncode == 0


def test_an_edited_leftover_after_the_last_dependency_is_named_on_each_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """An edited leftover is kept with its receipt and named on each install, as when a
    dependency survives (req-lk-024, #6923 rule e: it was named once, then silent)."""
    world = _installed(tmp_path, apm_binary_path)
    _write(world.root / "apm.yml", _manifest_for("claude"))
    lock = yaml.safe_load((world.root / "apm.lock.yaml").read_text(encoding="utf-8"))
    lock["dependencies"] = []
    lock["deployments"] = []
    _write(world.root / "apm.lock.yaml", yaml.safe_dump(lock, sort_keys=False))
    _write(world.root / _BETA, "My edit.\n")
    first = world.run("install")
    assert f"Kept {_BETA}" in first.stdout + first.stderr, _evidence(first)
    tree, claims = world.tree(), world.destinations()
    # Only the kept edit is left, and keeping it is no change: the preview never
    # advertises one (Copilot on #6923; it did at 142253da).
    preview = world.run("install", "--dry-run")
    assert "Run without --dry-run to apply" not in preview.stdout + preview.stderr, _evidence(
        preview
    )

    again = world.run("install")

    assert world.tree() == tree and world.destinations() == claims
    output = again.stdout + again.stderr
    assert [line for line in output.splitlines() if _BETA in line] == [
        line for line in (first.stdout + first.stderr).splitlines() if _BETA in line
    ], _evidence(again)
    assert "No changes" not in output, _evidence(again)
    # I3: the kept edit is the user's; neither gate counts it as a leftover.
    frozen = world.run("install", "--frozen", ok=False)
    audit = world.run("audit", "--ci", ok=False)
    assert frozen.returncode == audit.returncode == 0, (_evidence(frozen), _evidence(audit))
    assert f"orphaned: {_BETA}" not in frozen.stdout + frozen.stderr + audit.stdout + audit.stderr
    assert _BETA not in frozen.stdout + frozen.stderr, _evidence(frozen)
    assert world.tree() == tree and world.destinations() == claims


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs a POSIX permission APM cannot read through",
)
def test_an_unreadable_leftover_is_kept_and_summarised_as_unverified(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot on #6923: when the only leftover is one APM cannot read, it is kept and
    warned about, and the summary names it unverified, never edited or 'up to date'."""
    world = _installed(tmp_path, apm_binary_path)
    _write(world.root / "apm.yml", _manifest_for("claude"))
    lock = yaml.safe_load((world.root / "apm.lock.yaml").read_text(encoding="utf-8"))
    lock["dependencies"] = []
    lock["deployments"] = []
    _write(world.root / "apm.lock.yaml", yaml.safe_dump(lock, sort_keys=False))
    leftover = world.root / _BETA
    leftover.chmod(0)
    try:
        world.run("install")  # retires the other leftover; this one is the last
        result = world.run("install")
    finally:
        leftover.chmod(0o644)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, _evidence(result)
    assert leftover.is_file(), _evidence(result)
    assert "1 unverified file left in place; nothing else changed" in output, output
    assert "No changes" not in output and "edited file" not in output, output
    assert _BETA in output, output  # the kept file is named, not only counted
    assert _BETA in str(world.destinations()), output  # its receipt survives for a retry


def test_a_skipped_update_of_the_survivor_still_cleans_up(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Done-when 5: the survivor is not re-copied (lock unchanged), its files are kept,
    and the removed package's receipted file still goes."""
    world = _installed(tmp_path, apm_binary_path)
    alpha = world.root / _ALPHA
    alpha_bytes, alpha_mtime = alpha.read_bytes(), alpha.stat().st_mtime_ns
    world.pull()

    result = world.run("install")

    assert "(files unchanged)" in result.stdout, _evidence(result)
    assert alpha.read_bytes() == alpha_bytes and alpha.stat().st_mtime_ns == alpha_mtime
    assert not (world.root / _BETA).exists()
    assert world.destinations() == {_ALPHA}


def test_a_declared_local_skill_is_kept(tmp_path: Path, apm_binary_path: Path) -> None:
    """Done-when 7: the project's own declared skill survives the cleanup."""
    world = _World(tmp_path, apm_binary_path, "alpha", "beta")
    _write(
        world.root / ".apm" / "skills" / "mine" / "SKILL.md",
        "---\nname: mine\ndescription: my skill\n---\nMine.\n",
    )
    world.run("install")
    mine = world.root / ".claude/skills/mine/SKILL.md"
    assert mine.is_file()
    mine_bytes = mine.read_bytes()
    world.pull()

    world.run("install")

    assert mine.read_bytes() == mine_bytes
    assert not (world.root / _BETA).exists()


def test_an_unlisted_local_skill_of_the_project_is_never_a_leftover(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The lock's own project entry is not a package: its unlisted local skill is kept."""
    world = _World(tmp_path, apm_binary_path, "alpha", "beta")
    _write(world.root / ".apm/skills/own/SKILL.md", "---\nname: own\ndescription: o\n---\nO.\n")
    world.run("install")
    teammate = yaml.safe_load((world.root / "apm.lock.yaml").read_text(encoding="utf-8"))
    _write(world.root / ".apm/skills/mine/SKILL.md", "---\nname: mine\ndescription: m\n---\nM.\n")
    world.run("install")
    mine = world.root / ".claude/skills/mine/SKILL.md"
    assert ".claude/skills/mine/SKILL.md" in world.destinations()
    mine_bytes = mine.read_bytes()
    # The teammate's lock lists the project's own skill, not this uncommitted one.
    world.pull()
    teammate["dependencies"] = [dep for dep in teammate["dependencies"] if dep["name"] != "beta"]
    teammate["deployments"] = [
        row for row in teammate["deployments"] if "./pkgs/beta" not in row["owners"]
    ]
    _write(world.root / "apm.lock.yaml", yaml.safe_dump(teammate, sort_keys=False))

    audit = world.run("audit", "--ci", ok=False)
    assert "orphaned: .claude/skills/mine" not in audit.stdout + audit.stderr, _evidence(audit)
    assert mine.read_bytes() == mine_bytes
    for args in (("install", "--frozen"), ("prune",), ("install",)):
        result = world.run(*args, ok=False)
        assert "mine" not in result.stdout + result.stderr, _evidence(result)
        assert mine.read_bytes() == mine_bytes, _evidence(result)
    assert not (world.root / _BETA).exists()
    assert world.run("install", "--frozen").returncode == 0
    assert world.run("audit", "--ci").returncode == 0
    assert mine.read_bytes() == mine_bytes


@pytest.mark.parametrize("exclusion", ["cli-target", "targets-omit"])
def test_an_excluded_harness_keeps_its_receipted_files(
    tmp_path: Path, apm_binary_path: Path, exclusion: str
) -> None:
    """Done-when 8: a harness this install does not deploy keeps its receipted files."""
    world = _World(tmp_path, apm_binary_path, "alpha", "beta")
    _write(world.root / "apm.yml", _manifest_for("claude, copilot", "alpha", "beta"))
    world.run("install")
    cursor_beta = world.root / ".agents/skills/beta/SKILL.md"
    assert cursor_beta.is_file() and (world.root / _BETA).is_file()
    cursor_bytes = cursor_beta.read_bytes()
    world.pull()
    if exclusion == "cli-target":
        _write(world.root / "apm.yml", _manifest_for("claude, copilot", "alpha"))
        result = world.run("install", "--target", "claude")
    else:
        _write(world.root / "apm.yml", _manifest_for("claude", "alpha"))
        result = world.run("install")

    assert not (world.root / _BETA).exists(), _evidence(result)
    assert cursor_beta.read_bytes() == cursor_bytes


def test_a_target_flag_cleans_that_harness_after_the_last_dependency(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """--target wins over apm.yml's targets when deciding whether cleanup is pending."""
    world = _World(tmp_path, apm_binary_path, "alpha", "beta")
    _write(world.root / "apm.yml", _manifest_for("claude, copilot", "alpha", "beta"))
    world.run("install")
    copilot_beta = world.root / ".agents/skills/beta/SKILL.md"
    assert copilot_beta.is_file()
    _write(world.root / "apm.yml", _manifest_for("claude"))
    lock = yaml.safe_load((world.root / "apm.lock.yaml").read_text(encoding="utf-8"))
    lock["dependencies"] = []
    lock["deployments"] = []
    _write(world.root / "apm.lock.yaml", yaml.safe_dump(lock, sort_keys=False))
    world.run("install")  # cleans the claude harness; copilot is not a target
    assert not (world.root / _BETA).exists() and copilot_beta.is_file()

    result = world.run("install", "--target", "copilot")

    assert not copilot_beta.exists(), _evidence(result)
    assert world.destinations() == set()
    assert world.run("audit", "--ci").returncode == 0


def test_a_shared_hook_settings_file_is_kept_whole(tmp_path: Path, apm_binary_path: Path) -> None:
    """Done-when 10: a receipted hook config several owners share is never deleted whole.

    Composed with #6260: the pull drops beta, so its merged entry is retired and the
    script only it ran is cleaned in the same install, each named once."""
    world = _World(tmp_path, apm_binary_path, "alpha", "beta")
    hooks = world.root / "pkgs" / "beta" / ".apm" / "hooks"
    _write(hooks / "scripts" / "guard.sh", "#!/bin/bash\necho guard\n")
    _write(
        hooks / "guard.json",
        '{"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": '
        '[{"type": "command", "command": "bash ./scripts/guard.sh"}]}]}}\n',
    )
    world.run("install")
    world.run("approve", "./pkgs/beta")
    world.run("install")
    settings = world.root / ".claude/settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    assert "guard.sh" in json.dumps(data)
    mine = {"matcher": "Mine", "hooks": [{"type": "command", "command": "echo mine"}]}
    data["hooks"]["Stop"] = [mine]
    data["permissions"] = {"allow": ["Bash(ls:*)"]}  # a foreign top-level key the file keeps
    settings.write_text(json.dumps(data, indent=2), encoding="utf-8")
    world.pull()

    result = world.run("install")

    output = result.stdout + result.stderr
    # The whole document: every top-level key kept, only beta's entry gone (#6260).
    expected = {**data, "hooks": {"Stop": [mine]}}
    assert json.loads(settings.read_text(encoding="utf-8")) == expected, output
    assert not (world.root / ".claude/hooks/beta").exists(), output
    assert output.count("guard.sh") == 1 and "Kept .claude/hooks/beta/" not in output, output
    assert not (world.root / _BETA).exists(), _evidence(result)
    assert (world.root / _ALPHA).is_file()
    assert world.run("audit", "--ci").returncode == 0


def test_a_kept_entrys_receipted_script_stays_with_its_settings(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Done-when 10, kept side (#3188 x #6260): the pull drops beta, but its entry was
    edited, so it is kept and named; the receipted script it still runs stays and the
    settings file is byte-identical (keep and report)."""
    world = _World(tmp_path, apm_binary_path, "alpha", "beta")
    hooks = world.root / "pkgs" / "beta" / ".apm" / "hooks"
    _write(hooks / "scripts" / "guard.sh", "#!/bin/bash\necho guard\n")
    _write(
        hooks / "guard.json",
        '{"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": '
        '[{"type": "command", "command": "bash ./scripts/guard.sh"}]}]}}\n',
    )
    world.run("install")
    world.run("approve", "./pkgs/beta")
    world.run("install")
    settings = world.root / ".claude/settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    data["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] = 30  # the user's own tweak
    settings.write_text(json.dumps(data, indent=2), encoding="utf-8")
    settings_bytes = settings.read_bytes()
    world.pull()

    result = world.run("install")

    output = " ".join((result.stdout + result.stderr).split())
    assert settings.read_bytes() == settings_bytes, _evidence(result)
    assert (world.root / ".claude/hooks/beta/scripts/guard.sh").is_file(), _evidence(result)
    assert "Kept a hook entry in .claude/settings.json" in output, output
    assert not (world.root / _BETA).exists(), _evidence(result)
    assert (world.root / _ALPHA).is_file()


@pytest.mark.parametrize("layout", ["kept-legacy", "back-to-default"])
def test_a_legacy_harness_path_is_covered(
    tmp_path: Path, apm_binary_path: Path, layout: str
) -> None:
    """Done-when 11: a receipted file at a legacy per-client skill path is cleaned up."""
    world = _World(tmp_path, apm_binary_path, "alpha", "beta")
    _write(world.root / "apm.yml", _manifest_for("copilot", "alpha", "beta"))
    world.env["APM_LEGACY_SKILL_PATHS"] = "1"
    world.run("install")
    legacy_beta = world.root / ".github/skills/beta/SKILL.md"
    assert legacy_beta.is_file()
    world.pull()
    _write(world.root / "apm.yml", _manifest_for("copilot", "alpha"))
    if layout == "back-to-default":
        del world.env["APM_LEGACY_SKILL_PATHS"]

    result = world.run("install")

    assert not legacy_beta.exists(), _evidence(result)
    alpha_root = ".github/skills" if layout == "kept-legacy" else ".agents/skills"
    assert (world.root / alpha_root / "alpha/SKILL.md").is_file(), _evidence(result)


@pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI not available")
def test_a_git_pull_converges_through_the_install_fast_paths(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Done-when 1 and 12 for git packages: the no-op fast paths defer to cleanup, then resume."""
    world = SkillSelectionWorld.create(tmp_path / "g", (str(apm_binary_path),))
    alpha = world.publish("pkg-a", skills=["alpha"]).slug
    beta_slug = world.publish("pkg-b", skills=["beta"]).slug
    project = world.project("consumer", dependencies=[alpha, beta_slug])
    beta = project / ".agents/skills/beta/SKILL.md"
    with world.serve() as env:
        world.run(("install",), cwd=project, env=env, scenario_id="3188-g1")
        assert beta.is_file()
        manifest = yaml.safe_load((project / "apm.yml").read_text(encoding="utf-8"))
        manifest["dependencies"]["apm"] = [alpha]
        _write(project / "apm.yml", yaml.safe_dump(manifest, sort_keys=False))
        lock = yaml.safe_load((project / "apm.lock.yaml").read_text(encoding="utf-8"))
        lock["dependencies"] = [
            dep for dep in lock["dependencies"] if beta_slug not in dep["repo_url"]
        ]
        lock["deployments"] = [
            row
            for row in lock["deployments"]
            if not any(beta_slug in owner for owner in row["owners"])
        ]
        _write(project / "apm.lock.yaml", yaml.safe_dump(lock, sort_keys=False))
        traced = {**env, "APM_INSTALL_FAST_PATH": "trace"}

        pulled = world.run(("install",), cwd=project, env=traced, scenario_id="3188-g2")
        again = world.run(("install",), cwd=project, env=traced, scenario_id="3188-g3")

    assert not beta.exists(), _evidence(pulled)
    assert (project / ".agents/skills/alpha/SKILL.md").is_file()
    assert "install fast path: no-op" not in pulled.stdout + pulled.stderr
    # Converged: the next install is the fast no-op again (I2).
    assert "install fast path: no-op" in again.stdout + again.stderr, _evidence(again)


@pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI not available")
@pytest.mark.parametrize(
    ("skills_root", "dropped"), [("plain", "one"), ("linked", "one"), ("plain", "last")]
)
def test_a_user_scope_pull_cleans_up_except_through_a_linked_skills_folder(
    tmp_path: Path, apm_binary_path: Path, skills_root: str, dropped: str
) -> None:
    """-g: the same cleanup; a linked ~/.claude/skills keeps its files (named limit)."""
    world = SkillSelectionWorld.create(tmp_path / "g", (str(apm_binary_path),))
    alpha = world.publish("pkg-a", skills=["alpha"]).slug
    beta_slug = world.publish("pkg-b", skills=["beta"]).slug
    home = world.isolated.home
    if skills_root == "linked":
        (home / "elsewhere" / "skills").mkdir(parents=True)
        (home / ".claude").mkdir(exist_ok=True)
        (home / ".claude" / "skills").symlink_to(home / "elsewhere" / "skills")
    apm_home = world.isolated.config_root
    manifest = {"name": "user", "version": "0.1.0", "targets": ["claude"]}
    _write(
        apm_home / "apm.yml",
        yaml.safe_dump({**manifest, "dependencies": {"apm": [alpha, beta_slug]}}),
    )
    beta = home / ".claude/skills/beta/SKILL.md"
    with world.serve() as env:
        world.run(("install", "-g"), cwd=world.isolated.work_root, env=env, scenario_id="3188-u1")
        assert beta.is_file()
        kept = [alpha] if dropped == "one" else []
        _write(apm_home / "apm.yml", yaml.safe_dump({**manifest, "dependencies": {"apm": kept}}))
        lock = yaml.safe_load((apm_home / "apm.lock.yaml").read_text(encoding="utf-8"))
        lock["dependencies"] = [
            dep for dep in lock["dependencies"] if kept and beta_slug not in dep["repo_url"]
        ]
        lock["deployments"] = [
            row
            for row in lock["deployments"]
            if kept and not any(beta_slug in owner for owner in row["owners"])
        ]
        _write(apm_home / "apm.lock.yaml", yaml.safe_dump(lock, sort_keys=False))

        result = world.run(
            ("install", "-g"), cwd=world.isolated.work_root, env=env, scenario_id="3188-u2"
        )

    if dropped == "last":
        # -g: dropping the last dependency converges too, in one install.
        assert not (home / ".claude/skills/alpha/SKILL.md").exists(), _evidence(result)
        assert not beta.exists(), _evidence(result)
        return
    assert (home / ".claude/skills/alpha/SKILL.md").is_file(), _evidence(result)
    if skills_root == "plain":
        assert not beta.exists(), _evidence(result)
    else:
        # The receipt names the resolved file outside ~: kept, never followed.
        assert beta.is_file(), _evidence(result)
