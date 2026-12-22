"""#5749 (journey J29): a real harness follows a plugin from v1 to v2 and back.

A disposable upstream (a local bare repository behind an ``https://`` URL the
sandbox HOME's gitconfig rewrites, so nothing leaves the machine) carries two
annotated releases, v1.0.0 and v1.1.0, with distinct marker bytes: the
SessionStart hook appends ``RH_UP_V1`` or ``RH_UP_V2`` to the marker file and
the skill description names the same marker. The consumer pins v1.0.0 by
commit SHA, as J07 does. After each step a fresh session reports what it
loaded; exit 0 alone is never read as loaded (an install can park, #4994).

Rows, all at project scope (user-scope rollback is a named limit until #6330
keeps the previous global state):

* ``v1``: ``apm install`` -> the session loads v1 and not v2.
* ``v2``: ``apm update --yes`` -> the session loads v2 and not v1.
* ``clone``: a teammate's clone of the v2 commit at another absolute path, with
  the same ``origin`` and a fresh HOME, ``apm install`` -> its first session
  loads v2 (the project marketplace name derives from the origin remote and the
  committed lock, never the checkout path).
* ``fork`` and ``fork-warm``: the same, but ``origin`` names another repository
  (a fork or mirror): evidence of how the first and a later session load.
* ``edit``: the user edits the deployed skill's description -> the skill
  names a session reports are unchanged, and its content carries the edit
  (checked apart from the names).
* ``rollback-frozen``: the previous ``apm.yml`` and ``apm.lock.yaml`` are
  restored from git; ``apm install`` (frozen, because CI is set) refuses and
  writes nothing.
* ``rollback``: the user follows the printed hint and moves the edited file
  aside, then ``apm install --no-frozen`` -> the session loads v1 and not v2,
  the moved-aside edit and unrelated files keep their bytes.

Shared-home rows (#6431, Claude only: Claude Code keeps one per-home
``known_marketplaces.json`` entry per name and rewrites it to the checkout that
last started a session). Every checkout below shares one HOME, ``home-shared``,
never the J29 HOME:

* ``shared-different``: a second checkout of the v1 commit; ``apm install``
  prints one ``[!]`` naming the first checkout; a session inside it loads its
  own v1 plugin files and skills but runs the first checkout's v2 hook (hooks
  resolve through the per-HOME entry, the last session wins; record 7763696654).
* ``shared-first``: a session back in the first checkout loads its own v2 files
  and runs the second checkout's v1 hook.
* ``shared-by-name-outside`` and ``shared-by-name-subdir``: a user-scope enable
  used from a folder outside every checkout, and from a subdirectory of the
  second checkout, loads the copy of the checkout that last ran a session
  (the first checkout's v2).
* ``shared-identical``: a third checkout of the v2 commit; ``apm install``
  prints one ``[i]`` (same plugin bytes) and no ``[!]``; its session loads v2.
* ``shared-remedy``: the printed remedy (``claude plugin marketplace remove``),
  ``apm install`` and a session in the second checkout; a user-scope enable from
  outside then loads the second checkout's v1.

The ``v1`` row is the single-checkout control: its install names no other
checkout (``apm_reports``).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

try:
    from . import probe
except ImportError:  # run as a script: scripts/real_harness is on sys.path
    import probe  # type: ignore[no-redef]

UP_PLUGIN = "rh-up"
UP_SKILL = "rh-up-skill"
UP_URL = "https://git.rh-probe.invalid/rh/up.git"
MARKERS = {"v1": "RH_UP_V1", "v2": "RH_UP_V2"}
VERSIONS = {"v1": "1.0.0", "v2": "1.1.0"}
EDIT = "RH_LOCAL_EDIT"
STEPS = ("v1", "v2", "clone", "fork", "fork-warm", "edit", "rollback-frozen", "rollback")
# The origin each clone declares: the team's own remote, or another repository.
CLONES = {"clone": probe.ORIGIN, "fork": "https://github.com/rh-fork/consumer.git"}
# Every Copilot session must answer with REPLY_WORD: a hook marker alone shows the
# session started, not that it authenticated (unauthenticated_session in probe.py).
REPLY_WORD = "RH_UP_OK"
SESSION_PROMPT = f"Reply with the single word {REPLY_WORD}."
# Copilot reports no skill content outside a session; its `skill list` is configured
# state, never proof of a load, so the edit's content comes from the model's reply.
EDIT_PROMPT = (
    f"Reply with the word {REPLY_WORD}, then the exact description of the skill {UP_SKILL},"
    " and nothing else."
)
# The one row with no harness session, so no model reply to prove.
NO_SESSION_STEPS = ("rollback-frozen",)
# #6431: Claude-only rows, two or three checkouts of one project under one HOME.
SHARED_STEPS = (
    "shared-different",
    "shared-first",
    "shared-by-name-outside",
    "shared-by-name-subdir",
    "shared-identical",
    "shared-remedy",
)
STEPS = (*STEPS, *SHARED_STEPS)
# The two ways apm names another checkout's entry (native_plugins/claude_marketplaces
# shared_marketplace_report): different plugin bytes ([!]) or the same ([i]).
SHARED_WARN = "another checkout of this project with different plugins"
SHARED_INFO = "another checkout of this project with the same plugins"
# The [!] says where hooks run (#6755, record 7763696654): files and skills load
# from this checkout, hooks from the last-session checkout.
SHARED_HOOKS = "but run plugin hooks from "


def _digest(root: Path, skip: tuple[str, ...] = (".git",)) -> dict[str, str]:
    if not root.is_dir():
        return {}
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file() and not set(p.relative_to(root).parts) & set(skip)
    }


def loaded_version(markers: list[str]) -> str | None:
    """Which release a session's hook marker proves, or None when it is not exactly one."""
    seen = {step for step, marker in MARKERS.items() if marker in markers}
    return seen.pop() if len(seen) == 1 else None


