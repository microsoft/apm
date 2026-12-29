"""A changed bundle's refusal names a step the reader can take (#7593)."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.commands.install import install
from apm_cli.core.remediation import bind_remedy_scope
from apm_cli.install.bundle_admission import (
    UNPRINTED_BUNDLE_PATH,
    declared_bundle_refusal,
    plugin_bundle_integrity,
    use_run_policy,
)
from apm_cli.install.errors import InstallFailureAlreadyRendered
from apm_cli.install.manifest_journal import shell_words
from apm_cli.install.root_redirect import install_root_redirect
from apm_cli.install.typed_options import NOT_REPEATED, REPEATED
from apm_cli.policy.explicit_source import UNPRINTED_POLICY_SOURCE, explicit_policy_scope
from apm_cli.utils.yaml_io import dump_yaml

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-remediation-advice", "P-LAW-outcome.printed_remedy_converges"),
]

_FRESH_COPY = "Delete this copy and get the bundle again from where you got it"


def _quoted(argument: str) -> str:
    """The printed install of *argument* in the quotes this platform's shells read."""
    if os.name == "nt":
        return f"'apm install \"{argument}\"'"
    return f"\"apm install '{argument}'\""


@pytest.fixture(autouse=True)
def _no_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)


def _changed_bundle(root: Path) -> Path:
    bundle = root / "demo"
    (bundle / "skills" / "hello").mkdir(parents=True)
    (bundle / "plugin.json").write_text('{"name": "demo", "version": "1.0.0"}', encoding="ascii")
    (bundle / "skills" / "hello" / "SKILL.md").write_text("edited\n", encoding="ascii")
    digest = hashlib.sha256(b"packed\n").hexdigest()
    lock = {"lockfile_version": "1", "pack": {"bundle_files": {"skills/hello/SKILL.md": digest}}}
    dump_yaml(lock, bundle / "apm.lock.yaml")
    return bundle


def _path_refusal(bundle: Path, argument: str, *typed: str) -> str:
    """The refusal of ``apm install <argument>`` with the *typed* options."""
    logger = MagicMock()
    check = plugin_bundle_integrity(detect_local_bundle(bundle), logger, bundle_arg=argument)
    command = install.make_context("install", [*typed, "--", argument])
    with command, pytest.raises(InstallFailureAlreadyRendered):
        check(False)
    (message,), _ = logger.refusal.call_args
    assert message.isascii()
    return message


def _project(root: Path, name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    root.mkdir()
    (root / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\n", encoding="ascii")
    monkeypatch.chdir(root)


@pytest.mark.parametrize(
    ("argument", "command"),
    [
        ("./demo", "'apm install ./demo'"),
        ("./my demo", _quoted("./my demo")),
        ("./{demo}", _quoted("./{demo}")),
        ("-demo.zip", "'apm install ./-demo.zip'"),
        ("./caf\u00e9", _quoted(UNPRINTED_BUNDLE_PATH)),
        ("./bundle?sig=FAKE0secret", _quoted(UNPRINTED_BUNDLE_PATH)),
    ],
    ids=["path", "space", "brace", "dash", "non-ascii", "query-credential"],
)
def test_a_consumer_is_told_to_get_a_fresh_copy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    argument: str,
    command: str,
) -> None:
    _project(tmp_path / "consumer", "consumer", monkeypatch)
    message = _path_refusal(_changed_bundle(tmp_path), argument)
    assert f"{_FRESH_COPY}, then run {command}" in message
    assert "apm pack" not in message
    assert "FAKE0secret" not in message  # 5049858513


@pytest.mark.parametrize(
    "typed",
    [
        ("--target", "claude"),
        ("--as", "team-hooks", "--legacy-skill-paths"),
        ("--no-policy", "--force", "--no-trust-bin"),
        ("--audit", "block"),
    ],
    ids=["target", "alias-and-layout", "flags", "audit"],
)
def test_the_step_repeats_the_typed_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, typed: tuple[str, ...]
) -> None:
    monkeypatch.chdir(tmp_path)
    bundle = _changed_bundle(tmp_path)
    assert f"run 'apm install ./demo {' '.join(typed)}' to" in _path_refusal(
        bundle, "./demo", "--verbose", *typed
    )


def test_every_install_option_is_repeated_or_left_out_for_a_reason() -> None:
    """A new option must be classified, so a retry cannot drop it unnoticed."""
    options = {param.name for param in install.params} - {"packages"}
    assert not set(REPEATED) & set(NOT_REPEATED)
    assert options == set(REPEATED) | set(NOT_REPEATED)


def test_an_option_that_cannot_be_printed_leaves_nothing_to_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    message = _path_refusal(_changed_bundle(tmp_path), "./demo", "--as", "caf\u00e9")
    words = shell_words([UNPRINTED_BUNDLE_PATH, "--as", "<your --as value>"])
    assert f"apm install {words}" in message
    assert "caf" not in message


def test_a_consumer_without_a_manifest_is_not_told_to_pack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert "apm pack" not in _path_refusal(_changed_bundle(tmp_path), "./demo")


