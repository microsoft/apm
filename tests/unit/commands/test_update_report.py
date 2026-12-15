"""``apm update --format json``: planned versus observed outcomes (#2070)."""

from __future__ import annotations

import pytest

from apm_cli.commands._update_report import UpdateObserver, build_update_report
from apm_cli.install.plan import PlanEntry, UpdatePlan

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-DOC-json-output-shapes")]

A, B, C, D = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)


class _State:
    def __init__(self, plan, *, proceeded=True, rehydrate=False):
        self.plan = plan
        self.proceeded = proceeded
        self.cache_rehydration_requested = rehydrate
        self.cache_restore_required = rehydrate


def _plan() -> UpdatePlan:
    return UpdatePlan(
        entries=(
            PlanEntry("acme/one", "update", "acme/one", "main", A, None, "main", B),
            PlanEntry("acme/two", "update", "acme/two", "main", C, None, "main", D),
            PlanEntry("acme/gone", "remove", "acme/gone", "v1", A),
            PlanEntry("acme/same", "unchanged", "acme/same", "v1", A, None, "v1", A),
        )
    )


def _build(after, *, exit_code=0, dry_run=False, proceeded=True):
    before = {
        "acme/one": ("main", A, None),
        "acme/two": ("main", C, None),
        "acme/gone": ("v1", A, None),
    }
    observer = UpdateObserver(state=_State(_plan(), proceeded=proceeded), lock_before=before)
    return build_update_report(
        observer,
        scope="project",
        selected=(),
        dry_run=dry_run,
        assume_yes=True,
        exit_code=exit_code,
        lock_after=after,
    )


def test_partial_failure_reports_each_observed_outcome_and_keeps_exit() -> None:
    after = {
        "acme/one": ("main", B, None),
        "acme/two": ("main", C, None),
        "acme/gone": ("v1", A, None),
    }
    doc, code = _build(after, exit_code=1)
    data = doc["data"]
    assert code == 1 and doc["ok"] is False and data["outcome"] == "failed"
    observed = {change["lock_key"]: change["observed"] for change in data["plan"]["changes"]}
    assert observed == {
        "acme/one": "applied",
        "acme/two": "not-applied",
        "acme/gone": "not-applied",
    }
    assert data["observed"] == {"applied": 1, "not-applied": 2, "unknown": 0, "attempted": True}
    assert data["plan"]["unchanged"] == 1
    assert doc["errors"][0]["code"] == "update-failed"


def test_unreadable_lock_after_apply_is_unknown_not_success() -> None:
    doc, _ = _build(None)
    assert {change["observed"] for change in doc["data"]["plan"]["changes"]} == {"unknown"}


def test_removal_applies_when_the_row_is_gone() -> None:
    doc, _ = _build({"acme/one": ("main", B, None), "acme/two": ("main", D, None)})
    assert doc["data"]["outcome"] == "applied"
    assert doc["data"]["observed"]["applied"] == 3


def test_preview_never_reports_an_observed_outcome() -> None:
    doc, code = _build({}, dry_run=True, proceeded=False)
    assert code == 0 and doc["data"]["outcome"] == "preview"
    assert all(change["observed"] is None for change in doc["data"]["plan"]["changes"])
    assert doc["data"]["observed"]["attempted"] is False


def test_pin_commits_are_sanitized() -> None:
    plan = UpdatePlan(
        entries=(PlanEntry("acme/x", "update", "acme/x", "main", "https://u:tok@h.example/y"),)
    )
    observer = UpdateObserver(state=_State(plan, proceeded=False))
    doc, _ = build_update_report(
        observer,
        scope="project",
        selected=(),
        dry_run=True,
        assume_yes=False,
        exit_code=0,
        lock_after=None,
    )
    assert "tok" not in doc["data"]["plan"]["changes"][0]["from"]["commit"]


def _single(entry, before, after, *, exit_code=0, state=None):
    observer = UpdateObserver(
        state=state or _State(UpdatePlan(entries=(entry,))), lock_before=before
    )
    doc, _ = build_update_report(
        observer,
        scope="project",
        selected=(),
        dry_run=False,
        assume_yes=True,
        exit_code=exit_code,
        lock_after=after,
    )
    return doc


def test_local_resnapshot_is_observed_through_its_content_hash() -> None:
    entry = PlanEntry("_local/pkg", "update", "_local/pkg", None, None, "h1", None, None, "h2")
    before = {"_local/pkg": (None, None, "h1")}
    applied = _single(entry, before, {"_local/pkg": (None, None, "h2")})
    assert applied["data"]["plan"]["changes"][0]["observed"] == "applied"
    kept = _single(entry, before, {"_local/pkg": (None, None, "h1")})
    assert kept["data"]["plan"]["changes"][0]["observed"] == "not-applied"


