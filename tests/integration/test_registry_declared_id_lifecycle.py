"""A request never moves a declared registry package to another id (#7758)."""

from __future__ import annotations

import json
import shutil
import sys
from itertools import product
from pathlib import Path
from urllib.parse import unquote, urlparse

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration.test_registry_redirect_origin_lifecycle import BASE, REGISTRY_HOST
from tests.integration.test_registry_skill_pin_lifecycle import _World
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.local_github_https_fixture import openssl_executable
from tests.utils.local_package_registry import flat_registry_archive
from tests.utils.local_scripted_https_proxy import ScriptedRequest, ScriptedResponse

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-OWN-consumer-manifest-rewrite"),
    pytest.mark.requires_apm_binary,
    pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI required"),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX-only fixture"),
]

_ALL = {"alpha", "beta", "gamma"}
NEWER_SCHEMA = "https://microsoft.github.io/apm/specs/schemas/manifest-1.1.0.schema.json"
_IDS = ("acme/skills", "acme/team/skills", "Acme/Team/Skills")
_SELECTIONS = {"none": None, "named": "beta", "reset": "*"}


def _seed_shorter_id(world: _World) -> None:
    """Publish ``acme/team`` too: what a split ``acme/team/skills`` would fetch."""
    files = [("apm.yml", "name: team\nversion: 1.0.0\ndescription: other package\n")]
    for name in ("alpha", "beta"):
        body = f"---\nname: {name}\ndescription: other\n---\nOTHER PACKAGE\n"
        files.append((f"skills/{name}/SKILL.md", body))
    world.gateway.registry.seed("acme/team", "1.0.0", flat_registry_archive(files))


def _write(world: _World, section: str, entry: dict | str | None) -> None:
    manifest = load_yaml(world.project / "apm.yml")
    manifest.pop("dependencies", None)
    manifest[section] = {"apm": [entry] if entry else []}
    dump_yaml(manifest, world.project / "apm.yml")


def _assert_declared_package(world: _World, package: str, skills: set[str]) -> None:
    """The lock row and the deployed files are *package*'s, not the shorter id's."""
    (row,) = load_yaml(world.project / "apm.lock.yaml")["dependencies"]
    assert row["repo_url"].lower() == package.lower()
    assert "virtual_path" not in row
    url = urlparse(row["resolved_url"])
    assert (url.scheme, url.netloc) == ("https", REGISTRY_HOST), url
    path = unquote(url.path).lower()
    assert path.startswith(f"{BASE}/v1/packages/{package}/".lower()), path
    root = world.project / ".claude" / "skills"
    assert {path.name for path in root.iterdir()} == skills
    for name in skills:
        assert "OTHER PACKAGE" not in (root / name / "SKILL.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("package", "typed", "selection", "installed", "section"),
    [
        *product(_IDS, (True, False), _SELECTIONS, (True, False), ("dependencies",)),
        *product(("acme/team/skills",), (True,), _SELECTIONS, (True,), ("devDependencies",)),
    ],
)
def test_a_request_keeps_the_declared_registry_id(
    tmp_path: Path,
    apm_binary_path: Path,
    package: str,
    typed: bool,
    selection: str,
    installed: bool,
    section: str,
) -> None:
    world = _World(tmp_path, apm_binary_path, package)
    _seed_shorter_id(world)
    entry = {"id": package, "version": "1.0.0"}
    _write(world, section, {**entry, "alias": "kit", "skills": ["alpha"]})
    request = f"{package}#1.0.0" if typed else package
    skill = _SELECTIONS[selection]
    args = ("--skill", skill) if skill else ()
    wanted = {
        "none": {**entry, "alias": "kit", "skills": ["alpha"]},
        "named": {**entry, "alias": "kit", "skills": ["alpha", "beta"]},
        "reset": entry,
    }[selection]
    skills = set(wanted.get("skills", _ALL))

    with world.serve() as proxy:
        if installed:
            world.install()
        world.install(request, *args)
        assert load_yaml(world.project / "apm.yml")[section]["apm"] == [wanted]
        _assert_declared_package(world, package, skills)

        # A clean checkout restores the declared package from that lock.
        fresh = world.isolated.work_root / "fresh"
        fresh.mkdir()
        for name in ("apm.yml", "apm.lock.yaml"):
            shutil.copy2(world.project / name, fresh / name)
        world.project = fresh
        world.install("--frozen")
        _assert_declared_package(world, package, skills)
        assert not [
            r for r in proxy.observations if "/packages/acme/team/versions" in unquote(r.path)
        ]


