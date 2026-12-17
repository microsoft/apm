"""The admin layer composes beneath every other policy and status lists each layer (#3703 slice 3).

PROMISE: the admin policy file's own content applies to project installs as a
tighten-only layer beneath the discovered organization policy (or
``--policy``): neither layer can loosen the other. ``apm policy status`` lists
every layer (admin, user key, project discovery or ``--policy``) with its
source and state. ``unmanaged_files`` judges a client root outside the scope
root (``CODEX_HOME``) by its absolute path (source: amendment 0.1.98, scope
record https://github.com/microsoft/apm/issues/3703#issuecomment-7755772195).

The installed binary cannot write a system path, so the admin file is the
``APM_TEST_ADMIN_POLICY_FILE`` seam; its layer is labelled ``test seam``, never
admin (slice 2).

CELL. OP=install SCOPE=project x LOWER LAYER in {discovery, --policy} x LOOSER
in {admin, lower}; OP=policy status SCOPE in {project, user} x LOWER LAYER in
{discovery, --policy, user key}; OP=install -g x CODEX_HOME outside HOME x
unmanaged_files {deny, excluded}.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.world import World
from tests.lifecycle.world.scopes import use_policy
from tests.lifecycle.world.services import ALLOWED_PACKAGE, DENIED_PACKAGE, policy_documents
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-OWN-trust-policy-outcome", "P-OWN-policy-outcome-routing"),
]

ADMIN_ENV = "APM_TEST_ADMIN_POLICY_FILE"


def _output(result: CommandResult) -> str:
    return result.stdout + result.stderr


def _policy_file(world: World, name: str, document: dict) -> Path:
    path = world.root / "policies" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    path.chmod(0o644)
    return path


def _admin(world: World, document: dict) -> Path:
    path = _policy_file(world, "admin-policy.yml", document)
    world.env[ADMIN_ENV] = str(path)
    return path


def _install(world: World, package: str, *flags: str, scope: str = "project") -> CommandResult:
    return driver.run(world, ["install", *flags, world.packages[package].spec], scope=scope)


def _deployed(world: World, package: str) -> bool:
    lock = world.project / "apm.lock.yaml"
    return lock.is_file() and package in lock.read_text(encoding="utf-8")


def _loose() -> dict:
    return {**policy_documents()["allow"], "name": "loose", "enforcement": "off"}


# -- tighten-only: neither layer lowers the other ---------------------------


@pytest.mark.parametrize("looser", ["admin", "discovery"])
def test_the_admin_layer_and_the_discovered_policy_only_tighten_each_other(
    lifecycle_world: World, looser: str
) -> None:
    world = lifecycle_world
    if looser == "admin":
        _admin(world, _loose())
        use_policy(world, "deny-pkg")
    else:
        _admin(world, policy_documents()["deny-pkg"])
        use_policy(world, "allow")

    result = _install(world, DENIED_PACKAGE)

    assert result.returncode == 1, _output(result)
    assert not _deployed(world, DENIED_PACKAGE)


@pytest.mark.parametrize("looser", ["admin", "--policy"])
def test_the_admin_layer_and_a_policy_flag_only_tighten_each_other(
    lifecycle_world: World, looser: str
) -> None:
    world = lifecycle_world
    strict, loose = policy_documents()["deny-pkg"], _loose()
    admin_doc, flag_doc = (loose, strict) if looser == "admin" else (strict, loose)
    _admin(world, admin_doc)
    flag = _policy_file(world, "flag-policy.yml", flag_doc)

    result = _install(world, DENIED_PACKAGE, "--policy", str(flag))

    assert result.returncode == 1, _output(result)
    assert not _deployed(world, DENIED_PACKAGE)


def test_the_admin_layer_beneath_discovery_still_allows_what_both_allow(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    _admin(world, policy_documents()["deny-pkg"])
    use_policy(world, "allow")

    result = _install(world, ALLOWED_PACKAGE)

    assert result.returncode == 0, _output(result)
    assert _deployed(world, ALLOWED_PACKAGE)


# -- policy status lists every layer ---------------------------------------


def _layers(world: World, *args: str, scope: str = "project") -> list[dict]:
    status = driver.run(world, ["policy", "status", "--json", *args], scope=scope)
    assert status.returncode == 0, _output(status)
    report = json.loads(status.stdout)
    assert isinstance(report.get("layers"), list), status.stdout
    for layer in report["layers"]:
        assert set(layer) >= {"layer", "source", "state"}, layer
    return report["layers"]


def test_policy_status_lists_the_admin_layer_and_project_discovery(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    admin = _admin(world, policy_documents()["deny-pkg"])
    use_policy(world, "allow")

    layers = _layers(world)

    assert [layer["layer"] for layer in layers] == ["test seam", "project discovery"], layers
    assert layers[0]["source"] == f"test seam: {admin}", layers
    assert [layer["state"] for layer in layers] == ["found", "found"], layers
    table = driver.run(world, ["policy", "status"])
    assert table.returncode == 0, _output(table)
    assert "Layers" in table.stdout, table.stdout
    assert "project discovery" in table.stdout and str(admin) in table.stdout, table.stdout


def test_policy_status_lists_a_policy_flag_as_its_own_layer(lifecycle_world: World) -> None:
    world = lifecycle_world
    _admin(world, policy_documents()["allow"])
    flag = _policy_file(world, "flag-policy.yml", policy_documents()["deny-pkg"])

    status = driver.run(world, ["policy", "status", "--json", "--policy-source", str(flag)])

    assert status.returncode == 0, _output(status)
    layers = json.loads(status.stdout)["layers"]
    assert [layer["layer"] for layer in layers] == ["test seam", "--policy"], layers
    assert str(flag) in layers[1]["source"], layers


_USER_KEY = KnownFailure(
    "#3703",
    "the user-scope policy-source config key is slice 1, which lands with #6659",
    r"policy-source",
    kind="deferred-design",
)


@_USER_KEY.mark()
def test_policy_status_lists_the_user_key_layer_at_user_scope(lifecycle_world: World) -> None:
    """Needs slice 1's ``policy-source`` key (#6659)."""
    world = lifecycle_world
    _admin(world, policy_documents()["allow"])
    user = _policy_file(world, "user-policy.yml", policy_documents()["deny-pkg"])
    configured = driver.run(world, ["config", "set", "policy-source", str(user)])
    assert configured.returncode == 0, _output(configured)

    layers = _layers(world, "-g")

    assert [layer["layer"] for layer in layers] == ["test seam", "user key"], layers
    assert str(user) in layers[1]["source"], layers


