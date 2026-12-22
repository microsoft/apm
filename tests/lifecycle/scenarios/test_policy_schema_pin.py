"""An org policy may name the OpenAPM policy schema it targets in ``$schema`` (#6626).

PROMISE: P-DOC-policy-schema-pin -- ``apm-policy.yml`` may carry ``$schema``
naming the published policy schema it targets. With no ``$schema``, or a known
one, a policy enforces exactly as before; a later minor of the supported major
enforces under this APM's rules and ``apm policy status`` warns once naming the
newer minor; an unknown major blocks every policy-reading command, whatever
``policy.fetch_failure_default`` says, with a message naming the supported
major; ``apm policy status`` shows the pin
(source: docs/src/content/docs/reference/policy-schema.md).
PROMISE: P-INV-I4 -- a policy pin never widens what install deploys.
PROMISE: P-INV-I7 -- a refused install names its cause and preserves state.

Each cell serves its own ``apm-policy.yml`` from its own org, so the shared
world policy variants stay untouched. Every refusal cell is paired with a
control that proves the fixture deploys what the refusal keeps out.
"""

from __future__ import annotations

import json
import re
import subprocess
from urllib.parse import urlparse

import pytest
import yaml

from tests.lifecycle import driver
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-DOC-policy-schema-pin", "P-INV-I4", "P-INV-I7"),
]

_SCHEMAS = "https://microsoft.github.io/apm/specs/schemas/"
KNOWN = f"{_SCHEMAS}policy-v0.1.schema.json"
LATER_MINOR = f"{_SCHEMAS}policy-v0.9.schema.json"
UNKNOWN_MAJOR = f"{_SCHEMAS}policy-2.0.0.schema.json"

# Restricts content types: an install of a skill + instruction package is refused.
_RESTRICTIVE = {
    "name": "pin",
    "version": "1.0",
    "enforcement": "block",
    "manifest": {"content_types": {"allow": ["skill"]}},
}
# An active policy (outcome found) whose one rule the package never meets:
# the same install deploys everything.
_PERMISSIVE = {
    "name": "pin",
    "version": "1.0",
    "enforcement": "block",
    "dependencies": {"deny": ["nobody/nothing"]},
}
_STATE_FILES = ("apm.yml", "apm.lock.yaml")
_NOTICE = (
    "policy uses schema 0.9, newer than this APM supports (0.1); "
    "unknown fields are ignored. "
    "Upgrade APM to a release that reads OpenAPM policy schema 0.9, or set $schema "
    "to https://microsoft.github.io/apm/specs/schemas/policy-v0.1.schema.json, "
    "a published policy schema this APM reads."
)


def _serve_policy(world, org: str, document: dict) -> None:
    """Serve *document* as ``<org>/.github/apm-policy.yml``; point the project at *org*."""
    tree = world.root / f"policy-src-{org}"
    tree.mkdir()
    (tree / "apm-policy.yml").write_text(yaml.safe_dump(document), encoding="utf-8")
    world.services.publish(f"{org}/.github", tree, tag=None)
    git = ("git", "-C", str(world.project))
    if not (world.project / ".git").exists():
        subprocess.run((*git, "init", "-q", "--initial-branch=main"), env=world.env, check=True)
    remotes = subprocess.run(
        (*git, "remote"), env=world.env, capture_output=True, text=True, check=True
    ).stdout.split()
    verb = "set-url" if "origin" in remotes else "add"
    url = f"https://github.com/{org}/consumer.git"
    subprocess.run((*git, "remote", verb, "origin", url), env=world.env, check=True)


def _pinned(document: dict, schema: str | None) -> dict:
    return document if schema is None else {"$schema": schema, **document}


def _package(world) -> str:
    """One package carrying a skill and an instruction."""
    factory = LocalPackageFactory(world.root / "pin-pkg")
    package = factory.create("t-pinned", version="1.0.0")
    factory.add_skill(
        package, "t-pinned", "---\nname: t-pinned\ndescription: t-pinned.\n---\n\nUse it.\n"
    )
    factory.add_instruction(
        package, "t-pinned", '---\napplyTo: "**"\n---\n\nKeep the pinned instruction.\n'
    )
    return str(package.root)