def test_user_scope_names_the_user_scope_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import click

    monkeypatch.chdir(tmp_path)
    bundle = _changed_bundle(tmp_path)
    with click.Context(click.Command("install")):
        bind_remedy_scope(user_scope=True)
        message = _path_refusal(bundle, "./demo", "--as", "team")
    assert "'apm install -g ./demo --as team'" in message


@pytest.mark.parametrize("root", ["out", "my out"])
def test_the_step_keeps_the_deploy_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, root: str
) -> None:
    """Both routes name ``--root``: without it the retry deploys into the project."""
    monkeypatch.chdir(tmp_path)
    bundle = _changed_bundle(tmp_path)
    deploy_root = tmp_path / root
    with install_root_redirect(deploy_root):
        use_run_policy(lambda: None)
        declared = declared_bundle_refusal(bundle, warn=False)
        by_path = _path_refusal(bundle, "./demo", "--target", "claude")
    assert declared is not None
    named = f"apm install --root {shell_words([str(deploy_root.resolve())])}"
    assert f"{named} ./demo --target claude" in by_path
    assert re.search(rf"then run (['\"]){re.escape(named)}\1 to install", declared)


def test_a_deploy_root_does_not_decide_who_the_author_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``apm pack`` runs in the user's project, not in the ``--root`` directory."""
    bundle = _changed_bundle(tmp_path)
    _project(tmp_path / "other", "other", monkeypatch)
    _project(tmp_path / "source", "demo", monkeypatch)
    with install_root_redirect(tmp_path / "other"):
        assert "run 'apm pack'" in _path_refusal(bundle, "../demo")
    monkeypatch.chdir(tmp_path / "other")
    with install_root_redirect(tmp_path / "source"):
        assert "apm pack" not in _path_refusal(bundle, "../demo")


def test_the_author_is_still_told_to_repack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In the project the bundle was packed from, 'apm pack' does rebuild it."""
    _project(tmp_path / "source", "demo", monkeypatch)
    message = _path_refusal(_changed_bundle(tmp_path), "../demo")
    assert "run 'apm pack' to rebuild the bundle from its source" in message


@pytest.mark.parametrize("field", ["version", "description"])
def test_a_consumer_sharing_the_bundle_name_is_not_told_to_pack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    """A project that only shares the bundle's name cannot rebuild it."""
    stated = {"name": "demo", "version": "1.0.0", "description": "The demo bundle"}
    bundle = _changed_bundle(tmp_path)
    (bundle / "plugin.json").write_text(json.dumps(stated), encoding="ascii")
    _project(tmp_path / "project", "demo", monkeypatch)
    dump_yaml(stated, Path("apm.yml"))
    assert "run 'apm pack'" in _path_refusal(bundle, "../demo")
    dump_yaml({**stated, field: "2.0.0"}, Path("apm.yml"))
    assert "apm pack" not in _path_refusal(bundle, "../demo")


def test_a_description_the_bundle_does_not_have_is_a_difference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _changed_bundle(tmp_path)
    _project(tmp_path / "project", "demo", monkeypatch)
    assert "run 'apm pack'" in _path_refusal(bundle, "../demo")
    described = {"name": "demo", "version": "1.0.0", "description": "My project"}
    dump_yaml(described, Path("apm.yml"))
    assert "apm pack" not in _path_refusal(bundle, "../demo")


def test_the_author_is_recognised_by_the_manifest_the_pack_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An authored plugin.json gives the bundle its description, apm.yml its version."""
    bundle = _changed_bundle(tmp_path)
    stated = {"name": "demo", "version": "1.0.0", "description": "Authored"}
    (bundle / "plugin.json").write_text(json.dumps(stated), encoding="ascii")
    _project(tmp_path / "source", "demo", monkeypatch)
    dump_yaml({"name": "demo", "version": "1.0.0", "description": "Other"}, Path("apm.yml"))
    assert "apm pack" not in _path_refusal(bundle, "../demo")
    Path("plugin.json").write_text(json.dumps({**stated, "version": "0.9.0"}), encoding="ascii")
    assert "run 'apm pack'" in _path_refusal(bundle, "../demo")


def test_the_author_is_recognised_when_the_pack_cannot_parse_plugin_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The pack then takes the metadata from apm.yml; its warning is not repeated here."""
    bundle = _changed_bundle(tmp_path)
    _project(tmp_path / "source", "demo", monkeypatch)
    Path("plugin.json").write_text("{malformed json]", encoding="ascii")
    assert "run 'apm pack'" in _path_refusal(bundle, "../demo")
    captured = capsys.readouterr()
    assert "could not parse" not in captured.out + captured.err


def test_a_declared_bundle_reruns_the_manifest_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    use_run_policy(lambda: None)
    refusal = declared_bundle_refusal(_changed_bundle(tmp_path), warn=False)
    assert refusal is not None
    assert f"{_FRESH_COPY}, then run 'apm install' to install" in refusal
    assert "apm pack" not in refusal


