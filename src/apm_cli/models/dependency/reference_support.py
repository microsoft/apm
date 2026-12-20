"""Static parsing helpers of :class:`DependencyReference`, kept here so reference.py
stays under the length cap. The class exposes each as the same staticmethod; behaviour
is unchanged.
"""

from __future__ import annotations

import re
import urllib.parse

from ...cache.url_normalize import SCP_LIKE_RE
from ...utils.github_host import (
    is_artifactory_path,
    parse_artifactory_path,
    validate_ssh_user,
)
from ...utils.path_security import (
    validate_path_segments,
)
from .identity import (
    _DEFAULT_SCHEME_PORTS,
)


def parse_ssh_protocol_url(url: str):
    """Parse an ``ssh://`` protocol URL using ``urllib.parse.urlparse``.

    Unlike SCP shorthand (``git@host:path``), the ``ssh://`` form is a real
    URL that can carry a port. Parsing it via ``urlparse`` preserves the
    port and cleanly separates the fragment (``#ref``) from the path, so
    APM-specific ``@alias`` suffixes are handled without regex gymnastics.

    Supported forms:
        ssh://git@host/owner/repo.git
        ssh://git@host:7999/owner/repo.git
        ssh://git@host/owner/repo.git#ref
        ssh://git@host:7999/owner/repo.git#ref@alias
        ssh://git@host/owner/repo.git@alias

    Returns:
        ``(host, port, repo_url, reference, alias, user)`` or ``None`` if
        the input is not an ``ssh://`` URL. ``user`` defaults to ``"git"``
        when no userinfo is present.
    """
    if not url.startswith("ssh://"):
        return None

    # SECURITY: reject percent-encoded userinfo BEFORE urlparse decodes it.
    # ``urlparse('ssh://%2DoProxyCommand=evil@host/repo').username`` returns
    # ``-oProxyCommand=evil`` which would smuggle SSH options past the
    # allowlist in validate_ssh_user. We inspect the raw substring between
    # ``ssh://`` and the first ``@`` (which terminates the userinfo per
    # RFC 3986) and reject any ``%`` there. There is no legitimate need for
    # percent-encoding in a real SSH username.
    userinfo_match = re.match(r"^ssh://([^@/?#]+)@", url)
    if userinfo_match and "%" in userinfo_match.group(1):
        raise ValueError(
            "Percent-encoded characters are not allowed in SSH userinfo. "
            "Use the literal username (e.g. 'ssh://myuser@host/...')."
        )

    parsed = urllib.parse.urlparse(url)
    host = parsed.hostname or ""
    port = parsed.port  # int or None
    # Normalise default SSH port so ssh://host:22/... matches ssh://host/...
    if port == _DEFAULT_SCHEME_PORTS.get("ssh"):
        port = None
    path = parsed.path.lstrip("/")
    fragment = parsed.fragment

    # Userinfo: validate or default to "git". urlparse exposes ``username``
    # already percent-decoded; the pre-check above guarantees no decoding
    # actually happened, so what we see equals what was on the wire.
    raw_user = parsed.username
    ssh_user = validate_ssh_user(raw_user) if raw_user else "git"

    reference: str | None = None
    alias: str | None = None

    # Fragment holds "ref" or "ref@alias"
    if fragment:
        if "@" in fragment:
            ref_part, alias_part = fragment.rsplit("@", 1)
            reference = ref_part.strip() or None
            alias = alias_part.strip() or None
        else:
            reference = fragment.strip() or None

    # Bare "@alias" (no #ref) still lives on the path
    if alias is None and "@" in path:
        path, alias_part = path.rsplit("@", 1)
        alias = alias_part.strip() or None

    if path.endswith(".git"):
        path = path[:-4]

    repo_url = path.strip()

    # Security: reject traversal sequences in SSH repo paths
    validate_path_segments(repo_url, context="SSH repository path", reject_empty=True)

    return host, port, repo_url, reference, alias, ssh_user


