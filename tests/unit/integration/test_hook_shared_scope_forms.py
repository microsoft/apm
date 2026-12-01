"""Which install scope a merged hook entry belongs to (#5595, #5637).

PROMISE: P-LAW-ownership.preserve_unowned -- in a config a HOME-rooted project
and user scope share, retiring one scope removes only its own rendering of a
package's hook and keeps the other scope's, whatever path separator the
rendering uses; an inline copy both scopes render alike stays only while the
other scope still ships it (owner: integration/hook_shared_scope.py).
"""

from __future__ import annotations

import json
import os
import signal

import pytest

from apm_cli.hook_contract import HOOK_COMMAND_KEYS
from apm_cli.integration.hook_shared_scope import (
    SharedScopeOwner,
    _claim_index,
    _covered,
    entry_scope_form,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]


@pytest.fixture(autouse=True)
def _deployed_scripts(tmp_path_factory, monkeypatch):
    """A HOME whose shared .claude/hooks/ holds the scripts APM deployed for pkga."""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for script in ("scripts/a.py", "scripts/a.ps1", "a.py", "a.sh"):
        for root in (".claude", ".gemini"):
            path = home / root / "hooks" / "pkga" / script
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("", encoding="utf-8")


def _entry(command: str, marker: str = "pkga") -> dict:
    return {
        "matcher": "Bash",
        "hooks": [{"type": "command", "command": command}],
        "_apm_source": marker,
    }


PROJECT = {
    "posix": 'python3 "${CLAUDE_PROJECT_DIR}/.claude/hooks/pkga/scripts/a.py"',
    "windows": "pwsh $env:CLAUDE_PROJECT_DIR\\.claude\\hooks\\pkga\\scripts\\a.ps1",
}
USER = {
    "posix": "python3 $HOME/.claude/hooks/pkga/scripts/a.py",
    "windows": "python3 C:\\Users\\me\\.claude\\hooks\\pkga\\scripts\\a.py",
    "windows-home": "python3 %USERPROFILE%\\.claude\\hooks\\pkga\\scripts\\a.py",
}


@pytest.mark.parametrize("form", sorted(PROJECT))
def test_a_project_rendering_is_project_scoped(form: str) -> None:
    assert entry_scope_form(_entry(PROJECT[form]), ".claude") == "project"


@pytest.mark.parametrize("form", sorted(USER))
def test_a_user_rendering_is_user_scoped(form: str) -> None:
    assert entry_scope_form(_entry(USER[form]), ".claude") == "user"


def test_an_inline_command_is_scope_neutral() -> None:
    assert entry_scope_form(_entry("echo hi"), ".claude") is None


@pytest.mark.parametrize("form", ["posix", "windows"])
@pytest.mark.parametrize("retiring_user", [False, True], ids=["project-retires", "user-retires"])
def test_each_scope_retires_only_its_own_rendering(form: str, retiring_user: bool) -> None:
    """The other scope's rendering of a shared package stays; the retiring one's goes."""
    owner = SharedScopeOwner(
        markers=frozenset({"pkga"}), retiring_user_scope=retiring_user, root_dir=".claude"
    )
    user = USER[form]
    project = PROJECT[form]
    own, other = (user, project) if retiring_user else (project, user)
    assert owner.keeps(_entry(other)) is True
    assert owner.keeps(_entry(own)) is False
    # A package the other scope does not record is never kept.
    assert owner.keeps(_entry(other, marker="pkgz")) is False
    # An inline entry both scopes render alike stays while the other scope owns it.
    assert owner.keeps(_entry("echo hi")) is True


def _scan_covered(path: str, claims) -> bool:
    """A full scan: an exact claim, below a claim (any claim may be a directory), or a
    directory holding one (#5678 review)."""
    path = path.rstrip("/")
    for claim in claims:
        bare = claim.rstrip("/")
        parts = bare.split("/")
        if path == bare or path.startswith(bare + "/"):
            return True
        if any("/".join(parts[:depth]) == path for depth in range(1, len(parts))):
            return True
    return False


