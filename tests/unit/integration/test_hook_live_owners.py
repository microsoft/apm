"""One proof per live owner identity, however its records spell it (R163b)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.integration.hook_live_owners import owner_identities, proving_owners

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]


class _Ref:
    def __init__(self, canonical: str, leaf: str) -> None:
        self.canonical, self.leaf, self.is_local = canonical, leaf, False

    def get_canonical_dependency_string(self) -> str:
        return self.canonical

    def get_install_path(self, root: Path) -> Path:
        return root / self.canonical.split("/")[0] / self.leaf


class _Row:
    def __init__(self, canonical: str, leaf: str) -> None:
        self.ref = _Ref(canonical, leaf)

    def to_dependency_ref(self) -> _Ref:
        return self.ref


def _live(tmp_path: Path, *rows: tuple[str, str]):
    found = {c: _Row(c, leaf) for c, leaf in rows}
    return owner_identities({tmp_path / "apm.lock.yaml": (found, frozenset(found))})


def test_canonical_and_legacy_spellings_of_one_package_prove_one_entry(tmp_path: Path) -> None:
    live = _live(tmp_path, ("org/pkg", "pkg"))
    assert proving_owners(["org/pkg", "pkg"], live) == ["org/pkg"]
    assert proving_owners(["pkg", "org/pkg"], live) == ["pkg"]


def test_a_leaf_two_installed_packages_share_proves_no_extra_entry(tmp_path: Path) -> None:
    live = _live(tmp_path, ("one/pkg", "pkg"), ("two/pkg", "pkg"))
    assert proving_owners(["one/pkg", "two/pkg", "pkg"], live) == ["one/pkg", "two/pkg"]
    assert proving_owners(["pkg", "one/pkg", "two/pkg"], live) == ["pkg"]


def test_an_owner_no_lockfile_records_proves_nothing_beside_a_live_one(tmp_path: Path) -> None:
    live = _live(tmp_path, ("org/pkg", "pkg"))
    assert proving_owners(["other-pkg", "org/pkg"], live) == ["org/pkg"]
    assert proving_owners(["other-pkg"], live) == ["other-pkg"]  # no live owner: first record


def test_the_project_root_local_owner_is_live_beside_a_dependency(tmp_path: Path) -> None:
    (tmp_path / "apm.yml").write_text("name: myapp\nversion: 1.0.0\n", encoding="utf-8")
    live = _live(tmp_path, ("org/pkg", "pkg"))
    assert proving_owners(["org/pkg", "_local/myapp"], live) == ["org/pkg", "_local/myapp"]


def test_one_local_bundle_recorded_with_and_without_its_key_proves_one_entry(
    tmp_path: Path,
) -> None:
    live = _live(tmp_path, ("org/pkg", "pkg"))
    owners = ["local-bundle::zprod", "local-bundle::zprod::key-1"]
    assert proving_owners(owners, live) == ["local-bundle::zprod"]
    other = ["local-bundle::zprod", "local-bundle::other::key-2"]
    assert proving_owners(other, live) == other


@pytest.mark.parametrize(
    "damaged", [["x"], {"a": 1}, 7, None], ids=["list", "object", "int", "null"]
)
def test_a_record_with_a_non_text_owner_restores_no_marker(damaged: object) -> None:
    """#7890: beside a text owner of the same content it reached the live-owner lookup."""
    from apm_cli.integration.hook_event_validation import reinject_apm_source_from_sidecar

    entry = {"hooks": [{"type": "command", "command": "echo hi"}]}
    hooks = {"PreToolUse": [dict(entry), dict(entry)]}
    records = [{**entry, "_apm_source": damaged}, {**entry, "_apm_source": "_local/b"}]

    reinject_apm_source_from_sidecar(hooks, {"PreToolUse": records})

    assert hooks == {"PreToolUse": [{**entry, "_apm_source": "_local/b"}, entry]}


def test_read_merge_record_names_user_scope_path_for_non_text_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#7995: a damaged user-scope hook record names ~/.claude/apm-hooks.json, not project path."""
    import json

    from apm_cli.integration.hook_config_ownership import read_merge_record
    from apm_cli.integration.user_config_reader import UnparseableUserConfigError

    home = tmp_path / "home"
    project = tmp_path / "project"
    user_sidecar = home / ".claude" / "apm-hooks.json"
    proj_sidecar = project / ".claude" / "apm-hooks.json"
    payload = json.dumps({"PreToolUse": [{"_apm_source": ["x"]}]})

    user_sidecar.parent.mkdir(parents=True)
    user_sidecar.write_text(payload, encoding="utf-8")
    proj_sidecar.parent.mkdir(parents=True)
    proj_sidecar.write_text(payload, encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    with pytest.raises(UnparseableUserConfigError) as user_exc:
        read_merge_record(user_sidecar, project, user_scope=True)
    assert "~/.claude/apm-hooks.json" in str(user_exc.value)
    assert "found a non-text _apm_source" in str(user_exc.value)

    with pytest.raises(UnparseableUserConfigError) as proj_exc:
        read_merge_record(proj_sidecar, project, user_scope=False)
    assert ".claude/apm-hooks.json" in str(proj_exc.value)
    assert "~/.claude/apm-hooks.json" not in str(proj_exc.value)
    assert "found a non-text _apm_source" in str(proj_exc.value)