def parse_host_type(raw: object) -> str | None:
    """Parse the optional object-form ``type`` host-kind hint.

    Values come from the canonical host-provider registry. Unknown hints
    fail closed rather than silently selecting a generic transport.
    """
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("'type' field must be a non-empty string")
    value = raw.strip().lower()
    from apm_cli.core.host_providers import accepted_host_types

    supported = accepted_host_types()
    if value not in supported:
        raise ValueError(f"'type' field supports {', '.join(supported)}; got {raw!r}")
    return value


def parse_ssh_url(dependency_str: str):
    """Parse an SCP-shorthand SSH URL (``<user>@host:owner/repo``).

    Accepts any SSH username (not just ``git``), so EMU and custom GHE
    SSH accounts (e.g. ``enterprise-user@ghe.corp.com:org/repo``) parse
    correctly. SCP shorthand cannot carry a port (``:`` is the path
    separator), so the returned port is always ``None``. For custom SSH
    ports, use the ``ssh://`` URL form which is handled by
    ``_parse_ssh_protocol_url``.

    Returns:
        ``(host, port, repo_url, reference, alias)`` or *None* if not an SCP URL.
    """
    ssh_match = SCP_LIKE_RE.match(dependency_str)
    if not ssh_match:
        return None

    user = ssh_match.group("user")
    host = ssh_match.group("host")
    ssh_repo_part = ssh_match.group("path")

    reference = None
    alias = None

    if "@" in ssh_repo_part:
        ssh_repo_part, alias = ssh_repo_part.rsplit("@", 1)
        alias = alias.strip()

    if "#" in ssh_repo_part:
        repo_part, reference = ssh_repo_part.rsplit("#", 1)
        reference = reference.strip()
    else:
        repo_part = ssh_repo_part

    had_git_suffix = repo_part.endswith(".git")
    if had_git_suffix:
        repo_part = repo_part[:-4]

    repo_url = repo_part.strip()

    # SCP syntax (git@host:path) uses ':' as the path separator, so it
    # cannot carry a port.  Detect when the first segment is a valid TCP
    # port number (1-65535) and raise an actionable error instead of
    # silently misparsing the port as part of the repo path.
    segments = repo_url.split("/", 1)
    first_segment = segments[0]
    if re.fullmatch(r"[0-9]+", first_segment):
        port_candidate = int(first_segment)
        # The SSH user may be a pasted token: the input is echoed through the
        # credential owner, and the suggestion names only the conventional user.
        shown = source_preview(f"{user}@{host}:{repo_url}")
        user = user if user == "git" else "<user>"
        if 1 <= port_candidate <= 65535:
            remaining_path = segments[1] if len(segments) > 1 else ""
            if remaining_path:
                git_suffix = ".git" if had_git_suffix else ""
                ref_suffix = f"#{reference}" if reference else ""
                alias_suffix = f"@{alias}" if alias else ""
                suggested = f"ssh://{user}@{host}:{port_candidate}/{remaining_path}{git_suffix}{ref_suffix}{alias_suffix}"
                raise ValueError(
                    f"It looks like '{first_segment}' in '{shown}' "
                    f"is a port number, but SCP-style URLs (<user>@host:path) cannot "
                    f"carry a port. Use the ssh:// URL form instead:\n"
                    f"  {suggested}"
                )
            else:
                raise ValueError(
                    f"It looks like '{first_segment}' in '{shown}' "
                    f"is a port number, but no repository path follows it. "
                    f"SCP-style URLs (<user>@host:path) cannot carry a port. "
                    f"Use the ssh:// URL form: ssh://{user}@{host}:{port_candidate}/<owner>/<repo>.git"
                )

    # Security: reject traversal sequences in SSH repo paths
    validate_path_segments(repo_url, context="SSH repository path", reject_empty=True)

    ssh_user = validate_ssh_user(user)
    return host, None, repo_url, reference, alias, ssh_user


