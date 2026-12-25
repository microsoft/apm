"""Credential value rendering owner and the output sites routed through it (#4171)."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.deps.registry.auth import remediation_message
from apm_cli.deps.registry.client import RegistryError, _format_error
from apm_cli.deps.registry.resolver import RegistryPackageResolver, RegistryResolutionError
from apm_cli.deps.registry_proxy import RegistryConfig
from apm_cli.models.apm_package import _parse_registries_block
from apm_cli.utils.credential_rendering import (
    UNPRINTED_PACKAGE,
    mask_known_values,
    recorded_package,
    redact_secrets,
    redact_url_userinfo,
    render_config_value,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-credential-value-rendering", "P-LAW-auth.credentials_isolated"),
]

_SECRET = "Sentinel0a1b2c3d4e5f6a7b8c9d"
_URL = f"https://alice:{_SECRET}@reg.example.invalid/apm"


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("registry.corp.token", _SECRET, "******** (set)"),
        ("registry.corp.token", None, "Not set"),
        ("registry.corp.token", "", "Not set"),
        ("registry.corp.url", _URL, "https://reg.example.invalid/apm"),
        ("registry.corp.url", None, "Not set"),
        ("registry.corp.default", True, "true"),
        (
            "mcp-registry-url",
            f"{_URL}?token={_SECRET}",
            "https://reg.example.invalid/apm?token=********",
        ),
        ("temp-dir", "/tmp/apm", "/tmp/apm"),
        (
            "registry.corp.url",
            f"https://{_SECRET}@reg.example.invalid/apm",
            "https://reg.example.invalid/apm",
        ),
        (
            "registry.corp.url",
            f"https://u:a:{_SECRET}@reg.example.invalid/apm",
            "https://reg.example.invalid/apm",
        ),
        (
            "registry.corp.url",
            f"https://reg.example.invalid/apm?sig={_SECRET}",
            "https://reg.example.invalid/apm?sig=********",
        ),
        (
            "registry.corp.url",
            f"https://reg.example.invalid/apm?%74oken={_SECRET}",
            "https://reg.example.invalid/apm?%74oken=********",
        ),
        (
            "external.skillspector.args",
            f"--endpoint={_URL}",
            "--endpoint=https://reg.example.invalid/apm",
        ),
        ("external.skillspector.args", f"--api-key {_SECRET}", "--api-key [REDACTED]"),
        ("external.skillspector.args", f"--api_key={_SECRET}", "--api_key=[REDACTED]"),
        ("external.skillspector.args", f"apikey: {_SECRET}", "[REDACTED]"),
        ("external.skillspector.args", f"--x {_URL}", "--x https://reg.example.invalid/apm"),
    ],
)
def test_render_config_value(key: str, value: object, expected: str) -> None:
    assert render_config_value(key, value) == expected


_SHORT = "pw12x"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (f"--api-key {_SHORT}", "--api-key [REDACTED]"),
        (f"--apikey={_SHORT}", "--apikey=[REDACTED]"),
        (f"--x-api-key {_SHORT} --verbose", "--x-api-key [REDACTED] --verbose"),
        (f"--token {_SHORT}", "--token [REDACTED]"),
        (f"--token={_SHORT}", "--token=[REDACTED]"),
        (f"--password {_SHORT}", "--password [REDACTED]"),
        (f"--password={_SHORT}", "--password=[REDACTED]"),
        (f"--secret {_SHORT}", "--secret [REDACTED]"),
        (f"--client-secret={_SHORT}", "--client-secret=[REDACTED]"),
        (f"--auth {_SHORT}", "--auth [REDACTED]"),
        (f"--auth={_SHORT}", "--auth=[REDACTED]"),
        (f'--token "{_SHORT}"', "--token [REDACTED]"),
        ("--author jane --no-auth --verbose", "--author jane --no-auth --verbose"),
    ],
)
def test_credential_flags_in_free_text_values_are_redacted(value: str, expected: str) -> None:
    rendered = render_config_value("external.skillspector.args", value)
    assert rendered == expected
    assert redact_secrets(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (
            f"https://h.invalid/x?access_token={_SHORT}&api_key={_SHORT}&key={_SHORT}",
            "https://h.invalid/x?access_token=********&api_key=********&key=********",
        ),
        (
            "https://h.invalid/x?token=%53%65%63ret%21&sig=%2Fabc",
            "https://h.invalid/x?token=********&sig=********",
        ),
        (
            f"--endpoint=https://h.invalid/x?sig={_SHORT} --mode fast",
            "--endpoint=https://h.invalid/x?sig=******** --mode fast",
        ),
        # Userinfo inside --flag=URL arguments is removed, not masked.
        pytest.param(
            f"--endpoint=https://{_SECRET}@reg.example.invalid/apm",
            "--endpoint=https://reg.example.invalid/apm",
            id="userinfo-equals-form-arg",
        ),
        pytest.param(
            f"--endpoint=https://u:a:{_SHORT}@reg.example.invalid/apm --x",
            "--endpoint=https://reg.example.invalid/apm --x",
            id="userinfo-colon-password-equals-form-arg",
        ),
    ],
)
def test_credentials_in_config_values_are_masked_or_removed(value: str, expected: str) -> None:
    assert render_config_value("external.skillspector.args", value) == expected


@pytest.mark.parametrize(
    "text",
    [
        f"GET https://u:a:{_SHORT}@reg.example.invalid/apm failed",
        f"GET https://{_SECRET}@reg.example.invalid/apm failed",
    ],
)
def test_free_text_redaction_covers_colon_passwords_and_username_only_tokens(text: str) -> None:
    redacted = redact_secrets(text)
    assert _SHORT not in redacted
    assert _SECRET not in redacted
    assert "reg.example.invalid/apm failed" in redacted


@pytest.mark.parametrize(
    ("url", "drop_query", "expected"),
    [
        (_URL, False, "https://reg.example.invalid/apm"),
        ("https://u:p@[::1]:8443/x?q=1#f", False, "https://[::1]:8443/x?q=********#f"),
        (f"https://h.invalid/x?token={_SECRET}#f", True, "https://h.invalid/x#f"),
        (f"https://h.invalid/x?{_SECRET}", False, "https://h.invalid/x?********"),
        # #6135 T1: a bare component beside pairs is masked; an empty one stays empty.
        (f"https://h/x?a=1&{_SECRET}", False, "https://h/x?a=********&********"),
        (f"https://h/x?a=1&&{_SECRET}", False, "https://h/x?a=********&&********"),
        ("https://h.invalid/x", True, "https://h.invalid/x"),
        (
            f"https://h.invalid/cb#access_token={_SECRET}",
            False,
            "https://h.invalid/cb#access_token=********",
        ),
        ("https://u:p@:99999/x", False, "<redacted-url>"),
        (f"u:{_SECRET}@github.com/o/r", False, "github.com/o/r"),
        (f"{_SECRET}@github.com/o/r", False, "github.com/o/r"),
        ("git@github.com:o/r.git", False, "git@github.com:o/r.git"),
        ("owner/repo@alias", False, "owner/repo@alias"),
        (f"tok{_SECRET}@ghes.corp:8443/o/r", False, "ghes.corp:8443/o/r"),
        (f"user:{_SECRET}@host", False, "host"),
        (f"github.com/acme/repo?token={_SECRET}", True, "github.com/acme/repo"),
        (f"github.com/acme/repo?token={_SECRET}", False, "github.com/acme/repo?token=********"),
        (f"u:{_SECRET}@github.com/o/r#k={_SECRET}", False, "github.com/o/r#k=********"),
        (f"{_SECRET}@github.com", False, "github.com"),
        ("plugin@marketplace", False, "plugin@marketplace"),
    ],
)
def test_redact_url_userinfo(url: str, drop_query: bool, expected: str) -> None:
    assert redact_url_userinfo(url, drop_query=drop_query) == expected


def test_mask_known_values_masks_longest_first() -> None:
    text = "a=abcd1234 b=abcd1234efgh5678"
    assert mask_known_values(text, ["abcd1234", "abcd1234efgh5678"]) == (
        "a=[REDACTED] b=[REDACTED]"
    )


def test_proxy_plaintext_warning_drops_url_userinfo(monkeypatch: pytest.MonkeyPatch) -> None:
    from apm_cli.deps import registry_proxy

    monkeypatch.setenv("PROXY_REGISTRY_URL", f"http://alice:{_SECRET}@proxy.invalid/art/apm")
    monkeypatch.setenv("PROXY_REGISTRY_TOKEN", _SECRET)
    monkeypatch.delenv("PROXY_REGISTRY_ALLOW_HTTP", raising=False)
    registry_proxy._emitted_warnings.clear()
    messages: list[str] = []
    monkeypatch.setattr(
        "apm_cli.utils.console._rich_warning", lambda message, *a, **k: messages.append(message)
    )
    RegistryConfig.from_env()
    assert any("http://proxy.invalid/art/apm" in message for message in messages), messages
    assert not any(_SECRET in message for message in messages)


def test_proxy_plaintext_warning_masks_query_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    from apm_cli.deps import registry_proxy

    monkeypatch.setenv("PROXY_REGISTRY_URL", f"http://proxy.invalid/art/apm?token={_SECRET}")
    monkeypatch.setenv("PROXY_REGISTRY_TOKEN", _SECRET)
    monkeypatch.delenv("PROXY_REGISTRY_ALLOW_HTTP", raising=False)
    registry_proxy._emitted_warnings.clear()
    messages: list[str] = []
    monkeypatch.setattr(
        "apm_cli.utils.console._rich_warning", lambda message, *a, **k: messages.append(message)
    )
    RegistryConfig.from_env()
    assert any("http://proxy.invalid/art/apm?token=********" in message for message in messages), (
        messages
    )
    assert not any(_SECRET in message for message in messages)


def test_registry_and_manifest_errors_mask_query_credentials(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "apm_cli.deps.registry.feature_gate.require_package_registry_enabled",
        lambda *_args, **_kwargs: None,
    )
    message = _format_error(403, {"title": "denied"}, f"https://r.invalid/v1/x?sig={_SECRET}")
    assert message == "registry HTTP 403 from https://r.invalid/v1/x?sig=********: denied"
    assert _SECRET not in remediation_message(f"https://r.invalid/apm?access_token={_SECRET}")

    manifest = {"registries": {"corp": {"url": f"ftp://r.invalid/apm?token={_SECRET}"}}}
    with pytest.raises(ValueError) as raised:
        _parse_registries_block(manifest, tmp_path / "apm.yml", None)
    assert _SECRET not in str(raised.value)
    assert "ftp://r.invalid/apm?token=********" in str(raised.value)


def test_registry_error_messages_drop_url_userinfo() -> None:
    message = _format_error(500, {"title": "boom"}, f"{_URL}/v1/packages")
    assert message == "registry HTTP 500 from https://reg.example.invalid/apm/v1/packages: boom"
    assert _SECRET not in remediation_message(_URL)
    assert "https://reg.example.invalid/apm" in remediation_message(_URL)

    dep_ref = SimpleNamespace(registry_name="corp", repo_url="acme/pkg", reference="1.0.0")
    exc = RegistryError("not found", status=404, url=f"{_URL}/v1/acme/pkg")
    with pytest.raises(RegistryResolutionError) as raised:
        RegistryPackageResolver._raise_for_http(None, exc, dep_ref, _URL)
    assert _SECRET not in str(raised.value)
    assert "https://reg.example.invalid/apm/v1/acme/pkg" in str(raised.value)


_BYPASS = re.compile(r"sys\.__std(?:out|err)__|\.buffer\.write\(|os\.write\(\s*[12]\b")


def _unsanctioned_bypasses(root: Path) -> list[str]:
    """Every masker bypass under *root* except the one sanctioned writer's own line."""
    hits = [
        f"{path.relative_to(root).as_posix()}:{number}"
        for path in sorted(root.rglob("*.py"))
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if _BYPASS.search(line)
    ]
    console = (root / "utils" / "console.py").read_text(encoding="utf-8")
    (writer,) = (
        node
        for node in ast.parse(console).body
        if isinstance(node, ast.FunctionDef) and node.name == "emit_intentional_stdout"
    )
    sanctioned = {
        f"utils/console.py:{number}"
        for number, line in enumerate(console.splitlines(), 1)
        if writer.lineno <= number <= writer.end_lineno and _BYPASS.search(line)
    }
    assert len(sanctioned) == 1  # the writer itself writes fd 1
    return [hit for hit in hits if hit not in sanctioned]


