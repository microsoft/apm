"""A bundle refused for a server name another dependency owns changes nothing (#7232).

PROMISE: P-INV-I7 -- a refused command leaves durable state as it found it. When
``apm install <bundle>`` refuses because an MCP (or LSP) server name in the bundle
is already owned by another dependency, it exits 1 with the conflict message and
the project tree, ``apm.lock.yaml``, ``.mcp.json``, tool settings files and
``apm.yml`` are byte-equal before and after; ``audit --ci`` and ``install --frozen``
then agree on the unchanged project.

CELL. OP=install SRC=local packed bundle x the bundle's server name already owned
by a git dependency of the same project x KIND in {mcp, lsp}; control: the same
bundle with no other owner installs as on main.
"""

from __future__ import annotations

import re
import shlex
import shutil
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.lifecycle.world.builder import _pack_bundle
from tests.lifecycle.world.fixtures import (  # noqa: F401
    _world_dir,
    lifecycle_template,
    lifecycle_world,
)
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7"),
]

_CONFLICT = {
    "p-exec": "Bundle MCP server name conflicts with another owner: p-exec-mcp",
    "p-lsp": "Bundle LSP server name conflicts with another owner: p-lsp-server",
}


def _apm(world: World, *args: str) -> CommandResult:
    return driver.run(world, list(args), entry_point=driver.driver_command("binary"))


def _evidence(result: CommandResult) -> str:
    return f"exit={result.returncode}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


def _ok(world: World, *args: str) -> CommandResult:
    result = _apm(world, *args)
    assert result.returncode == 0, _evidence(result)
    return result


def _trust(world: World, *args: str) -> None:
    """Install *args*, accept the key the install prints, and install again."""
    first = _ok(world, "install", *args)
    key = re.search(r"apm approve '?([^'\s]+)", first.stdout + first.stderr)
    if key is not None:
        _ok(world, "approve", key.group(1))
        _ok(world, "install", *args)


def _bundle_with_set_k(world: World, package: str) -> str:
    """Pack *package* with one more bundle file set, ``k``."""
    work = world.root / f"with-k-{package}"
    shutil.copytree(world.root / "packages" / package, work)
    entry = work / "skills" / "k" / "SKILL.md"
    entry.parent.mkdir(parents=True)
    entry.write_text("---\nname: k\ndescription: k\n---\nk\n", encoding="ascii")
    return str(_pack_bundle(work, world.root / f"bundles-with-k-{package}", dict(world.env)))


def _restore(root: Path, snapshot: dict[str, bytes]) -> None:
    """Put the project files back to *snapshot*."""
    for name in _tree(root).keys() - snapshot.keys():
        (root / name).unlink()
    for name, data in snapshot.items():
        (root / name).write_bytes(data)


def _set_k(tree: dict[str, bytes]) -> list[str]:
    return sorted(name for name in tree if "/skills/k/" in f"/{name}")


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(root).parts
    }


