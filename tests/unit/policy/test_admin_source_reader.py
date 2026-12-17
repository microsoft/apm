"""The trusted admin-file reader (#3703 slice 2): only ENOENT means absent."""

from __future__ import annotations

import errno
import os

import pytest

from apm_cli.policy import admin_source

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-trust-policy-outcome"),
]


@pytest.mark.parametrize("code", [errno.EACCES, errno.EPERM, errno.EIO])
def test_an_unreadable_admin_path_is_refused_never_absent(tmp_path, code: int) -> None:
    failure = admin_source._open_failure(OSError(code, os.strerror(code)), tmp_path / "p.yml")

    assert isinstance(failure, admin_source.AdminPolicyRefused), failure
    assert not isinstance(failure, admin_source.AdminFileAbsent)


def test_only_enoent_is_absent(tmp_path) -> None:
    failure = admin_source._open_failure(OSError(errno.ENOENT, "gone"), tmp_path / "p.yml")

    assert isinstance(failure, admin_source.AdminFileAbsent), failure


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_the_reader_returns_the_checked_bytes(tmp_path) -> None:
    policy = tmp_path / "policy.yml"
    policy.write_bytes(b"name: admin\nversion: '1.0'\n")
    policy.chmod(0o644)

    assert admin_source.read_trusted(policy, system=False) == policy.read_bytes()


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_the_admin_identity_changes_when_an_ancestor_changes(tmp_path, monkeypatch) -> None:
    """The identity covers every local extends ancestor, not only the leaf file."""
    leaf, parent = tmp_path / "admin.yml", tmp_path / "parent.yml"
    leaf.write_text("name: admin\nversion: '1.0'\nextends: ./parent.yml\n", encoding="utf-8")
    parent.write_text("name: parent\nversion: '1.0'\n", encoding="utf-8")
    for path in (leaf, parent):
        path.chmod(0o644)
    monkeypatch.setenv(admin_source.SEAM_ENV, str(leaf))
    before = admin_source.admin_identity()

    parent.write_text("name: parent\nversion: '1.0'\nenforcement: block\n", encoding="utf-8")

    after = admin_source.admin_identity()
    assert len(before) == 2 and before[0] == after[0] and before[1] != after[1], (before, after)


_ADVICE = ("set APM_POLICY_DISABLE", "use --no-policy", "pass --no-policy", "to bypass")


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
@pytest.mark.parametrize("bypass", ["flag", "env"])
def test_the_bypass_refusal_refuses_and_never_advises_a_bypass(
    tmp_path, monkeypatch, bypass: str
) -> None:
    """bypass_refusal is allowlisted to name the bypass it refuses; its text stays a
    refusal naming the admin file, never advice (QL rule (e) on #6724)."""
    admin = tmp_path / "admin-policy.yml"
    admin.write_text("name: admin\nversion: '1.0'\nrequired: true\n", encoding="utf-8")
    admin.chmod(0o644)
    monkeypatch.setenv(admin_source.SEAM_ENV, str(admin))

    line = admin_source.bypass_refusal(no_policy=bypass == "flag", disabled_by_env=bypass == "env")

    assert line is not None and "is refused" in line, line
    assert f"test seam: {admin}" in line and "Only an administrator" in line, line
    assert not [advice for advice in _ADVICE if advice in line.lower()], line


@pytest.mark.parametrize(
    ("outcomes", "expected"),
    [
        (("found", "found"), "found"),
        (("cached_stale", "found"), "cached_stale"),
        (("found", "cached_stale"), "cached_stale"),
        (("empty", "empty"), "found"),
    ],
)
def test_a_merged_outcome_is_stale_exactly_when_a_layer_is(outcomes, expected) -> None:
    """The single merge owner: stale iff any layer is cached_stale (what _compose_one's
    'stale is not None' tested); otherwise judged on the merged policy alone."""
    from apm_cli.policy.discovery_support import merged_outcome
    from apm_cli.policy.parser import load_policy

    merged, _ = load_policy("name: m\nversion: '1.0'\ndependencies:\n  deny: ['x/y']\n")

    assert merged_outcome(merged, outcomes) == expected


