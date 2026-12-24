"""Regression trap: root help and light commands must not import heavy verbs.

``apm --help``, ``apm doctor --help``, and ``apm config get`` must not load
``install``, ``audit``, ``export_patch``, ``pack``, ``marketplace``, ``uninstall``, ``update``,
or ``prune``. Those modules load only when the matching verb is dispatched.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.utils.apm_launcher import (
    SHIPPED_ENTRY,
    apm_command,
    assert_entered,
    guarded_env,
    startup_env,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-cli-startup-import-budget")]

_FORBIDDEN_PREFIXES = (
    "apm_cli.commands.install",
    "apm_cli.commands.audit",
    "apm_cli.commands.export_patch",
    "apm_cli.commands.pack",
    "apm_cli.commands.marketplace",
    "apm_cli.commands.uninstall",
    "apm_cli.commands.update",
    "apm_cli.commands.prune",
)

_PROBE = r"""
import atexit
import json
import os
import sys
from pathlib import Path

def report_imports(report):
    loaded = sorted(
        m for m in sys.modules if any(m == p or m.startswith(p + '.') for p in {prefixes!r})
    )
    report.write_text(json.dumps(loaded), encoding="utf-8")

if report := os.environ.pop("APM_TEST_LOADED", None):
    atexit.register(report_imports, Path(report))
"""


def _run_probe(tmp_path: Path, argv: list[str], expect: str) -> tuple[int, str, bool]:
    report = tmp_path / "loaded.txt"
    receipt = tmp_path / "entry.jsonl"
    env = guarded_env({**os.environ, "APM_TEST_LOADED": str(report)}, entry_log=receipt)
    result = subprocess.run(
        [*apm_command(instrumented=True), *argv],
        cwd=tmp_path,
        env=startup_env(env, _PROBE.format(prefixes=_FORBIDDEN_PREFIXES), tmp_path / "probe"),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert assert_entered(receipt) == 1
    loaded = json.loads(report.read_text(encoding="utf-8"))
    return result.returncode, ",".join(loaded), expect in result.stdout


def test_importing_cli_does_not_load_heavyweight_commands():
    code = (
        "import importlib, sys; "
        "importlib.import_module('apm_cli.cli'); "
        "print(','.join(sorted(m for m in sys.modules if any("
        "m == p or m.startswith(p + '.') for p in "
        f"{_FORBIDDEN_PREFIXES!r}))))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""


def test_root_help_does_not_load_heavyweight_commands(tmp_path: Path) -> None:
    exit_code, loaded, output_ok = _run_probe(tmp_path, ["--help"], "Commands:")
    assert exit_code == 0
    assert loaded == ""
    assert output_ok


def test_root_help_lists_lazy_verbs(tmp_path: Path) -> None:
    receipt = tmp_path / "entry.jsonl"
    result = subprocess.run(
        [*apm_command(instrumented=True), "--help"],
        cwd=tmp_path,
        env=guarded_env(os.environ, entry_log=receipt),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert assert_entered(receipt) == 1
    for verb in ("install", "audit", "pack", "marketplace", "uninstall", "update"):
        assert f"\n  {verb} " in result.stdout or f"\n  {verb}\n" in result.stdout


def test_doctor_help_does_not_load_heavyweight_commands(tmp_path: Path) -> None:
    exit_code, loaded, output_ok = _run_probe(tmp_path, ["doctor", "--help"], "Usage:")
    assert exit_code == 0
    assert loaded == ""
    assert output_ok


def test_config_get_does_not_load_heavyweight_commands(tmp_path: Path) -> None:
    exit_code, loaded, output_ok = _run_probe(
        tmp_path, ["config", "get", "auto-integrate"], "auto-integrate:"
    )
    assert exit_code == 0
    assert loaded == ""
    assert output_ok


def test_install_help_does_load_install_command(tmp_path: Path) -> None:
    exit_code, loaded, output_ok = _run_probe(tmp_path, ["install", "--help"], "Usage:")
    assert exit_code == 0
    assert "apm_cli.commands.install" in loaded.split(",")
    assert output_ok


def _root_stubs():
    from apm_cli.cli import _LazyCommand, cli

    return {name: cmd for name, cmd in cli.commands.items() if isinstance(cmd, _LazyCommand)}


def test_every_root_verb_is_a_lazy_stub():
    from apm_cli.cli import cli

    assert set(_root_stubs()) == set(cli.commands)


def test_dispatching_a_verb_keeps_the_root_registry_lazy():
    """In-process dispatch must not swap stubs out of the shared root group."""
    from click.testing import CliRunner

    from apm_cli.cli import _LazyCommand, cli

    result = CliRunner().invoke(cli, ["config", "--help"])

    assert result.exit_code == 0, result.output
    assert all(isinstance(cmd, _LazyCommand) for cmd in cli.commands.values())
    stub = cli.commands["config"]
    assert stub.resolved() is stub.resolved()


def test_lazy_stub_short_help_matches_resolved_command():
    mismatches: list[str] = []
    for name, stub in _root_stubs().items():
        real = stub.resolve()
        if stub.hidden != real.hidden:
            mismatches.append(f"{name}: hidden stub={stub.hidden} real={real.hidden}")
        for limit in (20, 45, 74, 120, 10_000):
            stub_short = stub.get_short_help_str(limit)
            real_short = real.get_short_help_str(limit)
            if stub_short != real_short:
                mismatches.append(f"{name}@{limit}: stub={stub_short!r} real={real_short!r}")
    assert not mismatches, "Lazy stub short_help drifted from the real command: " + "; ".join(
        mismatches
    )


def test_root_help_from_stubs_matches_resolved_commands(tmp_path: Path) -> None:
    code = r"""
