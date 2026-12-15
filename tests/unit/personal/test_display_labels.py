"""Personal profile problems and displays show sources only through display_source (#6507).

A source may carry credential-shaped values (``?sig=``); the problem text a
refusal is built from must already be masked, before any console rendering.
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.personal.plan import resolve_tree
from apm_cli.personal.store import ProfileError

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-personal-skill-selection")]

_SRC = Path(__file__).resolve().parents[3] / "src" / "apm_cli"
# The profile surface: every module that builds problem or display text from a source.
_SURFACE = (
    "personal/plan.py",
    "personal/apply.py",
    "personal/store.py",
    "commands/profile.py",
    "lens/personal_layer.py",
)


def test_a_problem_string_never_carries_a_raw_source_value() -> None:
    problems: list[str] = []
    allow_all = SimpleNamespace(denial=lambda _pkg: None, unpinned=lambda _refs: [])
    resolve_tree(["https://host.example/o/r?sig=S3CR3T-6507"], Path("."), allow_all, problems)
    assert problems, "an unpinned source must be refused"
    assert all("S3CR3T-6507" not in problem for problem in problems), problems
    assert any("sig=" in problem for problem in problems), problems


def _raw_source_fields(path: Path) -> list[int]:
    """Lines of f-strings that interpolate a ``.source`` attribute directly."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.FormattedValue)
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "source"
    ]


@pytest.mark.parametrize("module", _SURFACE)
def test_no_text_interpolates_a_raw_source(module: str) -> None:
    """Static guard: text shows ``.label`` or ``display_source(...)``, never ``.source``."""
    assert _raw_source_fields(_SRC / module) == []


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("https://u:a/b@host/o/r", "https://host/o/r"),
        ("https://u:a#b@host/o/r", "https://host/o/r"),
        ("https://u:p@ss@host/o/r#ref=x", "https://host/o/r#ref=x"),
        ("https://alice:PRIVATE\tCANARY@host.example/o/r", "https://host.example/o/r"),
        ("https://alice:PRIVATE\nCANARY@host.example/o/r", "https://host.example/o/r"),
        ("https://host:8443/o/r@v1#release=2", "https://host:8443/o/r@v1#release=2"),
        ("https://host/o/r@v1", "https://host/o/r@v1"),
        ("acme/review#release=2", "acme/review#release=2"),
        ("ghp_PRIVATE_CANARY@host.example/o/r#v1", "host.example/o/r#v1"),
        ("alice:pa@ss@host.example/o/r#v1", "host.example/o/r#v1"),
        ("tok@host.example:8443/o/r", "host.example:8443/o/r"),
        ("git@github.com:o/r.git", "git@github.com:o/r.git"),
        ("u:secret@host.example:o/r.git", "host.example:o/r.git"),
        ("review@marketplace", "review@marketplace"),
        ("./local/pkg@v1", "./local/pkg@v1"),
        (
            "C:\\Users\\alice@example.com\\skills\\review",
            "C:\\Users\\alice@example.com\\skills\\review",
        ),
        ("C:/Users/alice@example.com/skills/review", "C:/Users/alice@example.com/skills/review"),
        (
            "\\\\server\\share\\bob@example.com\\review",
            "\\\\server\\share\\bob@example.com\\review",
        ),
    ],
)
def test_strip_userinfo_matches_the_shared_authority_split(given: str, stored: str) -> None:
    from apm_cli.personal.store import strip_userinfo

    assert strip_userinfo(given) == stored


