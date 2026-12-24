"""A changed bundle's refusal names a step the reader can take (#7593)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.core.remediation import bind_remedy_scope
from apm_cli.install.bundle_admission import (
    declared_bundle_refusal,
    plugin_bundle_integrity,
    use_run_policy,
)
from apm_cli.install.errors import InstallFailureAlreadyRendered
from apm_cli.install.manifest_journal import shell_words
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
    (bundle / "plugin.json").write_text('{"name": "demo"}', encoding="ascii")
    (bundle / "skills" / "hello" / "SKILL.md").write_text("edited\n", encoding="ascii")
    digest = hashlib.sha256(b"packed\n").hexdigest()
    lock = {"lockfile_version": "1", "pack": {"bundle_files": {"skills/hello/SKILL.md": digest}}}
    dump_yaml(lock, bundle / "apm.lock.yaml")
    return bundle


def _path_refusal(bundle: Path, argument: str, target: str | None = None) -> str:
    logger = MagicMock()
    check = plugin_bundle_integrity(
        detect_local_bundle(bundle), logger, bundle_arg=argument, target=target
    )
    with pytest.raises(InstallFailureAlreadyRendered):
        check(False)
    (message,), _ = logger.refusal.call_args
    assert message.isascii()
    return message


def _project(root: Path, name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    root.mkdir()
    (root / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\n", encoding="ascii")
    monkeypatch.chdir(root)


@pytest.mark.parametrize(
    ("argument", "target", "command"),
    [
        ("./demo", None, "'apm install ./demo'"),
        ("./demo", "claude", "'apm install ./demo --target claude'"),
        ("./my demo", None, _quoted("./my demo")),
        ("./{demo}", None, _quoted("./{demo}")),
        ("-demo.zip", None, "'apm install ./-demo.zip'"),
    ],
    ids=["path", "target", "space", "brace", "dash"],
)
def test_a_consumer_is_told_to_get_a_fresh_copy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    argument: str,
    target: str | None,
    command: str,
) -> None:
    _project(tmp_path / "consumer", "consumer", monkeypatch)
    message = _path_refusal(_changed_bundle(tmp_path), argument, target)
    assert f"{_FRESH_COPY}, then run {command}" in message
    assert "apm pack" not in message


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
        assert "'apm install -g ./demo'" in _path_refusal(bundle, "./demo")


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
    ("target", "flag"),
    [("claude", "claude"), (["claude", "copilot"], shell_words(["claude,copilot"]))],
)
def test_a_declared_bundle_keeps_the_requested_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str | list[str], flag: str
) -> None:
    monkeypatch.chdir(tmp_path)
    bundle = _changed_bundle(tmp_path)
    use_run_policy(lambda: None, target=target)
    refusal = declared_bundle_refusal(bundle, warn=False)
    assert refusal is not None
    assert f"then run 'apm install --target {flag}' to install" in refusal
    use_run_policy(lambda: None)
    later_run = declared_bundle_refusal(bundle, warn=False)
    assert later_run is not None
    assert "--target" not in later_run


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
    use_run_policy(lambda: None)
    with explicit_policy_scope(source):
        declared = declared_bundle_refusal(bundle, warn=False)
        by_path = _path_refusal(bundle, "./demo")
    assert declared is not None
    policy = shell_words(["--policy", printed])
    assert f"apm install {policy} --no-frozen" in declared
    assert f"apm install ./demo {policy}" in by_path
    assert "secret" not in declared + by_path
