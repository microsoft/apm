"""A repository and its own subfolder package agree on their content hash (#7330).

A remote package that declares ``- path: ./plugins/sub`` gets that subfolder
package materialized inside its own directory, and the subfolder's pin marker
(``plugins/sub/.apm-pin``) is written there after the repository's hash was
recorded. Install, ``audit --ci`` and every later install must still agree on
the repository's hash, at project and user scope, while a ``.apm-pin`` file
the package itself ships elsewhere stays hashed.
"""

from __future__ import annotations

import contextlib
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
    _hook,
    _new_scenario,
    _result_evidence,
    _Scenario,
    _skill,
)
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.local_github_https_fixture import local_github_https_fixture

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


def _publish(
    scenario: _Scenario,
    *,
    nested: bool,
    shipped_pin: bool = False,
    hook: bool = False,
    cased: bool = False,
    deep: bool = False,
) -> str:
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
    if hook:
        _write(source / ".apm/hooks/pretool.json", json.dumps(_hook("echo nested-catalog")))
    if deep:  # plugins/sub is an APM package holding its own plugins/sub/deep
        dump_yaml(
            {"name": "sub", "version": "1.0.0", "dependencies": {"apm": [{"path": "./deep"}]}},
            source / "plugins/sub/apm.yml",
        )
        deep_plugin = {"name": "deep", "version": "1.0.0", "description": "Deeper plugin"}
        _write(source / "plugins/sub/deep/.claude-plugin/plugin.json", json.dumps(deep_plugin))
        _write(source / "plugins/sub/deep/skills/deep-skill/SKILL.md", _skill("deep-skill"))
    if cased:
        _write(source / "Plugins/sub/notes.md", "The repository's own, beside plugins/sub.\n")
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


def _named_keys(result: CommandResult) -> set[str]:
    return set(re.findall(rf"{_MISMATCH} for (\S+):", result.stdout + result.stderr))


# What main (13d9b108) does with a changed byte in a package with no nested rows,
# recorded by running the "flat" case below against main's src: audit --ci warns and
# verifies the locked source (rc 0); install and install --frozen heal (rc 0).
_MAIN_CHANGED_BYTE = {"audit": 0, "frozen": 0, "install": 0}


