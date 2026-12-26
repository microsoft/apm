"""One package is declared once across dependencies and devDependencies (#3693).

npm semantics: ``apm install --dev X`` with X in ``dependencies`` moves it to
``devDependencies``; a plain ``apm install X`` keeps X where
``devDependencies`` already declares it.  ``apm uninstall X`` removes every
declaration of X -- both sections and every spelling -- so a hand-written
duplicate is never stuck.

Packages named on the ``apm install`` command line are declared under
``GENERIC_HOST`` so their validation probe never calls the github.com API.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._dependency_graph_world import GENERIC_HOST, NO_POLICY, World, remote

pytestmark = [pytest.mark.integration, pytest.mark.requires_apm_binary, pytest.mark.e2e]

_C = f"{GENERIC_HOST}/test/c"


def _world(tmp_path: Path, apm_binary_path: Path, *, c_spec: str = _C) -> World:
    world = World.create(tmp_path, apm_binary_path)
    world.serve_on(GENERIC_HOST)
    world.publish("e")
    world.publish("c", [remote("e")])
    world.publish("d")
    world.manifest([c_spec, "test/d"])
    world.apm("install", NO_POLICY)
    return world


def _sections(world: World) -> tuple[list[object], list[object]]:
    manifest = load_yaml(world.project / "apm.yml")
    prod = (manifest.get("dependencies") or {}).get("apm") or []
    dev = (manifest.get("devDependencies") or {}).get("apm") or []
    return prod, dev


def _assert_printed_once(result, line: str) -> None:
    lines = [raw.rstrip() for raw in result.stdout.splitlines()]
    assert lines.count(line) == 1, f"{line!r} x{lines.count(line)}\nstdout={result.stdout}"


def test_install_dev_moves_and_plain_install_keeps(tmp_path: Path, apm_binary_path: Path) -> None:
    world = _world(tmp_path, apm_binary_path)

    result = world.apm("install", "--dev", _C, NO_POLICY)
    assert f"Moved {_C} from dependencies to devDependencies" in result.stdout
    assert _sections(world) == (["test/d"], [_C])
    locked = world.locked()
    assert locked["test/c"]["is_dev"] is True
    assert locked["test/e"]["is_dev"] is True
    lock_before = world.lock_bytes()
    world.apm("install", NO_POLICY)
    assert world.lock_bytes() == lock_before

    # A plain install of a dev-declared package keeps it in devDependencies.
    world.apm("install", _C, NO_POLICY)
    assert _sections(world) == (["test/d"], [_C])
    assert world.lock_bytes() == lock_before
    world.cross_check(present={"test/c", "test/d", "test/e"})

    world.apm("uninstall", _C)
    assert _sections(world) == (["test/d"], [])
    assert world.deployed() == {"d.instructions.md"}
    world.cross_check(present={"test/d"}, absent=frozenset({"test/c", "test/e"}))


def test_uninstall_removes_every_declaration_of_one_package(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path, c_spec="test/c")
    manifest = load_yaml(world.project / "apm.yml")
    manifest["dependencies"]["apm"] = ["test/c", remote("c"), "test/d"]
    manifest["devDependencies"] = {"apm": [{"git": remote("c")}]}
    dump_yaml(manifest, world.project / "apm.yml")
    world.apm("install", NO_POLICY)

    preview = world.apm("uninstall", "https://github.com/test/c", "--dry-run")
    assert "Ambiguous" not in preview.stdout
    assert _sections(world)[1] == [{"git": remote("c")}]
    # Three declarations share one label; each removal line prints once (#4331).
    _assert_printed_once(preview, "[i]   - test/c from apm.yml")

    removed = world.apm("uninstall", "https://github.com/test/c")
    _assert_printed_once(removed, "[i] Removed test/c from dependencies.apm in apm.yml")
    _assert_printed_once(removed, "[i] Removed test/c from devDependencies.apm in apm.yml")
    assert _sections(world) == (["test/d"], [])
    assert world.modules() == {"test/d"}
    assert world.deployed() == {"d.instructions.md"}
    lock_before = world.lock_bytes()
    world.apm("install", NO_POLICY)
    assert world.lock_bytes() == lock_before
    world.cross_check(present={"test/d"}, absent=frozenset({"test/c", "test/e"}))


def test_cross_section_moves_keep_the_declared_pin(tmp_path: Path, apm_binary_path: Path) -> None:
    """A move or keep reuses the existing declaration's ref and skills (#3693)."""
    world = World.create(tmp_path, apm_binary_path)
    world.serve_on(GENERIC_HOST)
    rules = world.publish("c") / ".apm" / "instructions" / "c.instructions.md"
    releases = []
    for text in ("c v1", "c v2 on main"):
        rules.write_text(f"---\napplyTo: '**/*.py'\n---\n{text}\n", encoding="ascii")
        releases.append(world.factory.commit(world.repos["c"], message=text))
    world.factory.tag(world.repos["c"], "v1.0.0", releases[0])
    first = releases[0]
    pinned = {"git": remote("c", GENERIC_HOST), "ref": "v1.0.0"}
    world.manifest([pinned])
    world.apm("install", NO_POLICY)
    lock_before = world.lock_bytes()
    assert world.locked()["test/c"]["resolved_commit"] == first.sha

    # --dev moves the pinned declaration, not a bare copy tracking main.
    world.apm("install", "--dev", _C, NO_POLICY)
    assert _sections(world) == ([], [pinned])
    locked = world.locked()["test/c"]
    assert locked["resolved_commit"] == first.sha and locked["is_dev"] is True

    # A bare install keeps the dev declaration and its pin untouched.
    manifest_before = (world.project / "apm.yml").read_bytes()
    lock_dev = world.lock_bytes()
    world.apm("install", _C, NO_POLICY)
    assert (world.project / "apm.yml").read_bytes() == manifest_before
    assert world.lock_bytes() == lock_dev
    assert lock_dev != lock_before
    world.cross_check(present={"test/c"})


