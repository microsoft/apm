"""Malformed marketplace source paths are refused by name on every route (#5635).

PROMISE: P-OWN-marketplace-source-admission -- one validator decides every
remote source path, packed and legacy (github, git-subdir, gitlab, url). A
path that is not a non-empty string (``0``, ``false``, ``[]``, ``{}``), holds a
control character, or has a dot or traversal segment (``..``, ``%2e%2e``) is
refused: exit 1, a message naming the plugin, and nothing installed. It never
installs the repository root and never surfaces an unnamed ``AttributeError``.
Empty segments collapse (regent ruling, amended #5635 record): ``packages//tool``
installs ``packages/tool`` with the same lock key as ``packages/tool``. A blank
or whitespace-only value is absent, as in v0.39.2: the root installs, with one
``[!]`` line naming the field.
PROMISE: P-LAW-transaction.failed_command_preserves_state -- the refused
install leaves apm.yml, the lockfile and the deployed tree as they were.

CELL: OP=install SRC=marketplace(packed qualified | legacy in-marketplace)
PATH=falsy non-string | control char | dot segment | %2e | empty segment (collapses),
plus valid legacy ``path`` and ``subdir`` controls.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.integration._marketplace_pack_kit import (
    HOST,
    MarketplacePackWorld,
    lock_dep,
    output,
    remote_url,
    skill_md,
    tree_bytes,
    write,
)
from tests.utils.lifecycle_state import LifecycleStateSnapshot

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-OWN-marketplace-source-admission",
        "P-LAW-transaction.failed_command_preserves_state",
        "P-LAW-idempotency.byte_stable",
        "P-LAW-source.ref_cache_coherent",
    ),
]

_CATALOG = ".claude-plugin/marketplace.json"
_SUBDIR = "packages/tool"
_IN_MARKET = "acme/market"
_PACKED_REPO = f"{HOST}/acme/market"

REFUSED = {
    "packed-github-zero": {"source": "github", "repo": _PACKED_REPO, "path": 0},
    "packed-url-empty-list": {"source": "url", "url": remote_url("market"), "path": []},
    "packed-gitlab-false": {"source": "gitlab", "repo": _PACKED_REPO, "subdir": False},
    "legacy-github-false": {"source": "github", "repo": _IN_MARKET, "path": False},
    "legacy-git-subdir-empty-dict": {"source": "git-subdir", "repo": _IN_MARKET, "subdir": {}},
    "legacy-github-dot-dot": {"source": "github", "repo": _IN_MARKET, "path": "packages/../tool"},
    "legacy-git-subdir-nul": {
        "source": "git-subdir",
        "repo": _IN_MARKET,
        "subdir": "packages/\x00tool",
    },
    "legacy-gitlab-percent-dot": {
        "source": "gitlab",
        "repo": _IN_MARKET,
        "path": "packages/%2e%2e/tool",
    },
}

# ``packages//tool`` on each unqualified legacy route; it installed before #5635.
COLLAPSED = {
    "github": {"source": "github", "repo": _IN_MARKET, "path": "packages//tool"},
    "git-subdir": {"source": "git-subdir", "repo": _IN_MARKET, "subdir": "packages//tool"},
    "gitlab": {"source": "gitlab", "repo": _IN_MARKET, "path": "packages//tool"},
}

# Blank and whitespace-only values are absent (regent ruling): the root, one [!].
# A source without a path names its repository root, so each names the world's
# own host: an unqualified ``acme/market`` root would be github.com.
BLANK = {
    "packed-url-spaces": {"source": "url", "url": remote_url("market"), "path": "   "},
    "qualified-gitlab-tab": {"source": "gitlab", "repo": _PACKED_REPO, "subdir": " \t "},
    "qualified-github-blank": {"source": "github", "repo": _PACKED_REPO, "path": ""},
}

# Every cell runs sealed: git rewrites serve the world's repositories, and any
# HTTP(S) egress (github.com included) hits a dead proxy and fails the cell.
_DEAD_PROXY = "http://127.0.0.1:9"


def _sealed(world: MarketplacePackWorld) -> None:
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        world.env[name] = _DEAD_PROXY
    for name in ("NO_PROXY", "no_proxy"):
        world.env.pop(name, None)


def _catalog(source: dict, others: dict) -> str:
    plugins = [
        {"name": name, "description": "d", "source": plugin_source}
        for name, plugin_source in {"tool": source, **others}.items()
    ]
    return json.dumps({"name": "market", "owner": {"name": "acme"}, "plugins": plugins}, indent=2)


def _market(world: MarketplacePackWorld, source: dict, **others: dict):
    """Publish a marketplace repository holding a root package, ``packages/tool``
    and a catalog whose plugin ``tool`` has *source* (plus *others* by name)."""
    tree = world.isolated.package_root / "market"
    write(tree / "apm.yml", "name: market\nversion: 1.0.0\ndescription: root\n")
    write(tree / ".apm" / "skills" / "root-skill" / "SKILL.md", skill_md("root-skill"))
    tool = tree / _SUBDIR
    write(tool / "apm.yml", "name: tool\nversion: 1.0.0\ndescription: tool\n")
    write(tool / ".apm" / "skills" / "tool-skill" / "SKILL.md", skill_md("tool-skill"))
    write(tree / _CATALOG, _catalog(source, others) + "\n")
    repository, _ = world.publish("market", tree)
    _sealed(world)  # publish rebuilt the env
    return repository


def _consumer(world: MarketplacePackWorld, name: str) -> Path:
    project = world.consumer(name, targets=("copilot",))
    world.apm(
        project, "marketplace", "add", remote_url("market"), "--name", "mk", "--path", _CATALOG
    )
    return project


def _skills(project: Path) -> list[str]:
    return sorted(
        rel
        for rel in tree_bytes(project, exclude=(".git", "apm_modules"))
        if rel.endswith("/SKILL.md")
    )


@pytest.mark.parametrize("source", REFUSED.values(), ids=REFUSED.keys())
def test_malformed_source_path_is_refused_by_name(
    tmp_path: Path, apm_binary_path: Path, source: dict
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    _market(world, source)
    project = _consumer(world, "refused")
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))
    modules_before = (
        tree_bytes(project / "apm_modules") if (project / "apm_modules").exists() else None
    )

    result = world.apm(project, "install", "tool@mk", expect=None)

    text = output(result)
    assert result.returncode == 1, text
    assert "Plugin 'tool' has an invalid" in text, text
    assert "Traceback" not in text and "AttributeError" not in text, text
    assert _skills(project) == [], _skills(project)
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before
    # Nothing cloned or materialized: apm_modules is absent, or byte-identical.
    modules = project / "apm_modules"
    modules_after = tree_bytes(modules) if modules.exists() else None
    assert modules_after == modules_before, sorted(modules_after or {})


@pytest.mark.parametrize("key", ["path", "subdir"])
def test_valid_legacy_subdirectory_still_installs(
    tmp_path: Path, apm_binary_path: Path, key: str
) -> None:
    """``subdir`` is the documented legacy github field: it now installs the subdirectory."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    _market(world, {"source": "github", "repo": _IN_MARKET, key: _SUBDIR})
    project = _consumer(world, "valid")

    result = world.apm(project, "install", "tool@mk", expect=None)

    assert result.returncode == 0, output(result)
    skills = _skills(project)
    assert any(rel.endswith("/tool-skill/SKILL.md") for rel in skills), skills
    assert not any(rel.endswith("/root-skill/SKILL.md") for rel in skills), skills


