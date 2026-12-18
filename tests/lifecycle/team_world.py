"""A hermetic team world: several developers sharing one project (Refs #5955).

One bare git remote holds the shared project. Each developer is a clone with
its own HOME, APM_HOME and harness folders (the harnesses installed on that
developer's machine), and runs the CLI through ``tests/lifecycle/driver.py``.
A CI clone runs with ``CI=true``, an empty HOME and no harness. With
``base=lifecycle_world`` every developer also reaches the lifecycle world's
services and packages (git server, proxy, marketplace, registry).

    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.apm("install")
    ana.commit_push("team setup")
    bob = world.dev("bob", harness=("cursor",))
    bob.apm("install")
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from collections.abc import Iterable, Mapping
from pathlib import Path

from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.lens import ci_scope
from apm_cli.utils.env_prompt import CI_ENV_MARKERS
from tests.lifecycle import driver
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

BRANCH = "main"
LOCKFILE = "apm.lock.yaml"
_SKIPPED_TREES = frozenset({".git", "apm_modules"})
_HOME_OVERRIDES = {
    "CLAUDE_CONFIG_DIR": "claude",
    "CODEX_HOME": "codex",
    "COPILOT_HOME": "copilot",
    "GROK_HOME": "grok-build",
    "PI_CODING_AGENT_DIR": "pi",
}


def harness_home_dir(harness: str) -> str:
    """The HOME-relative folder whose presence shows *harness* is installed."""
    target = KNOWN_TARGETS[harness]
    return target.user_root_dir or target.root_dir


def harness_project_dir(harness: str) -> str:
    """The project folder *harness* reads its own configuration from."""
    return KNOWN_TARGETS[harness].root_dir


def _harnesses(harness: str | Iterable[str] | None) -> tuple[str, ...]:
    if harness is None:
        return ()
    names = (harness,) if isinstance(harness, str) else tuple(harness)
    unknown = [name for name in names if name not in KNOWN_TARGETS]
    assert not unknown, f"unknown harness(es) {unknown}; known: {sorted(KNOWN_TARGETS)}"
    return names


def _git_config(path: Path, name: str, base_config: str | None) -> None:
    """A developer's global git config: the base world's (or the isolated
    environment's) config plus an identity."""
    inherited = Path(base_config).read_text(encoding="utf-8") if base_config else ""
    path.write_text(
        f"{inherited}\n[user]\n\tname = {name}\n\temail = {name}@team.invalid\n"
        f"[commit]\n\tgpgsign = false\n[tag]\n\tgpgsign = false\n"
        f"[init]\n\tdefaultBranch = {BRANCH}\n[pull]\n\tff = only\n",
        encoding="utf-8",
    )


def without_ci(env: Mapping[str, str], *, ci: bool = False) -> dict[str, str]:
    """*env* with every CI marker removed: a developer is never CI, whatever the runner
    exports. Only the CI clone (*ci*) sets ``CI=true``."""
    markers = {*CI_ENV_MARKERS, *ci_scope._CI_PROVIDER_MARKERS}
    clean = {key: value for key, value in env.items() if key not in markers}
    if ci:
        clean["CI"] = "true"
    return clean


class Dev:
    """One developer (or the CI runner): a clone of the shared project."""

    def __init__(
        self, world: TeamWorld, name: str, harnesses: tuple[str, ...], *, ci: bool = False
    ) -> None:
        self.world = world
        self.name = name
        self.harnesses = harnesses
        root = world.root / name
        self.home = root / "home"
        self.project = root / "project"
        self.user_cwd = root / "elsewhere"
        for folder in (self.home / ".apm", self.user_cwd):
            folder.mkdir(parents=True)
        for harness in harnesses:
            (self.home / harness_home_dir(harness)).mkdir(parents=True, exist_ok=True)
        self.env = world._env_for(self, root)
        self.env = without_ci(self.env, ci=ci)
        self.git_in(root, "clone", "--quiet", "--template=", str(world.remote), str(self.project))

    def git_in(self, cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        result = subprocess.run(
            ["git", *args], cwd=cwd, env=self.env, capture_output=True, text=True, check=False
        )
        assert not check or result.returncode == 0, (
            f"{self.name}: git {' '.join(args)} exited {result.returncode}\n"
            f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
        )
        return result

    def git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        """Run git in this developer's checkout."""
        return self.git_in(self.project, *args, check=check)

    def apm(self, *args: str, scope: str = "project") -> CommandResult:
        """Run ``apm <args>`` as this developer, through the lifecycle driver."""
        return driver.run(self, args, scope=scope)

    def commit_push(self, message: str) -> None:
        """Commit everything git does not ignore and push it to the shared remote."""
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", message)
        self.git("push", "--quiet", "origin", f"HEAD:{BRANCH}")

    def converge(self) -> CommandResult:
        """Install once more and push what that install converges on (D2): a harness
        marker committed after the first install makes that harness the team's, so the
        team's committed lock is the one this run records. Returns the run."""
        result = self.apm("install")
        assert result.returncode == 0, (self.name, result.stdout, result.stderr)
        if self.status():
            self.commit_push("team lock converged")
        assert self.status() == [], (self.name, self.status(), result.stdout)
        return result

    def pull(self) -> None:
        """Fast-forward this checkout to the shared remote."""
        self.git("pull", "--quiet", "--ff-only", "origin", BRANCH)

    def status(self) -> list[str]:
        """``git status --porcelain`` lines, untracked files listed one by one."""
        out = self.git("status", "--porcelain", "--untracked-files=all").stdout
        return [line for line in out.splitlines() if line.strip()]

    def snapshot(self) -> dict[str, str]:
        """``{relative path: sha256}`` of every file in the checkout but .git and apm_modules.

        A symlink (to a file or a folder, or broken) is recorded as ``symlink:<target>``
        and never followed, so a link into another harness's folder is a write too.
        """
        files: dict[str, str] = {}
        for path in sorted(self.project.rglob("*")):
            relative = path.relative_to(self.project)
            if relative.parts[0] in _SKIPPED_TREES:
                continue
            if path.is_symlink():
                files[relative.as_posix()] = f"symlink:{os.readlink(path)}"
            elif path.is_file():
                files[relative.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        return files

    def write(self, relative: str, text: str) -> Path:
        """Write a project file (an author editing the shared project)."""
        path = self.project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))  # LF on every OS, as committed
        return path

    def __repr__(self) -> str:
        return f"Dev({self.name!r}, harnesses={self.harnesses!r})"


class TeamWorld:
    """A shared bare remote plus the developers and CI runner that clone it."""

    def __init__(self, tmp_path: Path, base=None) -> None:
        self.root = tmp_path / "team"
        self.base = base
        self.packages = dict(base.packages) if base is not None else {}
        self.remote = self.root / "remote.git"
        self.remote.mkdir(parents=True)
        # The host's git config, templates and hooks never reach the shared remote.
        isolated = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(self.root),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }
        subprocess.run(
            [
                "git",
                "init",
                "--quiet",
                "--bare",
                "--template=",
                f"--initial-branch={BRANCH}",
                str(self.remote),
            ],
            check=True,
            capture_output=True,
            env=isolated,
        )
        self.devs: dict[str, Dev] = {}

    def dev(self, name: str, harness: str | Iterable[str] | None = None) -> Dev:
        """A new developer cloning the remote as it is now."""
        assert name not in self.devs, f"developer {name!r} exists"
        self.devs[name] = Dev(self, name, _harnesses(harness))
        return self.devs[name]

    def ci(self, name: str = "ci", harness: str | Iterable[str] | None = None) -> Dev:
        """The CI runner: ``CI=true``, an empty HOME, no harness. *harness* models a
        self-hosted runner whose HOME has that harness installed."""
        assert name not in self.devs, f"developer {name!r} exists"
        self.devs[name] = Dev(self, name, _harnesses(harness), ci=True)
        return self.devs[name]

    def lock_bytes(self, dev: Dev) -> bytes | None:
        """*dev*'s ``apm.lock.yaml`` bytes, or ``None`` when it has none."""
        path = dev.project / LOCKFILE
        return path.read_bytes() if path.is_file() else None

    def _env_for(self, dev: Dev, root: Path) -> dict[str, str]:
        if self.base is None:
            isolated = IsolatedApmEnvironment.create(root / "isolated", base_env=dict(os.environ))
            env = dict(isolated.subprocess_env())
            base_home = str(isolated.home)
            base_git_config = env.get("GIT_CONFIG_GLOBAL")  # create's quiet git (#7035)
        else:
            env = dict(self.base.env)
            base_home = str(self.base.home)
            base_git_config = env.get("GIT_CONFIG_GLOBAL")
            config = Path(self.base.apm_home) / "config.json"
            if config.is_file():
                shutil.copy2(config, dev.home / ".apm" / "config.json")
        env = {key: value.replace(base_home, str(dev.home)) for key, value in env.items()}
        git_config = root / "gitconfig"
        _git_config(git_config, dev.name, base_git_config)
        env.update(
            HOME=str(dev.home),
            USERPROFILE=str(dev.home),
            APM_HOME=str(dev.home / ".apm"),
            GIT_CONFIG_GLOBAL=str(git_config),
            GIT_CONFIG_NOSYSTEM="1",
        )
        env.pop("GIT_TEMPLATE_DIR", None)
        # A harness home override exists only on a machine that has the harness.
        for variable, harness in _HOME_OVERRIDES.items():
            env.pop(variable, None)
            if harness in dev.harnesses:
                env[variable] = str(dev.home / harness_home_dir(harness))
        return without_ci(env)
