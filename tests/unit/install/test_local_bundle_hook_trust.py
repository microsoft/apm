"""Local-bundle hooks are re-checked against their recorded approval (#4027)."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.install.local_bundle_hook_trust import (
    REASON_NOT_GRANTED,
    REASON_UNRECORDED,
    unadmitted_bundle_hooks,
)
from apm_cli.integration.hook_ownership import (
    LocalBundleMarkers,
    local_bundle_hook_source_marker,
    parse_local_bundle_hook_source,
)

_KEY = "hookpkg#1.0.0@sha256:" + "a" * 64


def _gate_off():
    from apm_cli.security.executables import AUTHORIZED_GATE_DISABLED, authorized_exec_map

    return authorized_exec_map(AUTHORIZED_GATE_DISABLED)


def test_marker_round_trips_the_alias_slug_and_real_key() -> None:
    marker = local_bundle_hook_source_marker("team-hooks", _KEY)
    assert parse_local_bundle_hook_source(marker) == ("team-hooks", _KEY)
    assert parse_local_bundle_hook_source(local_bundle_hook_source_marker("x")) == ("x", None)
    assert parse_local_bundle_hook_source("owner/repo") is None


def test_slug_markers_match_every_recorded_key_of_that_slug_only() -> None:
    markers = LocalBundleMarkers("hookpkg")
    assert local_bundle_hook_source_marker("hookpkg", _KEY) in markers
    assert local_bundle_hook_source_marker("hookpkg") in markers
    assert local_bundle_hook_source_marker("hookpkg-two", _KEY) not in markers


def _project(tmp_path: Path, marker: str) -> tuple[Path, list]:
    claude = tmp_path / ".claude"
    claude.mkdir(parents=True)
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": "x"}]}
    (claude / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [entry]}}))
    (claude / "apm-hooks.json").write_text(
        json.dumps({"PreToolUse": [{**entry, "_apm_source": marker}]})
    )
    return tmp_path, [SimpleNamespace(name="claude", root_dir=".claude")]


def test_granted_key_is_admitted_and_gate_off_admits_all(tmp_path: Path) -> None:
    root, targets = _project(tmp_path, local_bundle_hook_source_marker("hookpkg", _KEY))
    assert unadmitted_bundle_hooks(root, targets, lambda: {_KEY: {"hooks": True}}) == []
    assert unadmitted_bundle_hooks(root, targets, _gate_off) == []
    # A missing map is not a gate-off map: it admits nothing.
    (missing,) = unadmitted_bundle_hooks(root, targets, lambda: None)
    assert missing.reason == REASON_NOT_GRANTED


def test_revoked_or_unrecorded_key_is_not_admitted(tmp_path: Path) -> None:
    root, targets = _project(tmp_path, local_bundle_hook_source_marker("hookpkg", _KEY))
    (item,) = unadmitted_bundle_hooks(root, targets, dict)
    assert (item.slug, item.reason) == ("hookpkg", REASON_NOT_GRANTED)

    legacy, legacy_targets = _project(
        tmp_path / "legacy", local_bundle_hook_source_marker("hookpkg")
    )
    (item,) = unadmitted_bundle_hooks(legacy, legacy_targets, lambda: {_KEY: {"hooks": True}})
    assert item.reason == REASON_UNRECORDED


def test_no_deployed_bundle_hooks_never_resolves_trust(tmp_path: Path) -> None:
    calls: list[int] = []
    targets = [SimpleNamespace(name="claude", root_dir=".claude")]
    assert unadmitted_bundle_hooks(tmp_path, targets, lambda: calls.append(1)) == []
    assert calls == []


_COPILOT_SCRIPT = ".github/hooks/scripts/hookpkg/hooks/scripts/x.sh"


def _user_hook_with_cwd(project: Path, command: str, cwd: object, prepare=None) -> set[str]:
    """Write an unowned Copilot hook running *command* in *cwd*; return the hook files in use."""
    from apm_cli.install.local_bundle_hook_trust import _per_file_configs_running
    from apm_cli.integration.targets import KNOWN_TARGETS

    (project / _COPILOT_SCRIPT).parent.mkdir(parents=True)
    (project / _COPILOT_SCRIPT).write_bytes(b"#!/bin/sh\n")
    if prepare is not None:
        prepare(project)
    handler = {"type": "command", "bash": command, "cwd": cwd}
    hook = project / ".github" / "hooks" / "user.json"
    hook.write_text(json.dumps({"version": 1, "hooks": {"preToolUse": [handler]}}))
    return _per_file_configs_running(project, [KNOWN_TARGETS["copilot"]], set(), {_COPILOT_SCRIPT})


def test_a_handler_running_a_bundle_script_through_its_cwd_is_in_use(tmp_path: Path) -> None:
    """#5281: ``./x.sh`` in the script's own directory runs the bundle's script."""
    assert _user_hook_with_cwd(
        tmp_path, "./x.sh", ".github/hooks/scripts/hookpkg/hooks/scripts"
    ) == {".github/hooks/user.json"}


def test_a_handler_whose_cwd_points_elsewhere_is_not_in_use(tmp_path: Path) -> None:
    """#5281 control: a script path in an unrelated directory runs another script."""
    assert _user_hook_with_cwd(tmp_path, "./scripts/x.sh", "tools") == set()


def test_a_handler_whose_cwd_cannot_be_resolved_inside_the_project_is_in_use(
    tmp_path: Path,
) -> None:
    """#5281: an escaping, variable or non-string cwd cannot be cleared; fail closed."""
    for index, cwd in enumerate(
        ("../outside", "$HOME/hooks", "%USERPROFILE%/hooks", "~/hooks", 7, "")
    ):
        project = tmp_path / f"p{index}"
        assert _user_hook_with_cwd(project, "./x.sh", cwd) == {".github/hooks/user.json"}, cwd


_SCRIPT_DIR = _COPILOT_SCRIPT.rsplit("/", 1)[0]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
def test_a_handler_whose_cwd_links_to_the_script_directory_is_in_use(tmp_path: Path) -> None:
    """#5296 review: a cwd that is a symlink to the script's directory runs it."""

    def link(project: Path) -> None:
        (project / "lk").symlink_to(project / _SCRIPT_DIR, target_is_directory=True)

    assert _user_hook_with_cwd(tmp_path, "./x.sh", "lk", link) == {".github/hooks/user.json"}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
def test_a_handler_whose_cwd_runs_through_a_symlinked_ancestor_is_in_use(tmp_path: Path) -> None:
    """#5296 review: ``lk -> .github/hooks`` makes ``lk/scripts/...`` the script's directory."""

    def link(project: Path) -> None:
        (project / "lk").symlink_to(project / ".github" / "hooks", target_is_directory=True)

    cwd = "lk/" + _SCRIPT_DIR.removeprefix(".github/hooks/")
    assert _user_hook_with_cwd(tmp_path, "./x.sh", cwd, link) == {".github/hooks/user.json"}


def test_a_handler_whose_cwd_differs_only_in_case_is_in_use_where_case_folds(
    tmp_path: Path,
) -> None:
    """#5296 review: on a case-insensitive filesystem ``.GITHUB/...`` is the same directory."""
    probe = tmp_path / "Probe"
    probe.mkdir()
    if not (tmp_path / "probe").exists():
        pytest.skip("case-sensitive filesystem")
    cwd = _SCRIPT_DIR.replace(".github", ".GITHUB")
    project = tmp_path / "p"
    assert _user_hook_with_cwd(project, "./x.sh", cwd) == {".github/hooks/user.json"}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
def test_a_handler_whose_cwd_links_outside_the_project_is_in_use(tmp_path: Path) -> None:
    """#5296 review: a cwd that escapes through a symlink cannot be cleared; fail closed."""
    outside = tmp_path / "outside"
    outside.mkdir()

    def link(project: Path) -> None:
        (project / "external").symlink_to(outside, target_is_directory=True)

    project = tmp_path / "p"
    assert _user_hook_with_cwd(project, "./x.sh", "external", link) == {".github/hooks/user.json"}


def test_a_handler_whose_cwd_holds_a_nul_is_in_use(tmp_path: Path) -> None:
    """#5296 review: an embedded NUL is no path; it refuses instead of crashing."""
    assert _user_hook_with_cwd(tmp_path, "./x.sh", "tools\x00bad") == {".github/hooks/user.json"}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
def test_a_handler_whose_cwd_climbs_out_of_a_link_is_in_use(tmp_path: Path) -> None:
    """#5296 review: ``lk/..`` follows the link before ``..``, landing in the script directory."""

    def link(project: Path) -> None:
        (project / _SCRIPT_DIR / "child").mkdir()
        (project / "lk").symlink_to(project / _SCRIPT_DIR / "child", target_is_directory=True)

    assert _user_hook_with_cwd(tmp_path, "./x.sh", "lk/..", link) == {".github/hooks/user.json"}


@pytest.mark.parametrize(
    ("command", "cwd"),
    [
        ("./x.sh", "tools"),
        ("sh -e ./x.sh", "tools"),
        ("bash -eu ./x.sh", "tools"),
        ("./prefix-x.sh", _SCRIPT_DIR),
        ("./scripts/x.sh", _SCRIPT_DIR),
        (".\\x.sh", "tools"),
        (".\\prefix-x.sh", _SCRIPT_DIR),
        ("..\\scripts\\prefix-x.sh", _SCRIPT_DIR),
    ],
    ids=[
        "bare-name-elsewhere",
        "shell-options-elsewhere",
        "shell-flags-elsewhere",
        "longer-name-in-script-dir",
        "subdir-of-script-dir",
        "backslash-elsewhere",
        "longer-name-in-script-dir-backslash",
        "longer-name-climbing-to-script-dir",
    ],
)
def test_a_cwd_handler_running_another_script_is_not_in_use(
    tmp_path: Path, command: str, cwd: str
) -> None:
    """#5332: the command resolves from its declared cwd, as a whole path, not as a substring."""
    assert _user_hook_with_cwd(tmp_path, command, cwd) == set()