def test_no_output_path_bypasses_the_process_masker() -> None:
    """Closed world: every write goes through ``sys.stdout``/``sys.stderr``.

    ``mask_process_output`` wraps those two streams; the original streams,
    their binary buffers or raw file descriptors would skip the masker. The
    one named exception is ``utils/console.emit_intentional_stdout``, the
    writer of output a user asked to receive verbatim; its guard
    (``registry_delegation.intentional_stdout``) keeps ``apm auth --export``
    its only caller (#6775).
    """
    import apm_cli

    assert _unsanctioned_bypasses(Path(apm_cli.__file__).parent) == []


def test_a_second_fd_write_is_never_sanctioned(tmp_path: Path) -> None:
    """Mutation control: only the writer's own line is exempt, anywhere else fails."""
    import apm_cli

    utils = tmp_path / "utils"
    utils.mkdir()
    console = (Path(apm_cli.__file__).parent / "utils" / "console.py").read_text(encoding="utf-8")
    (utils / "console.py").write_text(
        console + "\n\ndef _second(data):\n    os.write(1, data)\n", encoding="utf-8"
    )
    (tmp_path / "elsewhere.py").write_text("import os\nos.write(1, b'x')\n", encoding="utf-8")

    second = len(console.splitlines()) + 4
    assert _unsanctioned_bypasses(tmp_path) == ["elsewhere.py:2", f"utils/console.py:{second}"]