@pytest.mark.parametrize(
    ("package", "owned", "targets"),
    [
        pytest.param("p-exec", True, ("copilot",), id="owned-name-mcp"),
        pytest.param("p-exec", True, ("claude", "copilot"), id="owned-name-mcp-two-targets"),
        pytest.param("p-lsp", True, ("copilot",), id="owned-name-lsp"),
        pytest.param("p-exec", False, ("copilot",), id="free-name-mcp"),
        pytest.param("p-lsp", False, ("copilot",), id="free-name-lsp"),
    ],
)
def test_a_bundle_whose_server_name_is_owned_elsewhere_changes_nothing(
    lifecycle_world: World,  # noqa: F811
    package: str,
    owned: bool,
    targets: tuple[str, ...],
) -> None:
    world = lifecycle_world
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data["targets"] = list(targets)
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    bundle = _bundle_with_set_k(world, package)
    empty = _tree(world.project)
    # Accept the bundle's own server first, while its name is free.
    first = _ok(world, "install", bundle)
    key = re.search(r"apm approve '?([^'\s]+)", first.stdout + first.stderr)
    assert key is not None, _evidence(first)
    _ok(world, "approve", key.group(1))
    if owned:
        # Back to the empty project, keeping only that acceptance, then let a git
        # dependency own the server name: the next bundle install is its first write.
        accepted = (yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}).get("executables")
        assert accepted, manifest.read_text(encoding="utf-8")
        _restore(world.project, empty)
        data["executables"] = accepted
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
        _trust(world, world.packages[f"{package}:git"].spec)
    before = _tree(world.project)

    result = _apm(world, "install", bundle)

    after = _tree(world.project)
    if not owned:
        assert result.returncode == 0, _evidence(result)
        assert _set_k(after), sorted(after)
        return
    assert not _set_k(before), _set_k(before)
    assert result.returncode == 1, _evidence(result)
    assert _CONFLICT[package] in result.stdout + result.stderr, _evidence(result)
    assert after == before, sorted(
        name for name in before.keys() | after.keys() if before.get(name) != after.get(name)
    )
    audit = _apm(world, "audit", "--ci")
    frozen = _apm(world, "install", "--frozen")
    assert (audit.returncode, frozen.returncode) == (0, 0), (_evidence(audit), _evidence(frozen))
    assert _tree(world.project) == before


def _other_bundle(world: World, folder: str = "bundles-p-other") -> str:
    """p-exec repacked as ``p-other``: another package declaring the same MCP server name."""
    source = world.root / "authored-p-other"
    shutil.copytree(world.root / "packages" / "p-exec", source)
    manifest = source / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["name"] = "p-other"
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    return _pack_bundle(source, world.root / folder, world.env).as_posix()


@pytest.mark.parametrize(
    ("package", "variant"),
    [("p-exec", "same-name"), ("p-exec", "other-name"), ("p-lsp", "same-name")],
    ids=["mcp-same-name", "mcp-other-name", "lsp-same-name"],
)
def test_a_native_bundle_whose_server_name_is_owned_elsewhere_changes_nothing(
    lifecycle_world: World,  # noqa: F811
    package: str,
    variant: str,
) -> None:
    """With a Claude target the bundle loads natively (#7186); the same owners refuse it first.

    Nothing is declared to Claude or written: the git dependency keeps its MCP
    or LSP server entry, the lock and apm.yml are unchanged, and audit and
    --frozen agree.
    """
    world = lifecycle_world
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data["targets"] = ["claude", "copilot"]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    _trust(world, world.packages[f"{package}:git"].spec)
    bundle = (
        world.packages[f"{package}:bundle"].spec if variant == "same-name" else _other_bundle(world)
    )
    _approve_held(world, bundle)
    before = _tree(world.project)
    server = _CONFLICT[package].rsplit(": ", 1)[1]
    assert server in before["apm.lock.yaml"].decode("utf-8"), sorted(before)

    result = _apm(world, "install", bundle)

    assert result.returncode == 1, _evidence(result)
    assert _CONFLICT[package] in result.stdout + result.stderr, _evidence(result)
    if package == "p-exec":  # the refusal names who holds the name and who declares it again
        said = " ".join((result.stdout + result.stderr).split())
        owner = _owners(world)["mcp_config_provenance"][server]
        assert f"{server} (owned by {owner}), declared again by the bundle " in said, said
    after = _tree(world.project)
    assert after == before, sorted(
        name for name in before.keys() | after.keys() if before.get(name) != after.get(name)
    )
    audit = _apm(world, "audit", "--ci")
    frozen = _apm(world, "install", "--frozen")
    assert (audit.returncode, frozen.returncode) == (0, 0), (_evidence(audit), _evidence(frozen))
    assert _tree(world.project) == before