@pytest.mark.parametrize("package", ["acme/team/skills", "Acme/Team/Skills"])
@pytest.mark.parametrize("skill", [None, "beta"], ids=["none", "named"])
@pytest.mark.parametrize(
    ("section", "flags"),
    [("devDependencies", ()), ("dependencies", ("--dev",))],
    ids=["lent-from-dev", "moved-to-dev"],
)
def test_a_typed_request_finds_the_id_in_the_other_section(
    tmp_path: Path,
    apm_binary_path: Path,
    package: str,
    skill: str | None,
    section: str,
    flags: tuple[str, ...],
) -> None:
    """Both directions leave one declaration, under ``devDependencies``."""
    world = _World(tmp_path, apm_binary_path, package)
    _seed_shorter_id(world)
    world.gateway.registry.seed(package, "2.0.0", world.archive)
    entry = {"id": package, "version": "1.0.0", "skills": ["alpha"]}
    _write(world, section, entry)

    with world.serve():
        args = ("--skill", skill) if skill else ()
        world.install(f"{package}#2.0.0", *args, *flags)

    skills = ["alpha", "beta"] if skill else ["alpha"]
    manifest = load_yaml(world.project / "apm.yml")
    assert manifest["devDependencies"]["apm"] == [{**entry, "version": "2.0.0", "skills": skills}]
    assert not (manifest.get("dependencies") or {}).get("apm")
    _assert_declared_package(world, package, set(skills))


def test_a_typed_version_moves_only_the_version(tmp_path: Path, apm_binary_path: Path) -> None:
    package = "acme/team/skills"
    world = _World(tmp_path, apm_binary_path, package)
    _seed_shorter_id(world)
    world.gateway.registry.seed(package, "2.0.0", world.archive)
    entry = {"id": package, "version": "1.0.0", "skills": ["alpha"]}
    _write(world, "dependencies", entry)

    with world.serve():
        world.install()
        world.install(f"{package}#2.0.0", "--skill", "beta")

    assert load_yaml(world.project / "apm.yml")["dependencies"]["apm"] == [
        {**entry, "version": "2.0.0", "skills": ["alpha", "beta"]}
    ]
    _assert_declared_package(world, package, {"alpha", "beta"})