def test_covered_matches_a_full_scan_on_mixed_exact_and_directory_claims():
    claims = [
        ".claude/hooks/pkga/scripts/a.py",
        ".claude/hooks/pkgb/",
        "/home/u/.claude/hooks/pkgc/",
        ".claude/hooks/pkgd",
        "/",
    ]
    paths = [
        ".claude/hooks/pkga/scripts/a.py",
        ".claude/hooks/pkga/scripts/b.py",
        ".claude/hooks/pkgb/x/y.sh",
        ".claude/hooks/pkgb/",
        ".claude/hooks/pkgbb/x.sh",
        "/home/u/.claude/hooks/pkgc/run.sh",
        "/home/u/.claude/hooks/pkgcc/run.sh",
        ".claude/hooks/pkgd/run.sh",
        ".claude/hooks/pkgd",
        "/etc/x",
        "relative.sh",
        "",
    ]
    for drop_root in (False, True):
        kept = [c for c in claims if not (drop_root and c == "/")]
        for path in paths:
            index = _claim_index(kept)
            assert _covered(path, index) == _scan_covered(path, kept), path


class _CountingSet(frozenset):
    lookups = 0

    def __contains__(self, item):
        type(self).lookups += 1
        return super().__contains__(item)


def test_covered_costs_depth_lookups_per_path_not_claims():
    # cost budget at S=M=50: a full scan costs S*M = 2500 comparisons.
    depth = 6
    claims = [f"d{i}/" + "/".join(f"s{j}" for j in range(depth)) + "/" for i in range(25)]
    claims += [f"f{i}/a/b.py" for i in range(25)]
    stale = [f"x{i}/" + "/".join(f"s{j}" for j in range(depth)) + "/run.sh" for i in range(50)]
    _CountingSet.lookups = 0
    indexed = tuple(_CountingSet(part) for part in _claim_index(claims))
    assert not any(_covered(path, indexed) for path in stale)
    # Per path: the file and holder lookups plus one per ancestor, never one per claim.
    assert _CountingSet.lookups <= len(stale) * (depth + 3)


def _source(root, command: str) -> None:
    hooks = {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]
    }
    (root / ".apm" / "hooks").mkdir(parents=True)
    (root / ".apm" / "hooks" / "p.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")


@pytest.mark.parametrize("retiring_user", [False, True], ids=["project-retires", "user-retires"])
def test_an_inline_copy_stays_only_while_the_other_scope_still_ships_it(
    tmp_path, retiring_user: bool
) -> None:
    """#5641: X is the other scope's while its installed package ships X; Y is not."""
    other = tmp_path / "other" / "pkga"
    _source(other, 'echo "x"')
    owner = SharedScopeOwner(
        markers=frozenset({"pkga"}),
        retiring_user_scope=retiring_user,
        root_dir=".claude",
        sources=(("pkga", other),),
    )
    assert owner.keeps(_entry('echo "x"')) is True
    assert owner.keeps(_entry('echo "y"')) is False


def test_an_inline_entry_with_no_readable_source_is_kept(tmp_path) -> None:
    """Fail closed: without the other scope's source, its marker's inline entry stays."""
    owner = SharedScopeOwner(
        markers=frozenset({"pkga"}), root_dir=".claude", sources=(("pkga", tmp_path / "gone"),)
    )
    assert owner.keeps(_entry("echo y")) is True


@pytest.mark.parametrize(
    "command", ["echo caf\u00e9-x", "bash -c 'cat a/b.txt'"], ids=["non-ascii", "slash"]
)
@pytest.mark.parametrize("ensure_ascii", [True, False], ids=["escaped", "raw"])
def test_a_shipped_command_matches_whatever_its_json_escaping(
    tmp_path, command: str, ensure_ascii: bool
) -> None:
    """AUD R2: commands compare parsed, so \\u or \\/ escaping never retires the other's copy."""
    other = tmp_path / "other" / "pkga"
    hooks = {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]
    }
    text = json.dumps({"hooks": hooks}, ensure_ascii=ensure_ascii).replace("/", "\\/")
    (other / ".apm" / "hooks").mkdir(parents=True)
    (other / ".apm" / "hooks" / "p.json").write_text(text, encoding="utf-8")
    owner = SharedScopeOwner(
        markers=frozenset({"pkga"}), root_dir=".claude", sources=(("pkga", other),)
    )
    assert owner.keeps(_entry(command)) is True
    assert owner.unverified(_entry(command)) is False