def _approve_held(world: World, bundle: str) -> None:
    """Install *bundle* while its plugin waits for approval, as 1.0.0 did (#7186: the
    local-bundle route, rc 0, its server held), then approve the exact-content key that
    install records, so the next ``apm install <bundle>`` takes the native route."""
    owners = _owners(world)
    _ok(world, "install", bundle)
    assert _owners(world) == owners, (owners, _owners(world))
    pending = _ok(world, "approve", "--pending")
    keys = re.findall(r"^\s*apm approve '([^']+)'\s*$", pending.stdout, re.M)
    assert keys, _evidence(pending)
    for key in keys:
        _ok(world, "approve", key)


def _owners(world: World) -> dict:
    lock_path = world.project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8")) if lock_path.is_file() else {}
    return {key: (lock or {}).get(key) for key in _PROVENANCE}


_PROVENANCE = ("mcp_config_provenance", "lsp_config_provenance")


def _native_targets(world: World) -> None:
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data["targets"] = ["claude", "copilot"]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _approve_pending(world: World) -> None:
    """Accept every key ``approve --pending`` prints, then approve every package."""
    pending = _ok(world, "approve", "--pending")
    for key in re.findall(r"^\s*apm approve '([^']+)'\s*$", pending.stdout, re.M):
        _ok(world, "approve", key)
    _ok(world, "approve", "--all")


@pytest.mark.parametrize("package", ["p-exec", "p-lsp"], ids=["mcp", "lsp"])
def test_a_native_bundle_refuses_a_server_name_a_parked_dependency_declares(
    lifecycle_world: World,  # noqa: F811
    package: str,
) -> None:
    """The git dependency is installed but not approved, so its server is parked: the
    native bundle is refused at admission, nothing is written, and once every package is
    approved a plain install still succeeds with the git dependency owning the name.

    Without the refusal the bundle was admitted and, once approved, its own p-exec-mcp
    replaced the git dependency's (ledger N12(a), the N9 takeover through the gate); the
    LSP twin left every later plain install refusing.
    """
    world = lifecycle_world
    _native_targets(world)
    _ok(world, "install", world.packages[f"{package}:git"].spec)
    _approve_held(world, world.packages[f"{package}:bundle"].spec)
    before = _tree(world.project)

    result = _apm(world, "install", world.packages[f"{package}:bundle"].spec)

    assert result.returncode == 1, _evidence(result)
    assert _CONFLICT[package] in result.stdout + result.stderr, _evidence(result)
    after = _tree(world.project)
    assert after == before, sorted(
        name for name in before.keys() | after.keys() if before.get(name) != after.get(name)
    )
    _approve_pending(world)
    _ok(world, "install")
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    server = _CONFLICT[package].rsplit(": ", 1)[1]
    kind = "mcp" if package == "p-exec" else "lsp"
    owner = (lock.get(f"{kind}_config_provenance") or {}).get(server)
    assert owner is not None and not owner.startswith("bundle:"), lock
    assert f"{package}-1.0.0" not in (world.project / "apm.yml").read_text(encoding="utf-8")
    audit = _apm(world, "audit", "--ci")
    frozen = _apm(world, "install", "--frozen")
    assert (audit.returncode, frozen.returncode) == (0, 0), (_evidence(audit), _evidence(frozen))


@pytest.mark.parametrize("package", ["p-exec", "p-lsp"], ids=["mcp", "lsp"])
def test_a_dependency_added_after_a_native_bundle_never_leaves_install_refusing(
    lifecycle_world: World,  # noqa: F811
    package: str,
) -> None:
    """The reverse order: the native bundle is installed first with its server parked,
    then a git dependency declaring the same server name. That install either refuses
    with nothing written or succeeds; either way, once every package is approved a plain
    install succeeds."""
    world = lifecycle_world
    _native_targets(world)
    _ok(world, "install", world.packages[f"{package}:bundle"].spec)
    before = _tree(world.project)

    added = _apm(world, "install", world.packages[f"{package}:git"].spec)

    if added.returncode != 0:
        after = _tree(world.project)
        assert after == before, sorted(
            name for name in before.keys() | after.keys() if before.get(name) != after.get(name)
        )
    _approve_pending(world)
    plain = _apm(world, "install")
    assert plain.returncode == 0, (_evidence(added), _evidence(plain))