@pytest.mark.parametrize(
    "typed",
    [
        ("--target", "claude"),
        ("--exclude", "codex", "--only", "apm"),
        ("--allow-insecure-host", "a.example", "--allow-insecure-host", "b.example"),
        ("--audit", "warn"),
    ],
    ids=["target", "selection", "repeated", "audit"],
)
@pytest.mark.parametrize("in_worker", [False, True], ids=["command", "worker"])
def test_a_declared_bundle_step_repeats_the_typed_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, typed: tuple[str, ...], in_worker: bool
) -> None:
    """Also under a frozen CI, and for a check that runs outside the command's thread."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CI", "true")
    bundle = _changed_bundle(tmp_path)
    with install.make_context("install", list(typed)):
        use_run_policy(lambda: None)
        refusal = None if in_worker else declared_bundle_refusal(bundle, warn=False)
    refusal = refusal or declared_bundle_refusal(bundle, warn=False)
    assert refusal is not None
    assert f"then run 'apm install {' '.join(typed)} --no-frozen' to install" in refusal
    use_run_policy(lambda: None)
    later_run = declared_bundle_refusal(bundle, warn=False)
    assert later_run is not None
    assert typed[0] not in later_run


@pytest.mark.parametrize(
    ("source", "printed"),
    [
        ("contoso/policies", "contoso/policies"),
        ("https://example.com/p.yml", "https://example.com/p.yml"),
        ("https://user:secret@example.com/p.yml", UNPRINTED_POLICY_SOURCE),
        ("https://example.com/p.yml?profile=secret", UNPRINTED_POLICY_SOURCE),
    ],
    ids=["repository", "url", "url-with-password", "url-with-query"],
)
def test_the_requested_policy_is_repeated_or_asked_for_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str, printed: str
) -> None:
    """A URL without its query could name a weaker policy, so it is never shortened."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CI", "true")
    bundle = _changed_bundle(tmp_path)
    with explicit_policy_scope(source), install.make_context("install", []):
        use_run_policy(lambda: None)
        declared = declared_bundle_refusal(bundle, warn=False)
        by_path = _path_refusal(bundle, "./demo")
    assert declared is not None
    policy = shell_words(["--policy", printed])
    assert f"apm install {policy} --no-frozen" in declared
    assert f"apm install ./demo {policy}" in by_path
    assert "secret" not in declared + by_path


@pytest.mark.parametrize("worker", [False, True], ids=["in-command", "worker-thread"])
def test_a_declared_bundle_reruns_the_install_of_the_package_that_declares_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, worker: bool
) -> None:
    """5047455894: ``apm install ../outer --dev`` fails because outer declares a changed
    bundle; the step repeats that install (its package arguments and their options),
    also from a worker thread, which has no command context. Red on f561b74f: the step
    is a bare 'apm install', which never installs outer."""
    monkeypatch.chdir(tmp_path)
    bundle = _changed_bundle(tmp_path)
    command = install.make_context("install", ["--dev", "--", "../outer"])
    with command:
        use_run_policy(lambda: None)
        refusal = None if worker else declared_bundle_refusal(bundle, warn=False)
    if worker:
        refusal = declared_bundle_refusal(bundle, warn=False)
    assert refusal is not None
    assert f"{_FRESH_COPY}, then run 'apm install ../outer --dev' to install" in refusal


@pytest.mark.parametrize(
    "secret",
    [
        "https://x-access-token:FAKE0secret@github.com/acme/outer",
        "https://github.com/acme/outer?token=FAKE0secret",
        "user:FAKE0secret@github.com:acme/outer.git",
    ],
    ids=["url-userinfo", "query-token", "scp-userinfo"],
)
def test_a_package_argument_holding_a_credential_is_never_reprinted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, secret: str
) -> None:
    """#7874: package arguments are repeated as typed, so one holding a credential prints
    as <your-package> instead; the other arguments still print."""
    monkeypatch.chdir(tmp_path)
    bundle = _changed_bundle(tmp_path)
    with install.make_context("install", ["--", secret, "../outer"]):
        use_run_policy(lambda: None)
        refusal = declared_bundle_refusal(bundle, warn=False)
    assert refusal is not None
    assert "FAKE0secret" not in refusal
    words = shell_words(["<your-package>", "../outer"])
    assert f"then run {_quoted_step(words)} to install" in refusal, refusal


def _quoted_step(words: str) -> str:
    """The printed ``apm install <words>`` in the quote the remedy wraps it in."""
    command = f"apm install {words}"
    return f'"{command}"' if "'" in command else f"'{command}'"


def test_an_option_value_a_windows_shell_would_expand_prints_as_that_option_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5053946208: on Windows an option value a shell would expand inside double quotes
    prints as <your OPTION value> with what to type there, never as the bundle path's
    placeholder; the bundle path still prints as typed."""
    from types import SimpleNamespace

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("apm_cli.utils.credential_rendering.os", SimpleNamespace(name="nt"))
    message = _path_refusal(_changed_bundle(tmp_path), "./demo", "--as", "team$HOME")
    assert "then run 'apm install ./demo --as \"<your --as value>\"' to install" in message
    assert "Type the --as value you gave in place of <your --as value>." in message, message
    assert UNPRINTED_BUNDLE_PATH not in message, message
