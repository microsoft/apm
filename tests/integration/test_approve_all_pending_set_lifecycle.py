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
import re
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._marketplace_pack_kit import (
    MarketplacePackWorld,
    output,
    tree_bytes,
    write,
)
from tests.integration.test_local_bundle_hooks_lifecycle import (
    _assert_lock_matches_disk,
    _hook_entries,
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

    approved = world.apm(consumer, "approve", "--all")

    text = output(approved)
    assert approved.returncode == 0, text
    assert text.count("[+] Approved local bundle 'hookpkg': hooks") == 1, text
    assert load_yaml(consumer / "apm.yml")["executables"] == {"allow": {key: {"hooks": True}}}
    pending = output(world.apm(consumer, "approve", "--pending"))
    assert "All packages with executables are approved." in pending, pending
    world.apm(consumer, "install", str(bundle))
    assert _hook_entries(consumer) == {"PreToolUse": ["Bash"]}
    assert _run_hook(world, consumer, "Bash") == "hookpkg\n"
    _assert_lock_matches_disk(world, consumer)
    before = tree_bytes(consumer)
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