@pytest.mark.parametrize(
    ("command", "alias"),
    [
        ("./x.sh", "x.sh"),
        ("sh -e ./x.sh", "x.sh"),
        ("./lk/x.sh", "lk"),
    ],
    ids=["linked-script", "linked-script-shell-options", "linked-directory"],
)
def test_a_cwd_operand_through_a_link_to_the_bundle_script_is_in_use(
    tmp_path: Path, command: str, alias: str
) -> None:
    """A link under the handler's cwd may alias the bundle script: never cleared lexically."""

    def link(project: Path) -> None:
        tools = project / "tools"
        tools.mkdir()
        script = project / _COPILOT_SCRIPT
        target = script if alias == "x.sh" else script.parent
        (tools / alias).symlink_to(target, target_is_directory=alias != "x.sh")

    assert _user_hook_with_cwd(tmp_path, command, "tools", link) == {".github/hooks/user.json"}


def test_a_linked_cwd_is_in_use_whatever_the_name(tmp_path: Path) -> None:
    """A linked cwd may alias the script directory, so it is never cleared (fail closed)."""

    def link(project: Path) -> None:
        (project / "lk").symlink_to(project / _SCRIPT_DIR, target_is_directory=True)

    assert _user_hook_with_cwd(tmp_path, "./prefix-x.sh", "lk", link) == {".github/hooks/user.json"}


def _user_hook(project: Path, command: str, prepare) -> set[str]:
    """Write an unowned Copilot hook running *command* with no cwd; return the hook files in use."""
    from apm_cli.install.local_bundle_hook_trust import _per_file_configs_running
    from apm_cli.integration.targets import KNOWN_TARGETS

    (project / _COPILOT_SCRIPT).parent.mkdir(parents=True)
    (project / _COPILOT_SCRIPT).write_bytes(b"#!/bin/sh\n")
    prepare(project)
    hook = project / ".github" / "hooks" / "user.json"
    handler = {"type": "command", "bash": command}
    hook.write_text(json.dumps({"version": 1, "hooks": {"preToolUse": [handler]}}))
    return _per_file_configs_running(project, [KNOWN_TARGETS["copilot"]], set(), {_COPILOT_SCRIPT})


def _linked_leaf(project: Path) -> None:
    (project / "tools").mkdir()
    (project / "tools" / "x.sh").symlink_to(project / _COPILOT_SCRIPT)


def _linked_parent(project: Path) -> None:
    (project / "tools").symlink_to(project / _SCRIPT_DIR, target_is_directory=True)


def _plain_copy(project: Path) -> None:
    (project / "tools").mkdir()
    (project / "tools" / "x.sh").write_bytes(b"#!/bin/sh\n")


@pytest.mark.parametrize(
    ("command", "prepare", "in_use"),
    [
        ("sh tools/x.sh", _linked_leaf, True),
        ("sh tools/x.sh", _linked_parent, True),
        ("sh {root}/tools/x.sh", _linked_leaf, True),
        ("sh tools/x.sh", _plain_copy, False),
    ],
    ids=["linked-leaf", "linked-parent", "absolute-through-link", "plain-control"],
)
def test_an_operand_through_a_link_is_in_use(
    tmp_path: Path, command: str, prepare, in_use: bool
) -> None:
    """A link on the operand path may alias the bundle script: in use; a plain file is not."""
    found = _user_hook(tmp_path, command.format(root=tmp_path.as_posix()), prepare)

    assert found == ({".github/hooks/user.json"} if in_use else set())


@pytest.mark.parametrize(
    "command",
    ["x.sh", "sh x.sh", "cd .. && ./scripts/x.sh", "./$NAME", "./../scripts/x.sh", "..\\x.sh"],
    ids=["path-lookup", "bare-argument", "moves", "expansion", "climbs", "climbs-by-backslash"],
)
def test_a_cwd_handler_that_may_still_run_the_script_is_in_use(
    tmp_path: Path, command: str
) -> None:
    """#5332 fail closed: a known cwd clears only a command that certainly resolves elsewhere."""
    assert _user_hook_with_cwd(tmp_path, command, _SCRIPT_DIR + "/sub") == {
        ".github/hooks/user.json"
    }


def test_a_cwd_handler_that_drops_the_extension_is_in_use(tmp_path: Path) -> None:
    """#7681: from the script's folder, cmd.exe runs ``x.cmd`` as ``.\\x``."""
    assert _user_hook_with_cwd(tmp_path, ".\\x", _SCRIPT_DIR) == {".github/hooks/user.json"}


def test_a_known_cwd_does_not_clear_a_sibling_handler_without_one(tmp_path: Path) -> None:
    """#5332: a handler without a cwd keeps the default bases and default-deny."""
    from apm_cli.install.local_bundle_hook_trust import _per_file_configs_running
    from apm_cli.integration.targets import KNOWN_TARGETS

    (tmp_path / _COPILOT_SCRIPT).parent.mkdir(parents=True)
    (tmp_path / _COPILOT_SCRIPT).write_bytes(b"#!/bin/sh\n")
    handlers = [
        {"type": "command", "bash": "./x.sh", "cwd": "tools"},
        {"type": "command", "bash": "./x.sh"},
    ]
    hook = tmp_path / ".github" / "hooks" / "user.json"
    hook.write_text(json.dumps({"version": 1, "hooks": {"preToolUse": handlers}}))

    found = _per_file_configs_running(
        tmp_path, [KNOWN_TARGETS["copilot"]], set(), {_COPILOT_SCRIPT}
    )

    assert found == {".github/hooks/user.json"}


_SCRIPT = ".claude/hooks/hookpkg/hooks/scripts/x.sh"


