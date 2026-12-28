"""Local plugin publication: which entry folders pack writes into and how it compares them (#2432)."""

from __future__ import annotations

import contextlib
import os
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.core.build_orchestrator import _stage_native_files
from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.core.plugin_manifest import plugin_manifest_notes_once
from apm_cli.marketplace.local_publication import (
    CHECK,
    DRY_RUN,
    PUBLISH,
    LocalPublicationError,
    LocalPublicationPlan,
    StagedEntry,
    plan_local_publication,
    publish,
)
from apm_cli.utils import realpath

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-pack-plugin-manifests")]

GENERATED = b'{\n  "name": "a"\n}\n'


def _entry(source: str, *, local: bool = True) -> SimpleNamespace:
    return SimpleNamespace(name=Path(source).name, source=source, is_local=local)


def _plugin(root: Path, name: str = "a") -> Path:
    folder = root / "plugins" / name
    folder.mkdir(parents=True)
    (folder / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\n", encoding="utf-8")
    return folder


def _plan(root: Path, packages, mode: str = PUBLISH, generated=None, staged=None):
    def stage(folder: Path) -> StagedEntry:
        if staged is not None:
            staged.append(folder.name)
        files = {"plugin.json": GENERATED} if generated is None else dict(generated)
        return StagedEntry(files)

    return plan_local_publication(root, packages, mode, stage=stage)


def _symlink(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are not available")


def test_only_a_local_entry_folder_with_an_apm_yml_is_staged(tmp_path: Path) -> None:
    _plugin(tmp_path)
    (tmp_path / "plugins" / "bare").mkdir()
    remote = tmp_path / "acme" / "remote" / "plugins" / "b"
    remote.mkdir(parents=True)
    (remote / "apm.yml").write_text("name: b\nversion: 1.0.0\n", encoding="utf-8")
    staged: list[str] = []
    packages = [
        _entry("./plugins/a"),
        _entry("./plugins/a/"),
        _entry("./plugins/bare"),
        _entry("./plugins/ghost"),
        _entry("acme/remote/plugins/b", local=False),
    ]

    plan = _plan(tmp_path, packages, staged=staged)
    created = publish(tmp_path, plan)

    assert staged == ["a"]
    assert plan.rows() == [{"path": "plugins/a/plugin.json", "status": "created"}]
    assert created == ["plugins/a/plugin.json"]
    assert (tmp_path / "plugins" / "a" / "plugin.json").read_bytes() == GENERATED
    assert not (tmp_path / "plugins" / "bare" / "plugin.json").exists()
    assert not (remote / "plugin.json").exists()


def test_each_destination_reads_as_created_unchanged_or_drift_by_mode(tmp_path: Path) -> None:
    folder = _plugin(tmp_path)
    packages = [_entry("./plugins/a")]
    generated = {"plugin.json": GENERATED, ".mcp.json": b"{}\n", "hooks.json": b'{"h": 1}\n'}
    (folder / "plugin.json").write_bytes(GENERATED)
    (folder / ".mcp.json").write_bytes(b'{"authored": true}\n')

    check = _plan(tmp_path, packages, CHECK, generated)
    dry_run = _plan(tmp_path, [packages[0]], DRY_RUN, {"hooks.json": b"{}\n"})

    assert check.rows() == [
        {"path": "plugins/a/plugin.json", "status": "unchanged"},
        {"path": "plugins/a/.mcp.json", "status": "drift"},
        {"path": "plugins/a/hooks.json", "status": "missing"},
    ]
    assert check.drifted() == ["plugins/a/.mcp.json"]
    assert dry_run.rows() == [{"path": "plugins/a/hooks.json", "status": "would_create"}]
    assert (folder / ".mcp.json").read_bytes() == b'{"authored": true}\n'
    assert not (folder / "hooks.json").exists()


@pytest.mark.windows_compat
def test_a_crlf_copy_of_the_generated_bytes_is_unchanged(tmp_path: Path) -> None:
    folder = _plugin(tmp_path)
    crlf = GENERATED.replace(b"\n", b"\r\n")
    (folder / "plugin.json").write_bytes(crlf)

    plan = _plan(tmp_path, [_entry("./plugins/a")], PUBLISH)

    assert plan.rows() == [{"path": "plugins/a/plugin.json", "status": "unchanged"}]
    assert publish(tmp_path, plan) == []
    assert (folder / "plugin.json").read_bytes() == crlf


def test_a_differing_file_is_refused_with_every_refused_path_named(tmp_path: Path) -> None:
    folder = _plugin(tmp_path)
    (folder / "plugin.json").write_text("authored\n", encoding="utf-8")
    (folder / "hooks.json").write_text("authored\n", encoding="utf-8")
    generated = {"plugin.json": GENERATED, "hooks.json": b"{}\n", ".mcp.json": b"{}\n"}

    with pytest.raises(LocalPublicationError) as refused:
        _plan(tmp_path, [_entry("./plugins/a")], generated=generated)

    message = str(refused.value)
    assert "plugins/a/plugin.json [differs from what pack would generate]" in message
    assert "plugins/a/hooks.json [differs from what pack would generate]" in message
    assert "plugins/a/.mcp.json" not in message
    assert (folder / "plugin.json").read_text(encoding="utf-8") == "authored\n"


def test_a_destination_that_is_not_a_regular_file_is_refused(tmp_path: Path) -> None:
    folder = _plugin(tmp_path)
    (folder / "plugin.json").mkdir()

    with pytest.raises(
        LocalPublicationError, match=r"plugins/a/plugin\.json \[not a regular file\]"
    ):
        _plan(tmp_path, [_entry("./plugins/a")], CHECK)


def test_a_linked_destination_or_entry_folder_is_refused_by_name(tmp_path: Path) -> None:
    folder = _plugin(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_text("keep\n", encoding="utf-8")
    _symlink(folder / "plugin.json", outside)
    _symlink(tmp_path / "plugins" / "linked", folder)

    with pytest.raises(LocalPublicationError) as refused:
        _plan(tmp_path, [_entry("./plugins/a"), _entry("./plugins/linked")])

    assert "plugins/a/plugin.json [path is a link or junction]" in str(refused.value)
    assert "plugins/linked [path is a link or junction]" in str(refused.value)
    assert outside.read_text(encoding="utf-8") == "keep\n"


def test_an_exporter_failure_names_the_entry_folder(tmp_path: Path) -> None:
    _plugin(tmp_path)

    def stage(_folder: Path) -> StagedEntry:
        raise ValueError("apm.yml is not valid\nsecond line")

    with pytest.raises(LocalPublicationError) as refused:
        plan_local_publication(tmp_path, [_entry("./plugins/a")], PUBLISH, stage=stage)

    assert "plugins/a [apm.yml is not valid]." in str(refused.value)
    assert "hand-written" not in str(refused.value)


def test_each_entry_warning_is_kept_under_its_entry_path_and_does_not_stop_the_publication(
    tmp_path: Path,
) -> None:
    for name in ("a", "b", "quiet"):
        _plugin(tmp_path, name)
    raised = {"a": ("Not packed: acme/x",), "b": ("hidden characters", "Not packed: acme/y")}

    def stage(folder: Path) -> StagedEntry:
        return StagedEntry({"plugin.json": GENERATED}, raised.get(folder.name, ()))

    plan = plan_local_publication(
        tmp_path,
        [_entry("./plugins/a"), _entry("./plugins/quiet"), _entry("./plugins/b")],
        PUBLISH,
        stage=stage,
    )
    created = publish(tmp_path, plan)

    assert plan.warnings == (
        "plugins/a: Not packed: acme/x",
        "plugins/b: hidden characters",
        "plugins/b: Not packed: acme/y",
    )
    assert created == [f"plugins/{name}/plugin.json" for name in ("a", "quiet", "b")]
    assert all((tmp_path / path).is_file() for path in created)


@pytest.mark.windows_compat
def test_publish_creates_missing_files_and_leaves_existing_ones(tmp_path: Path) -> None:
    folder = _plugin(tmp_path)
    (folder / "hooks.json").write_bytes(b"{}\n")
    generated = {"plugin.json": GENERATED, "hooks.json": b"{}\n"}
    plan = _plan(tmp_path, [_entry("./plugins/a")], generated=generated)

    created = publish(tmp_path, plan)

    assert created == ["plugins/a/plugin.json"]
    assert (folder / "plugin.json").read_bytes() == GENERATED
    assert (folder / "hooks.json").read_bytes() == b"{}\n"


def test_publish_never_replaces_a_file_that_appeared_after_the_plan(tmp_path: Path) -> None:
    folder = _plugin(tmp_path)
    plan = _plan(tmp_path, [_entry("./plugins/a")])
    (folder / "plugin.json").write_bytes(b"appeared\n")

    with pytest.raises(LocalPublicationError, match=r"plugins/a/plugin\.json \[cannot be created"):
        publish(tmp_path, plan)

    assert (folder / "plugin.json").read_bytes() == b"appeared\n"


@pytest.mark.parametrize("swapped", ["entry-folder", "ancestor"])
def test_publish_never_writes_through_a_folder_swapped_for_a_link_after_the_plan(
    tmp_path: Path, swapped: str
) -> None:
    folder = _plugin(tmp_path)
    plan = _plan(tmp_path, [_entry("./plugins/a")])
    outside = tmp_path / "outside"
    (outside / "a").mkdir(parents=True)
    if swapped == "entry-folder":
        folder.rename(tmp_path / "moved")
        _symlink(folder, outside / "a")
    else:
        folder.parent.rename(tmp_path / "moved")
        _symlink(tmp_path / "plugins", outside)

    with pytest.raises(
        LocalPublicationError,
        match=r"plugins/a/plugin\.json \[cannot be created: a link or junction appeared",
    ):
        publish(tmp_path, plan)

    assert list(outside.rglob("*")) == [outside / "a"]


@pytest.mark.parametrize("proof", ["fresh-walk", "cached-link-free-proof"])
def test_publish_discards_a_staged_file_when_the_folder_is_swapped_while_it_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, proof: str
) -> None:
    folder = _plugin(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()

    class SwapsTheFolderWhenDecoded(bytes):
        """Decoding is the step between the route check and the write."""

        def decode(self, *args: object, **kwargs: object) -> str:
            folder.rename(tmp_path / "moved")
            _symlink(folder, outside)
            return super().decode(*args, **kwargs)

    (planned,) = _plan(tmp_path, [_entry("./plugins/a")]).files
    plan = LocalPublicationPlan(
        PUBLISH, (replace(planned, content=SwapsTheFolderWhenDecoded(planned.content)),)
    )

    with contextlib.ExitStack() as command:
        if proof == "cached-link-free-proof":
            if sys.platform == "win32":
                pytest.skip("Windows keeps no link-free proofs")
            # Off Linux a command remembers the entry folder it resolved as link-free.
            monkeypatch.setattr(realpath, "_FAST", False)
            command.enter_context(invocation_scope())
            realpath.resolve_path(folder / "plugin.json")
            assert realpath.proven_link_free(folder)
        with pytest.raises(LocalPublicationError, match=r"a link or junction appeared"):
            publish(tmp_path, plan)

    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("mode", [DRY_RUN, CHECK])
def test_a_dry_run_or_a_check_writes_nothing(tmp_path: Path, mode: str) -> None:
    folder = _plugin(tmp_path)

    created = publish(tmp_path, _plan(tmp_path, [_entry("./plugins/a")], mode))

    assert created == []
    assert not (folder / "plugin.json").exists()


def _entry_with_a_secret(root: Path, name: str) -> Path:
    folder = _plugin(root, name)
    (folder / "apm.yml").write_text(
        f"name: {name}\nversion: 1.0.0\ndescription: d\nlicense: MIT\n"
        "dependencies:\n  mcp:\n    - name: srv\n      registry: false\n"
        "      transport: stdio\n      command: echo\n"
        "      env:\n        API_KEY: sk-live-abcdef0123456789\n",
        encoding="utf-8",
    )
    return folder


def test_every_entry_reports_the_credentials_withheld_from_its_mcp_servers(tmp_path: Path) -> None:
    entries = [_entry_with_a_secret(tmp_path, name) for name in ("a", "b")]

    with plugin_manifest_notes_once():  # one pack run is one note scope
        staged = [_stage_native_files(folder) for folder in entries]

    assert all(any("srv.env" in warning for warning in entry.warnings) for entry in staged)


def test_an_authored_plugin_json_that_is_not_an_object_refuses_its_entry_by_name(
    tmp_path: Path,
) -> None:
    folder = _plugin(tmp_path)
    (folder / "plugin.json").write_text("null\n", encoding="utf-8")

    with pytest.raises(LocalPublicationError, match=r"nothing was written: plugins/a \["):
        plan_local_publication(
            tmp_path, [_entry("./plugins/a")], PUBLISH, stage=_stage_native_files
        )