@pytest.mark.parametrize("shape", ["bom", "duplicate-key", "malformed", "non-object"])
def test_a_shipped_source_parses_as_the_strict_user_config_reader_does(tmp_path, shape) -> None:
    """B2 #5674 x #5609: a shipped hook source reads through parse_strict_json. A leading
    BOM is accepted, so its bindings decide; a repeated key keeps the last value, as
    before. Only the shipped binding stays the other scope's; nothing is unverified.
    A malformed or non-object source is unknown: every inline entry stays (fail closed)."""
    other = tmp_path / "other" / "pkga"
    shipped = {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo x"}]}]
    }
    stale = {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo y"}]}]
    }
    if shape == "bom":
        text = "\ufeff" + json.dumps({"hooks": shipped})
    elif shape == "duplicate-key":
        text = '{"hooks": ' + json.dumps(stale) + ', "hooks": ' + json.dumps(shipped) + "}"
    elif shape == "malformed":
        text = '{"hooks": ' + json.dumps(shipped) + ","
    else:
        text = json.dumps([shipped])
    (other / ".apm" / "hooks").mkdir(parents=True)
    (other / ".apm" / "hooks" / "p.json").write_text(text, encoding="utf-8")
    owner = SharedScopeOwner(
        markers=frozenset({"pkga"}), root_dir=".claude", sources=(("pkga", other),)
    )
    readable = shape in ("bom", "duplicate-key")
    assert owner.keeps(_entry("echo x")) is True
    assert owner.keeps(_entry("echo y")) is not readable
    assert owner.unverified(_entry("echo x")) is not readable


@pytest.mark.parametrize("key", HOOK_COMMAND_KEYS)
def test_every_canonical_command_key_counts_as_shipped(tmp_path, key: str) -> None:
    """T2: a source declaring its command under any canonical key ships that command."""
    other = tmp_path / "other" / "pkga"
    hooks = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", key: "echo k"}]}]}
    (other / ".apm" / "hooks").mkdir(parents=True)
    (other / ".apm" / "hooks" / "p.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")
    owner = SharedScopeOwner(
        markers=frozenset({"pkga"}), root_dir=".claude", sources=(("pkga", other),)
    )
    assert owner.keeps(_entry("echo k")) is True
    assert owner.keeps(_entry("echo other")) is False


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
def test_a_fifo_hook_file_is_unknown_without_blocking(tmp_path) -> None:
    """T3: a FIFO named like a hook file is never opened: the source is unknown (kept)."""
    other = tmp_path / "other" / "pkga"
    (other / ".apm" / "hooks").mkdir(parents=True)
    os.mkfifo(other / ".apm" / "hooks" / "p.json")
    owner = SharedScopeOwner(
        markers=frozenset({"pkga"}), root_dir=".claude", sources=(("pkga", other),)
    )
    previous = signal.signal(signal.SIGALRM, lambda *_: pytest.fail("blocked on a FIFO"))
    signal.alarm(10)
    try:
        assert owner.keeps(_entry("echo k")) is True
        assert owner.unverified(_entry("echo k")) is True
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def test_a_scope_lockfile_is_read_once_per_invocation(tmp_path) -> None:
    """T3 cost budget: P=50 packages x (other-scope owner + retiring markers) read the
    lockfile ONCE per invocation (base: 100 reads). Bytes swapped under an unchanged
    stat are not read again; a rewrite that changes the stat is."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.integration.hook_shared_scope import _lockfile_owner, _retiring_markers

    lock = tmp_path / "apm.lock.yaml"
    good = b'lockfile_version: "1"\ndependencies: []\n'
    lock.write_bytes(good)
    with invocation_scope():
        owners = {_lockfile_owner(tmp_path) for _ in range(50)}
        assert all(_retiring_markers(tmp_path) is not None for _ in range(50))
        assert len(owners) == 1 and next(iter(owners)).unreadable is None
        stamp = lock.stat()
        with open(lock, "r+b") as handle:  # same inode and size: unreadable bytes
            handle.write(b"[" * len(good))
        os.utime(lock, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert _lockfile_owner(tmp_path).unreadable is None, "the lockfile was read again"
        lock.write_bytes(b"[" * (len(good) + 1))
        assert _lockfile_owner(tmp_path).unreadable == lock, "a rewrite was not read again"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
def test_a_fifo_other_scope_lockfile_is_unreadable_without_blocking(tmp_path) -> None:
    """R130: a FIFO at the other scope's apm.lock.yaml is never opened; the config is refused."""
    from apm_cli.integration.hook_shared_scope import _lockfile_owner

    os.mkfifo(tmp_path / "apm.lock.yaml")
    previous = signal.signal(signal.SIGALRM, lambda *_: pytest.fail("blocked on a FIFO"))
    signal.alarm(10)
    try:
        owner = _lockfile_owner(tmp_path)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)
    assert owner.unreadable == tmp_path / "apm.lock.yaml"
    assert owner.claims_file is True


