"""Org policy mcp.require_pinned_version: root registry MCP servers pin an exact version (#5542).

Promise (reference/policy-schema.md): with ``mcp.require_pinned_version: true``
every registry MCP server the root apm.yml declares must name an exact
version; a missing, empty, ``latest``, range or wildcard version is a
violation routed through ``enforcement`` at ``apm install``, ``apm update``
and ``apm audit --ci``. The default changes nothing, self-defined servers are
not judged, and a child policy cannot turn the key off.

The installed CLI runs against a local MCP Registry v0.1 endpoint and an org
policy served at its repository's remote meaning by a scripted HTTPS proxy;
no network is used.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_mcp_registry import LocalMcpRegistry, LocalMcpRegistryFactory
from tests.utils.remote_policy_leaf import remote_policy_leaf

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-DOC-policy-mcp-require-pinned-version"),
]

_POLICY_SOURCE = "dev.azure.com/contoso/apm/apm-policy"
_POLICY_REMOTE = "https://dev.azure.com/contoso/project/_git/pinned-policy"
_CHECK = "mcp-pinned-version"
_SERVER = "io.example/pinned"
_HOST = "pinned.example.test"
_ENDPOINT = (_HOST, None)  # (hostname, port) of the server's remote URL
_URL = re.compile(r"https?://[^\s\"'<>,\]}]+")
_FIX = "declare an exact version such as 1.2.3"
_EXACT = {"exact": "1.2.3", "pre-release": "2.0.0-rc.1"}
# Each moving form, the version apm.yml declares (None: no version key) and its reason.
_MOVING = {
    "missing": (None, f"no version ({_FIX})"),
    "empty": ("", f"empty version ({_FIX})"),
    "latest": ("latest", f"'latest' moves ({_FIX})"),
    "caret": ("^1.2.3", f"version range '^1.2.3' ({_FIX})"),
    "tilde": ("~1.2.3", f"version range '~1.2.3' ({_FIX})"),
    "x": ("1.x", f"wildcard version '1.x' ({_FIX})"),
    "star": ("*", f"wildcard version '*' ({_FIX})"),
    "gte": (">=1.2.3", f"version range '>=1.2.3' ({_FIX})"),
    "or": ("1.2.3 || 2.0.0", f"version range '1.2.3 || 2.0.0' ({_FIX})"),
}


def _policy(enforcement: str = "block", **mcp: object) -> dict[str, object]:
    return {"name": "pinned-policy", "version": "1", "enforcement": enforcement, "mcp": mcp}


def _server_document() -> dict[str, object]:
    return {
        "name": _SERVER,
        "description": _SERVER,
        "version": "1.2.3",
        "remotes": [{"type": "streamable-http", "url": f"https://{_HOST}/mcp"}],
    }


def _entry(name: str, version: str | None) -> dict[str, str]:
    return {"name": name} if version is None else {"name": name, "version": version}


_REMOTE_SEEDS: list[contextlib.ExitStack] = []


@pytest.fixture(autouse=True)
def _remote_policy_lifetime():
    """Keep each project's remote policy served until its test ends."""
    with contextlib.ExitStack() as stack:
        _REMOTE_SEEDS.append(stack)
        yield
        _REMOTE_SEEDS.pop()


