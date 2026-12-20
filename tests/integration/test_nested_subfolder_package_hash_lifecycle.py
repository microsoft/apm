"""A repository and its own subfolder package agree on their content hash (#7330).

A remote package that declares ``- path: ./plugins/sub`` gets that subfolder
package materialized inside its own directory, and the subfolder's pin marker
(``plugins/sub/.apm-pin``) is written there after the repository's hash was
recorded. Install, ``audit --ci`` and every later install must still agree on
the repository's hash, at project and user scope, while a ``.apm-pin`` file
the package itself ships elsewhere stays hashed.
"""

from __future__ import annotations

import difflib
import json
import re
import shlex
import shutil
from pathlib import Path

import pytest

from apm_cli.utils.content_hash import compute_package_digests, compute_package_hash
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration.test_required_lifecycle_state_machine import (
    _OWNER,
    _new_scenario,
    _result_evidence,
    _Scenario,
    _skill,
)
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I1", "P-INV-I2", "P-INV-I3", "P-INV-I8"),
]

_NAME = "demo-catalog"
_KEY = f"{_OWNER}/{_NAME}"
_MISMATCH = "Content hash mismatch"
# An enforcing org policy with a real rule (an empty one enforces nothing).
_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny: ['acme/never-installed']\n"
)
_SHIPPED_PIN = b'{"note": "a file the package ships"}\n'


def _write(path: Path, data: str | bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data, encoding="utf-8")
    return path


def _publish(scenario: _Scenario, *, nested: bool, shipped_pin: bool = False) -> str:
    """Publish ``demo-catalog``; with *nested*, it declares its ``plugins/sub`` folder."""
    source = scenario.isolated.package_root / _NAME
    manifest: dict[str, object] = {"name": _NAME, "version": "1.0.0"}
    if nested:
        manifest["dependencies"] = {"apm": [{"path": "./plugins/sub"}]}
        plugin = {"name": "sub", "version": "1.0.0", "description": "Nested plugin"}
        _write(source / "plugins/sub/.claude-plugin/plugin.json", json.dumps(plugin))
        _write(source / "plugins/sub/skills/sub-skill/SKILL.md", _skill("sub-skill"))
    else:
        _write(source / ".apm/skills/root-skill/SKILL.md", _skill("root-skill"))
    if shipped_pin:
        _write(source / "other/.apm-pin", _SHIPPED_PIN)
    dump_yaml(manifest, source / "apm.yml")
    repository = scenario.repositories.create(_NAME, source_tree=source)
    commit = scenario.repositories.commit(repository, message=f"seed {_NAME}")
    url = f"https://github.com/{_OWNER}/{_NAME}"
    scenario.environment.update(scenario.repositories.url_rewrite_subprocess_env(repository, url))
    return commit.sha


def _world(tmp_path: Path, apm_binary_path: Path, *, user: bool, **publish: bool):
    scenario = _new_scenario(tmp_path / "nested", apm_binary_path)
    sha = _publish(scenario, **publish)
    home = scenario.isolated.home
    scenario.environment["CLAUDE_CONFIG_DIR"] = str(home / ".claude")
    policy = str(_write(tmp_path / "policy.yml", _POLICY))
    manifest = {
        "name": "consumer",
        "version": "1.0.0",
        "targets": ["claude"],
        "dependencies": {"apm": [f"{_OWNER}/{_NAME}#{sha}"]},
    }
    if user:
        root = Path(scenario.environment.get("APM_HOME") or home / ".apm")
        root.mkdir(parents=True, exist_ok=True)
        cwd = scenario.isolated.work_root
        cwd.mkdir(parents=True, exist_ok=True)
    else:
        root = cwd = scenario.isolated.work_root / "consumer"
        root.mkdir(parents=True)
    dump_yaml(manifest, root / "apm.yml")
    # Policy ON: project commands read the variable, -g commands the policy-source key.
    if user:
        selected = _apm(scenario, cwd, "config", "set", "policy-source", policy, label="policy")
        assert selected.returncode == 0, _result_evidence(selected)
    else:
        scenario.environment["APM_POLICY_SOURCE"] = policy
    return scenario, root, cwd


def _apm(scenario: _Scenario, cwd: Path, *args: str, label: str) -> CommandResult:
    return scenario.runner.run(args, cwd=cwd, env=scenario.environment, scenario_id=label)


def _install(scenario: _Scenario, cwd: Path, *, user: bool, label: str) -> CommandResult:
    scope = ("-g",) if user else ()
    return _apm(scenario, cwd, "install", *scope, "--parallel-downloads", "0", label=label)