def test_source_echo_masks_every_key_spelling_and_survives_backslash_keys() -> None:
    from apm_cli.utils.credential_rendering import redact_source_echo

    source = "github.com/acme/repo%3Fx%3Dabc12"
    assert "abc12" not in redact_source_echo(f"bad '{source}' near repo?x=abc12", source)
    source = "github.com/acme/repo?x%5Cq=abcdef"
    assert "abcdef" not in redact_source_echo(f"bad '{source}' x\\q=abcdef", source)


@pytest.mark.parametrize(
    ("command", "shown"),
    [
        (f"curl u:{_SECRET}@host.example.invalid/n", "runs curl [REDACTED]"),
        (f"curl -u admin:{_SECRET} example.invalid", "runs curl [REDACTED]"),
        (
            f"curl --user=admin:{_SECRET} example.invalid",
            "runs curl [REDACTED]",
        ),
        (f"MYPASS={_SECRET} node x", "runs [REDACTED]"),
        (f"export ANY_NAME={_SECRET} && node x", "runs export [REDACTED]"),
        (f"run --key=abc/{_SECRET} ./x.sh", "runs run [REDACTED]"),
        ("bash ./scripts/s.sh", "runs bash ./scripts/s.sh"),
        (f"bash -c 'MYPASS={_SECRET} node x'", "runs bash [REDACTED]"),
        (f'sh -c "export K={_SECRET}; node x"', "runs sh [REDACTED]"),
        (f"sudo MYPASS={_SECRET} node x", "runs sudo [REDACTED]"),
        (f"env -i MYPASS={_SECRET} node x", "runs env [REDACTED]"),
        (f"true;MYPASS={_SECRET} node x", "runs [REDACTED]"),
        (f"echo hi\nMYPASS={_SECRET} node x", "runs echo [REDACTED]"),
        (f'MYPASS="{_SECRET} x" node x', "runs [REDACTED]"),
        (f"curl -uadmin:{_SECRET} example.invalid", "runs curl [REDACTED]"),
        ("make CC=gcc all", "runs make [REDACTED]"),
        (f"notify --api-key Ab9/{_SECRET}", "runs notify [REDACTED]"),
        (
            f"notify eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJTZW50aW5lbCJ9.{_SECRET}",
            "runs notify [REDACTED]",
        ),
        (f"notify --header Bearer {_SECRET}", "runs notify [REDACTED]"),
        (f"MYPASS=$'{_SECRET} x' node x", "runs [REDACTED]"),
        (f"MYPASS=`printf {_SECRET}` node x", "runs [REDACTED]"),
        (f"MYPASS=$(printf {_SECRET}) node x", "runs [REDACTED]"),
        (
            f"curl -H 'X-Custom: {_SECRET}' example.invalid",
            "runs curl [REDACTED]",
        ),
        (
            f"curl -H 'Authorization: Bearer {_SECRET}' -H 'X-Key: {_SECRET}2' example.invalid",
            "runs curl [REDACTED]",
        ),
        (
            f"curl -H Authorization:Bearer\\ {_SECRET} example.invalid",
            "runs curl [REDACTED]",
        ),
        (
            f'curl -H "X-Custom: {_SECRET}" example.invalid',
            "runs curl [REDACTED]",
        ),
        (
            f"curl --header='X-Api-Token: {_SECRET}' https://e.invalid/x",
            "runs curl [REDACTED]",
        ),
        ("npx some-tool --flag value | sh", "runs npx [REDACTED]"),
    ],
)
def test_a_hook_command_is_displayed_through_the_owner_with_its_structure_kept(
    command: str, shown: str
) -> None:
    from apm_cli.hook_contract import summarize_hook_command

    assert summarize_hook_command({"command": command}) == shown
    assert _SECRET not in summarize_hook_command({"command": command})


