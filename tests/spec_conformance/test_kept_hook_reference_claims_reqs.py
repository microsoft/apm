"""A kept merged hook entry claims the script it runs in every #7711 spelling.

req-lk-024: "a file such a kept configuration still references counts as
claimed". Under a spaced HOME, APM writes a user-scope hook path as one
POSIX shell word: ``"$HOME"/...`` for a home-anchored target, or an escaped
absolute path. An entry the user edited is kept, so the script it runs must
stay claimed in either spelling. The oracle drives the claim owner
(``hook_merge_keeps.kept_script_claims``) directly.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from apm_cli.install.phases.cleanup import _held_scripts, unclaimed_orphan_files
from apm_cli.integration.cleanup import DeploymentEvidence, remove_stale_deployed_files
from apm_cli.integration.hook_command_paths import posix_shell_word
from apm_cli.integration.hook_integrator import HookIntegrator
from apm_cli.integration.hook_merge_keeps import kept_script_claims, name_former_twins
from apm_cli.integration.targets import KNOWN_TARGETS, posix_shell_words
from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.utils.diagnostics import DiagnosticCollector
from tests.spec_conformance._helpers import assert_spec_contains

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]

_SCRIPT = ".claude/hooks/p/scripts/start.sh"


@pytest.mark.req("req-lk-024")
def test_spec_names_a_referenced_file_as_claimed() -> None:
    assert_spec_contains("such a kept configuration still references counts as claimed")


@pytest.mark.req("req-lk-024")
@pytest.mark.skipif(sys.platform == "win32", reason="the POSIX shell spellings of #7711")
@pytest.mark.parametrize("spelling", ["home-anchored", "escaped-absolute"])
@pytest.mark.parametrize(
    "suffix",
    [
        " --edited",
        " # user's hook",
        " 'unbalanced",  # no reading parses: the script stays (fail safe)
    ],
    ids=["argument", "comment-with-apostrophe", "unbalanced-quote"],
)
def test_an_edited_entry_under_a_spaced_home_keeps_its_script_claimed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str, suffix: str
) -> None:
    home = tmp_path / "John Doe"
    monkeypatch.setenv("HOME", str(home))
    target = KNOWN_TARGETS["claude"].for_scope(user_scope=True)
    script = home / _SCRIPT
    script.parent.mkdir(parents=True)
    script.write_text("echo ran\n", encoding="utf-8")
    prefix = '"$HOME"' if spelling == "home-anchored" else posix_shell_word(str(home))
    edited = {"hooks": [{"type": "command", "command": f"{prefix}/{_SCRIPT}{suffix}"}]}
    (home / ".claude" / "settings.json").write_text(
        json.dumps({"hooks": {"SessionStart": [edited]}}), encoding="utf-8"
    )

    held = kept_script_claims(home, target, "p", {"p"}, {_SCRIPT})

    assert held.target_paths == [script]
    _clean_up_unless_claimed(home)
    assert script.read_bytes() == b"echo ran\n"


@pytest.mark.req("req-lk-024")
@pytest.mark.skipif(sys.platform == "win32", reason="the POSIX shell spellings of #7711")
def test_a_hash_inside_a_word_is_not_a_comment_when_a_later_comment_holds_a_quote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a ``#`` starting a word starts a comment: the script after ``a#b`` is still run."""
    home = tmp_path / "John Doe"
    monkeypatch.setenv("HOME", str(home))
    target = KNOWN_TARGETS["claude"].for_scope(user_scope=True)
    script = home / _SCRIPT
    script.parent.mkdir(parents=True)
    script.write_text("echo ran\n", encoding="utf-8")
    command = f'env TAG=a#b "$HOME"/{_SCRIPT} # user\'s hook'
    edited = {"hooks": [{"type": "command", "command": command}]}
    (home / ".claude" / "settings.json").write_text(
        json.dumps({"hooks": {"SessionStart": [edited]}}), encoding="utf-8"
    )

    held = kept_script_claims(home, target, "p", {"p"}, {_SCRIPT})

    assert posix_shell_words(command) == f"env TAG=a#b $HOME/{_SCRIPT}"
    assert held.target_paths == [script]
    _clean_up_unless_claimed(home)
    assert script.read_bytes() == b"echo ran\n"


def _clean_up_unless_claimed(home: Path) -> None:
    """Remove the package's deployed script through install's orphan cleanup: the phase's
    own claim (``_held_scripts``) and filter (``unclaimed_orphan_files``), then the removal
    owner. A receipt authorizes the deletion, so only the claim keeps the script."""
    script = home / _SCRIPT
    target = KNOWN_TARGETS["claude"].for_scope(user_scope=True)
    evidence = DeploymentEvidence(
        deploy_root=home,
        receipts={script.resolve().as_posix(): compute_file_hash(script)},
        render=lambda _owner: None,
        kept=(),
        user_scope=True,
    )
    held = _held_scripts(home, [target], "p", "p", {_SCRIPT})
    remove_stale_deployed_files(
        unclaimed_orphan_files([_SCRIPT], held),
        home,
        dep_key="p",
        targets=None,
        diagnostics=DiagnosticCollector(),
        evidence=evidence,
        failed_path_retained=False,
        user_scope=True,
    )


def _held_by(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path, command: str):
    """The claim owner's verdict for one kept *command* under *home*: (held, script)."""
    monkeypatch.setenv("HOME", str(home))
    target = KNOWN_TARGETS["claude"].for_scope(user_scope=True)
    script = home / _SCRIPT
    script.parent.mkdir(parents=True)
    script.write_text("echo ran\n", encoding="utf-8")
    edited = {"hooks": [{"type": "command", "command": command}]}
    (home / ".claude" / "settings.json").write_text(
        json.dumps({"hooks": {"SessionStart": [edited]}}), encoding="utf-8"
    )
    return kept_script_claims(home, target, "p", {"p"}, {_SCRIPT}), script