def test_a_cleanup_that_cannot_read_the_sidecar_names_the_sidecar(tmp_path) -> None:
    """I7: an unreadable apm-hooks.json fails cleanup naming that file, not its config."""
    from apm_cli.integration.hook_integrator import HookIntegrator

    config = tmp_path / ".claude" / "settings.json"
    config.parent.mkdir(parents=True)
    entry = {"hooks": [{"type": "command", "command": "echo a"}], "_apm_source": "pkga"}
    config.write_text(json.dumps({"hooks": {"PreToolUse": [entry]}}), encoding="utf-8")
    sidecar = config.parent / "apm-hooks.json"
    sidecar.write_text("{not json", encoding="utf-8")
    stats = {"errors": 0, "files_removed": 0}

    HookIntegrator._clean_apm_entries_from_json(
        config, stats, sidecar_path=sidecar, root=tmp_path, user_scope=False
    )

    assert stats["errors"] == 1
    assert stats["failed_paths"] == [sidecar.as_posix()]
    assert sidecar.read_text(encoding="utf-8") == "{not json"


@pytest.mark.parametrize(
    ("event", "matcher", "kept"),
    [
        ("PreToolUse", "Bash", True),
        ("preToolUse", "Bash", True),  # an alias of the same event
        ("PreToolUse", "Read", False),  # the other scope moved the matcher
        ("PostToolUse", "Bash", False),  # the other scope moved the event
    ],
    ids=["same-binding", "event-alias", "changed-matcher", "changed-event"],
)
def test_an_inline_copy_stays_only_for_the_exact_binding_the_other_scope_ships(
    tmp_path, event: str, matcher: str, kept: bool
) -> None:
    """#5659: an inline entry is the other scope's only while it ships that event,
    matcher and command, rendered for the shared config's target."""
    other = tmp_path / "other" / "pkga"
    _source(other, "echo x")
    owner = SharedScopeOwner(
        markers=frozenset({"pkga"}),
        root_dir=".claude",
        target_name="claude",
        sources=(("pkga", other),),
    )
    entry = {**_entry("echo x"), "matcher": matcher}
    assert owner.keeps(entry, event) is kept


@pytest.mark.parametrize(
    "command",
    ['echo "$CLAUDE_PROJECT_DIR"', "cat .claude/settings.json", "echo ${CLAUDE_PROJECT_DIR}/x"],
)
def test_author_text_naming_the_project_or_root_is_scope_neutral(command: str) -> None:
    """S115 r4746947368: only a rewritten script reference (<root>/hooks/) marks a
    rendering's scope; author text naming CLAUDE_PROJECT_DIR or the root does not."""
    assert entry_scope_form(_entry(command), ".claude") is None


def test_a_programmatic_install_without_a_logger_still_refuses(tmp_path, monkeypatch) -> None:
    """T1 (class 2): run_install_pipeline's logger=None default must not skip the refusal."""
    from types import SimpleNamespace

    from apm_cli.core.scope import InstallScope
    from apm_cli.integration.hook_shared_scope import refuse_install_on_unreadable_lockfile
    from apm_cli.integration.targets import KNOWN_TARGETS

    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text("{}\n", encoding="utf-8")
    (home / ".apm").mkdir()
    lock = home / ".apm" / "apm.lock.yaml"
    lock.write_text("lockfile_version: [unterminated\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    ctx = SimpleNamespace(
        logger=None,
        dry_run=False,
        lockfile_only=False,
        targets=[KNOWN_TARGETS["claude"]],
        existing_lockfile=None,
        project_root=home,
        scope=InstallScope.PROJECT,
    )

    with pytest.raises(SystemExit) as refused:
        refuse_install_on_unreadable_lockfile(ctx)

    assert refused.value.code == 1
    assert lock.read_text(encoding="utf-8") == "lockfile_version: [unterminated\n"