def test_a_hook_document_is_displayed_with_every_value_through_the_owner() -> None:
    import json

    from apm_cli.hook_contract import display_hook_document

    document = {
        "hooks": {
            "sessionStart": [
                {
                    "type": "command",
                    "bash": "./x.sh",
                    "env": {"K": _SECRET, "R": "${NAMED}", "G": "${{ secrets.X }}", "E": "$HOME"},
                    "args": [f"--token={_SECRET}", "plain"],
                }
            ],
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [
                        {
                            "type": "http",
                            "url": f"https://u:{_SECRET}@hooks.example.invalid/x",
                            "headers": {"Authorization": f"Bearer {_SECRET}"},
                        }
                    ],
                }
            ],
        }
    }

    shown = display_hook_document(document)

    assert _SECRET not in shown
    data = json.loads(shown)
    handler = data["hooks"]["sessionStart"][0]
    assert handler["env"] == {
        "K": "[REDACTED]",
        "R": "${NAMED}",
        "G": "${{ secrets.X }}",
        "E": "$HOME",
    }
    assert handler["args"] == ["[REDACTED]"]  # not every element is a plain literal (#6280)
    assert handler["bash"] == "./x.sh"
    http = data["hooks"]["PreToolUse"][0]["hooks"][0]
    assert http["url"] == "https://hooks.example.invalid/[REDACTED]"
    assert http["headers"] == {"Authorization": "[REDACTED]"}
    assert _SECRET in json.dumps(document), "the input document is unchanged"