def _audit(scenario: _Scenario, root: Path, *, label: str) -> tuple[CommandResult, dict]:
    result = _apm(scenario, root, "audit", "--ci", "--format", "json", label=label)
    return result, json.loads(result.stdout)


def _state(scenario: _Scenario, root: Path) -> dict[str, bytes]:
    """Every file APM owns in the world: manifest, lockfile, modules and deployed files."""
    roots = (root, scenario.isolated.home / ".claude", scenario.isolated.home / ".apm")
    files: dict[str, bytes] = {}
    for base in dict.fromkeys(roots):
        if base.is_dir():
            for path in sorted(base.rglob("*")):
                if path.is_file() and not path.is_symlink():
                    files[str(path)] = path.read_bytes()
    return files


def _assert_unchanged(before: dict[str, bytes], after: dict[str, bytes]) -> None:
    """I2: a converged command changes no bytes; name each file that moved."""
    changed = sorted(
        path for path in before.keys() | after.keys() if before.get(path) != after.get(path)
    )
    diffs = [
        "\n".join(
            difflib.unified_diff(
                (before.get(path) or b"").decode("utf-8", "replace").splitlines(),
                (after.get(path) or b"").decode("utf-8", "replace").splitlines(),
                path,
                path,
                lineterm="",
            )
        )
        for path in changed
    ]
    assert not changed, "\n".join(diffs)


def _check(payload: dict, name: str) -> dict:
    return next(check for check in payload["checks"] if check["name"] == name)


@pytest.mark.parametrize("user", [False, True], ids=["project", "user"])
def test_a_repository_and_its_own_subfolder_package_install_audit_and_reinstall_agree(
    tmp_path: Path, apm_binary_path: Path, user: bool
) -> None:
    scenario, root, cwd = _world(tmp_path, apm_binary_path, user=user, nested=True)

    first = _install(scenario, cwd, user=user, label="install")
    assert first.returncode == 0, _result_evidence(first)
    rows = {
        row.get("virtual_path"): row for row in load_yaml(root / "apm.lock.yaml")["dependencies"]
    }
    assert set(rows) == {None, "plugins/sub"}, rows
    assert rows["plugins/sub"]["resolved_by"] == _KEY
    package = root / "apm_modules" / _OWNER / _NAME
    # The case under test: the subfolder's marker lives inside the repository's directory.
    assert (package / "plugins/sub/.apm-pin").is_file()
    installed = _state(scenario, root)

    audited, payload = _audit(scenario, root, label="audit")
    assert audited.returncode == 0, _result_evidence(audited)
    assert payload["passed"] is True, payload
    assert _check(payload, "drift")["passed"] is True, payload
    # The skill-subset drift in the report was this replay failure, not a second cause.
    assert _check(payload, "skill-subset-consistency")["passed"] is True, payload
    assert payload["policy"]["enforced"] is True, payload["policy"]
    assert _MISMATCH not in audited.stdout + audited.stderr

    again = _install(scenario, cwd, user=user, label="reinstall")
    assert again.returncode == 0, _result_evidence(again)
    assert _MISMATCH not in again.stdout + again.stderr
    assert "Re-downloading" not in again.stdout + again.stderr
    _assert_unchanged(installed, _state(scenario, root))
    for text in (first.stdout, first.stderr, again.stdout, again.stderr):
        assert text.isascii()

    final, payload = _audit(scenario, root, label="audit-again")
    assert final.returncode == 0, _result_evidence(final)
    assert payload["passed"] is True, payload


def _frozen(scenario: _Scenario, cwd: Path, *, label: str) -> CommandResult:
    return _apm(scenario, cwd, "install", "--frozen", "--parallel-downloads", "0", label=label)


def _named(result: CommandResult, key: str) -> bool:
    """The copy's mismatch is named for exactly this lock key."""
    return f"{_MISMATCH} for {key}:" in result.stdout + result.stderr


