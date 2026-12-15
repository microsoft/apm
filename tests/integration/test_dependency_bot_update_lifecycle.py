"""T5 (#5549): the exact Dependabot and Renovate update flows, end to end.

Each bot run starts from a FRESH clone with a FRESH ``HOME`` and ``CI=true``
(Renovate hardcodes it; dependabot-core#16792 passes ``--no-frozen`` because of
it). The author's lockfile was last written by a NEWER APM and carries fields
this APM does not know. After the bot commits what it would commit, a consumer
on a fresh clone runs ``apm install --frozen`` and ``apm audit --ci``: both
exit 0, and a rerun changes no bytes.

Bot facts (pinned sources in the #5549 design notes, specialists/04-bots.md):
* Dependabot #16792: ``apm install --no-frozen`` (with ``--target`` read from
  the lockfile when apm.yml declares none), ``apm update --yes --target <t>
  <pkg>`` for branch pins; commits apm.yml, apm.lock.yaml and every
  git-tracked deployed file the run changed.
* Renovate: ``apm install`` for bumps (``--no-frozen`` from 0.39.2 guidance),
  ``apm install --update`` for lock maintenance; commits every file
  ``git status`` reports.
* Dependabot main: ``apm lock``; commits only apm.yml and apm.lock.yaml.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._dependency_graph_world import World, write_package
from tests.integration._lockfile_compat_kit import (
    DEP_FIELD,
    TOP_FIELD,
    VENDOR_FIELD,
    assert_newer_warning_once,
    collapsed,
    evidence,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise(
        "P-OWN-lockfile-generator-compatibility",
        "P-OWN-effective-install-target-selection",
        "P-LAW-lockfile.unknown_fields_preserved",
        "P-INV-I3",
        "P-COMPAT-audit-ci-refuses-unknown-fields",
        "P-COMPAT-bot-B1-bundle-keeps-working",
        "P-COMPAT-bot-B2-install-no-frozen",
        "P-COMPAT-bot-B3-update-branch-pin",
        "P-COMPAT-bot-B4-lock-maintenance",
        "P-COMPAT-bot-B5-no-targets-needed",
        "P-COMPAT-bot-B6-commit-deployed-files",
        "P-COMPAT-frozen-tips-name-no-frozen",
        "P-COMPAT-newer-writer-warns-once",
        "P-COMPAT-rewrite-stamps-running-version",
        "P-COMPAT-stale-derived-fields-dropped",
    ),
]

TARGETS = "claude,copilot"
ALPHA_OLD, ALPHA_NEW = "test/alpha#v1.0.0", "test/alpha#v1.1.0"
BETA = "test/beta#main"
NO_FROZEN_TIP = "Run 'apm install --no-frozen'"


def _git(cwd: Path, env: dict[str, str], *args: str) -> str:
    done = subprocess.run(
        ("git", *args), cwd=cwd, env=env, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, f"git {args}: {done.stdout}\n{done.stderr}"
    return done.stdout


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(root).parts
    }


@dataclass
class Actor:
    """One machine: its own HOME/APM_HOME, the fixture git routing, and CI."""

    env: dict[str, str]
    root: Path


class BotWorld:
    def __init__(self, tmp_path: Path, apm_binary_path: Path, *, declared: bool, ignored: bool):
        self.tmp = tmp_path
        self.world = World.create(tmp_path / "upstream", apm_binary_path)
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
        self.declared = declared
        self.ignored = ignored
        self.alpha = self._publish("alpha", tag="v1.0.0")
        self.beta = self._publish("beta")
        self.author = self.actor("author", ci=False)
        self.repo = self.author.root / "repo"
        self.repo.mkdir()

    # -- upstream ---------------------------------------------------------
    def _publish(self, name: str, tag: str | None = None):
        source = self.world.isolated.package_root / name
        write_package(source, name)
        factory = self.world.factory
        repository = factory.create(name, source_tree=source)
        commit = factory.commit(repository, message=f"publish {name}")
        if tag:
            factory.tag(repository, tag, commit)
        self.world.repos[name] = repository
        self.world._route()
        return repository

    def release_alpha(self) -> None:
        guide = self.alpha.worktree / ".apm" / "instructions" / "alpha.instructions.md"
        guide.write_text(guide.read_text("utf-8") + "alpha v1.1.0\n", encoding="utf-8")
        commit = self.world.factory.commit(self.alpha, message="alpha 1.1.0")
        self.world.factory.tag(self.alpha, "v1.1.0", commit)

    def advance_beta(self) -> None:
        guide = self.beta.worktree / ".apm" / "instructions" / "beta.instructions.md"
        guide.write_text(guide.read_text("utf-8") + "beta next\n", encoding="utf-8")
        self.world.factory.commit(self.beta, message="beta next")

    # -- machines ---------------------------------------------------------
    def actor(self, name: str, *, ci: bool) -> Actor:
        isolated = IsolatedApmEnvironment.create(self.tmp / name, base_env=dict(os.environ))
        env = isolated.subprocess_env()
        env.update(
            {
                key: value
                for key, value in self.world.env.items()
                if re.fullmatch(r"GIT_CONFIG_(COUNT|KEY_\d+|VALUE_\d+)", key)
            }
        )
        env.pop("CI", None)
        if ci:
            env["CI"] = "true"
        env.update({"COLUMNS": "1000", "APM_NO_UPDATE_CHECK": "1", "APM_NO_SCRIPTS": "1"})
        return Actor(env=env, root=isolated.work_root)

    def apm(self, actor: Actor, repo: Path, *args: str) -> CommandResult:
        return self.runner.run(args, scenario_id=" ".join(args), cwd=repo, env=actor.env)

    def clone(self, source: Path, actor: Actor) -> Path:
        _git(actor.root, actor.env, "clone", "-q", str(source), "repo")
        return actor.root / "repo"

    # -- the author's committed project ------------------------------------
    def author_commit(self, *, unknown: bool = True) -> tuple[str, str]:
        """Install, age the lockfile to a newer APM (with unknown fields), commit."""
        manifest: dict[str, object] = {"name": "proj", "version": "1.0.0"}
        if self.declared:
            manifest["targets"] = TARGETS.split(",")
        manifest["dependencies"] = {"apm": [ALPHA_OLD, BETA]}
        dump_yaml(manifest, self.repo / "apm.yml")
        if self.ignored:
            (self.repo / ".gitignore").write_text(".claude/\n.github/\n", encoding="utf-8")
        args = ("install",) if self.declared else ("install", "--target", TARGETS)
        seeded = self.apm(self.author, self.repo, *args)
        assert seeded.returncode == 0, evidence(seeded)
        lock = self.repo / "apm.lock.yaml"
        data = load_yaml(lock)
        running = str(data["apm_version"])
        newer = f"{int(running.split('.', 1)[0]) + 1}.0.0"
        data["apm_version"] = newer
        self.unknown = unknown
        if unknown:
            data[TOP_FIELD] = {"kept": True}
            data[VENDOR_FIELD] = "vendor"
            for row in data["dependencies"]:
                row[DEP_FIELD] = f"dep:{row['repo_url']}"
        dump_yaml(data, lock)
        env = self.author.env
        _git(self.repo, env, "init", "-q", "--initial-branch=main")
        _git(self.repo, env, "add", "-A")
        _git(self.repo, env, "commit", "-q", "-m", "author")
        return running, newer

    # -- after the bot ------------------------------------------------------
    def changed_paths(self, repo: Path, actor: Actor) -> set[str]:
        status = _git(repo, actor.env, "status", "--porcelain", "--untracked-files=all")
        return {line[3:] for line in status.splitlines() if line.strip()}

    def consumer_converges(self, bot_repo: Path) -> None:
        """A fresh clone verifies the bot's commit: frozen install, audit --ci, no drift."""
        consumer = self.actor("consumer", ci=True)
        repo = self.clone(bot_repo, consumer)
        # Committed harness dirs for two targets are an ambiguous harness: the
        # consumer passes the lockfile's targets, as #16792 does (by design, #5549).
        pinned = () if self.declared or self.ignored else ("--target", TARGETS)
        frozen = self.apm(consumer, repo, "install", "--frozen", *pinned)
        assert frozen.returncode == 0, evidence(frozen)
        if self.ignored and not self.declared:
            assert "using targets recorded in apm.lock.yaml" in collapsed(
                frozen.stdout + frozen.stderr
            )
        audit = self.apm(consumer, repo, "audit", "--ci")
        if self.unknown:
            # Security fold 1 (D1): fields this APM does not know are never
            # certified, whatever the stamp; ``x-`` keys never count.
            assert audit.returncode == 1, evidence(audit)
            named = collapsed(audit.stdout + audit.stderr)
            assert f"dependencies[].{DEP_FIELD}" in named, evidence(audit)
            assert VENDOR_FIELD not in named, evidence(audit)
        else:
            assert audit.returncode == 0, evidence(audit)
        converged = _tree(repo)
        again = self.apm(consumer, repo, "install", "--frozen", "--target", TARGETS)
        assert again.returncode == 0, evidence(again)
        assert _tree(repo) == converged


