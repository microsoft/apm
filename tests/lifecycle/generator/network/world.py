"""One shared network world per HOST (GEN brief, G2).

``NetWorld`` serves one repository, ``lifecycle/p-net``, through the lifecycle
world's recording HTTPS proxy (``WorldServices``: git smart HTTP via
``git http-backend`` plus the GitHub, GHES, GitLab, Azure DevOps and generic
API shapes). Every handler is wrapped by the HOST's ``FaultLayer``. The
``generic-ssh`` HOST adds a fake ``ssh`` that runs ``git upload-pack`` on the
same bare repository. A world is built once per HOST; ``reset`` returns it to
its built state between rows (refs, fault, egress log).
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from tests.lifecycle.generator.network import reset as reset_support
from tests.lifecycle.generator.network.faults import (
    MIRROR,
    MIRROR_PATH,
    FaultLayer,
    instruction_text,
)
from tests.lifecycle.generator.network.hosts import FILE, HOSTS, REPO, SENTINELS, SLUG, HostSpec
from tests.lifecycle.world import revisions
from tests.lifecycle.world.services import WorldServices
from tests.utils.local_scripted_https_proxy import Handler, ScriptedRequest

_FAKE_SSH = r"""
import json, os, subprocess, sys
STATE, LOG, REPOSITORY, GIT, REPO = {state!r}, {log!r}, {repository!r}, {git!r}, {repo!r}
args = sys.argv[1:]
if "-G" in args:
    sys.exit(0)  # git probes the ssh variant; answer as OpenSSH
command = next((a for a in reversed(args) if "git-upload-pack" in a), "")
state = {{}}
if os.path.exists(STATE):
    with open(STATE, encoding="utf-8") as handle:
        state = json.load(handle)
with open(LOG, "a", encoding="utf-8") as handle:
    handle.write(json.dumps({{"command": command, "fault": state.get("resp") == "reset"}}) + "\n")
with open(LOG, encoding="utf-8") as handle:
    count = sum(1 for _ in handle)
if state.get("resp") == "reset":
    sys.stderr.write("kex_exchange_identification: read: Connection reset by peer\n")
    sys.exit(255)
if not command or REPO not in command:
    sys.stderr.write("ERROR: Repository not found.\n")
    sys.exit(128)
advance = state.get("advance")
if advance and count >= 2:
    subprocess.run([GIT, "--git-dir", REPOSITORY, "update-ref", "refs/heads/main", advance],
                   check=True)
os.execv(GIT, [GIT, "upload-pack", REPOSITORY])
"""


_INERT_CLIS = {
    "gh": "You are not logged into any GitHub hosts. To log in, run: gh auth login",
    "az": "ERROR: Please run 'az login' to setup account.",
}


_CREDENTIAL_HEADERS = ("authorization", "private-token", "job-token", "deploy-token")


def _shape(name: str, value: str) -> str:
    """A non-sentinel credential, described without its secret: scheme, user, length."""
    scheme, _, credential = value.partition(" ")
    if name.lower() != "authorization":
        return f"{name.lower()} len={len(value)}"
    if scheme.lower() == "basic":
        try:
            user, _, secret = base64.b64decode(credential).decode("utf-8").partition(":")
        except (ValueError, UnicodeDecodeError):
            return "basic undecodable"
        return f"basic user={user or '-'} len={len(secret)}"
    return f"{scheme.lower() or '-'} len={len(credential)}"


def request_auth(observation: ScriptedRequest) -> str:
    """``sentinel:<VAR>`` per sentinel the request carried; else ``other(<shape>)`` for
    any other credential header (never its value); else ``anon``."""
    values = observation.header_values()
    names = [name for name, secret in SENTINELS.items() if any(secret in v for v in values)]
    if names:
        return "|".join(f"sentinel:{name}" for name in names)
    shapes = [
        _shape(key, value)
        for key, value in observation.headers
        if key.lower() in _CREDENTIAL_HEADERS
    ]
    if shapes:
        return f"other({'; '.join(shapes)})"
    return "anon"


class _FaultedServices(WorldServices):
    """World services whose every handler passes through the HOST's fault layer."""

    def __init__(self, repositories: Mapping[str, Path], faults: FaultLayer) -> None:
        super().__init__(repositories)
        self.faults = faults

    def handlers(self) -> dict[str, Handler]:
        return {
            host: self.faults.wrap(host, handler) for host, handler in super().handlers().items()
        }