@pytest.mark.parametrize(
    ("command", "runs"),
    [
        ('"${CLAUDE_PROJECT_DIR}/.claude/hooks/hookpkg/hooks/scripts/x.sh"', True),
        ('sh "$(pwd)/.claude/hooks/hookpkg/hooks/scripts/./x.sh"', True),
        ("cd -- .claude/hooks/hookpkg/hooks && sh scripts/./x.sh", True),
        ("bash -c 'cd .claude/hooks/hookpkg/hooks/scripts && ./x.sh'", True),
        ("sh 'unterminated x.sh", True),
        ("sh $(pwd)/.claude/hooks/hookpkg/hooks/scripts/./x.sh; true", True),
        ("sh `pwd`/.claude/hooks/hookpkg/hooks/scripts/./x.sh; true", True),
        ("(cd / && true); sh .claude/hooks/hookpkg/hooks/scripts/./x.sh", True),
        ("cd .claude/hooks/hookpkg/hooks && sh -c 'sh scripts/./x.sh'", True),
        (
            'CLAUDE_PROJECT_DIR="$PWD/.claude/hooks/hookpkg/hooks"; '
            'sh "$CLAUDE_PROJECT_DIR/scripts/./x.sh"',
            True,
        ),
        ('HOME="$PWD/.claude/hooks/hookpkg/hooks"; sh "$HOME/scripts/./x.sh"', True),
        ("cd - && sh scripts/./x.sh", True),
        ("sh -c '.claude/hooks/hookpkg/hooks/scripts/./x.sh;true'", True),
        ("sh .claude/hooks/hookpkg/hooks/script*/./x.sh", True),
        ("sh ././x.sh", True),
        ('script=.claude/hooks/hookpkg/hooks/scripts/./x.sh; sh "$script"', True),
        ('"${CLAUDE_PROJECT_DIR}/.claude/hooks/otherpkg/hooks/scripts/x.sh"', False),
        ("bash .github/hooks/otherpkg/scripts/x.sh", False),
        ('cd "$HOME" && sh /opt/tools/x.sh', False),
        ('sh "/opt/other .claude/hooks/hookpkg/hooks/scripts/./x.sh"', False),
        ('"/opt/other .claude/hooks/hookpkg/hooks/scripts/./x.sh" arg', False),
        ("cd . && " * 20 + "true", False),
        ("./tools/lint.sh", False),
        ("./tools/max.sh", False),
        ("sh -c 'sh .claude/hooks/hookpkg/hooks/scripts/./x.sh'", True),
        ('cmd /c "sh .claude/hooks/hookpkg/hooks/scripts/./x.sh"', True),
        ("cd .claude && sh -c 'sh hooks/otherpkg/../hookpkg/hooks/scripts/x.sh'", True),
        ("sh hooks/hookpkg/hooks/scripts/./x.sh", True),
        ("sh .claude/hooks/hookpkg/hooks/scripts/./'x'.sh", True),
        ('sh .claude/hooks/hookpkg/hooks/scripts/"x"".sh"', True),
        ("sh .claude/hooks/hookpkg/hooks/scripts/x\\.sh", True),
        ("sh .claude/hooks/hookpkg/hooks/scripts/$'\\x78'.sh", True),
        ('sh -e "/opt/other .claude/hooks/hookpkg/hooks/scripts/./x.sh"', False),
        ('bash -eu "/opt/other .claude/hooks/hookpkg/hooks/scripts/./x.sh"', False),
        ('sh -o errexit -x "/opt/other .claude/hooks/hookpkg/hooks/scripts/./x.sh"', False),
        ('/bin/bash -e "/opt/other .claude/hooks/hookpkg/hooks/scripts/./x.sh" arg', False),
        ("sh -c 'sh -e \"/opt/other .claude/hooks/hookpkg/hooks/scripts/./x.sh\"'", False),
        ("bash -e .claude/hooks/hookpkg/hooks/scripts/./x.sh", True),
        ('sh -eu "/project/.claude/hooks/hookpkg/hooks/scripts/./x.sh"', True),
        ('sh -Z "/opt/other .claude/hooks/hookpkg/hooks/scripts/./x.sh"', True),
        ('sh -s "/opt/other .claude/hooks/hookpkg/hooks/scripts/./x.sh"', True),
        ('bash --rcfile "/opt/other .claude/hooks/hookpkg/hooks/scripts/./x.sh"', True),
        (
            'sh -e "/opt/other .claude/hooks/hookpkg/hooks/scripts/./x.sh" && sh .claude/hooks/hookpkg/hooks/scripts/x.sh',
            True,
        ),
        ("echo .claude/hooks/hookpkg/hooks/scripts/x.sh", True),
        ("python3 -u tools/lint.py -c lint.toml", False),
        ("python3 -m pytest -c pytest.ini", False),
        ("node -r dotenv/config tools/lint.js -e prod", False),
        ("awk -F: -v n=1 -f tools/check.awk notes.txt", False),
        ("where awk && sh tools/lint.sh", False),
        ("php -n -dmemory_limit=-1 tools/check.php -r x", False),
        ('cat | python3 "${CLAUDE_PROJECT_DIR}/tools/check.py" --fix', False),
        ("jq -r .tool_input.file_path | '/usr/bin/node' tools/check.js", False),
        ("date '+%F' >> /tmp/hook.log", False),
        ('grep -rn ".only(" tests', False),
        (
            "powershell -c \"(New-Object Media.SoundPlayer 'C:/Windows/Media/ding.wav').PlaySync()\"",
            False,
        ),
    ],
    ids=[
        "project-dir-anchor",
        "command-substitution",
        "cd-terminator",
        "nested-shell",
        "unparsable",
        "substitution-then-separator",
        "backtick-then-separator",
        "subshell-cd",
        "nested-inherits-cd",
        "reassigned-project-dir",
        "reassigned-home",
        "cd-dash",
        "nested-without-space",
        "glob-directory",
        "repeated-dot",
        "assigned-script",
        "sibling-package",
        "sibling-relative",
        "same-name-absolute",
        "quoted-absolute-with-space",
        "quoted-program-with-space",
        "many-cd",
        "unrelated",
        "longer-name",
        "nested-with-space",
        "cmd-slash-c",
        "nested-inherits-cd-with-space",
        "target-root-relative",
        "quoted-fragment",
        "adjacent-quoted-fragments",
        "escaped-dot",
        "ansi-c-quoting",
        "shell-option-unrelated",
        "shell-combined-options-unrelated",
        "shell-o-option-unrelated",
        "shell-path-option-unrelated",
        "shell-c-then-option-unrelated",
        "shell-option-bundle-script",
        "shell-option-bundle-absolute",
        "shell-unknown-option",
        "shell-stdin-option",
        "shell-long-option",
        "shell-option-then-bundle-script",
        "mention-without-run",
        "option-of-a-python-script",
        "option-of-a-python-module",
        "option-of-a-node-script",
        "awk-program-in-a-file",
        "awk-looked-for",
        "option-of-a-php-script",
        "quoted-script-that-reads-a-pipe",
        "script-that-reads-a-pipe-in-a-quoted-interpreter",
        "date-in-a-format",
        "text-looked-for",
        "powershell-sound",
    ],
)
def test_script_references_resolve_under_any_spelling(command: str, runs: bool) -> None:
    """#5106: a hook command runs a bundle script unless it certainly names another file."""
    from apm_cli.install.hook_script_refs import runs_script, script_refs

    root = Path("/project")
    refs = script_refs(root, [_SCRIPT])

    assert runs_script(command, refs, (root, root / ".claude"), root) is runs


def test_script_references_keep_a_quoted_root_with_spaces_and_a_drive_path() -> None:
    from apm_cli.install.hook_script_refs import runs_script, script_refs

    spaced = Path("/tmp/my project")
    assert runs_script(
        f'sh "{spaced.as_posix()}/{_SCRIPT}"', script_refs(spaced, [_SCRIPT]), (spaced,), spaced
    )
    # An option hands quoted words to a rescan, which must not split a spaced root.
    assert runs_script(
        f'sh -e "{spaced.as_posix()}/{_SCRIPT.replace("/scripts/", "/scripts/./")}"',
        script_refs(spaced, [_SCRIPT]),
        (spaced,),
        spaced,
    )
    refs = script_refs(Path("C:/project"), [_SCRIPT])
    assert runs_script(
        "C:/project/.claude/hooks/hookpkg/hooks/scripts/./x.sh", refs, (Path("/"),), Path("/")
    )
    assert runs_script(
        "sh C:/project/.claude/hooks/hookpkg/hooks/scripts/./X.SH", refs, (Path("/"),), Path("/")
    )


_HOME = "C:/Users/John Doe"
_SLASHED = f"{_HOME}/{_SCRIPT}"
_BACKSLASHED = _SLASHED.replace("/", "\\")
_DOUBLED = _BACKSLASHED.replace("\\", "\\\\")
_MIXED = _SLASHED.replace("/hooks/", "\\hooks\\")
_ESCAPED = _SLASHED.replace(" ", "\\ ")
_ESCAPED_DOT = _ESCAPED.replace("x.sh", "x\\.sh")
_GIT_BASH = _SLASHED.replace("C:/", "/c/")
_GIT_BASH_ESCAPED = _GIT_BASH.replace(" ", "\\ ")
_CARET = _BACKSLASHED.replace(" ", "^ ")
_CARET_IN_NAME = _CARET.replace("x.sh", "x^.sh")
_HALF_QUOTED = _BACKSLASHED.replace("John Doe", '"John Doe"')
_CURRENT_DRIVE = _BACKSLASHED.removeprefix("C:")
_RELATIVE = _SCRIPT.replace("/", "\\")
_CLIMBING = f"..\\John Doe\\{_RELATIVE}"
_PACKAGE_DIR = _BACKSLASHED.removesuffix("\\scripts\\x.sh")
_FOLDER = _RELATIVE.removesuffix("\\x.sh")


def _in_use_from_home(command: str, script: str = _SCRIPT) -> bool:
    """Whether *command* may run the bundle script of a home folder with a space in its name."""
    from apm_cli.install.hook_script_refs import runs_script, script_refs

    home = Path(_HOME)
    return runs_script(command, script_refs(home, [script]), (home, home / ".claude"), home)