def _deployed_paths(lock: dict) -> set[str]:
    return {
        str(row["value"])
        for row in lock.get("deployments") or []
        if row.get("kind") == "project-relative"
    }


def _assert_bot_result(
    world: BotWorld, actor: Actor, repo: Path, result, newer: str, running: str, *, moved: str
) -> set[str]:
    """Shared oracles after a successful bot run; returns the changed paths."""
    assert result.returncode == 0, evidence(result)
    assert_newer_warning_once(result, newer, running)
    lock = load_yaml(repo / "apm.lock.yaml")
    # CEO ruling D2: a rewrite records the running APM.
    assert lock["apm_version"] == running
    rows = {row["repo_url"]: row for row in lock["dependencies"]}
    kept = "test/beta" if moved == "test/alpha" else "test/alpha"
    assert DEP_FIELD not in rows[moved]
    # Lead ruling 5549-toplevel-unknowns: a moved row drops graph-derived keys.
    assert TOP_FIELD not in lock
    if world.unknown:
        assert lock[VENDOR_FIELD] == "vendor"
        assert rows[kept][DEP_FIELD] == f"dep:{kept}"
    else:
        assert VENDOR_FIELD not in lock and DEP_FIELD not in rows[kept]
    changed = world.changed_paths(repo, actor)
    # The bot writes only its declared set (I5): manifest, lockfile, deployed files
    # and the generated-marking block over them (#3207).
    allowed = {"apm.yml", "apm.lock.yaml", ".gitattributes"} | _deployed_paths(lock)
    assert changed <= allowed, sorted(changed - allowed)
    assert "apm.lock.yaml" in changed
    moved_files = {path for path in changed if moved.split("/")[1] in path}
    if world.ignored:
        assert not moved_files, changed
    else:
        # Committed deploys: the bot's commit must carry the changed files.
        assert len(moved_files) == len(TARGETS.split(",")), changed
    return changed