@pytest.mark.parametrize(
    ("path", "covered"),
    [
        (".claude/hooks/pkga/a.sh", True),  # exact claim
        (".claude/skills/s/SKILL.md", True),  # under a directory claim
        (".claude/skills-other/x.md", False),  # a sibling prefix is not the directory
        (".claude/hooks/pkgb/b.sh", False),
    ],
)
def test_other_scope_claims_cover_exact_paths_and_claimed_directories(
    path: str, covered: bool
) -> None:
    """The indexed coverage lookup keeps the exact and directory-claim semantics (#5595)."""
    from apm_cli.integration.hook_shared_scope import _covered

    claims = _claim_index({".claude/hooks/pkga/a.sh", ".claude/skills/"})
    assert _covered(path, claims) is covered


@pytest.mark.parametrize(
    ("command", "root_dir", "form"),
    [
        ("python3 .gemini/hooks/pkga/a.py", ".gemini", "project"),  # bare non-Claude project form
        ('python3 "$HOME"/.claude/hooks/pkga/a.py', ".claude", "user"),  # quoted home anchor
        ("python3 /opt/claude-config/hooks/pkga/a.py", ".claude", None),  # CLAUDE_CONFIG_DIR root
    ],
    ids=["gemini-bare-project", "quoted-home-user", "config-dir-outside-home"],
)
def test_script_reference_forms_across_roots(command: str, root_dir: str, form) -> None:
    """R159: the single owner classifies each rendering only by its script reference."""
    assert entry_scope_form(_entry(command), root_dir) == form


def test_an_unclassifiable_entry_is_kept_while_the_other_lock_is_unreadable(tmp_path) -> None:
    """A script outside <root>/hooks/ has no scope form; with the other scope's lockfile
    unreadable its entry is kept (fail closed), never retired as this scope's."""
    from pathlib import Path

    owner = SharedScopeOwner(
        markers=frozenset({"pkga"}),
        claims_file=True,
        unreadable=Path(tmp_path / "apm.lock.yaml"),
        root_dir=".claude",
    )
    assert owner.keeps(_entry("python3 /opt/claude-config/hooks/pkga/a.py"), "PreToolUse")


def test_one_owner_defines_a_renderings_scope_form() -> None:
    """R159a boundary: entry_scope_form is defined once, in integration/hook_shared_scope.py;
    no module re-derives a rendering's scope from its own copy."""
    import ast
    from pathlib import Path as _Path

    import apm_cli

    src = _Path(apm_cli.__file__).parent
    owners = [
        path.relative_to(src).as_posix()
        for path in sorted(src.rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.FunctionDef) and node.name == "entry_scope_form"
    ]
    assert owners == ["integration/hook_shared_scope.py"]


@pytest.mark.parametrize("retiring_user", [False, True], ids=["project-retires", "user-retires"])
@pytest.mark.parametrize(
    "command",
    ["echo .claude/hooks/cache", 'ls "$CLAUDE_PROJECT_DIR/.claude/hooks/pkga/scripts"'],
)
def test_an_inline_entry_naming_the_hooks_dir_stays_while_the_other_scope_ships_it(
    tmp_path, command: str, retiring_user: bool
) -> None:
    """R159d: author text that only looks like a <root>/hooks/ reference names no deployed
    script; both scopes render it alike, so either retirement keeps it while the other
    scope still ships it."""
    other = tmp_path / "other" / "pkga"
    _source(other, command)
    owner = SharedScopeOwner(
        markers=frozenset({"pkga"}),
        retiring_user_scope=retiring_user,
        root_dir=".claude",
        target_name="claude",
        sources=(("pkga", other),),
    )
    assert owner.keeps(_entry(command), "PreToolUse") is True


@pytest.mark.parametrize("retiring_user", [False, True], ids=["project-retires", "user-retires"])
def test_the_other_scopes_rendering_stays_even_when_its_script_is_missing(
    tmp_path, retiring_user: bool
) -> None:
    """R159d (AUD widening edge): a rendered reference is never demoted. The other scope's
    rendering stays though its script is gone from HOME, and no source ships it."""
    other = tmp_path / "other" / "pkga"
    _source(other, "bash ./scripts/gone.sh")
    owner = SharedScopeOwner(
        markers=frozenset({"pkga"}),
        retiring_user_scope=retiring_user,
        root_dir=".claude",
        target_name="claude",
        sources=(("pkga", other),),
    )
    user = "bash $HOME/.claude/hooks/pkga/scripts/gone.sh"
    project = 'bash "${CLAUDE_PROJECT_DIR}/.claude/hooks/pkga/scripts/gone.sh"'
    other_form, own_form = (project, user) if retiring_user else (user, project)
    assert owner.keeps(_entry(other_form), "PreToolUse") is True
    assert owner.keeps(_entry(own_form), "PreToolUse") is False