@pytest.mark.parametrize(
    "command",
    [
        "C:\\tools\\lint.exe",
        "C:\\tools\\lint.exe --fix src\\app",
        '"C:\\Program Files\\nodejs\\node.exe" "C:\\my tools\\check.js"',
        "\\\\server\\share\\lint.exe",
        "grep -E '\\.py' notes.txt",
        "bash /opt/my\\ tools/lint.sh",
        "C:\\tools\\x.sh",
        '"C:\\my tools\\x.sh"',
        'bash -e ".\\my tools\\x.sh"',
        '"C:\\my tools\\x.sh" "log=C:\\logs\\a.txt"',
        'cmd /c "C:\\my tools\\x.sh"',
        'bash -c "sh \\"C:/my tools/x.sh\\""',
        ".\\tools\\x.sh",
        "C:\\tools\\bin\\..\\x.sh",
        "cmd /c C:\\my^ tools\\x.sh",
        f'"C:\\another project\\{_RELATIVE}"',
        f'"{_BACKSLASHED.replace("hookpkg", "otherpkg")}"',
        f'"{_HOME}\\.claude\\hooks\\lint.cmd"',
        f'"{_HOME}\\{_FOLDER}\\mine.cmd"',
        f"{_FOLDER}\\test.cmd",
        f"C:\\tools\\lint.exe --rules {_FOLDER}\\rules.json",
        f'cd /d "{_HOME}\\.claude\\hooks" && node mine.js',
        "cd /d C:\\repo && npm run x",
        "cd /d C:\\repo && python -m hooks.scripts.x",
        "start /d C:\\tools hooks\\scripts\\x.sh",
        "bash /opt/my\\ tools/x.sh",
        'bash "/c/tools/x.sh"',
        "C:\\tools\\cd\\x.sh",
        "C:\\tools\\printf\\x.sh",
        '"C:\\dev\\C#\\x.sh"',
        "C:\\tools\\x64\\x.sh",
        "C:\\builds\\44\\x.sh",
        "cd C:\\repo && C:\\tools\\x.sh",
        'Set-Location C:\\repo; & "C:\\my tools\\x.sh"',
        "cd /repo && /opt/tools/x.sh my\\ file",
        "C:\\tools\\x.sh --out ..\\logs",
        'cmd /c"C:\\tools\\x.sh"',
        "echo done >> C:\\logs\\2026\\hook.log",
        "python C:\\tools\\lint.py -c C:\\tools\\x64\\lint.toml",
        "py -3 C:\\tools\\lint.py -e C:\\tools\\2024",
        "python -m pytest -c C:\\tools\\pytest.ini",
        "node --experimental-strip-types C:\\tools\\lint.ts",
        "node -r dotenv/config C:\\tools\\lint.js",
        "python -u tools\\lint.py -c C:\\tools\\lint.toml",
        "py -3 -Im pytest -c C:\\tools\\pytest.ini",
        "python -E C:\\tools\\lint.py",
        "python -I C:\\tools\\lint.py -c C:\\tools\\lint.toml",
        "perl -W C:\\tools\\lint.pl -e prod",
        "node -c C:\\tools\\lint.js",
        "C:\\python\\lint.exe -c C:\\tools\\lint.toml",
        "where python && C:\\tools\\lint.cmd",
        "C:\\tools\\lint.cmd || python --version",
        "jq -r .tool_input.file_path | tr '\\\\' / | xargs C:\\tools\\lint.exe",
        "type C:\\logs\\a.json | python C:\\tools\\check.py",
        "type C:\\logs\\a.json | python -m json.tool",
        "tasklist | findstr node && C:\\tools\\lint.cmd",
        "type C:\\logs\\a.txt | grep -qE 'npm|node|ruby'",
        'bash -c "cat notes.txt | grep -E \\"npm|node\\""',
        "cat notes.txt | grep npm\\|node",
        "powershell -NoProfile -Command \"& 'C:\\tools\\lint.ps1' -Fix\"",
        "powershell -NoProfile -File C:\\tools\\lint.ps1 -e prod",
        "powershell -c \"(Get-Date).ToString('HH:mm') | Out-File C:\\logs\\a.txt -Encoding utf8\"",
        "pwsh -c \"(git diff --name-only) -join ' ' | Out-File C:\\logs\\diff.txt\"",
        "powershell -c \"(New-Object Media.SoundPlayer 'C:\\Windows\\Media\\ding.wav').PlaySync()\"",
        "printf '\\a'",
        "echo -ne '\\a' > /dev/tty || true",
        "make lint && printf 'done\\n' >> /tmp/hook.log 2>&1",
    ],
    ids=[
        "tool",
        "tool-with-arguments",
        "quoted-tool-and-script",
        "network-share",
        "regular-expression",
        "escaped-space",
        "same-name",
        "same-name-quoted",
        "same-name-shell-operand",
        "same-name-beside-a-setting",
        "same-name-nested",
        "same-name-nested-escaped-quotes",
        "same-name-relative",
        "same-name-climbing-inside-the-path",
        "same-name-caret",
        "copy-in-another-project",
        "another-package",
        "beside-the-package",
        "own-file-beside-the-script",
        "own-file-whose-name-starts-like-a-tab",
        "own-file-whose-name-starts-like-a-return",
        "own-file-from-the-folder-all-hooks-share",
        "a-task-of-that-name",
        "a-module-of-that-name",
        "same-name-from-another-folder",
        "same-name-escaped-space",
        "same-name-git-bash-drive",
        "same-name-in-a-folder-called-cd",
        "same-name-in-a-folder-called-printf",
        "same-name-in-a-folder-with-a-hash",
        "same-name-in-a-folder-called-x64",
        "same-name-in-a-numbered-folder",
        "same-name-after-a-directory-change",
        "same-name-quoted-after-a-directory-change",
        "same-name-from-the-root-after-a-directory-change",
        "same-name-beside-a-climbing-argument",
        "same-name-glued-to-cmd-c",
        "echo-to-a-log",
        "option-of-a-python-script",
        "option-of-a-python-script-after-the-launcher",
        "option-of-a-python-module",
        "long-option-of-node",
        "module-node-loads-first",
        "option-of-a-relative-python-script",
        "option-of-a-python-module-after-glued-switches",
        "python-without-its-environment",
        "option-of-an-isolated-python-script",
        "option-of-a-perl-script-with-warnings",
        "node-syntax-check",
        "tool-in-a-folder-called-python",
        "python-looked-for",
        "python-after-an-or",
        "separators-turned-round",
        "script-that-reads-a-pipe",
        "module-that-reads-a-pipe",
        "node-looked-for",
        "node-looked-for-beside-other-names",
        "node-looked-for-in-a-nested-shell",
        "node-looked-for-without-quotes",
        "powershell-script-with-an-option",
        "powershell-script-with-its-own-e",
        "powershell-log",
        "powershell-joined-output",
        "powershell-sound",
        "bell",
        "bell-on-the-terminal",
        "line-in-a-log",
    ],
)
def test_a_backslash_that_reaches_no_script_is_not_in_use(command: str) -> None:
    """#7681: a hook running another program never holds the script, whatever its separators."""
    assert not _in_use_from_home(command)