@pytest.mark.parametrize("layout", ["flat", "nested"])
def test_a_changed_byte_is_named_and_healed_as_main_treats_a_package_without_nested_rows(
    tmp_path: Path, apm_binary_path: Path, layout: str
) -> None:
    """The outer hash leaves plugins/sub/ out; the nested row's own hash still covers it,
    and a 1.0.1 lock treats that change exactly as main treats a flat package's (#7349)."""
    nested = layout == "nested"
    scenario, root, cwd = _world(tmp_path, apm_binary_path, user=False, nested=nested)
    first = _install(scenario, cwd, user=False, label="install")
    assert first.returncode == 0, _result_evidence(first)
    installed = _state(scenario, root)
    package = root / "apm_modules" / _OWNER / _NAME
    if nested:
        skill, key = package / "plugins/sub/skills/sub-skill/SKILL.md", f"{_KEY}/plugins/sub"
    else:
        skill, key = package / ".apm/skills/root-skill/SKILL.md", _KEY
    original = skill.read_bytes()

    skill.write_bytes(original + b"tampered\n")
    audited, _payload = _audit(scenario, root, label="audit-tampered")
    # audit --ci names the cached copy, then verifies the locked source itself.
    assert _named_keys(audited) == {key}, _result_evidence(audited)
    outcome = {"audit": audited.returncode}

    for label, run in (
        ("frozen", lambda: _frozen(scenario, cwd, label="frozen-tampered")),
        ("install", lambda: _install(scenario, cwd, user=False, label="install-tampered")),
    ):
        skill.write_bytes(original + b"tampered\n")
        healed = run()
        outcome[label] = healed.returncode
        assert _named_keys(healed) == {key}, (label, _result_evidence(healed))
        assert skill.read_bytes() == original, label
        _assert_unchanged(installed, _state(scenario, root))
    assert outcome == _MAIN_CHANGED_BYTE, outcome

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
    assert _named_keys(audited) == {_KEY}, _result_evidence(audited)

    healed = _install(scenario, cwd, user=False, label="install-tampered")
    # The nested copy is replaced with its outer package, silently: no mismatch of its own.
    assert healed.returncode == 0 and _named_keys(healed) == {_KEY}, _result_evidence(healed)
    assert shipped.read_bytes() == _SHIPPED_PIN
    _assert_unchanged(installed, _state(scenario, root))

    shipped.write_bytes(b'{"note": "changed after install"}\n')
    frozen = _frozen(scenario, cwd, label="frozen-tampered")
    assert _named_keys(frozen) == {_KEY}, _result_evidence(frozen)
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
# The whole remediation, from the copy step to the lockfile step: one owner string.
_REMEDY_TEXT = re.compile(r"If the package copies changed, remove .+? committed lockfile\.")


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
    skill = package / "plugins/sub/skills/sub-skill/SKILL.md"
    original = skill.read_bytes()
    skill.write_bytes(original + b"tampered\n")
    changed = _state(scenario, root)

    refused = {}
    if vintage == "1.0.0":
        # I3: audit --ci and install --frozen refuse too, naming the mismatch, with the
        # same remediation install prints; a refusal changes nothing (I7).
        refused["audit"] = _apm(scenario, root, "audit", "--ci", label="audit-changed-copy")
        refused["frozen"] = _frozen(scenario, cwd, label="frozen-changed-copy")
        _assert_unchanged(changed, _state(scenario, root))
    result = _install(scenario, cwd, user=False, label="install-changed-copy")
    # A current lock heals the copy; a 1.0.0 lock refuses and prints the recovery.
    assert (result.returncode == 1) == (vintage == "1.0.0"), _result_evidence(result)
    if result.returncode != 0:
        refused["install"] = result
        _assert_unchanged(changed, _state(scenario, root))
        remedies = {}
        for label, run in refused.items():
            printed = run.stdout + run.stderr
            assert run.returncode == 1 and _KEY in _named_keys(run), (label, printed)
            assert "apm cache clean" not in printed, (label, printed)
            remedies[label] = _REMEDY_TEXT.findall(" ".join(printed.split()))
            assert len(set(remedies[label])) == 1, (label, printed)
        assert len({text for found in remedies.values() for text in found}) == 1, remedies
        # The remedy --frozen printed, run verbatim.
        printed = refused["frozen"].stdout + refused["frozen"].stderr
        found = _REMEDY.search(" ".join(printed.split()))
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
    for label in ("frozen-rerun", "rerun"):
        if label == "rerun":
            rerun = _install(scenario, cwd, user=False, label=label)
        else:
            rerun = _frozen(scenario, cwd, label=label)
        assert rerun.returncode == 0 and _MISMATCH not in rerun.stdout + rerun.stderr, label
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


