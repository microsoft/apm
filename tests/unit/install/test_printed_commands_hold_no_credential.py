"""#7891: printed commands and the install record never repeat a credential.

A package argument can carry one (URL userinfo, a query value). The install record
(``install-snapshots``) keeps ``<your-package>`` in its place, a record written before
the fix is rewritten when it is first read, and every printed retry names the
placeholder, which ``apm install`` refuses before any write.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from apm_cli.install.manifest_journal import (
    ManifestJournal,
    replay_abandoned_manifest,
    shell_words,
)
from apm_cli.utils.credential_rendering import UNPRINTED_PACKAGE

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-auth.credentials_isolated"),
]

_SECRET = "FAKE0secret"
_WORDS = [
    f"https://x-access-token:{_SECRET}@github.com/o/r",
    f"https://github.com/o/r.git?token={_SECRET}",
]
_TOKEN_SHAPED = "ghp_" + "A" * 36  # built here: no credential-shaped literal in the source
# Each word and the credential it carries; the last two each meet one redaction rule only.
_CASES = [
    (_WORDS[0], _SECRET),
    (_WORDS[1], _SECRET),
    (f"git:{_SECRET}@github.com:o/r", _SECRET),
    (f"o/r#{_TOKEN_SHAPED}", _TOKEN_SHAPED),
    ("https://user:FAKE0pass@github.com/owner/repo", "FAKE0pass"),
    (f"https://{_TOKEN_SHAPED}@github.com/owner/repo", _TOKEN_SHAPED),
    (f"https://github.com/owner/repo.git?sig={_SECRET}", _SECRET),  # any query value
]
# Userinfo without a password, long or token-shaped user: printed and recorded as typed.
_AS_TYPED = [
    "ssh://git@github.com/owner/repo.git",
    "ssh://git@corp.ghe.com:2222/owner/repo",
    "https://user@github.com/owner/repo",
]
_PRIOR = b"name: proj\nversion: 1.0.0\n"
_ADDED = _PRIOR + b"dependencies:\n  apm: [o/r]\n"


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    root = tmp_path / "project"
    root.mkdir()
    (root / "apm.yml").write_bytes(_PRIOR)
    return root


def _killed_add(workspace: Path, packages: list[str]) -> ManifestJournal:
    """The record a process killed after it wrote apm.yml leaves behind."""
    journal = ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, packages)
    journal.expect(_ADDED.decode())
    (workspace / "apm.yml").write_bytes(_ADDED)
    return journal


def _said(logger: MagicMock) -> str:
    return "\n".join(str(arg) for call in logger.mock_calls for arg in call.args)


@pytest.mark.parametrize(
    ("word", "secret"),
    _CASES,
    ids=["userinfo", "query", "scp", "shape", "password", "token-user", "any-query"],
)
def test_the_record_and_its_advice_never_hold_the_credential(
    workspace: Path, word: str, secret: str
) -> None:
    journal = _killed_add(workspace, [word, "./x"])

    assert secret.encode() not in journal.path.read_bytes()
    logger = MagicMock()
    replay_abandoned_manifest(workspace, logger, workspace / "apm.yml")

    said = _said(logger)
    assert secret not in said, said
    assert said.isascii(), said
    assert f"apm install {shell_words([UNPRINTED_PACKAGE, './x'])}" in said, said
    assert "Type the package you gave in place of <your-package>" in said, said
    assert (workspace / "apm.yml").read_bytes() == _PRIOR


def test_a_record_written_before_the_fix_is_rewritten_on_first_read(workspace: Path) -> None:
    """REWRITE, not remove: the record still restores apm.yml; its bytes lose the credential."""
    journal = _killed_add(workspace, ["./x"])
    record = json.loads(journal.path.read_text(encoding="utf-8"))
    record["packages"] = [_WORDS[0], "./x"]  # as a record from v1.0.1 keeps it
    journal.path.write_text(json.dumps(record), encoding="utf-8")
    from apm_cli.install.manifest_journal import _load  # every reader's one entry

    assert _load(journal.path, workspace)["packages"] == ["<your-package>", "./x"]

    kept = journal.path.read_bytes()
    assert _SECRET.encode() not in kept
    assert json.loads(kept)["packages"] == ["<your-package>", "./x"]
    logger = MagicMock()
    replay_abandoned_manifest(workspace, logger, workspace / "apm.yml")
    assert _SECRET not in _said(logger)
    assert (workspace / "apm.yml").read_bytes() == _PRIOR


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_only_its_owner_can_read_the_record(workspace: Path) -> None:
    journal = _killed_add(workspace, [_WORDS[0]])

    assert stat.S_IMODE(journal.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(journal.path.parent.stat().st_mode) == 0o700


def test_the_uninstall_retry_names_the_placeholder(tmp_path: Path) -> None:
    from apm_cli.commands.uninstall.recorded_targets import refuse_refused_hook_cleanup

    (tmp_path / "apm.yml").write_text("dependencies: [\n", encoding="utf-8")
    logger = MagicMock()

    with pytest.raises(SystemExit):
        refuse_refused_hook_cleanup(
            tmp_path,
            tmp_path / "apm.yml",
            MagicMock(),
            {"o/r"},
            logger,
            user_scope=True,
            packages=[_WORDS[0]],
        )

    said = _said(logger)
    assert _SECRET not in said, said
    assert f"apm uninstall -g {shell_words([UNPRINTED_PACKAGE])}" in said, said


def _home_bytes() -> bytes:
    """Every file under APM home, but the record's owner lock, which this process holds
    locked (Windows refuses to read a locked range); it holds no record content."""
    home, read = Path(os.environ["APM_HOME"]), []
    for path in sorted(home.rglob("*")):
        if path.is_file():
            try:
                read.append(path.read_bytes())
            except PermissionError:
                assert path.name.endswith(".owner"), path
    return b"".join(read)


@pytest.mark.parametrize("written", ["now", "before-the-fix"])
def test_no_file_apm_home_keeps_for_a_crashed_install_holds_the_credential(
    workspace: Path, written: str
) -> None:
    """Every file under APM home a killed install leaves, before and after its first read."""
    from apm_cli.install.manifest_journal import _load

    journal = _killed_add(workspace, [_WORDS[0]])
    if written == "before-the-fix":
        record = json.loads(journal.path.read_text(encoding="utf-8"))
        record["packages"] = [_WORDS[0]]
        journal.path.write_text(json.dumps(record), encoding="utf-8")
    else:
        assert _SECRET.encode() not in _home_bytes()

    _load(journal.path, workspace)

    assert journal.path.is_file()
    assert _SECRET.encode() not in _home_bytes()


@pytest.mark.parametrize("word", _AS_TYPED, ids=["ssh-git", "ssh-port", "https-user"])
def test_a_user_name_alone_is_recorded_and_printed_as_typed(workspace: Path, word: str) -> None:
    journal = _killed_add(workspace, [word])

    assert json.loads(journal.path.read_text(encoding="utf-8"))["packages"] == [word]
    logger = MagicMock()
    replay_abandoned_manifest(workspace, logger, workspace / "apm.yml")
    said = _said(logger)
    assert f"apm install {shell_words([word])}" in said, said
    assert "<your-package>" not in said, said


def _old_record(workspace: Path) -> ManifestJournal:
    """A record as an earlier version left it: the package argument kept as typed."""
    journal = _killed_add(workspace, ["./x"])
    record = json.loads(journal.path.read_text(encoding="utf-8"))
    record["packages"] = [_WORDS[0]]
    journal.path.write_text(json.dumps(record), encoding="utf-8")
    return journal


def test_an_old_record_it_cannot_rewrite_is_removed(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tempfile

    from apm_cli.install.manifest_journal import _load

    journal = _old_record(workspace)

    def refused(*_args: object, **_kwargs: object) -> None:
        raise PermissionError(13, "read-only", str(journal.path.parent))

    with monkeypatch.context() as patched:
        patched.setattr(tempfile, "mkstemp", refused)  # the rewrite cannot write
        assert _load(journal.path, workspace)["packages"] == ["<your-package>"]

    assert not journal.path.exists()
    assert _SECRET.encode() not in _home_bytes()


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="needs POSIX modes a non-root user obeys"
)
def test_an_old_record_it_can_neither_rewrite_nor_remove_is_named_once(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from apm_cli.install.manifest_journal import _load

    journal = _old_record(workspace)
    store = journal.path.parent
    store.chmod(0o500)  # read-only: no rewrite, no removal
    try:
        for _ in range(2):  # every reader of one command, named once
            assert _load(journal.path, workspace)["packages"] == ["<your-package>"]
    finally:
        store.chmod(0o700)

    said = " ".join(capsys.readouterr().out.split())
    assert said.count(f"Could not rewrite or remove {journal.path}") == 1, said
    assert "Delete it." in said, said
    assert _SECRET not in said, said