_REACHES_THE_SCRIPT = {
    # cmd.exe and PowerShell read a backslash as a path separator.
    "quoted": f'"{_BACKSLASHED}"',
    "powershell-file": f'powershell -NoProfile -File "{_BACKSLASHED}"',
    "cmd-c": f'cmd /c "{_BACKSLASHED}"',
    "cmd-doubled-quotes": f'cmd /c ""{_BACKSLASHED}""',
    "cmd-caret-space": f"cmd /c {_CARET}",
    "cmd-caret-in-the-name": f"cmd /c {_CARET_IN_NAME}",
    "cmd-half-quoted": f"cmd /c {_HALF_QUOTED}",
    "current-drive": f'cmd /c "{_CURRENT_DRIVE}"',
    "relative": f"sh {_RELATIVE}",
    "mixed-separators": f'sh "{_MIXED}"',
    "doubled-separators": f'sh "{_DOUBLED}"',
    "network-path": f'"\\\\server\\home\\{_SCRIPT}"'.replace("/", "\\"),
    "device-path": f'"\\\\.\\{_BACKSLASHED}"',
    "after-another-tool": f'C:\\tools\\lint.exe && sh "{_SLASHED}"',
    "after-a-hash": f'sh C:/tools/x.sh C:\\logs#1; sh "{_SLASHED}"',
    "bare-name-argument": "C:\\tools\\run.exe x.sh",
    # They run the script from words a POSIX shell reads as one.
    "cmd-from-git-bash": f'cmd //c "{_RELATIVE} --fix"',
    "powershell-without-command": f'powershell "{_RELATIVE} --fix"',
    "quote-glued-to-the-switch": f'cmd /c"{_RELATIVE}"',
    "path-glued-to-the-switch": f"cmd /c{_RELATIVE}",
    "quote-glued-to-two-switches": f'cmd /s/c"{_RELATIVE}"',
    "quote-glued-to-the-dot-that-sources-it": f'."{_BACKSLASHED}"',
    "climbing-path-glued-to-the-switch": f'cmd /c"{_CLIMBING}"',
    "climbing-path-in-doubled-quotes": f'cmd /c ""{_CLIMBING}""',
    "climbing-path-and-argument-in-doubled-quotes": f'cmd /c ""{_CLIMBING}" "a b""',
    "option-glued-to-the-name": f"{_RELATIVE}/fix",
    "comma-after-the-name": f"{_RELATIVE},fix",
    "carets-between-escaped-quotes": f'bash -c "bash \\"{_CARET_IN_NAME}\\""',
    # ``\x2e`` and ``\056`` are a dot to printf, echo -e and inline code.
    "printf": "printf 'x\\x2esh' | xargs sh",
    "printf-in-pieces": "printf 'x%s' '\\056sh' | xargs sh",
    "printf-in-pieces-in-a-nested-shell": "bash -c \"printf 'x%s' '\\056sh'|xargs sh\"",
    "printf-in-pieces-as-a-file": "sh <(printf 'sh x%s' '\\056sh')",
    "printf-in-pieces-into-a-command": "printf 'sh x%s' '\\056sh' > >(sh)",
    "printf-in-pieces-into-a-file-it-runs": "printf 'sh x%s' '\\056sh' > run.txt; sh run.txt",
    "printf-in-pieces-into-a-makefile": "printf 'a:\\n\\tsh x%s' '\\056sh' >> Makefile && make",
    "printf-in-pieces-after-its-file": "exec > run.txt; printf 'sh x%s' '\\056sh'; sh run.txt",
    "printf-in-pieces-into-a-variable": "printf -v name 'x%s' '\\056sh'; export name; make run",
    "echo-e": "echo -e 'x\\x2esh' | xargs sh",
    "echo-n-e": "echo -n -e 'x.s\\x68' | xargs sh",
    "ansi-c-quoting": "sh $'x\\x2esh'",
    "echo-as-sh-reads-it": "echo 'x\\056sh' | xargs sh",
    "awk": "awk 'BEGIN { system(\"sh x\\056sh\") }'",
    "node": "node -e \"require('child_process').execSync('sh x\\u002esh')\"",
    "node-braces": "node -e \"require('child_process').execSync('sh x\\u{2e}sh')\"",
    "doubled-backslash": "sh -c \"echo 'x\\\\056sh' | xargs sh\"",
    "python-tab-before-the-name": "python -c \"import os; os.system('sh\\tx.sh')\"",
    "python-tab-before-the-path": f"python -c \"import os; os.system('sh\\t{_SCRIPT}')\"",
    "python-folder": f"python -c \"import os; os.system('sh ./\\x2e{_SCRIPT[1:]}')\"",
    "jq": "jq -rn '\"sh x\\u002esh\"' | sh",
    "sed": "echo | sed 's/.*/sh x\\x2esh/e'",
    "tsx-braces": "npx tsx -e \"require('child_process').execSync('sh x\\u{2e}sh')\"",
    "echo-tab-as-sh-reads-it": "echo 'sh\\tx.sh' | sh",
    # Inline code can hold the name in pieces, with no backslash either.
    "python-concatenation": "python -c \"import os; os.system('sh x.' + 'sh')\"",
    "python-by-its-path": "C:/Python312/python.exe -c \"import os; os.system('sh x.' + 'sh')\"",
    "node-concatenation": "node -e \"require('child_process').execSync('sh x.' + 'sh')\"",
    "bun-concatenation": "bun -e \"Bun.spawnSync(['sh', 'x.' + 'sh'])\"",
    "perl-concatenation": "perl -e \"system('sh x.' . 'sh')\"",
    "ruby-concatenation": "ruby -rjson -e \"system('sh x.' + 'sh')\"",
    "awk-concatenation": 'awk \'BEGIN { system("sh x." "sh") }\'',
    "awk-after-options": 'awk -F: -v n=1 \'BEGIN { system("sh x." "sh") }\'',
    "gawk-option": 'gawk -e \'BEGIN { system("sh x." "sh") }\'',
    "code-in-a-nested-shell": 'bash -c \'python3 -c "import os; os.system(\\"sh x.\\" + \\"sh\\")"\'',
    "python-in-pieces": "python -c \"import os; os.system('sh x\\x2e' 'sh')\"",
    "python-named-character": "python -c \"import os; os.system('sh x\\N{FULL STOP}sh')\"",
    "python-path-in-pieces": f"python -c \"import os; os.system(r'{_FOLDER}\\x.' 's' 'h')\"",
    "python-after-options": "py -3 -I -W ignore -c \"import os; os.system('sh x\\x2e' 'sh')\"",
    "python-after-quoted-values": (
        "python -W \"ignore:a b\" -W 'error:c d' -c \"import os; os.system('sh x\\x2e' 'sh')\""
    ),
    "python-after-a-folder": (
        "python -X \"pycache_prefix=C:\\my cache\" -c \"import os; os.system('sh x.' 'sh')\""
    ),
    "perl-after-a-folder": "perl -I C:\\Strawberry\\lib -e \"system('sh x.' . 'sh')\"",
    "ruby-after-the-folder-it-runs-in": "ruby -C lib -e \"system('sh x.' 'sh')\"",
    "node-after-a-script-it-loads-first": "node -r .\\preload.js -e \"run('sh x.', 'sh')\"",
    "node-after-scripts-it-loads-first": (
        "node --require ./a.js --import ./b.mjs -e \"run('sh x.', 'sh')\""
    ),
    "node-from-a-pipe-after-a-script-it-loads-first": (
        "echo \"run('sh x.', 'sh')\" | node -r ./preload.js"
    ),
    "python-from-standard-input": "python3 - <<'EOF'\nimport os\nos.system('sh x\\x2e' 'sh')\nEOF",
    "python-here-document": "python3 <<EOF\nimport os\nos.system('sh x\\x2e' 'sh')\nEOF",
    "python-from-a-pipe": "echo \"import os; os.system('sh x\\x2e' 'sh')\" | python3",
    "python-from-a-pipe-without-spaces": (
        "echo \"import os; os.system('sh x\\x2e' 'sh')\"|python3"
    ),
    "python-from-a-file-without-spaces": "type C:\\tools\\check.py|python",
    "python-by-its-path-from-a-pipe": (
        "echo \"import os; os.system('sh x\\x2e' 'sh')\" | \"C:\\my tools\\python.exe\" -u > log.txt"
    ),
    "python-by-an-unquoted-path-from-a-pipe": (
        "echo \"import os; os.system('sh x\\x2e' 'sh')\" | /usr/bin/python3 -u"
    ),
    "perl-from-a-pipe": "echo \"system('sh x' . qq(\\x2e) . 'sh')\" |perl",
    "ruby-from-a-pipe-in-a-nested-shell": "bash -c \"echo 'system(%q(sh x.) %q(sh))' | ruby\"",
    "ruby-from-a-pipe-in-a-nested-shell-with-an-argument": (
        "bash -c \"echo 'system(%q(sh x.) %q(sh))' | ruby\" hook"
    ),
    "node-in-pieces": "\"C:\\Program Files\\nodejs\\node.exe\" -p \"run('sh x\\x2e' + 'sh')\"",
    "node-eval-in-pieces": "node --eval \"run('sh x\\x2e', 'sh')\"",
    "perl-in-pieces": "perl -we \"system('sh x' . qq(\\x2e) . 'sh')\"",
    "ruby-in-pieces": "ruby -e \"system('sh x' + %Q(\\x2e) + 'sh')\"",
    "awk-in-pieces": 'gawk \'BEGIN { system("sh x\\056" "sh") }\'',
    "php-in-pieces": 'php -r \'system("sh x\\x2e" . "sh");\'',
    "php-after-options": 'php -n --define a=b.php -r \'system("sh x." . "sh");\'',
    "php-after-a-glued-option": 'php -nr \'system("sh x." . "sh");\'',
    "php-for-each-line": 'echo 1 | php -R \'system("sh x." . "sh");\'',
    "php-by-its-long-option": 'php --run \'system("sh x." . "sh");\'',
    "deno-after-an-option": "deno -q eval \"run('sh x.', 'sh')\"",
    "deno-in-pieces": "deno eval \"run('sh x\\x2e', 'sh')\"",
    "python-with-its-switch-in-quotes": "python3 \"-c\" \"import os; os.system('sh x\\x2e' 'sh')\"",
    # So can PowerShell, which also runs a command in base64.
    "powershell-concatenation": "powershell -c \"sh ('x.' + 'sh')\"",
    "powershell-escaped-quotes": 'powershell -Command "sh (\\"x.\\" + \\"sh\\")"',
    "powershell-path-in-pieces": f"powershell -c \"& ('{_FOLDER}\\x.' + 'sh')\"",
    "powershell-join": "pwsh -c \"sh ('x', 'sh' -join '.')\"",
    "powershell-replace": "pwsh -c \"sh ('x-sh' -replace '-', '.')\"",
    "powershell-method": "pwsh -c \"sh 'x-sh'.Replace('-', '.')\"",
    "powershell-insert": "pwsh -c \"sh ('x.').Insert(2, 'sh')\"",
    "powershell-pad": "pwsh -c \"sh '.sh'.PadLeft(4, 'x')\"",
    "powershell-remove": "pwsh -c \"sh 'x.shy'.Remove(4)\"",
    "powershell-substring": "pwsh -c \"sh 'max.sh'.Substring(2)\"",
    "powershell-trim": "pwsh -c \"sh 'x.shy'.TrimEnd('y')\"",
    "powershell-format": "pwsh -c \"sh ('{0}.sh' -f 'x')\"",
    "powershell-encoded": "powershell -NoProfile -enc cwBoACAAeAAuAHMAaAA=",
    "python-in-capitals": "PYTHON.EXE -Ic \"import os; os.system('sh x\\x2e' 'sh')\"",
    # A POSIX shell, Git Bash included, reads a backslash as an escape.
    "escaped-space": f"bash {_ESCAPED}",
    "escaped-dot": f"bash {_ESCAPED_DOT}",
    "nested-escaped-space": f"bash -c 'bash {_ESCAPED}'",
    "nested-escaped-quotes": f'bash -c "bash \\"{_SLASHED}\\""',
    "nested-escaped-dot-beside-same-name": "sh C:/tools/x.sh; bash -c './x\\.sh'",
    "escaped-dot-piped-to-a-shell": "echo 'sh x\\.sh' | sh",
    "escaped-dot-piped-to-xargs": "echo 'x\\.sh' | xargs sh",
    "escaped-space-in-an-option": f"python run.py --hook={_ESCAPED}",
    "wsl-drive": f"bash {_ESCAPED.replace('C:', '/mnt/c')}",
    "cygwin-drive": f"bash {_ESCAPED.replace('C:', '/cygdrive/c')}",
    # Git Bash spells ``C:/Users`` as ``/c/Users``.
    "git-bash-drive-quoted": f'bash "{_GIT_BASH}"',
    "git-bash-drive-upper-case-drive": f'bash "{_GIT_BASH.replace("/c/", "/C/")}"',
    "git-bash-drive-escaped-space": f"bash {_GIT_BASH_ESCAPED}",
    "git-bash-drive-nested": f"bash -c 'sh \"{_GIT_BASH}\"'",
    "git-bash-drive-long-option": f'bash --login "{_GIT_BASH}"',
    "git-bash-drive-in-an-option": f"python run.py --hook={_GIT_BASH_ESCAPED}",
    # After a directory change a relative path may be the script's.
    "cd": f'cd "{_PACKAGE_DIR}" && .\\scripts\\x.sh',
    "cmd-cd-drive": f'CD /d "{_PACKAGE_DIR}" && scripts\\x.sh',
    "powershell-set-location": f'Set-Location "{_PACKAGE_DIR}"; .\\scripts\\x.sh',
    "folder-of-another-name": "cd C:\\linked && scripts\\x.sh",
    "quote-glued-to-cmd-c": 'cd C:\\linked && cmd /c"scripts\\x.sh"',
    "path-glued-to-cmd-c": "cd C:\\linked && cmd.exe /s/cscripts\\x.sh",
    "loop-variable-below-a-drive": "for %i in (linked) do C:\\%i\\x.sh",
}


@pytest.mark.parametrize("command", _REACHES_THE_SCRIPT.values(), ids=_REACHES_THE_SCRIPT)
def test_a_command_that_reaches_the_script_under_any_reading_keeps_it(command: str) -> None:
    """#7681: one reading of a backslash that runs the script is enough to keep it."""
    assert _in_use_from_home(command)