def paths_outside(seen: dict) -> list[str] | None:
    """Plugin roots a session reports other than this checkout's own deployed plugin dir.

    Claude reports where it loaded each plugin from (init ``plugins[].path``); a
    row is credited only when every reported root resolves to
    ``<cwd>/.agents/plugins/rh-up``, never the original checkout's copy, which
    stays on disk. None when all match; Copilot reports no path, so its rows
    carry no ``paths``.
    """
    if "paths" not in seen:
        return None
    own = os.path.realpath(Path(seen["cwd"]) / ".agents" / "plugins" / UP_PLUGIN)
    paths = [str(p) for p in seen.get("paths") or []]
    other = [p for p in paths if os.path.realpath(p) != own]
    return other if other or not paths else None


def shared_reports(output: str) -> dict[str, int]:
    """How often an install named another checkout's entry, by kind (#6431).

    Whitespace is collapsed first: the console wraps a long line at COLUMNS.
    """
    text = " ".join(output.split())
    return {
        "warn": text.count(SHARED_WARN),
        "info": text.count(SHARED_INFO),
        "hooks": text.count(SHARED_HOOKS),
    }


def split_verdict(own: str, hooks_from: str, seen: dict) -> tuple[str, str]:
    """LOADS when a session in a checkout loads its *own* release's plugin files and
    skills, yet runs the hooks of *hooks_from*, the last-session checkout (#6431).

    Claude Code resolves plugin hooks through the per-HOME marketplace entry (the
    last session wins) and plugin files per checkout (record 7763696654).
    """
    if seen.get("blocked"):
        return "BLOCKED", seen["blocked"]
    if not seen.get("started"):
        return "ERROR", "the session never started, so it proves nothing"
    detail = f"hook={seen.get('hook')}; plugin_versions={seen.get('versions')}"
    if seen.get("versions") != [VERSIONS[own]] or paths_outside(seen) is not None:
        return "PARTIAL", f"plugin files not this checkout's {own}; {detail}"
    if not any(UP_SKILL in skill for skill in seen.get("skills") or ()):
        # VL: files and skills load per checkout; no skill observed proves no load.
        return "PARTIAL", f"no {UP_SKILL} skill observed from this checkout; {detail}"
    if loaded_version(seen.get("hook", [])) != hooks_from:
        return "DOES NOT LOAD", f"hooks not from the last-session checkout ({hooks_from}); {detail}"
    return "LOADS", f"files {own} from this checkout, hooks {hooks_from} from the last session's"