def extract_artifactory_prefix(dependency_str, host):
    """Extract the Artifactory VCS prefix from the original dependency string.

    Returns:
        The prefix string (e.g. ``"artifactory/github"``) or ``None``.
    """
    _art_str = dependency_str.split("#")[0].split("@")[0]
    # Strip scheme if present (e.g., https://host/artifactory/...)
    if "://" in _art_str:
        _art_str = _art_str.split("://", 1)[1]
    # The host was normalised at parse (#5608); strip its written spelling.
    _art_segs = re.sub(rf"{re.escape(host)}\.?/", "", _art_str, count=1, flags=re.I).split("/")
    if is_artifactory_path(_art_segs):
        art_result = parse_artifactory_path(_art_segs)
        if art_result:
            return art_result[0]
    return None


# --- Forge web URLs (npx skills parity, #5990) -------------------------------
#
# ``npx skills add`` accepts the URL a browser shows for a skill directory:
# GitHub ``/o/r/tree/<ref>/<path>``, GitLab ``/g/r/-/tree/<ref>/<path>`` and
# Azure Repos ``/_git/repo?path=<path>&version=GB<branch>``. These helpers read
# such a URL into repository URL + ref + subpath for DependencyReference.parse.
# Every form they cannot read exactly is refused; none falls back to a guess.