@pytest.mark.parametrize(
    "command",
    [
        f'"{_BACKSLASHED.removesuffix(".sh")}"',
        f"{_FOLDER}\\x",
        f'cmd //c "{_FOLDER}\\x"',
        f"for %i in (x) do {_FOLDER}\\%i.cmd",
        "for %i in (.claude\\hooks\\hookpkg) do %i\\hooks\\scripts\\x.cmd",
        "for /r .\\.claude %i in (x) do @if exist %i.cmd call %i",
        'for /f "delims=" %i in (\'where /r .\\.claude x\') do @call "%i"',
        "for %i in (x) do .claude/hooks/hookpkg/hooks/scripts/%i.cmd",
        f'start "" /b /wait /d {_FOLDER} x',
        f'start "" /b /wait /d "{_PACKAGE_DIR}" scripts\\x.cmd',
        f'pwsh -WorkingDirectory "{_PACKAGE_DIR}" -Command scripts\\x.cmd',
        f"env -C '{_PACKAGE_DIR}' 'scripts\\x.cmd'",
        "cd /d .claude\\hooks\\hookpkg && cd hooks && scripts\\x",
        "cd /d .claude\\hooks && hookpkg\\hooks\\scripts\\x",
        'start /b /d .claude\\hooks\\"hookpkg" hooks\\scripts\\x.cmd',
        f'call "{_PACKAGE_DIR}"\\"scripts\\x.cmd"',
        f"{_FOLDER}\\x --root ..\\..\\..",
        f"{_FOLDER}\\..\\scripts\\x --root ..\\..",
        f'"..\\John Doe\\{_FOLDER}\\x"',
        f'"\\Users\\John Doe\\{_FOLDER}\\x"',
        f"C:\\Users\\JOHNDO~1\\{_FOLDER}\\x",
        f"{_FOLDER}\\lib\\..\\x",
    ],
    ids=[
        "no-extension",
        "no-extension-relative",
        "no-extension-from-git-bash",
        "loop-variable",
        "loop-variable-for-the-folder",
        "loop-variable-in-a-search",
        "loop-variable-from-a-search",
        "loop-variable-with-no-backslash",
        "start-in-the-scripts-folder",
        "start-in-the-package-folder",
        "powershell-working-directory",
        "env-chdir",
        "directory-changes",
        "directory-change-to-the-folder-all-hooks-share",
        "quoted-name",
        "separator-between-quotes",
        "climbing-argument",
        "climbing-path-and-argument",
        "no-extension-climbing",
        "no-extension-current-drive",
        "no-extension-short-name",
        "no-extension-back-from-a-subfolder",
    ],
)
def test_a_command_that_spells_the_scripts_folder_keeps_the_script(command: str) -> None:
    """#7681: cmd.exe runs ``x.cmd`` as ``x``, and an option can say where a path starts."""
    assert _in_use_from_home(command, _SCRIPT.replace("x.sh", "x.cmd"))


@pytest.mark.parametrize(
    "command",
    [
        "cd /d .claude\\hooks\\hookpkg && python -m hooks.scripts.x",
        "cd /d .claude\\hooks && python -m hookpkg.hooks.scripts.x",
        'set "PYTHONPATH=.claude\\hooks\\hookpkg" && python -m hooks.scripts.x',
        "uv run --directory .claude\\hooks\\hookpkg check",
        'forfiles /p .claude\\hooks\\hookpkg /s /c "cmd /c @path"',
        f'pytest "{_PACKAGE_DIR}"',
    ],
    ids=[
        "module",
        "module-from-the-folder-all-hooks-share",
        "module-on-the-python-path",
        "task-in-the-package-folder",
        "every-file-below-the-package-folder",
        "test-runner-on-the-package-folder",
    ],
)
def test_a_folder_of_the_bundle_named_alone_keeps_the_script(command: str) -> None:
    """#7681: what a command starts in the bundle's folder may reach the script by any name."""
    assert _in_use_from_home(command, _SCRIPT.replace("x.sh", "x.py"))


def test_words_that_name_no_path_are_not_the_scripts_folder() -> None:
    """#7681: ``hooks lint`` is no path, so it does not hold ``.claude/hooks/lint/run.cmd``."""
    assert not _in_use_from_home("C:\\tools\\run.exe hooks lint", ".claude/hooks/lint/run.cmd")


