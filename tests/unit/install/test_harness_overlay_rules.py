"""The personal harness overlay owner's rules: source order, the joint plan, wording (#5955).

Cells here need no git repository of their own; the owner's git probes run in
plain temporary folders, isolated from the clone the suite runs in.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.core.target_detection import TargetSplit
from apm_cli.install import harness_overlay as overlay
from apm_cli.install.harness_overlay import PersonalChoice, PlannedOutput

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]


_HOST_ROOT = Path(__file__).resolve().parents[3]


def _host_exclude() -> Path | None:
    git = _HOST_ROOT / ".git"
    if git.is_dir():
        return git / "info" / "exclude"
    if git.is_file():  # a worktree: its exclude lives in the common git dir
        pointer = git.read_text(encoding="utf-8").split(":", 1)[1].strip()
        return (_HOST_ROOT / pointer).resolve().parents[1] / "info" / "exclude"
    return None


@pytest.fixture(autouse=True)
def host_safe_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """No cell may touch the git dir of the clone the suite runs in (QL host safety).

    Inherited GIT_* routing is dropped and git discovery stops at tmp_path; the
    host clone's shared info/exclude must keep its bytes.
    """
    import os

    for name in [n for n in os.environ if n.startswith("GIT_")]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("HOME", str(tmp_path / "host-home"))
    exclude = _host_exclude()
    before = exclude.read_bytes() if exclude is not None and exclude.is_file() else None
    yield
    after = exclude.read_bytes() if exclude is not None and exclude.is_file() else None
    assert after == before, f"a cell changed the host clone's exclude file {exclude}"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    return home


def _plain(root: Path) -> Path:
    """A minimal git checkout written by hand (this module spawns no process)."""
    for folder in (".git/objects", ".git/refs/heads"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    return root


@pytest.mark.parametrize(
    ("saved", "session", "in_home", "expected"),
    [
        pytest.param(
            ("opencode",), True, True, PersonalChoice(("opencode",), overlay.SOURCE_SAVED)
        ),
        pytest.param(None, True, True, PersonalChoice(("cursor",), overlay.SOURCE_SESSION)),
        pytest.param(None, False, True, PersonalChoice(("claude",), overlay.SOURCE_HOME)),
        pytest.param(None, False, False, PersonalChoice(("codex",), overlay.SOURCE_UNTRACKED)),
    ],
    ids=["saved-wins", "session-next", "home-next", "untracked-last"],
)
def test_the_first_source_that_names_a_harness_wins(
    tmp_path: Path, home: Path, saved, session, in_home, expected
) -> None:
    project = _plain(tmp_path / "p")
    (project / ".codex").mkdir()
    if in_home:
        (home / ".claude").mkdir()
    if session:
        (home / ".cursor").mkdir()
    if saved is not None:
        overlay.save_choice(project, saved)
    env = {"CURSOR_TRACE_ID": "1"} if session else {}

    assert overlay.personal_choice(project, env=env, home=home) == expected


def _split(declared, team, outside=(), mode=None) -> TargetSplit:
    mode = mode or ("legacy" if declared is None else "declared")
    return TargetSplit(
        declared=declared, team=tuple(team), outside=tuple(outside), source="x", mode=mode
    )


def test_a_target_flag_beyond_the_team_set_is_the_personal_choice() -> None:
    saved = PersonalChoice(("codex",), overlay.SOURCE_SAVED)

    assert overlay.personal_targets(
        _split(("claude",), ["claude"], ["cursor"]), saved
    ) == PersonalChoice(("cursor",), overlay.SOURCE_FLAG)
    assert overlay.personal_targets(
        _split(("claude", "codex"), ["claude", "codex"]), saved
    ) == PersonalChoice((), overlay.SOURCE_SAVED)


def test_only_legacy_mode_has_no_overlay() -> None:
    saved = PersonalChoice(("codex",), overlay.SOURCE_SAVED)

    assert overlay.personal_targets(_split(None, ["claude"]), saved).harnesses == ()
    inferred = _split(None, ["claude"], mode="inferred")
    assert overlay.personal_targets(inferred, saved).harnesses == ("codex",)
    assert overlay.personal_targets(_split((), []), saved).harnesses == ("codex",)


def test_a_stray_session_marker_without_the_harness_installed_adds_nothing(
    tmp_path: Path, home: Path
) -> None:
    project = _plain(tmp_path / "p")
    (home / ".claude").mkdir()

    choice = overlay.personal_choice(project, env={"CURSOR_TRACE_ID": "1"}, home=home)

    assert choice == PersonalChoice(("claude",), overlay.SOURCE_HOME)


def _out(destination: str, digest: str = "a", **kw) -> PlannedOutput:
    return PlannedOutput(
        harness=kw.pop("harness", "cursor"), destination=destination, digest=digest, **kw
    )


def test_a_personal_output_with_no_claim_on_it_is_written() -> None:
    plan = overlay.plan_personal([], [_out(".cursor/rules/r.mdc")], team_harnesses=["claude"])

    assert [o.destination for o in plan.write] == [".cursor/rules/r.mdc"]
    assert plan.withheld == () and plan.reuse == ()


@pytest.mark.parametrize(
    ("team", "personal", "tracked", "reason"),
    [
        pytest.param(
            [],
            _out(".cursor/mcp.json", entry_key="srv"),
            [".cursor/mcp.json"],
            overlay.WITHHELD_TRACKED,
            id="tracked-merged-file",
        ),
        pytest.param(
            [_out(".cursor/rules/r.mdc", "team", harness="claude")],
            _out(".cursor/rules/r.mdc", "mine"),
            [],
            overlay.WITHHELD_TEAM,
            id="same-destination-different-bytes",
        ),
        pytest.param(
            [_out(".cursor/mcp.json", "team", entry_key="srv", harness="claude")],
            _out(".cursor/mcp.json", "mine", entry_key="srv"),
            [],
            overlay.WITHHELD_TEAM,
            id="same-native-entry",
        ),
        pytest.param(
            [_out(".agents/skills/review/SKILL.md", "team", skill="review", harness="copilot")],
            _out(".cursor/skills/review/SKILL.md", "mine", skill="review"),
            [],
            overlay.WITHHELD_TEAM,
            id="same-visible-skill-name",
        ),
        pytest.param(
            [],
            _out(".agents/skills/mine/SKILL.md", skill="mine"),
            [],
            overlay.WITHHELD_SHARED_ROOT,
            id="adds-to-a-team-read-root",
        ),
    ],
)
def test_the_team_wins_every_collision(team, personal, tracked, reason) -> None:
    plan = overlay.plan_personal(team, [personal], team_harnesses=["copilot"], tracked=tracked)

    assert plan.write == ()
    assert [(w.output, w.reason) for w in plan.withheld] == [(personal, reason)]


def _own_deploy_roots(harness: str) -> list[str]:
    """A harness's own root folder and primitive deploy roots, read from the targets
    owner here rather than through the overlay's helper (#6705 thread 9)."""
    from apm_cli.integration.targets import KNOWN_TARGETS

    target = KNOWN_TARGETS[harness]
    roots = {target.root_dir.rstrip("/")} if target.root_dir else set()
    for primitive in target.primitives.values():
        if getattr(primitive, "deploy_root", None):
            roots.add(primitive.deploy_root.rstrip("/"))
    return sorted(roots)