def test_a_tampered_byte_under_the_nested_folder_is_caught_by_its_own_row(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The outer hash leaves plugins/sub/ out; the nested row's own hash still covers it."""
    scenario, root, cwd = _world(tmp_path, apm_binary_path, user=False, nested=True)
    first = _install(scenario, cwd, user=False, label="install")
    assert first.returncode == 0, _result_evidence(first)
    installed = _state(scenario, root)
    skill = root / "apm_modules" / _OWNER / _NAME / "plugins/sub/skills/sub-skill/SKILL.md"
    original = skill.read_bytes()
    child = f"{_KEY}/plugins/sub"

    skill.write_bytes(original + b"tampered\n")
    audited, _payload = _audit(scenario, root, label="audit-tampered")
    # audit --ci names the cached copy, then verifies the locked source itself.
    assert _named(audited, child) and not _named(audited, _KEY), _result_evidence(audited)
    assert audited.returncode == 0, _result_evidence(audited)

    for label, run in (
        ("frozen", lambda: _frozen(scenario, cwd, label="frozen-tampered")),
        ("install", lambda: _install(scenario, cwd, user=False, label="install-tampered")),
    ):
        skill.write_bytes(original + b"tampered\n")
        healed = run()
        assert healed.returncode == 0, (label, _result_evidence(healed))
        assert _named(healed, child) and not _named(healed, _KEY), (label, healed.stdout)
        assert skill.read_bytes() == original, label
        _assert_unchanged(installed, _state(scenario, root))

    # No remedy is printed on this path: each command heals the copy from the lock.
    for text in (audited.stdout + audited.stderr, healed.stdout + healed.stderr):
        assert "apm cache clean" not in text


def test_a_folder_no_row_records_stays_on_the_outer_hash(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Only lockfile rows leave a folder out: other/ (holding a shipped .apm-pin) is hashed."""
    scenario, root, cwd = _world(
        tmp_path, apm_binary_path, user=False, nested=True, shipped_pin=True
    )
    first = _install(scenario, cwd, user=False, label="install")
    assert first.returncode == 0, _result_evidence(first)
    installed = _state(scenario, root)
    shipped = root / "apm_modules" / _OWNER / _NAME / "other/.apm-pin"
    assert shipped.read_bytes() == _SHIPPED_PIN

    shipped.write_bytes(b'{"note": "changed after install"}\n')
    audited, _payload = _audit(scenario, root, label="audit-tampered")
    assert _named(audited, _KEY), _result_evidence(audited)

    healed = _install(scenario, cwd, user=False, label="install-tampered")
    assert healed.returncode == 0 and _named(healed, _KEY), _result_evidence(healed)
    assert shipped.read_bytes() == _SHIPPED_PIN
    _assert_unchanged(installed, _state(scenario, root))

    shipped.write_bytes(b'{"note": "changed after install"}\n')
    frozen = _frozen(scenario, cwd, label="frozen-tampered")
    assert _named(frozen, _KEY), _result_evidence(frozen)
    if frozen.returncode != 0:
        # The tip a refused frozen install prints, run verbatim.
        assert "'apm install --no-frozen'" in frozen.stdout + frozen.stderr, frozen.stdout
        recorded = _apm(
            scenario, cwd, "install", "--no-frozen", "--parallel-downloads", "0", label="tip"
        )
        assert recorded.returncode == 0, _result_evidence(recorded)
    again = _frozen(scenario, cwd, label="frozen-again")
    assert again.returncode == 0, _result_evidence(again)
    assert shipped.read_bytes() == _SHIPPED_PIN
    _assert_unchanged(installed, _state(scenario, root))


def test_a_lock_written_before_the_fix_still_verifies_and_is_re_recorded(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A 1.0.0 lock hashed the outer package over plugins/sub/ minus its marker."""
    scenario, root, cwd = _world(tmp_path, apm_binary_path, user=False, nested=True)
    first = _install(scenario, cwd, user=False, label="install")
    assert first.returncode == 0, _result_evidence(first)
    package = root / "apm_modules" / _OWNER / _NAME
    lock_path = root / "apm.lock.yaml"
    current = load_yaml(lock_path)["dependencies"][0]["content_hash"]
    upstream = scenario.isolated.package_root / _NAME
    assert current == compute_package_hash(upstream, exclude={"plugins/sub/"})
    old = compute_package_hash(package, exclude={"plugins/sub/.apm-pin"})
    assert old != current
    lock_path.write_text(lock_path.read_text().replace(current, old), encoding="utf-8")
    legacy_lock = lock_path.read_bytes()

    frozen = _frozen(scenario, cwd, label="frozen-legacy")
    assert frozen.returncode == 0, _result_evidence(frozen)
    assert not _named(frozen, _KEY)
    assert lock_path.read_bytes() == legacy_lock, "--frozen wrote the lockfile"
    audited, payload = _audit(scenario, root, label="audit-legacy")
    assert audited.returncode == 0 and payload["passed"] is True, _result_evidence(audited)

    # A changed copy under that lock is still detected and nothing is written.
    skill = package / "plugins/sub/skills/sub-skill/SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"tampered\n")
    caught = _frozen(scenario, cwd, label="frozen-legacy-tampered")
    assert caught.returncode == 1 and _named(caught, _KEY), _result_evidence(caught)
    assert lock_path.read_bytes() == legacy_lock


_REMEDY = re.compile(r"If the package copies changed, remove (\S+), then run '([^']+)' to ")


@pytest.mark.parametrize("vintage", ["1.0.0", "current"])
def test_a_changed_copy_of_a_package_holding_a_nested_one_recovers_as_printed(
    tmp_path: Path, apm_binary_path: Path, vintage: str
) -> None:
    """#7349: whatever wrote the lock, the printed recovery converges when run verbatim."""
    scenario, root, cwd = _world(tmp_path, apm_binary_path, user=False, nested=True)
    first = _install(scenario, cwd, user=False, label="install")
    assert first.returncode == 0, _result_evidence(first)
    package = root / "apm_modules" / _OWNER / _NAME
    lock_path = root / "apm.lock.yaml"
    current = load_yaml(lock_path)["dependencies"][0]["content_hash"]
    if vintage == "1.0.0":
        old = compute_package_hash(package, exclude={"plugins/sub/.apm-pin"})
        lock_path.write_text(lock_path.read_text().replace(current, old), encoding="utf-8")
    written = lock_path.read_bytes()
    skill = package / "plugins/sub/skills/sub-skill/SKILL.md"
    original = skill.read_bytes()
    skill.write_bytes(original + b"tampered\n")

    result = _install(scenario, cwd, user=False, label="install-changed-copy")
    # A current lock heals the copy; a 1.0.0 lock refuses and prints the recovery.
    assert (result.returncode == 1) == (vintage == "1.0.0"), _result_evidence(result)
    if result.returncode != 0:
        assert lock_path.read_bytes() == written, "a refused install wrote the lockfile"
        printed = result.stdout + result.stderr
        assert "apm cache clean" not in printed, printed
        found = _REMEDY.search(printed)
        assert found, printed
        folder, command = Path(found.group(1)), found.group(2)
        assert folder == package
        shutil.rmtree(folder)
        argv = shlex.split(command)
        assert argv[0] == "apm"
        result = _apm(scenario, cwd, *argv[1:], label="printed-remedy")
    assert result.returncode == 0, _result_evidence(result)
    assert skill.read_bytes() == original
    assert load_yaml(lock_path)["dependencies"][0]["content_hash"] == current
    audited, payload = _audit(scenario, root, label="audit-recovered")
    assert audited.returncode == 0 and payload["passed"] is True, _result_evidence(audited)
    converged = _state(scenario, root)
    rerun = _install(scenario, cwd, user=False, label="rerun")
    assert rerun.returncode == 0 and _MISMATCH not in rerun.stdout + rerun.stderr
    _assert_unchanged(converged, _state(scenario, root))


# Recorded on main c398a101 for the same fixture bytes (legacy and framed streams).
_MAIN_HASHES = {
    False: (
        "sha256:415dfc4bc5d2cf5023a3641b17cbd92df3b90d33d7d80afa3767d9370c860e9e",
        "sha256:845da746db5eb67b99d309dec7c55d77103b2d0e96628ea884a1fc444d23a22f",
    ),
    True: (
        "sha256:c4781a72fe4b7a4f34f700ea817e596be924e23470be40f3558b552df6e1b4e6",
        "sha256:316267fcd50ecfcd5360b7e392c290f4a71db174180a87fde2664784293023f3",
    ),
}


@pytest.mark.parametrize("shipped_pin", [False, True], ids=["plain", "shipped-pin"])
def test_a_package_without_nested_rows_records_the_same_hash_as_before(
    tmp_path: Path, apm_binary_path: Path, shipped_pin: bool
) -> None:
    scenario, root, cwd = _world(
        tmp_path, apm_binary_path, user=False, nested=False, shipped_pin=shipped_pin
    )
    first = _install(scenario, cwd, user=False, label="install")
    assert first.returncode == 0, _result_evidence(first)
    (row,) = load_yaml(root / "apm.lock.yaml")["dependencies"]
    legacy, framed = _MAIN_HASHES[shipped_pin]
    assert row["content_hash"] == framed
    digests = compute_package_digests(root / "apm_modules" / _OWNER / _NAME)
    assert (digests.legacy, digests.framed) == (legacy, framed)
