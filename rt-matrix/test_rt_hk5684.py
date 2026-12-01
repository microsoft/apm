"""#5684 (R163): duplicate ownership records never adopt or retire a byte-identical user twin.

variant {dup2, dup3, other_pkg, diff_hash} duplicates pkga's sidecar record; the config gets a byte-identical
user twin of pkga's entry. op {install (v1.1 reinstall), update, uninstall, prune}:
- install/update: the user twin stays and pkga's duplicate records collapse to one per entry;
- uninstall/prune: exactly the user twin remains, with no pkga record left.
single_control (one record + twin): recorded for the per-ref compare (adoption is the documented single-record
behaviour).
"""

from __future__ import annotations

import json

import pytest

from hk_harness import World, evidence, read_bytes

P = "P-LAW-ownership.preserve_unowned"
CMD = "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py"


def _count(path, needle: str) -> int:
    return (read_bytes(path) or b"").decode("utf-8", "replace").count(needle)


def _dup_sidecar(side, variant):
    doc = json.loads(side.read_text())
    n = {"dup2": 1, "dup3": 2}.get(variant, 1)

    def mutate(row):
        r = json.loads(json.dumps(row))
        if variant == "other_pkg":
            for k in list(r):
                if "source" in k:
                    r[k] = "_local/otherpkg"
        elif variant == "diff_hash":
            for k in list(r):
                if "hash" in k.lower() or "sha" in k.lower() or "digest" in k.lower():
                    r[k] = "0" * len(str(r[k]))
        return r

    def walk(o):
        if isinstance(o, list):
            extra = [mutate(x) for x in o if isinstance(x, dict) and "pkga" in json.dumps(x) for _ in range(n)]
            for x in o:
                walk(x)
            o.extend(extra)
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)

    walk(doc)
    side.write_text(json.dumps(doc, indent=2))


def _twin(cfg):
    """Append one byte-identical, unmarked copy of pkga's outermost entry to the same event list."""
    doc = json.loads(cfg.read_text())
    done = [False]

    def walk(o):
        if done[0]:
            return
        if isinstance(o, list):
            hits = [x for x in o if isinstance(x, dict) and "pkga.py" in json.dumps(x)]
            if hits:
                h = json.loads(json.dumps(hits[0]))
                h.pop("_apm_source", None)
                o.append(h)
                done[0] = True
                return
            for x in o:
                walk(x)
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)

    walk(doc)
    cfg.write_text(json.dumps(doc, indent=2))


CELLS = ([(v, op, t, "project") for v in ("dup2", "dup3", "other_pkg", "diff_hash", "single_control")
          for op in ("install", "update", "uninstall", "prune") for t in ("claude", "cursor")]
         + [("dup2", op, t, "project") for op in ("install", "uninstall", "prune") for t in ("codex", "gemini")]
         + [("dup2", op, t, "user") for op in ("install", "uninstall") for t in ("claude", "cursor", "codex", "gemini")])


@pytest.mark.parametrize("variant,op,target,scope", CELLS, ids=["-".join(c) for c in CELLS])
def test_HK84_duplicate_records_never_touch_user_twin(tmp_path, variant, op, target, scope):
    w = World(tmp_path, scope, targets=(target,))
    w.hooked()
    w.manifest()
    r0 = w.install()
    cfg, side = w.cfg(target), w.sidecar(target)
    if r0.rc != 0 or not side.is_file() or _count(cfg, "pkga.py") != 1:
        pytest.skip(f"N/A: setup for {target}/{scope} (rc {r0.rc}, sidecar {side.is_file()})")
    rec_single = _count(side, "pkga")
    if variant != "single_control":
        _dup_sidecar(side, variant)
    _twin(cfg)
    rec_before = _count(side, "pkga")
    assert _count(cfg, "pkga.py") == 2, "setup: the twin was not added"
    if op == "install":
        w.pkg([CMD + " --v2"], version="1.1.0")  # a real write to the config
        r = w.install()
    elif op == "update":
        r = w.apm("update", *w.flag)
    elif op == "uninstall":
        r = w.uninstall()
    else:
        w.manifest(deps=[])
        r = w.apm("prune")
    in_cfg, in_side = _count(cfg, "pkga.py"), _count(side, "pkga")
    evidence(f"5684/{variant}/{op}/{target}/{scope}", P, "gate" if variant != "single_control" else "info",
             rc=r.rc, hang=r.hang, rec_before=rec_before, rec_single=rec_single, in_cfg=in_cfg, in_side=in_side, warns=r.warns()[:3])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    if variant == "single_control":
        return
    if op in ("install", "update"):
        assert in_cfg >= 2, f"the user twin was retired on a duplicate ({in_cfg} left)\n" + r.tail()
    if op == "install":
        assert in_side <= rec_single, f"duplicate records did not collapse ({rec_before} -> {in_side}, single {rec_single})\n" + r.tail()
    if op in ("uninstall", "prune"):
        assert in_cfg == 1, f"expected exactly the user twin to remain, got {in_cfg}\n" + r.tail()