# (bot, args, declared targets, deploys gitignored, upstream change)
_BOT_RUNS = {
    "dependabot-install-declared-committed": (("install", "--no-frozen"), True, False, "bump"),
    "dependabot-install-target-committed": (
        ("install", "--no-frozen", "--target", TARGETS),
        False,
        False,
        "bump",
    ),
    "dependabot-install-fallback-ignored": (("install", "--no-frozen"), False, True, "bump"),
    "dependabot-install-target-ignored": (
        ("install", "--no-frozen", "--target", TARGETS),
        False,
        True,
        "bump",
    ),
    "dependabot-update-branch-committed": (
        ("update", "--yes", "--target", TARGETS, "test/beta"),
        False,
        False,
        "branch",
    ),
    "dependabot-update-branch-ignored": (
        ("update", "--yes", "--target", TARGETS, "test/beta"),
        False,
        True,
        "branch",
    ),
    "renovate-install-declared-committed": (("install", "--no-frozen"), True, False, "bump"),
    "renovate-install-fallback-ignored": (("install", "--no-frozen"), False, True, "bump"),
    "renovate-maintenance-declared-committed": (("install", "--update"), True, False, "branch"),
    "renovate-maintenance-fallback-ignored": (("install", "--update"), False, True, "branch"),
}


@pytest.mark.parametrize("fields", ["stamp-only", "unknown-fields"])
@pytest.mark.parametrize("run", sorted(_BOT_RUNS))
def test_bot_update_is_verified_by_a_fresh_clone(
    tmp_path: Path, apm_binary_path: Path, run: str, fields: str
) -> None:
    args, declared, ignored, change = _BOT_RUNS[run]
    world = BotWorld(tmp_path, apm_binary_path, declared=declared, ignored=ignored)
    running, newer = world.author_commit(unknown=fields == "unknown-fields")
    if change == "bump":
        world.release_alpha()
    else:
        world.advance_beta()

    bot = world.actor("bot", ci=True)
    repo = world.clone(world.repo, bot)
    if change == "bump":
        manifest = repo / "apm.yml"
        manifest.write_text(
            manifest.read_text("utf-8").replace(ALPHA_OLD, ALPHA_NEW), encoding="utf-8"
        )
    if run.startswith("dependabot"):
        # #16792 reads target names from stdout first; it must stay pure JSON.
        listed = world.apm(bot, repo, "targets", "--json", "--all")
        assert listed.returncode == 0, evidence(listed)
        json.loads(listed.stdout)
    result = world.apm(bot, repo, *args)
    moved = "test/alpha" if change == "bump" else "test/beta"
    _assert_bot_result(world, bot, repo, result, newer, running, moved=moved)
    if not declared and ignored and "--target" not in args:
        assert "using targets recorded in apm.lock.yaml" in collapsed(result.stdout + result.stderr)
    _git(repo, bot.env, "add", "-A")
    _git(repo, bot.env, "commit", "-q", "-m", run)

    world.consumer_converges(repo)


