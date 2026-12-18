"""Registry credentials for the OCI source (#6989).

APM reads the same store as ``docker login``, ``oras`` and ``helm``:
``$DOCKER_CONFIG/config.json`` (default ``~/.docker/config.json``). Lookup
order per registry follows the Docker CLI:

1. ``credHelpers[<registry>]`` -- run ``docker-credential-<name> get``.
2. ``credsStore`` -- the same protocol with the default store.
3. ``auths[<registry>].auth`` -- base64 ``user:secret``.

Credential helpers are how ECR, ACR and GAR hand out short-lived secrets. A
helper is located through the trusted-executable owner (never the working
directory), receives the registry on stdin, runs with APM's own platform
tokens removed from its environment, and is killed after 10 seconds. Secrets
are never logged, echoed or stored on disk by APM.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import subprocess
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol

from ...utils.git_env import clear_git_platform_token_env, trusted_executable
from .outcomes import OciError, OciOutcome

HELPER_TIMEOUT_SECONDS = 10
_MAX_CONFIG_BYTES = 1024 * 1024
_HELPER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# Docker Hub is stored under its legacy index URL by ``docker login``.
_REGISTRY_ALIASES: Mapping[str, tuple[str, ...]] = {
    "docker.io": ("index.docker.io", "registry-1.docker.io"),
    "registry-1.docker.io": ("docker.io", "index.docker.io"),
    "index.docker.io": ("docker.io", "registry-1.docker.io"),
}

Runner = Callable[..., subprocess.CompletedProcess]


class CredentialProvider(Protocol):
    """Source of registry credentials, looked up by ``host[:port]``."""

    def get(self, registry: str) -> tuple[str, str] | None:
        """Return ``(username, secret)`` for *registry*, or ``None`` for anonymous."""


def _normalize_key(key: str) -> str:
    """``https://index.docker.io/v1/`` -> ``index.docker.io``."""
    text = key.strip().lower()
    if "://" in text:
        text = text.split("://", 1)[1]
    return text.split("/", 1)[0]


def default_docker_config_path() -> Path:
    """Path of the Docker client config honoring ``DOCKER_CONFIG``."""
    base = os.environ.get("DOCKER_CONFIG")
    return Path(base) / "config.json" if base else Path.home() / ".docker" / "config.json"


def helper_environment(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Child environment for a credential helper without APM's platform tokens."""
    env = dict(os.environ if base is None else base)
    clear_git_platform_token_env(env, remove=True)
    return env


class DockerConfigCredentials:
    """:class:`CredentialProvider` backed by the Docker client config."""

    def __init__(
        self,
        config_path: Path | None = None,
        *,
        runner: Runner | None = None,
        locate: Callable[[str], str | None] | None = None,
    ) -> None:
        self._config_path = config_path
        self._runner = runner or subprocess.run
        self._locate = locate or trusted_executable

    def _load(self) -> Mapping[str, Any]:
        path = self._config_path or default_docker_config_path()
        try:
            with path.open("rb") as handle:
                raw = handle.read(_MAX_CONFIG_BYTES + 1)
        except OSError:
            return {}
        if len(raw) > _MAX_CONFIG_BYTES:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def get(self, registry: str) -> tuple[str, str] | None:
        """Return credentials for *registry* (``host[:port]``) or ``None``."""
        config = self._load()
        candidates = (registry.lower(), *_REGISTRY_ALIASES.get(registry.lower(), ()))
        helpers = config.get("credHelpers")
        if isinstance(helpers, dict):
            for key, name in helpers.items():
                if _normalize_key(str(key)) in candidates and isinstance(name, str):
                    return self._from_helper(name, registry)
        store = config.get("credsStore")
        if isinstance(store, str) and store:
            found = self._from_helper(store, registry)
            if found is not None:
                return found
        return self._from_auths(config.get("auths"), candidates)

    @staticmethod
    def _from_auths(auths: object, candidates: tuple[str, ...]) -> tuple[str, str] | None:
        if not isinstance(auths, dict):
            return None
        for key, entry in auths.items():
            if _normalize_key(str(key)) not in candidates or not isinstance(entry, dict):
                continue
            encoded = entry.get("auth")
            if not isinstance(encoded, str) or not encoded:
                continue
            try:
                decoded = base64.b64decode(encoded, validate=True).decode("utf-8")
            except (binascii.Error, UnicodeDecodeError):
                continue
            username, sep, secret = decoded.partition(":")
            if sep and username and secret:
                return username, secret
        return None

    def _from_helper(self, name: str, registry: str) -> tuple[str, str] | None:
        if not _HELPER_NAME_RE.match(name):
            raise OciError(OciOutcome.AUTH_REQUIRED, "Docker config names an invalid helper")
        program = f"docker-credential-{name}"
        path = self._locate(program)
        if path is None:
            raise OciError(
                OciOutcome.AUTH_REQUIRED,
                f"Docker config uses credential helper {program}, which is not on PATH",
            )
        try:
            completed = self._runner(
                [path, "get"],
                input=registry,
                capture_output=True,
                text=True,
                timeout=HELPER_TIMEOUT_SECONDS,
                env=helper_environment(),
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise OciError(
                OciOutcome.AUTH_REQUIRED,
                f"credential helper {program} did not answer within {HELPER_TIMEOUT_SECONDS}s",
            ) from None
        except OSError:
            raise OciError(
                OciOutcome.AUTH_REQUIRED, f"credential helper {program} could not start"
            ) from None
        # A non-zero exit means "no credentials for this registry"; helper
        # output is never surfaced because it may hold a secret.
        if completed.returncode != 0:
            return None
        if len(completed.stdout or "") > _MAX_CONFIG_BYTES:
            raise OciError(
                OciOutcome.AUTH_REQUIRED, f"credential helper {program} returned too much output"
            )
        try:
            answer = json.loads(completed.stdout or "")
        except ValueError:
            raise OciError(
                OciOutcome.AUTH_REQUIRED, f"credential helper {program} returned malformed output"
            ) from None
        if not isinstance(answer, dict):
            return None
        username, secret = answer.get("Username"), answer.get("Secret")
        if isinstance(username, str) and isinstance(secret, str) and username and secret:
            return username, secret
        return None


class MemoizedCredentials:
    """One lookup per registry for the life of one install (#6989, SEC-3).

    Every OCI client of a run shares this provider through ``OciSettings``, so
    the Docker config is read and a credential helper is spawned at most once
    per registry; a refusal is remembered too, never retried in the same run.
    """

    def __init__(self, inner: CredentialProvider) -> None:
        self._inner = inner
        self._answers: dict[str, tuple[tuple[str, str] | None, OciError | None]] = {}
        self._lock = threading.Lock()

    def get(self, registry: str) -> tuple[str, str] | None:
        with self._lock:
            if registry not in self._answers:
                try:
                    self._answers[registry] = (self._inner.get(registry), None)
                except OciError as exc:
                    self._answers[registry] = (None, exc)
            value, error = self._answers[registry]
        if error is not None:
            raise error
        return value
