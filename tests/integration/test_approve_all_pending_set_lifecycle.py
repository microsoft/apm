"""APMLifecycle: 'apm approve --all' approves exactly what '--pending' lists (#7371).

PROMISE: P-LAW-outcome.status_matches_state -- the reference says '--all' pins and
approves every package '--pending' lists; a local bundle '--pending' lists is approved
by '--all' under the content-bound key it printed, so the next install deploys it and
converges, and a bundle whose bytes change afterwards is listed again and not
deployed (source: record
https://github.com/microsoft/apm/issues/7371#issuecomment-7893108170).
CELL: OP=approve --all, install SRC=local-bundle PRIM=hooks SCOPE=project TGT=claude,
policy enforcement on.
OWNER: commands/approve.py ``_pending_set``.
"""

from __future__ import annotations

import json
import os
import re
import select
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.security.executables import local_bundle_approval_key
from apm_cli.utils.env_prompt import CI_ENV_MARKERS
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._marketplace_pack_kit import (
    MarketplacePackWorld,
    output,
    remote_url,
    tree_bytes,
    write,
)
from tests.integration.test_local_bundle_hooks_lifecycle import (
    _assert_lock_matches_disk,
    _hook_entries,
    _hooked_package,
    _packed_bundle,
    _printed_key,
    _repack,
    _run_hook,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

# The identity org dependency policy matches for an installed local bundle.
_DENIED_SUBJECT = "_local/hookpkg"


def test_approve_all_approves_exactly_what_pending_lists(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7371: 'apm approve --all' approves exactly the set '--pending' lists, the local
    bundle included, under the content-bound key --pending printed. The next install
    deploys and converges; changed bundle bytes are listed again and not deployed."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer, bundle, key = _packed_bundle(world, tmp_path)
    consumer = world.consumer("approve-all-consumer", targets=("claude",))
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {}
    dump_yaml(manifest, consumer / "apm.yml")
    policy = write(
        world.isolated.root / "org-policy.yml",
        'name: org\nversion: "1.0"\nenforcement: block\n'
        "dependencies:\n  deny:\n    - contoso/forbidden\n",
    )
    world.env["APM_POLICY_SOURCE"] = str(policy)
    world.apm(consumer, "install", str(bundle))
    pending = world.apm(consumer, "approve", "--pending")
    assert re.findall(r"apm approve '([^']+)'", pending.stdout) == [key], pending.stdout
    # No step is a template to fill in: APM records no install path for a bundle.
    rerun = "rerun the same install command you used for each bundle to deploy it."
    assert rerun in output(pending) and not re.search(r"<\w+>", pending.stdout), pending.stdout

    approved = world.apm(consumer, "approve", "--all")

    text = output(approved)
    assert approved.returncode == 0, text
    assert "Rerun the same install command you used for each bundle to deploy it." in text
    assert not re.search(r"<\w+>", approved.stdout), approved.stdout
    assert text.count("[+] Approved local bundle 'hookpkg': hooks") == 1, text
    assert load_yaml(consumer / "apm.yml")["executables"] == {"allow": {key: {"hooks": True}}}
    pending = output(world.apm(consumer, "approve", "--pending"))
    assert "All packages with executables are approved." in pending, pending
    world.apm(consumer, "install", str(bundle))
    assert _hook_entries(consumer) == {"PreToolUse": ["Bash"]}
    assert _run_hook(world, consumer, "Bash") == "hookpkg\n"
    _assert_lock_matches_disk(world, consumer)
    before = tree_bytes(consumer)
    rerun = world.apm(consumer, "install", str(bundle))
    assert rerun.returncode == 0, output(rerun)
    assert "Approved" not in output(rerun) and "parked" not in output(rerun), output(rerun)
    assert tree_bytes(consumer) == before  # I2: the converged install changes no byte
    again = output(world.apm(consumer, "approve", "--all"))
    assert "already approved" in again, again
    assert tree_bytes(consumer) == before  # I2

    # The grant pins the listed bytes: changed bytes park again under a new key.
    world.env.pop("APM_POLICY_SOURCE")  # the producer repacks as _packed_bundle built it
    changed, new_key = _repack(world, producer, tmp_path, "1.0.1", "#!/bin/sh\necho v2\n")
    world.env["APM_POLICY_SOURCE"] = str(policy)
    assert _printed_key(output(world.apm(consumer, "install", str(changed)))) == new_key
    assert "Bash" not in json.dumps(_hook_entries(consumer)), "the old grant ran new bytes"
    pending = world.apm(consumer, "approve", "--pending")
    assert re.findall(r"apm approve '([^']+)'", pending.stdout) == [new_key], pending.stdout
    world.apm(consumer, "approve", "--all")
    world.apm(consumer, "install", str(changed))
    assert _hook_entries(consumer) == {"PreToolUse": ["Bash"]}
    assert _run_hook(world, consumer, "Bash") == "v2\n"


def _other_bundle(world: MarketplacePackWorld, tmp_path: Path) -> tuple[Path, str]:
    """A second hooked bundle, so --all has something besides the denied one."""
    producer = _hooked_package(world.isolated.work_root / "otherpkg", "otherpkg", "Grep", "os")
    world.apm(producer, "install", "--no-policy")
    world.apm(producer, "pack", "-o", str(tmp_path / "other"))
    bundle = tmp_path / "other" / "otherpkg-1.0.0"
    info = detect_local_bundle(bundle)
    key = local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )
    return bundle, key


@pytest.mark.parametrize("store", ["project", "user"])
def test_pending_names_an_approve_only_for_a_bundle_approving_can_lift(
    tmp_path: Path, apm_binary_path: Path, store: str
) -> None:
    """Copilot 5054966257: '--pending' lists a bundle denied in apm.yml or the --user
    store. A plain approve clears the apm.yml deny, so its command is printed; it never
    clears a --user deny, so that bundle gets the cause instead of a command. Every
    approve '--pending' prints runs as printed (exit 0). Red on fa0d6bc3: the --user
    denied bundle's command is printed, and it exits 1."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    _producer, bundle, key = _packed_bundle(world, tmp_path)
    other, other_key = _other_bundle(world, tmp_path)
    consumer = world.consumer("pending-deny-consumer", targets=("claude",))
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {}
    dump_yaml(manifest, consumer / "apm.yml")
    world.apm(consumer, "install", str(bundle))
    world.apm(consumer, "install", str(other))
    world.apm(consumer, "deny", *(("--user",) if store == "user" else ()), key)

    pending = world.apm(consumer, "approve", "--pending")

    text = output(pending)
    printed = re.findall(r"apm approve '([^']+)'", pending.stdout)
    assert other_key in printed, text
    if store == "user":
        assert key not in printed, text
        assert "your --user executables.deny denies it" in text, text
    else:
        assert key in printed, text
    for approved_key in printed:
        ran = world.apm(consumer, "approve", approved_key, expect=None)
        assert ran.returncode == 0, (approved_key, output(ran))


@pytest.mark.parametrize("store", ["project", "user"])
def test_approve_all_keeps_a_denied_bundle_denied(
    tmp_path: Path, apm_binary_path: Path, store: str
) -> None:
    """#7371 (approve.md: only a named approval lifts a deny): '--all' skips a bundle
    denied in apm.yml or the --user store, names it, and keeps the deny byte for byte;
    the other pending bundle is approved. The next install still keeps the denied one
    out; a named approval then lifts the deny and converges."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    _producer, bundle, key = _packed_bundle(world, tmp_path)
    other, other_key = _other_bundle(world, tmp_path)
    consumer = world.consumer("approve-all-deny-consumer", targets=("claude",))
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {}
    dump_yaml(manifest, consumer / "apm.yml")
    policy = write(
        world.isolated.root / "org-policy.yml",
        'name: org\nversion: "1.0"\nenforcement: block\n'
        "dependencies:\n  deny:\n    - contoso/forbidden\n",
    )
    world.env["APM_POLICY_SOURCE"] = str(policy)
    world.apm(consumer, "install", str(bundle))
    world.apm(consumer, "install", str(other))
    flag = ("--user",) if store == "user" else ()
    world.apm(consumer, "deny", *flag, key)
    denied_home = tree_bytes(world.isolated.home)
    denied_section = load_yaml(consumer / "apm.yml")["executables"].get("deny")

    approved = world.apm(consumer, "approve", "--all")

    text = output(approved)
    assert approved.returncode == 0, text
    assert text.count("Skipped local bundle 'hookpkg': denied") == 1, text
    assert "[+] Approved local bundle 'otherpkg': hooks" in text, text
    executables = load_yaml(consumer / "apm.yml")["executables"]
    assert executables.get("deny") == denied_section, executables  # the deny stays
    assert executables["allow"] == {other_key: {"hooks": True}}, executables
    if store == "user":
        assert tree_bytes(world.isolated.home) == denied_home  # the --user deny stays
    world.apm(consumer, "install", str(bundle))
    world.apm(consumer, "install", str(other))
    assert _hook_entries(consumer) == {"PreToolUse": ["Grep"]}  # hookpkg stays out

    # Only a named approval lifts the deny; then the bundle deploys and converges.
    world.apm(consumer, "approve", *flag, key)
    world.apm(consumer, "install", str(bundle))
    assert sorted(_hook_entries(consumer)["PreToolUse"]) == ["Bash", "Grep"]
    before = tree_bytes(consumer)
    world.apm(consumer, "install", str(bundle))
    assert tree_bytes(consumer) == before  # I2


def test_approve_all_skips_a_policy_denied_bundle_and_approves_the_rest(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """approve.md: '--all' skips what any layer denies, org policy included, says why and
    approves the rest. Org policy starts denying an installed bundle: '--all' names it
    once and approves the permitted bundle and the git package (main: exit 1, nothing
    approved). '--pending' names it as denied with no approve command, and each command
    it prints runs; a named approval (its key or '_local/<bundle>') stays fatal, prints
    the denial and writes nothing."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    _producer, bundle, key = _packed_bundle(world, tmp_path)
    other, other_key = _other_bundle(world, tmp_path)
    source = _hooked_package(world.isolated.work_root / "gitpkg-src", "gitpkg", "Read", "gs")
    world.publish("gitpkg", source)
    consumer = world.consumer(
        "approve-all-policy-consumer", targets=("claude",), deps=[{"git": remote_url("gitpkg")}]
    )
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {}
    dump_yaml(manifest, consumer / "apm.yml")
    rules = 'name: org\nversion: "1.0"\nenforcement: block\ndependencies:\n  deny:\n'
    policy = write(world.isolated.root / "org-policy.yml", rules + "    - contoso/forbidden\n")
    world.env["APM_POLICY_SOURCE"] = str(policy)
    world.apm(consumer, "install")
    world.apm(consumer, "install", str(bundle))
    world.apm(consumer, "install", str(other))
    write(policy, rules + "    - contoso/forbidden\n    - " + _DENIED_SUBJECT + "\n")

    # --pending lists what --all approves: the denied bundle is named, with no command.
    pending = world.apm(consumer, "approve", "--pending")
    listed = output(pending)
    assert listed.count("local bundle 'hookpkg': hooks denied by org policy") == 1, listed
    commands = re.findall(r"apm approve '([^']+)'", pending.stdout)
    assert commands == [other_key], pending.stdout
    assert not re.search(r"<\w+>", pending.stdout), pending.stdout  # no template to fill in
    for command in commands:  # every printed command, run verbatim, succeeds
        assert world.apm(consumer, "approve", command).returncode == 0
    # The package section names its concrete command too, as the status view does: run
    # verbatim it pins, and a rerun changes no byte.
    package = re.search(r"run '(apm approve [^']*gitpkg[^']*)' to pin", listed)
    assert package, listed
    status = world.apm(consumer, "approve", "--list")
    assert not re.search(r"<\w+>", status.stdout), status.stdout
    trust = re.search(r"Trust with '(apm approve [^']+)'", output(status))
    assert trust and trust.group(1) == package.group(1), output(status)
    argv = shlex.split(package.group(1))
    assert world.apm(consumer, *argv[1:]).returncode == 0
    pinned = (consumer / "apm.yml").read_bytes()
    assert world.apm(consumer, *argv[1:]).returncode == 0
    assert (consumer / "apm.yml").read_bytes() == pinned  # I2

    approved = world.apm(consumer, "approve", "--all", expect=None)

    text = output(approved)
    assert approved.returncode == 0, text
    # output() joins wrapped lines, so the once-only check counts in the text (5044631612).
    assert text.count("denied by org policy") == 1 and "Skipped:" in text, text
    assert "local bundle 'otherpkg'" not in text, text  # approved by its printed command
    allow = load_yaml(consumer / "apm.yml")["executables"]["allow"]
    assert key not in allow and allow[other_key] == {"hooks": True}, allow
    assert any("gitpkg" in name for name in allow), allow
    assert text.isascii(), text
    after = (consumer / "apm.yml").read_bytes()

    # A content-blind grant: the status view names the command that pins it.
    manifest = load_yaml(consumer / "apm.yml")
    gitpkg = next(name for name in manifest["executables"]["allow"] if "gitpkg" in name)
    manifest["executables"]["allow"][gitpkg] = {"hooks": True}
    dump_yaml(manifest, consumer / "apm.yml")
    status = world.apm(consumer, "approve", "--list")
    assert not re.search(r"<\w+>", status.stdout), status.stdout
    pin = re.search(r"Pin it: (apm approve \S+)", output(status))
    assert pin and "gitpkg" in pin.group(1), output(status)
    assert world.apm(consumer, *shlex.split(pin.group(1))[1:]).returncode == 0
    pinned = (consumer / "apm.yml").read_bytes()
    assert load_yaml(consumer / "apm.yml")["executables"]["allow"][gitpkg] != {"hooks": True}
    assert world.apm(consumer, *shlex.split(pin.group(1))[1:]).returncode == 0
    assert (consumer / "apm.yml").read_bytes() == pinned  # I2
    after = pinned

    for name in (key, _DENIED_SUBJECT):  # the key and the _local/<bundle> form alike
        named = world.apm(consumer, "approve", name, expect=None)

        assert named.returncode == 1, output(named)
        assert f"{_DENIED_SUBJECT} is denied by org policy" in output(named), output(named)
        assert "approving cannot lift it" in output(named), output(named)
        assert "Run: apm approve" not in output(named), output(named)
        assert (consumer / "apm.yml").read_bytes() == after, output(named)


def _decline_on_pty(
    world: MarketplacePackWorld, binary: Path, cwd: Path, *args: str
) -> tuple[int, str]:
    """Run ``apm *args`` on a pseudo-terminal, answer N to its question; ``(rc, output)``."""
    import pty  # POSIX only: the cell that drives it skips on Windows

    env = dict(world.env)
    for name in (*CI_ENV_MARKERS, "APM_NON_INTERACTIVE"):
        env.pop(name, None)
    controller, worker = pty.openpty()
    proc = subprocess.Popen(
        (str(binary), *args),
        cwd=cwd,
        env=env,
        stdin=worker,
        stdout=worker,
        stderr=worker,
        close_fds=True,
    )
    os.close(worker)
    output, answered, deadline = bytearray(), False, time.monotonic() + 120
    try:
        while time.monotonic() < deadline:
            ready, _, _ = select.select([controller], [], [], 0.1)
            if ready:
                try:
                    chunk = os.read(controller, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                output += chunk
            if not answered and b"Continue?" in output:
                os.write(controller, b"n\n")
                answered = True
            if not ready and proc.poll() is not None:
                break
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=30)
        os.close(controller)
    return proc.returncode, output.decode("utf-8", "replace").replace("\r", "")


@pytest.mark.skipif(sys.platform == "win32", reason="drives the question on a POSIX pty")
def test_approve_all_asks_once_before_its_first_approval_turns_the_gate_on(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """approve.md (the gate opt-in): the first project approval warns which installed
    packages the gate will park and asks before writing. '--all' judges that over its
    whole set: with a pending bundle, a pinnable package and one it cannot pin, the
    warning names the unpinnable one and N writes nothing (main: the bundle grant turned
    the gate on first, so no warning and apm.yml written)."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    _producer, bundle, _key = _packed_bundle(world, tmp_path)
    for name, matcher in (("gitpkg", "Read"), ("driftpkg", "Write")):
        source = _hooked_package(world.isolated.work_root / f"{name}-src", name, matcher, name)
        world.publish(name, source)
    consumer = world.consumer(
        "approve-all-impact-consumer",
        targets=("claude",),
        deps=[{"git": remote_url("gitpkg")}, {"git": remote_url("driftpkg")}],
    )
    world.apm(consumer, "install")
    # The bundle parks under a gate the project then drops: it stays pending, ungated.
    manifest = load_yaml(consumer / "apm.yml")
    dump_yaml({**manifest, "executables": {}}, consumer / "apm.yml")
    world.apm(consumer, "install", str(bundle))
    dump_yaml(manifest, consumer / "apm.yml")
    # The installed hook no longer matches apm.lock.yaml: approve cannot pin it.
    for script in (consumer / "apm_modules").rglob("x.sh"):
        if "driftpkg" in script.as_posix():
            script.write_text("#!/bin/sh\necho drifted\n", encoding="utf-8")
    assert "executables" not in load_yaml(consumer / "apm.yml")  # no layer gates yet
    pending = output(world.apm(consumer, "approve", "--pending"))
    assert "local bundle 'hookpkg'" in pending, pending
    before = tree_bytes(consumer)

    rc, text = _decline_on_pty(world, apm_binary_path, consumer, "approve", "--all")

    assert text.count("This approval turns on the executable gate.") == 1, text
    assert "driftpkg (hooks)" in text, text
    assert rc == 1 and "Nothing written." in text, text
    assert tree_bytes(consumer) == before, text

    # Without a terminal it writes, the warning kept: one store write, one Updated line.
    accepted = world.apm(consumer, "approve", "--all", expect=None)

    text = output(accepted)
    assert accepted.returncode == 1, text  # the unpinnable package was not approved
    assert text.count("This approval turns on the executable gate.") == 1, text
    assert text.count("Updated apm.yml (") == 1, text
    assert "Updated apm.yml (2 approved: 1 bundle(s), 1 package(s))." in text, text


@pytest.mark.parametrize(
    ("denied", "approvable"),
    [((), ("gitpkg", "otherpkg")), (("gitpkg",), ("otherpkg",)), (("gitpkg", "otherpkg"), ())],
    ids=["none", "mixed", "all-denied"],
)
def test_printed_approve_commands_name_only_what_approving_can_lift(
    tmp_path: Path, apm_binary_path: Path, denied: tuple[str, ...], approvable: tuple[str, ...]
) -> None:
    """#7371 (QL 16:20): an org executables.deny is a deny approving cannot lift. The
    status view's legend prints whenever an [x] row does; its command and --pending's
    name only the packages approving can pin, run verbatim they pin them (rc 0, then a
    byte-equal rerun); with none, no command, only the deny (at 41decd16 the command
    named the denied packages and approved nothing)."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    deps = []
    for name, matcher in (("gitpkg", "Read"), ("otherpkg", "Write")):
        source = _hooked_package(world.isolated.work_root / f"{name}-src", name, matcher, name)
        world.publish(name, source)
        deps.append({"git": remote_url(name)})
    consumer = world.consumer("approve-lift-consumer", targets=("claude",), deps=deps)
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {}
    dump_yaml(manifest, consumer / "apm.yml")
    world.apm(consumer, "install")
    policy = 'name: org\nversion: "1.0"\nenforcement: block\nexecutables:\n  deny:\n'
    policy += "".join(f'    - "*{name}"\n' for name in denied) or '    - "contoso/*"\n'
    world.env["APM_POLICY_SOURCE"] = str(write(world.isolated.root / "org-policy.yml", policy))

    status = world.apm(consumer, "approve", "--list")
    pending = world.apm(consumer, "approve", "--pending")

    for result in (status, pending):
        assert not re.search(r"<\w+>", result.stdout), result.stdout
        for name in denied:
            assert not re.search(rf"apm approve [^']*{name}", output(result)), output(result)
    for name in denied:  # --pending says why it prints no command for it (5004059840)
        cause = rf"\S*{name}: org policy denies it; approving cannot lift it\."
        assert len(re.findall(cause, output(pending))) == 1, output(pending)
    text = output(status)
    assert text.count("[x] = parked.") == 1, text
    trust = re.search(r"Trust with '(apm approve [^']+)'", text)
    if not approvable:
        assert trust is None and "approving cannot lift it" in text, text
        assert "run 'apm approve" not in output(pending), output(pending)
        return
    run = re.search(r"run '(apm approve [^']+)' to pin", output(pending))
    assert trust and run and trust.group(1) == run.group(1), (text, output(pending))
    argv = shlex.split(trust.group(1))
    assert sorted(a.rsplit("/", 1)[-1] for a in argv[2:]) == list(approvable), argv

    assert world.apm(consumer, *argv[1:]).returncode == 0
    allow = load_yaml(consumer / "apm.yml")["executables"]["allow"]
    assert sorted(k.rsplit("/", 1)[-1] for k in allow) == list(approvable), allow
    pinned = (consumer / "apm.yml").read_bytes()
    assert world.apm(consumer, *argv[1:]).returncode == 0
    assert (consumer / "apm.yml").read_bytes() == pinned  # I2


def test_pending_names_why_a_package_org_policy_denies_has_no_approve_command(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7371 (5004059840): org dependency policy starts denying an installed git package.
    '--pending' still lists it, gives it no approve command (approving cannot lift a
    policy deny) and says so once, with the policy's reason; the permitted package keeps
    its command, which run verbatim pins it. '--pending' writes nothing."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    deps = []
    for name, matcher in (("gitpkg", "Read"), ("otherpkg", "Write")):
        source = _hooked_package(world.isolated.work_root / f"{name}-src", name, matcher, name)
        world.publish(name, source)
        deps.append({"git": remote_url(name)})
    consumer = world.consumer("pending-policy-consumer", targets=("claude",), deps=deps)
    manifest = load_yaml(consumer / "apm.yml")
    manifest["executables"] = {}
    dump_yaml(manifest, consumer / "apm.yml")
    world.apm(consumer, "install")
    policy = 'name: org\nversion: "1.0"\nenforcement: block\ndependencies:\n  deny:\n'
    policy += '    - "git.example.invalid/acme/gitpkg"\n'
    world.env["APM_POLICY_SOURCE"] = str(write(world.isolated.root / "org-policy.yml", policy))
    before = tree_bytes(consumer)

    pending = world.apm(consumer, "approve", "--pending")

    text = output(pending)
    assert tree_bytes(consumer) == before, text  # I5: --pending writes nothing
    assert text.isascii() and not re.search(r"<\w+>", pending.stdout), text
    assert text.count("approving cannot lift it") == 1, text
    cause = r"\S*gitpkg: denied by org policy \([^)]*\); approving cannot lift it: ask its owner"
    assert len(re.findall(cause, text)) == 1, text
    run = re.search(r"run '(apm approve [^']+)' to pin", text)
    assert run and "gitpkg" not in run.group(1) and "otherpkg" in run.group(1), text
    argv = shlex.split(run.group(1))
    assert world.apm(consumer, *argv[1:]).returncode == 0
    allow = load_yaml(consumer / "apm.yml")["executables"]["allow"]
    assert [k.rsplit("/", 1)[-1] for k in allow] == ["otherpkg"], allow