@dataclass
class NetWorld:
    spec: HostSpec
    root: Path
    repository: Path
    services: _FaultedServices
    faults: FaultLayer
    built_refs: dict[str, str]
    ssh_dir: Path
    ssh_log: Path
    # Inert gh/az stand-ins: the runner's real CLIs must never mint a credential
    # or write state under HOME (R93) or leave the world (egress).
    bin_dir: Path
    # The head of main when the fault was armed, and the requests the measured
    # command made (set at disarm; the executor's I2 rerun comes after).
    armed_head: str | None = None
    when_requests: int = 0
    # Commits the lock held for the dependency when the fault was armed.
    prior_commits: tuple[str, ...] = ()
    expected: object | None = None

    @property
    def observations(self) -> tuple[ScriptedRequest, ...]:
        return self.services.proxy.observations

    def head(self) -> str:
        return revisions.snapshot_refs(self.repository)["refs/heads/main"]

    def reset(self) -> None:
        self.faults.clear()
        self.armed_head, self.when_requests, self.prior_commits = None, 0, ()
        self.services.reset()
        revisions.restore_refs(self.repository, self.built_refs)
        self.ssh_log.unlink(missing_ok=True)

    def publish(self, revision: int) -> str:
        return revisions.publish_revision(
            self.repository, {FILE: instruction_text(revision)}, message=f"revision {revision}"
        )

    def arm(
        self,
        resp: str,
        refmove: str,
        *,
        next_revision: int,
        channel: str,
        prior: tuple[str, ...] = (),
        mirror: str | None = None,
    ) -> None:
        self.prior_commits = prior
        self.services.proxy.clear()
        self.ssh_log.unlink(missing_ok=True)
        self.armed_head = self.head()
        self.faults.arm(resp, refmove, next_revision=next_revision, channel=channel, mirror=mirror)

    def disarm(self) -> None:
        self.faults.disarm()
        self.when_requests = len(self.observations)
        # Runs even when the measured command timed out: the request trail of a hang.
        # The auth flag names the sentinel variable a request carried (never its
        # value). 3xx-cross-origin rows stay neutral in public logs (QL).
        flagged = self.faults.resp != "3xx-cross-origin"
        trail = [
            f"{o.status} {o.method} {o.host}{o.path}"
            + (f" auth={request_auth(o)}" if flagged else "")
            for o in self.observations[: self.when_requests]
        ]
        print("TRAIL " + json.dumps({"host": self.spec.name, "requests": trail[-40:]}))

    def ssh_invocations(self) -> list[dict[str, object]]:
        if not self.ssh_log.is_file():
            return []
        lines = self.ssh_log.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line]

    def blob(self, commit: str) -> bytes | None:
        git = shutil.which("git") or "git"
        result = subprocess.run(
            (git, "--git-dir", str(self.repository), "cat-file", "blob", f"{commit}:{FILE}"),
            capture_output=True,
            check=False,
            timeout=30,
        )
        return result.stdout if result.returncode == 0 else None

    def environment(self, env_shape: str) -> dict[str, str]:
        """Child env: proxy + CA, the ENV-spelled host variable and every sentinel."""
        env = self.services.child_environment({})
        env.update(SENTINELS)
        env.update(self.spec.environment(env_shape))
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
        path = [str(self.bin_dir), os.environ.get("PATH", "")]
        if self.spec.transport == "ssh":
            env.pop("APM_GIT_PROTOCOL", None)
            env["GIT_ALLOW_PROTOCOL"] = "file:https:ssh"
            env["GIT_SSH_COMMAND"] = str(self.ssh_dir / "ssh")
            path.insert(0, str(self.ssh_dir))
        env["PATH"] = os.pathsep.join(path)
        return env

    def mirror_gitconfig(self, variant: str) -> Path:
        """A global git config whose url.insteadOf sends github.com to the variant's mirror."""
        target = {
            "mirror-throttle": f"https://{MIRROR}/",
            "mirror-401": f"https://github.com{MIRROR_PATH}",
        }[variant]
        config = self.root / f"gitconfig-{variant}"
        config.write_text(
            f'[url "{target}"]\n\tinsteadOf = https://github.com/\n', encoding="ascii"
        )
        return config

    def close(self) -> None:
        self.services.close()


def build_world(host: str, root: Path) -> NetWorld:
    """Build the HOST world under *root* (created; must not exist) and start its proxy."""
    spec = HOSTS[host]
    reset_support.install()
    root.mkdir(parents=True, exist_ok=True)
    tree = root / "tree"
    (tree / FILE).parent.mkdir(parents=True)
    (tree / FILE).write_text(instruction_text(0), encoding="ascii")
    (tree / "apm.yml").write_text(f"name: {REPO}\nversion: 1.0.0\n", encoding="ascii")
    repository = revisions.create_repository(root / "repos" / f"{REPO}.git", tree, tag=None)
    faults = FaultLayer(spec.origins, repository, root / "fault-state.json")
    services = _FaultedServices({SLUG: repository}, faults).start(root / "services")
    ssh_dir = root / "ssh-bin"
    ssh_dir.mkdir()
    ssh_log = root / "ssh.jsonl"
    script = _FAKE_SSH.format(
        state=str(faults.state_file),
        log=str(ssh_log),
        repository=str(repository),
        git=shutil.which("git") or "git",
        repo=REPO,
    )
    fake = ssh_dir / "ssh"
    fake.write_text(f"#!{sys.executable}\n{script}", encoding="utf-8")
    fake.chmod(0o755)
    bin_dir = root / "bin"
    bin_dir.mkdir()
    for name, message in _INERT_CLIS.items():
        stub = bin_dir / name
        stub.write_text(f"#!/bin/sh\necho {message!r} >&2\nexit 1\n", encoding="utf-8")
        stub.chmod(0o755)
    return NetWorld(
        spec,
        root,
        repository,
        services,
        faults,
        revisions.snapshot_refs(repository),
        ssh_dir,
        ssh_log,
        bin_dir,
    )
