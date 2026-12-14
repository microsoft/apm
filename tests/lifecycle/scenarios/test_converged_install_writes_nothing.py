"""A converged install writes nothing, not even byte-identical bytes (#4790).

PROMISE: P-LAW-idempotency.byte_stable -- repeating a converged operation leaves
durable bytes unchanged; P-INV-I2 -- idempotence (source: CHANGELOG 0.38.0
"Fixed": a converged ``apm install`` no longer rewrites identical
``apm_modules/*/.apm-pin`` cache markers, so a no-op install writes nothing).

Every digest-based no-write oracle is blind to a rewrite of identical bytes, so
this cell compares identity stamps (inode, mtime_ns, ctime_ns; ``snapshot.capture_stamps``)
of the cache markers, the lock and every deployed file across a repeated install;
tests/quality/test_oracle_compile_record.py holds the stamp oracle's own controls.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.lifecycle.snapshot import capture_stamps, touched
from tests.lifecycle.world import World

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-idempotency.byte_stable", "P-INV-I2"),
]

_PINS = ("apm_modules/**/.apm-pin",)
_DURABLE = ("apm.lock.yaml", ".github/**/*", ".agents/**/*", ".claude/**/*", "AGENTS.md")


def _ok(world: World, *argv: str) -> str:
    result = driver.run(world, argv)
    assert result.returncode == 0, f"{argv}: {result.stdout}{result.stderr}"
    return result.stdout + result.stderr


@pytest.mark.parametrize("scope", ["cache-markers", "lock-and-deployed"])
def test_a_converged_install_touches_no_file(lifecycle_world: World, scope: str) -> None:
    world = lifecycle_world
    _ok(world, "install", world.packages["p-skill:git"].spec)
    _ok(world, "install")
    patterns = _PINS if scope == "cache-markers" else _DURABLE
    before = capture_stamps(world.project, patterns)
    assert before, f"precondition: nothing matched {patterns}"

    result = driver.run(world, ("install",))

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    rewritten = touched(before, capture_stamps(world.project, patterns))
    assert not rewritten, "a converged install wrote:\n" + "\n".join(rewritten) + f"\n{output}"


def _tree(root: Path) -> dict[str, bytes | None]:
    """Every entry under *root*: file bytes, or None for a directory."""
    return {
        path.relative_to(root).as_posix(): None if path.is_dir() else path.read_bytes()
        for path in sorted(root.rglob("*"))
    }


def test_a_converged_install_through_the_console_script_creates_nothing(
    lifecycle_world: World,
) -> None:
    """#6366: the verified-state record (entrypoint.py) names MCP config paths
    without creating them, so a repeat install adds no empty ``.vscode/``."""
    world = lifecycle_world
    # A CA directory turns the record off (verdict_record._NO_HIT_ENV); this cell needs it on.
    world.env.pop("SSL_CERT_DIR", None)
    console_script = driver.driver_command("binary")
    assert not (world.project / ".vscode").exists(), "precondition: no VS Code project"

    def install(*argv: str) -> None:
        result = driver.run(world, ("install", *argv), entry_point=console_script)
        assert result.returncode == 0, f"{argv}: {result.stdout}{result.stderr}"

    install(world.packages["p-skill:git"].spec)
    before = _tree(world.project)

    install()  # a verified no-op: it writes the record

    assert list((world.apm_home / "verdicts").glob("*.json")), "precondition: no record written"
    assert not (world.project / ".vscode").exists(), "a converged install created .vscode/"
    assert _tree(world.project) == before