@pytest.mark.skipif(os.name == "nt", reason="POSIX links")
def test_a_link_loop_above_the_admin_file_is_refused_not_a_crash(tmp_path) -> None:
    (tmp_path / "loop").symlink_to("loop", target_is_directory=True)

    with pytest.raises(admin_source.AdminPolicyRefused, match="too many levels of links"):
        admin_source.read_trusted(tmp_path / "loop" / "admin.yml", system=False)


def test_an_absent_admin_file_costs_no_open(tmp_path, monkeypatch) -> None:
    """No admin file: one lstat, no open (the install-noop budget's invariant)."""
    opened = []
    real_open = os.open
    monkeypatch.setattr(os, "open", lambda *a, **k: opened.append(a[0]) or real_open(*a, **k))

    with pytest.raises(admin_source.AdminFileAbsent):
        admin_source.read_trusted(tmp_path / "apm" / "policy.yml", system=True)

    assert opened == [], opened


@pytest.mark.skipif(os.name == "nt", reason="POSIX links")
def test_a_dangling_link_at_the_admin_path_is_refused_never_absent(tmp_path) -> None:
    (tmp_path / "policy.yml").symlink_to(tmp_path / "gone.yml")

    with pytest.raises(admin_source.AdminPolicyRefused, match="is a link") as raised:
        admin_source.read_trusted(tmp_path / "policy.yml", system=False)

    assert not isinstance(raised.value, admin_source.AdminFileAbsent)


@pytest.mark.skipif(os.name == "nt", reason="POSIX walk")
def test_a_failing_anchor_reopen_is_refused_and_never_closes_twice(tmp_path, monkeypatch) -> None:
    """An absolute link target restarts the walk at /: if that open fails, the reader
    refuses (no traceback) and closes each descriptor once (#6724 R9)."""
    real = tmp_path / "real"
    real.mkdir()
    (real / "policy.yml").write_text("name: admin\nversion: '1.0'\n", encoding="utf-8")
    (tmp_path / "abs").symlink_to(real, target_is_directory=True)
    real_open, real_close, live, twice, anchors = os.open, os.close, set(), [], []

    def opening(path, flags, *args, **kwargs):
        if str(path) == "/" and "dir_fd" not in kwargs:
            anchors.append(path)
            if len(anchors) == 2:
                raise PermissionError(13, "denied", "/")
        fd = real_open(path, flags, *args, **kwargs)
        live.add(fd)
        return fd

    def closing(fd):
        if fd not in live:
            twice.append(fd)
        live.discard(fd)
        real_close(fd)

    monkeypatch.setattr(os, "open", opening)
    monkeypatch.setattr(os, "close", closing)

    with pytest.raises(admin_source.AdminPolicyRefused):
        admin_source.read_trusted(tmp_path / "abs" / "policy.yml", system=False)

    assert twice == [], twice


_ROOT = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() != 0, reason="only root can hand a link to another owner"
)


@_ROOT
@pytest.mark.parametrize("link_owner", [0, 65534])
def test_a_link_in_a_shared_sticky_directory_must_be_a_trusted_owners(
    tmp_path, link_owner: int
) -> None:
    """Anyone may create a link in /tmp-like directories: there the link's own owner
    must be trusted, or the reader refuses (#6724 R7)."""
    real = tmp_path / "real"
    real.mkdir()
    (real / "policy.yml").write_text("name: admin\nversion: '1.0'\n", encoding="utf-8")
    shared = tmp_path / "shared"
    shared.mkdir()
    link = shared / "dir"
    link.symlink_to("../real", target_is_directory=True)
    os.lchown(link, link_owner, link_owner)
    shared.chmod(0o1777)

    if link_owner == 0:
        assert admin_source.read_trusted(link / "policy.yml", system=False)
    else:
        with pytest.raises(admin_source.AdminPolicyRefused, match="another user placed"):
            admin_source.read_trusted(link / "policy.yml", system=False)


