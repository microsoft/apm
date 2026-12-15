"""A failed install restores every file it deployed (#5579).

PROMISE: P-LAW-transaction.failed_command_preserves_state -- an install that
refuses to lock a dependency it already deployed (its commit could not be
resolved, the #5552 fail-closed path) exits non-zero and leaves apm.yml, the
lockfile and every deployed file byte-identical to before the run; a file that
existed before is restored, never deleted, and no file is left for the user to
remove by hand (source: #5579 scope record).
PROMISE: P-LAW-outcome.status_matches_state -- the exit code is 1 and no lock
row is written without its commit.

CELL: OP=install (fresh, two dependencies) | install --update (seeded lock)
SRC=git(github.com, anonymous) + local REF=unpinned PRIM=instruction
NET=commits-API-5xx + ref-listing-fails FAIL=lock-build. The commits API answers
503 and ``info/refs`` fails, so the commit stays unresolved however the
resolver retries; the content still downloads, so the refusal happens after
the integrators wrote it.
"""

from __future__ import annotations

import json

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.scenarios._kit import serve_repository
from tests.lifecycle.world.services import API_HOST, GITHUB_HOST
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-transaction.failed_command_preserves_state",
        "P-LAW-outcome.status_matches_state",
        "P-INV-I7",
        "P-INV-I8",
    ),
]

SLUG = "rollback5579/rules"
FILE = "instructions/csharp.instructions.md"
DEP = f"{SLUG}/{FILE}"
DEPLOYED = ".github/instructions/csharp.instructions.md"
RULE = "---\napplyTo: '**'\ndescription: csharp\n---\n# C# rules {}\n"


def _remote(world):
    """Serve one rules repository; return a callable that commits new content."""
    factory = LocalGitRepositoryFactory(world.root / "rollback-repos", env=world.env)
    tree = world.root / "rollback-src"
    (tree / FILE).parent.mkdir(parents=True)
    (tree / FILE).write_text(RULE.format("v1"), encoding="ascii")
    repository = factory.create("rollback5579-rules", source_tree=tree)
    factory.commit(repository, message="v1")
    serve_repository(world, SLUG, repository.origin)

    def advance() -> None:
        (repository.worktree / FILE).write_text(RULE.format("v2"), encoding="ascii")
        factory.commit(repository, message="v2")

    return advance


def _project(world, *dependencies: str) -> None:
    local = world.project / "pkgs" / "good"
    (local / ".apm" / "instructions").mkdir(parents=True, exist_ok=True)
    (local / "apm.yml").write_text("name: good\nversion: 1.0.0\n", encoding="ascii")
    (local / ".apm" / "instructions" / "good.instructions.md").write_text(
        "---\napplyTo: '**'\n---\nGood.\n", encoding="ascii"
    )
    manifest = {
        "name": "rollback-consumer",
        "version": "1.0.0",
        "dependencies": {"apm": list(dependencies)},
    }
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")


def _fail_commit_resolution(world) -> None:
    world.services.script(API_HOST, f"/repos/{SLUG}/commits", 503)
    world.services.script(
        GITHUB_HOST, f"/{SLUG}", 503, when=lambda request: "/info/refs" in request.path
    )