def _mcp_entry(world: World, server: str) -> str | None:
    """The project's ``.mcp.json`` entry for *server*, serialized, or ``None``."""
    import json

    path = world.project / ".mcp.json"
    if not path.is_file():
        return None
    entry = (json.loads(path.read_text(encoding="utf-8")).get("mcpServers") or {}).get(server)
    return None if entry is None else json.dumps(entry, sort_keys=True)


def _git_checkout(root: Path) -> None:
    """Make *root* a git checkout with its manifest committed (the team's targets)."""
    import subprocess

    git = ["git", "-c", "user.name=t", "-c", "user.email=t@local", "-c", "commit.gpgsign=false"]
    # No detached auto-maintenance: its lock file would race the cell's tree snapshots.
    git += ["-c", "maintenance.auto=false", "-c", "gc.auto=0"]
    for argv in (["init", "-q"], ["add", "apm.yml"], ["commit", "-qm", "team"]):
        subprocess.run([*git, *argv], cwd=root, check=True, capture_output=True)


def _local_owner(world: World, server: str) -> str:
    """A local package that declares the MCP server *server* (another owner of the name)."""
    root = world.root / "x-owner"
    root.mkdir(parents=True, exist_ok=True)
    (root / "apm.yml").write_text(
        "name: x-owner\nversion: 1.0.0\ndependencies:\n  apm: []\n  mcp:\n"
        f"    - name: {server}\n      registry: false\n      transport: stdio\n"
        "      command: node\n      args: [x-owner.js]\n",
        encoding="utf-8",
    )
    return root.as_posix()


def _known_targets() -> list[str]:
    from apm_cli.integration.targets import KNOWN_TARGETS

    return sorted(KNOWN_TARGETS)


@pytest.mark.parametrize("gate", ["gate-on", "gate-off"])
@pytest.mark.parametrize("target", [None, *_known_targets()], ids=lambda t: t or "no-target")
def test_a_declared_bundle_naming_an_owned_server_never_replaces_it_for_any_target(
    lifecycle_world: World,  # noqa: F811
    target: str | None,
    gate: str,
) -> None:
    """A declared bundle whose MCP server name another package owns, in a Claude and
    Copilot project: whatever --target names, the owner's .mcp.json entry stays byte
    for byte. Where the run would write it (the MCP write set its owner resolves,
    which may be the team's for a personal --target), the install refuses with
    nothing written."""
    world = lifecycle_world
    _native_targets(world)
    manifest = world.project / "apm.yml"
    if gate == "gate-off":
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        data.pop("executables", None)
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    _git_checkout(world.project)  # a personal --target's MCP falls back to the team here
    _trust(world, _local_owner(world, "p-exec-mcp"))
    bundle = world.packages["p-exec:bundle"].spec
    if gate == "gate-on":
        _approve_held(world, bundle)
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data.setdefault("dependencies", {}).setdefault("apm", []).append(bundle)
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    server = _CONFLICT["p-exec"].rsplit(": ", 1)[1]
    owned = _mcp_entry(world, server)
    assert owned is not None, sorted(_tree(world.project))
    before = _tree(world.project)

    result = _apm(world, "install", *(("--target", target) if target else ()))

    said = result.stdout + result.stderr
    assert result.returncode in (0, 1), _evidence(result)
    # A refusal is the server-name refusal and nothing else (I7).
    assert (result.returncode == 1) == (_CONFLICT["p-exec"] in said), _evidence(result)
    mcp = (world.project / ".mcp.json").read_text(encoding="utf-8")
    assert mcp.count(f'"{server}"') == 1, mcp
    assert _mcp_entry(world, server) == owned, _evidence(result)
    if result.returncode == 1:
        after = _tree(world.project)
        assert after == before, sorted(
            name for name in before.keys() | after.keys() if before.get(name) != after.get(name)
        )


