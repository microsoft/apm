"""Law C: a refusal writes nothing, at any exit code (1.0 tag hold, rock R9).

I7 judges only commands that exit non-zero, compares against the pre-command
snapshot and exempts failure bookkeeping (receipts, logs, .apm-local). Law C
is a separate law: any refusal (a non-zero exit)
leaves every observed root byte-identical, APM_HOME and the overlay state
under .git included. These cells plant one write per shape and keep the law
red on it, and silent on the per-process files and git internals it exempts.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver, law_c, oracles
from tests.lifecycle.scenarios._kit import approved_window
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshotSet
from tests.utils.lifecycle_state import LifecycleStateSnapshot

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]


class _World:
    def __init__(self, tmp_path: Path) -> None:
        self.project = tmp_path / "project"
        self.home = tmp_path / "home"
        self.apm_home = tmp_path / "apm-home"  # outside HOME (#6635)
        for folder in (self.project / ".git" / "apm", self.home, self.apm_home):
            folder.mkdir(parents=True)
        (self.project / "apm.yml").write_text("name: p\nversion: 1.0.0\n", encoding="utf-8")
        (self.project / ".git" / "index").write_bytes(b"index")
        (self.apm_home / "approvals.json").write_text("{}", encoding="utf-8")
        (self.apm_home / "verdicts").mkdir()
        (self.apm_home / "verdicts" / "old.json").write_text("{}", encoding="utf-8")

    def observe(self) -> oracles.Observation:
        return oracles.Observation(
            state=LifecycleStateSnapshot.capture(self.project),
            artifacts=ArtifactSnapshotSet.capture({"project": self.project, "home": self.home}),
            deployed=frozenset(),
            deploy_root=self.project,
            lock=None,
            apm_home=oracles.apm_home_snapshot(self.apm_home),
        )


def _law_c(world: _World, write, returncode: int, stdout: str = "") -> list[str] | None:
    before = world.observe()
    write(world)
    after = world.observe()
    result = CommandResult(("apm", "install"), returncode, stdout, "", world.project)
    op = oracles.Operation(name="install", command="install")
    found = oracles._CHECKS["C"](before, after, result, None, op)
    return None if found is None else [violation.message for violation in found]


def _receipt(world: _World) -> None:
    receipts = world.home / ".apm" / "deployment-receipts"
    receipts.mkdir(parents=True)
    (receipts / "r.json").write_text("{}", encoding="utf-8")


def _overlay(world: _World) -> None:
    (world.project / ".git" / "apm" / "harness-overlay.json").write_text("{}", encoding="utf-8")


def _consent(world: _World) -> None:
    (world.apm_home / "approvals.json").write_text('{"p": "allow"}', encoding="utf-8")


@pytest.mark.parametrize(
    ("write", "returncode", "stdout", "hit"),
    [
        (_receipt, 1, "[x] refused", "home:.apm/deployment-receipts/r.json"),
        (_overlay, 1, "[x] refused", "project:.git/apm/harness-overlay.json"),
        (_consent, 2, "[x] refused", "apm_home:approvals.json"),
    ],
    ids=["failure-bookkeeping", "overlay-state", "apm-home-consent"],
)
def test_a_refusal_that_writes_is_red(
    tmp_path: Path, write, returncode: int, stdout: str, hit: str
) -> None:
    """Each planted write is red: I7's failure-bookkeeping exemption does not apply, the
    APM_HOME capture sees consent outside HOME."""
    found = _law_c(_World(tmp_path), write, returncode, stdout)

    assert found is not None and len(found) == 1, found
    assert hit in found[0], found


def _git_and_process_files(world: _World) -> None:
    (world.project / ".git" / "index").write_bytes(b"refreshed")
    (world.home / ".apm-lifecycle.lock").write_text("", encoding="utf-8")


def test_a_refusal_may_touch_only_git_internals_and_per_process_files(tmp_path: Path) -> None:
    assert _law_c(_World(tmp_path), _git_and_process_files, 1, "[x] refused") == []


def test_a_success_is_not_judged(tmp_path: Path) -> None:
    """Negative control: exit 0 is no refusal, even with an [x] line (QL: Law C judges by
    exit code; an [x] line at exit 0 is an output-contract matter); Law C stays silent."""
    assert _law_c(_World(tmp_path), _overlay, 0, "[+] installed") is None
    assert _law_c(_World(tmp_path / "x"), _overlay, 0, "[x] could not save the record") is None


def test_a_generated_step_that_refuses_and_writes_fails_its_obligation(tmp_path: Path) -> None:
    """check_obligation (the generator's credit path) runs Law C too."""
    world = _World(tmp_path)
    before = world.observe()
    _overlay(world)
    after = world.observe()
    result = CommandResult(("apm", "install"), 1, "[x] refused", "", world.project)

    with pytest.raises(AssertionError, match=r"C: refused T3\|install"):
        oracles.check_obligation(
            "T3|install|plain|skill",
            strength="e2e",
            before=before,
            after=after,
            result=result,
            evidence=oracles.Evidence(exit=1, ascii_output=True),
        )

    assert (world.project / ".git" / "apm" / "harness-overlay.json").is_file()


def test_a_step_of_several_commands_is_judged_per_command_not_as_one(tmp_path: Path) -> None:
    """A journey step (apm deny; apm install --frozen): the deny's apm.yml edit is not the
    refused install's write; each command had its own Law C window."""
    world = _World(tmp_path)
    before = world.observe()
    _overlay(world)
    after = world.observe()
    result = CommandResult(("apm", "install", "--frozen"), 1, "[x] out of sync", "", world.project)

    oracles.check_obligation(
        "T3|install|plain|skill",
        strength="e2e",
        before=before,
        after=after,
        result=result,
        evidence=oracles.Evidence(exit=1, ascii_output=True),
        single_command=False,
    )

    assert (world.project / ".git" / "apm" / "harness-overlay.json").is_file()


@pytest.mark.parametrize(
    ("kwargs", "judged"),
    [
        ({"injected_fault": True}, False),
        ({"actor_paths": ["project:.git/apm/harness-overlay.json"]}, False),
        ({"actor_paths": ["project:apm.yml"]}, True),
        ({}, True),
    ],
    ids=["fault-switch", "actor-write", "other-actor-path", "plain"],
)
def test_a_generated_step_takes_the_fault_switch_and_actor_writes(
    tmp_path: Path, kwargs: dict, judged: bool
) -> None:
    """J32 step 9 / J28 on the obligation path: an armed fault switch is a failure (I7's),
    the actor's own write is not APM's; any other write by a refusal still fails."""
    world = _World(tmp_path)
    before = world.observe()
    _overlay(world)
    after = world.observe()
    result = CommandResult(("apm", "install"), 1, "[x] refused", "", world.project)

    def check() -> None:
        oracles.check_obligation(
            "T3|install|plain|skill",
            strength="e2e",
            before=before,
            after=after,
            result=result,
            evidence=oracles.Evidence(exit=1, ascii_output=True),
            **kwargs,
        )

    if judged:
        with pytest.raises(AssertionError, match=r"C: refused T3\|install"):
            check()
    else:
        check()
    assert (world.project / ".git" / "apm" / "harness-overlay.json").is_file()


def _new_verdict(world: _World) -> None:
    (world.apm_home / "verdicts" / "new.json").write_text('{"ok": true}', encoding="utf-8")


def _changed_verdict(world: _World) -> None:
    (world.apm_home / "verdicts" / "old.json").write_text('{"ok": true}', encoding="utf-8")


def _dropped_verdict(world: _World) -> None:
    (world.apm_home / "verdicts" / "old.json").unlink()


@pytest.mark.parametrize(
    ("write", "hit"),
    [
        (_new_verdict, "apm_home:verdicts/new.json"),
        (_changed_verdict, "apm_home:verdicts/old.json"),
    ],
    ids=["verdict-added", "verdict-changed"],
)
def test_a_refusal_that_records_a_replayable_verdict_is_red(
    tmp_path: Path, write, hit: str
) -> None:
    """QL: the entrypoint verdict store is judged, not exempt. A refusal that adds or
    changes an entry a later run could replay as success writes durable state."""
    found = _law_c(_World(tmp_path), write, 1, "[x] refused")

    assert found is not None and len(found) == 1 and hit in found[0], found


def test_a_refusal_may_drop_a_verdict(tmp_path: Path) -> None:
    """Negative control: removing or invalidating a verdict entry is fail-safe."""
    assert _law_c(_World(tmp_path), _dropped_verdict, 1, "[x] refused") == []


# QL rulings on Law C's first full-suite run: APM may create its empty home and cache
# roots (A1); a kept-edit install's I7-X2 contract covers its lockfile and receipt (B).
_KEPT = "[!] Kept .github/skills/s/SKILL.md: edited since install\n"


def _empty_apm_roots(world: _World) -> None:
    for folder in (".apm", ".apm-local", ".cache/apm"):
        (world.home / folder).mkdir(parents=True)


def test_a_refusal_may_create_the_empty_apm_home_and_cache_roots(tmp_path: Path) -> None:
    assert _law_c(_World(tmp_path), _empty_apm_roots, 1, "[x] refused") == []


def _apm_roots_with_process_files(world: _World) -> None:
    _empty_apm_roots(world)
    (world.home / ".apm-local" / "device-id").write_text("d", encoding="utf-8")
    (world.home / ".apm" / "last_version_check").write_text("0", encoding="utf-8")


def test_a_root_holding_only_per_process_files_is_still_empty(tmp_path: Path) -> None:
    """A fresh HOME's first refused run writes its device id: the folder is no write."""
    assert _law_c(_World(tmp_path), _apm_roots_with_process_files, 1, "[x] refused") == []


def _file_in_cache(world: _World) -> None:
    _empty_apm_roots(world)
    (world.home / ".cache" / "apm" / "entry").write_text("x", encoding="utf-8")


def _empty_dir_elsewhere(world: _World) -> None:
    (world.home / ".config" / "apm").mkdir(parents=True)


def _bare_cache_parent(world: _World) -> None:
    (world.home / ".cache").mkdir()


@pytest.mark.parametrize(
    ("write", "hit"),
    [
        (_file_in_cache, "home:.cache/apm/entry"),
        (_empty_dir_elsewhere, "home:.config/apm"),
        (_bare_cache_parent, "home:.cache"),
    ],
    ids=["file-under-a-root", "empty-dir-elsewhere", "cache-parent-alone"],
)
def test_only_empty_apm_roots_are_exempt(tmp_path: Path, write, hit: str) -> None:
    found = _law_c(_World(tmp_path), write, 1, "[x] refused")

    assert found is not None and len(found) == 1, found
    assert hit in found[0], found


def _lockfile_and_receipt(world: _World) -> None:
    (world.project / "apm.lock.yaml").write_text("lockfile_version: '1'\n", encoding="utf-8")
    _receipt(world)


def test_a_kept_install_with_no_writes_may_record_its_lockfile_and_receipt(
    tmp_path: Path,
) -> None:
    """I7-X2: a Kept line with zero writes is a contract (an empty set), not no Kept line."""
    assert _law_c(_World(tmp_path), _lockfile_and_receipt, 1, _KEPT) == []


def test_without_a_kept_line_the_lockfile_and_receipt_are_red(tmp_path: Path) -> None:
    found = _law_c(_World(tmp_path), _lockfile_and_receipt, 1, "[x] refused")

    assert found is not None and len(found) == 1, found
    assert "project:apm.lock.yaml" in found[0] and "deployment-receipts/r.json" in found[0]


def test_the_driver_message_never_echoes_command_arguments(tmp_path: Path) -> None:
    """A violation names the command, never its arguments (they may carry credentials)."""
    world = _World(tmp_path)
    roots = {"project": world.project, "home": world.home}
    before = law_c.capture(roots)
    _overlay(world)
    after = law_c.capture(roots)
    secret = "https://user:s3cr3t@example.com/repo"
    result = CommandResult(("apm", "install", secret), 1, "[x] refused", "", world.project)

    with pytest.raises(law_c.LawCViolation) as raised:
        driver._judge_law_c(("install", secret), result, before, after)

    assert str(raised.value).startswith("Law C: refused install (exit 1) wrote"), raised.value
    assert "s3cr3t" not in str(raised.value)


def test_the_driver_judges_the_empty_apm_roots_as_the_oracle_does(tmp_path: Path) -> None:
    world = _World(tmp_path)
    roots = {"project": world.project, "home": world.home}
    before = law_c.capture(roots)
    _empty_apm_roots(world)
    empty = law_c.capture(roots)
    (world.home / ".apm-local" / "state").write_text("x", encoding="utf-8")
    written = law_c.capture(roots)

    assert law_c.unexempt(before, empty) == []
    assert law_c.unexempt(before, written) == ["home:.apm-local", "home:.apm-local/state"]


def _unexempt_after(tmp_path: Path, plant, output: str) -> list[str]:
    """Law C's driver path over HOME and the world's APM cache root, for one planted run."""
    roots = {"home": tmp_path / "home", "cache": tmp_path / "cache"}
    for root in roots.values():
        root.mkdir(parents=True)
    before = law_c.capture(roots)
    plant(roots)
    result = CommandResult(("apm", "install"), 1, output, "", tmp_path)
    return law_c.unexempt(before, law_c.capture(roots), result=result)


def _skeletons(roots) -> None:
    for folder in (".cache/apm/git/checkouts_v1", ".cache/apm/git/db_v1", ".apm"):
        (roots["home"] / folder).mkdir(parents=True)
    for folder in ("git/checkouts_v1", "git/db_v1", "http_v1"):
        (roots["cache"] / folder).mkdir(parents=True)


def _fetched(roots) -> None:
    checkout = roots["home"] / ".cache/apm/git/checkouts_v1/ab/cd/full"
    checkout.mkdir(parents=True)
    (checkout / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (roots["cache"] / "http_v1").mkdir()
    (roots["cache"] / "http_v1" / "entry").write_text("{}", encoding="utf-8")


def test_empty_cache_skeletons_are_exempt_even_on_a_denial(tmp_path: Path) -> None:
    """QL A1: a skeleton of folders with zero files is no write (the egress cells: a
    denial leaves only APM's empty cache layout)."""
    denied = "[x] lifecycle/p-skill is blocked by org policy"

    assert _unexempt_after(tmp_path, _skeletons, denied) == []


def test_an_allowed_source_fetched_before_an_unrelated_refusal_is_exempt(tmp_path: Path) -> None:
    """QL A2: content-addressed git/ and http_v1/ entries, when the refusal is no denial."""
    found = _unexempt_after(tmp_path, _fetched, "[x] refspec-shaped ref '+main' refused")

    assert found == []


def test_a_cache_entry_left_by_a_policy_or_egress_denial_is_red(tmp_path: Path) -> None:
    found = _unexempt_after(tmp_path, _fetched, "[x] lifecycle/p-skill is blocked by org policy")

    assert "home:.cache/apm/git/checkouts_v1/ab/cd/full/HEAD" in found
    assert "cache:http_v1/entry" in found


@pytest.mark.parametrize("returncode", [137, -9])
def test_a_killed_command_is_not_a_refusal(tmp_path: Path, returncode: int) -> None:
    """A SIGKILL (137, or -9 from the runner) is a crash for I7 and the kill points."""
    assert _law_c(_World(tmp_path), _overlay, returncode) is None
    found = _law_c(_World(tmp_path / "refused"), _overlay, 2, "[x] refused")
    assert found is not None and "project:.git/apm/harness-overlay.json" in found[0]


def _actor_and_apm_write(roots) -> None:
    image = roots["project"] / "apm_modules" / "_local" / "kit"
    image.mkdir(parents=True)
    (image / "package.json").write_text('{"type": "commonjs"}\n', encoding="utf-8")
    (image / "apm.yml").write_text("name: kit\n", encoding="utf-8")


def test_a_declared_test_actor_write_is_not_the_refusals(tmp_path: Path) -> None:
    """QL D: an in-process test actor's declared writes are the test's; any other write in
    the same run stays a write."""
    roots = {"project": tmp_path / "project"}
    roots["project"].mkdir()
    before = law_c.capture(roots)
    _actor_and_apm_write(roots)
    after = law_c.capture(roots)

    found = law_c.unexempt(before, after, actor=("project:apm_modules",))
    narrow = law_c.unexempt(before, after, actor=("project:apm_modules/_local/kit/package.json",))

    assert found == []
    assert narrow == [
        "project:apm_modules",
        "project:apm_modules/_local",
        "project:apm_modules/_local/kit",
        "project:apm_modules/_local/kit/apm.yml",
    ]


def _staging_and_image(world: _World) -> None:
    staging = world.project / "apm_modules" / ".apm-resolution-staging" / "run" / "replacements"
    staging.mkdir(parents=True)
    (staging / "apm.yml").write_text("name: p\n", encoding="utf-8")
    (world.project / "apm_modules" / "_local").mkdir()
    (world.project / "apm_modules" / "_local" / "image.json").write_text("{}", encoding="utf-8")


def test_only_resolution_staging_the_next_run_reclaims_is_exempt(tmp_path: Path) -> None:
    """QL F: apm_modules/.apm-resolution-staging/** (reclaimed by the next install, #7004);
    nothing else under apm_modules."""
    found = _law_c(_World(tmp_path), _staging_and_image, 1, "[x] activation failed")

    assert found is not None and len(found) == 1, found
    assert "project:apm_modules/_local/image.json" in found[0]
    assert ".apm-resolution-staging" not in found[0]


def _locks(world: _World, hashed: bool) -> None:
    row = {"repo_url": "_local/kit", "name": "kit", "source": "local", "local_path": "./kit"}
    row |= {"content_hash": "sha256:00"} if hashed else {}
    lock = {"lockfile_version": "4", "dependencies": [row]}
    (world.project / "apm.lock.yaml").write_text(yaml.safe_dump(lock), encoding="utf-8")
    (world.project / "apm_modules" / "_local").mkdir(parents=True)  # an installed project


def _refresh_image(world: _World) -> None:
    image = world.project / "apm_modules" / "_local" / "kit" / ".apm" / "hooks"
    image.mkdir(parents=True)
    (image / "kit.json").write_text("{}", encoding="utf-8")


@pytest.mark.parametrize("hashed", [False, True], ids=["unlocked", "lock-recorded"])
def test_a_local_image_is_judged_against_the_lock(tmp_path: Path, hashed: bool) -> None:
    """QL D clause: an image whose dependency the lock records no digest for cannot desync;
    a lock-recorded image stays judged, on the oracle and the driver path alike."""
    world = _World(tmp_path)
    _locks(world, hashed)
    roots = {"project": world.project}
    before = law_c.capture(roots)
    oracle = _law_c(world, _refresh_image, 1, "[x] content_types refused")
    driver_found = law_c.unexempt(before, law_c.capture(roots))

    assert (oracle == []) is not hashed, oracle
    assert (driver_found == []) is not hashed, driver_found


def _fetched_with_a_process_file(roots) -> None:
    _fetched(roots)
    (roots["home"] / ".cache" / "apm" / "last_version_check").write_text("0", encoding="utf-8")


def test_a_per_process_file_keeps_the_cache_parents_exempt(tmp_path: Path) -> None:
    """A fetch of an allowed source plus the version check under ~/.cache/apm: no write."""
    found = _unexempt_after(tmp_path, _fetched_with_a_process_file, "[x] ref '+main' refused")

    assert found == []


@pytest.mark.parametrize("root", [".cache/apm", "Library/Caches/apm", "AppData/Local/apm/Cache"])
def test_every_os_cache_root_is_judged_alike(tmp_path: Path, root: str) -> None:
    """APM's cache root per OS (cache/paths.py): an allowed fetch is no write; a file
    beside the root, in its parents, stays one."""

    def plant(roots) -> None:
        checkout = roots["home"] / root / "git" / "checkouts_v1" / "ab" / "full"
        checkout.mkdir(parents=True)
        (checkout / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (roots["home"] / root / "last_version_check").write_text("0", encoding="utf-8")

    def plant_and_stray(roots) -> None:
        plant(roots)
        (roots["home"] / root.split("/")[0] / "stray").write_text("x", encoding="utf-8")

    assert _unexempt_after(tmp_path / "a", plant, "[x] ref '+main' refused") == []
    stray = _unexempt_after(tmp_path / "b", plant_and_stray, "[x] ref '+main' refused")
    assert f"home:{root.split('/')[0]}/stray" in stray


def _market_index(roots) -> None:
    index = roots["home"] / ".apm" / "cache" / "marketplace"
    index.mkdir(parents=True)
    for name in ("lifecycle-market.json", "lifecycle-market.meta.json"):
        (index / name).write_text("{}", encoding="utf-8")


@pytest.mark.parametrize(
    ("output", "red"),
    [
        ("[x] lifecycle/p-exec -- denied by pattern: **/p-exec", False),
        ("[x] marketplace 'lifecycle-market' is blocked by org policy", True),
    ],
    ids=["entry-repo-denied", "marketplace-itself-denied"],
)
def test_a_marketplace_index_is_judged_by_its_own_source(
    tmp_path: Path, output: str, red: bool
) -> None:
    """QL A2: the index's source is the marketplace. A deny of the entry's repo leaves the
    allowed marketplace's index exempt; a deny naming the marketplace keeps it a write."""
    found = _unexempt_after(tmp_path, _market_index, output)

    assert ("home:.apm/cache/marketplace/lifecycle-market.json" in found) is red, found


def test_only_the_named_fault_switches_mark_an_injected_failure() -> None:
    """QL F: a product fault-injection switch armed makes the failure the test's own."""
    assert law_c.injected_fault({"APM_TEST_PERSONAL_APPLY": "kill"})
    assert law_c.injected_fault({"APM_TEST_PRELOAD_FAULT": "1"})
    assert not law_c.injected_fault({"APM_TEST_PERSONAL_APPLY": ""})
    assert not law_c.injected_fault({"APM_TEST_ADMIN_POLICY_FILE": "/p.yml", "CI": "1"})


def test_an_unlisted_switch_or_none_keeps_a_refusal_judged(tmp_path: Path) -> None:
    """Negative control for the fault-switch skip: the list is closed."""
    refused = CommandResult(("apm", "install"), 1, "[x] refused", "", tmp_path)

    assert law_c.judges(refused, {})
    assert law_c.judges(refused, {"APM_TEST_FOREIGN_OWNED": "1", "APM_TEST_PREVIOUS_STATE": "x"})
    assert not law_c.judges(refused, {"APM_TEST_PERSONAL_APPLY": "kill"})
    assert not law_c.judges(CommandResult(("apm", "install"), 0, "", "", tmp_path), {})


class _Parked:
    """A scene whose first install parks; each command writes one marker file."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls: list[tuple[str, ...]] = []

    def snapshot(self) -> frozenset[str]:
        return frozenset(path.name for path in self.root.iterdir())

    def run(self, argv: tuple[str, ...]) -> CommandResult:
        self.calls.append(argv)
        (self.root / f"wrote-{len(self.calls)}").write_text("x", encoding="utf-8")
        parked = len(self.calls) == 1
        return CommandResult(
            ("apm", *argv), 1, "Parked" if parked else "[x] refused", "", self.root
        )


def test_the_approved_window_holds_the_final_commands_writes_only(tmp_path: Path) -> None:
    """The Parked install's write is outside the window; the final refused install's own
    write is inside it, so Law C still judges what that command wrote."""
    scene = _Parked(tmp_path)

    before, result = approved_window(
        scene.run, lambda spec: scene.run(("approve", spec)), scene.snapshot, "kit"
    )
    written = scene.snapshot() - before

    assert result.stdout == "[x] refused"
    assert written == {"wrote-3"}


def test_a_folder_the_actor_created_is_the_actors_until_apm_writes_under_it(
    tmp_path: Path,
) -> None:
    """A seam step's user write creates its folders; they are the actor's, but an APM
    write beside the user's file in that folder stays red (J28 step 14)."""
    roots = {"project": tmp_path / "project"}
    roots["project"].mkdir()
    before = law_c.capture(roots)
    skill = roots["project"] / ".claude" / "skills" / "my-other"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("mine", encoding="utf-8")
    actor = ("project:.claude/skills/my-other/SKILL.md",)
    only_actor = law_c.capture(roots)
    (skill / "apm-copy.md").write_text("apm", encoding="utf-8")
    with_apm = law_c.capture(roots)

    assert law_c.unexempt(before, only_actor, actor=actor) == []
    assert law_c.unexempt(before, with_apm, actor=actor) == [
        "project:.claude",
        "project:.claude/skills",
        "project:.claude/skills/my-other",
        "project:.claude/skills/my-other/apm-copy.md",
    ]


@pytest.mark.parametrize(("extra", "red"), [(False, False), (True, True)], ids=["actor", "apm"])
def test_a_journey_seam_write_is_the_actors_on_the_oracle_path(
    tmp_path: Path, extra: bool, red: bool
) -> None:
    """check_cross_cutting's Law C honours Operation.actor_paths (a journey seam step)."""
    world = _World(tmp_path)
    before = world.observe()
    (world.project / "mine.md").write_text("user", encoding="utf-8")
    if extra:
        (world.project / "apm-wrote.md").write_text("apm", encoding="utf-8")
    after = world.observe()
    result = CommandResult(("apm", "profile"), 1, "[x] refused", "", world.project)
    op = oracles.Operation(name="profile", command="profile", actor_paths=("project:mine.md",))

    found = oracles._CHECKS["C"](before, after, result, None, op)

    assert found is not None
    assert bool(found) is red, found
    assert all("mine.md" not in violation.message for violation in found)


@pytest.mark.parametrize("armed", [True, False], ids=["fault-switch", "no-switch"])
def test_an_injected_fault_is_judged_by_i7_not_law_c(tmp_path: Path, armed: bool) -> None:
    """QL (A): an armed product fault switch makes exit 1 a failure. Law C stands aside,
    I7 still judges the moved state; without the switch, Law C judges the same writes."""
    world = _World(tmp_path)
    before = world.observe()
    (world.project / "apm.yml").write_text("name: p\nversion: 2.0.0\n", encoding="utf-8")
    _overlay(world)
    after = world.observe()
    result = CommandResult(
        ("apm", "uninstall", "pkg"), 1, "[x] lock write failed", "", world.project
    )
    op = oracles.Operation(name="uninstall", command="uninstall", injected_fault=armed)

    law_c_found = oracles._CHECKS["C"](before, after, result, None, op)
    i7_found = oracles._CHECKS["I7"](before, after, result, None, op) or []

    assert any("changed the manifest" in violation.message for violation in i7_found)
    assert (law_c_found is None) is armed, law_c_found


@pytest.mark.parametrize("switch", [*law_c.FAULT_SWITCHES, "APM_TEST_UNLISTED", None])
def test_the_driver_and_the_oracles_exempt_the_same_closed_list(
    tmp_path: Path, switch: str | None
) -> None:
    """QL (A), one predicate: driver.run (law_c.judges on the env) and the oracles
    (Operation.injected_fault) exempt exactly the closed list; both still judge a
    refusal under an unlisted switch or none."""
    env = {switch: "1"} if switch else {}
    world = _World(tmp_path)
    before = world.observe()
    _overlay(world)
    after = world.observe()
    result = CommandResult(("apm", "install"), 1, "[x] refused", "", world.project)
    op = oracles.Operation(
        name="install", command="install", injected_fault=law_c.injected_fault(env)
    )

    driver_judges = law_c.judges(result, env)
    oracle_found = oracles._CHECKS["C"](before, after, result, None, op)

    assert driver_judges is (switch not in law_c.FAULT_SWITCHES)
    assert (oracle_found is not None and len(oracle_found) == 1) is driver_judges, oracle_found


@pytest.mark.parametrize("off", [True, False], ids=["switched-off", "on"])
def test_switching_law_c_off_stops_the_driver_and_the_oracles_alike(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, off: bool
) -> None:
    """One predicate honours APM_LIFECYCLE_LAW_C=0 on every path (QL #6999 item 8)."""
    if off:
        monkeypatch.setenv(law_c.ENV, "0")
    else:
        monkeypatch.delenv(law_c.ENV, raising=False)
    world = _World(tmp_path)
    before = world.observe()
    _overlay(world)
    after = world.observe()
    result = CommandResult(("apm", "install"), 1, "[x] refused", "", world.project)
    op = oracles.Operation(name="install", command="install")

    found = oracles._CHECKS["C"](before, after, result, None, op)

    assert law_c.judges(result, {}) is not off
    assert (found is None) is off, found


def test_a_subproject_world_watches_its_worktrees_apm_state(tmp_path: Path) -> None:
    """Law C roots follow the git worktree, not world.project (#7032): a project below
    the worktree root also has that worktree's .git/apm and .git/info watched; a
    root-level project's roots are unchanged; a linked worktree resolves its gitdir."""
    checkout = tmp_path / "checkout"
    (checkout / ".git" / "apm").mkdir(parents=True)
    (checkout / "moved").mkdir()
    linked = tmp_path / "linked"
    (linked / "sub").mkdir(parents=True)
    (linked / ".git").write_text(f"gitdir: {checkout / '.git'}\n", encoding="utf-8")

    def roots(project: Path) -> dict[str, Path]:
        return law_c.world_roots(type("W", (), {"project": project, "env": {}})())

    assert roots(checkout) == {"project": checkout}
    assert roots(checkout / "moved") == {
        "project": checkout / "moved",
        "git-apm": checkout / ".git" / "apm",
        "git-info": checkout / ".git" / "info",
    }
    assert roots(linked / "sub")["git-apm"] == (checkout / ".git" / "apm").resolve()
    assert roots(tmp_path / "elsewhere") == {"project": tmp_path / "elsewhere"}


@pytest.mark.parametrize(
    ("root_id", "path", "judged"),
    [("git-info", "exclude", True), ("git-info", "attributes", False), ("git-apm", "x.json", True)],
)
def test_only_apms_files_under_the_worktree_git_are_judged(
    root_id: str, path: str, judged: bool
) -> None:
    assert law_c.exempt(root_id, path) is not judged


_BLOCK = (
    "# >>> APM-managed personal harness files: /w\n"
    "/sub/CLAUDE.local.md\n"
    "# <<< APM-managed personal harness files: /w\n"
)
_USER = "# my own line\n/mine.txt\n"
_COVER = "/moved/CLAUDE.local.md\n"


@pytest.mark.parametrize(
    ("after", "exists", "repaired"),
    [
        (_BLOCK.replace("/sub/", _COVER + "/sub/", 1) + _USER, True, True),
        (_BLOCK.replace("/sub/", _COVER + "/sub/", 1) + "/mine.txt\n", True, False),
        (_BLOCK.replace("/sub/", _COVER + "/sub/", 1) + _USER, False, False),
        (_BLOCK + _USER + _BLOCK.replace("/sub/CLAUDE", "/moved/CLAUDE"), True, False),
        (_BLOCK.replace("/sub/", "/moved/main.py\n/sub/", 1) + _USER, True, False),
    ],
    ids=[
        "re-cover-an-existing-file",
        "user-line-changed",
        "cover-for-a-missing-file",
        "new-block",
        "cover-for-a-non-personal-file",
    ],
)
def test_a_refusal_may_only_re_cover_an_exposed_personal_file(
    tmp_path: Path, after: str, exists: bool, repaired: bool
) -> None:
    """QL's carve-out (#7040): after a subproject moved, a refusal may add, inside APM's own
    exclude block, a line covering a personal file that exists there. A changed user line,
    a cover for a missing file or a new block stays a Law C write, as does any .git/apm write."""
    info = tmp_path / ".git" / "info"
    info.mkdir(parents=True)
    (info / "exclude").write_bytes(after.encode("utf-8"))
    if exists:
        (tmp_path / "moved").mkdir()
        (tmp_path / "moved" / "CLAUDE.local.md").write_text("mine\n", encoding="utf-8")
        (tmp_path / "moved" / "main.py").write_text("print()\n", encoding="utf-8")
    record = {"instructions": {"files": {"sub/CLAUDE.local.md": {}}}}
    (tmp_path / ".git" / "apm").mkdir()
    (tmp_path / ".git" / "apm" / "harness-overlay.json").write_text(
        json.dumps(record), encoding="utf-8"
    )
    roots = {"git-info": info, "git-apm": tmp_path / ".git" / "apm"}
    found = ["git-info:exclude", "git-apm:harness-overlay.json"]

    left = law_c.without_cover_repair(found, roots, _BLOCK + _USER, after)

    assert ("git-info:exclude" not in left) is repaired, left
    assert "git-apm:harness-overlay.json" in left
    assert law_c.exclude_text(roots) == after


@pytest.mark.parametrize(("declared", "refusal"), [(False, True), (True, False)])
def test_a_preload_crash_is_a_refusal_unless_it_declares_its_fault(
    tmp_path: Path, declared: bool, refusal: bool
) -> None:
    """QL 13:09 ruling 3: a sitecustomize preload that kills the run (os._exit(3)) is a
    Law C refusal unless it declares APM_TEST_PRELOAD_FAULT; declared, I7 judges it."""
    env = {"PYTHONPATH": str(tmp_path / "hook")}
    if declared:
        env["APM_TEST_PRELOAD_FAULT"] = "1"
    crashed = CommandResult(("apm", "install"), 3, "", "", tmp_path)

    assert law_c.judged(crashed, law_c.injected_fault(env)) is refusal


@pytest.mark.parametrize(
    ("line", "matches"),
    [
        (
            "Law C: refused uninstall (exit 1) wrote ['project:.claude/skills', "
            "'project:.claude/skills/review', 'project:.claude/skills/review/SKILL.md', "
            "'project:.gitattributes', 'project:apm_modules/_local', "
            "'project:apm_modules/_local/review', 'project:apm_modules/_local/review/SKILL.md', "
            "'project:.git/apm/harness-overlay.json', 'project:apm.lock.yaml', "
            f"'project:apm.yml', 'home:.apm/deployment-receipts/{'0' * 64}.json']",
            True,
        ),
        # One more write (the team's .claude/rules) is a different failure.
        (
            "Law C: refused uninstall (exit 1) wrote ['project:.claude/rules', "
            "'project:.claude/skills', 'project:.claude/skills/review', "
            "'project:.claude/skills/review/SKILL.md', 'project:.gitattributes', "
            "'project:apm_modules/_local', 'project:apm_modules/_local/review', "
            "'project:apm_modules/_local/review/SKILL.md', "
            "'project:.git/apm/harness-overlay.json', 'project:apm.lock.yaml', "
            f"'project:apm.yml', 'home:.apm/deployment-receipts/{'0' * 64}.json']",
            False,
        ),
        ("Law C: refused uninstall (exit 1) wrote ['project:apm.yml']", False),
        ("Integration cleanup did not finish", False),
    ],
    ids=["exact", "one-more-write", "other-writes", "old-signature"],
)
def test_the_7029_known_cell_matches_only_its_exact_refusal(line: str, matches: bool) -> None:
    """QL 13:09: #7029 stays a strict known cell keyed to its exact Law C line; any other
    write list (or the pre-Law-C message) fails the cell instead of passing as known."""
    import re

    from tests.lifecycle.scenarios.test_team_overlay import _RELEASE_NONFATAL

    assert bool(re.search(_RELEASE_NONFATAL.match, line)) is matches, line


# --------------------------------------------------------------------------- carve-out G (#6989)

_ORIGIN = "reg.example/nvidia/skills/x"
_DIGEST = "sha256:" + "a" * 64


def _status(sequence: int, status: str, seen: bool, **extra) -> bytes:
    data = {
        "version": 1,
        "origin": _ORIGIN,
        "digest": _DIGEST,
        "highest_sequence": sequence,
        "status": status,
        "withdrawn_seen": seen,
        **extra,
    }
    return (json.dumps(data, indent=2, sort_keys=True) + "\n").encode()


def _refusal_writes(tmp_path: Path, before_files: dict, after_files: dict) -> list[str]:
    """Law C as the driver judges a refused install that changed APM_HOME's OCI state."""
    home = tmp_path / "home"
    (home / ".apm").mkdir(parents=True, exist_ok=True)
    roots = {"home": home}

    def lay(files: dict) -> None:
        for rel, data in files.items():
            path = home / ".apm" / rel
            if data is None:
                path.unlink(missing_ok=True)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    lay(before_files)
    before, state = law_c.capture(roots), law_c.oci_state_text(roots)
    lay(after_files)
    found = law_c.unexempt(before, law_c.capture(roots))
    return law_c.without_strictening(found, state, law_c.oci_state_text(roots))


STATUS = "oci-status/" + "1" * 64 + ".json"
OTHER = "oci-status/" + "2" * 64 + ".json"
CACHE = "oci-trust-cache/oci-trust-cache.json"


@pytest.mark.parametrize(
    ("before", "after"),
    [
        pytest.param({}, {STATUS: _status(3, "withdrawn", True)}, id="g1-withdrawal-added"),
        pytest.param(
            {STATUS: _status(3, "active", False)},
            {STATUS: _status(4, "withdrawn", True)},
            id="g1-sequence-raised-to-withdrawal",
        ),
        pytest.param(
            {STATUS: _status(5, "active", False)},
            {STATUS: _status(5, "active", True)},
            id="g1-older-withdrawal-seen",
        ),
        pytest.param(
            {CACHE: json.dumps({"k1": {"signer": "s", "expires": 9}}).encode()},
            {
                CACHE: json.dumps(
                    {"k1": {"signer": "s", "expires": 9}, "k2": {"status": "revoked"}}
                ).encode()
            },
            id="g2-revocation-added",
        ),
    ],
)
def test_carve_out_g_admits_a_verified_strictening_only(tmp_path, before, after):
    assert _refusal_writes(tmp_path, before, after) == []


@pytest.mark.parametrize(
    ("before", "after", "written"),
    [
        pytest.param(
            {},
            {STATUS: _status(4, "active", False)},
            "home:.apm/" + STATUS,
            id="mutant-refusal-writes-a-good-entry",
        ),
        pytest.param(
            {STATUS: _status(6, "withdrawn", True)},
            {STATUS: _status(2, "withdrawn", True)},
            "home:.apm/" + STATUS,
            id="mutant-sequence-lowered",
        ),
        pytest.param(
            {STATUS: _status(3, "active", False), OTHER: _status(1, "active", False)},
            {STATUS: _status(4, "withdrawn", True), OTHER: _status(2, "active", False)},
            "home:.apm/" + OTHER,
            id="mutant-unrelated-entry-rewritten",
        ),
        pytest.param(
            {STATUS: _status(3, "withdrawn", True)},
            {STATUS: None},
            "home:.apm/" + STATUS,
            id="mutant-withdrawal-removed",
        ),
        pytest.param(
            {STATUS: _status(3, "withdrawn", True)},
            {STATUS: _status(3, "active", False)},
            "home:.apm/" + STATUS,
            id="mutant-withdrawal-cleared",
        ),
        pytest.param(
            {},
            {CACHE: json.dumps({"k1": {"signer": "s", "expires": 9}}).encode()},
            "home:.apm/" + CACHE,
            id="mutant-good-crypto-result",
        ),
        pytest.param(
            {CACHE: json.dumps({"k1": {"signer": "s", "expires": 9}}).encode()},
            {
                CACHE: json.dumps(
                    {"k1": {"signer": "s", "expires": 99}, "k2": {"status": "revoked"}}
                ).encode()
            },
            "home:.apm/" + CACHE,
            id="mutant-ttl-extended-beside-a-revocation",
        ),
        pytest.param(
            {},
            {STATUS: b'{"status": "withdrawn"'},
            "home:.apm/" + STATUS,
            id="mutant-partial-file",
        ),
    ],
)
def test_carve_out_g_keeps_every_other_oci_state_write_a_law_c_finding(
    tmp_path, before, after, written
):
    assert written in _refusal_writes(tmp_path, before, after)


@pytest.mark.parametrize(
    "digest",
    [
        "sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81",  # manifest
        "sha256:01f6bc18bd29ff0fbd2f992710ea9d149f86d5da9c4be79bf05bd6b243132782",  # signed content
    ],
)
def test_a_withdrawal_remembered_under_any_status_key_is_a_g1_strictening(digest: str) -> None:
    """Carve-out G1 accepts the req-oci-018 keys: manifest, layer and signed content digest."""
    from apm_cli.deps.oci.install import PAYLOAD_STATUS_ORIGIN
    from apm_cli.deps.oci.status import _STORE_VERSION

    record = {
        "version": _STORE_VERSION,
        "origin": PAYLOAD_STATUS_ORIGIN,
        "digest": digest,
        "highest_sequence": 1,
        "status": "withdrawn",
        "withdrawn_seen": True,
    }
    key = "apm_home:oci-status/" + "a" * 64 + ".json"
    good = {key: json.dumps({**record, "status": "active", "withdrawn_seen": False}).encode()}

    assert law_c.strictenings({}, {key: json.dumps(record).encode()}) == {key}
    assert law_c.strictenings({}, good) == frozenset()
