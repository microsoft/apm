"""Two APM_HOMEs on one HOME reach one Codex folder (#7497).

PROMISE: P-INV-I3 / I5 / I7 -- an install under one ``APM_HOME`` never removes hook
state another ``APM_HOME`` owns: the step that disables the hooks of a harness that
is no longer a target acts only on hook files this home's receipts record and on
entries this home's lockfile records. Dropping a harness from a home's own targets
still disables that home's hooks, with the same message.
(source: #7497 record; docs/src/content/docs/reference/cli/install.md, --frozen)
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, tree_digest, write
from tests.lifecycle.snapshot import capture_stamps, touched

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-INV-I3", "P-INV-I5", "P-INV-I7", "P-LAW-outcome.status_matches_state"),
    pytest.mark.skipif(os.name == "nt", reason="one POSIX HOME holds both APM_HOMEs"),
]

_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny: ['acme/never-installed']\n"
)
_DISABLED = "Disabled APM's hooks in ~/.codex/hooks.json: its harness is no longer in targets"


def _hooked(tmp_path: Path, name: str, command: str) -> Path:
    """A local package with one PreToolUse hook every merged harness renders."""
    pkg = tmp_path / name
    write(pkg / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    hook = {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
    write(pkg / ".apm/hooks/guard.json", json.dumps({"hooks": {"PreToolUse": [hook]}}))
    return pkg


class _Homes:
    """Home A (the default ~/.apm, targets [codex]) and home B (~/.apm-b, [claude])."""

    def __init__(self, tmp_path: Path, apm_binary_path: Path, separate_b: bool = False):
        self.tmp_path = tmp_path
        self.world = ReplayWorld.create(tmp_path, apm_binary_path)
        self.home = Path(self.world.env["HOME"])
        self.env_a = {k: v for k, v in self.world.env.items() if k != "APM_HOME"}
        self.env_b = {**self.env_a, "APM_HOME": str(self.home / ".apm-b")}
        if separate_b:
            self.env_b["CODEX_HOME"] = str(self.home / ".codex-b")
            self.env_b["CLAUDE_CONFIG_DIR"] = str(self.home / ".claude-b")
        a_pkg = _hooked(tmp_path, "a-pkg", "echo a-guard")
        b_pkg = _hooked(tmp_path, "b-pkg", "echo b-guard")
        self.manifest_a("codex", a_pkg)
        write(
            self.home / ".apm-b/apm.yml",
            f"name: b\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - {b_pkg}\n",
        )
        policy = str(write(tmp_path / "org-policy.yml", _POLICY))
        for env in (self.env_a, self.env_b):
            self.run(env, "config", "set", "policy-source", policy)

    def manifest_a(self, targets: str, pkg: Path | None = None) -> None:
        pkg = pkg or self.tmp_path / "a-pkg"
        write(
            self.home / ".apm/apm.yml",
            f"name: a\nversion: 1.0.0\ntargets: [{targets}]\ndependencies:\n  apm:\n    - {pkg}\n",
        )

    def run(self, env: dict[str, str], *args: str, expect: int | None = 0, cwd: Path | None = None):
        result = self.world.runner.run(args, cwd=cwd or self.world.project, env=env)
        said = result.stdout + result.stderr
        assert said.isascii(), said
        if expect is not None:
            assert result.returncode == expect, f"apm {' '.join(args)}\n{said}"
        return result

    def a(self, *args: str, **kwargs):
        return self.run(self.env_a, *args, **kwargs)

    def b(self, *args: str, **kwargs):
        return self.run(self.env_b, *args, **kwargs)

    def assert_a_clean(self) -> None:
        """A's audit --ci passes, and A's frozen install, run twice, writes nothing (so
        B's Claude hook in the shared ~/.claude stays too)."""
        audit = self.a("audit", "--ci", cwd=self.home / ".apm", expect=None)
        assert audit.returncode == 0, audit.stdout + audit.stderr
        before = tree_digest(self.home)
        for _ in range(2):
            frozen = self.a("install", "-g", "--frozen")
            assert "Disabled APM's hooks" not in frozen.stdout + frozen.stderr
            assert tree_digest(self.home) == before


def _codex(homes: _Homes) -> dict[str, bytes]:
    root = homes.home / ".codex"
    return {p.name: p.read_bytes() for p in sorted(root.iterdir()) if p.is_file()}


@pytest.mark.parametrize(
    ("a_flags", "b_flags"),
    [((), ()), (("--https",), ("--https",))],
    ids=["plain", "reported-form"],
)
def test_a_claude_only_home_keeps_another_homes_codex_hooks(
    tmp_path: Path, apm_binary_path: Path, a_flags: tuple[str, ...], b_flags: tuple[str, ...]
) -> None:
    """A then B: B's claude-only install leaves A's ~/.codex byte-equal, deploys B's
    Claude hook, and A's audit and frozen stay clean (main: B deletes
    ~/.codex/apm-hooks.json, sets ~/.codex/hooks.json to {}, and A's audit reports drift)."""
    homes = _Homes(tmp_path, apm_binary_path)
    homes.a("install", "-g", *a_flags)
    if a_flags:
        homes.a("install", "-g", *a_flags, "--frozen")
    codex = _codex(homes)
    assert b"echo a-guard" in codex["hooks.json"] and "apm-hooks.json" in codex

    for _ in range(2):
        installed = homes.b("install", "-g", *b_flags)
        assert "Disabled APM's hooks" not in installed.stdout + installed.stderr
        assert _codex(homes) == codex
    claude = homes.home / ".claude/settings.json"
    assert "echo b-guard" in claude.read_text(encoding="utf-8")
    homes.assert_a_clean()
    assert "echo b-guard" in claude.read_text(encoding="utf-8")


def test_the_reverse_order_keeps_both_homes_hooks(tmp_path: Path, apm_binary_path: Path) -> None:
    """B then A: A's Codex hooks and B's Claude hook both stay, and A stays clean."""
    homes = _Homes(tmp_path, apm_binary_path)
    homes.b("install", "-g")
    claude = (homes.home / ".claude/settings.json").read_bytes()
    homes.a("install", "-g")
    codex = _codex(homes)
    assert b"echo a-guard" in codex["hooks.json"]

    homes.b("install", "-g")
    assert _codex(homes) == codex
    assert (homes.home / ".claude/settings.json").read_bytes() == claude
    homes.assert_a_clean()


def test_a_home_dropping_codex_retires_only_its_own_entries(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Both homes wrote ~/.codex: B dropping codex removes B's entries and keeps A's."""
    homes = _Homes(tmp_path, apm_binary_path)
    write(
        homes.home / ".apm-b/apm.yml",
        "name: b\nversion: 1.0.0\ntargets: [codex]\ndependencies:\n  apm:\n"
        f"    - {tmp_path / 'b-pkg'}\n",
    )
    homes.a("install", "-g")
    homes.b("install", "-g")
    hooks = homes.home / ".codex/hooks.json"
    assert "echo b-guard" in hooks.read_text(encoding="utf-8")
    write(
        homes.home / ".apm-b/apm.yml",
        "name: b\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n"
        f"    - {tmp_path / 'b-pkg'}\n",
    )

    narrowed = homes.b("install", "-g")
    said = narrowed.stdout + narrowed.stderr
    assert _DISABLED in said, said
    text = hooks.read_text(encoding="utf-8")
    assert "echo b-guard" not in text and "echo a-guard" in text, text
    homes.assert_a_clean()


def _both_homes_on_codex(homes: _Homes, tmp_path: Path) -> Path:
    """A and B both deploy a Codex hook into the one ~/.codex/hooks.json."""
    write(
        homes.home / ".apm-b/apm.yml",
        "name: b\nversion: 1.0.0\ntargets: [codex]\ndependencies:\n  apm:\n"
        f"    - {tmp_path / 'b-pkg'}\n",
    )
    homes.a("install", "-g")
    homes.b("install", "-g")
    hooks = homes.home / ".codex/hooks.json"
    text = hooks.read_text(encoding="utf-8")
    assert "echo a-guard" in text and "echo b-guard" in text, text
    return hooks


def test_a_home_without_its_lockfile_retires_no_hooks_and_says_so(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A's lockfile is gone when A drops codex: no entry is retired (main: B's go too),
    one line says why, and its step, run as printed, converges."""
    homes = _Homes(tmp_path, apm_binary_path)
    hooks = _both_homes_on_codex(homes, tmp_path)
    # Two homes in one hooks.json already drift in each home's audit (pre-existing,
    # tracked apart); A's narrowing must change nothing B's audit sees.
    baseline_b = homes.b("audit", "--ci", cwd=homes.home / ".apm-b", expect=None)
    hooks_before = hooks.read_bytes()
    lock = homes.home / ".apm/apm.lock.yaml"
    saved = lock.read_bytes()
    lock.unlink()
    homes.manifest_a("claude")

    narrowed = homes.a("install", "-g")
    said = narrowed.stdout + narrowed.stderr
    assert (
        "Kept APM's hooks in ~/.codex/hooks.json: no readable apm.lock.yaml proves which of "
        "them this installation wrote. Restore apm.lock.yaml, then run the install again."
    ) in said, said
    assert hooks.read_bytes() == hooks_before
    audit_b = homes.b("audit", "--ci", cwd=homes.home / ".apm-b", expect=None)
    assert audit_b.returncode == baseline_b.returncode, audit_b.stdout + audit_b.stderr

    lock.write_bytes(saved)
    again = homes.a("install", "-g")
    said = again.stdout + again.stderr
    assert _DISABLED in said and "no readable apm.lock.yaml" not in said, said
    # B's entry is B's, by A's own record of its entries (#7606): A never names it.
    assert "Kept APM's hooks" not in said, said
    text = hooks.read_text(encoding="utf-8")
    assert "echo a-guard" not in text and "echo b-guard" in text, text

    # A holds nothing in ~/.codex now: it stays silent, then converges (I2).
    first = homes.a("install", "-g")
    assert "Kept APM's hooks" not in first.stdout + first.stderr
    assert hooks.read_text(encoding="utf-8") == text
    before = tree_digest(homes.home)
    second = homes.a("install", "-g")
    assert "Kept APM's hooks" not in second.stdout + second.stderr
    assert tree_digest(homes.home) == before


def test_a_home_with_a_corrupt_lockfile_refuses_and_touches_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Guard: a corrupt lockfile refuses the install (rc 1) before any hook cleanup."""
    homes = _Homes(tmp_path, apm_binary_path)
    _both_homes_on_codex(homes, tmp_path)
    (homes.home / ".apm/apm.lock.yaml").write_text("version: [broken\n", encoding="utf-8")
    homes.manifest_a("claude")
    before = tree_digest(homes.home)

    refused = homes.a("install", "-g", expect=1)
    assert "Disabled APM's hooks" not in refused.stdout + refused.stderr
    assert tree_digest(homes.home) == before


def test_entries_this_homes_lockfile_no_longer_records_are_kept_and_named(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A's valid lockfile records no package (``dependencies: []``) while A's Codex
    entries are still live, and A drops codex: they are kept, never silently, and the
    printed manual step converges."""
    homes = _Homes(tmp_path, apm_binary_path)
    homes.a("install", "-g")
    hooks = homes.home / ".codex/hooks.json"
    write(homes.home / ".apm/apm.lock.yaml", "lockfile_version: '1'\ndependencies: []\n")
    write(homes.home / ".apm/apm.yml", "name: a\nversion: 1.0.0\ntargets: [claude]\n")

    narrowed = homes.a("install", "-g")
    said = narrowed.stdout + narrowed.stderr
    kept = [line for line in said.splitlines() if "Kept APM's hooks of " in line]
    assert len(kept) == 1, said
    assert "_local/a-pkg" in kept[0] and "in ~/.codex/hooks.json: " in kept[0], said
    assert kept[0].endswith(
        "Remove those entries from that file yourself if no other APM_HOME installs those packages."
    ), said
    assert "echo a-guard" in hooks.read_text(encoding="utf-8")
    repeated = homes.a("install", "-g")
    said = repeated.stdout + repeated.stderr
    assert [line for line in said.splitlines() if "Kept APM's hooks of " in line] == kept, said

    hooks.write_text(json.dumps({"hooks": {}}) + "\n", encoding="utf-8")
    again = homes.a("install", "-g")
    assert "Kept APM's hooks" not in again.stdout + again.stderr
    before = tree_digest(homes.home)
    repeat = homes.a("install", "-g")
    assert "Kept APM's hooks" not in repeat.stdout + repeat.stderr
    assert tree_digest(homes.home) == before


def test_one_package_in_both_homes_still_stays_out_of_the_other_homes_codex_folder(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """B records A's package too, yet never wrote ~/.codex: B's install leaves it."""
    homes = _Homes(tmp_path, apm_binary_path)
    write(
        homes.home / ".apm-b/apm.yml",
        "name: b\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n"
        f"    - {tmp_path / 'a-pkg'}\n",
    )
    homes.a("install", "-g")
    codex = _codex(homes)

    installed = homes.b("install", "-g")
    assert "Disabled APM's hooks" not in installed.stdout + installed.stderr
    assert _codex(homes) == codex
    homes.assert_a_clean()


def test_dropping_codex_from_a_homes_own_targets_still_disables_its_hooks(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Negative control: A's own narrowing disables A's Codex hooks, as on main. B is
    installed first, so main's B install never reaches A's hooks before the narrowing."""
    homes = _Homes(tmp_path, apm_binary_path)
    homes.b("install", "-g")
    homes.a("install", "-g")
    assert (homes.home / ".codex/hooks.json").is_file()
    homes.manifest_a("claude")

    narrowed = homes.a("install", "-g")
    said = narrowed.stdout + narrowed.stderr
    assert _DISABLED in said, said
    assert "Disabled APM's hooks in ~/.codex/apm-hooks.json" in said, said
    assert not (homes.home / ".codex/hooks.json").exists()
    assert not (homes.home / ".codex/apm-hooks.json").exists()


@pytest.mark.parametrize("separate_b", [False, True], ids=["single-home", "separate-folders"])
def test_controls_stay_as_on_main(tmp_path: Path, apm_binary_path: Path, separate_b: bool) -> None:
    """Single-home: A alone converges and stays clean. B with its own CODEX_HOME and
    CLAUDE_CONFIG_DIR: no harness folder is shared and B never reaches A. Both as on main."""
    homes = _Homes(tmp_path, apm_binary_path, separate_b)
    homes.a("install", "-g")
    codex = _codex(homes)
    if separate_b:
        homes.b("install", "-g")
    else:
        again = homes.a("install", "-g")
        assert "Disabled APM's hooks" not in again.stdout + again.stderr
    assert _codex(homes) == codex
    homes.assert_a_clean()


def test_a_project_without_its_lockfile_still_retires_a_dropped_targets_hooks(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Project-scope control (QL 00:22): a project has one installation, so with no
    lockfile a dropped codex target's hooks are still retired, exactly as on main."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    pkg = _hooked(tmp_path, "p-pkg", "echo p-guard")
    world.apm("config", "set", "policy-source", str(write(tmp_path / "org-policy.yml", _POLICY)))
    manifest = world.project / "apm.yml"
    write(
        manifest, f"name: p\nversion: 1.0.0\ntargets: [codex]\ndependencies:\n  apm:\n    - {pkg}\n"
    )
    world.apm("install")
    hooks = world.project / ".codex/hooks.json"
    assert "echo p-guard" in hooks.read_text(encoding="utf-8")
    (world.project / "apm.lock.yaml").unlink()
    write(
        manifest,
        f"name: p\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - {pkg}\n",
    )

    narrowed = world.apm("install")
    said = narrowed.stdout + narrowed.stderr
    assert said.isascii() and "Kept APM's hooks" not in said, said
    assert not hooks.exists() or "echo p-guard" not in hooks.read_text(encoding="utf-8"), said


def test_a_retired_hook_targets_old_hooks_are_still_retired_at_user_scope(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6694 control (QL 01:13): a retired hook target's (Windsurf) APM hooks left by an
    older install are retired at user scope even when this home's readable lockfile no
    longer records their package, as on main."""
    homes = _Homes(tmp_path, apm_binary_path)
    homes.a("install", "-g")
    windsurf = homes.home / ".codeium/windsurf"
    entry = {"command": "echo old-guard"}
    write(windsurf / "hooks.json", json.dumps({"hooks": {"pre_run_command": [entry]}}))
    write(
        windsurf / "apm-hooks.json",
        json.dumps({"pre_run_command": [{**entry, "_apm_source": "acme/old-pkg"}]}),
    )

    again = homes.a("install", "-g")
    said = again.stdout + again.stderr
    assert "Kept APM's hooks" not in said, said
    hooks = windsurf / "hooks.json"
    assert not hooks.exists() or "echo old-guard" not in hooks.read_text(encoding="utf-8"), said


_STALE_A_TWO = (
    "Kept APM's hooks of _local/a-two in ~/.codex/hooks.json: this installation's "
    "apm.lock.yaml records none of those packages, so APM cannot prove they are this "
    "installation's. Remove those entries from that file yourself if no other APM_HOME "
    "installs those packages."
)


# The files a converged repeat must not write, not even with equal bytes (I2): the
# shared harness folders and this home's own config-file receipts.
_STAMPED = (".codex/*", ".claude/*", ".apm/deployment-receipts/config-files/*")


def _stamps(homes: _Homes) -> dict:
    return capture_stamps(homes.home, _STAMPED)


def _kept(result) -> list[str]:
    said = result.stdout + result.stderr
    return [line for line in said.splitlines() if "Kept APM's hooks" in line]


def _groups(hooks: Path, command: str) -> list[dict]:
    """The hook groups in *hooks* that run *command*, as written."""
    data = json.loads(hooks.read_text(encoding="utf-8"))
    return [
        group
        for groups in data.get("hooks", {}).values()
        for group in groups
        if command in json.dumps(group)
    ]


def two_homes_share_codex_hooks(homes: _Homes, tmp_path: Path) -> Path:
    """#7606: A deploys a-one and a-two and B deploys b-pkg, all into one
    ~/.codex/hooks.json, through whichever engine *homes* runs."""
    one = _hooked(tmp_path, "a-one", "echo a-one")
    two = _hooked(tmp_path, "a-two", "echo a-two")
    write(
        homes.home / ".apm/apm.yml",
        "name: a\nversion: 1.0.0\ntargets: [codex]\ndependencies:\n  apm:\n"
        f"    - {one}\n    - {two}\n",
    )
    write(
        homes.home / ".apm-b/apm.yml",
        "name: b\nversion: 1.0.0\ntargets: [codex]\ndependencies:\n  apm:\n"
        f"    - {tmp_path / 'b-pkg'}\n",
    )
    homes.a("install", "-g")
    homes.b("install", "-g")
    hooks = homes.home / ".codex/hooks.json"
    for command in ("echo a-one", "echo a-two", "echo b-guard"):
        assert _groups(hooks, command), hooks.read_text(encoding="utf-8")
    return hooks


def a_goes_stale_and_drops_codex(homes: _Homes, tmp_path: Path) -> None:
    """A's lockfile stops recording a-two and A drops codex: a-one's entry is A's to
    retire, a-two's is A's own stale entry, b-pkg's is B's."""
    lock = homes.home / ".apm/apm.lock.yaml"
    data = load_yaml(lock)
    data["dependencies"] = [d for d in data["dependencies"] if "a-two" not in json.dumps(d)]
    dump_yaml(data, lock)
    write(
        homes.home / ".apm/apm.yml",
        "name: a\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n"
        f"    - {tmp_path / 'a-one'}\n",
    )


def a_holds_two_stale_entries_of_its_own(homes: _Homes, tmp_path: Path) -> Path:
    hooks = two_homes_share_codex_hooks(homes, tmp_path)
    a_goes_stale_and_drops_codex(homes, tmp_path)
    return hooks


def test_a_home_names_only_its_own_stale_entries_in_a_shared_hooks_file(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7606: A names a-two, its own stale entry, never B's b-pkg (main names both), and
    leaves B's entries byte-equal while it retires a-one."""
    homes = _Homes(tmp_path, apm_binary_path)
    hooks = a_holds_two_stale_entries_of_its_own(homes, tmp_path)
    b_groups = _groups(hooks, "echo b-guard")

    narrowed = homes.a("install", "-g")
    said = narrowed.stdout + narrowed.stderr
    assert _kept(narrowed) == [_STALE_A_TWO], said
    assert _DISABLED in said, said
    assert not _groups(hooks, "echo a-one") and _groups(hooks, "echo a-two"), said
    assert _groups(hooks, "echo b-guard") == b_groups, said


def test_a_homes_remaining_stale_entry_is_named_on_every_install_until_removed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7606: after A retires a-one, each later install names a-two again (main goes
    silent: it forgot A's record). Each repeat writes nothing; once the user removes
    a-two's entry, A names nothing, B's entries stay, and a converged repeat prints no
    hook line at all and writes 0 bytes."""
    homes = _Homes(tmp_path, apm_binary_path)
    hooks = a_holds_two_stale_entries_of_its_own(homes, tmp_path)
    b_groups = _groups(hooks, "echo b-guard")
    first = homes.a("install", "-g")
    said = first.stdout + first.stderr
    assert said.count("Kept APM's hooks") == 1 and _STALE_A_TWO in said, said

    before, stamps = tree_digest(homes.home), _stamps(homes)
    for _ in range(2):
        again = homes.a("install", "-g")
        said = again.stdout + again.stderr
        assert again.returncode == 0 and said.count("Kept APM's hooks") == 1, said
        assert _STALE_A_TWO in said, said
        assert tree_digest(homes.home) == before
        rewritten = touched(stamps, _stamps(homes))
        assert rewritten == [], (rewritten, said)

    data = json.loads(hooks.read_text(encoding="utf-8"))
    for event, groups in data["hooks"].items():
        data["hooks"][event] = [g for g in groups if "echo a-two" not in json.dumps(g)]
    hooks.write_text(json.dumps(data) + "\n", encoding="utf-8")
    removed = homes.a("install", "-g")
    said = removed.stdout + removed.stderr
    assert "Kept APM's hooks" not in said, said
    text = hooks.read_text(encoding="utf-8")
    assert "echo a-two" not in text and "echo b-guard" in text, text
    assert _groups(hooks, "echo b-guard") == b_groups
    before, stamps = tree_digest(homes.home), _stamps(homes)
    repeat = homes.a("install", "-g")
    said = repeat.stdout + repeat.stderr
    assert [line for line in said.splitlines() if "hook" in line.lower()] == [], said
    assert hooks.read_text(encoding="utf-8") == text
    assert tree_digest(homes.home) == before
    rewritten = touched(stamps, _stamps(homes))
    assert rewritten == [], (rewritten, said)


def test_a_receipt_without_hook_markers_names_every_unrecorded_entry_as_before(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7606 fallback (QL): a receipt an earlier APM wrote holds no hook_markers, so A
    cannot tell its entries from B's: it names every unrecorded one, as main does, and
    is never silent."""
    homes = _Homes(tmp_path, apm_binary_path)
    hooks = a_holds_two_stale_entries_of_its_own(homes, tmp_path)
    receipts = homes.home / ".apm/deployment-receipts/config-files"
    for shard in receipts.glob("*.json"):
        data = json.loads(shard.read_text(encoding="utf-8"))
        rows = [row for row in data.get("files", []) if "hook_markers" in row]
        for row in rows:
            del row["hook_markers"]
        if rows:
            shard.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    assert all("hook_markers" not in p.read_text(encoding="utf-8") for p in receipts.iterdir())

    narrowed = homes.a("install", "-g")
    assert _kept(narrowed) == [
        _STALE_A_TWO.replace("_local/a-two in", "_local/a-two, _local/b-pkg in")
    ], narrowed.stdout + narrowed.stderr
    assert _groups(hooks, "echo a-two") and _groups(hooks, "echo b-guard")


def test_a_home_never_retires_an_entry_its_lockfile_records_but_it_never_wrote(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot 5052117740: A keeps its receipt while its a-two entry is stale. A then
    installs B's package for Claude only, so A's lockfile records b-pkg, which A never
    deployed into ~/.codex. A's next install, its uninstall of that package and a prune
    leave ~/.codex byte-equal: B's entry is not A's to retire. Red when A's whole
    lockfile is the removal authority."""
    homes = _Homes(tmp_path, apm_binary_path)
    hooks = a_holds_two_stale_entries_of_its_own(homes, tmp_path)
    first = homes.a("install", "-g")
    assert _STALE_A_TWO in first.stdout + first.stderr, first.stdout + first.stderr
    codex = _codex(homes)
    b_pkg = str(tmp_path / "b-pkg")

    steps = (
        ("install", "-g", b_pkg, "--target", "claude"),
        ("install", "-g"),
        ("uninstall", "-g", b_pkg),
        ("prune",),
    )
    for args in steps:
        cwd = homes.home / ".apm" if args == ("prune",) else None
        ran = homes.a(*args, cwd=cwd)
        said = ran.stdout + ran.stderr
        assert ran.returncode == 0, said
        assert "echo b-guard" in hooks.read_text(encoding="utf-8"), (args, said)
        assert _codex(homes) == codex, (args, said)


def test_a_marker_whose_last_entry_is_gone_is_never_this_homes_again(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot 5052117763: A holds two stale entries of its own (a-two, a-three), so its
    record stays; the user removes a-two's. A's record drops that marker: when B later
    installs a-two into the shared file, A goes on naming a-three alone, never B's
    a-two. Red when a marker whose last entry is gone stays recorded."""
    homes = _Homes(tmp_path, apm_binary_path)
    names = ("a-one", "a-two", "a-three")
    pkgs = [_hooked(tmp_path, name, f"echo {name}") for name in names]
    write(
        homes.home / ".apm/apm.yml",
        "name: a\nversion: 1.0.0\ntargets: [codex]\ndependencies:\n  apm:\n"
        + "".join(f"    - {pkg}\n" for pkg in pkgs),
    )
    write(
        homes.home / ".apm-b/apm.yml",
        "name: b\nversion: 1.0.0\ntargets: [codex]\ndependencies:\n  apm:\n"
        f"    - {tmp_path / 'b-pkg'}\n",
    )
    homes.a("install", "-g")
    homes.b("install", "-g")
    hooks = homes.home / ".codex/hooks.json"
    lock = homes.home / ".apm/apm.lock.yaml"
    data = load_yaml(lock)
    data["dependencies"] = [d for d in data["dependencies"] if "_local/a-one" in json.dumps(d)]
    dump_yaml(data, lock)
    homes.manifest_a("claude", pkgs[0])
    both = _STALE_A_TWO.replace("_local/a-two in", "_local/a-three, _local/a-two in")
    only_three = _STALE_A_TWO.replace("_local/a-two in", "_local/a-three in")
    first = homes.a("install", "-g")
    assert _kept(first) == [both], first.stdout + first.stderr

    data = json.loads(hooks.read_text(encoding="utf-8"))
    for event, groups in data["hooks"].items():
        data["hooks"][event] = [g for g in groups if "echo a-two" not in json.dumps(g)]
    hooks.write_text(json.dumps(data) + "\n", encoding="utf-8")
    pruned = homes.a("install", "-g")
    assert _kept(pruned) == [only_three], pruned.stdout + pruned.stderr

    write(
        homes.home / ".apm-b/apm.yml",
        "name: b\nversion: 1.0.0\ntargets: [codex]\ndependencies:\n  apm:\n"
        f"    - {tmp_path / 'b-pkg'}\n    - {pkgs[1]}\n",
    )
    homes.b("install", "-g")
    assert "echo a-two" in hooks.read_text(encoding="utf-8")
    codex = _codex(homes)

    again = homes.a("install", "-g")
    said = again.stdout + again.stderr
    assert again.returncode == 0 and _kept(again) == [only_three], said
    assert _codex(homes) == codex, said


def test_a_receipt_with_non_string_hook_markers_never_fails_an_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot 5052117780: a receipt row whose hook_markers holds non-strings (a hand
    edit, a damaged file) is read and rewritten with its string markers only; the
    install succeeds. Red when the writer feeds those values to set() or sorted()."""
    homes = _Homes(tmp_path, apm_binary_path)
    homes.a("install", "-g")
    receipts = homes.home / ".apm/deployment-receipts/config-files"
    damaged = 0
    for shard in receipts.glob("*.json"):
        data = json.loads(shard.read_text(encoding="utf-8"))
        for row in data.get("files", []):
            if "hook_markers" in row:
                row["hook_markers"] = [*row["hook_markers"], {"not": "a marker"}, 7]
                damaged += 1
        shard.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    assert damaged == 1
    manifest = (homes.home / ".apm/apm.yml").read_text(encoding="utf-8")
    write(
        homes.home / ".apm/apm.yml",
        manifest + f"    - {_hooked(tmp_path, 'a-new', 'echo a-new')}\n",
    )

    ran = homes.a("install", "-g")
    said = ran.stdout + ran.stderr
    assert ran.returncode == 0 and "Traceback" not in said, said
    assert "echo a-new" in (homes.home / ".codex/hooks.json").read_text(encoding="utf-8")
    rows = [
        row
        for shard in receipts.glob("*.json")
        for row in json.loads(shard.read_text(encoding="utf-8")).get("files", [])
        if "hook_markers" in row
    ]
    assert [sorted(row["hook_markers"]) for row in rows] == [["_local/a-new", "_local/a-pkg"]]


def test_uninstalling_a_package_another_home_also_installs_leaves_that_homes_entries(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7946: A targets Claude only and never wrote ~/.codex; B deploys b-pkg there. A
    installs b-pkg for Claude, then uninstalls it: B's Codex entry and ~/.codex stay
    byte-equal (main: A's uninstall deletes B's entry). A's own Claude copy goes."""
    homes = _Homes(tmp_path, apm_binary_path)
    b_pkg = tmp_path / "b-pkg"
    write(
        homes.home / ".apm-b/apm.yml",
        f"name: b\nversion: 1.0.0\ntargets: [codex]\ndependencies:\n  apm:\n    - {b_pkg}\n",
    )
    homes.manifest_a("claude")
    homes.a("install", "-g")
    homes.b("install", "-g")
    hooks = homes.home / ".codex/hooks.json"
    codex = _codex(homes)
    assert "echo b-guard" in hooks.read_text(encoding="utf-8")
    homes.a("install", "-g", str(b_pkg), "--target", "claude")
    claude = homes.home / ".claude/settings.json"
    assert "echo b-guard" in claude.read_text(encoding="utf-8")

    removed = homes.a("uninstall", "-g", str(b_pkg))
    said = removed.stdout + removed.stderr
    assert removed.returncode == 0, said
    assert "echo b-guard" in hooks.read_text(encoding="utf-8"), said
    assert _codex(homes) == codex, said
    assert "echo b-guard" not in claude.read_text(encoding="utf-8"), said


def test_a_legacy_record_never_retires_an_entry_its_lockfile_later_records(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL 04:35 (B): a record an earlier APM wrote (no hook markers) keeps main's rule
    on its first dropped-target pass only. A later pass, after A's lockfile records
    b-pkg for Claude alone, leaves B's Codex entry and ~/.codex byte-equal. Red when a
    legacy record keeps A's whole lockfile as removal authority on every pass."""
    homes = _Homes(tmp_path, apm_binary_path)
    hooks = a_holds_two_stale_entries_of_its_own(homes, tmp_path)
    for shard in (homes.home / ".apm/deployment-receipts/config-files").glob("*.json"):
        data = json.loads(shard.read_text(encoding="utf-8"))
        for row in data.get("files", []):
            row.pop("hook_markers", None)
        shard.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    first = homes.a("install", "-g")
    assert _kept(first), first.stdout + first.stderr
    codex = _codex(homes)
    homes.a("install", "-g", str(tmp_path / "b-pkg"), "--target", "claude")

    for _ in range(2):
        ran = homes.a("install", "-g")
        said = ran.stdout + ran.stderr
        assert ran.returncode == 0 and "echo b-guard" in hooks.read_text(encoding="utf-8"), said
        assert _codex(homes) == codex, said


def _legacy_world(homes: _Homes, tmp_path: Path) -> Path:
    """A's record as an earlier APM left it (no hook markers), A's lockfile stale."""
    hooks = a_holds_two_stale_entries_of_its_own(homes, tmp_path)
    for shard in (homes.home / ".apm/deployment-receipts/config-files").glob("*.json"):
        data = json.loads(shard.read_text(encoding="utf-8"))
        for row in data.get("files", []):
            row.pop("hook_markers", None)
        shard.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return hooks


def _edited_own_entry(hooks: Path) -> None:
    """A copy of A's a-one entry, its command edited: marked A's, proven by no render."""
    data = json.loads(hooks.read_text(encoding="utf-8"))
    entry = {
        "matcher": "Bash",
        "hooks": [{"type": "command", "command": "echo a-one --edited"}],
        "_apm_source": "_local/a-one",
    }
    data["hooks"].setdefault("PreToolUse", []).append(entry)
    hooks.write_text(json.dumps(data) + "\n", encoding="utf-8")


def test_a_legacy_records_first_drop_pass_removes_its_own_entries_once_by_mains_rule(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL (1a)+(1b): on a record an earlier APM wrote, the drop pass removes A's own
    a-one entry once, by main's lockfile rule; the next pass removes nothing more and
    writes nothing. An unproven entry marked A's (an edited copy) is then kept and
    named: it may still run."""
    homes = _Homes(tmp_path, apm_binary_path)
    hooks = _legacy_world(homes, tmp_path)
    b_groups = _groups(hooks, "echo b-guard")
    first = homes.a("install", "-g")
    said = first.stdout + first.stderr
    assert said.count(_DISABLED) == 1, said
    assert not _groups(hooks, "echo a-one") and _groups(hooks, "echo a-two"), said
    assert _groups(hooks, "echo b-guard") == b_groups, said
    codex = _codex(homes)

    again = homes.a("install", "-g")
    said = again.stdout + again.stderr
    assert _DISABLED not in said and _codex(homes) == codex, said

    _edited_own_entry(hooks)
    kept = homes.a("install", "-g")
    said = " ".join((kept.stdout + kept.stderr).split())
    assert "echo a-one --edited" in hooks.read_text(encoding="utf-8"), said
    assert "marked for _local/a-one" in said and "it may still run" in said, said
    assert _groups(hooks, "echo b-guard") == b_groups, said


def test_a_legacy_record_whose_drop_pass_mark_is_not_saved_repeats_its_first_pass(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL (1c): when the record of the first drop pass cannot be saved, the install says
    so, and the next pass is a first pass again: main's lockfile rule, never wider. It
    removes the edited copy marked A's (a later pass would keep it) and still leaves
    B's entry. The failure is injected at the one owner of the mark (the lifecycle
    fault seam: ``APM_TEST_FAIL_PHASE``)."""
    from tests.lifecycle.crash.seam import _PREAMBLE, candidate_command
    from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner

    homes = _Homes(tmp_path, apm_binary_path)
    hooks = _legacy_world(homes, tmp_path)
    b_groups = _groups(hooks, "echo b-guard")
    seam = tmp_path / "seam"
    write(seam / "sitecustomize.py", _PREAMBLE)
    faulted = {
        **homes.env_a,
        "PYTHONPATH": os.pathsep.join([str(seam), homes.env_a.get("PYTHONPATH", "")]),
        "APM_TEST_FAIL_PHASE": "apm_cli.integration.config_file_provenance:note_hook_drop_pass",
        "APM_TEST_KILL_LOG": str(tmp_path / "hits.log"),
    }
    runner = ApmLifecycleRunner(candidate_command(), timeout_seconds=240)
    first = runner.run(("install", "-g"), cwd=homes.world.project, env=faulted)
    said = " ".join((first.stdout + first.stderr).split())
    assert first.returncode == 0, said
    assert "Could not record this cleanup of ~/.codex/hooks.json (injected failure" in said, said
    assert "the next install repeats it by this installation's apm.lock.yaml" in said, said
    assert "fail apm_cli.integration.config_file_provenance:note_hook_drop_pass" in (
        tmp_path / "hits.log"
    ).read_text(encoding="ascii")
    assert not _groups(hooks, "echo a-one"), said

    _edited_own_entry(hooks)
    again = homes.a("install", "-g")
    said = again.stdout + again.stderr
    assert "echo a-one --edited" not in hooks.read_text(encoding="utf-8"), said
    assert _groups(hooks, "echo b-guard") == b_groups, said


def test_a_converged_install_leaves_the_hook_sidecar_untouched_and_a_change_still_writes_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL (2): a converged install leaves ~/.codex/apm-hooks.json's bytes, inode and
    mtime as they were and names no sidecar (main rewrote it on every install); a
    package added later still writes the sidecar and names it."""
    homes = _Homes(tmp_path, apm_binary_path)
    homes.a("install", "-g")
    sidecar = homes.home / ".codex/apm-hooks.json"
    held = sidecar.read_bytes()
    stamps = capture_stamps(homes.home, (".codex/apm-hooks.json",))
    converged = homes.a("install", "-g")
    said = converged.stdout + converged.stderr
    assert "apm-hooks.json" not in said, said
    assert sidecar.read_bytes() == held
    rewritten = touched(stamps, capture_stamps(homes.home, (".codex/apm-hooks.json",)))
    assert rewritten == [], (rewritten, said)

    homes.manifest_a("codex", _hooked(tmp_path, "a-more", "echo a-more"))
    changed = homes.a("install", "-g")
    said = changed.stdout + changed.stderr
    assert ".codex/apm-hooks.json" in said, said
    assert b"_local/a-more" in sidecar.read_bytes(), said
