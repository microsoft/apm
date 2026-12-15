"""Pure helper functions for parsing and sorting git remote references.

These are stateless utilities extracted from GitHubPackageDownloader to
improve module cohesion.  They accept data in and return data out with
no side effects.
"""

import re
from collections.abc import Iterable

from ..models.apm_package import GitReferenceType, RemoteRef

_DUMB_HTTP_REFUSAL = "is this a git repository?"


def is_not_git_endpoint_error(text: str) -> bool:
    """Whether a git failure says the server's ``info/refs`` was no ref listing (#5620)."""
    return _DUMB_HTTP_REFUSAL in (text or "")


def not_git_endpoint_message(
    dependency: str, host: str, repo_url: str, *, empty_clone: bool = False
) -> str:
    """The named error for a Git host that answered without a ref listing (#5620).

    An *empty_clone* may also be a repository without commits, so it says so.
    """
    if empty_clone:
        what = (
            f"{host} returned no commits for {repo_url} (empty repository or not a Git "
            "endpoint): the repository is empty, or the server did not answer as a Git "
            "smart-HTTP endpoint (for example an HTML login or proxy page)"
        )
    else:
        what = (
            f"{host} returned no Git refs for {repo_url}; the server did not answer as a "
            "Git smart-HTTP endpoint (for example an HTML login or proxy page)"
        )
    return (
        f"Could not resolve {dependency}: {what}. Check the repository URL and any "
        f"proxy in front of {host}."
    )


class RemoteRefParseError(RuntimeError):
    """Raised when git ls-remote output cannot be safely interpreted."""


_REMOTE_SHA_RE = re.compile(r"^[a-fA-F0-9]{40}$")
_INVALID_REF_CHARS = frozenset(" ~^:?*[\\")


def _is_peeled_ref(refname: str) -> bool:
    """Return whether an ls-remote record is a peeled tag reference."""
    return refname.endswith("^{}")


def _is_valid_tag_refname(refname: str) -> bool:
    """Return whether *refname* follows Git's tag refname restrictions."""
    if not refname.startswith("refs/tags/"):
        return False
    tag_name = refname.removeprefix("refs/tags/")
    if not tag_name or tag_name == "@" or tag_name.endswith("."):
        return False
    if ".." in tag_name or "@{" in tag_name or "//" in tag_name:
        return False
    if any(ord(char) < 32 or ord(char) == 127 or char in _INVALID_REF_CHARS for char in tag_name):
        return False
    components = tag_name.split("/")
    return all(
        component and not component.startswith(".") and not component.casefold().endswith(".lock")
        for component in components
    )


def validate_ls_remote_tag_output(output: str) -> None:
    """Reject malformed output from ``git ls-remote --tags``.

    An empty response is valid for a repository without tags. Any nonempty
    response must use the documented SHA-and-tag-ref wire format; otherwise a
    revision-pin refresh must fail rather than treating transport corruption as
    a missing release tag.
    """
    if output == "":
        return

    plain_tags: set[str] = set()
    peeled_tags: set[str] = set()
    records: dict[str, str] = {}
    for line in output.splitlines():
        if not line.strip():
            raise RemoteRefParseError("Malformed git ls-remote tag output.")
        parts = line.split("\t")
        if len(parts) != 2:
            raise RemoteRefParseError("Malformed git ls-remote tag output.")
        raw_sha, raw_refname = parts
        if raw_sha != raw_sha.strip() or raw_refname != raw_refname.strip():
            raise RemoteRefParseError("Malformed git ls-remote tag output.")
        sha, refname = raw_sha, raw_refname
        if not _REMOTE_SHA_RE.fullmatch(sha) or sha == "0" * 40 or refname in records:
            raise RemoteRefParseError("Malformed git ls-remote tag output.")
        records[refname] = sha
        is_peeled = _is_peeled_ref(refname)
        base_refname = refname[:-3] if is_peeled else refname
        if not _is_valid_tag_refname(base_refname):
            raise RemoteRefParseError("Malformed git ls-remote tag output.")
        tag_name = base_refname.removeprefix("refs/tags/")
        if is_peeled:
            peeled_tags.add(tag_name)
        else:
            plain_tags.add(tag_name)
    if peeled_tags - plain_tags:
        raise RemoteRefParseError("Malformed git ls-remote tag output.")