def _deployed(world) -> list[str]:
    """Every deployed file of the package, outside ``apm_modules``."""
    return sorted(
        path.relative_to(world.project).as_posix()
        for path in world.project.rglob("t-pinned*")
        if path.is_file() and "apm_modules" not in path.parts
    )


def _state(world) -> dict[str, bytes | None]:
    project = world.project
    return {
        name: (project / name).read_bytes() if (project / name).exists() else None
        for name in _STATE_FILES
    }


def _set_fetch_failure_default(world, value: str) -> None:
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["policy"] = {**(data.get("policy") or {}), "fetch_failure_default": value}
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _text(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _lines(result, org: str) -> list[str]:
    """Output lines with the serving org's name and elapsed times normalized."""
    text = (result.stdout + "\n" + result.stderr).replace(org, "<org>")
    text = re.sub(r"\b\d+(\.\d+)?s\b", "<t>s", text)
    return [re.sub(r"\s+", " ", line).strip() for line in text.splitlines() if line.strip()]


def _urls(text: str) -> list[str]:
    return [token.strip("()'\".,;") for token in text.split() if "://" in token]


def _table_value(output: str, field: str) -> str:
    """The Value cell of *field* in a rendered status table, folded lines joined."""
    value, inside = [], False
    for line in output.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) != 2:
            inside = False if inside and line.strip().startswith("+") else inside
            continue
        if cells[0] == field:
            inside = True
        elif cells[0]:
            inside = False
        if inside:
            value.append(cells[1])
    return "".join(value)


def _assert_ascii(result) -> None:
    for stream in (result.stdout, result.stderr):
        assert all(" " <= ch <= "~" or ch in "\n\r\t" for ch in stream), stream


def _install(world, org: str, document: dict, spec: str):
    _serve_policy(world, org, document)
    before = _state(world)
    result = driver.run(world, ["install", spec])
    _assert_ascii(result)
    return result, before


def _status_json(world) -> dict:
    result = driver.run(world, ["policy", "status", "--json"])
    assert result.returncode == 0, _text(result)
    _assert_ascii(result)
    return json.loads(result.stdout)


# -- no $schema and a known $schema: verdicts identical ---------------------------


def test_a_known_pin_refuses_exactly_as_the_unpinned_policy(lifecycle_world) -> None:
    """The same restrictive policy, unpinned then pinned to v0.1: same exit, state, output."""
    world = lifecycle_world
    spec = _package(world)
    unpinned, before = _install(world, "policy-pin-none", _RESTRICTIVE, spec)
    assert unpinned.returncode == 1, _text(unpinned)
    assert _deployed(world) == [], _text(unpinned)
    assert _state(world) == before, "a refused install changed apm.yml or the lock"

    pinned, before = _install(world, "policy-pin-known", _pinned(_RESTRICTIVE, KNOWN), spec)
    assert pinned.returncode == unpinned.returncode, _text(pinned)
    assert _deployed(world) == [], _text(pinned)
    assert _state(world) == before, "a refused install changed apm.yml or the lock"
    assert _lines(pinned, "policy-pin-known") == _lines(unpinned, "policy-pin-none")
    assert "$schema" not in _text(pinned), _text(pinned)
    assert "newer than this APM" not in _text(pinned), _text(pinned)


def test_a_known_pin_deploys_exactly_as_the_unpinned_policy(lifecycle_world) -> None:
    """Control: a permissive policy pinned to v0.1 deploys what the unpinned one does."""
    world = lifecycle_world
    spec = _package(world)
    pinned, _ = _install(world, "policy-pin-known-ok", _pinned(_PERMISSIVE, KNOWN), spec)
    assert pinned.returncode == 0, _text(pinned)
    deployed = _deployed(world)
    assert any(path.endswith(".instructions.md") for path in deployed), deployed
    assert "$schema" not in _text(pinned), _text(pinned)
    assert "newer than this APM" not in _text(pinned), _text(pinned)


# -- a later minor of the supported major: enforced, one notice --------------------