@pytest.mark.parametrize("root", _own_deploy_roots("cursor"))
def test_a_personal_write_into_a_team_harness_deploy_root_is_withheld(root: str) -> None:
    mine = _out(f"{root}/mine.md", harness="claude")

    plan = overlay.plan_personal([], [mine], team_harnesses=["cursor"])

    assert plan.write == ()
    assert [(w.output, w.reason) for w in plan.withheld] == [(mine, overlay.WITHHELD_SHARED_ROOT)]


def _catalog_reads(harness: str) -> set[str]:
    """The project paths *harness* documents reading, from the reader catalog."""
    from apm_cli.lens.readers.records import READERS

    return {s.path_template for s in READERS[harness].sources if s.scope == "project"}


_CROSS_READS = [
    (team, read)
    for team in ("cursor", "copilot")
    for read in (".claude/skills", ".claude/agents", ".codex/skills")
    if read in _catalog_reads(team)
]


def _allow(_output: PlannedOutput, _harness: str) -> bool:
    return True


def _deny(_output: PlannedOutput, _harness: str) -> bool:
    return False


@pytest.mark.parametrize(("team", "read"), _CROSS_READS, ids=[f"{t}-{r}" for t, r in _CROSS_READS])
def test_a_personal_skill_a_team_harness_also_reads_is_written_when_policy_allows(
    team: str, read: str
) -> None:
    """#5955 D1 (record 7800080604, guarded sharing): a team cursor or copilot reads these
    folders (reader catalog). A personal skill there is written when policy allows it for
    every reading team harness, and the plan names who also reads it (the [i] line)."""
    mine = _out(f"{read}/mine/SKILL.md", harness="claude", skill="mine")

    plan = overlay.plan_personal([], [mine], team_harnesses=[team], cross_read=_allow)

    assert plan.write == (mine,) and plan.withheld == (), plan
    assert plan.crossing == ((mine, (team,)),), plan