def _tree(root) -> dict[str, bytes]:
    """apm.yml, the lockfile and every deployed file, byte for byte."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def _out(result) -> str:
    return f"{result.stdout}\n{result.stderr}"


def _assert_refused_unchanged(world, result, before: dict[str, bytes]) -> None:
    out = _out(result)
    assert result.returncode == 1, out  # I8
    assert SLUG in out or "csharp.instructions.md" in out, out
    assert "remains in place" not in out and "does not track" not in out, out
    after = _tree(world.project)
    changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
    assert changed == [], f"a failed install changed {changed}\n{out}"


def test_a_refused_lock_restores_what_the_install_deployed(lifecycle_world) -> None:
    """Fresh install of a good local package and an unresolvable one: nothing remains."""
    world = lifecycle_world
    _remote(world)
    _project(world, "./pkgs/good", DEP)
    before = _tree(world.project)
    _fail_commit_resolution(world)

    result = driver.run(world, "install --target copilot")

    _assert_refused_unchanged(world, result, before)
    assert not (world.project / DEPLOYED).exists()

    # Once the commit resolves again, rerunning the same install completes and converges (I2).
    world.services.reset()
    rerun = driver.run(world, "install --target copilot")
    assert rerun.returncode == 0, _out(rerun)
    assert (world.project / DEPLOYED).is_file()
    converged = _tree(world.project)
    again = driver.run(world, "install --target copilot")
    assert again.returncode == 0, _out(again)
    assert _tree(world.project) == converged


def test_a_refused_update_restores_the_earlier_file(lifecycle_world) -> None:
    """A converged install, then a refresh that cannot learn the new commit: v1 bytes stay."""
    world = lifecycle_world
    advance = _remote(world)
    _project(world, "./pkgs/good", DEP)
    seeded = driver.run(world, "install --target copilot")
    assert seeded.returncode == 0, _out(seeded)
    assert "v1" in (world.project / DEPLOYED).read_text(encoding="ascii")
    advance()
    before = _tree(world.project)
    _fail_commit_resolution(world)

    result = driver.run(world, "install --update --target copilot")

    _assert_refused_unchanged(world, result, before)
    assert "v1" in (world.project / DEPLOYED).read_text(encoding="ascii")


def _hooked(command: str) -> dict:
    return {
        "hooks": {
            # Match-all, so Copilot (which takes no matcher) deploys it (#6061).
            "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": command}]}]
        }
    }


def _lock_hashes(world) -> dict[str, str]:
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    hashes: dict[str, str] = {}
    for row in lock.get("dependencies") or []:
        hashes.update(row.get("deployed_file_hashes") or {})
    return hashes


def test_an_update_with_a_kept_edited_hook_records_only_what_it_wrote(lifecycle_world) -> None:
    """R115: an update blocked by an edited hook file keeps that file and its lock entry.

    The one exception to "a failed install changes nothing" (ax-a48e377dc0
    shape): exit non-zero, one line names the kept file, its lock entry keeps
    APM's previous hash, every other written file's entry matches its new
    bytes, and apm.yml is unchanged.
    """
    from apm_cli.utils.content_hash import compute_file_hash
    from tests.utils.local_package import LocalPackageFactory

    world = lifecycle_world
    factory = LocalPackageFactory(world.root / "kept-src")
    package = factory.create("keptpkg", targets=("copilot",))
    hook = factory.add_hook(package, "gate", _hooked("echo kept-v1"))
    rule = factory.add_instruction(package, "kept", "---\napplyTo: '**'\n---\nkept-v1\n")
    manifest = {"name": "kept-consumer", "version": "1.0.0"}
    manifest["dependencies"] = {"apm": [str(package.root)]}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    seeded = driver.run(world, "install --target copilot")
    assert seeded.returncode == 0, _out(seeded)

    kept = ".github/hooks/keptpkg-gate.json"
    deployed = world.project / kept
    assert deployed.is_file(), sorted(_tree(world.project))
    document = json.loads(deployed.read_text(encoding="utf-8"))
    document["hooks"]["preToolUse"][0]["timeout"] = 30
    deployed.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    edited, previous = deployed.read_bytes(), _lock_hashes(world)
    manifest_bytes = (world.project / "apm.yml").read_bytes()
    hook.write_text(json.dumps(_hooked("echo kept-v2"), indent=2) + "\n", encoding="utf-8")
    rule.write_text("---\napplyTo: '**'\n---\nkept-v2\n", encoding="utf-8")

    result = driver.run(world, "install --target copilot")

    out = _out(result)
    assert result.returncode == 1, out  # I8
    assert len([line for line in out.splitlines() if kept in line]) == 1, out
    assert deployed.read_bytes() == edited
    hashes = _lock_hashes(world)
    assert hashes[kept] == previous[kept], "the kept file's lock entry changed"
    others = {path: digest for path, digest in hashes.items() if path != kept}
    assert others, hashes
    for path, digest in others.items():
        assert digest == compute_file_hash(world.project / path), path
    assert "kept-v2" in (world.project / ".github/instructions/kept.instructions.md").read_text(
        encoding="utf-8"
    )
    assert (world.project / "apm.yml").read_bytes() == manifest_bytes


def test_a_refused_add_restores_a_linked_manifest_through_its_link(lifecycle_world) -> None:
    """#5579 + R105 (as amended): the rollback restores apm.yml THROUGH the user's link.

    The link stays a link, its target holds the bytes it had before the run, and no
    regular file replaces it.
    """
    import os

    world = lifecycle_world
    _remote(world)
    _project(world, "./pkgs/good")
    manifest = world.project / "apm.yml"
    real = world.root / "dotfiles" / "apm.yml"
    real.parent.mkdir(parents=True)
    real.write_bytes(manifest.read_bytes())
    manifest.unlink()
    manifest.symlink_to(real)
    pointer, before = os.readlink(manifest), real.read_bytes()
    _fail_commit_resolution(world)

    result = driver.run(world, f"install {DEP} --target copilot")

    assert result.returncode == 1, _out(result)
    assert manifest.is_symlink() and os.readlink(manifest) == pointer, _out(result)
    assert real.read_bytes() == before, _out(result)
    assert not (world.project / DEPLOYED).exists()