_GITHUB_PROVIDER_KINDS = frozenset({"github", "ghe_cloud", "ghes"})
_ADO_VERSION_RE = re.compile(r"^(GB|GT|GC)(.+)$")
_ADO_REF_NAMESPACES = {"GB": "refs/heads/", "GT": "refs/tags/"}
_FULL_SHA_RE = re.compile(r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")
_ADO_QUERY_KEYS = frozenset({"path", "version", "_a"})
_GITLAB_TREE_QUERY_KEYS = frozenset({"ref_type"})


class WebSourceInManifestError(ValueError):
    """A forge web URL used as a dependency string outside ``apm install <url>``.

    Only the install command reads a browser URL (it may need one ref listing
    to find where the ref ends) and saves the result as the object form. A
    dependency string in ``apm.yml`` must be a clone URL or shorthand
    (OpenAPM 4.3.1), so a web URL there is refused, never misread.
    """

    def __init__(self, raw: str) -> None:
        # Callers already name the entry, so the URL is not repeated here.
        del raw
        super().__init__(
            "A web page URL is not a dependency string. 'apm install <url>' reads it "
            "and saves the object form; in apm.yml write 'git: <repo-url>' + "
            "'path: <path>' + 'ref: <ref>' instead."
        )


class WebSourceUrl:
    """Repository URL, ref and subpath read from a forge web URL."""

    __slots__ = ("raw", "ref", "ref_namespace", "repo_url", "subpath", "tree_tail")

    def __init__(
        self,
        raw: str,
        repo_url: str,
        ref: str | None = None,
        subpath: str | None = None,
        tree_tail: tuple[str, ...] = (),
        ref_namespace: str | None = None,
    ) -> None:
        self.raw = raw
        self.repo_url = repo_url
        self.ref = ref
        self.subpath = subpath
        # Decoded segments after the tree marker when the split is ambiguous.
        self.tree_tail = tree_tail
        # ``refs/heads/`` or ``refs/tags/`` when the URL names the ref kind.
        self.ref_namespace = ref_namespace

    def with_split(self, ref: str, subpath: str | None) -> WebSourceUrl:
        return WebSourceUrl(self.raw, self.repo_url, f"{self.ref_namespace or ''}{ref}", subpath)


def source_preview(raw: str) -> str:
    """Printable, bounded echo of a source string with URL credentials removed.

    A pasted URL may carry ``user:token@``; no error message may repeat it.
    """
    from ...utils.credential_rendering import redact_source_echo

    text = redact_source_echo(raw.strip(), raw.strip())
    text = "".join(ch if 32 <= ord(ch) <= 126 else "?" for ch in text)
    return text if len(text) <= 160 else f"{text[:157]}..."


_preview = source_preview


# Shapes ``git check-ref-format`` never accepts that no APM ref grammar uses
# either (version ranges such as ``*``, ``^1.0`` or ``name@^1.2.0`` keep
# their meaning): a backslash, ``@{``, ``:`` and a leading ``+`` (either
# would read as a refspec where a ref is fetched), a leading ``-`` (it would
# read as an option) and a trailing ``.lock``. ``?`` is refused separately.
_GIT_INVALID_REF = re.compile(r"\\|@\{")


def _git_cannot_name(ref: str) -> bool:
    """Whether *ref* is a name git can never hold and APM never reads as a range."""
    return bool(
        _GIT_INVALID_REF.search(ref)
        or ":" in ref
        or ref.startswith(("-", "+"))
        or ref.endswith(".lock")
    )


def screen_ref(ref: str | None, raw: str) -> None:
    """Refuse a ref git cannot name; record a ``key=value`` ref for masking.

    A ref git cannot hold and APM never reads as a version range (``?``, a
    backslash, ``@{``, ``:``, a leading ``+`` or ``-``, a trailing ``.lock``) is refused
    before any network call, redacted. ``=`` is valid in a git ref, so a
    ``key=value`` ref installs and is persisted as written; output masks a
    secret-shaped value.
    """
    from ...utils.credential_rendering import note_declared_ref

    if not ref:
        return
    note_declared_ref(ref)
    reject_hostile_encoding(raw)
    if "?" in ref:
        raise ValueError(
            f"'{_preview(raw)}' names a ref that looks like a URL parameter; a '#' "
            "or 'ref:' value must be a branch, tag or commit."
        )
    if _git_cannot_name(ref):
        raise ValueError(
            f"'{_preview(raw)}' names a ref that is not a valid git branch, tag or commit name."
        )


_ADO_SSH_V3 = re.compile(
    r"^(?:ssh://)?(?:[^@/:\s]+@)?ssh\.dev\.azure\.com(?::\d+)?[:/]v3/"
    r"(?P<org>[^/\s]+)/(?P<project>[^/\s]+)/(?P<repo>[^/#\s]+?)(?:\.git)?/?(?:#.*)?$",
    re.IGNORECASE,
)


def reject_ado_ssh_v3_form(raw: str) -> None:
    """Refuse an Azure DevOps Services SSH ``v3/`` form, naming the working form (#7291).

    The input is echoed as typed; the dependency form APM accepts is
    ``dev.azure.com/<org>/<project>/_git/<repo>``, cloned over SSH with ``--ssh``.
    """
    source = raw.strip()
    match = _ADO_SSH_V3.match(source)
    if match is None:
        return
    working = f"dev.azure.com/{match['org']}/{match['project']}/_git/{match['repo']}"
    raise ValueError(
        f"'{source}' is an Azure DevOps SSH clone URL, not a dependency form APM accepts. "
        f"Declare it as '{working}' and install it over SSH with: "
        f"apm install {working} --ssh"
    )


def screen_source(raw: str) -> None:
    """Record *raw*'s credential components for console masking; refuse it if hostile."""
    from ...utils.credential_rendering import note_declared_source

    note_declared_source(raw, structural=_ADO_QUERY_KEYS | _GITLAB_TREE_QUERY_KEYS)
    reject_hostile_encoding(raw)


def reject_hostile_encoding(raw: str) -> None:
    """Refuse *raw* when it is percent-encoded deeper than detection reads.

    Credential detection decodes a bounded number of times; text that still
    changes after that could hide a credential, so it fails closed and the
    message never shows any part of it.
    """
    from ...utils.credential_rendering import is_hostile_encoding

    if is_hostile_encoding(raw.strip()):
        raise ValueError(
            "A dependency source is percent-encoded too many times to read safely; "
            "decode it and try again."
        )


def _refuse(raw: str, reason: str) -> ValueError:
    return ValueError(f"Unsupported source URL '{_preview(raw)}': {reason}")


def _decode_segment(raw: str, segment: str) -> str:
    decoded = urllib.parse.unquote(segment)
    if not decoded or any(ord(ch) < 32 or ord(ch) == 127 for ch in decoded):
        raise _refuse(raw, "a path segment decodes to an empty or control-character value.")
    return decoded


def _query_pairs(raw: str, query: str, allowed: frozenset[str], form: str) -> dict[str, str]:
    pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
    keys = [key for key, _ in pairs]
    unknown = sorted(set(keys) - allowed)
    if unknown:
        raise _refuse(
            raw,
            f"query parameter(s) {', '.join(unknown)} are not read from {form} URLs "
            f"(only {', '.join(sorted(allowed))}).",
        )
    if len(keys) != len(set(keys)):
        raise _refuse(raw, "a query parameter is given more than once.")
    return dict(pairs)


def _tree_source(
    raw: str, repo_url: str, tail_raw: list[str], fragment: str, namespace: str | None = None
) -> WebSourceUrl:
    if fragment:
        raise _refuse(raw, "the ref is given twice (in the tree path and after '#').")
    tail = [_decode_segment(raw, segment) for segment in tail_raw]
    # Refuse a traversal before any ref listing is spent on the URL.
    validate_path_segments("/".join(tail), context="path")
    source = WebSourceUrl(raw, repo_url, ref_namespace=namespace)
    if len(tail) == 1:
        return source.with_split(tail[0], None)
    # A percent-encoded '/' (%2F) in the ref segment marks the ref boundary.
    if "/" in tail[0]:
        return source.with_split(tail[0], "/".join(tail[1:]))
    source.tree_tail = tuple(tail)
    return source


def _gitlab_ref_namespace(raw: str, query: dict[str, str]) -> str | None:
    """``refs/heads/`` or ``refs/tags/`` from GitLab's ``ref_type``; any other value refuses."""
    ref_type = query.get("ref_type")
    if ref_type is None:
        return None
    if ref_type not in ("heads", "tags"):
        raise _refuse(raw, "GitLab 'ref_type' must be 'heads' or 'tags'.")
    return f"refs/{ref_type}/"


def _ado_source(raw: str, parts: urllib.parse.SplitResult, base: str) -> WebSourceUrl:
    query = _query_pairs(raw, parts.query, _ADO_QUERY_KEYS, "Azure Repos")
    ref = None
    version = query.get("version")
    if version is not None:
        match = _ADO_VERSION_RE.match(version)
        if match is None:
            raise _refuse(
                raw,
                "Azure Repos 'version' must be GB<branch>, GT<tag> or GC<full commit SHA>.",
            )
        kind, ref = match.group(1), match.group(2)
        if kind == "GC" and not _FULL_SHA_RE.match(ref):
            raise _refuse(raw, "Azure Repos 'version=GC...' must carry a full commit SHA.")
        # Keep the namespace: a branch and a tag may share a name.
        if kind != "GC":
            ref = f"{_ADO_REF_NAMESPACES[kind]}{ref}"
    if ref is not None and parts.fragment:
        raise _refuse(raw, "the ref is given twice (in 'version=' and after '#').")
    subpath = None
    path_value = query.get("path")
    if path_value is not None:
        subpath = path_value.replace("\\", "/").strip("/") or None
    fragment = f"#{parts.fragment}" if parts.fragment else ""
    return WebSourceUrl(raw, base + parts.path + fragment, ref=ref, subpath=subpath)


def _split_web_url(raw: str) -> urllib.parse.SplitResult | None:
    lowered = raw.lower()
    if lowered.startswith(("https://", "http://")):
        return urllib.parse.urlsplit(raw)
    if lowered.startswith(("ssh://", "git@")) or "://" in raw:
        return None
    # Scheme-less ``github.com/o/r/tree/...`` and ``gitlab.com/g/r/-/tree/...``.
    host = raw.split("/", 1)[0]
    if "." not in host or ":" in host or "@" in host:
        return None
    return urllib.parse.urlsplit(f"https://{raw}")


def parse_web_source_url(raw: str, *, host_type: str | None = None) -> WebSourceUrl | None:
    """Read a GitHub/GitLab tree URL or an Azure Repos query URL.

    Returns ``None`` when *raw* is not one of these web forms, so the regular
    parser handles it. Raises ``ValueError`` for a web form APM cannot read
    exactly (a GitHub ``/blob/`` file page, a GitLab page other than
    ``/-/tree/``, an unknown query key or Azure ``version`` prefix).
    """
    stripped = raw.strip()
    screen_source(stripped)
    parts = _split_web_url(stripped)
    if parts is None or not parts.hostname:
        return None
    segments = [segment for segment in parts.path.split("/") if segment]
    base = f"{parts.scheme.lower()}://{parts.netloc}"
    if "_git" in segments:
        if not parts.query:
            return None
        return _ado_source(stripped, parts, base)

    has_gitlab_marker = "-" in segments
    has_github_marker = len(segments) >= 3 and segments[2] in ("tree", "blob")
    if not (has_gitlab_marker or has_github_marker):
        return None
    from ...core.host_providers import classify_host_provider

    kind = classify_host_provider(parts.hostname, host_type=host_type).kind
    if "-" in segments and (kind == "gitlab" or "tree" in segments):
        dash = segments.index("-")
        if dash >= 2 and segments[dash + 1 : dash + 2] == ["tree"] and len(segments) > dash + 2:
            query = _query_pairs(stripped, parts.query, _GITLAB_TREE_QUERY_KEYS, "GitLab tree")
            namespace = _gitlab_ref_namespace(stripped, query)
            repo_url = f"{base}/{'/'.join(segments[:dash])}"
            return _tree_source(stripped, repo_url, segments[dash + 2 :], parts.fragment, namespace)
        if kind == "gitlab":
            raise _refuse(
                stripped,
                "only GitLab '/-/tree/<ref>/<path>' pages name an installable source; "
                "use that page or the repository URL.",
            )
        return None
    if kind in _GITHUB_PROVIDER_KINDS and len(segments) >= 3 and segments[2] in ("tree", "blob"):
        if segments[2] == "blob":
            raise _refuse(
                stripped,
                "a '/blob/' URL points at one file; use the '/tree/<ref>/<path>' URL "
                "of the skill or package directory.",
            )
        if len(segments) == 3:
            raise _refuse(stripped, "the '/tree/' URL has no ref after it.")
        if parts.query:
            raise _refuse(stripped, "a GitHub tree URL takes no query parameters.")
        repo_url = f"{base}/{segments[0]}/{segments[1]}"
        return _tree_source(stripped, repo_url, segments[3:], parts.fragment)
    return None


def split_tree_tail(source: WebSourceUrl, ref_names: set[str]) -> WebSourceUrl:
    """Split an ambiguous tree tail at the longest ref the remote advertises.

    A full commit SHA in the ref position is accepted when no advertised ref
    matches. Anything else is refused: the split is never guessed.
    """
    tail = source.tree_tail
    for end in range(len(tail), 0, -1):
        candidate = "/".join(tail[:end])
        if candidate in ref_names:
            return source.with_split(candidate, "/".join(tail[end:]) or None)
    if source.ref_namespace is None and _FULL_SHA_RE.match(tail[0]):
        return source.with_split(tail[0], "/".join(tail[1:]) or None)
    raise ValueError(
        f"No branch or tag on the remote matches the ref in '{_preview(source.raw)}'. "
        "Check the URL, or use the object form "
        "'git: <repo-url>' + 'ref: <ref>' + 'path: <path>'."
    )