@pytest.mark.skipif(os.name == "nt", reason="POSIX walk")
def test_one_invocation_reads_each_admin_chain_file_once(tmp_path, monkeypatch) -> None:
    """The layer reads and the chain are one snapshot per invocation: discovery, the
    bypass check and the verdict identity share the same bytes (#6724 R10, L1)."""
    from apm_cli.core.invocation_memo import invocation_scope

    leaf, parent = tmp_path / "admin.yml", tmp_path / "parent.yml"
    leaf.write_text("name: admin\nversion: '1.0'\nextends: ./parent.yml\n", encoding="utf-8")
    parent.write_text("name: parent\nversion: '1.0'\n", encoding="utf-8")
    monkeypatch.setenv(admin_source.SEAM_ENV, str(leaf))
    opened, real_open = [], os.open

    def opening(path, flags, *args, **kwargs):
        opened.append(os.fspath(path))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", opening)

    with invocation_scope():
        admin_source.discover_admin_layer(tmp_path, no_cache=False, cache_only=False)
        admin_source.required_admin_file()
        identity = admin_source.admin_identity()

    assert opened.count("admin.yml") == 1 and opened.count("parent.yml") == 1, opened
    assert len(identity) == 2, identity


@pytest.mark.skipif(os.name == "nt", reason="POSIX walk")
def test_a_read_failure_after_open_is_refused_never_left_to_discovery(
    tmp_path, monkeypatch
) -> None:
    """An EIO from fstat or read on the checked descriptor refuses the admin file, so a
    required layer never falls to discovery's warn-default route (#6724 T3)."""
    policy = tmp_path / "policy.yml"
    policy.write_text("name: admin\nversion: '1.0'\nrequired: true\n", encoding="utf-8")
    real_fstat = os.fstat

    def failing(fd):
        info = real_fstat(fd)
        if __import__("stat").S_ISREG(info.st_mode):
            raise OSError(5, "Input/output error")
        return info

    monkeypatch.setattr(os, "fstat", failing)

    with pytest.raises(admin_source.AdminPolicyRefused, match="cannot be read"):
        admin_source.read_trusted(policy, system=False)


@pytest.mark.parametrize("value", ['"true"', "1", '"yes"', "!!bool invalid"])
def test_a_required_that_is_not_a_bool_is_refused_never_optional(tmp_path, value: str) -> None:
    """'required' must be a real bool: a string, an int or a bad tag is a malformed
    admin setting, refused, never read as optional (#6724 T4, T7)."""
    policy = tmp_path / "policy.yml"
    policy.write_text(f"name: admin\nversion: '1.0'\nrequired: {value}\n", encoding="utf-8")
    policy.chmod(0o644)

    with pytest.raises(admin_source.AdminPolicyRefused):
        admin_source._parse(policy, policy.read_bytes(), __import__("yaml"))


@pytest.mark.parametrize("ref", ["./defaults/base.yml", "../defaults/base.yml"])
def test_a_nested_local_extends_is_accepted(tmp_path, ref: str) -> None:
    """A local path is never read as a host '.' or '..' (#6724 T5)."""
    policy = tmp_path / "policy.yml"
    document = {"name": "admin", "version": "1.0", "extends": ref}

    admin_source._refuse_host_qualified_extends(policy, document)


def test_the_admin_merge_keeps_both_layers_warnings() -> None:
    """A partial-enforcement warning on the machine policy survives any policy composed
    on top of it (#6724 T8)."""
    from apm_cli.policy.discovery_support import PolicyFetchResult
    from apm_cli.policy.parser import load_policy_text

    policy, _ = load_policy_text("name: p\nversion: '1.0'\n")
    admin = PolicyFetchResult(policy=policy, source="admin", outcome="found", warnings=["a"])
    child = PolicyFetchResult(policy=policy, source="org", outcome="found", warnings=["c"])

    assert admin_source._merge_admin(admin, child).warnings == ["a", "c"]