def test_a_later_minor_pin_is_enforced_with_one_notice(lifecycle_world) -> None:
    """A policy pinned to v0.9 is enforced under this APM's v0.1 rules; status says so once."""
    world = lifecycle_world
    spec = _package(world)
    result, before = _install(world, "policy-pin-minor", _pinned(_RESTRICTIVE, LATER_MINOR), spec)
    assert result.returncode == 1, _text(result)
    assert _deployed(world) == [], _text(result)
    assert _state(world) == before, "a refused install changed apm.yml or the lock"
    assert "content_types" in _text(result), _text(result)
    # Install itself says once that enforcement may be partial.
    notices = [line for line in _lines(result, "policy-pin-minor") if _NOTICE in line]
    assert notices == [f"[!] {_NOTICE}"], _lines(result, "policy-pin-minor")
    report = _status_json(world)
    assert report["outcome"] == "found", report
    assert report["schema_pin"] == LATER_MINOR, report
    assert len(report["warnings"]) == 1, report
    assert "0.9" in report["warnings"][0] and "0.1" in report["warnings"][0], report


def test_a_later_minor_pin_still_deploys_what_it_allows(lifecycle_world) -> None:
    """Control: a permissive v0.9 policy is applied, not refused."""
    world = lifecycle_world
    spec = _package(world)
    result, _ = _install(world, "policy-pin-minor-ok", _pinned(_PERMISSIVE, LATER_MINOR), spec)
    assert result.returncode == 0, _text(result)
    assert any(path.endswith(".instructions.md") for path in _deployed(world)), _text(result)
    notices = [line for line in _lines(result, "policy-pin-minor-ok") if _NOTICE in line]
    assert notices == [f"[!] {_NOTICE}"], _lines(result, "policy-pin-minor-ok")


# -- an unknown major: fails closed whatever fetch_failure_default says ------------


@pytest.mark.parametrize("fetch_failure_default", [None, "warn", "block"])
def test_an_unknown_major_pin_blocks_the_install(lifecycle_world, fetch_failure_default) -> None:
    """A permissive policy pinned to 1.0.0 blocks: this APM cannot read that contract."""
    world = lifecycle_world
    if fetch_failure_default is not None:
        _set_fetch_failure_default(world, fetch_failure_default)
    spec = _package(world)
    result, before = _install(world, "policy-pin-major", _pinned(_PERMISSIVE, UNKNOWN_MAJOR), spec)
    assert result.returncode == 1, _text(result)
    assert _deployed(world) == [], _text(result)
    assert _state(world) == before, "a blocked install changed apm.yml or the lock"
    text = _text(result)
    assert "major 0" in text and "major 1" in text, text
    assert "upgrade apm" in text.lower(), text
    named = [urlparse(url) for url in _urls(text)]
    assert any(url.path.endswith("/policy-2.0.0.schema.json") for url in named), text


def test_an_unknown_major_pin_is_skipped_by_no_policy(lifecycle_world) -> None:
    """``--no-policy`` still skips org policy, so the unreadable pin does not apply."""
    world = lifecycle_world
    spec = _package(world)
    _serve_policy(world, "policy-pin-major-off", _pinned(_PERMISSIVE, UNKNOWN_MAJOR))
    result = driver.run(world, ["install", spec, "--no-policy"])
    assert result.returncode == 0, _text(result)
    assert any(path.endswith(".instructions.md") for path in _deployed(world)), _text(result)


# -- apm policy status shows the pin -----------------------------------------------


def test_policy_status_shows_the_pinned_contract(lifecycle_world) -> None:
    """Table and JSON name the pin, fresh and again when served from the policy cache."""
    world = lifecycle_world
    _serve_policy(world, "policy-pin-status", _pinned(_PERMISSIVE, KNOWN))
    table = driver.run(world, ["policy", "status"])
    assert table.returncode == 0, _text(table)
    _assert_ascii(table)
    rows = [line for line in table.stdout.splitlines() if "Schema pin" in line]
    assert len(rows) == 1, table.stdout
    shown = urlparse(_table_value(table.stdout, "Schema pin"))
    assert (shown.hostname, shown.path) == (urlparse(KNOWN).hostname, urlparse(KNOWN).path)
    for report in (_status_json(world), _status_json(world)):
        assert report["outcome"] == "found", report
        assert report["schema_pin"] == KNOWN, report