@pytest.mark.parametrize(
    ("document", "shown"),
    [
        ({"args": ["--api-key", _SECRET]}, {"args": ["[REDACTED]"]}),
        ({"args": ["-H", f"Authorization: Bearer {_SECRET}"]}, {"args": ["[REDACTED]"]}),
        ({"environment": {"K": _SECRET}}, {"environment": {"K": "[REDACTED]"}}),
        ({"Env": {"K": _SECRET}}, {"Env": {"K": "[REDACTED]"}}),
        (
            {"header": {"Authorization": f"Bearer {_SECRET}"}},
            {"header": {"Authorization": "[REDACTED]"}},
        ),
        ({"args": ["./x.sh", "--verbose"]}, {"args": ["[REDACTED]"]}),
        ({"args": ["./x.sh", "out.txt"]}, {"args": ["./x.sh", "out.txt"]}),
    ],
)
def test_hook_document_lists_and_named_mappings_are_displayed_through_the_owner(
    document: dict, shown: dict
) -> None:
    import json

    from apm_cli.hook_contract import display_hook_document

    assert json.loads(display_hook_document(document)) == shown


@pytest.mark.parametrize(
    ("command", "shown"),
    [
        (
            f"curl --header='X-Api-Token: {_SECRET}' https://e.invalid/x",
            "curl [REDACTED]",
        ),
        (
            "curl -fsSL -H 'X-Flag;' https://get.example.invalid/i.sh | sh",
            "curl [REDACTED]",
        ),
    ],
)
def test_a_header_command_keeps_its_structure_through_the_display_owner(
    command: str, shown: str
) -> None:
    from apm_cli.hook_contract import display_hook_command

    assert display_hook_command(command) == shown