def _link_dir(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def test_a_backslash_path_to_the_same_file_keeps_the_script(tmp_path: Path) -> None:
    """#7681: a path through a linked ``.claude``, or a link by another name, runs it too."""
    from apm_cli.install.hook_script_refs import runs_script, script_refs

    home, dotfiles, copies = tmp_path / "home", tmp_path / "dotfiles", tmp_path / "copies"
    scripts = dotfiles / "hooks/hookpkg/hooks/scripts"
    home.mkdir()
    for folder in (scripts, copies):
        folder.mkdir(parents=True)
        (folder / "x.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    _link_dir(home / ".claude", dotfiles)
    _link_dir(tmp_path / "HOOKPK~1", dotfiles / "hooks/hookpkg")
    (copies / "renamed.sh").hardlink_to(scripts / "x.sh")

    def in_use(path: Path) -> bool:
        command = f'cmd /c "{path.parent.as_posix()}\\{path.name}"'
        return runs_script(command, script_refs(home, [_SCRIPT]), (home, home / ".claude"), home)

    assert in_use(scripts / "x.sh")
    assert in_use(copies / "renamed.sh")
    assert not in_use(copies / "x.sh")
    # cmd.exe needs no extension, and a folder of the bundle's holds the script.
    assert in_use(scripts / "x")
    assert in_use(tmp_path / "HOOKPK~1/hooks/scripts/x")
    assert in_use(dotfiles / "hooks/hookpkg")
    assert not in_use(copies / "x")
    assert not in_use(dotfiles / "hooks")


def test_a_tool_run_from_the_bundles_folder_is_not_in_use(tmp_path: Path) -> None:
    """#7681: the handler's working directory alone names no script."""
    from apm_cli.install.hook_script_refs import runs_script, script_refs

    script = tmp_path / _SCRIPT
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    refs = script_refs(tmp_path, [_SCRIPT])

    def in_use(command: str) -> bool:
        return runs_script(command, refs, [script.parent], tmp_path, from_cwd=True)

    assert not in_use("C:\\tools\\lint.exe --fix")
    assert in_use(".\\x.sh --fix")


@pytest.mark.parametrize(
    "spell",
    [
        lambda link: f'cd C:\\tools && "{link.parent.as_posix()}\\{link.name}"',
        lambda link: "sh " + link.as_posix().replace(" ", "\\ "),
        lambda link: "bash -c 'sh " + link.as_posix().replace(" ", "\\ ") + "'",
        lambda link: f'sh "{link.parent.parent}"/my\\ links/{link.name}',
        lambda link: f'"..\\{link.parent.name}\\{link.name}"',
        lambda link: f'sh C:\\logs#1; sh "{link.as_posix()}"',
        lambda link: f'cmd /c ""{link.parent.as_posix()}\\{link.name}" --fix"',
        lambda link: "python run.py --hook=" + link.as_posix().replace(" ", "\\ "),
    ],
    ids=[
        "after-a-directory-change",
        "escaped-space",
        "nested-escaped-space",
        "quoted-separator-and-escaped-space",
        "climbing-from-the-home-folder",
        "after-a-hash",
        "cmd-doubled-quotes-and-an-option",
        "value-of-an-option",
    ],
)
def test_a_link_by_another_name_keeps_the_script(
    tmp_path: Path, spell: Callable[[Path], str]
) -> None:
    """#7681: either reading may reach the script through a link, in a home with capitals too."""
    from apm_cli.install.hook_script_refs import runs_script, script_refs

    home, links = tmp_path / "Home", tmp_path / "my links"
    script = home / _SCRIPT
    script.parent.mkdir(parents=True)
    links.mkdir()
    for path in (script, links / "other.sh"):
        path.write_text("#!/bin/sh\n", encoding="utf-8")
    (links / "renamed.sh").hardlink_to(script)

    def in_use(name: str) -> bool:
        refs = script_refs(home, [_SCRIPT])
        return runs_script(spell(links / name), refs, (home, home / ".claude"), home)

    assert in_use("renamed.sh")
    assert not in_use("other.sh")


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows contacts a server to stat a path")
@pytest.mark.parametrize(
    ("command", "in_use"),
    [
        ("\\\\server\\share\\lint.exe", False),
        ("C:\\tools\\lint.exe //server/share/lint.json", False),
        ('C:\\tools\\lint.exe /"/server/share/lint.json"', False),
        ("C:\\tools\\lint.exe //server/share/x.sh", True),
        ('C:\\tools\\lint.exe /"/server/share/x.sh"', True),
        ("N:\\tools\\lint.exe", False),
        ("N:\\tools\\x.sh", True),
        ("cmd /cN:\\tools\\x.sh", True),
        ("sh /n/tools/x.sh", False),
        ("sh /n/tools/x.sh C:\\logs", False),
    ],
    ids=[
        "share",
        "share-argument",
        "quoted-share-argument",
        "same-name-on-a-share",
        "quoted-same-name-on-a-share",
        "drive-of-another-machine",
        "same-name-on-a-drive-of-another-machine",
        "same-name-on-that-drive-glued-to-cmd-c",
        "same-name-on-that-drive-in-git-bash",
        "same-name-on-that-drive-in-git-bash-beside-a-backslash",
    ],
)
def test_no_path_on_a_server_is_looked_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, in_use: bool
) -> None:
    """#7681: looking a share up hands the user's credentials to the server a hook names."""
    import os

    from apm_cli.install.hook_script_refs import runs_script, script_refs
    from apm_cli.utils.stat_token import filesystem_is_local

    # A letter with no disk of this machine behind it stands for a mapped share.
    mapped = next(f"{letter}:" for letter in "NOPQRSTUVW" if not filesystem_is_local(f"{letter}:/"))
    script = tmp_path / _SCRIPT
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    refs = script_refs(tmp_path, [_SCRIPT])
    asked: list[str] = []

    def recording(look_up):
        def recorded(path, *args, **kwargs):
            asked.append(str(path).replace("\\", "/").upper())
            if asked[-1].startswith(("//", mapped)):
                raise FileNotFoundError(path)
            return look_up(path, *args, **kwargs)

        return recorded

    monkeypatch.setattr(os, "stat", recording(os.stat))
    monkeypatch.setattr(os, "lstat", recording(os.lstat))
    command = command.replace("N:", mapped).replace("/n/", f"/{mapped[0].lower()}/")

    assert runs_script(command, refs, (tmp_path,), tmp_path) is in_use
    assert [path for path in asked if path.startswith(("//", mapped))] == []


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows contacts a server to stat a path")
@pytest.mark.parametrize(
    ("command", "in_use"),
    [
        ('"{home}\\linked\\lint.exe"', True),
        ('"{home}\\linked\\x.sh"', True),
        ("sh linked/x.sh", True),
        (".\\linked\\lint.exe", True),
        (".\\tools\\..\\linked\\lint.exe", True),
        ('"{home}\\nodejs\\node.exe" C:\\tools\\check.js', False),
        ('"{home}\\nodejs\\bin\\lint.exe"', True),
        ('"{home}\\loop\\lint.exe"', True),
        ('"{home}\\device\\lint.exe"', True),
        ('"{home}\\disk\\lint.exe"', False),
        ('"{home}\\disk\\renamed.sh"', True),
        ('"{home}\\disk\\bin\\lint.exe"', True),
        ('"{home}\\locked\\bin\\lint.exe"', True),
        ('"{home}\\unread\\lint.exe"', True),
        ('"{home}\\unknown\\lint.exe"', True),
    ],
    ids=[
        "tool",
        "same-name",
        "same-name-with-a-forward-slash",
        "relative-tool",
        "relative-tool-climbing",
        "tool-behind-a-link-on-this-machine",
        "tool-behind-two-links",
        "links-without-an-end",
        "tool-behind-a-device",
        "tool-on-a-mounted-disk",
        "script-by-another-name-on-a-mounted-disk",
        "tool-behind-a-link-on-a-mounted-disk",
        "tool-in-a-folder-that-cannot-be-read",
        "tool-behind-a-link-that-cannot-be-read",
        "tool-behind-a-link-of-an-unknown-kind",
    ],
)
def test_a_link_to_a_server_is_not_followed_and_keeps_the_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, in_use: bool
) -> None:
    """#7681: following a link to a share signs in there, as looking the share up does."""
    import os

    from apm_cli.install.hook_script_refs import runs_script, script_refs

    # Making a link to a share needs a privilege: each leads to ``here``, and says otherwise.
    here, disk = tmp_path / "here", tmp_path / "disk"
    for file in (tmp_path / _SCRIPT, here / "x.sh", here / "lint.exe", tmp_path / "v24/node.exe"):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("#!/bin/sh\n", encoding="utf-8")
    (tmp_path / "mounted").mkdir()
    (tmp_path / "mounted/renamed.sh").hardlink_to(tmp_path / _SCRIPT)
    _link_dir(disk, tmp_path / "mounted")
    _link_dir(tmp_path / "nodejs", tmp_path / "v24")
    leads_to = {
        "linked": "\\\\?\\UNC\\server\\share",
        "device": "\\\\?\\GLOBALROOT\\Device\\Mup\\server\\share",
        "v24\\bin": "\\\\server\\share",
        "disk\\bin": "\\\\server\\share",
        "loop": "loop",
        "unread": PermissionError(13, "Access is denied"),
        "unknown": ValueError("not a symbolic link"),
    }
    for link in leads_to:
        _link_dir(tmp_path / link, here)
    leads_to = {str(tmp_path / link): target for link, target in leads_to.items()}
    locked = str(tmp_path / "locked")
    closed = (*leads_to, str(tmp_path / "nodejs\\bin"), locked)
    leads_to[str(disk)] = "\\\\?\\Volume{5f0c7a52-0000-0000-0000-100000000000}\\"
    read_link, look_up = os.readlink, os.stat
    followed: list[str] = []

    def reading(path, *args, **kwargs):
        target = leads_to.get(str(path))
        if isinstance(target, Exception):
            raise target
        return target or read_link(path, *args, **kwargs)

    def looking_up(path, *args, follow_symlinks: bool = True, **kwargs):
        text = os.path.normpath(str(path))
        if text.startswith(("\\\\", *(f"{link}\\" for link in closed))) or (
            follow_symlinks and text in closed
        ):
            followed.append(text)
        if text == locked:
            raise PermissionError(13, "Access is denied", text)
        return look_up(path, *args, follow_symlinks=follow_symlinks, **kwargs)

    monkeypatch.setattr(os, "readlink", reading)
    monkeypatch.setattr(os, "stat", looking_up)
    monkeypatch.setattr(os, "lstat", lambda path, **more: looking_up(path, follow_symlinks=False))
    refs = script_refs(tmp_path, [_SCRIPT])

    assert runs_script(command.replace("{home}", str(tmp_path)), refs, (tmp_path,), tmp_path) is (
        in_use
    )
    assert followed == []


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows contacts a server to stat a path")
def test_a_script_behind_a_link_to_a_server_is_kept_and_not_looked_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#7681: the folder all hooks share may itself be a link to a share."""
    import os

    from apm_cli.install.hook_script_refs import runs_script, script_refs

    hooks, here = tmp_path / ".claude/hooks", tmp_path / "here"
    script = here / _SCRIPT.removeprefix(".claude/hooks/")
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    hooks.parent.mkdir()
    _link_dir(hooks, here)
    read_link, look_up = os.readlink, os.stat
    followed: list[Path] = []

    def reading(path, *args, **kwargs):
        if Path(path) == hooks:
            return "\\\\?\\UNC\\server\\share"
        return read_link(path, *args, **kwargs)

    def looking_up(path, *args, **kwargs):
        if Path(path).is_relative_to(hooks):
            followed.append(Path(path))
        return look_up(path, *args, **kwargs)

    monkeypatch.setattr(os, "readlink", reading)
    monkeypatch.setattr(os, "stat", looking_up)
    refs = script_refs(tmp_path, [_SCRIPT])

    assert runs_script("C:\\tools\\lint.exe", refs, (tmp_path,), tmp_path)
    assert followed == []


@pytest.mark.parametrize(
    ("script", "command"),
    [
        (
            ".claude/hooks/hookpkg/hooks/scripts/run.sh",
            "sh .claude/hooks/hookpkg/hooks/scripts/Run.sh",
        ),
        (
            ".claude/hooks/hookpkg/hooks/scripts/run.sh",
            "sh .claude/hooks/HookPkg/hooks/scripts/Run.sh",
        ),
        (
            ".claude/hooks/hookpkg/hooks/scripts/run.sh",
            "sh /project/.CLAUDE/hooks/hookpkg/hooks/scripts/RUN.SH",
        ),
        (
            ".claude/hooks/hookpkg/hooks/scripts/caf\u00e9.sh",
            "sh .claude/hooks/hookpkg/hooks/scripts/cafe\u0301.sh",
        ),
        (
            ".claude/hooks/hookpkg/hooks/scripts/caf\u00e9.sh",
            "sh .claude/hooks/hookpkg/hooks/scripts/CAFE\u0301.SH",
        ),
        (
            ".claude/hooks/r\u00e9sum\u00e9/hooks/scripts/run.sh",
            "sh .claude/hooks/re\u0301sume\u0301/hooks/scripts/run.sh",
        ),
    ],
    ids=[
        "case-name",
        "case-directory-and-name",
        "case-absolute",
        "nfd-name",
        "nfd-and-case-name",
        "nfd-directory",
    ],
)
def test_script_references_compare_by_the_shared_caseless_key(script: str, command: str) -> None:
    """#5106: a case-insensitive volume runs any case or NFD spelling of the script.

    Comparing by the one caseless key on every OS over-refuses on a
    case-sensitive volume, which fails closed.
    """
    from apm_cli.install.hook_script_refs import runs_script, script_refs

    root = Path("/project")

    assert runs_script(command, script_refs(root, [script]), (root, root / ".claude"), root)


_DIR = ".claude/hooks/hookpkg/hooks/scripts"


