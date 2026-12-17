"""#5955 auto-detection corpus: the manifest and its Tier R replicas (QL S1).

Each replica must write exactly the tree its class declares, so the detection
cells built on it (S2, S3) test the layout the class names and nothing else.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
import yaml

from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle.scenarios._autodetect_corpus import CORPUS, load_corpus, materialize, release

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-effective-install-target-selection"),
]

_CLASSES = load_corpus()


def _tree(root: Path) -> set[str]:
    """Every file and directory under *root*, directories with a trailing '/'."""
    found: set[str] = set()
    for folder, dirs, files in os.walk(root):
        rel = Path(folder).relative_to(root).as_posix()
        prefix = "" if rel == "." else f"{rel}/"
        found.update(f"{prefix}{d}/" for d in dirs)
        found.update(f"{prefix}{f}" for f in files)
    return found


def _declared(entries: tuple[str, ...]) -> set[str]:
    """The declared entries plus every parent directory they imply."""
    out: set[str] = set()
    for rel in entries:
        parts = rel.rstrip("/").split("/")
        out.update("/".join(parts[:depth]) + "/" for depth in range(1, len(parts)))
        out.add(rel)
    return out


def test_the_manifest_holds_twenty_three_classes_with_known_targets() -> None:
    data = yaml.safe_load(CORPUS.read_text(encoding="utf-8"))
    ids = [row["id"] for row in data["classes"]]

    assert data["schema"] == 1
    assert ids == [f"C{n:02d}" for n in range(1, 24)]
    # C21-C23 are the user-scope (-g) classes of #5955 record clause 5.
    user = [row["id"] for row in data["classes"] if row.get("scope") == "user"]
    assert user == ["C21", "C22", "C23"]
    unknown = {
        target
        for row in data["classes"]
        for target in row["expected"]["targets"]
        if target not in KNOWN_TARGETS
    }
    assert unknown == set()
    assert {row["expected"]["tier"] for row in data["classes"]} <= {"T1", "T3", "T4", "T5"}
    refusals = [row for row in data["classes"] if row["expected"].get("error")]
    assert {row["expected"]["error"] for row in refusals} <= {"NoHarnessError"}
    assert all(
        "--target" in row["expected"]["names"] and not row["expected"]["targets"]
        for row in refusals
    )


@pytest.mark.parametrize("entry", _CLASSES, ids=[c.id for c in _CLASSES])
def test_each_replica_writes_exactly_its_declared_tree(tmp_path: Path, entry) -> None:
    project, home = tmp_path / "project", tmp_path / "home"

    materialize(entry, project, home)
    try:
        assert _tree(project) == _declared(entry.project)
        if not entry.unreadable:
            assert _tree(home) == _declared(entry.home)
        for rel, text in entry.content.items():
            root = project if rel in entry.project else home
            assert root.joinpath(*rel.split("/")).read_text(encoding="utf-8") == text
        if entry.unreadable and os.name != "nt":
            for rel in entry.unreadable:
                assert home.joinpath(*rel.rstrip("/").split("/")).stat().st_mode & 0o777 == 0
    finally:
        release(entry, home)


def test_every_pinned_real_repo_names_a_commit() -> None:
    data = yaml.safe_load(CORPUS.read_text(encoding="utf-8"))
    pinned = [row for row in data["classes"] if row.get("modelled_on")]

    assert pinned, "Tier P pins at least one real repo"
    for row in pinned:
        source = row["modelled_on"]
        assert re.fullmatch(r"[\w.-]+/[\w.-]+", source["repo"]), row["id"]
        assert re.fullmatch(r"[0-9a-f]{40}", source["sha"]), row["id"]
        assert source["markers"], row["id"]


def _harnesses(markers: set[str]) -> set[str]:
    """The harnesses SIGNAL_WHITELIST selects from root marker paths ('dir/' or 'file')."""
    from apm_cli.core.target_detection import SIGNAL_WHITELIST

    return {
        target
        for target, kind, path in SIGNAL_WHITELIST
        if (f"{path}/" if kind == "dir" else path) in markers
    }


def test_every_pin_selects_the_same_harnesses_as_its_replica() -> None:
    """A real repo pins a class only when its markers say what the replica says."""
    data = yaml.safe_load(CORPUS.read_text(encoding="utf-8"))
    for row in data["classes"]:
        source = row.get("modelled_on")
        if not source:
            continue
        replica: set[str] = set()
        for rel in row["project"]:
            parts = rel.rstrip("/").split("/")
            replica.update("/".join(parts[:depth]) + "/" for depth in range(1, len(parts)))
            replica.add(rel)
        assert _harnesses(set(source["markers"])) == _harnesses(replica), row["id"]
        # A pinned apm.yml may declare targets: and bypass detection entirely.
        declares = "targets:" in (row.get("content") or {}).get("apm.yml", "")
        assert "apm.yml" not in source["markers"] or declares, row["id"]


_USER_CLASSES = [entry for entry in _CLASSES if entry.scope == "user"]


@pytest.mark.parametrize("entry", _USER_CLASSES, ids=[c.id for c in _USER_CLASSES])
def test_each_user_scope_class_selects_its_harnesses_under_an_isolated_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry
) -> None:
    """#5955 record clause 5 (C21, C22 red at main: agent-skills was never detected
    at -g): an existing ~/.agents/skills/ selects agent-skills alongside the other
    detected harnesses; a bare ~/.agents/ selects nothing (C23)."""
    from apm_cli.integration.targets import USER_ROOT_VARIABLES, active_targets_user_scope

    project, home = tmp_path / "project", tmp_path / "home"
    materialize(entry, project, home)
    for variable in USER_ROOT_VARIABLES.values():
        monkeypatch.delenv(variable.env_var, raising=False)  # HOME alone decides
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.chdir(project)

    selected = {profile.name for profile in active_targets_user_scope(create_config=False)}

    assert selected == set(entry.expected.targets), entry.note
    assert (home / ".agents").is_dir(), "precondition: every user class has ~/.agents/"