def remedy_session_problem(seen: dict) -> tuple[str, str] | None:
    """The verdict of the post-remedy session in the second checkout, unless it LOADS.

    After the remedy, that checkout's session must load its own v1 files AND run
    its own v1 hook; anything else is the row's verdict, never a later pass.
    """
    verdict, reason = version_verdict("v1", seen)
    if verdict == "LOADS":
        return None
    return verdict, f"the in-checkout session after the remedy: {reason}"


def by_name_verdict(want: str, seen: dict, checkout: Path) -> tuple[str, str]:
    """LOADS only when a name-resolved session loads *want* from *checkout*'s own copy.

    A session outside a checkout (or in a subdirectory) resolves the marketplace
    by name, so its plugin root must be the named checkout's, never its own cwd.
    """
    loaded, why = version_verdict(want, {k: v for k, v in seen.items() if k != "paths"})
    if loaded != "LOADS":
        return loaded, why
    own = os.path.realpath(checkout / ".agents" / "plugins" / UP_PLUGIN)
    paths = [os.path.realpath(str(p)) for p in seen.get("paths") or []]
    if not paths or any(p != own for p in paths):
        return "PARTIAL", f"{MARKERS[want]} loaded from {paths}, expected {own}"
    return "LOADS", f"{MARKERS[want]} from {own}"


def version_verdict(want: str, seen: dict) -> tuple[str, str]:
    """LOADS only when the session proves *want* and shows no trace of the other release."""
    if seen.get("blocked"):
        return "BLOCKED", seen["blocked"]
    if seen.get("auth"):
        return "BLOCKED", f"harness auth failed ({seen['auth']})"
    if not seen.get("started"):
        return "ERROR", "the session never started, so it proves nothing"
    got = loaded_version(seen.get("hook", []))
    other = "v2" if want == "v1" else "v1"
    detail = f"hook={seen.get('hook')}; plugin_versions={seen.get('versions')}"
    if got == want and VERSIONS[other] not in (seen.get("versions") or []):
        outside = paths_outside(seen)
        if outside is not None:
            return "PARTIAL", f"{MARKERS[want]} loaded from outside {seen['cwd']}: {outside}"
        return "LOADS", f"{MARKERS[want]} only; {detail}"
    if got == other:
        return "DOES NOT LOAD", f"loaded {other}, expected {want}; {detail}"
    return "PARTIAL", f"no single release proven; {detail}"


def edit_verdict(seen: dict) -> tuple[str, str]:
    """LOADS only when the session proves v2 loaded AND names and content check out.

    The content check alone is not a load: a model that can read files could
    quote the edited description without the plugin loading (#5749).
    """
    loaded, why = version_verdict("v2", seen)
    if loaded != "LOADS":
        return loaded, f"v2 not proven ({why})"
    names, content = seen.get("names_unchanged"), seen.get("content_edited")
    if names and content:
        return "LOADS", "v2 loaded; skill names unchanged; edited content loaded"
    return "PARTIAL", f"v2 loaded, but names_unchanged={names}, content_edited={content}"


def snapshot(roots: dict[str, Path]) -> dict[str, dict[str, str]]:
    """sha256 per file under each named root (.git skipped)."""
    return {name: _digest(path) for name, path in roots.items()}