def test_policy_status_of_an_unpinned_policy_has_no_pin(lifecycle_world) -> None:
    """Control: an unpinned policy's status carries no pin row or key."""
    world = lifecycle_world
    _serve_policy(world, "policy-pin-status-none", _PERMISSIVE)
    table = driver.run(world, ["policy", "status"])
    assert table.returncode == 0, _text(table)
    assert "Schema pin" not in table.stdout, table.stdout
    report = _status_json(world)
    assert report["outcome"] == "found", report
    assert "schema_pin" not in report, report


def test_policy_status_reports_an_unknown_major(lifecycle_world) -> None:
    """``policy status --check`` fails on an unreadable pin and names the supported major."""
    world = lifecycle_world
    _serve_policy(world, "policy-pin-status-major", _pinned(_PERMISSIVE, UNKNOWN_MAJOR))
    result = driver.run(world, ["policy", "status", "--json", "--check"])
    assert result.returncode == 1, _text(result)
    report = json.loads(result.stdout)
    assert report["outcome"] == "unsupported_schema", report
    assert "major 0" in report["error"], report


# -- #6638 slice (record 7748858145): required minor, nested unknown keys ----------


def _selected_file(world, name: str, document: dict) -> None:
    """Select a local policy file: no network is involved in reading it."""
    path = world.root / name
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    world.env["APM_POLICY_SOURCE"] = str(path)


def _required(document: dict, schema: str) -> dict:
    return {"$schema": schema, "schema_required": True, **document}


def test_a_required_newer_minor_refuses_offline(lifecycle_world) -> None:
    """A policy that requires schema 0.9 is refused by a 0.1 reader, from a local file."""
    world = lifecycle_world
    spec = _package(world)
    _selected_file(world, "required.yml", _required(_PERMISSIVE, LATER_MINOR))
    world.services.proxy.clear()
    before = _state(world)

    result = driver.run(world, ["install", spec])

    _assert_ascii(result)
    assert result.returncode == 1, _text(result)
    assert _deployed(world) == [], _text(result)
    assert _state(world) == before, "a refused install changed apm.yml or the lock"
    text = _text(result)
    assert "policy 'pin' requires OpenAPM policy schema 0.9; this APM reads 0.1." in text, text
    assert "Upgrade APM to a release that reads OpenAPM policy schema 0.9." in text, text
    assert world.services.egress_log() == [], world.services.egress_log()
    # A failed APM_POLICY_SOURCE is reported as the selected-source failure it is.
    report = _status_json(world)
    assert "requires OpenAPM policy schema 0.9" in (report["error"] or ""), report


def test_a_nested_unknown_key_warns_once_and_still_enforces(lifecycle_world) -> None:
    world = lifecycle_world
    spec = _package(world)
    document = {**_RESTRICTIVE, "mcp": {"zz_unknown": True}}
    result, before = _install(world, "policy-pin-nested", document, spec)
    assert result.returncode == 1, _text(result)
    assert _state(world) == before, "a refused install changed apm.yml or the lock"
    report = _status_json(world)
    assert report["warnings"] == ["Unknown policy key: 'mcp.zz_unknown' (ignored)"], report


def test_a_nested_vendor_key_stays_silent(lifecycle_world) -> None:
    world = lifecycle_world
    _serve_policy(world, "policy-pin-vendor", {**_PERMISSIVE, "mcp": {"x-acme-owner": "sec"}})
    status = driver.run(world, ["policy", "status", "--json"])
    assert status.returncode == 0, _text(status)
    assert "x-acme-owner" not in status.stdout + status.stderr, _text(status)
    report = json.loads(status.stdout)
    assert report["outcome"] == "found", report
    assert report["warnings"] == [], report