@pytest.mark.req("req-lk-024")
@pytest.mark.skipif(sys.platform == "win32", reason="the POSIX shell spellings of #7711")
@pytest.mark.parametrize("spelling", ["home-anchored", "escaped-absolute"])
@pytest.mark.parametrize(
    "compound",
    [
        "true&&{}",
        "false||{}",
        "true;{}",
        "true|{}",
        "{}&&true",
        "{}||true",
        "{};true",
        "{}|cat",
        "true&&{} 'unbalanced",  # no reading parses: the script stays (fail safe)
    ],
    ids=[
        "and-before",
        "or-before",
        "semicolon-before",
        "pipe-before",
        "and-after",
        "or-after",
        "semicolon-after",
        "pipe-after",
        "unbalanced",
    ],
)
def test_an_operator_glued_to_the_script_path_still_claims_the_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str, compound: str
) -> None:
    """``true&&"$HOME"/...`` runs the script: the operator is its own shell word, so the
    kept entry claims it and cleanup never deletes a script a kept entry runs."""
    home = tmp_path / "John Doe"
    prefix = '"$HOME"' if spelling == "home-anchored" else posix_shell_word(str(home))

    held, script = _held_by(tmp_path, monkeypatch, home, compound.format(f"{prefix}/{_SCRIPT}"))

    assert held.target_paths == [script]
    _clean_up_unless_claimed(home)
    assert script.read_bytes() == b"echo ran\n"


@pytest.mark.req("req-lk-024")
@pytest.mark.skipif(sys.platform == "win32", reason="the POSIX shell spellings of #7711")
@pytest.mark.parametrize("spelling", ["quoted-absolute", "escaped-absolute"])
def test_operators_inside_a_quoted_or_escaped_path_stay_one_word_and_claim_the_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
) -> None:
    """Control: ``&&``, ``||``, ``;`` and ``|`` inside a home path split nothing."""
    home = tmp_path / "J&&D||e;x|y"
    word = f'"{home}/{_SCRIPT}"' if spelling == "quoted-absolute" else posix_shell_word(str(home))
    command = (word if spelling == "quoted-absolute" else f"{word}/{_SCRIPT}") + "&&true"

    held, script = _held_by(tmp_path, monkeypatch, home, command)

    assert posix_shell_words(command) == f"{home}/{_SCRIPT} && true"
    assert held.target_paths == [script]
    _clean_up_unless_claimed(home)
    assert script.read_bytes() == b"echo ran\n"


@pytest.mark.req("req-lk-024")
@pytest.mark.skipif(sys.platform == "win32", reason="the POSIX shell spellings of #7711")
@pytest.mark.parametrize("name", ["John $Doe", "John `Doe`"], ids=["dollar", "backtick"])
def test_a_double_quoted_path_reads_without_the_backslash_before_a_dollar_or_backtick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Inside double quotes APM writes ``\\$`` and ``\\```; the shell drops that backslash,
    so the edited entry still runs the script and must claim it."""
    home = tmp_path / name
    command = f'"{posix_shell_word(f"{home}/{_SCRIPT}", quote=chr(34))}" --edited'

    held, script = _held_by(tmp_path, monkeypatch, home, command)

    assert posix_shell_words(command) == f"{home}/{_SCRIPT} --edited"
    assert held.target_paths == [script]
    _clean_up_unless_claimed(home)
    assert script.read_bytes() == b"echo ran\n"


@pytest.mark.req("req-lk-024")
@pytest.mark.parametrize(
    ("name", "spelled"),
    [("a b.sh", "a\\ b.sh"), ("a#b.sh", "a\\#b.sh"), ("a!{1}.sh", "a\\!\\{1\\}.sh")],
    ids=["space", "hash", "braces"],
)
def test_uninstall_keeps_the_script_a_users_copy_names_with_an_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, spelled: str
) -> None:
    """#7689: a user's own copy of APM's entry stays at uninstall. A shell reads ``a\\ b.sh`` as
    ``a b.sh``, so that script stays deployed; the package's other one is removed."""
    for variable in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(variable, str(tmp_path))
    folder = tmp_path / ".claude/hooks/p/scripts"
    folder.mkdir(parents=True)
    copy = {"type": "command", "command": f"bash $HOME/.claude/hooks/p/scripts/{spelled}"}
    (tmp_path / ".claude/settings.json").write_text(
        json.dumps({"hooks": {"Stop": [{"hooks": [copy]}]}}), encoding="utf-8"
    )
    receipts = {}
    for script in (folder / name, folder / "spare.sh"):
        script.write_text("echo ran\n", encoding="utf-8")
        receipts[script.resolve().as_posix()] = compute_file_hash(script)
    removed = {script.relative_to(tmp_path).as_posix() for script in folder.iterdir()}
    target = KNOWN_TARGETS["claude"].for_scope(user_scope=True)
    evidence = DeploymentEvidence(
        deploy_root=tmp_path,
        receipts=receipts,
        render=lambda _owner: None,
        kept=(),
        user_scope=True,
    )

    removed -= name_former_twins(tmp_path, [target], removed, None)
    HookIntegrator().sync_integration(
        None, tmp_path, managed_files=removed, targets=[target], evidence=evidence
    )

    assert [script.name for script in tmp_path.rglob("*.sh")] == [name]