def test_a_missing_version_error_names_the_declared_id(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    package = "acme/team/skills"
    world = _World(tmp_path, apm_binary_path, package)
    _seed_shorter_id(world)
    _write(world, "dependencies", {"id": package, "version": "1.0.0", "skills": ["alpha"]})

    with world.serve():
        world.install()
        before = (world.project / "apm.yml").read_bytes()
        result = world.attempt("install", f"{package}#9.0.0", "--skill", "beta")

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert output.isascii()
    assert f"'{package}'" in output and "'acme/team'" not in output, output
    assert (world.project / "apm.yml").read_bytes() == before


@pytest.mark.parametrize("args", [(), ("--skill", "beta")], ids=["bare", "skill"])
def test_control_an_undeclared_request_still_reads_as_a_path(
    tmp_path: Path, apm_binary_path: Path, args: tuple[str, ...]
) -> None:
    """Nothing declares the id, so three segments stay ``acme/team`` plus a path."""
    world = _World(tmp_path, apm_binary_path, "acme/team/skills")
    _seed_shorter_id(world)

    with world.serve():
        world.install("acme/team/skills#1.0.0", *args)

    (row,) = load_yaml(world.project / "apm.lock.yaml")["dependencies"]
    assert (row["repo_url"], row["virtual_path"]) == ("acme/team", "skills")


_SPLIT = {"id": "acme/team", "path": "skills/alpha", "version": "1.0.0"}
_NOTICE = "registry 'fixture' also serves the package 'acme/team/skills/alpha'"


def _split_world(tmp_path: Path, binary: Path, *, longer_id: bool) -> _World:
    """A project holding the entry an affected version leaves behind."""
    world = _World(tmp_path, binary, "acme/team/skills/alpha" if longer_id else "acme/other")
    _seed_shorter_id(world)
    _write(world, "dependencies", _SPLIT)
    return world


def _notices(result: CommandResult) -> list[str]:
    """The notice lines of *result*, each with the wrapping of a terminal undone."""
    output = " ".join((result.stdout + "\n" + result.stderr).split())
    assert output.isascii(), output
    return [part for part in output.split("[!] ")[1:] if _NOTICE in part]


_COMMANDS = [("install",), ("install", "--frozen"), ("audit",), ("audit", "--ci")]


def test_a_split_id_is_reported_with_a_restore_that_works(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _split_world(tmp_path, apm_binary_path, longer_id=True)

    with world.serve():
        for command in (("install",), *_COMMANDS):
            result = world.attempt(*command)
            assert result.returncode == 0, result.stdout + result.stderr
            (notice,) = _notices(result)
            assert "'id: acme/team' with 'path: skills/alpha'" in notice
            assert "set 'id: acme/team/skills/alpha' and remove 'path:' in apm.yml" in notice
            assert "then run 'apm install'" in notice

        # The step as printed.
        entry = {"id": "acme/team/skills/alpha", "version": "1.0.0"}
        _write(world, "dependencies", entry)
        lock = (world.project / "apm.lock.yaml").read_bytes()
        frozen = world.attempt("install", "--frozen")  # the lock still holds the other one
        assert frozen.returncode == 1, frozen.stdout + frozen.stderr
        assert (world.project / "apm.lock.yaml").read_bytes() == lock
        for command in (("install",), *_COMMANDS):
            result = world.attempt(*command)
            assert result.returncode == 0, result.stdout + result.stderr
            assert _notices(result) == []

    assert load_yaml(world.project / "apm.yml")["dependencies"]["apm"] == [entry]
    _assert_declared_package(world, "acme/team/skills/alpha", _ALL)


@pytest.mark.parametrize("path", [None, "skills/alpha"], ids=["whole", "path"])
def test_control_changed_bytes_of_the_locked_package_are_still_refused(
    tmp_path: Path, apm_binary_path: Path, path: str | None
) -> None:
    """The same id and path: other bytes under the locked version stop the update."""
    world = _World(tmp_path, apm_binary_path, "acme/other")
    _seed_shorter_id(world)
    entry = {"id": "acme/team", "version": "1.0.0", **({"path": path} if path else {})}
    _write(world, "dependencies", entry)

    with world.serve():
        world.install()
        before = (world.project / "apm.lock.yaml").read_bytes()
        world.gateway.registry.seed("acme/team", "1.0.0", world.archive)
        result = world.attempt("update", "--yes")

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert "Content hash mismatch for" in output
    assert (world.project / "apm.lock.yaml").read_bytes() == before


def test_a_json_audit_report_stays_parseable_beside_the_notice(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _split_world(tmp_path, apm_binary_path, longer_id=True)

    with world.serve():
        world.install()
        for command in (("audit",), ("audit", "--ci")):
            result = world.attempt(*command, "--format", "json")
            assert result.returncode == 0, result.stdout + result.stderr
            json.loads(result.stdout)
            assert _NOTICE in " ".join(result.stderr.split())


@pytest.mark.parametrize("command", _COMMANDS, ids=" ".join)
def test_control_a_sub_path_that_is_no_package_prints_nothing(
    tmp_path: Path, apm_binary_path: Path, command: tuple[str, ...]
) -> None:
    world = _split_world(tmp_path, apm_binary_path, longer_id=False)

    with world.serve():
        world.install()
        result = world.attempt(*command)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "also serves" not in result.stdout + result.stderr


def test_control_a_shorthand_path_prints_nothing(tmp_path: Path, apm_binary_path: Path) -> None:
    """APM never writes a shorthand for a split id, and it holds no ``path:`` to remove."""
    world = _split_world(tmp_path, apm_binary_path, longer_id=True)
    _write(world, "dependencies", "acme/team/skills/alpha#1.0.0")

    with world.serve():
        result = world.attempt("install")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "also serves" not in result.stdout + result.stderr


@pytest.mark.parametrize("command", [("install",), ("update", "--yes")], ids=" ".join)
@pytest.mark.parametrize("shorter", ["missing", "path-not-installable"])
def test_a_failing_shorter_package_still_prints_the_restore_step(
    tmp_path: Path, apm_binary_path: Path, shorter: str, command: tuple[str, ...]
) -> None:
    """A fresh checkout fails on the shorter id, after the notice names the longer one."""
    world = _World(tmp_path, apm_binary_path, "acme/team/skills/alpha")
    if shorter != "missing":
        files = [("apm.yml", "name: team\nversion: 1.0.0\n"), ("skills/alpha/notes.txt", "x\n")]
        world.gateway.registry.seed("acme/team", "1.0.0", flat_registry_archive(files))
    _write(world, "dependencies", _SPLIT)

    with world.serve():
        failed = world.attempt(*command)
        assert failed.returncode == 1, failed.stdout + failed.stderr
        assert len(_notices(failed)) == 1, failed.stdout + failed.stderr

        _write(world, "dependencies", {"id": "acme/team/skills/alpha", "version": "1.0.0"})
        world.install()

    _assert_declared_package(world, "acme/team/skills/alpha", _ALL)


@pytest.mark.parametrize("command", [("install",), ("audit", "--ci")], ids=" ".join)
def test_a_denied_entry_is_refused_before_the_registry_is_asked(
    tmp_path: Path, apm_binary_path: Path, command: tuple[str, ...]
) -> None:
    world = _split_world(tmp_path, apm_binary_path, longer_id=True)
    policy = world.policy.read_text(encoding="ascii")
    world.policy.write_text(policy.replace("contoso/forbidden", "acme/team/**"), encoding="ascii")

    with world.serve() as proxy:
        result = world.attempt(*command, "--policy", str(world.policy))

    assert result.returncode == 1, result.stdout + result.stderr
    assert "also serves" not in result.stdout + result.stderr
    assert not [r for r in proxy.observations if "/packages/" in r.path]


def _cased_split_world(tmp_path: Path, binary: Path, path: str) -> _World:
    """A split whose ``path:`` keeps casing that an ``id:`` would fold."""
    world = _World(tmp_path, binary, f"acme/team/{path}")
    body = "---\nname: alpha\ndescription: other\n---\nOTHER PACKAGE\n"
    files = [("apm.yml", "name: team\nversion: 1.0.0\n"), (f"{path}/SKILL.md", body)]
    world.gateway.registry.seed("acme/team", "1.0.0", flat_registry_archive(files))
    _write(world, "dependencies", {**_SPLIT, "path": path})
    return world


@pytest.mark.parametrize("denied", [True, False], ids=["denied", "control"])
@pytest.mark.parametrize("command", [("install",), ("audit", "--ci")], ids=" ".join)
def test_a_longer_id_the_policy_denies_is_never_looked_up(
    tmp_path: Path, apm_binary_path: Path, command: tuple[str, ...], denied: bool
) -> None:
    """A deny ignores the casing of an id, but not of the entry's own path."""
    world = _cased_split_world(tmp_path, apm_binary_path, "Skills/Alpha")
    with world.serve() as proxy:
        world.install()
        if denied:
            policy = world.policy.read_text(encoding="ascii")
            policy = policy.replace("contoso/forbidden", "acme/team/skills/alpha")
            world.policy.write_text(policy, encoding="ascii")
        proxy.clear()
        result = world.attempt(*command, "--policy", str(world.policy))

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    longer = "/packages/acme/team/skills/alpha/"
    asked = [r for r in proxy.observations if longer in unquote(r.path).lower()]
    assert bool(asked) is not denied, output
    assert ("also serves" in output) is not denied, output


@pytest.mark.parametrize("flag", ["--policy", "--policy-add"])
def test_an_audit_flag_that_denies_the_entry_stops_the_lookup(
    tmp_path: Path, apm_binary_path: Path, flag: str
) -> None:
    """The notice follows the policy the audit itself enforces, merged layers included."""
    world = _split_world(tmp_path, apm_binary_path, longer_id=True)
    deny = world.policy.read_text(encoding="ascii").replace("contoso/forbidden", "acme/team/**")
    denying = world.policy.with_name("deny.yml")
    denying.write_text(deny, encoding="ascii")
    base = ("--policy", str(world.policy)) if flag == "--policy-add" else ()

    with world.serve() as proxy:
        world.install()
        proxy.clear()
        result = world.attempt("audit", "--ci", *base, flag, str(denying))

    assert result.returncode == 1, result.stdout + result.stderr
    assert "also serves" not in result.stdout + result.stderr
    longer = "/packages/acme/team/skills/alpha/"
    assert not [r for r in proxy.observations if longer in unquote(r.path)]


@pytest.mark.parametrize("command", _COMMANDS, ids=" ".join)
def test_a_malformed_version_list_prints_nothing_and_changes_nothing(
    tmp_path: Path, apm_binary_path: Path, command: tuple[str, ...]
) -> None:
    """The lookup is optional: an unusable answer is no answer."""
    world = _split_world(tmp_path, apm_binary_path, longer_id=True)
    handle = world.gateway.registry.handle
    asked = []

    def malformed(request: ScriptedRequest) -> ScriptedResponse:
        if unquote(request.path).endswith("/acme/team/skills/alpha/versions"):
            asked.append(request.path)
            return ScriptedResponse(
                200, {"Content-Type": "application/json"}, b'{"versions": [null]}'
            )
        return handle(request)

    world.gateway.registry.handle = malformed
    with world.serve():
        world.install()
        asked.clear()
        result = world.attempt(*command)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "also serves" not in result.stdout + result.stderr
    assert asked


def test_an_entry_of_a_newer_manifest_is_read_under_its_own_rules(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A field this APM does not know neither stops the install nor hides the notice."""
    world = _split_world(tmp_path, apm_binary_path, longer_id=True)
    manifest = load_yaml(world.project / "apm.yml")
    manifest["$schema"] = NEWER_SCHEMA
    manifest["dependencies"]["apm"] = [{**_SPLIT, "future": True}]
    dump_yaml(manifest, world.project / "apm.yml")

    with world.serve():
        for command in (("install",), ("audit",)):
            result = world.attempt(*command)
            assert result.returncode == 0, result.stdout + result.stderr
            assert len(_notices(result)) == 1, result.stdout + result.stderr


@pytest.mark.parametrize("path", ["skills/alpha", "Skills/Alpha"])
def test_the_notice_finds_the_registry_the_lockfile_records(
    tmp_path: Path, apm_binary_path: Path, path: str
) -> None:
    """Without a default registry, the lock row alone says which one serves the entry.

    An ``id:`` folds the casing a ``path:`` keeps, so the restored entry can miss
    that row: the step names the registry.
    """
    longer = f"acme/team/{path}"
    world = _cased_split_world(tmp_path, apm_binary_path, path)

    with world.serve():
        world.install()
        manifest = load_yaml(world.project / "apm.yml")
        del manifest["registries"]["default"]
        dump_yaml(manifest, world.project / "apm.yml")
        for command in _COMMANDS:
            shutil.rmtree(world.project / "apm_modules", ignore_errors=True)
            result = world.attempt(*command)
            output = result.stdout + result.stderr
            assert result.returncode == 0, output
            joined = " ".join(output.split())
            assert joined.count(f"also serves the package '{longer}'") == 1, output
            step = f"set 'id: {longer}' and 'registry: fixture' and remove 'path:' in apm.yml"
            assert step in joined, output

        # The step as printed.
        entry = {"id": longer, "registry": "fixture", "version": "1.0.0"}
        _write(world, "dependencies", entry)
        world.install()
        world.run("audit", "--ci")

    _assert_declared_package(world, longer, _ALL)


@pytest.mark.parametrize(
    ("url", "token"),
    [("http://127.0.0.1:9/apm", "fixture-token"), ("http://192.168.0.1:9/apm", None)],
    ids=["credential-over-http", "http-not-loopback"],
)
def test_a_registry_the_client_refuses_never_stops_an_install(
    tmp_path: Path, apm_binary_path: Path, url: str, token: str | None
) -> None:
    """The installed packages need no registry, so the notice may not demand one."""
    world = _split_world(tmp_path, apm_binary_path, longer_id=True)
    with world.serve():
        world.install()
        manifest = load_yaml(world.project / "apm.yml")
        manifest["registries"]["fixture"]["url"] = url
        dump_yaml(manifest, world.project / "apm.yml")
        if token:
            config = world.isolated.config_root / "config.json"
            settings = json.loads(config.read_text(encoding="utf-8"))
            settings["registries"] = {"fixture": {"url": url, "token": token}}
            config.write_text(json.dumps(settings), encoding="utf-8")
        for command in _COMMANDS:
            result = world.attempt(*command)
            assert result.returncode == 0, result.stdout + result.stderr
            assert _notices(result) == []


@pytest.mark.parametrize("default", [True, False], ids=["default", "registry-from-lock"])
def test_an_install_into_another_root_prints_the_notice(
    tmp_path: Path, apm_binary_path: Path, default: bool
) -> None:
    """``--root`` keeps apm.yml here and writes the lockfile and packages there."""
    world = _split_world(tmp_path, apm_binary_path, longer_id=True)
    root = world.isolated.work_root / "deploy"
    root.mkdir()

    with world.serve():
        world.install("--root", str(root))
        if not default:
            manifest = load_yaml(world.project / "apm.yml")
            del manifest["registries"]["default"]
            dump_yaml(manifest, world.project / "apm.yml")
        result = world.attempt("install", "--root", str(root))

    assert result.returncode == 0, result.stdout + result.stderr
    assert (root / "apm.lock.yaml").is_file()
    assert not (world.project / "apm.lock.yaml").exists()
    assert len(_notices(result)) == 1, result.stdout + result.stderr


def test_a_user_scope_notice_names_the_user_scope_command(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """User scope keeps apm.yml and the lockfile in ``$APM_HOME``, not in the project."""
    world = _split_world(tmp_path, apm_binary_path, longer_id=True)

    with world.serve():
        home = Path(world.env.get("APM_HOME") or Path(world.env["HOME"]) / ".apm")
        home.mkdir(parents=True, exist_ok=True)
        shutil.move(world.project / "apm.yml", home / "apm.yml")
        result = world.attempt("install", "-g")

    assert result.returncode == 0, result.stdout + result.stderr
    assert (home / "apm.lock.yaml").is_file()
    (notice,) = _notices(result)
    assert "then run 'apm install -g'" in notice


_WHOLE = {"id": "acme/team/skills/alpha", "version": "1.0.0"}
_REF_LINE = "manifest ref '{}' != lockfile ref '1.0.0'"
_GENERIC_REASON = "declared source, ref, host provider, or transport differs from apm.lock.yaml"
_FROZEN_OR_AUDIT = [
    (("audit", "--ci"), ("install",)),
    (("install", "--frozen"), ("install", "--no-frozen")),
]


def _refusal(
    world: _World, command: tuple[str, ...], remedy: tuple[str, ...]
) -> tuple[CommandResult, str]:
    """*command*'s result and unwrapped output: it names *remedy* and changes no file."""
    names = ("apm.yml", "apm.lock.yaml")
    before = [(world.project / name).read_bytes() for name in names]
    result = world.attempt(*command)
    output = " ".join((result.stdout + "\n" + result.stderr).split())
    assert output.isascii(), output
    assert f"'apm {' '.join(remedy)}'" in output, output
    assert [(world.project / name).read_bytes() for name in names] == before
    return result, output


@pytest.mark.parametrize("version", ["1.0.0", "^1.0.0"], ids=["exact", "range"])
@pytest.mark.parametrize(
    ("installed", "declared", "line"),
    [
        (
            _SPLIT,
            _WHOLE,
            "id 'acme/team/skills/alpha' is recorded as 'acme/team' + path 'skills/alpha'",
        ),
        (
            _WHOLE,
            _SPLIT,
            "id 'acme/team' + path 'skills/alpha' is recorded as 'acme/team/skills/alpha'",
        ),
    ],
    ids=["restored", "split"],
)
@pytest.mark.parametrize(("command", "remedy"), _FROZEN_OR_AUDIT, ids=["audit", "frozen"])
def test_a_changed_id_split_is_named_with_both_spellings(
    tmp_path: Path,
    apm_binary_path: Path,
    command: tuple[str, ...],
    remedy: tuple[str, ...],
    installed: dict,
    declared: dict,
    line: str,
    version: str,
) -> None:
    """The version is the same, so the line names what does differ (#7881)."""
    world = _split_world(tmp_path, apm_binary_path, longer_id=True)
    _write(world, "dependencies", {**installed, "version": version})

    with world.serve():
        world.install()
        _write(world, "dependencies", {**declared, "version": version})
        result, output = _refusal(world, command, remedy)
        assert result.returncode == 1, output
        assert output.count(f"- acme/team/skills/alpha: {line}") == 1, output
        assert "!= lockfile ref" not in output and _GENERIC_REASON not in output, output

        # The step as printed.
        world.install(*remedy[1:])
        for converged in (("audit", "--ci"), ("install", "--frozen")):
            result = world.attempt(*converged)
            assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("installed", [_WHOLE, _SPLIT], ids=["same-split", "other-split"])
@pytest.mark.parametrize(("command", "remedy"), _FROZEN_OR_AUDIT, ids=["audit", "frozen"])
def test_control_a_changed_version_keeps_its_line(
    tmp_path: Path,
    apm_binary_path: Path,
    command: tuple[str, ...],
    remedy: tuple[str, ...],
    installed: dict,
) -> None:
    world = _split_world(tmp_path, apm_binary_path, longer_id=True)
    _write(world, "dependencies", installed)

    with world.serve():
        world.install()
        _write(world, "dependencies", {**_WHOLE, "version": "2.0.0"})
        result, output = _refusal(world, command, remedy)

    assert result.returncode == 1, output
    line = _REF_LINE.format("2.0.0") if command[0] == "audit" else _GENERIC_REASON
    assert f"- acme/team/skills/alpha: {line}" in output, output
    assert "is recorded as" not in output, output
