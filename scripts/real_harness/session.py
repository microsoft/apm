"""One fresh harness session in the current folder, reporting what it loaded (J29, #5749).

Run by journey J29 (``rh-session`` on ``PATH``) after each install, update and
rollback step. It starts the real pinned harness once in the journey's
project and home and prints, one fact per line:

* ``[i] listed <plugin> <version>``: Claude's ``init`` event lists the plugin.
  A listing alone is not a load: a new home lists a declared plugin whose
  skill and hook it never loaded;
* ``[i] loaded <plugin> <version>``: listed, its skill listed by the session
  and its SessionStart hook fired (Claude); the hook fired (Copilot);
* ``[i] marker <bytes>``: what the plugin's SessionStart hook wrote, so the
  bytes of the release that actually ran are named;
* ``[i] skill content <skill> sha256:<hex>``: the digest of the skill file at
  the plugin path the session loaded (Claude), separate from the skill list;
* ``[!] <plugin> not loaded`` when the session did not load it.

No model is reached: Claude talks to a closed local port. Copilot needs a real
token to start a session; without ``COPILOT_GITHUB_TOKEN`` it prints
``[!] BLOCKED`` and exits 3, never 0, so a journey can never read it as loaded.
Proxy variables of the journey world are dropped for the harness child: the
world proxy serves the twins, not the harness.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BLOCKED_EXIT = 3
# The Copilot token under a name the lifecycle world does not strip and APM never
# reads (probe.py run_j29 sets it); only the Copilot child gets it back.
TOKEN_ENV = "RH_SESSION_COPILOT_TOKEN"  # noqa: S105 -- a variable name, not a secret
MARKER_ENV = "RH_J29_MARKER"
# The folder of the pinned harness CLI. Required: a lifecycle world puts stub
# harness executables first on PATH, so PATH would find a shim, not the harness.
BIN_ENV = "RH_HARNESS_BIN"
_DEAD_ANTHROPIC = "http://127.0.0.1:9"
_DUMMY_KEY = "sk-ant-api03-" + "x" * 80 + "RHPROBE0000000000000"
_PROXY = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
SESSION_SECONDS = 60


def _env(marker: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _PROXY and k != TOKEN_ENV}
    env[MARKER_ENV] = str(marker)
    return env


def _merge_json(path: Path, update) -> None:
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    update(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


# Per-user roots a fresh home must not inherit from the journey world.
_HOME_ROOTS = ("CLAUDE_CONFIG_DIR", "COPILOT_HOME", "APM_HOME")


def _teammate_install(home: Path, cwd: Path, harness: str) -> int:
    """``apm install --frozen`` under *home*, through the shipped command (#6295).

    The journey world's proxy stays: it serves the twins APM resolves.
    """
    from tests.utils.apm_launcher import apm_command

    env = {k: v for k, v in os.environ.items() if k not in _HOME_ROOTS and k != TOKEN_ENV}
    env["HOME"] = str(home)
    if harness == "claude":
        _seed_claude(home, cwd)
    else:
        _seed_copilot(home, cwd)
    proc = subprocess.run(  # noqa: S603 -- the shipped apm command, fixed argv
        [*apm_command(), "install", "--frozen"],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    print(f"[i] teammate apm install --frozen exit {proc.returncode}")
    for line in (proc.stdout + proc.stderr).splitlines():
        print(f"    {line}")
    return proc.returncode


def harness_binary(harness: str, env: dict[str, str]) -> Path:
    """The pinned *harness* CLI in ``RH_HARNESS_BIN``; never a ``PATH`` lookup."""
    folder = env.get(BIN_ENV)
    if not folder:
        raise SystemExit(f"[x] {BIN_ENV} is not set: name the pinned harness CLI folder")
    binary = Path(folder) / harness
    if not (binary.is_file() and os.access(binary, os.X_OK)):
        raise SystemExit(f"[x] no pinned {harness} CLI at {binary}")
    return binary


def _claude_config(env: dict[str, str], home: Path) -> Path:
    """Where Claude Code keeps ``.claude.json``: ``CLAUDE_CONFIG_DIR`` or HOME."""
    return Path(env["CLAUDE_CONFIG_DIR"]) if env.get("CLAUDE_CONFIG_DIR") else home


def _seed_claude(home: Path, cwd: Path) -> None:
    def update(data: dict) -> None:
        data["hasCompletedOnboarding"] = True
        data.setdefault("customApiKeyResponses", {"approved": [], "rejected": []})
        data["customApiKeyResponses"].setdefault("approved", []).append(_DUMMY_KEY[-20:])
        project = data.setdefault("projects", {}).setdefault(str(cwd), {})
        project.update(hasTrustDialogAccepted=True, hasCompletedProjectOnboarding=True)

    _merge_json(home / ".claude.json", update)


def _seed_copilot(home: Path, cwd: Path) -> None:
    def update(data: dict) -> None:
        trusted = data.setdefault("trustedFolders", [])
        if str(cwd) not in trusted:
            trusted.append(str(cwd))
        data["banner"] = "never"

    _merge_json(home / ".copilot" / "config.json", update)


def _claude(env: dict[str, str], cwd: Path, marker: Path) -> tuple[dict | None, str]:
    env.update(
        ANTHROPIC_API_KEY=_DUMMY_KEY,
        ANTHROPIC_BASE_URL=_DEAD_ANTHROPIC,
        DISABLE_AUTOUPDATER="1",
        DISABLE_TELEMETRY="1",
        DISABLE_ERROR_REPORTING="1",
    )
    claude = str(harness_binary("claude", env))
    argv = [claude, "-p", "Reply OK", "--output-format", "stream-json", "--verbose"]
    with tempfile.TemporaryFile("w+", encoding="utf-8") as sink:
        proc = subprocess.Popen(  # noqa: S603 -- fixed argv, pinned harness
            [*argv, "--max-turns", "1"], cwd=cwd, env=env, stdout=sink, stderr=sink
        )
        init, seen, started = None, 0.0, time.monotonic()
        while proc.poll() is None and time.monotonic() - started < SESSION_SECONDS:
            if init is None:
                sink.seek(0)
                for line in sink.read().splitlines():
                    if '"subtype":"init"' in line:
                        init, seen = json.loads(line), time.monotonic()
                        break
            elif (
                marker.is_file() and marker.read_text(encoding="utf-8").strip()
            ) or time.monotonic() - seen > 10:
                break
            time.sleep(0.5)
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        sink.seek(0)
        output = sink.read()
    return init, output


def _report_claude(init: dict, plugin: str, cwd: Path) -> list[str]:
    lines = []
    for entry in init.get("plugins") or []:
        if entry.get("name") != plugin:
            continue
        lines.append(f"[i] listed {plugin} {entry.get('version')}")
        path = Path(str(entry.get("path")))
        if path.resolve().is_relative_to(cwd.resolve()):
            lines.append(f"[i] {plugin} listed from this folder")
        else:
            lines.append(f"[!] {plugin} listed from outside this folder: {path}")
        skills = path / "skills"
        for skill in sorted(skills.glob("*/SKILL.md")):
            digest = hashlib.sha256(skill.read_bytes()).hexdigest()[:16]
            lines.append(f"[i] skill content {skill.parent.name} sha256:{digest}")
    lines.extend(
        f"[i] skill {name}" for name in init.get("skills") or [] if name.startswith(plugin)
    )
    return lines


def _verdict(lines: list[str], plugin: str, harness: str) -> list[str]:
    """``[i] loaded`` only when every load signal of *harness* is present."""
    fired = any(line.startswith("[i] marker ") for line in lines)
    if harness == "copilot":
        return [f"[i] loaded {plugin}"] if fired else [f"[!] {plugin} not loaded"]
    listed = [line for line in lines if line.startswith(f"[i] listed {plugin} ")]
    skill = any(line.startswith(f"[i] skill {plugin}:") for line in lines)
    if listed and skill and fired:
        return [listed[0].replace("[i] listed", "[i] loaded", 1)]
    return [f"[!] {plugin} not loaded"]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--harness", choices=("claude", "copilot"), required=True)
    parser.add_argument("--plugin")
    parser.add_argument(
        "--fresh-home",
        action="store_true",
        help="run the harness under a new, empty home (a teammate's machine), trusting this folder",
    )
    parser.add_argument(
        "--install-frozen",
        action="store_true",
        help="with --fresh-home: run 'apm install --frozen' in that home first (the teammate)",
    )
    parser.add_argument(
        "--seed-only",
        action="store_true",
        help="only trust this folder in the harness, as a user accepting its trust prompt",
    )
    args = parser.parse_args(argv)
    cwd = Path.cwd()
    home = Path(os.environ["HOME"])
    if args.seed_only:
        if args.harness == "claude":
            _seed_claude(_claude_config(dict(os.environ), home), cwd)
        else:
            _seed_copilot(home, cwd)
        print(f"[i] {args.harness} trusts {cwd.name}")
        return 0
    if not args.plugin:
        parser.error("--plugin is required unless --seed-only")
    with tempfile.TemporaryDirectory() as scratch:
        marker = Path(scratch) / "marker.txt"
        env = _env(marker)
        if args.fresh_home:
            home = Path(scratch) / "home"
            home.mkdir()
            env["HOME"] = str(home)
            for name in _HOME_ROOTS:
                env.pop(name, None)
            if args.install_frozen and _teammate_install(home, cwd, args.harness) != 0:
                return 1
        if args.harness == "claude":
            _seed_claude(_claude_config(env, home), cwd)
            init, output = _claude(env, cwd, marker)
            if init is None:
                print("[x] the Claude session emitted no init event")
                for line in output.splitlines()[-15:]:
                    print(f"    {line[:200]}")
                return 1
            print(f"[i] session claude {init.get('claude_code_version')}")
            lines = _report_claude(init, args.plugin, cwd)
        else:
            token = os.environ.get(TOKEN_ENV) or env.get("COPILOT_GITHUB_TOKEN")
            if not token:
                print("[!] BLOCKED: no COPILOT_GITHUB_TOKEN for a Copilot session")
                return BLOCKED_EXIT
            _seed_copilot(home, cwd)
            env.update(COPILOT_AUTO_UPDATE="false", COPILOT_ALLOW_ALL="true")
            env["COPILOT_GITHUB_TOKEN"] = token
            copilot = str(harness_binary("copilot", env))
            argv = [copilot, "-p", "Reply OK", "--allow-all-tools", "--no-color"]
            proc = subprocess.run(  # noqa: S603 -- fixed argv, pinned harness
                argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=180, check=False
            )
            print(f"[i] session copilot exit {proc.returncode}")
            lines = []
        markers = marker.read_text(encoding="utf-8").split() if marker.is_file() else []
        lines.extend(f"[i] marker {value}" for value in dict.fromkeys(markers))
        lines.extend(_verdict(lines, args.plugin, args.harness))
        for line in lines:
            print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