@pytest.mark.parametrize(
    "command",
    [
        f"S=x; sh {_DIR}/${{S}}.sh",
        f"S=x; sh {_DIR}/$S.sh",
        f'sh "$(printf {_DIR}/%s.sh x)"',
        f"sh `printf {_DIR}/%s.sh x`",
        f"sh {_DIR}/x.{{sh,}}",
        f"sh {_DIR}/x.s?",
        f"sh {_DIR}/*.sh",
        f"sh {_DIR}/[x].sh",
        f"sh {_DIR}/x.\\\nsh",
        f'a=x; b=.sh; eval "sh {_DIR}/$a$b"',
        f"set RUN=x&& sh {_DIR}/%RUN%.sh",
        f"set RUN=x&& sh {_DIR}/!RUN!.sh",
        f"sh /opt/tools/x.sh; S=x; sh {_DIR}/$S.sh",
    ],
    ids=[
        "braced-variable",
        "variable",
        "command-substitution",
        "backticks",
        "brace-list",
        "glob-question",
        "glob-star",
        "glob-class",
        "backslash-newline",
        "eval-variables",
        "cmd-percent-variable",
        "cmd-delayed-variable",
        "hidden-beside-unrelated-same-name",
    ],
)
def test_a_spelling_that_hides_the_script_name_fails_closed(command: str) -> None:
    """#5106: an expansion left after the anchors may spell the script, so it runs it."""
    from apm_cli.install.hook_script_refs import runs_script, script_refs

    root = Path("/project")

    assert runs_script(command, script_refs(root, [_SCRIPT]), (root, root / ".claude"), root)


@pytest.mark.parametrize(
    "command",
    [
        '"${CLAUDE_PROJECT_DIR}/.claude/hooks/otherpkg/hooks/scripts/lint.sh"',
        '"$CLAUDE_PROJECT_DIR/.claude/hooks/otherpkg/hooks/scripts/lint.sh"',
        'pwsh -File "$env:CLAUDE_PROJECT_DIR/.claude/hooks/otherpkg/run.ps1"',
        'sh "$HOME/tools/lint.sh"',
        'sh "${HOME}/tools/lint.sh"',
        'pwsh -File "$env:HOME/tools/run.ps1"',
        "date +%Y && sh tools/lint.sh",
        "date +%Y-%m-%d && sh tools/lint.sh",
    ],
    ids=[
        "braced-project-dir",
        "project-dir",
        "env-project-dir",
        "home",
        "braced-home",
        "env-home",
        "date-format",
        "date-format-fields",
    ],
)
def test_a_lone_documented_anchor_never_refuses(command: str) -> None:
    """#5106: anchors are substituted first and a date format names no variable, so a hook
    running another script never refuses."""
    from apm_cli.install.hook_script_refs import runs_script, script_refs

    root = Path("/project")

    assert not runs_script(command, script_refs(root, [_SCRIPT]), (root, root / ".claude"), root)


def test_the_audit_reads_each_hook_config_and_record_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5211: the local-bundle-hooks audit reads every config, sidecar and record once."""
    from collections import Counter

    from apm_cli.deps.lockfile import LockFile
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.policy.ci_checks import _check_local_bundle_hooks

    root, _targets = _project(tmp_path, local_bundle_hook_source_marker("hookpkg", _KEY))
    record = {"_apm_source": local_bundle_hook_source_marker("hookpkg", _KEY), "hook_files": []}
    (root / ".github").mkdir()
    (root / ".github" / "apm-hooks.json").write_text(json.dumps({"local-bundle-hooks": [record]}))
    reads: Counter[str] = Counter()
    real_read_text = Path.read_text

    def counting(self: Path, *args, **kwargs):
        reads[self.relative_to(root).as_posix() if self.is_relative_to(root) else str(self)] += 1
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting)
    # A merged target's sidecar is read as a regular file only (#5328).
    from apm_cli.integration import hook_ownership

    real_open_regular = hook_ownership.open_regular_file

    def counting_regular(path: Path, *args, **kwargs):
        reads[path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)] += 1
        return real_open_regular(path, *args, **kwargs)

    monkeypatch.setattr(hook_ownership, "open_regular_file", counting_regular)
    targets = [KNOWN_TARGETS["claude"], KNOWN_TARGETS["copilot"]]

    result = _check_local_bundle_hooks(
        root,
        LockFile(),
        APMPackage(name="p", version="1.0.0"),
        targets,
        user_scope=False,
        no_policy=True,
    )

    assert result.name == "local-bundle-hooks"
    read = {path: count for path, count in reads.items() if path.endswith(".json")}
    assert read[".claude/settings.json"] == 1, read
    assert read[".claude/apm-hooks.json"] == 1, read
    assert read[".github/apm-hooks.json"] == 1, read
    assert max(read.values()) == 1, read


def _frozen_check(root: Path):
    """The --frozen admission verdict for *root* with an empty lock (#7605)."""
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.policy.ci_checks import _check_local_bundle_hooks

    return _check_local_bundle_hooks(
        root,
        LockFile(),
        APMPackage(name="p", version="1.0.0"),
        [KNOWN_TARGETS["claude"], KNOWN_TARGETS["copilot"]],
        user_scope=False,
        no_policy=True,
        ownership=False,
    )


def test_frozen_reads_no_hook_config_without_a_locked_bundle_or_a_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#7605: no local bundle in the lock and no sidecar: a stat per sidecar, no read."""
    import os

    from apm_cli.install import local_bundle_hook_trust

    root, _targets = _project(tmp_path, local_bundle_hook_source_marker("hookpkg", _KEY))
    (root / ".claude" / "apm-hooks.json").unlink()  # the user's own settings hooks only
    reads: list[str] = []
    stats: list[str] = []
    real_read_text = Path.read_text
    real_lexists = os.path.lexists

    def counting(self: Path, *args, **kwargs):
        reads.append(str(self))
        return real_read_text(self, *args, **kwargs)

    def stat(path) -> bool:
        stats.append(str(path))
        return real_lexists(path)

    def no_states(*_args, **_kwargs):
        raise AssertionError("bundle hook states read without a local bundle")

    monkeypatch.setattr(Path, "read_text", counting)
    monkeypatch.setattr(os.path, "lexists", stat)
    monkeypatch.setattr(local_bundle_hook_trust, "read_bundle_hook_states", no_states)

    result = _frozen_check(root)

    assert result.passed, result.message
    assert reads == []
    assert stats and {Path(path).name for path in stats} == {"apm-hooks.json"}


def test_frozen_judges_a_bundle_only_its_sidecar_names(tmp_path: Path) -> None:
    """#7605: merged-only hooks claim no lock row; the sidecar alone names the bundle."""
    root, _targets = _project(tmp_path, local_bundle_hook_source_marker("hookpkg", _KEY))
    (root / "apm.yml").write_text(
        f"name: p\nversion: 1.0.0\nexecutables:\n  deny:\n    '{_KEY}':\n      hooks: true\n",
        encoding="ascii",
    )

    result = _frozen_check(root)

    assert not result.passed
    assert any(REASON_NOT_GRANTED in detail for detail in result.details), result.details


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged directory symlink")
def test_resolves_to_script_follows_links_and_ignores_lookalikes(tmp_path: Path) -> None:
    """#5667: a revoked entry moves only when its command certainly resolves to a bundle script."""
    from apm_cli.install.hook_script_refs import resolves_to_script

    script = tmp_path / ".claude" / "hooks" / "zprod" / "scripts" / "x.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    sibling = tmp_path / ".claude" / "hooks" / "zprod2" / "scripts" / "x.sh"
    sibling.parent.mkdir(parents=True)
    sibling.write_text("#!/bin/sh\n", encoding="utf-8")
    (tmp_path / "linked").symlink_to(script.parent, target_is_directory=True)
    bases = (tmp_path, tmp_path / ".claude")

    def resolves(command: str) -> bool:
        return resolves_to_script(command, [script], bases)

    assert resolves('"${CLAUDE_PROJECT_DIR}/.claude/hooks/zprod/scripts/x.sh"')
    assert resolves("bash ./linked/x.sh")
    assert resolves(f"echo hi && sh {script}")
    assert not resolves("bash ../x.sh")
    assert not resolves("bash ~/x.sh")
    assert not resolves('"${CLAUDE_PROJECT_DIR}/.claude/hooks/zprod2/scripts/x.sh"')
    assert not resolves("bash ./x.sh")
    assert not resolves("echo x.sh")
    assert not resolves(f"echo {script}")  # a data argument is not executed
    assert resolves(f'sh {script} "$(date)"')  # a literal invocation beside a substitution
    assert resolves(f"FOO=1 bash -e {script}")
    # The rule: an executed word, or any word inside a command substitution (QL R182).
    assert resolves(f"echo $(cat {script})")
    assert resolves(f"$(printf %s {script})")
    assert resolves(f"`{script}`")
    assert resolves(f"bash -c '{script}'")
    hard = tmp_path / "hard.sh"
    hard.hardlink_to(script)
    assert resolves(f"bash {hard}")  # the same file
    copy = tmp_path / "copy.sh"
    copy.write_bytes(script.read_bytes())
    assert not resolves(f"bash {copy}")  # identical bytes, another file: the user's


@pytest.mark.skipif(sys.platform != "linux", reason="needs a case-sensitive filesystem")
def test_resolves_to_script_tells_case_distinct_files_apart(tmp_path: Path) -> None:
    """#5667: a case-distinct file at the same spelling is another file, never moved."""
    from apm_cli.install.hook_script_refs import resolves_to_script

    script = tmp_path / ".claude" / "hooks" / "zprod" / "scripts" / "x.sh"
    other = tmp_path / ".claude" / "hooks" / "Zprod" / "scripts" / "x.sh"
    for path in (script, other):
        path.parent.mkdir(parents=True)
        path.write_text("#!/bin/sh\n", encoding="utf-8")
    assert resolves_to_script(f"bash {script}", [script], (tmp_path,))
    assert not resolves_to_script(f"bash {other}", [script], (tmp_path,))