def test_a_declared_bundle_project_still_refuses_a_linked_claude_root(
    lifecycle_world: World,  # noqa: F811
) -> None:
    """The server-name preflight skips projects without a local dependency; a project
    that declares a packed bundle still resolves its targets with root validation, so
    a .claude/skills link out of the project refuses the install before any write."""
    world = lifecycle_world
    _native_targets(world)
    bundle = world.packages["p-exec:bundle"].spec
    _approve_held(world, bundle)
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data.setdefault("dependencies", {}).setdefault("apm", []).append(bundle)
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    outside = world.root / "outside-skills"
    outside.mkdir()
    shutil.rmtree(world.project / ".claude" / "skills", ignore_errors=True)
    (world.project / ".claude").mkdir(exist_ok=True)
    (world.project / ".claude" / "skills").symlink_to(outside, target_is_directory=True)
    before = _tree(world.project)

    result = _apm(world, "install")

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, _evidence(result)
    refusal = "Refusing deployment through a symlinked path component: .claude/skills"
    assert text.count(refusal) == 1, text
    assert list(outside.iterdir()) == [], _evidence(result)
    assert _tree(world.project) == before, _evidence(result)


@pytest.mark.parametrize("owner", ["approved", "pending", "bundle", "bundle-spaced"])
@pytest.mark.parametrize("remedy", ["rename", "uninstall", "force"])
def test_the_printed_server_name_remedy_converges_and_force_stays_refused(
    lifecycle_world: World,  # noqa: F811
    remedy: str,
    owner: str,
) -> None:
    """The native clash refusal names the owner (one whose server waits for approval by
    its lock key, or another bundle) and prints only steps that converge, each run
    verbatim: rename the server in the bundle, or `apm uninstall` the owner by the one
    selector it prints (shell-quoted: a path with a space runs as one argument); --force
    stays refused and changes nothing (#7186)."""
    world = lifecycle_world
    _native_targets(world)
    if owner == "approved":
        _trust(world, world.packages["p-exec:git"].spec)
    elif owner == "pending":  # installed, its server parked until approved
        _ok(world, "install", world.packages["p-exec:git"].spec)
    else:  # another bundle, installed natively, holds the name
        other = _other_bundle(
            world, "my bundles" if owner == "bundle-spaced" else "bundles-p-other"
        )
        _approve_held(world, other)
        _ok(world, "install", other)
    bundle = world.packages["p-exec:bundle"].spec
    _approve_held(world, bundle)
    before = _tree(world.project)
    refused = _apm(world, "install", bundle)
    said = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, _evidence(refused)
    assert "Rename the server in the bundle" in said, said
    assert "a dependency whose server is not yet approved" not in said, said  # named

    if remedy == "force":
        forced = _apm(world, "install", bundle, "--force")
        assert forced.returncode == 1, _evidence(forced)
        assert _tree(world.project) == before
        return
    if remedy == "uninstall":
        (printed,) = [m[1] for m in re.findall(r"""run (['"])(apm uninstall .+?)\1 to""", said)]
        words = shlex.split(printed)
        assert len(words) == 3, printed  # one selector argument, spaces and all
        _ok(world, *words[1:])
    else:
        work = world.root / "renamed-p-exec"
        shutil.copytree(world.root / "packages" / "p-exec", work)
        for path in (p for p in work.rglob("*") if p.is_file()):
            text = path.read_text(encoding="utf-8")
            path.write_text(text.replace("p-exec-mcp", "p-exec-own-mcp"), encoding="utf-8")
        bundle = str(_pack_bundle(work, world.root / "bundles-renamed", dict(world.env)))
        _approve_held(world, bundle)
    _ok(world, "install", bundle)
    settled = _tree(world.project)
    _ok(world, "install", bundle)
    assert _tree(world.project) == settled