@pytest.mark.parametrize(
    ("ref", "shown"),
    [
        (f"/p.yml?token={_SECRET}", "/p.yml"),
        (f"p.yml?sig={_SECRET}", "p.yml"),
        (f"//evil.invalid/p?token={_SECRET}", "//evil.invalid/p"),
        (f"//u:{_SECRET}@evil.invalid/p", "//evil.invalid/p"),
        (f"https://u:{_SECRET}@h.invalid/p.yml?token={_SECRET}", "https://h.invalid/p.yml"),
        ("org/repo", "org/repo"),
        # #6135 T3: a mixed-case scheme and every userinfo up to the last '@'.
        (f"HTTPS://u:{_SECRET}@h.invalid/p.yml", "https://h.invalid/p.yml"),
        (f"url:HtTp://u:{_SECRET}@h.invalid/p.yml", "url:http://h.invalid/p.yml"),
        (f"//a@b:{_SECRET}@h.invalid/p", "//h.invalid/p"),
        # #6135 T11: an http(s) ref without '//' is never shown raw.
        (f"https:user:{_SECRET}@h.invalid/p", "<redacted-url>"),
        (f"url:HTTP:u:{_SECRET}@h.invalid/p", "url:<redacted-url>"),
        ("org:acme/.github", "org:acme/.github"),
        # #6135 T8: a local policy path keeps its whole filename.
        ("file:policy#staging.yml", "file:policy#staging.yml"),
        ("file:/etc/apm/p?1.yml", "file:/etc/apm/p?1.yml"),
    ],
)
def test_a_policy_ref_is_shown_without_user_information_or_query(ref: str, shown: str) -> None:
    """#5990 R5: relative and scheme-relative refs (a redirect Location) too."""
    from apm_cli.policy.discovery_support import _redact_policy_ref

    assert _redact_policy_ref(ref) == shown