_D = f"{GENERIC_HOST}/test/d"
_REFUSED_C = f"http://{_C}"  # refused at validation without --allow-insecure


def _scoped_world(tmp_path: Path, apm_binary_path: Path, scope: str) -> tuple[World, Path, tuple]:
    """c declared in ``dependencies`` and installed; d published, undeclared."""
    world = World.create(tmp_path, apm_binary_path)
    world.serve_on(GENERIC_HOST)
    world.publish("c")
    world.publish("d")
    world.manifest([_C])
    flags: tuple[str, ...] = ()
    manifest = world.project / "apm.yml"
    if scope == "user":
        flags, manifest = ("-g",), world.isolated.config_root / "apm.yml"
        (world.project / "apm.yml").replace(manifest)
    world.apm("install", *flags)
    return world, manifest, flags


def _declared(manifest: Path) -> tuple[list[object], list[object]]:
    data = load_yaml(manifest)
    prod = (data.get("dependencies") or {}).get("apm") or []
    dev = (data.get("devDependencies") or {}).get("apm") or []
    return prod, dev


def _assert_ascii(result) -> None:
    (result.stdout + result.stderr).encode("ascii")


@pytest.mark.parametrize("scope", ["project", "user"])
def test_install_dev_never_moves_a_refused_package(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """#8002: a refused package keeps its ``dependencies`` declaration; d is still added."""
    world, manifest, flags = _scoped_world(tmp_path, apm_binary_path, scope)

    result = world.apm("install", *flags, "--dev", _REFUSED_C, _D)
    assert _declared(manifest) == ([_C], [_D])
    lines = [line.strip() for line in (result.stdout + result.stderr).splitlines()]
    assert lines.count(f"[x] {_REFUSED_C} -- HTTP dependency (unencrypted)") == 1, lines
    assert "Moved" not in result.stdout, result.stdout
    _assert_ascii(result)


@pytest.mark.parametrize("scope", ["project", "user"])
def test_install_dev_moves_every_accepted_package(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """#8002 control: when both are accepted, c moves and d is added, as before."""
    world, manifest, flags = _scoped_world(tmp_path, apm_binary_path, scope)

    result = world.apm("install", *flags, "--dev", _C, _D)
    assert _declared(manifest) == ([], [_C, _D])
    _assert_printed_once(result, f"[i] Moved {_C} from dependencies to devDependencies")
    _assert_ascii(result)


@pytest.mark.parametrize("scope", ["project", "user"])
def test_install_dev_with_every_package_refused_changes_nothing(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """#8002 control: the only package refused leaves apm.yml byte for byte."""
    world, manifest, flags = _scoped_world(tmp_path, apm_binary_path, scope)
    before = manifest.read_bytes()

    result = world.apm("install", *flags, "--dev", _REFUSED_C, expect=1)
    assert manifest.read_bytes() == before
    assert "All packages failed validation" in result.stdout + result.stderr
    assert "Moved" not in result.stdout, result.stdout
    _assert_ascii(result)


def _local_skill_package(world: World) -> None:
    skill = world.project / "vendor" / "a" / ".apm" / "skills" / "a-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: a-skill\ndescription: a\n---\nbody\n", encoding="ascii"
    )
    (world.project / "vendor" / "a" / "apm.yml").write_text(
        "name: a\nversion: 1.0.0\n", encoding="ascii"
    )


def _deployed_skills(world: World) -> set[str]:
    return {
        p.relative_to(world.project).as_posix()
        for root in (".github/skills", ".agents/skills")
        for p in (world.project / root).rglob("*")
        if p.is_file()
    }


@pytest.mark.parametrize(
    "second_spelling",
    ["./vendor/a/", "./vendor/./a"],
    ids=["trailing-slash", "dot"],
)
def test_one_directory_spelled_two_ways_is_one_package(
    tmp_path: Path, apm_binary_path: Path, second_spelling: str
) -> None:
    """#5455: trailing-slash and '.' spellings of one local directory are refused before any write.

    A refused install leaves a legacy ``apm.lock`` unmigrated.
    """
    world = World.create(tmp_path, apm_binary_path)
    _local_skill_package(world)
    world.manifest(["./vendor/a", second_spelling])
    manifest_before = (world.project / "apm.yml").read_bytes()
    legacy_lock = world.project / "apm.lock"
    legacy_lock.write_text("lockfile_version: '1'\ndependencies: []\n", encoding="ascii")

    install_result = world.apm("install", NO_POLICY, expect=1)

    expected = (
        "[x] apm.yml declares the same local dependency directory twice: "
        f"'./vendor/a' and '{second_spelling}'. Remove the duplicate entry and re-run."
    )
    assert expected in install_result.stderr.replace("\r\n", "\n").splitlines()
    assert (world.project / "apm.yml").read_bytes() == manifest_before
    assert legacy_lock.read_text(encoding="ascii") == "lockfile_version: '1'\ndependencies: []\n"
    assert not (world.project / "apm.lock.yaml").exists()
    assert _deployed_skills(world) == set()
    assert not (world.project / "apm_modules").exists()


def test_one_directory_spelled_once_installs_one_package(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5455 control: a manifest that names the directory once installs it unchanged."""
    world = World.create(tmp_path, apm_binary_path)
    _local_skill_package(world)
    world.manifest(["./vendor/a"])

    result = world.apm("install", NO_POLICY)

    assert result.returncode == 0
    rows = load_yaml(world.project / "apm.lock.yaml").get("dependencies") or []
    assert [row.get("local_path") for row in rows] == ["./vendor/a"]
    skills = [p for p in _deployed_skills(world) if p.endswith("/a-skill/SKILL.md")]
    assert skills, _deployed_skills(world)
    assert (world.project / skills[0]).read_text(encoding="ascii").endswith("body\n")


def _project_files(world: World) -> dict[str, bytes]:
    return {
        p.relative_to(world.project).as_posix(): p.read_bytes()
        for p in world.project.rglob("*")
        if p.is_file()
    }


def _refusal(first: str, second: str) -> str:
    return (
        "[x] apm.yml declares the same local dependency directory twice: "
        f"'{first}' and '{second}'. Remove the duplicate entry and re-run."
    )


@pytest.mark.parametrize(
    "second_spelling",
    ["./vendor//a", "././vendor/a", "./vendor/a//"],
    ids=["double-separator", "leading-dot-segments", "trailing-double-separator"],
)
def test_trivially_equivalent_spellings_are_refused_and_the_remedy_installs(
    tmp_path: Path, apm_binary_path: Path, second_spelling: str
) -> None:
    """#5455: empty and '.' segments fold lexically; the refusal comes before any write.

    Following the printed remedy (remove the duplicate entry, re-run) installs one package.
    """
    world = World.create(tmp_path, apm_binary_path)
    _local_skill_package(world)
    world.manifest(["./vendor/a", second_spelling])
    before = _project_files(world)

    for args in (("install", NO_POLICY), ("install", "--dry-run", NO_POLICY)):
        result = world.apm(*args, expect=1)
        lines = result.stderr.replace("\r\n", "\n").splitlines()
        assert _refusal("./vendor/a", second_spelling) in lines, (args, result.stderr)
        assert _project_files(world) == before, args

    world.manifest(["./vendor/a"])
    world.apm("install", NO_POLICY)
    rows = load_yaml(world.project / "apm.lock.yaml").get("dependencies") or []
    assert [row.get("local_path") for row in rows] == ["./vendor/a"]


@pytest.mark.parametrize("shape", ["dot-dot", "symlink", "case", "absolute"])
def test_spellings_that_differ_beyond_empty_and_dot_segments_install_as_before(
    tmp_path: Path, apm_binary_path: Path, shape: str
) -> None:
    """#5455 parity with v0.40.2: the check is lexical, so these manifests still install.

    ``..`` is not resolved, links are not followed, case is not folded and an
    absolute path is not compared with a relative one.
    """
    world = World.create(tmp_path, apm_binary_path)
    _local_skill_package(world)
    (world.project / "vendor" / "b").mkdir()
    (world.project / "vendor" / "link").symlink_to("a", target_is_directory=True)
    second = {
        "dot-dot": "./vendor/b/../a",
        "symlink": "./vendor/link",
        "case": "./Vendor/A",
        "absolute": (world.project / "vendor" / "a").as_posix(),
    }[shape]
    if shape == "case" and not (world.project / "Vendor" / "A").is_dir():
        pytest.skip("case-sensitive volume: ./Vendor/A is not a directory")
    world.manifest(["./vendor/a", second])

    result = world.apm("install", NO_POLICY)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "declares the same local dependency directory twice" not in result.stderr
    assert (world.project / "apm.lock.yaml").is_file()


def test_a_spelling_in_dev_dependencies_collides_with_one_in_dependencies(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5455 E10: the check spans dependencies and devDependencies."""
    world = World.create(tmp_path, apm_binary_path)
    _local_skill_package(world)
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["copilot"],
            "dependencies": {"apm": ["./vendor/a"]},
            "devDependencies": {"apm": ["./vendor/a/"]},
        },
        world.project / "apm.yml",
    )
    before = _project_files(world)

    for args in (("install", NO_POLICY), ("install", "--dry-run", NO_POLICY)):
        result = world.apm(*args, expect=1)
        lines = result.stderr.replace("\r\n", "\n").splitlines()
        assert _refusal("./vendor/a", "./vendor/a/") in lines, (args, result.stderr)
        assert _project_files(world) == before, args


def test_a_dry_run_that_adds_a_second_spelling_is_refused(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5455: `install --dry-run ./vendor/a/` over a manifest naming ./vendor/a refuses, rc 1."""
    world = World.create(tmp_path, apm_binary_path)
    _local_skill_package(world)
    world.manifest(["./vendor/a"])
    before = _project_files(world)

    result = world.apm("install", "--dry-run", "./vendor/a/", NO_POLICY, expect=1)

    lines = result.stderr.replace("\r\n", "\n").splitlines()
    assert _refusal("./vendor/a", "./vendor/a/") in lines, result.stdout + result.stderr
    assert _project_files(world) == before


def test_a_manifest_without_version_fails_as_v0_40_2_did(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5455: the duplicate check never pre-empts the manifest error the normal flow owns.

    A manifest missing ``version`` (with a duplicate entry too) exits 1 with
    v0.40.2's single parse error, written nowhere else.
    """
    world = World.create(tmp_path, apm_binary_path)
    _local_skill_package(world)
    dump_yaml(
        {
            "name": "proj",
            "targets": ["copilot"],
            "dependencies": {"apm": ["./vendor/a", "./vendor/a/"]},
        },
        world.project / "apm.yml",
    )
    before = _project_files(world)

    result = world.apm("install", NO_POLICY, expect=1)

    lines = (result.stdout + result.stderr).replace("\r\n", "\n").splitlines()
    error = "[x] Failed to parse apm.yml: Missing required field 'version' in apm.yml"
    assert lines.count(error) == 1, lines
    assert not [line for line in lines if "declares the same local dependency" in line]
    assert _project_files(world) == before
