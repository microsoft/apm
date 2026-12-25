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
)
from apm_cli.utils.credential_rendering import UNPRINTED_PACKAGE, recorded_package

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
    (f"longuser{_SECRET}@github.com:owner/repo", f"longuser{_SECRET}"),  # scp, 16+ user
    (f"https://github.com/owner/repo%3Fsig%3D{_SECRET}", _SECRET),  # an encoded "?"
    (f"owner/repo%23sig%3D{_SECRET}", _SECRET),  # an encoded "#"
    (f"git:{_SECRET}@github.com:owner/repo/docs/https://example.test/x", _SECRET),  # later ://
    (f"owner/repo#release_{_TOKEN_SHAPED}", _TOKEN_SHAPED),  # a token inside a ref
    (f"owner/repo/skills/deploy_{_TOKEN_SHAPED}", _TOKEN_SHAPED),  # inside a path segment
    ("https://user:FAKE0 x@github.com/owner/repo", "FAKE0 x"),  # a short spaced password
    ("git:FAKE0 x@github.com:owner/repo", "FAKE0 x"),  # scheme-less, short and spaced
    (f"owner/repo/token={_SECRET}", _SECRET),  # a credential keyword outside a query
    (f"owner/repo#release{_TOKEN_SHAPED}", _TOKEN_SHAPED),  # right after a letter
    (f"owner/repo#v2{_TOKEN_SHAPED}", _TOKEN_SHAPED),  # right after a digit
    ("https://user:FAKE0/x@github.com/owner/repo", "FAKE0/x"),  # a slash in the password
    ("https://user:FAKE0 /x@github.com/owner/repo", "FAKE0 /x"),  # a space, then a slash
    ("git:FAKE0/x@github.com:owner/repo", "FAKE0/x"),  # a slash, scheme-less
    (" https://user:FAKE0/x@github.com/owner/repo", "FAKE0/x"),  # a leading space
    ("owner/repo/password=FAK", "FAK"),  # a short value after a credential keyword
    ("owner/repo/token:FAK", "FAK"),  # the same with ":"
    ("owner/repo/password=/Q9", "password=/Q9"),  # a short value that starts with "/"
    ("%20https://user:FAKE0/x@github.com/owner/repo", "FAKE0/x"),  # an encoded leading space
    ("//user:FAK/x@github.com/owner/repo", "FAK/x"),  # scheme-relative, a slash in the password
]
# Userinfo without a password, long or token-shaped user: printed and recorded as typed.
_AS_TYPED = [
    "ssh://git@github.com/owner/repo.git",
    "ssh://git@corp.ghe.com:2222/owner/repo",
    "https://user@github.com/owner/repo",
    "git@github.com:owner/repo",
    "./pkgs/a@b/c",  # an ordinary path holding an "@"
]
# Literal steps for the shell that runs them: cmd.exe double-quotes a word holding <, > or
# @; a POSIX shell single-quotes <your-package> and leaves a URL-safe word bare.
_NT = os.name == "nt"
_PLACEHOLDER = '"<your-package>"' if _NT else "'<your-package>'"
_PRIOR = b"name: proj\nversion: 1.0.0\n"
_ADDED = _PRIOR + b"dependencies:\n  apm: [o/r]\n"


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    root = tmp_path / "project"
    root.mkdir()
    (root / "apm.yml").write_bytes(_PRIOR)
    return root


def _killed_add(
    workspace: Path, packages: list[str], options: tuple[list[str], list[str]] = ([], [])
) -> ManifestJournal:
    """The record a process killed after it wrote apm.yml leaves behind."""
    journal = ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, packages, options)
    journal.expect(_ADDED.decode())
    (workspace / "apm.yml").write_bytes(_ADDED)
    return journal


def _said(logger: MagicMock) -> str:
    return "\n".join(str(arg) for call in logger.mock_calls for arg in call.args)