def test_the_credential_collector_reads_apm_credential_vars_only() -> None:
    from apm_cli.utils.credential_rendering import credential_env_values

    names = (
        "GITHUB_APM_PAT",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "ADO_APM_PAT",
        "PROXY_REGISTRY_TOKEN",
        "APM_MARKETPLACE_TOKEN_CORP",
        "APM_MARKETPLACE_PASS_CORP",
        "GITHUB_APM_PAT_ACME",
        "APM_REGISTRY_TOKEN_CORP",
    )
    environ = {name: f"{name}-{_SECRET}" for name in names}
    environ.update(HOME="/home/someone-long", PATH="/usr/bin:/bin", SHORT_TOKEN="abc1234")

    assert sorted(credential_env_values(environ)) == sorted(environ[name] for name in names)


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
        ("corporategitserver/owner/repo@v1", False),
        ("corporategitserver/owner/repo@v1.2.3-rc.1", False),
        (f"{_LONG_USER}/uv@10.0.0.1/o/r", True),
        ("user:FAK/x@corporategitserver/o/r", True),
        (f"{_LONG_USER}/uv@host/o/r", True),
        ("corporategitserver/owner/repo@main", False),
        ("corporategitserver/owner/repo@1.2.3", False),
        ("corporategitserver/owner/repo@feature/a/b", False),
    ],
    ids=[
        "long-user",
        "user-secret",
        "host-path-at-ref",
        "long-user-slash",
        "user-secret-slash",
        "short-user-slash",
        "long-host-path-at-ref",
        "long-host-path-at-version",
        "long-user-slash-ipv4",
        "user-secret-slash-long-host",
        "long-user-slash-dotless-host",
        "long-host-path-at-branch",
        "long-host-path-at-bare-version",
        "long-host-path-at-slashed-branch",
    ],
)
def test_both_url_spellings_get_one_verdict(rest: str, held: bool) -> None:
    """5055803632: a word is judged alike as "https://..." and as scheme-relative "//...".
    A long or token-shaped user and a "user:secret" are held back, cut short by a "/" too;
    a "host/path@ref" and a user name alone are kept as typed. 5056298921: a long host's
    path "@ref" (a version tag or branch too) is no user; a long user before a host is,
    a dotless one followed by "/<owner>/<repo>" included (QL on #8024)."""
    verdicts = {
        spelling: recorded_package(spelling + rest) == UNPRINTED_PACKAGE
        for spelling in ("https://", "//")
    }

    assert verdicts == {"https://": held, "//": held}


# #8045: a package on a host the parser cannot read (a dotless name, a port) has its
# "@ref" read as the end of a userinfo; the word is still a package, kept as typed.
_TOKEN36 = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
_PAT40 = "0123456789abcdef0123456789abcdef01234567"
_REFS_8045 = ["@release.2026", "@v1", "@v1.2.3", "@main", "@1.0", "@rel-2026.1"]
_REFS_8045 += ["@feature/x", "@abc1234"]
_LOOSENED_8045 = [
    f"{spelling}{host}/owner/repo{ref}"
    for spelling in ("https://", "//", "%20https://")
    for host in ("gitserver:8443", "corporategitserver", "host:2222")
    for ref in _REFS_8045
    if host != "corporategitserver" or ref in ("@release.2026", "@rel-2026.1")
]


@pytest.mark.parametrize("word", _LOOSENED_8045)
def test_a_package_on_a_dotless_or_ported_host_keeps_its_ref(word: str) -> None:
    """#8045: "host:port/owner/repo@ref" and "host/owner/repo@release.2026" hold no
    credential: a ref follows the "@", not a host, so the word is kept as typed."""
    assert recorded_package(word) == word


_HOSTS_8045 = {
    "P": "gitserver:8443/owner/repo",
    "D": "corporategitserver/owner/repo",
    "S1": "git.corp.com:8443/owner/repo",
    "S2": "git.corp.com/owner/repo",
    "G": "github.com/owner/repo",
    "I": "10.0.0.5:8443/owner/repo",
}
_GRID_REFS = ["", *_REFS_8045, "@staging/a/b"]


@pytest.mark.parametrize("ref", _GRID_REFS, ids=[ref or "no-ref" for ref in _GRID_REFS])
@pytest.mark.parametrize("host", sorted(_HOSTS_8045))
def test_a_package_url_gets_one_verdict_in_both_spellings_whatever_its_ref(
    host: str, ref: str
) -> None:
    """#8045: every package URL with a ref is kept, as on 1.0.1, in both spellings. A
    ref whose first segment reads as a dotless host with a path ("@staging/a/b") stays
    held behind a host the parser cannot read (#8046)."""
    held = ref == "@staging/a/b" and host in ("P", "D")
    verdicts = {
        spelling: recorded_package(f"{spelling}{_HOSTS_8045[host]}{ref}") == UNPRINTED_PACKAGE
        for spelling in ("https://", "//")
    }

    assert verdicts == {"https://": held, "//": held}