class _Project:
    """One governed consumer project driven by the installed CLI."""

    def __init__(self, root: Path, binary: Path, registry: LocalMcpRegistry) -> None:
        self.isolated = IsolatedApmEnvironment.create(root / "scenario", base_env=dict(os.environ))
        self.root = self.isolated.work_root / "consumer"
        self.root.mkdir(parents=True)
        self.env = self.isolated.subprocess_env()
        self.env["APM_NON_INTERACTIVE"] = "1"
        self.env["MCP_REGISTRY_URL"] = registry.url
        self.env["MCP_REGISTRY_ALLOW_HTTP"] = "1"
        port = registry.url.rsplit(":", 1)[1]
        ports = [p for p in self.env.get("APM_TEST_LOOPBACK_PORTS", "").split(",") if p]
        self.env["APM_TEST_LOOPBACK_PORTS"] = ",".join([*ports, port])
        self.binary = binary
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=120)
        for argv in (
            ("git", "init", "--initial-branch=main"),
            ("git", "remote", "add", "origin", _POLICY_REMOTE),
        ):
            subprocess.run(
                argv, cwd=self.root, env=self.env, capture_output=True, check=True, timeout=30
            )
        (self.root / "org").mkdir()
        # The leaf is R's remote, never a local file at R (#6475).
        self.leaf = self.isolated.work_root / "remote-policy-leaf.yml"
        self.set_policy(_policy())
        self.env, self.proxy = _REMOTE_SEEDS[-1].enter_context(
            remote_policy_leaf(_POLICY_SOURCE, self.leaf, root / "remote-tls", self.env)
        )

    def set_policy(self, parent: dict[str, object], leaf_mcp: dict | None = None) -> None:
        """Write the org policy and the leaf that extends it (the leaf may set ``mcp``)."""
        dump_yaml(parent, self.root / "org" / "apm-policy.yml")
        body: dict[str, object] = {"name": "pinned-leaf", "extends": "org/apm-policy.yml"}
        if leaf_mcp is not None:
            body["mcp"] = leaf_mcp
        dump_yaml(body, self.leaf)

    def write_manifest(
        self, mcp: list[dict[str, object]] | None = None, dev_mcp: list | None = None
    ) -> bytes:
        manifest: dict[str, object] = {"name": "consumer", "version": "1.0.0"}
        manifest["targets"] = ["copilot"]
        if mcp:
            manifest["dependencies"] = {"mcp": mcp}
        if dev_mcp:
            manifest["devDependencies"] = {"mcp": dev_mcp}
        dump_yaml(manifest, self.root / "apm.yml")
        return (self.root / "apm.yml").read_bytes()

    def run(self, *args: str, scenario: str) -> CommandResult:
        return self.runner.run(args, cwd=self.root, env=self.env, scenario_id=scenario)

    def run_in_terminal(self, *args: str, answer: str) -> tuple[int, str]:
        """Run the installed CLI on a pseudo-terminal, typing *answer* at its prompt."""
        import pty
        import select

        master, slave = pty.openpty()
        env = {**self.env, "COLUMNS": "400"}
        proc = subprocess.Popen(
            [str(self.binary), *args],
            cwd=self.root,
            env=env,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            close_fds=True,
        )
        os.close(slave)
        os.write(master, answer.encode())
        chunks: list[bytes] = []
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if select.select([master], [], [], 0.5)[0]:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    chunk = b""
                if not chunk:
                    break
                chunks.append(chunk)
            elif proc.poll() is not None:
                break
        os.close(master)
        return proc.wait(timeout=30), b"".join(chunks).decode("utf-8", "replace")

    def audit(self, scenario: str) -> tuple[CommandResult, dict[str, object]]:
        """``apm audit --ci`` against the policy; it also seeds the policy cache install reads."""
        result = self.run(
            "audit",
            "--ci",
            "--no-drift",
            "--no-fail-fast",
            "--format",
            "json",
            "--policy",
            _POLICY_SOURCE,
            "--no-cache",
            scenario=scenario,
        )
        checks = {c["name"]: c for c in json.loads(result.stdout)["checks"]}
        return result, checks.get(_CHECK, {})

    def mcp_config_endpoints(self) -> set[tuple[str | None, int | None]]:
        """(hostname, port) of every URL the runtime MCP configs hold, parsed, not substring-matched."""
        return {
            (parsed.hostname, parsed.port)
            for base in (self.root, self.isolated.home)
            for path in base.rglob("*")
            if path.is_file()
            and path.name in ("mcp.json", ".mcp.json", "settings.json", "config.toml")
            and "apm_modules" not in path.parts
            for url in _URL.findall(path.read_text(encoding="utf-8"))
            for parsed in (urlparse(url),)
        }