@pytest.mark.parametrize(
    "raw",
    [
        b'\xef\xbb\xbf{"hooks": {"PreToolUse": []}}',
        b'{"hooks": {"PreToolUse": []}, "hooks": {"Stop": []}}',
        b"{not json",
    ],
    ids=["bom", "duplicate-keys", "malformed"],
)
def test_a_package_hook_source_parses_as_the_one_json_reader_does(tmp_path, raw: bytes) -> None:
    """R176: _read_hook_source reads a package hook source exactly as parse_strict_json
    (#5596) does: a BOM is accepted, duplicate keys resolve alike, a malformed file
    raises the same error."""
    from apm_cli.integration.hook_shared_scope import _read_hook_source
    from apm_cli.integration.user_config_reader import parse_strict_json

    path = tmp_path / "hooks.json"
    path.write_bytes(raw)
    try:
        expected = parse_strict_json(raw, path)
    except ValueError as exc:
        with pytest.raises(type(exc)):
            _read_hook_source(path)
    else:
        assert _read_hook_source(path) == expected


@pytest.mark.parametrize("marker", [["pkga"], {"name": "pkga"}, 7])
def test_a_malformed_marker_is_never_filtered_as_the_other_scopes(marker) -> None:
    """A sidecar row whose _apm_source is not a string stays in this scope's audit (reported),
    instead of raising out of the ownership check (Copilot, #5662)."""
    from apm_cli.integration.hook_shared_scope import _other_scope_only

    owner = SharedScopeOwner(markers=frozenset({"pkga"}), retiring_markers=frozenset())
    entry = {"_apm_source": marker, "hooks": [{"type": "command", "command": "echo x"}]}

    assert _other_scope_only(owner, entry, "PreToolUse", owner) is False


_RECORD = {
    "_apm_source": "pkga",
    "hooks": [{"type": "command", "command": "bash .claude/hooks/pkga/a.sh"}],
}


@pytest.mark.parametrize(
    ("command", "claimed"),
    [
        ("bash .claude/hooks/pkga/a.sh --edited", True),  # an argument added: still APM's
        ("echo user-own", False),  # the user's own Stop entry beside a deleted APM one
        ("bash ~/my-hooks/stop.sh", False),  # the user's own script, same event and matcher
    ],
    ids=["edited", "user-inline", "user-script"],
)
def test_an_edited_entry_is_claimed_only_with_provenance(
    tmp_path, command: str, claimed: bool
) -> None:
    """S13b (#5714 review): a sidecar row whose APM entry was deleted never claims a user's
    entry that only shares its event and (absent) matcher; an edited entry that still runs
    the row's script is APM's (R151). Audit's inventory reads this owner."""
    from apm_cli.integration.hook_shared_scope import edited_owned_entry_pointers

    config = tmp_path / ".claude" / "settings.json"
    config.parent.mkdir(parents=True)
    entry = {"hooks": [{"type": "command", "command": command}]}
    config.write_text(json.dumps({"hooks": {"Stop": [entry]}}), encoding="utf-8")
    sidecar = config.parent / "apm-hooks.json"
    sidecar.write_text(json.dumps({"Stop": [_RECORD]}), encoding="utf-8")

    pointers = edited_owned_entry_pointers(config, "hooks")

    assert pointers == ({"/hooks/Stop/0"} if claimed else frozenset())


@pytest.mark.parametrize(
    ("record", "entry", "edited"),
    [
        ("bash ./scripts/p.sh", "bash ./scripts/p.sh --strict", True),
        ("bash ./scripts/p.sh", "echo mine", False),
        ("bash ./scripts/p.sh", "bash ./tools/mine.sh", False),
        ("echo p-inline", "echo p-inline --strict", True),
        ("echo hi", "echo hint", False),  # a token prefix, never a raw substring
        ("echo p-inline", "printf p-inline", False),  # another leading token: the user's
    ],
)
def test_one_provenance_rule_decides_an_edited_copy(record: str, entry: str, edited: bool) -> None:
    """S27 (QL): audit and the uninstall refusal share edited_copy_of; an entry is an
    edited copy only if it still runs a path the record ran, or, for an inline record,
    keeps the record's shell tokens as a prefix."""
    from apm_cli.integration.hook_shared_scope import edited_copy_of

    def slot(command: str) -> dict:
        return {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}

    assert edited_copy_of("PreToolUse", slot(entry), slot(record)) is edited
    assert not edited_copy_of("PreToolUse", {**slot(entry), "matcher": "Edit"}, slot(record))