def frozen_verdict(
    exit_code: int, output: str, before: dict[str, dict], after: dict[str, dict]
) -> tuple[str, str, list[str]]:
    """REFUSED only for a nonzero --frozen refusal that changed no byte under any root.

    ``before`` and ``after`` are :func:`snapshot` results over the project, the
    cell's HOME (APM_HOME and the harness homes live under it) and every other
    HOME the cell uses; a write anywhere there is not a clean refusal (#5749).
    """
    writes = sorted(
        f"{root}/{path}"
        for root in sorted(set(before) | set(after))
        for path in sorted(set(before.get(root, {})) | set(after.get(root, {})))
        if before.get(root, {}).get(path) != after.get(root, {}).get(path)
    )
    clean = exit_code != 0 and not writes and "--frozen" in output
    return ("REFUSED" if clean else "ERROR"), f"exit {exit_code}; writes={writes[:4]}", writes


class UpgradeCell(probe.Cell):
    """The J29 journey for one harness at project scope; ``execute`` returns one row per step."""

    def __init__(self, out: Path, harness: str, env: str, scope: str) -> None:
        super().__init__(out, harness, env, scope)
        self.agent_plugin = False
        self.upstream = self.root / "upstream"
        self.clones = {name: self.root / "elsewhere" / name / "consumer" for name in CLONES}
        self.clone_homes = {name: self.root / f"home-{name}" for name in CLONES}
        for home in self.clone_homes.values():
            home.mkdir()
        self.rows: list[dict] = []
        self.reports: dict[str, dict[str, int]] = {}
        self.shared = {
            name: self.root / "shared" / name / "consumer"
            for name in ("first", "different", "identical")
        }
        # The shared-home family runs under its own HOME, so the J29 HOME's marketplace
        # entry, plugin state and later rows never see its checkouts (VL, #6744).
        self.shared_home = self.root / "home-shared"
        self.shared_home.mkdir()

    # -- fixture --------------------------------------------------------------

    def release(self, step: str) -> None:
        """Write the plugin tree of one release into the upstream work tree."""
        src = self.upstream / "src"
        for child in src.glob("*"):
            if child.name != ".git":
                shutil.rmtree(child) if child.is_dir() else child.unlink()
        marker = MARKERS[step]
        probe._json(
            src / ".claude-plugin" / "plugin.json",
            {"name": UP_PLUGIN, "version": VERSIONS[step], "description": "upgrade probe"},
        )
        hook = f"echo {marker} >> '{self.hook_marker}'"
        probe._json(
            src / "hooks" / "hooks.json",
            {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": hook}]}]}},
        )
        probe._write(
            src / "skills" / UP_SKILL / "SKILL.md",
            f"---\nname: {UP_SKILL}\ndescription: {marker} skill\n---\n\n{marker}\n",
        )

    def publish(self) -> str:
        """Two annotated releases in a bare repository; returns the v1.0.0 commit SHA."""
        src = self.upstream / "src"
        bare = self.upstream / "up.git"
        self.release("v1")
        self.run("up-init", ["git", "init", "-q", "-b", "main", str(src)], self.root)
        sha = ""
        for step in ("v1", "v2"):
            if step == "v2":
                self.release(step)
            self.run("up-add", ["git", "-C", str(src), "add", "-A"], self.root)
            self.run("up-commit", ["git", "-C", str(src), "commit", "-q", "-m", step], self.root)
            tag = f"v{VERSIONS[step]}"
            self.run("up-tag", ["git", "-C", str(src), "tag", "-a", tag, "-m", tag], self.root)
            if step == "v1":
                sha = self.run("up-sha", ["git", "-C", str(src), "rev-parse", "HEAD"], self.root)
                sha = sha.stdout.strip()
        self.run("up-bare", ["git", "clone", "-q", "--bare", str(src), str(bare)], self.root)
        for home in (self.home, self.shared_home, *self.clone_homes.values()):
            self.run(
                "up-insteadof",
                [
                    "git",
                    "config",
                    "--file",
                    str(home / ".gitconfig"),
                    f"url.file://{bare}.insteadOf",
                    UP_URL,
                ],
                self.root,
            )
        return sha

    # -- steps ----------------------------------------------------------------

    def apm(
        self, label: str, argv: list[str], cwd: Path, home: Path | None = None
    ) -> subprocess.CompletedProcess:
        extra = {"HOME": str(home)} if home else None
        proc = self.run(label, [os.environ.get("APM_BIN", "apm"), *argv], cwd, extra_env=extra)
        self.evidence[f"{label}_exit"] = proc.returncode
        self.evidence[f"{label}_tail"] = probe._tail(proc.stdout + proc.stderr, 2000)
        if "Parked" in proc.stdout + proc.stderr:
            self.evidence[f"{label}_parked"] = True
        return proc

    def commit(self, message: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def skill_file(self, project: Path) -> Path:
        return project / ".agents" / "plugins" / UP_PLUGIN / "skills" / UP_SKILL / "SKILL.md"

    def observe(self, label: str, cwd: Path, home: Path, prompt: str = SESSION_PROMPT) -> dict:
        """A fresh session in *cwd*: its hook markers, plugin versions and skill names."""
        self.hook_marker.unlink(missing_ok=True)
        seen: dict = {"cwd": str(cwd)}
        if self.harness == "claude":
            saved = self.home
            self.home = home
            try:
                output, init = self.claude_session(f"session-{label}", cwd)
            finally:
                self.home = saved
            plugins = [p for p in (init or {}).get("plugins") or [] if p.get("name") == UP_PLUGIN]
            seen.update(
                started=init is not None,
                versions=[p.get("version") for p in plugins],
                paths=[p.get("path") for p in plugins],
                skills=sorted(s for s in (init or {}).get("skills") or [] if UP_SKILL in s),
            )
        else:
            env = {"HOME": str(home), **self.session_env()}
            lists = {}
            for key in ("plugin", "skill"):
                proc = self.run(
                    f"{key}-list-{label}", ["copilot", key, "list"], cwd, extra_env=env, timeout=90
                )
                lists[key] = probe._ANSI.sub("", proc.stdout + proc.stderr)
            seen["versions"] = re.findall(rf"{UP_PLUGIN}@\S+ \(v([0-9.]+)\)", lists["plugin"])
            seen["skills"] = [
                line.strip() for line in lists["skill"].splitlines() if UP_SKILL in line
            ]
            if not os.environ.get("COPILOT_GITHUB_TOKEN"):
                seen["blocked"] = "no COPILOT_GITHUB_TOKEN for copilot -p; listed: " + str(
                    seen["versions"]
                )
            else:
                argv = ["copilot", "-p", prompt, "--allow-all-tools", "--no-color"]
                proc = self.run(f"session-{label}", argv, cwd, extra_env=env, timeout=180)
                output = proc.stdout + proc.stderr
                seen["auth"] = next((m for m in probe._AUTH_BLOCKERS if m in output), None)
                seen["started"] = bool(probe._read(self.hook_marker)) or proc.returncode == 0
                seen["reply"] = probe._tail(output, 1500)
                seen["authenticated"] = not seen["auth"] and REPLY_WORD in output
        seen["hook"] = probe._read(self.hook_marker).split()
        return seen

    def add_row(self, step: str, verdict: str, reason: str, seen: dict | None = None) -> None:
        cell = f"{self.harness}-upgrade-{step}-{self.scope}"
        row = {
            "cell": cell,
            "harness": self.harness,
            "env": f"upgrade-{step}",
            "scope": self.scope,
            "fixture": "claude-plugin-git-releases",
            "harness_version": "",
            "verdict": verdict,
            "reason": reason,
            "loaded": seen or {},
            "signals": self.row_signals(step, seen),
            "apm_reports": self.reports.get(step),
            "evidence": {
                k: v for k, v in self.evidence.items() if k.startswith(step.split("-")[0])
            },
        }
        self.rows.append(row)

    def frozen_roots(self) -> dict[str, Path]:
        """Every root the frozen install could write: the project and each HOME the cell uses."""
        return {
            "project": self.project,
            "home": self.home,
            "home-shared": self.shared_home,
            **{f"home-{name}": home for name, home in self.clone_homes.items()},
        }

    def row_signals(self, step: str, seen: dict | None) -> dict:
        """Copilot session rows carry their authenticated-reply proof for --fail-blocked."""
        if self.harness != "copilot" or step in NO_SESSION_STEPS:
            return {}
        return {"session_authenticated": bool((seen or {}).get("authenticated"))}

    def session_row(self, step: str, want: str, cwd: Path, home: Path) -> dict:
        seen = self.observe(step, cwd, home)
        self.add_row(step, *version_verdict(want, seen), seen)
        return seen

    def execute(self) -> list[dict]:  # type: ignore[override]
        sha = self.publish()
        self.git("init", "-q", "-b", "main")
        self.git("remote", "add", "origin", probe.ORIGIN)
        probe._write(self.project / "NOTES.md", "the user's own notes\n")
        manifest = (
            f"name: consumer\nversion: 1.0.0\ntargets: [{self.harness}]\n"
            f"dependencies:\n  apm:\n    - {UP_URL}#{sha}\n"
        )
        probe._write(self.project / "apm.yml", manifest)
        self.commit("init")
        self.seed_harness()
        if self.apm(
            "v1-install", ["install", "--no-policy", "--no-frozen"], self.project
        ).returncode:
            self.add_row("v1", "ERROR", "apm install exit nonzero")
            return self.finish_rows()
        self.commit("apm install v1")
        self.reports["v1"] = shared_reports(self.evidence.get("v1-install_tail", ""))
        self.session_row("v1", "v1", self.project, self.home)
        if self.apm("v2-update", ["update", "--yes"], self.project).returncode:
            self.add_row("v2", "ERROR", "apm update exit nonzero")
            return self.finish_rows()
        self.evidence["v2-apm_yml"] = probe._read(self.project / "apm.yml")
        self.commit("apm update v2")
        v2 = self.session_row("v2", "v2", self.project, self.home)
        for name in CLONES:
            self.clone_step(name)
        if self.harness == "claude":
            self.shared_steps()
        self.edit_step(v2)
        self.rollback_steps()
        return self.finish_rows()

    def clone_step(self, name: str) -> None:
        clone, home = self.clones[name], self.clone_homes[name]
        self.run(f"{name}-git", ["git", "clone", "-q", str(self.project), str(clone)], self.root)
        self.run(f"{name}-origin", ["git", "remote", "set-url", "origin", CLONES[name]], clone)
        saved = self.home, self.project
        self.home, self.project = home, clone
        try:
            self.seed_harness()
        finally:
            self.home, self.project = saved
        proc = self.apm(f"{name}-install", ["install", "--no-policy"], clone, home=home)
        if proc.returncode:
            self.add_row(name, "ERROR", f"apm install in the {name} exit {proc.returncode}")
            return
        self.session_row(name, "v2", clone, home)
        if name == "fork":
            self.session_row("fork-warm", "v2", clone, home)

    def trust(self, *paths: Path) -> None:
        """Add checkouts to the shared HOME's trusted Claude projects, keeping the others."""
        config = self.home / ".claude.json"
        data = json.loads(probe._read(config) or "{}")
        projects = data.setdefault("projects", {})
        for path in paths:
            projects.setdefault(
                str(path),
                {
                    "hasTrustDialogAccepted": True,
                    "hasCompletedProjectOnboarding": True,
                    "allowedTools": [],
                },
            )
        probe._json(config, data)

    def shared_checkout(self, name: str, ref: str) -> Path | None:
        """Clone the project at *ref* into another folder under the same HOME; apm install."""
        checkout = self.shared[name]
        self.run(
            f"shared-{name}-git",
            ["git", "clone", "-q", str(self.project), str(checkout)],
            self.root,
        )
        self.run(f"shared-{name}-checkout", ["git", "checkout", "-q", ref], checkout)
        (checkout / "src").mkdir(exist_ok=True)
        self.trust(checkout, checkout / "src")
        proc = self.apm(f"shared-{name}-install", ["install", "--no-policy"], checkout)
        self.reports[f"shared-{name}"] = shared_reports(proc.stdout + proc.stderr)
        return None if proc.returncode else checkout

    def enable_by_name(self) -> None:
        """A user-scope enable of the project's plugin, resolved by marketplace name."""
        settings = self.home / ".claude" / "settings.json"
        data = json.loads(probe._read(settings) or "{}")
        market = self.marketplace()
        data.setdefault("enabledPlugins", {})[f"{UP_PLUGIN}@{market}"] = True
        probe._json(settings, data)

    def split_row(self, step: str, own: str, hooks_from: str, checkout: Path) -> None:
        seen = self.observe(step, checkout, self.home)
        self.add_row(step, *split_verdict(own, hooks_from, seen), seen)

    def by_name_row(self, step: str, want: str, cwd: Path, checkout: Path) -> None:
        seen = self.observe(step, cwd, self.home)
        self.add_row(step, *by_name_verdict(want, seen, checkout), seen)

    def apply_remedy(self, checkout: Path) -> str | None:
        """Run the remedy APM prints, rebuilt from this home's marketplace name.

        The unit owner pins the printed text; this cell proves the command
        converges against a real Claude Code. Returns the reason it failed
        (exit or timeout), else None.
        """
        proc = self.run(
            "shared-remedy-remove",
            ["claude", "plugin", "marketplace", "remove", self.marketplace()],
            checkout,
            extra_env={"HOME": str(self.home)},
            timeout=90,
        )
        if proc.returncode == 0:
            return None
        tail = probe._tail(proc.stdout + proc.stderr, 400)
        return f"the printed remedy failed (exit {proc.returncode}): {tail}"

    def shared_steps(self) -> None:
        """#6431: checkouts of one project under one HOME (see the module docstring).

        Runs under ``home-shared`` with its own first checkout, never the J29 HOME.
        """
        saved = self.home
        self.home = self.shared_home
        try:
            self.seed_harness()
            self._shared_steps()
        finally:
            self.home = saved

    def _shared_steps(self) -> None:
        first = self.shared_checkout("first", "HEAD")
        if first is None:
            self.add_row("shared-first", "ERROR", "apm install in the first checkout failed")
            return
        self.observe("shared-first-start", first, self.home)
        different = self.shared_checkout("different", "HEAD~1")
        if different is None:
            self.add_row("shared-different", "ERROR", "apm install in the second checkout failed")
            return
        self.split_row("shared-different", "v1", "v2", different)
        self.split_row("shared-first", "v2", "v1", first)
        self.enable_by_name()
        outside = self.root / "outside"
        outside.mkdir(exist_ok=True)
        self.trust(outside)
        self.by_name_row("shared-by-name-outside", "v2", outside, first)
        self.by_name_row("shared-by-name-subdir", "v2", different / "src", first)
        # The entry follows the last session; the first checkout's makes it name v2 again.
        self.observe("shared-first-again", first, self.home)
        identical = self.shared_checkout("identical", "HEAD")
        if identical is None:
            self.add_row("shared-identical", "ERROR", "apm install in the third checkout failed")
        else:
            self.session_row("shared-identical", "v2", identical, self.home)
        failed = self.apply_remedy(different)
        if failed:
            self.add_row("shared-remedy", "ERROR", failed)
            return
        # Removing the marketplace may also drop the user-scope enable: record, re-enable.
        settings = json.loads(probe._read(self.home / ".claude" / "settings.json") or "{}")
        self.evidence["shared-remedy-enable_kept"] = bool(settings.get("enabledPlugins"))
        if self.apm("shared-remedy-install", ["install", "--no-policy"], different).returncode:
            self.add_row("shared-remedy", "ERROR", "apm install after the remedy failed")
            return
        seen = self.observe("shared-remedy-session", different, self.home)
        failed_session = remedy_session_problem(seen)
        if failed_session:
            # VL: the remedy must fix this checkout's own hooks first (record 7763696654).
            self.add_row("shared-remedy", *failed_session, seen)
            return
        self.enable_by_name()
        self.by_name_row("shared-remedy", "v1", outside, different)

    def edit_step(self, v2: dict) -> None:
        skill = self.skill_file(self.project)
        text = probe._read(skill)
        skill.write_text(
            text.replace(f"{MARKERS['v2']} skill", f"{MARKERS['v2']} skill {EDIT}"),
            encoding="utf-8",
        )
        seen = self.observe("edit", self.project, self.home, EDIT_PROMPT)
        names_same = bool(seen.get("skills")) and [s.split(" - ")[0] for s in seen["skills"]] == [
            s.split(" - ")[0] for s in v2.get("skills") or []
        ]
        if self.harness == "claude":
            # Claude loads a project plugin in place: read the file under the path it reports.
            roots = [Path(p) for p in seen.get("paths") or []]
            content = any(EDIT in probe._read(r / "skills" / UP_SKILL / "SKILL.md") for r in roots)
        else:
            content = EDIT in seen.get("reply", "")
        seen.update(names_unchanged=names_same, content_edited=content)
        self.add_row("edit", *edit_verdict(seen), seen)

    def rollback_steps(self) -> None:
        self.git("checkout", "HEAD~1", "--", "apm.yml", "apm.lock.yaml")
        roots = self.frozen_roots()
        before = snapshot(roots)
        proc = self.apm("rollback-frozen", ["install", "--no-policy"], self.project)
        after = snapshot(roots)
        verdict, reason, writes = frozen_verdict(
            proc.returncode, proc.stdout + proc.stderr, before, after
        )
        self.add_row(
            "rollback-frozen",
            verdict,
            reason,
            {"no_writes": not writes, "writes": writes[:20], "roots": sorted(roots)},
        )
        # The refusal's hint: move the edited files aside, then install.
        backup = self.project / "edits-backup" / "SKILL.md"
        backup.parent.mkdir()
        shutil.move(self.skill_file(self.project), backup)
        kept = {"backup": backup.read_bytes(), "notes": (self.project / "NOTES.md").read_bytes()}
        proc = self.apm("rollback-install", ["install", "--no-policy", "--no-frozen"], self.project)
        if proc.returncode:
            self.add_row("rollback", "ERROR", f"apm install --no-frozen exit {proc.returncode}")
            return
        seen = self.observe("rollback", self.project, self.home)
        seen["backup_kept"] = (
            backup.read_bytes() == kept["backup"] and EDIT.encode() in kept["backup"]
        )
        seen["unrelated_kept"] = (self.project / "NOTES.md").read_bytes() == kept["notes"]
        verdict, reason = version_verdict("v1", seen)
        if verdict == "LOADS" and not (seen["backup_kept"] and seen["unrelated_kept"]):
            verdict, reason = (
                "PARTIAL",
                f"v1 loads, but backup_kept={seen['backup_kept']}, unrelated_kept={seen['unrelated_kept']}",
            )
        self.add_row("rollback", verdict, reason, seen)

    def finish_rows(self) -> list[dict]:
        version = self.harness_version()
        self.drop_harness_cache(self.home, self.shared_home, *self.clone_homes.values())
        for row in self.rows:
            row["harness_version"] = version
            row["steps"] = self.steps
            probe._json(self.root / row["env"] / "cell.json", row)
        return self.rows