@pytest.mark.skipif(
    os.name == "nt",
    reason="POSIX modes (a tmp seam fails the Windows ACL check); the Windows twin is "
    "test_admin_policy_windows_acl::test_a_nul_in_an_admin_extends_refuses_the_layer_on_windows",
)
def test_a_nul_in_an_admin_extends_refuses_the_layer(tmp_path, monkeypatch) -> None:
    """An extends with an embedded NUL passes the local-path shape but no OS can open
    it: the layer is refused and the identity still computes (#6724 review)."""
    leaf = tmp_path / "admin.yml"
    leaf.write_text('name: admin\nversion: "1.0"\nextends: "./bad\\0.yml"\n', encoding="utf-8")
    leaf.chmod(0o644)
    monkeypatch.setenv(admin_source.SEAM_ENV, str(leaf))

    _policy, failure = admin_source.discover_admin_layer(tmp_path, no_cache=False, cache_only=False)

    assert failure is not None and failure.policy is None, failure
    assert any(entry.startswith("unusable ") for entry in admin_source.admin_identity())


@pytest.mark.skipif(
    os.name == "nt",
    reason="POSIX modes (a tmp seam fails the Windows ACL check); the Windows twin is "
    "test_admin_policy_windows_acl::"
    "test_a_failing_lower_discovery_never_discards_the_admin_layer_on_windows",
)
def test_a_failing_lower_discovery_never_discards_the_admin_layer(tmp_path, monkeypatch) -> None:
    """A lower-layer discovery error routes instead of escaping, so the loaded admin
    deny still applies or the command blocks (#6724 review)."""
    admin = tmp_path / "admin.yml"
    admin.write_text(
        "name: admin\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny: ['acme/x']\n",
        encoding="utf-8",
    )
    admin.chmod(0o644)
    monkeypatch.setenv(admin_source.SEAM_ENV, str(admin))

    def failing(project_root, **_options):
        raise OSError(28, "No space left on device")

    result = admin_source.with_admin_layer(failing)(tmp_path, no_cache=False, cache_only=False)

    blocks = result.policy is None and result.outcome == "cache_miss_fetch_fail"
    denies = result.policy is not None and "acme/x" in result.policy.dependencies.effective_deny
    assert blocks or denies, result


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes (a tmp seam fails the Windows ACL check)")
@pytest.mark.parametrize("outcome", ["cache_miss_fetch_fail", "malformed"])
def test_an_org_policy_that_failed_without_blocking_is_still_reported_under_the_admin_layer(
    tmp_path, monkeypatch, outcome: str
) -> None:
    """#6724 M2: under fetch_failure_default warn, an org policy that failed to load used
    to vanish beneath a loaded admin layer, so the command never warned that the org's
    restrictions were not applied. The failure stays in unavailable_sources, routed
    as the unresolved warning, while the admin deny is still enforced."""
    from apm_cli.policy.discovery_support import PolicyFetchResult
    from apm_cli.policy.outcome_routing import classify_discovery_outcome

    admin = tmp_path / "admin.yml"
    admin.write_text("name: admin\nversion: '1.0'\ndependencies:\n  deny: ['acme/x']\n")
    admin.chmod(0o644)
    monkeypatch.setenv(admin_source.SEAM_ENV, str(admin))

    def failing(project_root, **_options):
        return PolicyFetchResult(source="org:acme/.github", outcome=outcome, error="unreachable")

    result = admin_source.with_admin_layer(failing)(tmp_path, no_cache=False, cache_only=False)
    route = classify_discovery_outcome(result, fetch_failure_default="warn")

    assert result.policy is not None and "acme/x" in result.policy.dependencies.effective_deny
    assert [failed.source for failed in result.unavailable_sources] == ["org:acme/.github"]
    assert route.unresolved and not route.blocks, route