@pytest.mark.parametrize(
    ("command", "claimed"),
    [
        ("/bin/bash .claude/hooks/pkga/a.sh --edited", True),  # the record's script: APM's
        ("/bin/bash ~/my-hook.sh", False),  # only the interpreter path is shared
        ("/usr/bin/env bash ~/my-hook.sh", False),  # a launcher is anyone's too
    ],
    ids=["edited", "user-script-same-interpreter", "user-script-env"],
)
def test_an_interpreter_path_alone_is_no_provenance(tmp_path, command: str, claimed: bool) -> None:
    """N1 (#5717 review): a sidecar row running '/bin/bash <script>' never claims a user's
    entry that merely runs the same interpreter path; only the script operand counts."""
    from apm_cli.integration.hook_shared_scope import edited_owned_entry_pointers

    record = {
        "_apm_source": "pkga",
        "hooks": [{"type": "command", "command": "/bin/bash .claude/hooks/pkga/a.sh"}],
    }
    config = tmp_path / ".claude" / "settings.json"
    config.parent.mkdir(parents=True)
    entry = {"hooks": [{"type": "command", "command": command}]}
    config.write_text(json.dumps({"hooks": {"Stop": [entry]}}), encoding="utf-8")
    (config.parent / "apm-hooks.json").write_text(json.dumps({"Stop": [record]}), encoding="utf-8")

    pointers = edited_owned_entry_pointers(config, "hooks")

    assert pointers == ({"/hooks/Stop/0"} if claimed else frozenset())


@pytest.mark.parametrize(
    ("recorded", "edited", "claimed"),
    [
        # Claude -g renders a portable $HOME path; an edit may keep it or spell it out.
        ("bash $HOME/.claude/hooks/pkga/a.sh", "/bin/bash $HOME/.claude/hooks/pkga/a.sh -x", True),
        ("bash $HOME/.claude/hooks/pkga/a.sh", "/bin/bash {home}/.claude/hooks/pkga/a.sh -x", True),
        ("bash $HOME/.claude/hooks/pkga/a.sh", "bash ~/.claude/hooks/pkga/a.sh -x", True),
        # Cursor -g renders an absolute path.
        ("bash {home}/.cursor/hooks/pkga/a.sh", "/bin/bash ~/.cursor/hooks/pkga/a.sh -x", True),
        ("bash {home}/.cursor/hooks/pkga/a.sh", "/bin/bash $HOME/.cursor/hooks/pkga/a.sh", True),
        # A user's own script beside it is never APM's, at either target.
        ("bash $HOME/.claude/hooks/pkga/a.sh", "/bin/bash ~/my-hook.sh", False),
        ("bash {home}/.cursor/hooks/pkga/a.sh", "/bin/bash ~/my-hook.sh", False),
        # A Windows command spells the same script with backslashes (#5699, Windows CG).
        (
            "bash C:/Users/me/.claude/hooks/pkga/a.sh",
            "bash C:\\Users\\me\\.claude\\hooks\\pkga\\a.sh -x",
            True,
        ),
    ],
    ids=[
        "claude-home-var",
        "claude-absolute",
        "claude-tilde",
        "cursor-tilde",
        "cursor-home-var",
        "claude-user-script",
        "cursor-user-script",
        "windows-backslashes",
    ],
)
def test_a_user_scope_script_is_the_same_script_however_home_is_spelled(
    tmp_path, recorded: str, edited: str, claimed: bool
) -> None:
    """N1 at -g (#5717 RT): the script operand resolves like R135 ($HOME and ~ expanded,
    realpath'd), so an edited -g entry running p's deployed script is still p's in the
    one provenance owner audit and the uninstall refusal share; a user's own script is not."""
    from pathlib import Path

    from apm_cli.integration.hook_shared_scope import edited_copy_of

    home = str(Path.home())
    record = {
        "_apm_source": "pkga",
        "hooks": [{"type": "command", "command": recorded.format(home=home)}],
    }
    entry = {"hooks": [{"type": "command", "command": edited.format(home=home)}]}

    assert edited_copy_of("Stop", entry, record) is claimed