def test_a_required_policy_refuses_a_nested_unknown_key(lifecycle_world) -> None:
    world = lifecycle_world
    spec = _package(world)
    document = _required({**_PERMISSIVE, "mcp": {"zz_unknown": True}}, KNOWN)
    result, before = _install(world, "policy-pin-required-nested", document, spec)
    assert result.returncode == 1, _text(result)
    assert _deployed(world) == [], _text(result)
    assert _state(world) == before, "a refused install changed apm.yml or the lock"
    assert "'mcp.zz_unknown'" in _text(result), _text(result)


def test_a_required_known_minor_deploys_exactly_as_unpinned(lifecycle_world) -> None:
    """Control: marking the known minor required changes nothing for a clean policy."""
    world = lifecycle_world
    spec = _package(world)
    result, _ = _install(world, "policy-pin-required-ok", _required(_PERMISSIVE, KNOWN), spec)
    assert result.returncode == 0, _text(result)
    assert any(path.endswith(".instructions.md") for path in _deployed(world)), _text(result)
    assert "schema" not in _text(result).lower(), _text(result)


def test_a_user_scope_install_ignores_a_required_newer_minor(lifecycle_world) -> None:
    """``-g`` ignores APM_POLICY_SOURCE, so a required-minor selection never applies there."""
    world = lifecycle_world
    _selected_file(world, "required.yml", _required(_PERMISSIVE, LATER_MINOR))
    result = driver.run(world, ["install", world.packages["p-skill"].spec], scope="user")
    assert result.returncode == 0, _text(result)
    assert "requires OpenAPM policy schema" not in _text(result), _text(result)


def test_audit_ci_announces_a_newer_minor_once_on_stderr(lifecycle_world) -> None:
    """(2) audit --ci enforces a later-minor policy and says so once, off stdout."""
    world = lifecycle_world
    _serve_policy(world, "policy-pin-audit", _pinned(_PERMISSIVE, LATER_MINOR))
    result = driver.run(world, ["audit", "--ci", "-f", "json"])
    _assert_ascii(result)
    assert result.returncode == 0, _text(result)
    report = json.loads(result.stdout)
    assert report["policy"]["enforced"] is True, report
    notices = [line for line in result.stderr.splitlines() if _NOTICE in line]
    assert notices == [f"[!] {_NOTICE}"], result.stderr
    assert _NOTICE not in result.stdout


@pytest.mark.parametrize("misspelled", [True, False])
def test_audit_ci_names_the_key_of_a_policy_emptied_by_a_typo(lifecycle_world, misspelled) -> None:
    """(1) An auto-discovered policy whose only rule is misspelled still names the key.

    The False row is the negative control: an empty policy names nothing.
    """
    world = lifecycle_world
    document = {"name": "typo", "version": "1.0"}
    if misspelled:
        document["mcp"] = {"transpot": {"allow": ["stdio"]}}
    _serve_policy(world, f"policy-pin-typo-{int(misspelled)}", document)
    result = driver.run(world, ["audit", "--ci", "-f", "json"])
    _assert_ascii(result)
    assert result.returncode == 0, _text(result)
    json.loads(result.stdout)
    named = [line for line in result.stderr.splitlines() if "mcp.transpot" in line]
    assert named == (
        ["[!] Unknown policy key: 'mcp.transpot' (ignored; did you mean 'mcp.transport'?)"]
        if misspelled
        else []
    ), result.stderr


@pytest.mark.parametrize("typo", [True, False])
def test_one_mcp_typo_is_named_exactly_once_at_install(lifecycle_world, typo) -> None:
    """One owner: install names an mcp typo on exactly one line; a valid block on none."""
    world = lifecycle_world
    spec = _package(world)
    mcp = {"require_pinned_versions" if typo else "require_pinned_version": True}
    result, _ = _install(
        world, f"policy-pin-mcp-typo-{int(typo)}", {**_PERMISSIVE, "mcp": mcp}, spec
    )
    assert result.returncode == 0, _text(result)
    named = [line for line in _lines(result, "x") if "require_pinned_versions" in line]
    expected = (
        "[!] Unknown policy key: 'mcp.require_pinned_versions' "
        "(ignored; did you mean 'mcp.require_pinned_version'?)"
    )
    assert named == ([expected] if typo else []), _text(result)