def test_the_admin_merge_names_both_sources_and_drops_partial_attribution() -> None:
    """#6724 M3: the merge kept only the child's chain_sources and rule_origins, so
    structured audit output could omit the machine policy and attribute its rules to
    the child. Both layers' sources are named, in merge order, and the evidence that
    covers only the child is cleared, as explicit composition does."""
    from apm_cli.policy.attribution import RuleOrigins
    from apm_cli.policy.discovery_support import PolicyFetchResult
    from apm_cli.policy.parser import load_policy_text

    policy, _ = load_policy_text("name: p\nversion: '1.0'\n")
    admin = PolicyFetchResult(policy=policy, source="admin policy", outcome="found")
    child = PolicyFetchResult(
        policy=policy,
        source="file:./allow.yml",
        outcome="found",
        chain_sources=["./allow.yml"],
        rule_origins=RuleOrigins(size=1, rules={}),
    )

    merged = admin_source._merge_admin(admin, child)

    assert merged.chain_sources == ["admin policy", "./allow.yml"], merged.chain_sources
    assert merged.rule_origins is None


class _EntryFails(int):
    """An ACL whose entry walk fails with this errno (not the end-of-entries EINVAL)."""


class _FakeAclLibc:
    """The macOS ACL calls, answered per inode; every decision in _mac_acl runs for
    real (errno mapping, entry walk, tag check), only the OS calls are replaced. As
    Darwin's libc does, the end of the entries is -1 with errno EINVAL."""

    def __init__(self, acls: dict[int, object]) -> None:
        self.acls, self.asked = acls, []

    def acl_get_fd_np(self, fd: int, kind: int):
        import ctypes

        inode = os.fstat(fd).st_ino
        self.asked.append(inode)
        found = self.acls.get(inode, errno.ENOENT)
        if isinstance(found, int) and not isinstance(found, _EntryFails):
            ctypes.set_errno(found)
            return None
        return inode

    def acl_get_entry(self, acl, which, entry) -> int:
        import ctypes

        tags = self.acls[acl]
        if isinstance(tags, _EntryFails):
            ctypes.set_errno(int(tags))
            return -1
        # The entry handle is index + 1: a NULL c_void_p reads back as None.
        index = 0 if which == 0 else entry.contents.value
        if index >= len(tags):
            ctypes.set_errno(errno.EINVAL)
            return -1
        entry.contents.value = index + 1
        self._current = (acl, index)
        return 0

    def acl_get_tag_type(self, entry, tag) -> int:
        acl, index = self._current
        tag.contents.value = self.acls[acl][index][0]
        return 0

    def acl_get_qualifier(self, entry):
        _acl, index = self._current
        return 1 + index  # a handle to the entry's principal

    def mbr_uuid_to_id(self, qualifier, ident, kind) -> int:
        acl, _index = self._current
        _tag, kind.contents.value, ident.contents.value = self.acls[acl][qualifier - 1]
        return 0

    def acl_free(self, acl) -> int:
        return 0