@pytest.mark.parametrize("source", COLLAPSED.values(), ids=COLLAPSED.keys())
def test_empty_segment_collapses_to_one_lock_key(
    tmp_path: Path, apm_binary_path: Path, source: dict
) -> None:
    """``packages//tool`` installs ``packages/tool``, keyed like ``packages/tool``.

    A consumer whose catalog still says ``//`` (and whose v0.39.2 lock, written by
    a parser that dropped empty segments, says ``packages/tool``) keeps working:
    a re-install is a no-op and ``audit --ci`` is green.
    """
    plain = {**source, **{k: _SUBDIR for k in ("path", "subdir") if k in source}}
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    _market(world, source, plain=plain)
    project = _consumer(world, "collapsed")
    control = _consumer(world, "plain")

    world.apm(project, "install", "tool@mk")
    world.apm(control, "install", "plain@mk")

    skills = _skills(project)
    assert any(rel.endswith("/tool-skill/SKILL.md") for rel in skills), skills
    assert not any(rel.endswith("/root-skill/SKILL.md") for rel in skills), skills
    row = lock_dep(world.lock(project), _IN_MARKET, _SUBDIR)
    plain_row = lock_dep(world.lock(control), _IN_MARKET, _SUBDIR)
    assert (row["virtual_path"], row["resolved_commit"]) == (
        plain_row["virtual_path"],
        plain_row["resolved_commit"],
    )
    settled = LifecycleStateSnapshot.capture(project, targets=("copilot",))
    again = world.apm(project, "install", expect=None)
    assert again.returncode == 0, output(again)
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == settled
    audit = world.apm(project, "audit", "--ci", expect=None)
    assert audit.returncode == 0, output(audit)