def tag_commit_shas(
    records: Iterable[tuple[str, str]],
) -> tuple[dict[str, str], frozenset[str]]:
    """Resolve ``git ls-remote`` tag records to the commits they name.

    ``records`` are ``(sha, refname)`` pairs in output order. For an annotated
    or signed tag git emits two records::

        <tag-object-sha>   refs/tags/v1.0.0
        <commit-sha>       refs/tags/v1.0.0^{}

    A checkout of the tag lands on the commit, so the ``^{}`` record wins and
    adds no refname of its own; a lightweight tag keeps its only SHA.

    Returns ``(commits, annotated)``: ``commits`` maps each ``refs/tags/<name>``
    to its commit SHA in first-seen order, and ``annotated`` holds the
    refnames that had a ``^{}`` record. Records outside ``refs/tags/`` are
    ignored. This is the one place that interprets ``^{}`` records; the
    dependency resolver and the marketplace builder both read tags through it.
    """
    commits: dict[str, str] = {}
    annotated: set[str] = set()
    for sha, refname in records:
        if not refname.startswith("refs/tags/"):
            continue
        if _is_peeled_ref(refname):
            # Dereferenced commit -- overwrite with the real commit SHA.
            #
            # SECURITY INVARIANT (load-bearing, do not weaken): only
            # ANNOTATED tags emit this peeled ``^{}`` line, so the
            # presence of a peeled ref is our sole signal for
            # ``annotated=True``. The revision-pin resolver
            # (find_latest_annotated_tag) accepts ONLY annotated tags and
            # rejects branches and lightweight tags fail-closed, so a
            # branch or lightweight tag named like a release can never
            # masquerade as a SHA-pin update target. A transport that
            # suppressed peeled refs would misclassify a genuine annotated
            # tag as lightweight. Revision-pin updates then retain the
            # current SHA rather than selecting an unverified target, which
            # is the safe direction. Any future edit here that marks a
            # non-peeled ref as annotated would break this anti-spoofing
            # fence.
            refname = refname[:-3]
            commits[refname] = sha
            annotated.add(refname)
        else:
            # Only store if we haven't seen the deref line yet.
            commits.setdefault(refname, sha)
    return commits, frozenset(annotated)


_BRANCH_OR_TAG = ("refs/heads/", "refs/tags/")


def refuse_non_branch_ref(ref: str, where: str) -> None:
    """Refuse a fully spelled ref outside ``refs/heads/`` and ``refs/tags/``.

    Raises:
        RuntimeError: *ref* names another namespace (for example a review ref).
    """
    if ref.startswith("refs/") and not ref.startswith(_BRANCH_OR_TAG):
        raise RuntimeError(
            f"Ref '{ref}' for {where} is not a branch or tag. "
            "Use a branch, a tag, or a commit SHA reachable from one."
        )


ABBREVIATED_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,39}$")


def exact_branch_or_tag_sha(records: Iterable[tuple[str, str]], ref: str, where: str) -> str:
    """Return the commit *ref* names among ``git ls-remote`` ``(sha, refname)`` records.

    *ref* resolves only to ``refs/heads/<ref>`` or ``refs/tags/<ref>`` (or to
    itself when spelled in full under one of them); an annotated tag resolves
    to its commit. There is no tail match and no fallback to another record.

    Raises:
        RuntimeError: *ref* is no branch or tag of the origin, or a short
            name is both a branch and a tag.
    """
    records = list(records)
    known = {name: sha for sha, name in records if name.startswith("refs/heads/")}
    known.update(tag_commit_shas(records)[0])
    wanted = (
        (ref,) if ref.startswith(_BRANCH_OR_TAG) else tuple(f"{p}{ref}" for p in _BRANCH_OR_TAG)
    )
    matches = {name: known[name] for name in wanted if name in known}
    if len(matches) > 1:
        both = " and ".join(sorted(matches))
        raise RuntimeError(
            f"Ref '{ref}' for {where} is ambiguous: it names both {both}. "
            "Spell it in full as refs/heads/<name> or refs/tags/<name>."
        )
    if not matches:
        if ABBREVIATED_SHA_RE.match(ref):
            raise RuntimeError(
                f"Could not resolve ref '{ref}' for {where}: this host cannot expand an "
                "abbreviated commit SHA. Use the full 40-character SHA, or a branch or tag."
            )
        raise RuntimeError(
            f"Could not resolve ref '{ref}' for {where}: it is not a branch or tag "
            "of the origin. Use a branch, a tag, or a commit SHA reachable from one."
        )
    return next(iter(matches.values()))


