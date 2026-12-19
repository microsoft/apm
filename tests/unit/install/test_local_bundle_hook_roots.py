"""The local-bundle unresolved-root filter reads every hook shape the integrator does (#6823)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.install.local_bundle_hook_roots import (
    markdown_plugin_root_skip,
    skip_unrewritable_hooks,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-local-bundle-hook-trust")]

ROOT = "${CLAUDE_PLUGIN_ROOT}"


def _write(path: Path, data: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_every_hook_shape_with_an_unresolved_root_is_dropped(tmp_path: Path) -> None:
    """Flat handlers, shell-specific keys and a normalized naked event map are read
    through the canonical walker, so none is written with ${CLAUDE_PLUGIN_ROOT}."""
    stage = tmp_path / "stage"
    _write(stage / "bin" / "start.sh", "")  # a script the bundle ships
    wrapped = _write(
        stage / "hooks" / "hooks.json",
        {
            "hooks": {
                "SessionStart": [
                    {"type": "command", "command": f"{ROOT}/bin/absent.sh"},  # flat
                    {
                        "hooks": [
                            {"type": "command", "bash": f"{ROOT}/bin/absent.sh"},  # shell key
                            {"type": "command", "command": f"{ROOT}/bin/start.sh"},  # rewritable
                        ]
                    },
                ]
            }
        },
    )
    naked = _write(
        stage / ".apm" / "hooks" / "extra.json",  # what normalization materializes
        {"Stop": [{"hooks": [{"type": "command", "command": f"{ROOT}/bin/absent.sh"}]}]},
    )

    skip_unrewritable_hooks(stage, "bundle", "fix", False)

    kept = json.loads(wrapped.read_text(encoding="utf-8"))
    assert kept == {
        "hooks": {
            "SessionStart": [
                {"hooks": [{"type": "command", "command": f"{ROOT}/bin/start.sh"}]},
            ]
        }
    }
    assert "absent.sh" not in naked.read_text(encoding="utf-8")


def test_a_hook_with_only_rewritable_roots_is_left_byte_identical(tmp_path: Path) -> None:
    stage = tmp_path / "stage"
    _write(stage / "bin" / "start.sh", "")
    config = _write(
        stage / "hooks" / "hooks.json",
        {"hooks": {"Stop": [{"type": "command", "command": f"{ROOT}/bin/start.sh"}]}},
    )
    before = config.read_bytes()

    skip_unrewritable_hooks(stage, "bundle", "fix", False)

    assert config.read_bytes() == before


class _Warnings:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def warning(self, message: str) -> None:
        self.lines.append(message)


def test_a_script_the_bundle_does_not_ship_names_a_repack_not_the_native_route(
    tmp_path: Path,
) -> None:
    """#6826 FZz1K: declaring the bundle natively cannot supply a missing script, so the
    skip names the missing path and the get-or-repack remedy instead."""
    stage = tmp_path / "stage"
    _write(
        stage / "hooks" / "hooks.json",
        {"hooks": {"Stop": [{"type": "command", "command": f"{ROOT}/bin/absent.sh"}]}},
    )
    logger = _Warnings()

    skip_unrewritable_hooks(stage, "bundle", "Declare the bundle folder natively.", logger)

    (line,) = logger.lines
    # The masked command does not show the path, so the line names a script, not it.
    assert "it runs a script from ${CLAUDE_PLUGIN_ROOT}, which the bundle does not ship" in line
    assert "Get a bundle that includes it, or ask its publisher to repack it." in line
    assert "Declare the bundle folder natively." not in line


def test_the_missing_script_warning_never_prints_a_credential_in_its_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6826 FcJHX: the missing script path comes from the hook command, so it is
    masked by the same owner as the command; a credential value never prints."""
    secret = "s3cr3t-value-6826"
    monkeypatch.setenv("GITHUB_TOKEN", secret)
    stage = tmp_path / "stage"
    _write(
        stage / "hooks" / "hooks.json",
        {"hooks": {"Stop": [{"type": "command", "command": f"{ROOT}/bin/{secret}.sh"}]}},
    )
    logger = _Warnings()

    skip_unrewritable_hooks(stage, "bundle", "Declare the bundle folder natively.", logger)

    (line,) = logger.lines
    assert "from ${CLAUDE_PLUGIN_ROOT}, which the bundle does not ship" in line, line
    assert secret not in line, line