# -- unmanaged_files judges an outside client root by its absolute path ------


def _codex_world(world: World, unmanaged: dict) -> tuple[Path, Path]:
    codex_home = world.root / "elsewhere" / "codex"
    hand = codex_home / "agents" / "hand.toml"
    hand.parent.mkdir(parents=True)
    hand.write_text('name = "hand"\n', encoding="utf-8")
    world.env["CODEX_HOME"] = str(codex_home)
    document = {**policy_documents()["allow"], "name": "codex-files", "unmanaged_files": unmanaged}
    _admin(world, document)
    return codex_home, hand


def test_an_unmanaged_file_in_a_codex_home_outside_home_is_judged_by_its_absolute_path(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    codex_home = world.root / "elsewhere" / "codex"
    _, hand = _codex_world(world, {"action": "deny", "directories": [codex_home.as_posix()]})

    result = _install(world, ALLOWED_PACKAGE, "--target", "codex", scope="user")

    assert result.returncode == 1, _output(result)
    assert hand.as_posix() in _output(result), _output(result)
    assert "outside the project" not in _output(result), _output(result)


def test_an_excluded_codex_home_file_matches_by_its_absolute_path(
    lifecycle_world: World,
) -> None:
    world = lifecycle_world
    codex_home = (world.root / "elsewhere" / "codex").as_posix()
    unmanaged = {"action": "deny", "directories": [codex_home], "exclude": [f"{codex_home}/**"]}
    _codex_world(world, unmanaged)

    result = _install(world, ALLOWED_PACKAGE, "--target", "codex", scope="user")

    assert result.returncode == 0, _output(result)
    assert "outside the project" not in _output(result), _output(result)


def test_a_lower_layer_never_widens_the_admin_unmanaged_files_deny(
    lifecycle_world: World,
) -> None:
    """#6734 SECURITY (Copilot admin_source:973): the generic merge unions a child's
    ``unmanaged_files.exclude``, so a ``--policy`` layer could exclude the very path the
    admin layer denies. Most restrictive wins: the lower layer's exclusion is dropped."""
    world = lifecycle_world
    hand = world.project / ".claude" / "agents" / "hand.md"
    hand.parent.mkdir(parents=True)
    hand.write_text("# mine\n", encoding="utf-8")
    deny = {
        **policy_documents()["allow"],
        "name": "admin-deny",
        "unmanaged_files": {"action": "deny", "directories": [".claude"]},
    }
    _admin(world, deny)
    relax = {
        **policy_documents()["allow"],
        "name": "relax",
        "unmanaged_files": {"exclude": [".claude/**"]},
    }
    flag = _policy_file(world, "relax-policy.yml", relax)

    result = _install(world, ALLOWED_PACKAGE, "--policy", str(flag))

    assert result.returncode == 1, _output(result)
    assert ".claude/agents/hand.md" in _output(result), _output(result)
    assert not _deployed(world, ALLOWED_PACKAGE), _output(result)


@pytest.mark.parametrize("admin_action", ["deny", "warn", "omitted"])
def test_a_discovered_deny_overrides_the_admin_layers_own_exclude(
    lifecycle_world: World, admin_action: str
) -> None:
    """#6734 SECURITY (Copilot admin_source:986): restrictions hold in both directions.
    An admin ``exclude: [.claude/**]`` must not relax a discovered ``unmanaged_files``
    deny that excludes nothing, so a hand-written ``.claude`` file still blocks."""
    world = lifecycle_world
    hand = world.project / ".claude" / "agents" / "hand.md"
    hand.parent.mkdir(parents=True)
    hand.write_text("# mine\n", encoding="utf-8")
    rule: dict = {"exclude": [".claude/**"]}
    if admin_action != "omitted":
        rule["action"] = admin_action
    _admin(world, {**policy_documents()["allow"], "name": "admin-ex", "unmanaged_files": rule})
    use_policy(world, "unmanaged-deny")

    result = _install(world, ALLOWED_PACKAGE)

    assert result.returncode == 1, _output(result)
    assert ".claude/agents/hand.md" in _output(result), _output(result)
    assert not _deployed(world, ALLOWED_PACKAGE), _output(result)
    assert hand.read_text(encoding="utf-8") == "# mine\n"


@pytest.mark.parametrize("admin_dirs", ["omitted", "empty"])
def test_a_lower_layer_directories_never_narrow_the_admin_default_roots(
    lifecycle_world: World, admin_dirs: str
) -> None:
    """#6734 SECURITY (Copilot admin_source:983): an admin ``unmanaged_files`` deny with
    no ``directories`` governs every default root; a lower layer naming ``.github`` must
    add to that coverage, never replace it, so a hand-written ``.claude`` file still
    blocks the install."""
    world = lifecycle_world
    hand = world.project / ".claude" / "agents" / "hand.md"
    hand.parent.mkdir(parents=True)
    hand.write_text("# mine\n", encoding="utf-8")
    rule: dict = {"action": "deny"}
    if admin_dirs == "empty":
        rule["directories"] = []
    _admin(world, {**policy_documents()["allow"], "name": "admin-deny", "unmanaged_files": rule})
    narrow = {
        **policy_documents()["allow"],
        "name": "narrow",
        "unmanaged_files": {"directories": [".github"]},
    }
    flag = _policy_file(world, "narrow-policy.yml", narrow)

    result = _install(world, ALLOWED_PACKAGE, "--policy", str(flag))

    assert result.returncode == 1, _output(result)
    assert ".claude/agents/hand.md" in _output(result), _output(result)
    assert not _deployed(world, ALLOWED_PACKAGE), _output(result)
    assert hand.read_text(encoding="utf-8") == "# mine\n"


def test_a_converged_install_under_a_symlinked_codex_home_deny_is_not_refused(
    lifecycle_world: World,
) -> None:
    """#6925 (#6734 Copilot unmanaged_scan:317): ``CODEX_HOME`` is a directory link
    (``<root>/alias/codex`` -> ``<root>/real/codex``). The install records the files it
    writes by their real path; a deny of the alias walks them under the alias. They stay
    managed, so the converged reinstall is not refused; a hand-written file beside them
    is (negative control), and only it is named."""
    world = lifecycle_world
    real = world.root / "real" / "codex"
    real.mkdir(parents=True)
    alias = world.root / "alias" / "codex"
    alias.parent.mkdir()
    alias.symlink_to(real, target_is_directory=True)
    world.env["CODEX_HOME"] = str(alias)
    package = world.root / "agent-pkg"
    (package / ".apm" / "agents").mkdir(parents=True)
    (package / "apm.yml").write_text("name: agent-pkg\nversion: 1.0.0\n", encoding="utf-8")
    (package / ".apm" / "agents" / "helper.agent.md").write_text(
        "---\nname: helper\ndescription: Helper\n---\nHelp.\n", encoding="utf-8"
    )
    install = ["install", str(package), "--target", "codex"]
    _admin(world, {**policy_documents()["allow"], "name": "codex-open"})
    first = driver.run(world, install, scope="user")
    assert first.returncode == 0, _output(first)
    written = sorted(p for p in real.rglob("*") if p.is_file())
    assert [p.name for p in written] == ["helper.toml"], _output(first)
    deny = {"action": "deny", "directories": [alias.as_posix()]}
    _admin(world, {**policy_documents()["allow"], "name": "codex-deny", "unmanaged_files": deny})

    again = driver.run(world, install, scope="user")

    assert again.returncode == 0, _output(again)
    hand = real / "agents" / "hand.toml"
    hand.parent.mkdir(exist_ok=True)
    hand.write_text('name = "hand"\n', encoding="utf-8")
    refused = driver.run(world, install, scope="user")
    assert refused.returncode == 1, _output(refused)
    named = [line for line in _output(refused).splitlines() if "unmanaged file(s)" in line]
    assert named and all("hand.toml" in line for line in named), _output(refused)
    assert not any(p.name in line for p in written for line in named), _output(refused)