def _every_form() -> list[dict[str, object]]:
    servers = [_entry(f"io.example/{form}", version) for form, (version, _) in _MOVING.items()]
    servers += [_entry(f"io.example/{form}", version) for form, version in _EXACT.items()]
    # A self-defined server has no registry version: the key does not judge it.
    servers.append({"name": "local-tool", "registry": False, "transport": "stdio", "command": "t"})
    return servers


_EXPECTED = [f"io.example/{form}: {reason}" for form, (_, reason) in _MOVING.items()]


@pytest.fixture
def registry(tmp_path: Path):
    with LocalMcpRegistryFactory(tmp_path / "registry").start(_server_document()) as served:
        yield served


def test_audit_ci_fails_every_moving_version_under_block_and_warns_under_warn(
    tmp_path: Path, apm_binary_path: Path, registry: LocalMcpRegistry
) -> None:
    project = _Project(tmp_path, apm_binary_path, registry)
    project.write_manifest(_every_form())

    project.set_policy(_policy(require_pinned_version=True))
    blocked, check = project.audit("pinned-version-audit-block")
    assert blocked.returncode == 1, blocked.stdout + blocked.stderr
    assert check["passed"] is False
    assert sorted(check["details"]) == sorted(_EXPECTED)

    project.set_policy(_policy("warn", require_pinned_version=True))
    warned, check = project.audit("pinned-version-audit-warn")
    assert check["passed"] is True, warned.stdout
    assert check["message"].endswith("(enforcement: warn)")
    assert sorted(check["details"]) == sorted(_EXPECTED)


def test_install_and_update_refuse_a_moving_version_and_admit_an_exact_pin(
    tmp_path: Path, apm_binary_path: Path, registry: LocalMcpRegistry
) -> None:
    project = _Project(tmp_path, apm_binary_path, registry)
    project.set_policy(_policy(require_pinned_version=True))
    manifest = project.write_manifest([_entry(_SERVER, "^1.2.3")])
    seeded, _check = project.audit("pinned-version-seed")
    assert seeded.returncode == 1, seeded.stdout + seeded.stderr

    for verb in ("install", "update"):
        refused = project.run(verb, scenario=f"pinned-version-{verb}-block")
        output = " ".join((refused.stdout + refused.stderr).split())
        assert refused.returncode != 0, output
        assert f"{_SERVER} -- version range '^1.2.3' ({_FIX})" in output
        assert (project.root / "apm.yml").read_bytes() == manifest
        assert _ENDPOINT not in project.mcp_config_endpoints()

    # warn: the install proceeds; the warning is the audit's (an MCP-only install
    # renders no warn-level policy findings for any mcp rule today).
    project.set_policy(_policy("warn", require_pinned_version=True))
    project.write_manifest([_entry(_SERVER, "latest")])
    seeded, check = project.audit("pinned-version-warn-seed")
    assert check["details"] == [f"{_SERVER}: 'latest' moves ({_FIX})"], seeded.stdout
    warned = project.run("install", scenario="pinned-version-install-warn")
    assert warned.returncode == 0, warned.stdout + warned.stderr
    assert _ENDPOINT in project.mcp_config_endpoints()

    project.set_policy(_policy(require_pinned_version=True))
    for form, version in _EXACT.items():
        project.write_manifest([_entry(_SERVER, version)])
        seeded, check = project.audit(f"pinned-version-{form}-seed")
        assert check["passed"] is True, seeded.stdout
        admitted = project.run("install", scenario=f"pinned-version-install-{form}")
        assert admitted.returncode == 0, admitted.stdout + admitted.stderr


