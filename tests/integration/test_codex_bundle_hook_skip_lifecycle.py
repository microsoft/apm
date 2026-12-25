"""APMLifecycle: local bundle Codex hook scripts emit no false skip warning and personal installs never edit shared .codex/hooks.json (#7596).

PROMISE: P-OWN-local-bundle-hook-trust -- Installing a local bundle with
``--target codex`` while the executables gate is off deploys a hook script
referenced from ``hooks/hooks.json`` at bundle root ``scripts/start.sh`` without
printing a false ``Skipped packed bundle path 'scripts/start.sh'`` line (with or
without an existing ``.codex/`` directory), keeps skip warnings for genuinely
skipped paths, parks the bundle when the gate is on, and refuses to edit the
shared ``.codex/hooks.json`` for a personal ``--target codex`` install when the
project's ``apm.yml`` excludes ``codex``.
CELL: OP=install SRC=local-bundle PRIM=hooks SCOPE=project TGT=codex
x {has_codex_dir in (False, True), gate in (off, on_unapproved, on_approved),
project targets exclude vs include codex}.
OWNER: install/local_bundle_paths.py, install/local_bundle_hooks.py,
install/overlay_withhold.py.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-local-bundle-hook-trust", "P-INV-I2", "P-INV-I7"),
]

_SHARED_HOOKS_MSG = (
    "Not writing your codex hooks: .codex/hooks.json is a shared settings file "
    "APM never edits for one developer"
)
_SCRIPT_BODY = "#!/bin/sh\necho started\n"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_bundle(root: Path, slug: str = "codex-hook-bundle") -> Path:
    bundle = root / slug
    (bundle / ".claude-plugin").mkdir(parents=True)
    pj = json.dumps({"name": slug, "version": "1.0.0", "description": "hook bundle"})
    (bundle / ".claude-plugin" / "plugin.json").write_text(pj, encoding="utf-8")
    (bundle / "plugin.json").write_text(pj, encoding="utf-8")
    (bundle / "hooks").mkdir()
    (bundle / "hooks" / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "SessionStart": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "bash ${CLAUDE_PLUGIN_ROOT}/scripts/start.sh",
                                }
                            ]
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    (bundle / "scripts").mkdir()
    script = bundle / "scripts" / "start.sh"
    script.write_text(_SCRIPT_BODY, encoding="utf-8")
    script.chmod(0o755)
    (bundle / "extra.txt").write_text("unused\n", encoding="utf-8")
    lock = {
        "pack": {
            "format": "claude-plugin",
            "target": "claude",
            "packed_at": "2026-12-23T00:00:00+00:00",
            "bundle_files": {
                ".claude-plugin/plugin.json": _sha256(bundle / ".claude-plugin" / "plugin.json"),
                "plugin.json": _sha256(bundle / "plugin.json"),
                "hooks/hooks.json": _sha256(bundle / "hooks" / "hooks.json"),
                "scripts/start.sh": _sha256(script),
                "extra.txt": _sha256(bundle / "extra.txt"),
            },
            "renderings": {},
        },
        "lockfile_version": "1",
        "apm_version": "1.0.0",
        "dependencies": [],
    }
    (bundle / "apm.lock.yaml").write_text(yaml.safe_dump(lock), encoding="utf-8")
    return bundle


def _make_env(root: Path) -> dict[str, str]:
    home = root / "home"
    apm_home = root / "apm_home"
    home.mkdir(exist_ok=True)
    apm_home.mkdir(exist_ok=True)
    policy = root / "org-policy.yml"
    policy.write_text(
        "name: org\n"
        "version: '1.0'\n"
        "enforcement: block\n"
        "compilation:\n"
        "  target:\n"
        "    allow: [claude, codex]\n",
        encoding="utf-8",
    )
    return {
        "HOME": str(home),
        "APM_HOME": str(apm_home),
        "APM_POLICY_SOURCE": str(policy),
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
    }


def _run(
    apm_binary_path: Path, args: list[str], cwd: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(apm_binary_path), *args],
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )


def _assert_ascii(result: subprocess.CompletedProcess[str]) -> str:
    combined = result.stdout + result.stderr
    assert combined.isascii(), f"non-ASCII output: {combined!r}"
    return combined


@pytest.mark.parametrize("has_codex_dir", [False, True], ids=["without-codex", "with-codex"])
def test_codex_bundle_hook_script_deploys_without_false_skip_warning(
    tmp_path: Path, apm_binary_path: Path, has_codex_dir: bool
) -> None:
    bundle = _make_bundle(tmp_path)
    env = _make_env(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    if has_codex_dir:
        (project / ".codex").mkdir()

    result = _run(apm_binary_path, ["install", "--target", "codex", str(bundle)], project, env)
    text = _assert_ascii(result)

    assert result.returncode == 0, text
    hooks_json = project / ".codex" / "hooks.json"
    deployed_script = project / ".codex" / "hooks" / "codex-hook-bundle" / "scripts" / "start.sh"
    assert hooks_json.is_file(), text
    assert deployed_script.is_file(), text
    assert deployed_script.read_bytes() == _SCRIPT_BODY.encode("utf-8")
    parsed = json.loads(hooks_json.read_text(encoding="utf-8"))
    cmd = parsed["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    assert "codex-hook-bundle/scripts/start.sh" in cmd, parsed

    assert "-> .codex/" in text, text
    assert "Skipped packed bundle path 'scripts/start.sh'" not in text, text
    assert "Skipped packed bundle path 'extra.txt' for target codex" in text, text

    frozen = _run(apm_binary_path, ["install", "--frozen"], project, env)
    assert frozen.returncode == 0, _assert_ascii(frozen)
    audit = _run(apm_binary_path, ["audit", "--ci"], project, env)
    assert audit.returncode == 0, _assert_ascii(audit)


def test_codex_bundle_hook_parks_when_gate_is_on(tmp_path: Path, apm_binary_path: Path) -> None:
    bundle = _make_bundle(tmp_path)
    env = _make_env(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    (project / "apm.yml").write_text(
        "name: proj\nversion: 1.0.0\ntargets:\n  - codex\n"
        "dependencies:\n  apm: []\n  mcp: []\nexecutables:\n  allow: {}\n",
        encoding="utf-8",
    )

    result = _run(apm_binary_path, ["install", "--target", "codex", str(bundle)], project, env)
    text = _assert_ascii(result)

    assert result.returncode == 0, text
    assert "Skipped 1 bundle hook file(s)" in text, text
    assert not (project / ".codex" / "hooks.json").exists()


@pytest.mark.parametrize(
    "mode",
    ["gate_off", "gate_on_unapproved", "gate_on_approved"],
)
def test_personal_codex_bundle_install_never_edits_shared_hooks_json(
    tmp_path: Path, apm_binary_path: Path, mode: str
) -> None:
    bundle = _make_bundle(tmp_path)
    env = _make_env(tmp_path)
    project = tmp_path / "project"
    (project / ".codex").mkdir(parents=True)
    hooks_json = project / ".codex" / "hooks.json"
    original_bytes = b'{"hooks":{}}\n'
    hooks_json.write_bytes(original_bytes)

    exec_block = "" if mode == "gate_off" else "executables:\n  allow: {}\n"
    (project / "apm.yml").write_text(
        "name: proj\nversion: 1.0.0\ntargets:\n  - claude\n"
        f"dependencies:\n  apm: []\n  mcp: []\n{exec_block}",
        encoding="utf-8",
    )

    if mode == "gate_on_approved":
        # Obtain the exact bundle approval key from a sibling project declaring codex,
        # then grant it directly in apm.yml so we test personal withholding even with
        # an active approval.
        probe = tmp_path / "probe"
        probe.mkdir()
        (probe / "apm.yml").write_text(
            "name: probe\nversion: 1.0.0\ntargets:\n  - codex\n"
            "dependencies:\n  apm: []\n  mcp: []\nexecutables:\n  allow: {}\n",
            encoding="utf-8",
        )
        parked = _run(apm_binary_path, ["install", "--target", "codex", str(bundle)], probe, env)
        match = re.search(r"apm approve '([^']+)'", parked.stdout + parked.stderr)
        assert match is not None, parked.stdout + parked.stderr
        (project / "apm.yml").write_text(
            "name: proj\nversion: 1.0.0\ntargets:\n  - claude\n"
            "dependencies:\n  apm: []\n  mcp: []\n"
            "executables:\n  allow:\n"
            f'    "{match.group(1)}":\n      hooks: true\n',
            encoding="utf-8",
        )

    result = _run(apm_binary_path, ["install", "--target", "codex", str(bundle)], project, env)
    text = _assert_ascii(result)

    assert result.returncode == 0, text
    assert hooks_json.read_bytes() == original_bytes, hooks_json.read_text(encoding="utf-8")
    assert _SHARED_HOOKS_MSG in text, text
    assert not (project / "apm.lock.yaml").exists()

    frozen = _run(apm_binary_path, ["install", "--frozen"], project, env)
    assert frozen.returncode == 0, _assert_ascii(frozen)
    audit = _run(apm_binary_path, ["audit", "--ci"], project, env)
    assert audit.returncode == 0, _assert_ascii(audit)


def test_personal_codex_hooks_only_bundle_does_not_create_missing_codex_dir(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    bundle = _make_bundle(tmp_path)
    env = _make_env(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    (project / "apm.yml").write_text(
        "name: proj\nversion: 1.0.0\ntargets:\n  - claude\ndependencies:\n  apm: []\n  mcp: []\n",
        encoding="utf-8",
    )

    result = _run(apm_binary_path, ["install", "--target", "codex", str(bundle)], project, env)
    text = _assert_ascii(result)

    assert result.returncode == 0, text
    assert _SHARED_HOOKS_MSG in text, text
    assert not (project / ".codex").exists()


def test_declared_codex_target_still_deploys_bundle_hook(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    bundle = _make_bundle(tmp_path)
    env = _make_env(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    (project / "apm.yml").write_text(
        "name: proj\nversion: 1.0.0\ntargets:\n  - claude\n  - codex\n"
        "dependencies:\n  apm: []\n  mcp: []\n",
        encoding="utf-8",
    )

    result = _run(apm_binary_path, ["install", "--target", "codex", str(bundle)], project, env)
    text = _assert_ascii(result)

    assert result.returncode == 0, text
    assert (project / ".codex" / "hooks.json").is_file(), text
    assert (project / ".codex" / "hooks" / "codex-hook-bundle" / "scripts" / "start.sh").is_file()
    assert "Skipped packed bundle path 'scripts/start.sh'" not in text, text
    assert "Skipped packed bundle path 'extra.txt' for target codex" in text, text