def test_ref_only_change_needs_the_new_ref() -> None:
    entry = PlanEntry("acme/x", "update", "acme/x", "v1", A, None, "v2", A)
    doc = _single(entry, {"acme/x": ("v1", A, None)}, {"acme/x": ("v1", A, None)})
    assert doc["data"]["plan"]["changes"][0]["observed"] == "not-applied"


def test_cache_restored_only_after_a_successful_run() -> None:
    entry = PlanEntry("acme/x", "unchanged", "acme/x", "v1", A, None, "v1", A)
    state = _State(UpdatePlan(entries=(entry,)), rehydrate=True)
    assert _single(entry, {}, {}, state=state)["data"]["cache_restored"] is True
    failed = _single(entry, {}, {}, exit_code=1, state=state)
    assert failed["data"]["cache_restored"] is False


class _Tty:
    """A terminal-looking text stream."""

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        return len(text)

    def flush(self) -> None:
        pass


def test_json_update_run_never_allows_an_env_prompt_on_a_terminal(monkeypatch) -> None:
    """#2070: inside the JSON run stdout is stderr; a terminal there must not enable prompts."""
    import sys

    from apm_cli.commands._update_json import _non_interactive
    from apm_cli.core.json_envelope import reserved_stdout
    from apm_cli.utils.env_prompt import env_prompts_allowed

    for name in ("CI", "GITHUB_ACTIONS", "TRAVIS", "JENKINS_URL", "BUILDKITE", "APM_E2E_TESTS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("APM_NON_INTERACTIVE", raising=False)
    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.setattr(sys, "stderr", _Tty())
    with reserved_stdout(), _non_interactive():
        assert env_prompts_allowed(require_stdout_tty=True) is False
        assert env_prompts_allowed() is False


def test_target_equal_to_before_row_is_never_reported_applied() -> None:
    """A source-only replacement keeps ref and SHA: an unchanged row proves nothing."""
    entry = PlanEntry("acme/x", "update", "acme/x", "main", A, None, "main", A)
    row = {"acme/x": ("main", A, None)}
    failed = _single(entry, row, dict(row), exit_code=1)
    assert failed["data"]["plan"]["changes"][0]["observed"] == "unknown"


@pytest.mark.parametrize(
    "path", ["/home/Alice Smith/Client-One/tool", "C:\\Users\\Alice Smith\\Client-One\\tool"]
)
def test_a_local_path_with_spaces_is_replaced_whole_in_package_and_lock_key(path: str) -> None:
    """#2070: a local package's absolute path never leaks a suffix after its first space."""
    key = f"local:{path}"
    entry = PlanEntry(key, "update", path, None, None, "h1", None, None, "h2")
    observer = UpdateObserver(
        state=_State(UpdatePlan(entries=(entry,))), lock_before={key: (None, None, "h1")}
    )
    doc, _ = build_update_report(
        observer,
        scope="project",
        selected=(path,),
        dry_run=False,
        assume_yes=True,
        exit_code=0,
        lock_after={key: (None, None, "h2")},
    )
    change = doc["data"]["plan"]["changes"][0]
    assert change["package"] == "[local-path]"
    assert change["lock_key"] == "local:[local-path]"
    assert doc["data"]["selected"] == ["[local-path]"]
    assert "Smith" not in str(doc) and "Client-One" not in str(doc)


def test_a_bare_key_local_dependency_from_a_real_lockfile_shows_no_path_segment(tmp_path) -> None:
    """#2070: a locked local dependency is keyed by its bare path (no ``local:``); its
    package and lock_key are [local-path] and no path segment reaches the report."""
    import json

    from apm_cli.commands._update_report import lock_rows
    from apm_cli.deps.lockfile import LockFile

    target = tmp_path / "Zq Alice Smith" / "Client Qx" / "zqtool"
    target.mkdir(parents=True)
    lock = tmp_path / "apm.lock.yaml"
    lock.write_text(
        "lockfile_version: '1'\ndependencies:\n"
        f"- repo_url: _local/pkg\n  source: local\n  local_path: {json.dumps(str(target))}\n",
        encoding="utf-8",
    )
    lockfile = LockFile.read(lock)
    (dep,) = lockfile.dependencies.values()
    key = dep.get_unique_key()
    assert not key.startswith("local:"), key
    entry = PlanEntry(key, "update", key, None, None, "h1", None, None, "h2")
    observer = UpdateObserver(
        state=_State(UpdatePlan(entries=(entry,))), lock_before=lock_rows(lockfile)
    )
    doc, _ = build_update_report(
        observer,
        scope="project",
        selected=(),
        dry_run=False,
        assume_yes=True,
        exit_code=0,
        lock_after=lock_rows(lockfile),
    )
    change = doc["data"]["plan"]["changes"][0]
    assert change["package"] == change["lock_key"] == "[local-path]", change
    text = json.dumps(doc)
    for segment in ("Alice", "Smith", "Qx", "zqtool"):
        assert segment not in text, text