def test_install_judges_every_root_declaration_of_a_server_as_audit_does(
    tmp_path: Path, apm_binary_path: Path, registry: LocalMcpRegistry
) -> None:
    """A pinned production entry must not hide a dev `latest` of the same server: install
    under block refuses it and audit agrees; the pinned-only control installs (#6590)."""
    project = _Project(tmp_path, apm_binary_path, registry)
    project.set_policy(_policy(require_pinned_version=True))
    manifest = project.write_manifest(
        [_entry(_SERVER, "1.2.3")], dev_mcp=[_entry(_SERVER, "latest")]
    )
    audited, check = project.audit("pinned-version-duplicate-audit")
    assert check["details"] == [f"{_SERVER}: 'latest' moves ({_FIX})"], audited.stdout

    refused = project.run("install", scenario="pinned-version-duplicate-install")
    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode != 0, output
    assert f"{_SERVER} -- 'latest' moves ({_FIX})" in output
    assert (project.root / "apm.yml").read_bytes() == manifest
    assert _ENDPOINT not in project.mcp_config_endpoints()

    project.write_manifest([_entry(_SERVER, "1.2.3")], dev_mcp=[_entry(_SERVER, "1.2.3")])
    project.audit("pinned-version-duplicate-control-seed")
    admitted = project.run("install", scenario="pinned-version-duplicate-control")
    assert admitted.returncode == 0, admitted.stdout + admitted.stderr

    # With a lockfile, audit's MCP view keeps one entry per server; the pin check
    # still judges every root declaration.
    assert (project.root / "apm.lock.yaml").exists()
    project.write_manifest([_entry(_SERVER, "1.2.3")], dev_mcp=[_entry(_SERVER, "latest")])
    locked, check = project.audit("pinned-version-duplicate-locked-audit")
    assert locked.returncode == 1, locked.stdout + locked.stderr
    assert check["details"] == [f"{_SERVER}: 'latest' moves ({_FIX})"], locked.stdout


def test_install_mcp_with_an_exact_mcp_version_passes_the_pin_rule(
    tmp_path: Path, apm_binary_path: Path, registry: LocalMcpRegistry
) -> None:
    """`apm install --mcp NAME --mcp-version 1.2.3` declares an exact version, so the
    pre-write policy check must judge that version, not an empty one (#6590)."""
    project = _Project(tmp_path, apm_binary_path, registry)
    project.set_policy(_policy(require_pinned_version=True))
    project.write_manifest()
    project.audit("pinned-version-mcp-flag-seed")

    pinned = project.run(
        "install", "--mcp", _SERVER, "--mcp-version", "1.2.3", scenario="pinned-version-mcp-flag"
    )
    assert pinned.returncode == 0, pinned.stdout + pinned.stderr
    assert _ENDPOINT in project.mcp_config_endpoints()


def test_install_mcp_judges_only_the_server_it_adds(
    tmp_path: Path, apm_binary_path: Path, registry: LocalMcpRegistry
) -> None:
    """`apm install --mcp NAME --mcp-version 1.2.3` adds one server: an unrelated unpinned
    root server does not refuse it on any gate, and audit still reports that one (#6590)."""
    other = "io.example/other"
    project = _Project(tmp_path, apm_binary_path, registry)
    project.set_policy(_policy(require_pinned_version=True))
    project.write_manifest([_entry(other, "latest")])
    project.audit("pinned-version-named-seed")

    added = project.run(
        "install", "--mcp", _SERVER, "--mcp-version", "1.2.3", scenario="pinned-version-named"
    )
    assert added.returncode == 0, added.stdout + added.stderr
    assert _ENDPOINT in project.mcp_config_endpoints()

    audited, check = project.audit("pinned-version-named-audit")
    assert check["details"] == [f"{other}: 'latest' moves ({_FIX})"], audited.stdout
    full = project.run("install", scenario="pinned-version-named-full")
    output = " ".join((full.stdout + full.stderr).split())
    assert full.returncode != 0, output
    assert f"{other} -- 'latest' moves ({_FIX})" in output