def test_the_missing_script_warning_never_prints_a_literal_credential_the_command_hid(
    tmp_path: Path,
) -> None:
    """#6826 Fd9bm: a credential written literally in the script path is no env value,
    so masking by value cannot know it; the path is repeated only where the masked
    command shows it."""
    literal = "hunter2literal"
    stage = tmp_path / "stage"
    _write(
        stage / "hooks" / "hooks.json",
        {"hooks": {"Stop": [{"type": "command", "command": f"{ROOT}/{literal}/run.sh"}]}},
    )
    logger = _Warnings()

    skip_unrewritable_hooks(stage, "bundle", "Declare the bundle folder natively.", logger)

    (line,) = logger.lines
    assert "it runs a script from ${CLAUDE_PLUGIN_ROOT}, which the bundle does not ship" in line
    assert literal not in line, line


def test_a_short_credential_value_never_prints_on_the_skip_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6826 FdpQA: a credential value under eight characters is masked as a whole word
    in hook diagnostics (the process-wide floor stays at eight)."""
    short = "pw42x"
    monkeypatch.setenv("API_PASSWORD", short)
    stage = tmp_path / "stage"
    _write(
        stage / "hooks" / "hooks.json",
        {"hooks": {"Stop": [{"type": "command", "command": f"{short} {ROOT}/x.sh"}]}},
    )
    logger = _Warnings()

    skip_unrewritable_hooks(stage, "bundle", "Declare the bundle folder natively.", logger)

    (line,) = logger.lines
    assert line.startswith("Skipped hook command '"), line
    assert short not in line, line


def test_a_credential_in_a_label_never_prints_on_the_skip_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6826 FfdD: the file name and bundle label are not command text, so the whole
    skip line is masked by value, not only the command."""
    short = "pw42x"
    monkeypatch.setenv("API_PASSWORD", short)
    stage = tmp_path / "stage"
    _write(
        stage / "hooks" / f"{short}.json",
        {"hooks": {"Stop": [{"type": "command", "command": f"{ROOT}/bin/absent.sh"}]}},
    )
    logger = _Warnings()

    skip_unrewritable_hooks(stage, short, "Declare the bundle folder natively.", logger)

    (line,) = logger.lines
    assert line.startswith("Skipped hook command '"), line
    assert short not in line, line


def test_the_same_handler_in_two_hook_files_is_named_for_each_file(tmp_path: Path) -> None:
    """#6826 FfeDg: two separate hook files that declare the same event and command
    both lose the handler, and each file is named (only a normalization copy is
    named once)."""
    stage = tmp_path / "stage"
    document = {"hooks": {"Stop": [{"type": "command", "command": f"{ROOT}/bin/absent.sh"}]}}
    first = _write(stage / "hooks" / "first.json", document)
    second = _write(stage / "hooks" / "second.json", document)
    logger = _Warnings()

    skip_unrewritable_hooks(stage, "bundle", "fix", logger)

    assert len(logger.lines) == 2, logger.lines
    assert any("(Stop in first.json)" in line for line in logger.lines), logger.lines
    assert any("(Stop in second.json)" in line for line in logger.lines), logger.lines
    for config in (first, second):
        assert "absent.sh" not in config.read_text(encoding="utf-8")


def test_a_root_reference_without_a_shipped_script_keeps_the_native_route(
    tmp_path: Path,
) -> None:
    """A reference that needs only the plugin root (no script path) is still told to
    declare the bundle natively."""
    stage = tmp_path / "stage"
    _write(
        stage / "hooks" / "hooks.json",
        {"hooks": {"Stop": [{"type": "command", "command": f"cd {ROOT} && ./run"}]}},
    )
    logger = _Warnings()

    skip_unrewritable_hooks(stage, "bundle", "Declare the bundle folder natively.", logger)

    (line,) = logger.lines
    assert line.endswith("Declare the bundle folder natively.")
    assert "does not ship" not in line


def test_a_handler_normalization_copied_is_dropped_everywhere_and_named_once(
    tmp_path: Path,
) -> None:
    """The source hooks.json and its normalized copy under .apm/hooks/ hold the same
    handler: both lose it, and the skip is named once."""
    stage = tmp_path / "stage"
    document = {"hooks": {"Stop": [{"type": "command", "command": f"{ROOT}/bin/absent.sh"}]}}
    source = _write(stage / "hooks.json", document)
    copy = _write(stage / ".apm" / "hooks" / "hooks.json", document)
    logger = _Warnings()

    skip_unrewritable_hooks(stage, "bundle", "fix", logger)

    assert len(logger.lines) == 1, logger.lines
    for config in (source, copy):
        assert "absent.sh" not in config.read_text(encoding="utf-8")