import os
from importlib.metadata import entry_points

expected = os.environ.pop("APM_TEST_EXPECTED_ENTRY", None)
if expected:
    from apm_cli.cli import cli

    entry, = entry_points(group="console_scripts", name="apm")
    assert entry.value == expected
    main = entry.load()
    format_help = cli.format_help
    def observe_width(ctx, formatter):
        print(f"===HELP==={formatter.width}")
        return format_help(ctx, formatter)

    cli.format_help = observe_width
    for eager in (False, True):
        if eager:
            for name, cmd in list(cli.commands.items()):
                cli.commands[name] = cmd.resolve()
        for width in (40, 80, 200):
            cli.context_settings["terminal_width"] = width
            if eager and width == 200:
                break  # The console script performs the sixth dispatch itself.
            try:
                main()
            except SystemExit as exc:
                assert not exc.code, exc.code
"""
    receipt = tmp_path / "entry.jsonl"
    env = guarded_env({**os.environ, "APM_TEST_EXPECTED_ENTRY": SHIPPED_ENTRY}, entry_log=receipt)
    result = subprocess.run(
        [*apm_command(instrumented=True), "--help"],
        cwd=tmp_path,
        env=startup_env(env, code, tmp_path / "probe", after_chain=True),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert assert_entered(receipt) == 1
    assert json.loads(receipt.read_text(encoding="utf-8"))["invocations"] == 6
    assert not result.stderr, result.stderr
    outputs = result.stdout.split("===HELP===")[1:]
    assert [out.partition("\n")[0] for out in outputs] == ["40", "80", "200"] * 2
    assert all("Commands:" in output for output in outputs)
    # Windows names the program apm.exe from the probe's argv[0] but apm in the
    # console script's own dispatch; the program name is not what this compares.
    outputs = [output.replace("Usage: apm.exe ", "Usage: apm ") for output in outputs]
    assert outputs[:3] == outputs[3:]


def test_shell_complete_does_not_load_heavyweight_commands():
    code = (
        "import sys\n"
        "from click.core import Context\n"
        "from apm_cli.cli import cli\n"
        "items = cli.shell_complete(Context(cli), '')\n"
        "print('COUNT', len(items))\n"
        "print('LOADED', ','.join(sorted(m for m in sys.modules if any("
        "m == p or m.startswith(p + '.') for p in "
        f"{_FORBIDDEN_PREFIXES!r}))))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    count_line = next(line for line in result.stdout.splitlines() if line.startswith("COUNT "))
    loaded_line = next(line for line in result.stdout.splitlines() if line.startswith("LOADED "))
    assert int(count_line.split(" ", 1)[1]) > 0
    assert loaded_line == "LOADED "


# Modules a local ``apm install`` never runs: other verbs, the package-registry
# HTTP stack, bundle pack/unpack and the marketplace builder (#5838).
_INSTALL_FORBIDDEN_PREFIXES = (
    "apm_cli.commands.deps",
    "apm_cli.commands.audit",
    "apm_cli.commands.pack",
    "apm_cli.deps.registry.client",
    "apm_cli.deps.registry.resolver",
    "apm_cli.bundle.packer",
    "apm_cli.bundle.unpacker",
    "apm_cli.bundle.plugin_exporter",
    "apm_cli.marketplace.builder",
)
# Recorded on CPython 3.12 for #5838: 272 apm_cli modules (main before: 377).
# +1: #6619 remediation catalog split (same code, +1 module object). The only module
# added to install's import set is apm_cli.core.remediation_install_policy, the
# install/policy part of core/remediation.py; 13 install-path modules import its
# entries at module scope. Ratchet back to 290 if a later change makes the part lazy.
# +1: #7573 install/scope_guards.py, the APM_HOME refusal both install entry points wrap
# (stdlib + click only). Ratchet back to 291 if it moves into a module install loads.
# +1: #7854 remediation catalog split (same code, +1 module object): the lockfile and
# deployed-state part, apm_cli.core.remediation_lockfile_state, which core/remediation.py
# imports in place. Ratchet back to 292 if a later change makes the part lazy.
_INSTALL_APM_MODULE_BUDGET = 293


def test_importing_the_install_verb_stays_within_its_import_budget():
    code = (
        "import sys, apm_cli.cli, apm_cli.commands.install\n"
        "own = sorted(m for m in sys.modules if m == 'apm_cli' or m.startswith('apm_cli.'))\n"
        "print('COUNT', len(own))\n"
        "print('LOADED', ','.join(m for m in own if any("
        "m == p or m.startswith(p + '.') for p in "
        f"{_INSTALL_FORBIDDEN_PREFIXES!r})))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    lines = dict(line.split(" ", 1) for line in result.stdout.splitlines() if " " in line)
    loaded = result.stdout.split("LOADED", 1)[1].strip()
    assert loaded == "", f"importing install loaded {loaded}"
    assert int(lines["COUNT"]) <= _INSTALL_APM_MODULE_BUDGET, (
        f"importing install loaded {lines['COUNT']} apm_cli modules "
        f"(budget {_INSTALL_APM_MODULE_BUDGET})"
    )


_SURFACE = Path(__file__).parent / "data" / "lazy_export_surface.json"


def test_lazy_packages_keep_every_re_export_of_main():
    """Each name ``from apm_cli.<pkg> import <Name>`` served on main still resolves,
    to the submodule's own object, in a fresh process (no eager import helps)."""
    packages = json.loads(_SURFACE.read_text(encoding="utf-8"))["packages"]
    code = (
        "import importlib, json, sys\n"
        "packages = json.loads(sys.argv[1])\n"
        "bad = []\n"
        "for pkg, names in packages.items():\n"
        "    for name, sub in names.items():\n"
        "        got = getattr(importlib.import_module(pkg), name, None)\n"
        "        if got is None or got is not getattr(importlib.import_module(pkg + '.' + sub), name):\n"
        "            bad.append(pkg + '.' + name)\n"
        "print('BAD', ','.join(bad))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, json.dumps(packages)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert sum(len(names) for names in packages.values()) == 119
    assert result.stdout.strip() == "BAD", result.stdout


def test_deps_stub_resolves_the_deps_group():
    """``apm_cli.commands`` no longer re-exports the ``deps`` group; the root stub
    loads it from ``apm_cli.commands.deps`` (the one intended surface change)."""
    import click

    from apm_cli.cli import cli

    assert isinstance(cli.commands["deps"].resolve(), click.Group)


def test_install_path_injects_tls_trust_before_any_http_client_loads():
    """The CLI injects truststore at import, before the lazily loaded registry
    HTTP client module exists, and a client built afterwards uses it."""
    code = (
        "import ssl, sys\n"
        "import apm_cli.cli, apm_cli.commands.install\n"
        "import truststore\n"
        "print('AT_IMPORT', ssl.SSLContext is truststore.SSLContext)\n"
        "from apm_cli.core.tls_trust import configure_process_tls_trust\n"
        "print('INJECTED', configure_process_tls_trust(), ssl.SSLContext is truststore.SSLContext)\n"
        "print('CLIENT_LOADED', 'apm_cli.deps.registry.client' in sys.modules)\n"
        "from apm_cli.deps.registry import RegistryClient\n"
        "import urllib3.util.ssl_\n"
        "context = urllib3.util.ssl_.create_urllib3_context()\n"
        "print('CONTEXT', isinstance(context, truststore.SSLContext), RegistryClient.__name__)\n"
    )
    env = {k: v for k, v in os.environ.items() if k != "APM_DISABLE_TRUSTSTORE"}
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env=env, check=False
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    # AT_IMPORT is read before any explicit configure call: the CLI import itself injected.
    assert lines == [
        "AT_IMPORT True",
        "INJECTED True True",
        "CLIENT_LOADED False",
        "CONTEXT True RegistryClient",
    ], result.stdout


def test_integration_dir_lists_its_exports_without_loading_them():
    """``dir(apm_cli.integration)`` names every lazy export and imports no integrator."""
    code = (
        "import sys, apm_cli.integration as pkg\n"
        "listed = set(dir(pkg))\n"
        "print('MISSING', sorted(set(pkg.__all__) - listed))\n"
        "print('LOADED', 'apm_cli.integration.skill_integrator' in sys.modules)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["MISSING []", "LOADED False"], result.stdout


def test_a_project_install_and_uninstall_never_load_the_user_link_preflight(
    tmp_path: Path,
) -> None:
    """#7285: the -g link preflight (apm_cli.utils.link_preflight) loads only for a -g
    command that pins links; a project install and uninstall never import it, closing
    included (path_security closes only a preflight that loaded)."""
    project = tmp_path / "project"
    (project / "hk" / ".apm" / "skills" / "s").mkdir(parents=True)
    (project / "hk" / "apm.yml").write_text("name: hk\nversion: 1.0.0\n", encoding="utf-8")
    (project / "hk" / ".apm" / "skills" / "s" / "SKILL.md").write_text(
        "---\nname: s\ndescription: d\n---\nS\n", encoding="utf-8"
    )
    (project / "apm.yml").write_text(
        "name: p\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - ./hk\n",
        encoding="utf-8",
    )
    (project / ".claude").mkdir()
    home = tmp_path / "home"
    home.mkdir()
    probe = _PROBE.format(prefixes=("apm_cli.utils.link_preflight",))
    for step, argv in enumerate((["install"], ["uninstall", "./hk"])):
        report = tmp_path / f"loaded-{step}.txt"
        receipt = tmp_path / f"entry-{step}.jsonl"
        base = {**os.environ, "HOME": str(home), "APM_HOME": str(home / ".apm-home")}
        env = guarded_env({**base, "APM_TEST_LOADED": str(report)}, entry_log=receipt)
        result = subprocess.run(
            [*apm_command(instrumented=True), *argv],
            cwd=project,
            env=startup_env(env, probe, tmp_path / f"probe-{step}"),
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert assert_entered(receipt) == 1
        assert json.loads(report.read_text(encoding="utf-8")) == [], argv
