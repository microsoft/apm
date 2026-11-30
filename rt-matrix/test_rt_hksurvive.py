"""User-edited hook config survives every path (claude settings.json, project scope).

Promises: P-LAW-ownership.preserve_unowned (gate: every user key and user hook entry kept with equal
value), P-LAW-transaction.failed_command_preserves_state (gate: a failed or refused command leaves
the bytes identical), P-LAW-idempotency.byte_stable (info: after the APM entry is gone, bytes equal
the pre-install bytes). A file APM cannot parse must never be overwritten (gate).
"""

from __future__ import annotations

import json

import pytest

from hk_harness import World, evidence

USER_HOOK = {"matcher": "Write", "hooks": [{"type": "command", "command": "echo user-own"}]}
BASE = {"model": "x", "permissions": {"allow": ["Bash(ls)"]}}


def _variants() -> dict[str, bytes]:
    j = lambda o, **kw: json.dumps(o, **kw).encode()  # noqa: E731
    return {
        "keys": j(BASE, indent=2) + b"\n",
        "userhook": j({**BASE, "hooks": {"PreToolUse": [USER_HOOK]}}, indent=2) + b"\n",
        "crlf": j(BASE, indent=2).replace(b"\n", b"\r\n") + b"\r\n",
        "tabs": j(BASE, indent="\t") + b"\n",
        "unicode": json.dumps({**BASE, "note": "h\u00e9llo \u2713"}, indent=2, ensure_ascii=False).encode() + b"\n",
        "bom": b"\xef\xbb\xbf" + j(BASE, indent=2) + b"\n",
        "nonl": j(BASE, indent=2),
        "order": j({"zeta": 1, "hooks": {}, "alpha": 2}, indent=2) + b"\n",
        "useronly": j({"theme": "dark"}) + b"\n",
        "malformed": b'{"theme": "dark",}\n',
    }


VARIANTS = _variants()
PATHS = ("install", "reinstall", "drop_hooks", "uninstall", "failed_install", "refused_uninstall")


def _parse(b: bytes):
    try:
        return json.loads(b.decode("utf-8-sig"))
    except ValueError:
        return None


def _user_semantics_kept(orig: dict, after: dict | None) -> list[str]:
    if after is None:
        return ["file unparseable after the run"]
    lost = [k for k, v in orig.items() if k != "hooks" and after.get(k) != v]
    for ev, entries in (orig.get("hooks") or {}).items():
        for e in entries:
            if e not in (after.get("hooks") or {}).get(ev, []):
                lost.append(f"user hook {ev}:{e['matcher']}")
    return lost


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_HKUS_user_file_survives(tmp_path, variant, path):
    w = World(tmp_path, "project")
    w.hooked()
    w.manifest()
    cfg = w.cfg()
    orig = VARIANTS[variant]
    cfg.write_bytes(orig)
    steps = []
    if path in ("install", "reinstall", "drop_hooks", "uninstall"):
        steps.append(w.install())
    if path == "reinstall":
        w.pkg(["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py --v2"], version="1.1.0")
        steps.append(w.install())
    elif path == "drop_hooks":
        w.pkg(None, version="1.1.0")
        steps.append(w.install())
    elif path == "uninstall":
        steps.append(w.uninstall())
    elif path == "failed_install":
        w.manifest([str(w.pkgdir), str(w.iso.package_root / "missing-pkg")])
        steps.append(w.install())
    elif path == "refused_uninstall":
        steps.append(w.apm("uninstall", str(w.iso.package_root / "never-installed")))
    after = cfg.read_bytes() if cfg.is_file() else None
    po, pa = _parse(orig), (_parse(after) if after is not None else None)
    lost = _user_semantics_kept(po, pa) if po is not None else []
    gone = path in ("drop_hooks", "uninstall", "failed_install", "refused_uninstall")
    must_be_identical = path in ("failed_install", "refused_uninstall") or po is None
    evidence(f"survive/{variant}/{path}", "P-LAW-ownership.preserve_unowned",
             "gate", rcs=[s.rc for s in steps], hang=any(s.hang for s in steps), lost=lost,
             identical=after == orig, apm_left=after is not None and b"pkga.py" in after,
             strict_roundtrip_info=gone and after == orig)
    assert not any(s.hang for s in steps), steps[-1].tail()
    if must_be_identical:
        assert after == orig, f"bytes changed on {path} ({'unparseable' if po is None else 'failed'})\n" \
                              f"before={orig[:120]!r}\nafter={(after or b'')[:120]!r}\n" + steps[-1].tail()
    else:
        assert not lost, f"user content lost: {lost}\n" + steps[-1].tail()