def test_renovate_plain_install_stays_frozen_and_its_tip_works(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Under CI=true plain ``apm install`` is frozen; the printed tip is the fix (step 9)."""
    world = BotWorld(tmp_path, apm_binary_path, declared=True, ignored=False)
    running, newer = world.author_commit()
    world.release_alpha()
    bot = world.actor("bot", ci=True)
    repo = world.clone(world.repo, bot)
    manifest = repo / "apm.yml"
    manifest.write_text(manifest.read_text("utf-8").replace(ALPHA_OLD, ALPHA_NEW), "utf-8")
    before = _tree(repo)

    frozen = world.apm(bot, repo, "install")
    assert frozen.returncode == 1, evidence(frozen)
    output = collapsed(frozen.stdout + frozen.stderr)
    assert "--frozen: apm.lock.yaml is out of sync with apm.yml." in output
    assert NO_FROZEN_TIP in output, evidence(frozen)
    assert "Run 'apm install' to create or repair" not in output
    assert _tree(repo) == before

    hinted = world.apm(bot, repo, "install", "--no-frozen")
    _assert_bot_result(world, bot, repo, hinted, newer, running, moved="test/alpha")


def test_bot_matched_failure_phrases_survive_the_newer_writer_warning(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """T7: Dependabot parses APM stderr; the warning must not mask its phrases.

    ``Authentication failed for`` is pinned at its owner by
    tests/unit/install/test_pipeline_auth_preflight.py (no hermetic host can
    reject credentials here).
    """
    world = BotWorld(tmp_path, apm_binary_path, declared=True, ignored=False)
    running, newer = world.author_commit()
    bot = world.actor("bot", ci=True)
    repo = world.clone(world.repo, bot)
    manifest = repo / "apm.yml"
    manifest.write_text(
        manifest.read_text("utf-8").replace(ALPHA_OLD, "test/alpha#no-such-branch"), "utf-8"
    )
    lock = (repo / "apm.lock.yaml").read_bytes()

    result = world.apm(bot, repo, "install", "--no-frozen")
    assert result.returncode == 1, evidence(result)
    assert_newer_warning_once(result, newer, running)
    output = collapsed(result.stdout + result.stderr)
    assert "Failed to download dependency test/alpha" in output, evidence(result)
    # git's own "Remote branch <ref> not found" passes through from clone paths;
    # this ls-remote path names the missing ref the same way.
    assert re.search(r"'no-such-branch' not found", output), evidence(result)
    assert (repo / "apm.lock.yaml").read_bytes() == lock


def test_dependabot_main_lock_flow_keeps_old_deployed_rows(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Known limit (#5549 section 10/11): ``apm lock`` is not ``apm install``.

    Dependabot main runs ``apm lock`` and commits only apm.yml and
    apm.lock.yaml. ``apm lock`` resolves the new commit but keeps the previous
    deployed rows, and the committed deployed files keep their old bytes, so
    the PR is not self-consistent. This pins today's limit; ``apm lock``
    parity is a follow-up, and bots use ``apm install --no-frozen``.
    """
    world = BotWorld(tmp_path, apm_binary_path, declared=True, ignored=False)
    running, newer = world.author_commit()
    world.release_alpha()
    bot = world.actor("bot", ci=False)
    repo = world.clone(world.repo, bot)
    manifest = repo / "apm.yml"
    manifest.write_text(manifest.read_text("utf-8").replace(ALPHA_OLD, ALPHA_NEW), "utf-8")
    old_rows = load_yaml(repo / "apm.lock.yaml")["deployments"]

    result = world.apm(bot, repo, "lock")
    assert result.returncode == 0, evidence(result)
    assert_newer_warning_once(result, newer, running)
    lock = load_yaml(repo / "apm.lock.yaml")
    rows = {row["repo_url"]: row for row in lock["dependencies"]}
    assert rows["test/alpha"]["resolved_ref"] == "v1.1.0"
    # The limit: deployed rows (and the committed files) still describe v1.0.0.
    assert [row["content_hash"] for row in lock["deployments"]] == [
        row["content_hash"] for row in old_rows
    ]
    assert world.changed_paths(repo, bot) == {"apm.yml", "apm.lock.yaml"}
    _git(repo, bot.env, "add", "apm.yml", "apm.lock.yaml")
    _git(repo, bot.env, "commit", "-q", "-m", "dependabot: apm lock")

    # A consumer's frozen gate does not accept the lock-only PR (I3: both agree).
    consumer = world.actor("consumer", ci=True)
    clone = world.clone(repo, consumer)
    frozen = world.apm(consumer, clone, "install", "--frozen")
    audit = world.apm(consumer, clone, "audit", "--ci")
    assert frozen.returncode == 1, evidence(frozen)
    assert audit.returncode == 1, evidence(audit)