def test_a_v0392_root_lock_for_a_legacy_subdir_entry_migrates_on_update(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Upgrade note (#5669, R150b): ``apm update`` migrates a v0.39.2 root lock.

    v0.39.2 ignored a legacy github ``subdir`` and declared and locked the root.
    The first catalog stands in for that resolution: the repository root, named
    on the world's host (an unqualified root would be github.com). The second is
    the entry as written: the same repository with ``subdir``. A plain install
    replays the v0.39.2 lock unchanged (lock-first replay, #3911). ``apm update``
    names the migration once, adds ``path:`` to the apm.yml entry (every other
    byte unchanged), deploys ``packages/tool``, retires the root's files and
    leaves one lock key; a second update is a no-op.
    """
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    repository = _market(world, {"source": "github", "repo": _PACKED_REPO})
    project = _consumer(world, "upgrade")
    world.apm(project, "install", "tool@mk")
    assert any(rel.endswith("/root-skill/SKILL.md") for rel in _skills(project))
    assert lock_dep(world.lock(project), _IN_MARKET).get("virtual_path") is None
    manifest = (project / "apm.yml").read_text(encoding="utf-8")
    git_line = next(line for line in manifest.splitlines(keepends=True) if "git:" in line)
    entry = {"source": "github", "repo": _PACKED_REPO, "subdir": _SUBDIR}
    write(repository.worktree / _CATALOG, _catalog(entry, {}) + "\n")
    world.repos.commit(repository, message="the entry as written: subdir")
    settled = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    replay = world.apm(project, "install", expect=None)

    assert replay.returncode == 0, output(replay)
    stale = f"{HOST}/{_IN_MARKET} is a stale repository root for tool@mk"
    assert output(replay).count(stale) == 1, output(replay)
    assert "Run 'apm update' to migrate it to the catalog's subdirectory." in output(replay), (
        output(replay)
    )
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == settled

    updated = world.apm(project, "update", "--yes", expect=None)

    assert updated.returncode == 0, output(updated)
    named = [line for line in updated.stdout.splitlines() if "Migrating tool@mk" in line]
    assert len(named) == 1 and "[i]" in named[0], output(updated)
    indent = " " * (len(git_line) - len(git_line.lstrip()) + 2)
    expected = manifest.replace(git_line, f'{git_line}{indent}path: "{_SUBDIR}"\n', 1)
    assert (project / "apm.yml").read_text(encoding="utf-8") == expected
    skills = _skills(project)
    assert any(rel.endswith("/tool-skill/SKILL.md") for rel in skills), (skills, output(updated))
    assert not any(rel.endswith("/root-skill/SKILL.md") for rel in skills), (
        skills,
        output(updated),
    )
    rows = [row for row in world.lock(project)["dependencies"] if row["repo_url"] == _IN_MARKET]
    assert [row.get("virtual_path") for row in rows] == [_SUBDIR], rows
    # I2: the migrated state is converged; a second update and an install change no bytes.
    settled = LifecycleStateSnapshot.capture(project, targets=("copilot",))
    for command in (("update", "--yes"), ("install",), ("install", "--frozen"), ("audit", "--ci")):
        again = world.apm(project, *command, expect=None)
        assert again.returncode == 0, (command, output(again))
        assert "Migrating" not in output(again), (command, output(again))
        assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == settled, command


@pytest.mark.parametrize("source", BLANK.values(), ids=BLANK.keys())
def test_blank_source_path_installs_the_root_with_one_warning(
    tmp_path: Path, apm_binary_path: Path, source: dict
) -> None:
    """v0.39.2 installed the root for a blank path; it still does, warned once."""
    field = "subdir" if "subdir" in source else "path"
    absent = {key: value for key, value in source.items() if key != field}
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    _market(world, source, absent=absent)
    project = _consumer(world, "blank")
    control = _consumer(world, "absent")

    result = world.apm(project, "install", "tool@mk", expect=None)
    world.apm(control, "install", "absent@mk")

    text = result.stdout + result.stderr
    assert result.returncode == 0, output(result)
    warned = [line for line in text.splitlines() if "has a blank" in line]
    assert len(warned) == 1 and "[!]" in warned[0], warned
    assert f"'{field}'" in warned[0], warned
    skills = _skills(project)
    assert any(rel.endswith("/root-skill/SKILL.md") for rel in skills), skills
    assert not any(rel.endswith("/tool-skill/SKILL.md") for rel in skills), skills
    row = lock_dep(world.lock(project), _IN_MARKET)
    absent_row = lock_dep(world.lock(control), _IN_MARKET)
    assert (row.get("virtual_path"), row["resolved_commit"]) == (
        absent_row.get("virtual_path"),
        absent_row["resolved_commit"],
    )


def test_a_blank_field_warns_once_on_the_console_from_apm_yml_and_update(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The blank-field warning reaches the console as one [!] line with its remedy.

    A plain ``apm install`` (from apm.yml) and ``apm update`` resolve through the
    dependency resolver, not the named-install path: the warning must still be
    one ``[!]`` line, never a raw ``WARNING apm_cli.`` log line.
    """
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    _market(world, {"source": "github", "repo": _PACKED_REPO, "path": "  "})
    project = world.consumer(
        "declared", targets=("copilot",), deps=[{"name": "tool", "marketplace": "mk"}]
    )
    world.apm(
        project, "marketplace", "add", remote_url("market"), "--name", "mk", "--path", _CATALOG
    )

    for command in (("install",), ("update", "--yes")):
        result = world.apm(project, *command, expect=None)

        text = result.stdout + result.stderr
        assert result.returncode == 0, (command, output(result))
        warned = [line for line in text.splitlines() if "has a blank" in line]
        assert len(warned) == 1 and "[!]" in warned[0], (command, warned)
        assert "'path'" in warned[0], (command, warned)
        assert "Remove it, or set the plugin's subdirectory." in output(result), command
        assert "WARNING apm_cli." not in text, (command, output(result))
    skills = _skills(project)
    assert any(rel.endswith("/root-skill/SKILL.md") for rel in skills), skills
