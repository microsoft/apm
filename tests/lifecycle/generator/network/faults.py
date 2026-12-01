"""RESP and REFMOVE faults of the network rows, applied at the world's origin handlers.

One ``FaultLayer`` wraps every handler of a HOST world. It is inert until
``arm``; the executor arms it after the GIVEN steps, so only the WHEN command
meets the fault. While armed:

- RESP answers one channel of the dependency on every origin of the HOST:
  ``resolve`` (the commits endpoint) or ``download`` (contents, raw, files,
  items: any dependency request that is neither git nor commits); the row's
  PHASE picks it (download for PHASE=download, resolve otherwise); ``update``
  resolves and fetches over git, so its channels are the git listing
  (``/info/refs``) and fetch (``/git-upload-pack``). A
  ``200-non-sha`` is a commits answer, so it always lands on resolve.
  ``3xx-cross-origin`` answers EVERY dependency request on the HOST with a 307
  to a mirror host that serves nothing, so no channel can succeed.
- REFMOVE ``advance-between-resolve-and-fetch`` publishes a new commit on
  ``main`` right after the first dependency request is answered: the branch
  moves while the command runs.

Every armed request is counted, so an oracle can tell a fault that bit from a
fault whose channel the command never used.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from tests.lifecycle.generator.network.hosts import FILE, MARKER_PREFIX, REPO
from tests.lifecycle.generator.network.reset import RESET_STATUS
from tests.lifecycle.world import revisions
from tests.lifecycle.world.routes import MIRROR_HOSTS
from tests.utils.local_scripted_https_proxy import Handler, ScriptedRequest, ScriptedResponse

RESPS = (
    "200-sha",
    "200-non-sha",
    "403-remaining0",
    "403-body-only",
    "429",
    "5xx",
    "reset",
    "3xx-cross-origin",
)
THROTTLES = frozenset({"403-remaining0", "403-body-only", "429"})
REFMOVES = ("static", "advance-between-resolve-and-fetch")
MIRROR = MIRROR_HOSTS[0]
# A reset far in the future: a client that waited for it would hang (the row times out).
_FAR_RESET = "4102444800"


def _json(status: int, payload: object, **headers: str) -> ScriptedResponse:
    return ScriptedResponse(
        status,
        {"Content-Type": "application/json", **headers},
        json.dumps(payload).encode("utf-8"),
    )


def fault_response(resp: str, request: ScriptedRequest) -> ScriptedResponse | None:
    """The scripted answer of *resp* for a commits-channel *request* (None: pass through)."""
    if resp == "403-remaining0":
        return _json(
            403,
            {"message": "API rate limit exceeded for 127.0.0.1."},
            **{
                "X-RateLimit-Limit": "60",
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": _FAR_RESET,
                "RateLimit-Limit": "60",
                "RateLimit-Remaining": "0",
                "RateLimit-Reset": _FAR_RESET,
            },
        )
    if resp == "403-body-only":
        return _json(
            403,
            {
                "message": "You have exceeded a secondary rate limit. "
                "Please wait a few minutes before you try again."
            },
        )
    if resp == "429":
        return _json(429, {"message": "Too Many Requests"}, **{"Retry-After": "1"})
    if resp == "5xx":
        return _json(503, {"message": "Service Unavailable"})
    if resp == "200-non-sha":
        return ScriptedResponse(
            200,
            {"Content-Type": "text/html"},
            b"<!DOCTYPE html><html><body>maintenance window</body></html>",
        )
    if resp == "reset":
        return ScriptedResponse(RESET_STATUS)
    if resp == "3xx-cross-origin":
        return ScriptedResponse(307, {"Location": f"https://{MIRROR}{request.target}"})
    return None


def is_dependency_request(request: ScriptedRequest) -> bool:
    return f"/{REPO}" in unquote(request.path) or f"%2F{REPO}" in request.path


def is_commits_request(request: ScriptedRequest) -> bool:
    """The resolve channel: a commits endpoint of the dependency on any API shape."""
    return is_dependency_request(request) and "/commits" in unquote(request.path)


_GIT_SERVICES = ("/info/refs", "/git-upload-pack", "/HEAD")


def is_content_request(request: ScriptedRequest) -> bool:
    """The download channel: a file read of the dependency over HTTP (not git, not commits)."""
    path = unquote(request.path)
    return (
        is_dependency_request(request)
        and not is_commits_request(request)
        and not path.endswith(_GIT_SERVICES)
    )


# Keyed MIRROR variants (env hook AX_NET_VARIANT; QL R160b, #5643):
# - mirror-throttle: url.insteadOf github.com -> MIRROR; MIRROR throttles every
#   dependency request (the row's throttle RESP, else 429).
# - mirror-401: url.insteadOf github.com -> github.com/mirror/; that same-origin
#   path answers 401 (a genuine auth challenge); the logical github.com git path
#   is throttled.
MIRROR_VARIANTS = ("mirror-throttle", "mirror-401")
MIRROR_PATH = "/mirror/"


def mirror_response(mode: str, resp: str, request: ScriptedRequest) -> ScriptedResponse | None:
    throttle = resp if resp in THROTTLES else "429"
    path = unquote(request.path)
    if mode == "mirror-throttle" and request.host == MIRROR:
        return fault_response(throttle, request)
    if mode == "mirror-401" and request.host == "github.com":
        if path.startswith(MIRROR_PATH):
            return ScriptedResponse(
                401,
                {"WWW-Authenticate": 'Basic realm="GitHub"', "Content-Type": "text/plain"},
                b"Authentication required",
            )
        if path.endswith(_GIT_SERVICES):
            return fault_response(throttle, request)
    return None


def channel_for(resp: str, phase: str, op: str = "install") -> str:
    """The channel RESP lands on. ``update`` resolves and fetches over git only."""
    download = phase == "download" and resp != "200-non-sha"
    if op == "update":
        return "fetch" if download else "listing"
    return "download" if download else "resolve"


def in_channel(channel: str, request: ScriptedRequest) -> bool:
    path = unquote(request.path)
    if channel == "download":
        return is_content_request(request)
    if channel == "listing":
        return is_dependency_request(request) and path.endswith("/info/refs")
    if channel == "fetch":
        return is_dependency_request(request) and path.endswith("/git-upload-pack")
    return is_commits_request(request)


def marker(revision: int) -> str:
    return f"{MARKER_PREFIX}{revision}"


def instruction_text(revision: int) -> str:
    return (
        "---\n"
        "applyTo: '**'\n"
        "description: Network world instruction\n"
        "---\n"
        f"# Network world\n\n{marker(revision)}\n"
    )


def _git(repository: Path, *args: str) -> str:
    git = shutil.which("git") or "git"
    return subprocess.run(
        (git, "--git-dir", str(repository), *args),
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.strip()


@dataclass
class FaultLayer:
    """Mutable fault state shared by every handler (and the fake ssh) of one HOST world.

    ``state_file`` mirrors the armed state for the fake ssh transport, a
    separate process: it resets the connection under RESP=reset and applies
    the pending advance on its second invocation.
    """

    hosts: frozenset[str]
    repository: Path
    state_file: Path
    resp: str = "200-sha"
    refmove: str = "static"
    channel: str = "resolve"
    mirror: str | None = None
    armed: bool = False
    hits: int = 0
    dependency_requests: int = 0
    pending_advance: str | None = None
    advanced_to: str | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def arm(
        self,
        resp: str,
        refmove: str,
        *,
        next_revision: int,
        channel: str,
        mirror: str | None = None,
    ) -> None:
        """Arm *resp*; for REFMOVE=advance, pre-build the commit ``main`` will move to."""
        pending = None
        if refmove == "advance-between-resolve-and-fetch":
            head = _git(self.repository, "rev-parse", "refs/heads/main")
            pending = revisions.publish_revision(
                self.repository,
                {FILE: instruction_text(next_revision)},
                message=f"advance to {marker(next_revision)}",
            )
            _git(self.repository, "update-ref", "refs/heads/main", head, pending)
        with self._lock:
            self.resp, self.refmove, self.channel = resp, refmove, channel
            self.mirror = mirror
            self.hits = self.dependency_requests = 0
            self.pending_advance, self.advanced_to = pending, None
            self.armed = True
        self.state_file.write_text(
            json.dumps({"resp": resp, "advance": pending, "repository": str(self.repository)}),
            encoding="utf-8",
        )

    def disarm(self) -> None:
        with self._lock:
            self.armed = False
        self.state_file.unlink(missing_ok=True)

    def clear(self) -> None:
        """Forget the previous row's fault counters (a given step may fail before arm)."""
        self.disarm()
        with self._lock:
            self.hits = self.dependency_requests = 0
            self.pending_advance = self.advanced_to = None
            self.resp, self.refmove, self.channel = "200-sha", "static", "resolve"
            self.mirror = None

    def wrap(self, host: str, handler: Handler) -> Handler:
        own = host.lower() in self.hosts
        if not own and host.lower() != MIRROR:
            return handler

        def faulted(request: ScriptedRequest) -> ScriptedResponse:
            if not self.armed or not is_dependency_request(request):
                return handler(request)
            scripted = None
            if self.mirror:
                scripted = mirror_response(self.mirror, self.resp, request)
            # mirror-throttle faults only the mirror: the logical host answers, so
            # the command reaches its git listing through the insteadOf rewrite.
            if (
                scripted is None
                and own
                and self.mirror != "mirror-throttle"
                and (self.resp == "3xx-cross-origin" or in_channel(self.channel, request))
            ):
                scripted = fault_response(self.resp, request)
            with self._lock:
                self._advance_if_due()
                self.dependency_requests += 1
                if scripted is not None:
                    self.hits += 1
            return scripted if scripted is not None else handler(request)

        return faulted

    def _advance_if_due(self) -> None:
        """Move ``main`` once, right before the second dependency request is served."""
        if self.pending_advance and self.advanced_to is None and self.dependency_requests >= 1:
            _git(self.repository, "update-ref", "refs/heads/main", self.pending_advance)
            self.advanced_to = self.pending_advance

    def evidence(self) -> dict[str, object]:
        return {
            "resp": self.resp,
            "refmove": self.refmove,
            "channel": self.channel,
            "mirror": self.mirror,
            "fault_hits": self.hits,
            "dependency_requests": self.dependency_requests,
            "advanced_to": self.advanced_to,
        }
