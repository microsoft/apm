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
    ("text", "names"),
    [
        (_MANIFEST, ["claude"]),
        ("name: team\nversion: 1.0.0\ntarget: claude  # one\n", ["claude"]),
        ("name: team\nversion: 1.0.0\n", ["claude"]),
    ],
    ids=["last-of-list", "singular", "undeclared"],
)
def test_removing_the_last_team_harness_is_refused_and_writes_nothing(
    tmp_path: Path, monkeypatch, text: str, names: list[str]
) -> None:
    """`targets: []` is not a valid team set until #6609, so remove never writes it."""
    from click.testing import CliRunner

    from apm_cli.commands.targets import targets

    root = _project(tmp_path, text)
    original = (root / "apm.yml").read_bytes()
    monkeypatch.chdir(root)

    result = CliRunner().invoke(targets, ["remove", *names])

    assert result.exit_code == 2, result.output
    assert "A team needs at least one harness" in result.output
    assert "apm.yml targets: empty" in result.output
    # #6608 review :347: a team harness can't be turned off for one clone, so the
    # remedy names the team-set constraint and never a personal opt-out.
    text = " ".join(result.output.split())
    assert (
        "Add the harness the team uses instead before removing this one; a team "
        "harness deploys for everyone, so it cannot be turned off for one clone."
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