@pytest.mark.parametrize(("team", "read"), _CROSS_READS, ids=[f"{t}-{r}" for t, r in _CROSS_READS])
def test_a_personal_skill_policy_denies_a_reader_is_withheld(team: str, read: str) -> None:
    """D1 negative control: a policy deny for the reading team harness withholds the
    skill, naming that harness."""
    mine = _out(f"{read}/mine/SKILL.md", harness="claude", skill="mine")

    plan = overlay.plan_personal([], [mine], team_harnesses=[team], cross_read=_deny)

    assert plan.write == () and plan.crossing == (), plan
    assert [(w.output, w.reason) for w in plan.withheld] == [(mine, overlay.WITHHELD_SHARED_ROOT)]
    assert team in plan.withheld[0].detail, plan.withheld


def test_one_denying_reader_withholds_a_skill_every_other_reader_allows() -> None:
    """D1 (QL c): cursor and copilot both read .claude/skills; policy denies copilot only,
    so the skill is withheld and the line names copilot."""
    mine = _out(".claude/skills/mine/SKILL.md", harness="claude", skill="mine")

    plan = overlay.plan_personal(
        [],
        [mine],
        team_harnesses=["cursor", "copilot"],
        cross_read=lambda _o, harness: harness != "copilot",
    )

    assert plan.write == () and plan.crossing == (), plan
    assert [w.reason for w in plan.withheld] == [overlay.WITHHELD_SHARED_ROOT]
    assert "copilot" in plan.withheld[0].detail and "cursor" not in plan.withheld[0].detail


def test_a_personal_mcp_server_a_team_harness_reads_is_never_written() -> None:
    """D1: a personal MCP server is never written where a team harness reads it (the root
    .mcp.json a team copilot reads), even when policy allows every reader."""
    mine = _out(".mcp.json", harness="claude", entry_key="mine-server")

    plan = overlay.plan_personal([], [mine], team_harnesses=["copilot"], cross_read=_allow)

    assert plan.write == () and plan.crossing == (), plan
    assert [(w.output, w.reason) for w in plan.withheld] == [(mine, overlay.WITHHELD_SHARED_ROOT)]


def test_other_personal_content_a_team_harness_reads_keeps_the_withhold_rule() -> None:
    """D1 covers personal skills only: a personal agent file in a folder a team cursor
    reads (.claude/agents) is withheld even when policy allows every reader."""
    mine = _out(".claude/agents/mine.md", harness="claude")

    plan = overlay.plan_personal([], [mine], team_harnesses=["cursor"], cross_read=_allow)

    assert plan.write == () and plan.crossing == (), plan
    assert [(w.output, w.reason) for w in plan.withheld] == [(mine, overlay.WITHHELD_SHARED_ROOT)]


def test_an_identical_team_output_is_reused_not_written_twice() -> None:
    team = [_out(".agents/skills/review/SKILL.md", "same", skill="review", harness="copilot")]
    mine = _out(".agents/skills/review/SKILL.md", "same", skill="review")

    plan = overlay.plan_personal(team, [mine], team_harnesses=["copilot"])

    assert plan.reuse == (mine,) and plan.write == () and plan.withheld == ()


def test_a_harness_that_ignores_git_ignored_files_is_withheld_not_silently_broken() -> None:
    mine = _out(".cursor/rules/r.mdc")

    plan = overlay.plan_personal(
        [], [mine], team_harnesses=["claude"], loads_ignored={"cursor": False}
    )

    assert [(w.output, w.reason) for w in plan.withheld] == [(mine, overlay.WITHHELD_IGNORED)]


def test_special_characters_are_escaped_so_a_pattern_names_one_file() -> None:
    assert overlay.exclude_pattern("a/[x]*?.md") == "/a/\\[x]\\*\\?.md"
    assert overlay.exclude_pattern("#hash") == "/#hash"
    assert overlay.exclude_pattern("trail ") == "/trail\\ "


def test_outside_git_there_is_nothing_to_exclude(tmp_path: Path) -> None:
    assert overlay.sync_exclude(tmp_path, [".cursor/a.mdc"]) is None