_ALLOW, _DENY = 1, 2
_UID, _GID = 0, 1
# An account that is neither root nor the seam owner (the euid): a fixed uid such as 501
# is the seam owner on a default macOS install, whose ALLOW rightly grants nothing new.
_EUID = os.geteuid() if hasattr(os, "geteuid") else 501  # the cells skip on nt
_OTHER_UID = next(uid for uid in (_EUID + 1000, 1) if uid not in (0, _EUID))
_USER_ALLOW, _DENY_EVERYONE = (_ALLOW, _UID, _OTHER_UID), (_DENY, _GID, 12)


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
@pytest.mark.parametrize(
    ("where", "acl", "refused"),
    [
        pytest.param("file", [_USER_ALLOW], "extended access control list", id="file-allow"),
        pytest.param(
            "folder", [_DENY_EVERYONE, _USER_ALLOW], "extended access control", id="folder-allow"
        ),
        pytest.param("file", [_DENY_EVERYONE], None, id="deny-only"),
        # QL: an ALLOW naming a principal the walk trusts grants nothing new.
        pytest.param("file", [(_ALLOW, _GID, 80)], None, id="admin-group-allow"),
        pytest.param("file", [(_ALLOW, _UID, 0)], None, id="root-allow"),
        pytest.param("file", [(_ALLOW, _UID, _EUID)], None, id="seam-owner-allow"),
        pytest.param("file", [(_ALLOW, _GID, 20)], "non-administrator", id="staff-allow"),
        pytest.param("file", [(_ALLOW, _GID, 12)], "non-administrator", id="everyone-allow"),
        pytest.param("file", errno.ENOENT, None, id="no-acl"),
        pytest.param("file", errno.EOPNOTSUPP, None, id="no-acl-support"),
        pytest.param("file", errno.EIO, "cannot have its access control list", id="eio"),
        # #6835 Copilot (security): an entry walk that fails is refused, never read as
        # the end of the entries (EINVAL, accepted above by every allow-free list).
        pytest.param(
            "file", _EntryFails(errno.EIO), "cannot have its access control list", id="entry-eio"
        ),
        pytest.param("folder", [], None, id="empty-acl"),
    ],
)
def test_a_macos_extended_acl_that_grants_access_is_refused(
    tmp_path, monkeypatch, where, acl, refused
) -> None:
    """#6724 S1: on macOS a 0644 file an administrator owns can still let a user write
    it through an extended ACL. An ALLOW entry on the file or any folder above it
    refuses; DENY entries, no ACL and a volume without ACL support (ENOTSUP) are
    accepted, and so is an ALLOW for root or an administrator group (wheel, admin);
    any other failure refuses. Cost: one acl_get_fd_np per checked descriptor, the
    calls bound once per process."""
    import sys

    from apm_cli.policy import _mac_acl

    policy = tmp_path / "policy.yml"
    policy.write_bytes(b"name: admin\nversion: '1.0'\n")
    policy.chmod(0o644)
    target = policy if where == "file" else tmp_path
    libc = _FakeAclLibc({target.stat().st_ino: acl})
    monkeypatch.setattr(_mac_acl, "_libc", lambda: libc)
    monkeypatch.setattr(sys, "platform", "darwin")

    if refused is None:
        assert admin_source.read_trusted(policy, system=False) == policy.read_bytes()
    else:
        with pytest.raises(admin_source.AdminPolicyRefused, match=refused) as caught:
            admin_source.read_trusted(policy, system=False)
        assert str(target) in str(caught.value), caught.value
    # Every checked descriptor is asked: each folder from / down, then the file.
    assert policy.stat().st_ino in libc.asked or refused is not None
    assert tmp_path.stat().st_ino in libc.asked, libc.asked


@pytest.mark.skipif(os.name == "nt", reason="POSIX leaf opens")
def test_the_record_inputs_open_each_admin_chain_file_once(tmp_path, monkeypatch) -> None:
    """#6724 thread FLikj: ``admin_record_inputs`` serves ``_identity_of`` and
    ``_governed_of`` from one snapshot, but ``setdefault`` built its default chain even
    on a hit, so every file of a present admin chain was walked and opened twice per
    replay or settlement. Each chain file is opened once per call; a second call (no
    shared cache across calls) opens each again. Cost: one open per chain file."""
    admin = tmp_path / "admin"
    admin.mkdir()
    (admin / "parent.yml").write_text(
        "name: parent\nversion: '1.0'\nunmanaged_files:\n  directories: [shared]\n",
        encoding="utf-8",
    )
    (admin / "policy.yml").write_text(
        "name: admin\nversion: '1.0'\nextends: ./parent.yml\n", encoding="utf-8"
    )
    for path in admin.iterdir():
        path.chmod(0o644)
    monkeypatch.setenv(admin_source.SEAM_ENV, str(admin / "policy.yml"))
    names = {"policy.yml", "parent.yml"}
    opened: list[str] = []
    real_open = os.open

    def counting_open(path, *args, **kwargs):
        if os.path.basename(os.fsdecode(path)) in names:
            opened.append(os.path.basename(os.fsdecode(path)))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", counting_open)

    identity, governed = admin_source.admin_record_inputs()
    first = sorted(opened)
    opened.clear()
    admin_source.admin_record_inputs()

    assert len(identity) == 2 and governed == ("shared",), (identity, governed)
    assert first == ["parent.yml", "policy.yml"], first
    assert sorted(opened) == ["parent.yml", "policy.yml"], opened


