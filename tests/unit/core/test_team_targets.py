"""apm targets add/remove: the team set in apm.yml, edited in place (#5955)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.core.errors import UnknownTargetError
from apm_cli.core.team_targets import add_team_target, remove_team_target

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I2", "P-INV-I5")]

_MANIFEST = (
    "# The team project.\n"
    "name: team  # display name\n"
    "version: 1.0.0\n"
    "targets: [claude] # harnesses the team commits\n"
    "dependencies:\n"
    "  apm:\n"
    "    - path: ./packages/review  # shared skill\n"
)


def _project(tmp_path: Path, text: str = _MANIFEST) -> Path:
    # LF bytes on every platform: APM writes apm.yml deterministically as LF.
    (tmp_path / "apm.yml").write_text(text, encoding="utf-8", newline="\n")
    return tmp_path


def test_add_then_remove_keeps_every_comment_and_key_in_order(tmp_path: Path) -> None:
    """A flow list keeps every comment and key; only the spacing before an inline comment
    may move (known gap targets-flow-list-comment-column)."""
    root = _project(tmp_path)
    original = (root / "apm.yml").read_text(encoding="utf-8")

    team, _ = add_team_target(root, ["cursor"])
    added = (root / "apm.yml").read_text(encoding="utf-8")
    team_after, _ = remove_team_target(root, ["cursor"])

    assert team == ["claude", "cursor"] and team_after == ["claude"]
    assert "targets: [claude, cursor] # harnesses the team commits" in added
    assert "    - path: ./packages/review  # shared skill" in added
    restored = (root / "apm.yml").read_text(encoding="utf-8")
    assert [line.split() for line in restored.splitlines()] == [
        line.split() for line in original.splitlines()
    ]


_COMMENTED = (
    "# The team project.\n"
    "name: team\n"
    "# harnesses the team commits\n"
    "targets:\n"
    "  - claude  # Ana's harness\n"
    "  - copilot # CI\n"
    "\n"
    "# shared skills\n"
    "dependencies:\n"
    "  apm: []\n"
)


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_add_then_remove_is_byte_identical_with_inline_comments(
    tmp_path: Path, newline: str
) -> None:
    """A block list keeps every comment byte for byte, in the file's own line endings
    (a flow list's comment column may move; see the test above)."""
    (tmp_path / "apm.yml").write_bytes(_COMMENTED.replace("\n", newline).encode("utf-8"))
    root = tmp_path
    original = (root / "apm.yml").read_bytes()

    add_team_target(root, ["cursor"])
    added = (root / "apm.yml").read_bytes().decode("utf-8")
    remove_team_target(root, ["cursor"])

    assert f"  - claude  # Ana's harness{newline}" in added and f"  - cursor{newline}" in added
    assert (root / "apm.yml").read_bytes() == original


def test_adding_a_team_target_twice_changes_nothing(tmp_path: Path) -> None:
    root = _project(tmp_path)
    original = (root / "apm.yml").read_bytes()

    team, unchanged = add_team_target(root, ["claude"])

    assert (team, unchanged) == (["claude"], ["claude"])
    assert (root / "apm.yml").read_bytes() == original


def test_an_unknown_harness_is_refused_with_the_known_names(tmp_path: Path) -> None:
    root = _project(tmp_path)
    original = (root / "apm.yml").read_bytes()

    with pytest.raises(UnknownTargetError, match=r"claude") as refused:
        add_team_target(root, ["not-a-harness"])

    assert "not-a-harness" in str(refused.value)
    assert (root / "apm.yml").read_bytes() == original


def test_a_singular_target_is_folded_into_the_team_list(tmp_path: Path) -> None:
    root = _project(tmp_path, "name: team\nversion: 1.0.0\ntarget: claude\n")

    team, _ = add_team_target(root, ["copilot"])

    text = (root / "apm.yml").read_text(encoding="utf-8")
    assert team == ["claude", "copilot"]
    assert "target:" not in text.replace("targets:", "")
    assert "targets:" in text and "copilot" in text


def test_a_singular_token_without_a_targets_spelling_refuses_the_add(
    tmp_path: Path, monkeypatch
) -> None:
    """`target: claude,intellij` has no targets: list; the add refuses, apm.yml untouched."""
    from click.testing import CliRunner

    from apm_cli.commands.targets import targets

    root = _project(tmp_path, "name: team\nversion: 1.0.0\ntarget: claude,intellij\n")
    original = (root / "apm.yml").read_bytes()
    monkeypatch.chdir(root)

    result = CliRunner().invoke(targets, ["add", "cursor"])

    assert result.exit_code != 0, result.output
    assert "intellij" in result.output
    assert (root / "apm.yml").read_bytes() == original


def test_a_bare_add_names_the_fix_and_writes_nothing(tmp_path: Path, monkeypatch) -> None:
    """Until the team set can be inferred, `apm targets add` with no names refuses."""
    from click.testing import CliRunner

    from apm_cli.commands.targets import targets

    root = _project(tmp_path)
    original = (root / "apm.yml").read_bytes()
    monkeypatch.chdir(root)

    result = CliRunner().invoke(targets, ["add"])

    assert result.exit_code == 2, result.output
    assert "No harnesses named: name at least one to add, for example cursor" in " ".join(
        result.output.split()
    ), result.output
    assert (root / "apm.yml").read_bytes() == original


def test_an_enabled_experimental_harness_joins_the_team_set(tmp_path: Path) -> None:
    """The team set takes what a manifest targets: list takes, enabled flags included."""
    from apm_cli.core import experimental

    root = _project(tmp_path)
    experimental.enable("openclaw")
    try:
        team, _ = add_team_target(root, ["openclaw"])
    finally:
        experimental.disable("openclaw")

    assert team == ["claude", "openclaw"]
    assert "targets: [claude, openclaw]" in (root / "apm.yml").read_text(encoding="utf-8")


def test_a_disabled_experimental_harness_is_refused_with_the_enable_hint(
    tmp_path: Path, monkeypatch
) -> None:
    from click.testing import CliRunner

    from apm_cli.commands.targets import targets

    root = _project(tmp_path)
    original = (root / "apm.yml").read_bytes()
    monkeypatch.chdir(root)

    result = CliRunner().invoke(targets, ["add", "openclaw"])

    assert result.exit_code == 2, result.output
    assert "Unknown target 'openclaw'" in result.output
    assert "apm experimental enable openclaw" in result.output
    assert (root / "apm.yml").read_bytes() == original


@pytest.mark.parametrize(
    ("text", "names", "declared"),
    [
        (_MANIFEST, ["claude"], "# harnesses the team commits"),
        ("name: team\nversion: 1.0.0\ntarget: claude  # one\n", ["claude"], "version: 1.0.0"),
    ],
    ids=["last-of-list", "singular"],
)
def test_removing_the_last_team_harness_declares_the_empty_team(
    tmp_path: Path, monkeypatch, text: str, names: list[str], declared: str
) -> None:
    """Inverted pin (req-mf-030): removing the last team harness writes `targets: []`,
    and keeps the rest of apm.yml (*declared* is one kept line or comment)."""
    from click.testing import CliRunner

    from apm_cli.commands.targets import targets

    root = _project(tmp_path, text)
    monkeypatch.chdir(root)

    result = CliRunner().invoke(targets, ["remove", *names])

    assert result.exit_code == 0, result.output
    assert "none (the team commits no harness files)" in result.output
    written = (root / "apm.yml").read_text(encoding="utf-8")
    assert "targets: []" in written and declared in written
    assert "target:" not in written.replace("targets:", "")


@pytest.mark.parametrize(
    "undeclared", ["", "target: null\n", "target:\n"], ids=["omitted", "null", "empty"]
)
def test_removing_from_an_undeclared_team_is_refused_and_writes_nothing(
    tmp_path: Path, monkeypatch, undeclared: str
) -> None:
    """Inverted pin: with no team set declared there is nothing to remove; apm.yml keeps its bytes.

    A legacy ``target:`` whose value is null declares no team either (#6923 Copilot,
    team_targets.py:83): it is never rewritten to ``targets: []``, which would turn
    autodetect into an empty team."""
    from click.testing import CliRunner

    from apm_cli.commands.targets import targets

    root = _project(tmp_path, f"name: team\nversion: 1.0.0\n{undeclared}")
    original = (root / "apm.yml").read_bytes()
    monkeypatch.chdir(root)

    result = CliRunner().invoke(targets, ["remove", "claude"])

    assert result.exit_code == 2, result.output
    assert "apm.yml declares no team targets" in result.output
    # #6608 review :347: an inferred team harness can't be turned off for one clone,
    # so the refusal never offers a personal opt-out.
    text = " ".join(result.output.split())
    assert "it cannot be turned off for one clone." in text, result.output
    assert (
        "To change which harnesses the team uses, declare them under targets: in apm.yml."
    ) in text, result.output
    assert "--local" not in result.output, result.output
    assert (root / "apm.yml").read_bytes() == original


@pytest.mark.parametrize(
    ("manifest", "flag", "inferred", "expected"),
    [
        pytest.param(None, None, None, ((), (), "legacy"), id="legacy-detect"),
        pytest.param(None, "cursor", None, (("cursor",), (), "legacy"), id="legacy-flag"),
        pytest.param(["claude"], None, None, (("claude",), (), "declared"), id="declared"),
        pytest.param(["claude"], "cursor", None, ((), ("cursor",), "declared"), id="outside"),
        pytest.param(
            None,
            None,
            {"claude", "copilot"},
            (("claude", "copilot"), (), "inferred"),
            id="inferred",
        ),
        pytest.param(
            None, "cursor", {"claude"}, ((), ("cursor",), "inferred"), id="inferred-outside"
        ),
    ],
)
def test_split_declared_targets_modes(manifest, flag, inferred, expected) -> None:
    """Owner table: team, outside and mode of every selection the split decides."""
    from types import SimpleNamespace

    from apm_cli.core.target_detection import split_declared_targets

    team = None if inferred is None else SimpleNamespace(team=frozenset(inferred), source="i")
    split = split_declared_targets(manifest, flag, team)

    assert (split.team, split.outside, split.mode) == expected


def test_a_project_empty_team_still_takes_a_target_flag(tmp_path: Path) -> None:
    """Negative control for the user-scope refusal: at project scope `targets: []`
    with `--target claude` is no error; the flag selects the harness."""
    from apm_cli.core.target_detection import FLAG_TARGET_SOURCE, resolve_effective_target_decision

    decision = resolve_effective_target_decision(
        tmp_path, explicit_target="claude", manifest_target=[], create_config=False
    )

    assert (decision.value, decision.source) == ("claude", FLAG_TARGET_SOURCE)


def test_an_empty_team_keeps_the_prior_lock_records_and_adds_none() -> None:
    """Amendment 0.1.89 req-mf-030 (c): with ``targets: []`` the team lock keeps every
    record the prior lockfile holds, even one this run did not make (its harness is now
    the developer's own), plus non-harness owners; a new harness record is never added."""
    from types import SimpleNamespace

    from apm_cli.core.target_detection import lock_records_for, split_declared_targets

    def record(target: str) -> SimpleNamespace:
        return SimpleNamespace(locator=SimpleNamespace(target=target))

    prior = {"claude:.claude/skills/review": record("claude")}
    run = {"cursor:.cursor/rules/review.mdc": record("cursor"), "mcp:review": record("mcp")}
    split = split_declared_targets([], None)

    kept = lock_records_for(split, run, prior)

    assert split.mode == "declared" and split.declared == ()
    assert set(kept) == {"claude:.claude/skills/review", "mcp:review"}
    assert kept["claude:.claude/skills/review"] is prior["claude:.claude/skills/review"]


def test_a_user_scope_split_is_legacy_whatever_the_user_manifest_declares() -> None:
    """Team targets are a project-manifest concept: -g never refuses or filters (#5955)."""
    from apm_cli.core.target_detection import split_declared_targets

    split = split_declared_targets(["copilot"], "claude", user_scope=True)

    assert (split.mode, split.team, split.outside) == ("legacy", ("claude",), ())
    assert split_declared_targets(["copilot"], "claude").outside == ("claude",)


@pytest.mark.parametrize(
    ("declared", "flag", "team", "outside"),
    [
        (["copilot"], "agents", ("copilot",), ()),
        (["copilot"], "agy", (), ("antigravity",)),
        (["claude", "copilot"], "all", ("claude", "copilot"), None),
    ],
    ids=["alias-selects-the-team-harness", "alias-outside", "all-is-every-harness"],
)
def test_the_split_compares_the_profiles_the_run_deploys(declared, flag, team, outside) -> None:
    """--target is split by the harnesses it deploys, so the lock never drops a
    deployed harness's record silently (all) and an alias of a team harness is in."""
    from apm_cli.core.target_detection import EffectiveTargetDecision, split_declared_targets

    split = split_declared_targets(declared, flag)

    deployed = set(EffectiveTargetDecision([flag], "--target flag").canonical_targets)
    assert split.team == team
    assert set(split.team) | set(split.outside) == deployed
    if outside is not None:
        assert split.outside == outside


@pytest.mark.parametrize(
    ("text", "removed", "team"),
    [
        pytest.param(
            "name: p\ntargets:\n  - claude\n# a trailing user comment\n",
            ["claude"],
            [],
            id="emptied-trailing-comment",
        ),
        pytest.param(
            "name: p\ntargets:\n  - claude  # mine\n# kept note\nversion: 1.0.0\n",
            ["claude"],
            [],
            id="emptied-before-next-key",
        ),
        pytest.param(
            "name: p\ntargets:\n  - claude  # c\n  - copilot  # k\n# tail\nversion: 1.0.0\n",
            ["copilot"],
            ["claude"],
            id="last-item-dropped",
        ),
        pytest.param(
            "name: p\ntargets:\n  - claude  # c\n# between\n  - copilot  # k\nversion: 1.0.0\n",
            ["claude"],
            ["copilot"],
            id="first-item-dropped",
        ),
    ],
)
def test_a_removal_never_drops_a_user_comment(
    tmp_path: Path, text: str, removed: list[str], team: list[str]
) -> None:
    """S1 (QL, #6613 code): ruamel stores the text after a list item on that item, so
    the writer moves a dropped item's comments instead of deleting them; apm.yml stays
    valid YAML with the edited team set."""
    import yaml

    root = _project(tmp_path, text)

    team_after, _ = remove_team_target(root, removed)

    written = (root / "apm.yml").read_text(encoding="utf-8")
    comments = [line[line.index("#") :] for line in text.splitlines() if "#" in line]
    assert team_after == team
    assert [c for c in comments if c not in written] == [], written
    assert yaml.safe_load(written)["targets"] == team


@pytest.mark.parametrize(
    ("append", "expected"),
    [
        pytest.param(["cursor"], "targets:\n  - cursor\n# kept note\n", id="all-dropped-one-added"),
        pytest.param([], "targets: []\n# kept note\n", id="all-dropped-none-added"),
    ],
)
def test_a_block_list_emptied_then_refilled_stays_block(
    tmp_path: Path, append: list[str], expected: str
) -> None:
    """S1 (PGM review): the writer picks flow style only for a list still empty after
    its additions; a block list whose items are all replaced stays block, and the
    dropped item's comment survives either way."""
    from apm_cli.utils.yaml_io import drop_sequence_items, load_yaml_roundtrip, yaml_roundtrip_for

    path = tmp_path / "apm.yml"
    path.write_text("name: p\ntargets:\n  - claude\n# kept note\n", encoding="utf-8", newline="\n")
    data = load_yaml_roundtrip(path)

    drop_sequence_items(data, "targets", lambda item: False, append)

    assert yaml_roundtrip_for(path, data) == "name: p\n" + expected


def test_a_failed_removal_restores_a_save_made_before_the_edit_read(tmp_path: Path) -> None:
    """S1 (QL 22:24; residual of t5a step D): the command snapshots apm.yml, the user
    saves it, then the edit reads and rewrites it and the command fails. The restore
    puts back the bytes the edit read, so the user's save is kept, not the snapshot."""
    from apm_cli.core.team_targets import restore_team_manifest, team_manifest_bytes

    root = _project(tmp_path, "name: p\ntargets:\n  - claude\n")
    original = team_manifest_bytes(root)
    saved = "name: p\ntargets:\n  - claude\n# the user's save\n"
    (root / "apm.yml").write_text(saved, encoding="utf-8", newline="\n")
    remove_team_target(root, ["claude"])

    restored = restore_team_manifest(root, original)

    assert restored is True
    assert (root / "apm.yml").read_text(encoding="utf-8") == saved


# #6998: a removal stages apm.yml and publishes it later (with the lockfile commit).
# A save made in between is kept (QL ruling R) or, when it touched targets: or no
# longer parses, refused with apm.yml as the user saved it.
def _staged_removal(tmp_path: Path, saved: str):
    from apm_cli.core.team_targets import stage_team_target_removal

    project = _project(tmp_path, _MANIFEST.replace("[claude]", "[claude, cursor]"))
    _team, _unchanged, publish = stage_team_target_removal(project, ["cursor"])
    (project / "apm.yml").write_text(saved, encoding="utf-8", newline="\n")
    return project, publish


def test_a_save_made_before_the_publish_is_kept_and_the_removal_lands(tmp_path: Path) -> None:
    saved = _MANIFEST.replace("[claude]", "[claude, cursor]") + "# the user's note\n"
    project, publish = _staged_removal(tmp_path, saved)

    publish()

    text = (project / "apm.yml").read_text(encoding="utf-8")
    assert text.count("# the user's note\n") == 1
    assert "targets: [claude] " in text and "cursor" not in text
    assert publish.kept_save


@pytest.mark.parametrize(
    "saved",
    [
        pytest.param(_MANIFEST.replace("[claude]", "[claude, cursor, codex]"), id="targets"),
        pytest.param(_MANIFEST + "targets: [unclosed\n", id="unparseable"),
    ],
)
def test_a_save_the_removal_cannot_apply_over_refuses_and_keeps_it(
    tmp_path: Path, saved: str
) -> None:
    from apm_cli.core.team_targets import TeamSetChangedError

    project, publish = _staged_removal(tmp_path, saved)

    with pytest.raises(TeamSetChangedError, match="changed while"):
        publish()

    assert (project / "apm.yml").read_text(encoding="utf-8") == saved


def test_a_save_over_a_sealed_manifest_is_kept_and_the_removal_lands(tmp_path: Path) -> None:
    """The command sealed apm.yml's pre-command bytes; the re-read renders the save."""
    from apm_cli.core.team_targets import stage_team_target_removal
    from apm_cli.utils import sealed_files

    before = _MANIFEST.replace("[claude]", "[claude, cursor]")
    project = _project(tmp_path, before)
    manifest = project / "apm.yml"
    sealed_files.seal_image(project, {"apm.yml": before.encode()}, {})
    try:
        _team, _unchanged, publish = stage_team_target_removal(project, ["cursor"])
        manifest.write_text(before + "# the user's note\n", encoding="utf-8", newline="\n")

        publish()
    finally:
        sealed_files.unseal_image(project)

    text = manifest.read_text(encoding="utf-8")
    assert text.count("# the user's note\n") == 1
    assert "targets: [claude] " in text and "cursor" not in text
    assert publish.kept_save