@pytest.mark.parametrize(
    ("home_dir", "expected"),
    [(".gemini/config", ("gemini",)), (".grok", ("grok-build",))],
    ids=["gemini-config-is-not-antigravity", "grok-is-not-grok-cloud"],
)
def test_home_folders_select_only_what_auto_detect_selects(
    tmp_path: Path, home: Path, home_dir: str, expected: tuple[str, ...]
) -> None:
    project = _plain(tmp_path / "p")
    (home / home_dir).mkdir(parents=True)

    choice = overlay.personal_choice(project, env={}, home=home)

    assert choice == PersonalChoice(expected, overlay.SOURCE_HOME)


def test_an_opt_in_target_is_personal_only_when_named(tmp_path: Path, home: Path) -> None:
    project = _plain(tmp_path / "p")
    (project / "copilot-cowork").mkdir()

    assert overlay.personal_choice(project, env={}, home=home).harnesses == ()
    overlay.add_personal_target(project, ["antigravity"])
    assert overlay.read_saved_choice(project) == ("antigravity",)


def test_the_apm_config_default_ranks_after_the_saved_choice(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _plain(tmp_path / "p")
    (home / ".claude").mkdir()
    monkeypatch.setattr("apm_cli.config.get_install_target", lambda **_: "cursor,all,bogus")

    assert overlay.personal_choice(project, env={}, home=home) == PersonalChoice(
        ("cursor",), overlay.SOURCE_CONFIG
    )
    overlay.save_choice(project, ["codex"])
    assert overlay.personal_choice(project, env={}, home=home).source == overlay.SOURCE_SAVED


def test_a_newly_found_harness_is_named_once_per_clone_and_never_added(
    tmp_path: Path, home: Path
) -> None:
    project = _plain(tmp_path / "p")
    detected = PersonalChoice(("claude", "codex", "cursor"), overlay.SOURCE_HOME)

    first = overlay.new_harness_hints(project, ["cursor"], ["claude"], detected)
    again = overlay.new_harness_hints(project, ["cursor"], ["claude"], detected)

    assert first == [
        "Found codex (installed in your home folder); to deploy to it too, run: "
        "apm targets add codex --local"
    ]
    assert again == []
    assert overlay.read_saved_choice(project) is None


def test_no_hint_when_nothing_new_is_found(tmp_path: Path, home: Path) -> None:
    project = _plain(tmp_path / "p")
    detected = PersonalChoice(("cursor",), overlay.SOURCE_HOME)

    assert overlay.new_harness_hints(project, ["cursor"], [], detected) == []


def test_outside_git_a_home_harness_never_declines_the_replay(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # #6608: outside git the full run selects no personal harness, so the replay
    # owner finds none either; in a checkout the same home harness declines it.
    from apm_cli.install.overlay_withhold import personal_replay_refusal
    from apm_cli.models.apm_package import APMPackage

    (home / ".claude").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    outside, inside = tmp_path / "outside", _plain(tmp_path / "inside")
    refusals = []
    for project in (outside, inside):
        project.mkdir(exist_ok=True)
        (project / "apm.yml").write_text("name: p\nversion: 1.0.0\ntargets: [copilot]\n", "utf-8")
        manifest = APMPackage.from_apm_yml(project / "apm.yml")
        refusals.append(personal_replay_refusal(project, manifest, policy_constrains=False))

    assert refusals == [None, "personal harness detected"]


@pytest.mark.skipif(not hasattr(__import__("os"), "mkfifo"), reason="POSIX FIFO")
def test_a_fifo_at_the_clone_state_path_never_blocks_the_read(tmp_path: Path) -> None:
    """#6608 (#6628 review): the per-clone state is read only as a regular file."""
    import os
    import threading

    from apm_cli.install import overlay_state

    # A git checkout written by hand: a unit module spawns no process.
    for folder in (".git/objects", ".git/refs/heads"):
        (tmp_path / folder).mkdir(parents=True, exist_ok=True)
    (tmp_path / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    state = overlay_state.state_path(tmp_path, create=True)
    os.mkfifo(state)
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable

    answers: list = []

    def read() -> None:
        try:
            answers.append(overlay.read_saved_choice(tmp_path))
        except OverlayStateUnreadable as exc:  # QL: a special file is named, never read as {}
            answers.append(exc)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(timeout=5)
    assert not reader.is_alive(), "reading the clone state blocked on a FIFO"
    assert len(answers) == 1 and isinstance(answers[0], OverlayStateUnreadable)
    assert answers[0].path == state


@pytest.mark.skipif(not hasattr(__import__("os"), "mkfifo"), reason="POSIX FIFO")
def test_a_fifo_at_the_clone_state_path_never_blocks_a_save(tmp_path: Path) -> None:
    """#6608 9Zjb: the no-op comparison before a save reads only a regular file, so a
    FIFO there refuses the save at once instead of hanging the install."""
    import os
    import threading

    from apm_cli.install import overlay_state
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable

    _hand_checkout(tmp_path)
    state = overlay_state.state_path(tmp_path, create=True)
    os.mkfifo(state)
    errors: list = []

    def save() -> None:
        try:
            overlay.save_choice(tmp_path, ["cursor"])
        except (OSError, OverlayStateUnreadable) as exc:
            errors.append(exc)

    writer = threading.Thread(target=save, daemon=True)
    writer.start()
    writer.join(timeout=5)
    assert not writer.is_alive(), "saving the clone state blocked on a FIFO"
    assert len(errors) == 1
    assert not state.is_file()


def test_a_failed_exclude_write_publishes_no_receipt(tmp_path: Path, monkeypatch) -> None:
    """#6608 QL FERjR: save_receipt writes the ignore block BEFORE it publishes the
    receipt, so an exclude write that fails leaves no receipt beside personal files git
    could stage (mutation-proven: publishing first leaves the receipt on disk)."""
    import importlib

    from apm_cli.install import overlay_state

    _hand_checkout(tmp_path)
    boundary = "apm_cli.utils.atomic_io.atomic_write_text"
    real = importlib.import_module("apm_cli.utils.atomic_io").atomic_write_text

    def failing_exclude(path, *args, **kwargs):  # the I/O boundary: only the exclude fails
        if Path(path).name == "exclude":
            raise OSError("the exclude write failed")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(boundary, failing_exclude)

    with pytest.raises(OSError, match="exclude write failed"):
        overlay_state.save_receipt(
            tmp_path, {".cursor/rules/a.mdc": overlay_state.ReceiptEntry("cursor", "a" * 64)}
        )

    assert overlay_state.load_receipt(tmp_path) == {}


def test_a_regular_clone_state_is_still_read(tmp_path: Path) -> None:
    """Control: a saved choice in a regular state file is read back."""
    for folder in (".git/objects", ".git/refs/heads"):
        (tmp_path / folder).mkdir(parents=True, exist_ok=True)
    (tmp_path / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    overlay.save_choice(tmp_path, ["cursor"])
    assert overlay.read_saved_choice(tmp_path) == ("cursor",)


def _hand_checkout(root: Path) -> None:
    # A git checkout written by hand: a unit module spawns no process.
    for folder in (".git/objects", ".git/refs/heads"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")


def test_swapped_monorepo_projects_each_keep_their_own_receipt(tmp_path: Path) -> None:
    """#6608 (overlay_state:316): a receipt is bound to its project's identity, not its path.

    Two receipted projects that exchange folders each load only their own entries,
    so retiring one never deletes the other's files.
    """
    from apm_cli.install.overlay_state import ReceiptEntry, load_receipt, save_receipt

    _hand_checkout(tmp_path)
    alpha, beta = tmp_path / "alpha", tmp_path / "beta"
    alpha.mkdir()
    beta.mkdir()
    save_receipt(alpha, {".cursor/rules/a.mdc": ReceiptEntry("cursor", "a" * 64)})
    save_receipt(beta, {".codex/rules/b.md": ReceiptEntry("codex", "b" * 64)})
    swap = tmp_path / "swap"
    alpha.rename(swap)
    beta.rename(alpha)
    swap.rename(beta)

    assert load_receipt(beta) == {".cursor/rules/a.mdc": ReceiptEntry("cursor", "a" * 64)}
    assert load_receipt(alpha) == {".codex/rules/b.md": ReceiptEntry("codex", "b" * 64)}


@pytest.mark.parametrize("change", ["move", "swap"])
def test_a_moved_checkout_keeps_the_sibling_receipt_when_one_project_saves(
    tmp_path: Path, change: str
) -> None:
    """#6683 FWN0- and #6853 :814 (data): after the whole checkout moves, or two
    projects swap folders, saving one project's receipt keeps its sibling's root
    identity and rows (even at the same relative file name), so each project still
    loads (and can retire) exactly its own files."""
    from apm_cli.install.overlay_state import ReceiptEntry, load_receipt, save_receipt

    clone = tmp_path / "clone"
    _hand_checkout(clone)
    (clone / "alpha").mkdir()
    (clone / "beta").mkdir()
    a = {".cursor/rules/x.mdc": ReceiptEntry("cursor", "a" * 64)}
    b = {".cursor/rules/x.mdc": ReceiptEntry("cursor", "b" * 64)}
    save_receipt(clone / "alpha", a)
    save_receipt(clone / "beta", b)
    if change == "move":
        here = tmp_path / "moved"
        clone.rename(here)
        at_a, at_b = here / "alpha", here / "beta"
    else:
        (clone / "alpha").rename(clone / "swap")
        (clone / "beta").rename(clone / "alpha")
        (clone / "swap").rename(clone / "beta")
        at_a, at_b = clone / "beta", clone / "alpha"

    save_receipt(at_a, a)

    assert load_receipt(at_b) == b
    assert load_receipt(at_a) == a
    save_receipt(at_b, b)
    assert load_receipt(at_a) == a
    assert load_receipt(at_b) == b


def test_the_aside_name_of_an_unreadable_record_never_reads_the_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6628 J (#4940 records-on/off oracle): the printed `mv` remedy is the same for
    the same world across a second boundary, and names the first free aside."""
    import sys
    import types

    from apm_cli.install.overlay_state_file import OverlayStateUnreadable, unreadable_remedy

    ticks = iter(["20261217025959", "20261217030000"])

    class _Clock:
        @staticmethod
        def now():
            return types.SimpleNamespace(strftime=lambda _fmt: next(ticks))

    monkeypatch.setitem(sys.modules, "datetime", types.SimpleNamespace(datetime=_Clock))
    record = tmp_path / "harness-overlay.json"
    record.write_text("{", encoding="utf-8")
    error = OverlayStateUnreadable(record, "it is not valid JSON")

    first, second = unreadable_remedy(error), unreadable_remedy(error)

    def aside(remedy: str) -> str:  # the mv target as a shell reads it, on any OS
        import shlex

        return Path(shlex.split(remedy.split("`")[1])[2]).name

    assert first == second
    assert aside(first) == f"{record.name}.bak", first
    (tmp_path / f"{record.name}.bak").write_text("{", encoding="utf-8")
    assert aside(unreadable_remedy(error)) == f"{record.name}.bak-2"


def test_an_unmoved_project_reads_its_receipt_back(tmp_path: Path) -> None:
    """Control: a project that never moved reads exactly what it saved."""
    from apm_cli.install.overlay_state import ReceiptEntry, load_receipt, save_receipt

    _hand_checkout(tmp_path)
    alpha = tmp_path / "alpha"
    alpha.mkdir()
    save_receipt(alpha, {".cursor/rules/a.mdc": ReceiptEntry("cursor", "a" * 64)})
    assert load_receipt(alpha) == {".cursor/rules/a.mdc": ReceiptEntry("cursor", "a" * 64)}
    assert load_receipt(tmp_path) == {}


def test_worktrees_differing_only_in_a_non_ascii_letter_keep_separate_blocks() -> None:
    """#6608 (overlay_state:173): each worktree's exclude block key is collision-free ASCII."""
    from apm_cli.install.overlay_state import render_exclude

    e_acute, o_slash = Path("/w/caf\u00e9"), Path("/w/caf\u00f8")
    both = render_exclude(render_exclude("", e_acute, [".cursor/a.mdc"]), o_slash, [".codex/b.md"])
    assert both.isascii()
    removed = render_exclude(both, e_acute, [])
    assert "/.codex/b.md" in removed and "/.cursor/a.mdc" not in removed


def test_an_ascii_worktree_keeps_its_block_key(tmp_path: Path) -> None:
    """Control: an ASCII path's block is found and replaced, never duplicated."""
    from apm_cli.install.overlay_state import render_exclude

    first = render_exclude("", Path("/w/plain"), [".cursor/a.mdc"])
    again = render_exclude(first, Path("/w/plain"), [".cursor/b.mdc"])
    assert again.count("/.cursor/") == 1 and "/.cursor/b.mdc" in again


def test_a_declared_empty_team_never_locks_a_new_root_local_output(tmp_path) -> None:
    """#6608 FRj1u (QL A): ``targets: []`` names no team harness (req-mf-030). With no
    personal overlay (a source archive), a NEW root-local output must not enter the
    lock; a record the lock already held stays. Owner-level: #6608 alone refuses an
    empty list at parse (no split can carry one), so the split is given; only the #6613
    composition reaches this lifecycle, where its cell is owed."""
    from dataclasses import dataclass
    from types import SimpleNamespace

    from apm_cli.install.overlay_withhold import unteamed_local

    @dataclass(frozen=True)
    class Ledger:
        records: dict

    def record(path: str):
        return SimpleNamespace(locator=SimpleNamespace(value=path, target="claude"))

    ctx = SimpleNamespace(personal_targets=(), project_root=tmp_path)
    empty = TargetSplit((), (), ("claude",), "apm.yml", "declared")
    old, new = ".claude/skills/old/SKILL.md", ".claude/skills/new/SKILL.md"
    ledger = Ledger({"a": record(old), "b": record(new)})
    prior = Ledger({"a": record(old)})

    files, hashes, kept = unteamed_local(
        ctx, [old, new], {old: "h1", new: "h2"}, ledger, prior, split=empty
    )

    assert files == [old]
    assert hashes == {old: "h1"}
    assert sorted(r.locator.value for r in kept.records.values()) == [old]


def test_an_established_exclude_file_is_not_replaced_when_its_bytes_hold(tmp_path: Path) -> None:
    """#6608 FSN0B: establishing the block on a converged clone keeps the exclude
    file's bytes, inode and mtime; only a missing file is created."""
    from types import SimpleNamespace

    from apm_cli.install.overlay_withhold import establish_exclude

    _hand_checkout(tmp_path)
    ctx = SimpleNamespace(project_root=tmp_path)
    assert establish_exclude(ctx.project_root) is None
    exclude = tmp_path / ".git" / "info" / "exclude"
    assert exclude.is_file()
    exclude.write_bytes(b"# mine\r\n/keep\n")
    before = exclude.stat()
    assert establish_exclude(ctx.project_root) is None
    after = exclude.stat()
    assert exclude.read_bytes() == b"# mine\r\n/keep\n"
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert [p.name for p in exclude.parent.iterdir()] == ["exclude"]


def test_a_failed_personal_edit_never_restores_through_a_planted_link(tmp_path: Path) -> None:
    """#6836 review (FWc5e, security): the rollback writes through an unpredictable,
    exclusively created file, so a link planted at the old fixed scratch name
    (.git/info/.exclude.restore) is never followed, truncated or put in place."""
    from apm_cli.install.overlay_state import personal_state_restored

    _hand_checkout(tmp_path)
    info = tmp_path / ".git" / "info"
    info.mkdir()
    exclude = info / "exclude"
    exclude.write_bytes(b"# before\n")
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.write_bytes(b"keep me\n")
    try:
        (info / ".exclude.restore").symlink_to(outside)
    except OSError:
        pytest.skip("this host cannot create a link")

    with pytest.raises(RuntimeError, match="edit failed"):
        with personal_state_restored(tmp_path):
            exclude.write_bytes(b"# changed\n")
            raise RuntimeError("edit failed")

    assert outside.read_bytes() == b"keep me\n"
    assert not exclude.is_symlink()
    assert exclude.read_bytes() == b"# before\n"


def test_a_failed_personal_edit_never_restores_into_a_linked_info_folder(tmp_path: Path) -> None:
    """#6836 review (FWc5e): a linked .git/info is refused: the rollback neither
    snapshots nor writes through it."""
    from apm_cli.install.overlay_state import personal_state_restored

    _hand_checkout(tmp_path)
    elsewhere = tmp_path.parent / f"{tmp_path.name}-info"
    elsewhere.mkdir()
    (elsewhere / "exclude").write_bytes(b"# foreign\n")
    try:
        (tmp_path / ".git" / "info").symlink_to(elsewhere, target_is_directory=True)
    except OSError:
        pytest.skip("this host cannot create a link")

    with pytest.raises(RuntimeError, match="edit failed"):
        with personal_state_restored(tmp_path):
            (elsewhere / "exclude").write_bytes(b"# edited elsewhere\n")
            raise RuntimeError("edit failed")

    assert (elsewhere / "exclude").read_bytes() == b"# edited elsewhere\n"
    assert sorted(p.name for p in elsewhere.iterdir()) == ["exclude"]


def test_a_failed_personal_edit_never_restores_through_a_git_folder_swapped_for_a_link(
    tmp_path: Path,
) -> None:
    """#6865 review (overlay_rollback:58, security): .git renamed away and replaced by a
    link to another checkout's metadata after the snapshot. Each ancestor of the
    snapshotted files is pinned by its (dev, ino) without following links, so the
    rollback refuses and writes nothing into the other folder."""
    from apm_cli.install.overlay_state import personal_state_restored

    _hand_checkout(tmp_path)
    info = tmp_path / ".git" / "info"
    info.mkdir()
    (info / "exclude").write_bytes(b"# before\n")
    other = tmp_path.parent / f"{tmp_path.name}-other-git"
    (other / "info").mkdir(parents=True)
    (other / "info" / "exclude").write_bytes(b"# another checkout\n")

    with pytest.raises(RuntimeError, match="edit failed"):
        with personal_state_restored(tmp_path):
            (tmp_path / ".git").rename(tmp_path / ".git-moved")
            try:
                (tmp_path / ".git").symlink_to(other, target_is_directory=True)
            except OSError:
                pytest.skip("this host cannot create a link")
            raise RuntimeError("edit failed")

    assert (other / "info" / "exclude").read_bytes() == b"# another checkout\n"
    assert sorted(p.name for p in (other / "info").iterdir()) == ["exclude"]
    assert not (other / "apm").exists()


def test_a_failed_personal_edit_never_restores_through_a_git_folder_linked_before_it(
    tmp_path: Path,
) -> None:
    """#6865 (QL, from #6862 overlay_state SEC): a .git that is ALREADY a link when the
    snapshot is taken is refused too: no snapshot, so the rollback writes nothing into
    the folder it points at (bytes and permissions untouched)."""
    from apm_cli.install.overlay_state import personal_state_restored

    real = tmp_path.parent / f"{tmp_path.name}-real-git"
    _hand_checkout(real)
    (real / ".git" / "info").mkdir()
    exclude = real / ".git" / "info" / "exclude"
    exclude.write_bytes(b"# foreign\n")
    project = tmp_path / "project"
    project.mkdir()
    try:
        (project / ".git").symlink_to(real / ".git", target_is_directory=True)
    except OSError:
        pytest.skip("this host cannot create a link")

    with pytest.raises(RuntimeError, match="edit failed"):
        with personal_state_restored(project):
            exclude.write_bytes(b"# edited elsewhere\n")
            raise RuntimeError("edit failed")

    assert exclude.read_bytes() == b"# edited elsewhere\n"
    assert sorted(p.name for p in (real / ".git" / "info").iterdir()) == ["exclude"]


def test_an_unsearchable_record_folder_names_an_access_repair_and_never_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6865 review (overlay_state_file:59): when .git/apm cannot be searched, every
    backup-name probe fails; the remedy stops at the first such failure and names the
    folder to repair, instead of probing sibling names forever (install hung)."""
    import os

    from apm_cli.install.overlay_state_file import OverlayStateUnreadable, unreadable_remedy

    record = tmp_path / ".git" / "apm" / "harness-overlay.json"
    real_lstat = os.lstat
    probes = []

    def _unsearchable(name, *args, **kwargs):
        if os.fspath(name).startswith(f"{record}.bak"):
            probes.append(name)
            if len(probes) > 50:
                raise RuntimeError("the backup name is probed without end")
            raise PermissionError(13, "Permission denied", os.fspath(name))
        return real_lstat(name, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _unsearchable)

    remedy = unreadable_remedy(OverlayStateUnreadable(record, "permission denied"))

    assert len(probes) <= 2, probes  # the name probe, then the access check
    assert "mv " not in remedy and str(record.parent) in remedy, remedy
    assert "chmod" in remedy, remedy


def test_a_folder_is_tracked_only_when_git_lists_a_file_under_it() -> None:
    """#6836 FWc7j: the tracked set is judged by folder membership built once; a folder
    holding a listed file is tracked, a look-alike sibling prefix never is."""
    from apm_cli.install.overlay_state import tracked_among

    listed = {".cursor/rules/a.mdc", ".agents/skills/review/SKILL.md"}
    wanted = [".cursor/rules", ".cursor/rule", ".agents/skills/", ".cursor/rules/a.mdc", ".codex/x"]

    assert tracked_among(wanted, listed) == {
        ".cursor/rules",
        ".agents/skills/",
        ".cursor/rules/a.mdc",
    }


def test_a_checkout_whose_git_probe_fails_withholds_every_personal_write(tmp_path: Path) -> None:
    """#6613 review FWBFr, #6608 security (QL): in a recognized checkout where git cannot
    locate the exclude file (rev-parse fails), the exclude block is never 'established':
    establish_exclude refuses, so the personal-write gate withholds every personal file."""

    from apm_cli.install.overlay_withhold import establish_exclude

    _hand_checkout(tmp_path)
    (tmp_path / ".git" / "HEAD").write_text("not a ref\n", encoding="utf-8")

    refused = establish_exclude(tmp_path)

    assert refused is not None and ".git/info/exclude" in refused, refused
    assert not (tmp_path / ".git" / "info").exists()


def test_outside_git_there_is_no_exclude_to_establish(tmp_path: Path) -> None:
    """Control: no checkout at all is no refusal (nothing to exclude, legacy behaviour)."""

    from apm_cli.install.overlay_withhold import establish_exclude

    assert establish_exclude(tmp_path) is None
    assert not (tmp_path / ".git").exists()