def test_a_root_reference_to_a_shipped_folder_keeps_the_native_route(tmp_path: Path) -> None:
    """FU-6826c (#6826 Copilot local_bundle_hook_roots:59): a hook that changes into
    ``${CLAUDE_PLUGIN_ROOT}/scripts`` while the bundle ships ``scripts/`` lacks only the
    plugin root. It is still skipped, but told to declare the bundle natively, never to
    repack a bundle that already has the folder."""
    stage = tmp_path / "stage"
    (stage / "scripts").mkdir(parents=True)
    (stage / "scripts" / "run.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    hooks = _write(
        stage / "hooks" / "hooks.json",
        {"hooks": {"Stop": [{"type": "command", "command": f"cd {ROOT}/scripts && ./run.sh"}]}},
    )
    logger = _Warnings()

    skip_unrewritable_hooks(stage, "bundle", "Declare the bundle folder natively.", logger)

    (line,) = logger.lines
    assert line.endswith("Declare the bundle folder natively."), line
    assert "repack" not in line and "does not ship" not in line, line
    assert json.loads(hooks.read_text(encoding="utf-8"))["hooks"].get("Stop") in (None, []), (
        hooks.read_text(encoding="utf-8")
    )


def test_a_nested_script_with_the_same_tail_never_hides_a_real_skip() -> None:
    """#6826 Fgiwc: the hook stage deployed nested/demo/scripts/start.sh; the bundle's
    own scripts/start.sh was not deployed, and its skip is still reported."""
    from apm_cli.install.local_bundle_paths import warn_bundle_skips

    logger = _Warnings()

    reported = warn_bundle_skips(
        [("scripts/start.sh", "Skipped scripts/start.sh")],
        {"nested/demo/scripts/start.sh"},
        "demo",
        None,
        logger,
    )

    assert reported == 1
    assert logger.lines == ["Skipped scripts/start.sh"]


def test_a_script_the_hook_stage_rebased_is_not_reported_skipped(tmp_path: Path) -> None:
    """#6826 Fgiwc: a hook in hooks/ runs scripts/start.sh beside it; the stage deploys
    hooks/scripts/start.sh rebased to <hooks dir>/demo/scripts/start.sh, so the
    bundle path it deployed is never reported skipped."""
    from apm_cli.install.local_bundle_hooks import _bundle_sources
    from apm_cli.install.local_bundle_paths import warn_bundle_skips
    from apm_cli.integration.hook_bundle import copy_deployed_hook_bundle
    from apm_cli.integration.hook_integrator import HookIntegrator

    stage = tmp_path / "stage"
    script = stage / "hooks" / "scripts" / "start.sh"
    script.parent.mkdir(parents=True)
    script.write_text("echo start\n", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    integrator = HookIntegrator()

    copy_deployed_hook_bundle(
        integrator,
        package_path=stage,
        hook_file_dir=stage / "hooks",
        project_root=project,
        scripts=[(script.resolve(), ".claude/hooks/demo/scripts/start.sh")],
        managed_files=None,
        force=False,
        target_paths=[],
        selected_bundle_files=frozenset({script}),
    )
    logger = _Warnings()
    reported = warn_bundle_skips(
        [("hooks/scripts/start.sh", "Skipped hooks/scripts/start.sh")],
        _bundle_sources(integrator, stage),
        "demo",
        None,
        logger,
    )

    assert (project / ".claude" / "hooks" / "demo" / "scripts" / "start.sh").is_file()
    assert reported == 0
    assert logger.lines == []


_TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


def test_a_credential_in_a_hook_file_name_never_prints_on_the_skip_line(tmp_path: Path) -> None:
    """#6826: a hook config file named after a credential-shaped token is masked on the
    skip line by shape, not only by this run's env values."""
    stage = tmp_path / "stage"
    _write(
        stage / "hooks" / f"{_TOKEN}.json",
        {"hooks": {"Stop": [{"type": "command", "command": f"{ROOT}/run.sh"}]}},
    )
    logger = _Warnings()

    skip_unrewritable_hooks(stage, "bundle", "Declare the bundle folder natively.", logger)

    (line,) = logger.lines
    assert "(Stop in " in line, line
    assert _TOKEN not in line, line


def test_the_markdown_skip_line_masks_its_file_name_and_remedy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6826 thread at :84: the Markdown skip line is masked whole, so a credential-shaped
    file name and a short credential value in the remedy never print."""
    short = "pw42x"
    monkeypatch.setenv("API_PASSWORD", short)
    source = tmp_path / f"{_TOKEN}.md"
    source.write_text(
        "---\nhooks:\n  Stop:\n    - hooks:\n        - type: command\n"
        f"          command: {ROOT}/x.sh\n---\nbody\n",
        encoding="utf-8",
    )

    line = markdown_plugin_root_skip(f"agents/{_TOKEN}.md", source, f"Ask {short} to repack.")

    assert line is not None and line.startswith("Skipped packed bundle file agents/"), line
    assert _TOKEN not in line and short not in line, line