_FULL_COMMIT_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
# ``git ls-remote --symref <url> HEAD_LISTING_PATTERNS``: branches, tags and HEAD.
HEAD_LISTING_PATTERNS = ("HEAD", "refs/heads/*", "refs/tags/*")


class RefListing(list):
    """Branch and tag refs of one listing, plus the default branch (name and tip) it named."""

    def __init__(
        self,
        refs: Iterable[RemoteRef],
        default_branch_commit: str | None,
        default_branch_name: str | None = None,
    ) -> None:
        super().__init__(refs)
        self.default_branch_commit = default_branch_commit
        self.default_branch_name = default_branch_name if default_branch_commit else None


def default_branch_commit(output: str) -> str | None:
    """The tip of the branch ``HEAD`` names in ``git ls-remote --symref`` output."""
    branch = default_branch(output)
    return branch[1] if branch else None


def default_branch(output: str) -> tuple[str, str] | None:
    """``(branch name, tip)`` of the branch ``HEAD`` names in ``git ls-remote --symref`` output.

    ``None`` when ``HEAD`` is not a symref to a listed branch at the commit
    ``HEAD`` itself is listed at (an empty or detached origin).
    """
    target = head = None
    tips: dict[str, str] = {}
    for line in output.splitlines():
        left, sep, name = line.partition("\t")
        if not sep:
            continue
        left, name = left.strip(), name.strip()
        if name == "HEAD" and left.startswith("ref: "):
            target = left[len("ref: ") :].strip()
        elif name == "HEAD":
            head = left.lower()
        elif name.startswith("refs/heads/"):
            tips[name] = left.lower()
    if not target or not target.startswith("refs/heads/") or not head:
        return None
    if tips.get(target) != head or not _FULL_COMMIT_RE.match(head):
        return None
    return target[len("refs/heads/") :], head


def parse_ls_remote_output(output: str) -> list[RemoteRef]:
    """Parse ``git ls-remote --tags --heads`` output into RemoteRef objects.

    Format per line: ``<sha>\\t<refname>``

    Tags take the commit SHA :func:`tag_commit_shas` resolves for them, so an
    annotated tag carries its peeled commit and ``annotated=True``.

    Args:
        output: Raw stdout from ``git ls-remote``.

    Returns:
        Unsorted list of RemoteRef.
    """
    tag_records: list[tuple[str, str]] = []
    branches: list[RemoteRef] = []

    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split("\t", 1)
        if len(parts) != 2:
            continue
        sha, refname = parts[0].strip(), parts[1].strip()

        if refname.startswith("refs/tags/"):
            tag_records.append((sha, refname))
        elif refname.startswith("refs/heads/"):
            branch_name = refname[len("refs/heads/") :]
            branches.append(
                RemoteRef(
                    name=branch_name,
                    ref_type=GitReferenceType.BRANCH,
                    commit_sha=sha,
                )
            )

    commits, annotated_tags = tag_commit_shas(tag_records)
    tag_refs = [
        RemoteRef(
            name=refname[len("refs/tags/") :],
            ref_type=GitReferenceType.TAG,
            commit_sha=sha,
            annotated=refname in annotated_tags,
        )
        for refname, sha in commits.items()
    ]
    return tag_refs + branches


def semver_sort_key(name: str):
    """Return a sort key for semver-like tag names (descending).

    Non-semver tags sort after all semver tags, alphabetically.
    """
    clean = name.lstrip("vV")
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)(.*)", clean)
    if m:
        # Negate for descending order within the first group
        return (0, -int(m.group(1)), -int(m.group(2)), -int(m.group(3)), m.group(4))
    return (1, name)


def sort_remote_refs(refs: list[RemoteRef]) -> list[RemoteRef]:
    """Sort refs: tags first (semver descending), then branches alphabetically."""
    tags = [r for r in refs if r.ref_type == GitReferenceType.TAG]
    branches = [r for r in refs if r.ref_type == GitReferenceType.BRANCH]
    tags.sort(key=lambda r: semver_sort_key(r.name))
    branches.sort(key=lambda r: r.name)
    return tags + branches