@pytest.mark.parametrize(
    ("word", "secret"),
    _CASES,
    ids=[
        "userinfo",
        "query",
        "scp",
        "shape",
        "password",
        "token-user",
        "any-query",
        "scp-long-user",
        "encoded-query",
        "encoded-fragment",
        "later-scheme",
        "token-in-ref",
        "token-in-segment",
        "spaced-password",
        "spaced-scheme-less-password",
        "keyword-in-path",
        "token-after-a-letter",
        "token-after-a-digit",
        "slash-in-password",
        "spaced-slash-in-password",
        "slash-in-scheme-less-password",
        "leading-space",
        "short-password-in-path",
        "short-token-in-path",
        "slash-value-in-path",
        "encoded-leading-space",
        "scheme-relative-slash-in-password",
    ],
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
    assert f"apm install {_PLACEHOLDER} ./x" in said, said
    assert "Type the package you gave in place of <your-package>" in said, said
    assert (workspace / "apm.yml").read_bytes() == _PRIOR


def test_a_read_redacts_an_old_record_in_memory_and_writes_nothing(workspace: Path) -> None:
    """Every read (the unfinished-install gate, audit) sees <your-package> and leaves the
    record byte for byte: only the locked replay changes it (5049167851)."""
    from apm_cli.install.manifest_journal import _load

    journal = _old_record(workspace, [_WORDS[0], "./x"])
    before = journal.path.read_bytes()

    assert _load(journal.path, workspace)["packages"] == ["<your-package>", "./x"]

    assert journal.path.read_bytes() == before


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
    assert f"apm uninstall -g {_PLACEHOLDER}" in said, said
    assert "Type the package you gave in place of <your-package>" in said, said  # 5049858627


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
    """Every file under APM home a killed install leaves: a new record never holds it; an
    old one stops holding it once the next install replays it."""
    if written == "before-the-fix":
        journal = _old_record(workspace, [_WORDS[0]])
    else:
        journal = _killed_add(workspace, [_WORDS[0]])
        assert _SECRET.encode() not in _home_bytes()

    replay_abandoned_manifest(workspace, MagicMock(), workspace / "apm.yml")

    assert not journal.path.exists()  # the replay retired it
    assert _SECRET.encode() not in _home_bytes()


@pytest.mark.parametrize(
    "word", _AS_TYPED, ids=["ssh-git", "ssh-port", "https-user", "scp-git", "path-with-at"]
)
def test_a_user_name_alone_is_recorded_and_printed_as_typed(workspace: Path, word: str) -> None:
    journal = _killed_add(workspace, [word])

    assert json.loads(journal.path.read_text(encoding="utf-8"))["packages"] == [word]
    logger = MagicMock()
    replay_abandoned_manifest(workspace, logger, workspace / "apm.yml")
    said = _said(logger)
    typed = f'"{word}"' if _NT else word  # "@" is special to cmd.exe, safe to POSIX
    assert f"apm install {typed}" in said, said
    assert "<your-package>" not in said, said


@pytest.mark.parametrize(
    "word",
    [
        "C:\\pkgs\\a@b\\c",
        "C:/pkgs/a@b",
        "owner/repo/tokenizer",
        "acme/password-manager",
        "//github.com/owner/repo",
        "//intranet/owner/repo@v1",
        "https://intranet/owner/repo@v1",
    ],
    ids=[
        "backslash-drive",
        "slash-drive",
        "keyword-prefix",
        "keyword-name",
        "scheme-relative",
        "scheme-relative-path-at",
        "https-path-at",
    ],
)
def test_a_word_that_only_looks_like_a_credential_is_recorded_and_printed_as_typed(
    workspace: Path, word: str
) -> None:
    """A word that holds no credential is recorded and printed as typed; redacting it would
    print a command that installs something else. 5054533178 (QL): a Windows drive path is a
    local path, never user:password@host. 5054670890: only a credential keyword with ":" or
    "=" and a value is held back, never a package name that merely holds the keyword."""
    from apm_cli.install.manifest_journal import shell_words

    journal = _killed_add(workspace, [word])

    assert json.loads(journal.path.read_text(encoding="utf-8"))["packages"] == [word]
    logger = MagicMock()
    replay_abandoned_manifest(workspace, logger, workspace / "apm.yml")
    said = _said(logger)
    assert f"apm install {shell_words([word])}" in said, said
    assert "<your-package>" not in said, said


_LONG_USER = "AbCdEfGhIjKlMnOpQrSt"


@pytest.mark.parametrize(
    ("rest", "held"),
    [
        (f"{_LONG_USER}@gitlab.example/o/r", True),
        ("user:FAKE0secret@github.com/o/r", True),
        ("intranet/owner/repo@v1", False),
        (f"{_LONG_USER}/uv@github.com/o/r", True),
        ("user:FAK/x@github.com/o/r", True),
        ("FAKE0usr/x@github.com/o/r", False),
    ],
    ids=[
        "long-user",
        "user-secret",
        "host-path-at-ref",
        "long-user-slash",
        "user-secret-slash",
        "short-user-slash",
    ],
)
def test_both_url_spellings_get_one_verdict(rest: str, held: bool) -> None:
    """5055803632: a word is judged alike as "https://..." and as scheme-relative "//...".
    A long or token-shaped user and a "user:secret" are held back, cut short by a "/" too;
    a "host/path@ref" and a user name alone are kept as typed."""
    verdicts = {
        spelling: recorded_package(spelling + rest) == UNPRINTED_PACKAGE
        for spelling in ("https://", "//")
    }

    assert verdicts == {"https://": held, "//": held}


def _old_record(workspace: Path, packages: list[str] | None = None) -> ManifestJournal:
    """A record as an earlier version left it: the package arguments kept as typed."""
    journal = _killed_add(workspace, ["./x"])
    record = json.loads(journal.path.read_text(encoding="utf-8"))
    record["packages"] = packages or [_WORDS[0]]
    journal.path.write_text(json.dumps(record), encoding="utf-8")
    from apm_cli.install.locking import release_record_owner

    release_record_owner(journal.path)  # its install died: no live owner
    return journal


def test_a_record_the_replay_refuses_is_kept_byte_for_byte(workspace: Path) -> None:
    """QL on 5049167851: the clean runs only after a replay that returns; a record it
    refuses (one naming another workspace) stays on disk as it was, for the user to
    resolve, credential and all."""
    from apm_cli.install.errors import InstallFailureAlreadyRendered

    journal = _old_record(workspace)
    record = json.loads(journal.path.read_text(encoding="utf-8"))
    record["workspace"] = str(workspace.parent / "elsewhere")
    journal.path.write_text(json.dumps(record), encoding="utf-8")
    before = journal.path.read_bytes()
    logger = MagicMock()

    with pytest.raises(InstallFailureAlreadyRendered):
        replay_abandoned_manifest(workspace, logger, workspace / "apm.yml")

    assert journal.path.read_bytes() == before
    assert _SECRET not in _said(logger)


def test_a_package_name_with_a_token_prefix_inside_a_word_is_printed_as_typed(
    workspace: Path,
) -> None:
    """5053946155: only a whole token body after a letter is held back; a name that merely
    holds the prefix inside a word is recorded and printed as typed."""
    word = "acme/laughs_and_tears_collection_v2"
    journal = _killed_add(workspace, [word])

    assert json.loads(journal.path.read_text(encoding="utf-8"))["packages"] == [word]
    logger = MagicMock()
    replay_abandoned_manifest(workspace, logger, workspace / "apm.yml")
    said = _said(logger)
    assert f"apm install {word}" in said, said
    assert "<your-package>" not in said, said


def test_an_option_value_a_windows_shell_would_expand_prints_as_that_option_value(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5053946208: on Windows a --root value a shell would expand inside double quotes
    prints as <your --root value> with what to type there, never as <your-package>; the
    package after it still prints as typed."""
    from types import SimpleNamespace

    monkeypatch.setattr("apm_cli.utils.credential_rendering.os", SimpleNamespace(name="nt"))
    _killed_add(workspace, ["acme/pkg"], (["--root", "C:\\work\\$HOME"], []))
    logger = MagicMock()

    replay_abandoned_manifest(workspace, logger, workspace / "apm.yml")

    said = _said(logger)
    assert 'apm install --root "<your --root value>" acme/pkg' in said, said
    assert "Type the --root value you gave in place of <your --root value>." in said, said
    assert "<your-package>" not in said, said
    assert (workspace / "apm.yml").read_bytes() == _PRIOR


def test_the_unfinished_install_advice_says_what_to_type_for_the_placeholder(
    workspace: Path,
) -> None:
    """5053882746: the advice that stops a reader (the unfinished-install gate, apm audit)
    names <your-package> and what to type there, as the replay does; it writes nothing."""
    from apm_cli.install.manifest_journal import unfinished_manifest_advice

    journal = _killed_add(workspace, [_WORDS[0], "./x"])
    before = journal.path.read_bytes()

    advice = unfinished_manifest_advice(workspace, cwd=workspace)

    assert advice is not None
    assert _SECRET not in advice, advice
    assert f"apm install {_PLACEHOLDER} ./x" in advice, advice
    assert "Type the package you gave in place of <your-package>." in advice, advice
    assert journal.path.read_bytes() == before


def test_the_rolled_back_install_says_what_to_type_for_the_placeholder(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An apm.yml edited while the install ran stops it; the 'Run ... again' step names
    <your-package> and what to type there, and the user's file is kept."""
    from apm_cli.install.errors import InstallFailureAlreadyRendered
    from apm_cli.install.manifest_journal import publish_staged_manifest

    manifest = workspace / "apm.yml"
    journal = ManifestJournal(manifest, workspace, _PRIOR, [_WORDS[0]])
    journal.publish(_PRIOR.decode() + "dependencies:\n  apm: [o/r]\n")
    manifest.write_bytes(b"name: proj\nversion: 2.0.0\n")

    with pytest.raises(InstallFailureAlreadyRendered):
        publish_staged_manifest(journal)

    output = " ".join(capsys.readouterr().err.split())
    assert _SECRET not in output, output
    assert f"apm install {_PLACEHOLDER}" in output, output
    assert "Type the package you gave in place of <your-package>." in output, output
    assert manifest.read_bytes() == b"name: proj\nversion: 2.0.0\n"


def test_a_pending_record_names_a_root_a_windows_shell_would_expand_as_that_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5053882724: on Windows the pending-record step prints a --root a shell would expand
    as <your --root value> with what to type there, never as <path> or <your-package>;
    the record stays for its own source."""
    from types import SimpleNamespace

    from apm_cli.install.errors import InstallFailureAlreadyRendered

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("apm_cli.utils.credential_rendering.os", SimpleNamespace(name="nt"))
    source, deploy = tmp_path / "source-a", tmp_path / "a$HOME"
    source.mkdir()
    deploy.mkdir()
    (source / "apm.yml").write_bytes(_PRIOR)
    journal = ManifestJournal(
        source / "apm.yml", deploy, _PRIOR, ["acme/pkg"], (["--root", str(deploy)], [])
    )
    journal.publish(_PRIOR.decode() + "dependencies:\n  apm: [acme/pkg]\n")
    logger = MagicMock()

    with pytest.raises(InstallFailureAlreadyRendered):
        replay_abandoned_manifest(deploy, logger, tmp_path / "source-b" / "apm.yml")

    message = logger.error.call_args.args[0]
    assert "then run 'apm install --root \"<your --root value>\"'" in message, message
    assert "Type the --root value you gave in place of <your --root value>." in message, message
    assert "<path>" not in message and "<your-package>" not in message, message
    assert journal.path.exists()