@pytest.mark.skipif(
    os.name == "nt",
    reason="POSIX directory links; Windows resolves '..' lexically before the filesystem",
)
def test_an_admin_extends_through_a_link_then_dotdot_reads_the_parent_the_os_reads(
    tmp_path, monkeypatch
) -> None:
    """#6734 SECURITY (Copilot admin_source:402): ``alias/../parent.yml`` climbs from
    the alias's real target, as the OS resolves it. A lexical collapse would read a
    different policy than the one the path names."""
    inner = tmp_path / "target" / "inner"
    inner.mkdir(parents=True)
    (tmp_path / "alias").symlink_to(inner, target_is_directory=True)
    for where, package in ((tmp_path / "target", "org/physical"), (tmp_path, "org/lexical")):
        parent = where / "parent.yml"
        parent.write_text(
            f'name: parent\nversion: "1.0"\ndependencies:\n  deny: ["{package}"]\n',
            encoding="utf-8",
        )
        parent.chmod(0o644)
    leaf = tmp_path / "admin.yml"
    leaf.write_text(
        'name: admin\nversion: "1.0"\nextends: "./alias/../parent.yml"\n', encoding="utf-8"
    )
    leaf.chmod(0o644)
    monkeypatch.setenv(admin_source.SEAM_ENV, str(leaf))

    policy, failure = admin_source.discover_admin_layer(tmp_path, no_cache=False, cache_only=False)

    assert failure is None, failure
    denied = set(policy.policy.dependencies.deny or ())
    assert "org/physical" in denied, denied
    assert "org/lexical" not in denied, denied


def _admin_chain(tmp_path, monkeypatch, files: dict[str, str]) -> object:
    for rel, extends in files.items():
        name = rel.rsplit("/", 1)[-1].removesuffix(".yml")
        body = f'name: {name}\nversion: "1.0"\ndependencies:\n  deny: ["org/{name}"]\n'
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body + (f'extends: "{extends}"\n' if extends else ""), encoding="utf-8")
        path.chmod(0o644)
    monkeypatch.setenv(admin_source.SEAM_ENV, str(tmp_path / "admin.yml"))
    return admin_source.discover_admin_layer(tmp_path, no_cache=False, cache_only=False)


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory links")
def test_an_alias_dotdot_chain_to_a_same_named_parent_is_not_a_cycle(tmp_path, monkeypatch):
    """#6734 (Copilot admin_source:841): ``alias/../admin.yml`` names the real target's
    ``admin.yml``, a different file from the leaf with the same lexical path. Cycle
    detection keys on the file the trusted walk read, so the chain is accepted."""
    inner = tmp_path / "target" / "inner"
    inner.mkdir(parents=True)
    (tmp_path / "alias").symlink_to(inner, target_is_directory=True)

    policy, failure = _admin_chain(
        tmp_path,
        monkeypatch,
        {"admin.yml": "./alias/../admin.yml", "target/admin.yml": None},
    )

    assert failure is None, failure
    assert set(policy.policy.dependencies.deny) == {"org/admin"}, policy.policy.dependencies


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory links")
def test_a_chain_that_loops_back_through_a_link_is_refused(tmp_path, monkeypatch):
    """#6734 (Copilot admin_source:841): a chain that returns to a file it already read,
    spelled through a different link, is a loop and stops as an incomplete chain."""
    inner = tmp_path / "target" / "inner"
    inner.mkdir(parents=True)
    (tmp_path / "alias").symlink_to(inner, target_is_directory=True)
    (tmp_path / "back").symlink_to(tmp_path, target_is_directory=True)

    _policy, failure = _admin_chain(
        tmp_path,
        monkeypatch,
        {
            "admin.yml": "./alias/../p.yml",
            "target/p.yml": f"{tmp_path / 'back' / 'admin.yml'}",
        },
    )

    assert failure is not None and failure.policy is None, failure
    assert "loops" in (failure.error or ""), failure.error