def test_approve_pins_an_unchanged_package_whose_lock_predates_the_fix(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """apm approve verifies installed bytes as install does: a 1.0.0 lock still matches
    an unchanged copy, and a changed byte is still refused (#7349)."""
    scenario, root, cwd = _world(tmp_path, apm_binary_path, user=False, nested=True, hook=True)
    first = _install(scenario, cwd, user=False, label="install")
    assert first.returncode == 0, _result_evidence(first)
    package = root / "apm_modules" / _OWNER / _NAME
    lock_path = root / "apm.lock.yaml"
    current = load_yaml(lock_path)["dependencies"][0]["content_hash"]
    old = compute_package_hash(package, exclude={"plugins/sub/.apm-pin"})
    lock_path.write_text(lock_path.read_text().replace(current, old), encoding="utf-8")
    skill = package / "plugins/sub/skills/sub-skill/SKILL.md"
    original = skill.read_bytes()
    refused_text = "installed files differ from apm.lock.yaml; not approved"

    # Negative control: the old lock covers plugins/sub/, so a changed byte there refuses.
    skill.write_bytes(original + b"tampered\n")
    before = _state(scenario, root)
    refused = _apm(scenario, root, "approve", _KEY, label="approve-changed")
    assert refused_text in refused.stdout + refused.stderr, _result_evidence(refused)
    _assert_unchanged(before, _state(scenario, root))

    skill.write_bytes(original)
    approved = _apm(scenario, root, "approve", _KEY, label="approve")
    assert approved.returncode == 0, _result_evidence(approved)
    assert refused_text not in approved.stdout + approved.stderr, approved.stdout
    pending = _apm(scenario, root, "approve", "--pending", label="pending")
    assert pending.returncode == 0, _result_evidence(pending)
    assert _KEY not in pending.stdout, pending.stdout
    for text in (refused.stdout, approved.stdout, pending.stdout):
        assert text.isascii()


def _case_sensitive(folder: Path) -> bool:
    probe = _write(folder / "case-probe", "x")
    try:
        return not (folder / "CASE-PROBE").exists()
    finally:
        probe.unlink()


def test_a_folder_differing_only_in_case_stays_on_the_outer_hash(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Plugins/sub/ beside the nested plugins/sub: each is covered by exactly one hash."""
    if not _case_sensitive(tmp_path):
        pytest.skip("needs a case-sensitive filesystem (Linux CI; macOS case-sensitive APFS)")
    scenario, root, cwd = _world(tmp_path, apm_binary_path, user=False, nested=True, cased=True)
    first = _install(scenario, cwd, user=False, label="install")
    assert first.returncode == 0, _result_evidence(first)
    package = root / "apm_modules" / _OWNER / _NAME
    upstream = scenario.isolated.package_root / _NAME
    (row, *_) = load_yaml(root / "apm.lock.yaml")["dependencies"]
    assert row["content_hash"] == compute_package_hash(upstream, exclude={"plugins/sub/"})
    installed = _state(scenario, root)
    child = f"{_KEY}/plugins/sub"

    for changed, key in (
        (package / "Plugins/sub/notes.md", _KEY),
        (package / "plugins/sub/skills/sub-skill/SKILL.md", child),
    ):
        original = changed.read_bytes()
        changed.write_bytes(original + b"changed after install\n")
        audited, _payload = _audit(scenario, root, label=f"audit-{key}")
        assert _named_keys(audited) == {key}, _result_evidence(audited)
        healed = _frozen(scenario, cwd, label=f"frozen-{key}")
        assert healed.returncode == 0 and _named_keys(healed) == {key}, _result_evidence(healed)
        assert changed.read_bytes() == original
        _assert_unchanged(installed, _state(scenario, root))


def test_a_three_level_lock_written_before_the_fix_still_verifies(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A 1.0.0 lock left out the marker of every nested row, at any depth: an unchanged
    three-level install verifies under --frozen, audit --ci and apm approve (T4)."""
    scenario, root, cwd = _world(
        tmp_path, apm_binary_path, user=False, nested=True, hook=True, deep=True
    )
    first = _install(scenario, cwd, user=False, label="install")
    assert first.returncode == 0, _result_evidence(first)
    lock_path = root / "apm.lock.yaml"
    rows = {row.get("virtual_path"): row for row in load_yaml(lock_path)["dependencies"]}
    assert set(rows) == {None, "plugins/sub", "plugins/sub/deep"}, rows
    package = root / "apm_modules" / _OWNER / _NAME
    assert (package / "plugins/sub/deep/.apm-pin").is_file()
    markers = {"plugins/sub/.apm-pin", "plugins/sub/deep/.apm-pin"}
    old_outer = compute_package_hash(package, exclude=markers)
    old_sub = compute_package_hash(package / "plugins/sub", exclude={"deep/.apm-pin"})
    text = lock_path.read_text(encoding="utf-8")
    text = text.replace(rows[None]["content_hash"], old_outer)
    text = text.replace(rows["plugins/sub"]["content_hash"], old_sub)
    lock_path.write_text(text, encoding="utf-8")
    legacy_lock = lock_path.read_bytes()
    # The project's files; ~/.apm receipt bookkeeping is not this rule's subject.
    before = {k: v for k, v in _state(scenario, root).items() if k.startswith(str(root))}

    frozen = _frozen(scenario, cwd, label="frozen-legacy")
    assert frozen.returncode == 0, _result_evidence(frozen)
    assert _named_keys(frozen) == set(), _result_evidence(frozen)
    assert lock_path.read_bytes() == legacy_lock, "--frozen wrote the lockfile"
    after = {k: v for k, v in _state(scenario, root).items() if k.startswith(str(root))}
    _assert_unchanged(before, after)
    audited, payload = _audit(scenario, root, label="audit-legacy")
    assert audited.returncode == 0 and payload["passed"] is True, _result_evidence(audited)
    approved = _apm(scenario, root, "approve", _KEY, label="approve-legacy")
    assert approved.returncode == 0, _result_evidence(approved)
    out = approved.stdout + approved.stderr
    assert "installed files differ from apm.lock.yaml" not in out, out


def _serve_github(request: pytest.FixtureRequest, scenario: _Scenario, served: dict) -> None:
    """Answer api.github.com for *served* from the local repositories, as github.com
    answers a real user, and refuse every other host (the named-spec pre-flight)."""
    stack = contextlib.ExitStack()
    request.addfinalizer(stack.close)
    root = scenario.isolated.work_root.parent / "github-certs"
    fixture = stack.enter_context(local_github_https_fixture(root, served))
    routed = fixture.child_environment(scenario.environment)
    scenario.environment.clear()
    scenario.environment.update(routed)


def test_a_named_install_records_the_outer_hash_against_the_final_lock(
    tmp_path: Path, apm_binary_path: Path, request: pytest.FixtureRequest
) -> None:
    """``apm install <outer>`` keeps a nested row another package brings: the outer hash it
    records leaves that row's folder out, as the lock it writes does (I1, I3)."""
    scenario = _new_scenario(tmp_path / "nested", apm_binary_path)
    source = scenario.isolated.package_root / _NAME
    _write(source / ".apm/skills/root-skill/SKILL.md", _skill("root-skill"))
    plugin = {"name": "sub", "version": "1.0.0", "description": "Nested plugin"}
    _write(source / "plugins/sub/.claude-plugin/plugin.json", json.dumps(plugin))
    _write(source / "plugins/sub/skills/sub-skill/SKILL.md", _skill("sub-skill"))
    dump_yaml({"name": _NAME, "version": "1.0.0"}, source / "apm.yml")
    catalog = scenario.repositories.create(_NAME, source_tree=source)
    sha = scenario.repositories.commit(catalog, message="seed").sha
    other_source = scenario.isolated.package_root / "other-kit"
    _write(other_source / ".apm/skills/other-skill/SKILL.md", _skill("other-skill"))
    dump_yaml(
        {
            "name": "other-kit",
            "version": "1.0.0",
            "dependencies": {"apm": [f"{_KEY}/plugins/sub#{sha}"]},
        },
        other_source / "apm.yml",
    )
    other = scenario.repositories.create("other-kit", source_tree=other_source)
    other_sha = scenario.repositories.commit(other, message="seed").sha
    scenario.environment.update(
        scenario.repositories.url_rewrite_subprocess_env_many(
            [
                (catalog, f"https://github.com/{_OWNER}/{_NAME}"),
                (other, f"https://github.com/{_OWNER}/other-kit"),
            ]
        )
    )
    _serve_github(request, scenario, {_KEY: catalog, f"{_OWNER}/other-kit": other})
    scenario.environment["CLAUDE_CONFIG_DIR"] = str(scenario.isolated.home / ".claude")
    scenario.environment["APM_POLICY_SOURCE"] = str(_write(tmp_path / "policy.yml", _POLICY))
    root = scenario.isolated.work_root / "consumer"
    root.mkdir(parents=True)
    deps = [f"{_KEY}#{sha}", f"{_OWNER}/other-kit#{other_sha}"]
    manifest = {"name": "consumer", "version": "1.0.0", "targets": ["claude"]}
    dump_yaml({**manifest, "dependencies": {"apm": deps}}, root / "apm.yml")
    first = _install(scenario, root, user=False, label="install")
    assert first.returncode == 0, _result_evidence(first)
    rows = {
        (r["repo_url"], r.get("virtual_path"))
        for r in load_yaml(root / "apm.lock.yaml")["dependencies"]
    }
    assert (_KEY, "plugins/sub") in rows, rows

    named = _apm(scenario, root, "install", _KEY, "--parallel-downloads", "0", label="named")
    assert named.returncode == 0, _result_evidence(named)
    after_named = _state(scenario, root)
    audited, payload = _audit(scenario, root, label="audit")
    assert audited.returncode == 0 and payload["passed"] is True, _result_evidence(audited)
    frozen = _frozen(scenario, root, label="frozen")
    assert frozen.returncode == 0 and _MISMATCH not in frozen.stdout + frozen.stderr, (
        _result_evidence(frozen)
    )
    _assert_unchanged(after_named, _state(scenario, root))


def _nested_hash(root: Path) -> str | None:
    rows = load_yaml(root / "apm.lock.yaml")["dependencies"]
    return next((r.get("content_hash") for r in rows if r.get("virtual_path") == "plugins/y"), None)


def _plugin_catalog_world(tmp_path: Path, apm_binary_path: Path, request: pytest.FixtureRequest):
    """``demo-catalog`` declaring its plugin.json-only ``plugins/y`` folder, plus a flat
    ``flat-kit``; policy ON (an enforcing org policy)."""
    scenario = _new_scenario(tmp_path / "nested", apm_binary_path)
    source = scenario.isolated.package_root / _NAME
    _write(source / ".apm/skills/root-skill/SKILL.md", _skill("root-skill"))
    plugin = {"name": "y", "version": "1.0.0", "description": "Nested plugin"}
    _write(source / "plugins/y/.claude-plugin/plugin.json", json.dumps(plugin))
    dump_yaml(
        {"name": _NAME, "version": "1.0.0", "dependencies": {"apm": [{"path": "./plugins/y"}]}},
        source / "apm.yml",
    )
    catalog = scenario.repositories.create(_NAME, source_tree=source)
    sha = scenario.repositories.commit(catalog, message="seed").sha
    flat_source = scenario.isolated.package_root / "flat-kit"
    _write(flat_source / ".apm/skills/flat-skill/SKILL.md", _skill("flat-skill"))
    dump_yaml({"name": "flat-kit", "version": "1.0.0"}, flat_source / "apm.yml")
    flat = scenario.repositories.create("flat-kit", source_tree=flat_source)
    flat_sha = scenario.repositories.commit(flat, message="seed").sha
    scenario.environment.update(
        scenario.repositories.url_rewrite_subprocess_env_many(
            [
                (catalog, f"https://github.com/{_OWNER}/{_NAME}"),
                (flat, f"https://github.com/{_OWNER}/flat-kit"),
            ]
        )
    )
    _serve_github(request, scenario, {_KEY: catalog, f"{_OWNER}/flat-kit": flat})
    scenario.environment["CLAUDE_CONFIG_DIR"] = str(scenario.isolated.home / ".claude")
    scenario.environment["APM_POLICY_SOURCE"] = str(_write(tmp_path / "policy.yml", _POLICY))
    return scenario, catalog, sha, flat_sha


@pytest.mark.parametrize(
    ("existing", "pinned"),
    [(True, True), (True, False), (False, True)],
    ids=["beside-a-dependency", "beside-a-dependency-unpinned", "empty-project"],
)
def test_a_named_add_records_a_new_nested_package_as_a_fresh_install_does(
    tmp_path: Path,
    apm_binary_path: Path,
    request: pytest.FixtureRequest,
    existing: bool,
    pinned: bool,
) -> None:
    """``apm install <outer>`` adding a package that declares its own plugin.json-only
    subfolder records that nested row's hash as a fresh install of the same apm.yml
    does, beside an existing dependency or in an empty project (I1, I2, I3)."""
    scenario, _catalog, sha, flat_sha = _plugin_catalog_world(tmp_path, apm_binary_path, request)
    manifest = {"name": "consumer", "version": "1.0.0", "targets": ["claude"]}
    deps = [f"{_OWNER}/flat-kit#{flat_sha}"] if existing else []
    root = scenario.isolated.work_root / "consumer"
    root.mkdir(parents=True)
    dump_yaml({**manifest, "dependencies": {"apm": deps}}, root / "apm.yml")
    status = _apm(scenario, root, "policy", "status", "--json", label="policy")
    assert json.loads(status.stdout[status.stdout.find("{") :])["enforcement"] == "block", (
        _result_evidence(status)
    )
    if existing:
        first = _install(scenario, root, user=False, label="install")
        assert first.returncode == 0, _result_evidence(first)

    named = _apm(
        scenario,
        root,
        "install",
        _KEY + (f"#{sha}" if pinned else ""),
        "--parallel-downloads",
        "0",
        label="add",
    )
    assert named.returncode == 0, _result_evidence(named)
    fresh = scenario.isolated.work_root / "fresh"
    fresh.mkdir()
    (fresh / "apm.yml").write_bytes((root / "apm.yml").read_bytes())
    installed = _install(scenario, fresh, user=False, label="fresh")
    assert installed.returncode == 0, _result_evidence(installed)
    assert _nested_hash(fresh) is not None
    assert _nested_hash(root) == _nested_hash(fresh), (_nested_hash(root), _nested_hash(fresh))

    after_add = _state(scenario, root)
    audited, payload = _audit(scenario, root, label="audit")
    assert audited.returncode == 0 and payload["passed"] is True, _result_evidence(audited)
    frozen = _frozen(scenario, root, label="frozen")
    assert frozen.returncode == 0, _result_evidence(frozen)
    again = _install(scenario, root, user=False, label="again")
    out = again.stdout + again.stderr
    assert again.returncode == 0 and _MISMATCH not in out, _result_evidence(again)
    _assert_unchanged(after_add, _state(scenario, root))


def test_a_locked_nested_row_refetches_when_its_outer_commit_moves(
    tmp_path: Path, apm_binary_path: Path, request: pytest.FixtureRequest
) -> None:
    """Control for the moved-commit rule (#5525): a nested row the lock records at one
    commit is fetched again when apm.yml moves its package to another commit, and
    records what a fresh install of that apm.yml records (I1, I2, I3)."""
    scenario, catalog, sha, _ = _plugin_catalog_world(tmp_path, apm_binary_path, request)
    root = scenario.isolated.work_root / "consumer"
    root.mkdir(parents=True)
    manifest = {"name": "consumer", "version": "1.0.0", "targets": ["claude"]}
    dump_yaml({**manifest, "dependencies": {"apm": [f"{_KEY}#{sha}"]}}, root / "apm.yml")
    first = _install(scenario, root, user=False, label="install")
    assert first.returncode == 0, _result_evidence(first)
    plugin_json = catalog.worktree / "plugins/y/.claude-plugin/plugin.json"
    plugin = {"name": "y", "version": "1.0.1", "description": "Nested plugin, moved"}
    plugin_json.write_text(json.dumps(plugin), encoding="utf-8")
    moved = scenario.repositories.commit(catalog, message="move").sha

    dump_yaml({**manifest, "dependencies": {"apm": [f"{_KEY}#{moved}"]}}, root / "apm.yml")
    again = _install(scenario, root, user=False, label="moved")
    assert again.returncode == 0, _result_evidence(again)
    installed = root / "apm_modules" / _KEY / "plugins/y/.claude-plugin/plugin.json"
    assert "moved" in installed.read_text(encoding="utf-8"), _result_evidence(again)
    rows = load_yaml(root / "apm.lock.yaml")["dependencies"]
    nested = next(r for r in rows if r.get("virtual_path") == "plugins/y")
    assert nested["resolved_commit"] == moved, nested
    fresh = scenario.isolated.work_root / "fresh"
    fresh.mkdir()
    (fresh / "apm.yml").write_bytes((root / "apm.yml").read_bytes())
    clean = _install(scenario, fresh, user=False, label="fresh")
    assert clean.returncode == 0, _result_evidence(clean)
    assert _nested_hash(root) == _nested_hash(fresh), (_nested_hash(root), _nested_hash(fresh))
    after = _state(scenario, root)
    audited, payload = _audit(scenario, root, label="audit")
    assert audited.returncode == 0 and payload["passed"] is True, _result_evidence(audited)
    rerun = _install(scenario, root, user=False, label="rerun")
    assert rerun.returncode == 0, _result_evidence(rerun)
    _assert_unchanged(after, _state(scenario, root))