def test_install_mcp_judges_the_server_as_apm_yml_will_declare_it(
    tmp_path: Path, apm_binary_path: Path, registry: LocalMcpRegistry
) -> None:
    """`apm install --mcp X --mcp-version 1.2.3` must not pass a dev `latest` of X that
    the write keeps: block refuses before any write, as audit does; without it, the
    same command is admitted (#6590)."""
    project = _Project(tmp_path, apm_binary_path, registry)
    project.set_policy(_policy(require_pinned_version=True))
    manifest = project.write_manifest(
        [_entry(_SERVER, "1.2.3")], dev_mcp=[_entry(_SERVER, "latest")]
    )
    project.audit("pinned-version-prospective-seed")

    refused = project.run(
        "install",
        "--mcp",
        _SERVER,
        "--mcp-version",
        "1.2.3",
        "--force",
        scenario="pinned-version-prospective",
    )
    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode != 0, output
    assert f"{_SERVER} -- 'latest' moves ({_FIX})" in output
    assert (project.root / "apm.yml").read_bytes() == manifest
    assert _ENDPOINT not in project.mcp_config_endpoints()

    project.write_manifest([_entry(_SERVER, "1.2.3")])
    project.audit("pinned-version-prospective-control-seed")
    admitted = project.run(
        "install",
        "--mcp",
        _SERVER,
        "--mcp-version",
        "1.2.3",
        "--force",
        scenario="pinned-version-prospective-control",
    )
    assert admitted.returncode == 0, admitted.stdout + admitted.stderr


def test_a_dry_run_previews_the_pin_rule_without_a_pipeline(
    tmp_path: Path, apm_binary_path: Path, registry: LocalMcpRegistry
) -> None:
    """An MCP-only `apm install --dry-run` previews the pin rule on the manifest's own
    declarations and writes nothing (#6590)."""
    project = _Project(tmp_path, apm_binary_path, registry)
    project.set_policy(_policy(require_pinned_version=True))
    manifest = project.write_manifest([_entry(_SERVER, "latest")])
    project.audit("pinned-version-dry-run-seed")

    preview = project.run("install", "--dry-run", scenario="pinned-version-dry-run")
    output = " ".join((preview.stdout + preview.stderr).split())
    assert "Traceback" not in output, output
    assert f"Would be blocked by policy: {_SERVER} -- 'latest' moves ({_FIX})" in output, output
    assert (project.root / "apm.yml").read_bytes() == manifest
    assert _ENDPOINT not in project.mcp_config_endpoints()


@pytest.mark.skipif(sys.platform == "win32", reason="pty.openpty is POSIX-only")
def test_a_declined_mcp_replacement_judges_the_declaration_it_keeps(
    tmp_path: Path, apm_binary_path: Path, registry: LocalMcpRegistry
) -> None:
    """Answering no to the replace prompt of `apm install --mcp X --mcp-version 1.2.3`
    keeps X@latest in apm.yml, so block refuses it before integration, as audit does
    (#6590)."""
    project = _Project(tmp_path, apm_binary_path, registry)
    project.set_policy(_policy(require_pinned_version=True))
    manifest = project.write_manifest([_entry(_SERVER, "latest")])
    project.audit("pinned-version-declined-seed")

    returncode, output = project.run_in_terminal(
        "install", "--mcp", _SERVER, "--mcp-version", "1.2.3", answer="n\n"
    )
    output = " ".join(output.split())
    assert f"Replace MCP server '{_SERVER}'?" in output
    assert returncode != 0, output
    assert f"{_SERVER} -- 'latest' moves ({_FIX})" in output
    assert (project.root / "apm.yml").read_bytes() == manifest
    assert _ENDPOINT not in project.mcp_config_endpoints()


def test_the_default_judges_nothing_and_a_child_cannot_turn_it_off(
    tmp_path: Path, apm_binary_path: Path, registry: LocalMcpRegistry
) -> None:
    project = _Project(tmp_path, apm_binary_path, registry)
    project.write_manifest(_every_form())

    project.set_policy(_policy(deny=["io.example/denied"]))
    default, check = project.audit("pinned-version-default")
    assert check["passed"] is True, default.stdout
    assert not check.get("details")

    project.set_policy(
        _policy(require_pinned_version=True), leaf_mcp={"require_pinned_version": False}
    )
    child, check = project.audit("pinned-version-child-off")
    assert child.returncode == 1, child.stdout + child.stderr
    assert check["passed"] is False, child.stdout
    assert sorted(check["details"]) == sorted(_EXPECTED)


