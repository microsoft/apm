"""One fresh harness session in the current folder, reporting what it loaded (J29, #5749).

Run by journey J29 (``rh-session`` on ``PATH``) after each install, update and
rollback step. It starts the real pinned harness once in the journey's
project and home and prints, one fact per line:

* ``[i] loaded <plugin> <version>``: Claude's ``init`` event lists the plugin
  (a session fact, not a configured listing);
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
MARKER_ENV = "RH_J29_MARKER"
_DEAD_ANTHROPIC = "http://127.0.0.1:9"
_DUMMY_KEY = "sk-ant-api03-" + "x" * 80 + "RHPROBE0000000000000"
_PROXY = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
SESSION_SECONDS = 60


def _env(marker: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _PROXY}
    env[MARKER_ENV] = str(marker)
    return env


def _merge_json(path: Path, update) -> None:
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    update(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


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


def _claude(env: dict[str, str], cwd: Path, marker: Path) -> dict | None:
    env.update(
        ANTHROPIC_API_KEY=_DUMMY_KEY,
        ANTHROPIC_BASE_URL=_DEAD_ANTHROPIC,
        DISABLE_AUTOUPDATER="1",
        DISABLE_TELEMETRY="1",
        DISABLE_ERROR_REPORTING="1",
    )
    argv = ["claude", "-p", "Reply OK", "--output-format", "stream-json", "--verbose"]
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
    return init


def _report_claude(init: dict, plugin: str) -> list[str]:
    lines = []
    for entry in init.get("plugins") or []:
        if entry.get("name") != plugin:
            continue
        lines.append(f"[i] loaded {plugin} {entry.get('version')}")
        skills = Path(str(entry.get("path"))) / "skills"
        for skill in sorted(skills.glob("*/SKILL.md")):
            digest = hashlib.sha256(skill.read_bytes()).hexdigest()[:16]
            lines.append(f"[i] skill content {skill.parent.name} sha256:{digest}")
    lines.extend(
        f"[i] skill {name}" for name in init.get("skills") or [] if name.startswith(plugin)
    )
    return lines


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--harness", choices=("claude", "copilot"), required=True)
    parser.add_argument("--plugin", required=True)
    args = parser.parse_args(argv)
    cwd = Path.cwd()
    home = Path(os.environ["HOME"])
    with tempfile.TemporaryDirectory() as scratch:
        marker = Path(scratch) / "marker.txt"
        env = _env(marker)
        if args.harness == "claude":
            _seed_claude(home, cwd)
            init = _claude(env, cwd, marker)
            if init is None:
                print("[x] the Claude session emitted no init event")
                return 1
            print(f"[i] session claude {init.get('claude_code_version')}")
            lines = _report_claude(init, args.plugin)
        else:
            if not env.get("COPILOT_GITHUB_TOKEN"):
                print("[!] BLOCKED: no COPILOT_GITHUB_TOKEN for a Copilot session")
                return BLOCKED_EXIT
            _seed_copilot(home, cwd)
            env.update(COPILOT_AUTO_UPDATE="false", COPILOT_ALLOW_ALL="true")
            argv = ["copilot", "-p", "Reply OK", "--allow-all-tools", "--no-color"]
            proc = subprocess.run(  # noqa: S603 -- fixed argv, pinned harness
                argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=180, check=False
            )
            print(f"[i] session copilot exit {proc.returncode}")
            lines = []
        markers = marker.read_text(encoding="utf-8").split() if marker.is_file() else []
        lines.extend(f"[i] marker {value}" for value in dict.fromkeys(markers))
        if not any(line.startswith(("[i] loaded", "[i] marker")) for line in lines):
            lines.append(f"[!] {args.plugin} not loaded")
        for line in lines:
            print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