@pytest.mark.parametrize(
    "source",
    [
        "https://host:8443/o/r@v1#release=2",
        "https://host/o/r@v1",
        "https://ghes/o/r@v1",
        "https://ghes:8443/o/r@v1",
    ],
)
def test_a_ref_after_any_host_round_trips_byte_identical(
    source: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An '@' after a valid host[:port] is the ref, never userinfo, dotted host or
    not: the saved, reloaded and recorded source is the input, byte for byte."""
    from apm_cli.personal import store
    from apm_cli.personal.plan import _parse

    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))

    store.save_profile("round-trip", (source,))
    recorded = _parse(source, None, ref=SimpleNamespace(is_local=False)).source
    reread = store._parse_profile(
        {"skills": {"s": {"source": recorded, "dirs": {}}}, "files": {}, "state": "applied"}
    )

    assert store.load_profile("round-trip").sources == (source,)
    assert recorded == source
    assert reread.skills["s"].source == source


@pytest.mark.parametrize(
    ("given", "kept", "secret"),
    [
        ("//alice:SECRET@host.example/o/r#v1", "//host.example/o/r#v1", "SECRET"),
        ("https://alice:CAN[ARY@host.example/o/r#v1", "https://host.example/o/r#v1", "CAN[ARY"),
        ("https://alice:PRIVATE\tCANARY@host.example/o/r", "https://host.example/o/r", "CANARY"),
        ("alice:PRIVATE\tCANARY@host.example/o/r#v1", "host.example/o/r#v1", "CANARY"),
        ("alice:PRIVATE CANARY@host.example/o/r#v1", "host.example/o/r#v1", "CANARY"),
        ("alice:PRIVATE\x07CANARY@host.example/o/r#v1", "host.example/o/r#v1", "CANARY"),
    ],
    ids=[
        "network-path",
        "unparseable-authority",
        "tab-in-password",
        "scheme-less-tab-in-password",
        "scheme-less-space-in-password",
        "scheme-less-control-in-password",
    ],
)
def test_a_credential_never_reaches_the_saved_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, given: str, kept: str, secret: str
) -> None:
    """Userinfo goes wherever its shape is, even where ``urlsplit`` cannot parse the
    URL or drops a byte of it; the host, path and ref are kept byte for byte."""
    from click.testing import CliRunner

    from apm_cli.cli import cli
    from apm_cli.personal import store
    from apm_cli.personal.plan import _parse

    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))

    saved = CliRunner().invoke(cli, ["profile", "save", "mine", given])
    on_disk = store.profile_path("mine").read_bytes()
    recorded = _parse(given, None, ref=SimpleNamespace(is_local=False)).source
    reread = store._parse_profile(
        {"skills": {"s": {"source": given, "dirs": {}}}, "files": {}, "state": "applied"}
    )

    assert saved.exit_code == 0, saved.output
    assert b"alice" not in on_disk and secret.encode() not in on_disk, on_disk
    assert secret not in saved.output, saved.output
    assert store.load_profile("mine").sources == (kept,)
    assert recorded == kept and reread.skills["s"].source == kept
    shown = store.display_source(given)
    assert "alice" not in shown and secret not in shown, shown


@pytest.mark.parametrize(
    "given", ["https://u:1234/Rest0q@h.example", "https://u:1234/Rest0q@h.example/o/r#v1"]
)
def test_a_port_shaped_password_is_masked_on_display(given: str) -> None:
    """``u:1234`` reads as host:port to storage, which keeps it as written; display
    masks it through the authority heuristic, so the password never renders."""
    from apm_cli.personal.store import display_source

    shown = display_source(given)
    assert "Rest0q" not in shown and "u:1234" not in shown, shown


@pytest.mark.parametrize(
    "given",
    [
        "ghp_PRIVATE_CANARY@host.example/o/r#v1",
        "alice:pa@ss@host.example/o/r#v1",
        "alice:PRIVATE\tCANARY@host.example/o/r#v1",
        "alice:PRIVATE CANARY@host.example/o/r#v1",
    ],
)
def test_scheme_less_userinfo_never_reaches_display(given: str) -> None:
    from apm_cli.utils.credential_rendering import redact_url_userinfo

    shown = redact_url_userinfo(given)
    assert shown.startswith("host.example/o/r"), shown
    assert "CANARY" not in shown and "pa@" not in shown and "ss@" not in shown


def test_conflicting_ref_values_are_masked_in_the_problem() -> None:
    problems: list[str] = []
    allow_all = SimpleNamespace(denial=lambda _pkg: None, unpinned=lambda _refs: [])
    # The first source is unpinned, so nothing is fetched; the second conflicts.
    sources = ["acme/review", "acme/review#token=S3CR3T-REF-6507"]
    resolve_tree(sources, Path("."), allow_all, problems)
    assert any("conflicting versions" in problem for problem in problems), problems
    assert all("S3CR3T-REF-6507" not in problem for problem in problems), problems


def test_two_servers_on_different_ports_never_conflict() -> None:
    problems: list[str] = []
    deny_all = SimpleNamespace(
        denial=lambda _pkg: "denied before any fetch", unpinned=lambda _refs: []
    )
    sources = ["git.example:8443/org/repo#v1", "git.example:9443/org/repo#v2"]
    resolve_tree(sources, Path("."), deny_all, problems)
    assert problems == ["denied before any fetch", "denied before any fetch"], problems


def test_a_failing_fetch_never_echoes_a_ref_value(monkeypatch: pytest.MonkeyPatch) -> None:
    """The downloader's own message repeats the reference; its values stay masked."""
    monkeypatch.setenv("PROXY_REGISTRY_ONLY", "1")
    for name in ("PROXY_REGISTRY_URL", "ARTIFACTORY_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    problems: list[str] = []
    allow_all = SimpleNamespace(denial=lambda _pkg: None, unpinned=lambda _refs: [])
    try:
        resolve_tree(["acme/review#sig=PRIVATE_VALUE"], Path("."), allow_all, problems)
    except ProfileError as exc:
        problems.append(str(exc))
    assert problems, "the fetch must fail"
    assert all("PRIVATE_VALUE" not in problem for problem in problems), problems


def test_an_upper_case_bin_folder_follows_the_executables_policy(tmp_path: Path) -> None:
    """``BIN`` is ``bin`` on a case-insensitive volume: withheld when bin/ is."""
    from apm_cli.personal.plan import _source_files

    skill = tmp_path / "my-a"
    (skill / "BIN").mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: my-a\ndescription: d.\n---\nA\n")
    (skill / "BIN" / "tool.sh").write_text("echo hi\n")
    problems: list[str] = []
    notes: list[str] = []
    files = _source_files("my-a", skill, problems, notes, "bin_deploy.deny_all")
    assert problems == []
    assert [f.relative_to(skill).as_posix() for f in files] == ["SKILL.md"]
    assert any("BIN/ not deployed" in note for note in notes), notes


def test_a_pinned_constraint_refusal_never_echoes_a_ref_value() -> None:
    """The pinned-constraint finding names the branch; its values stay masked."""
    from apm_cli.personal.plan import _Policy
    from apm_cli.policy.schema import DependencyPolicy

    policy = _Policy.__new__(_Policy)
    policy.policy = SimpleNamespace(
        enforcement="block", dependencies=DependencyPolicy(require_pinned_constraint=True)
    )
    policy.logger = None
    problems: list[str] = []
    resolve_tree(["acme/review#token=S3CR3T-PIN"], Path("."), policy, problems)
    assert any("dependency-pinned-constraint" in problem for problem in problems), problems
    assert all("S3CR3T-PIN" not in problem for problem in problems), problems