def test_a_misspelled_mcp_key_warns_and_names_the_intended_key(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A typo under mcp: would leave the pin rule off silently; the installed CLI warns,
    names the key it most likely meant, and the run goes on (#6590)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    policy = isolated.work_root / "apm-policy.yml"
    dump_yaml(_policy(deny=["io.example/denied"], require_pined_version=True), policy)
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=60)

    result = runner.run(
        ("policy", "status", "--check", "--policy-source", str(policy), "--json"),
        cwd=isolated.work_root,
        env=isolated.subprocess_env(),
        scenario_id="pinned-version-typo",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["warnings"] == [
        "Unknown policy key: 'mcp.require_pined_version' "
        "(ignored; did you mean 'mcp.require_pinned_version'?)"
    ]


def test_the_docs_say_the_key_judges_the_declared_string_and_is_not_a_fetch_pin() -> None:
    """Install fetches a registry server by name, so the reference page and the spec row
    must not let a reader take the key for a fetch pin (#6590, spec-guardian oci-blk-r1-1)."""
    docs = Path(__file__).resolve().parents[2] / "docs" / "src" / "content" / "docs"
    reference = (docs / "reference" / "policy-schema.md").read_text(encoding="utf-8")
    # Proposed amendments live in the editor's draft; v0.1 keeps its bytes (#6299).
    spec = (docs / "specs" / "openapm-editors-draft.md").read_text(encoding="utf-8")
    reference_row = next(
        line for line in reference.splitlines() if line.startswith("| `require_pinned_version`")
    )
    spec_row = next(
        line for line in spec.splitlines() if line.startswith("| `require_pinned_version`")
    )

    assert "declared version string only and is not a fetch pin" in reference_row
    assert "declared version string only" in spec_row
    assert "so it is not a fetch pin" in spec_row


def test_negative_control_project_scope_refuses_unpinned_and_user_scope_is_ungoverned(
    tmp_path: Path, apm_binary_path: Path, registry: LocalMcpRegistry
) -> None:
    """Project scope: an unpinned server is refused and the pinned one installs.
    User scope (-g): org policy does not govern it (enterprise/apm-policy.mdx), so the same
    unpinned install from inside the governed project proceeds and policy status says none."""
    project = _Project(tmp_path, apm_binary_path, registry)
    project.set_policy(_policy(require_pinned_version=True))
    manifest = project.write_manifest()
    project.audit("pinned-version-control-seed")

    refused = project.run("install", "--mcp", _SERVER, scenario="pinned-version-control-unpinned")
    output = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode != 0, output
    assert f"{_SERVER} -- no version ({_FIX})" in output
    assert (project.root / "apm.yml").read_bytes() == manifest
    assert _ENDPOINT not in project.mcp_config_endpoints()

    pinned = project.run(
        "install", "--mcp", _SERVER, "--mcp-version", "1.2.3", scenario="pinned-version-control"
    )
    assert pinned.returncode == 0, pinned.stdout + pinned.stderr
    assert _ENDPOINT in project.mcp_config_endpoints()

    status = project.run("policy", "status", "-g", scenario="pinned-version-control-user-status")
    assert status.returncode == 0, status.stdout + status.stderr
    assert "none" in status.stdout.lower(), status.stdout
    user = project.run("install", "-g", "--mcp", _SERVER, scenario="pinned-version-control-user")
    user_output = " ".join((user.stdout + user.stderr).split())
    assert user.returncode == 0, user_output
    assert _CHECK not in user_output and "no version" not in user_output
    user_manifest = (project.isolated.home / ".apm" / "apm.yml").read_text(encoding="utf-8")
    assert _SERVER in user_manifest