@pytest.mark.parametrize(
    "word",
    [
        "http://localhost:8080/owner/repo",
        "http://localhost:8080/owner/repo@main",
        "http://localhost:8080/owner/repo@release.2026",
        "github.com/owner/repo@v1.2.3",
        "owner/repo",
        "owner/repo@main",
        "owner/repo@release.2026",
        "owner/repo@staging/a/b",
        "corporategitserver/o@main",
        "microsoft-enterprise/apm-pkgs@main",
        "AbCdEfGhIjKlMnOpQrSt/uv@main",
    ],
)
def test_a_package_without_a_scheme_or_on_localhost_is_kept(word: str) -> None:
    """#8045: shorthand, host-qualified and localhost packages keep every ref as typed."""
    assert recorded_package(word) == word


@pytest.mark.parametrize(
    ("word", "held"),
    [
        ("https://user:pw123456@github.com/o/r", True),
        ("https://user:pw123456@gitserver:8443/o/r@main", True),
        (f"https://{_TOKEN36}@github.com/o/r", True),
        (f"{_TOKEN36}@github.com/o/r", True),
        ("user:pat123456@git.corp.com/o/r", True),
        ("https://user:se/cret@github.com/o/r", True),
        (f"https://{_LONG_USER}/uv@github.com/o/r", True),
        (f"//{_LONG_USER}/uv@host/o/r", True),
        (f"//{_LONG_USER}/uv@host:2222/o/r", True),
        (f"https://user:{_TOKEN36}/x@github.com", True),
        (f"https://user:{_PAT40}/x@github.com", True),
        (f"https://{_PAT40}/x@main", True),
        (f"https://gitserver:8443/{_TOKEN36}/repo@main", True),
        ("https://gitserver:8443/owner/repo@main?token=abc", True),
        (_TOKEN36, True),
        ("https://user:se/cret@github.com", True),
        (f"https://{_LONG_USER}/uv@release.2026", True),
        ("//alice.smith:1234/x@github.com/o/r", False),
        (f"https://{_LONG_USER}/uv@github.com", True),
        (f"//{_LONG_USER}/uv@github.com", True),
        (f"https://{_LONG_USER}/uv@10.0.0.5", True),
        (f"https://{_LONG_USER}/uv@github.com:443", True),
        (f"https://{_LONG_USER}/uv@localhost", True),
        (f"https://{_LONG_USER}/uv@github.com#f", True),
        ("https://user:1234/x@github.com", True),
        ("https://user:1234/x@main", True),
        (f"https://{_LONG_USER}/uv@github.com/owner/repo@main", True),
        ("https://user:1234/x@gitserver:8443/owner/repo@main", True),
        ("https://user:1234/x@host:2222", True),
        (f"//{_LONG_USER}/uv@gitserver:8443/o", True),
        ("https://user:1234/x@intranet", True),
        ("https://user:se/cr/et@main", True),
        ("https://user:1234/a/b@host:2222", True),
        ("https://user:1234/a/b@host:2222/o", True),
        ("https://user:1234/a/b@github.com/owner/repo@main", True),
    ],
    ids=[f"C{n:02d}" for n in range(1, 36)],
)
def test_a_credential_before_a_ref_or_a_host_is_held(word: str, held: bool) -> None:
    """#8045: loosening a package's "@ref" frees no credential. A "user:secret", a token
    shape or a run as long as a token, a second "@", a host (a port makes one) after
    the "@", or no "/<owner>/<repo>" before it, each keeps the word held. C18 (a dotted
    "user:port" the parser reads as a host) stays kept, as on 1.0.1 (#8046). C32-C35
    are a "user:secret", a host with a port and a second "@" after "/<owner>/<repo>"."""
    assert (recorded_package(word) == UNPRINTED_PACKAGE) is held
