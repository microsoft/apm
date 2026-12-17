"""APMLifecycle: deployed files are marked generated in .gitattributes (#3207).

PROMISE: P-DOC-gitattributes-generated-marking -- project-scope install,
uninstall and prune keep one managed block at the top of the repository-root
``.gitattributes`` that lists exactly the files ``apm.lock.yaml`` records as
deployed, one ``/<escaped path> linguist-generated`` line each; every byte
outside the block survives; a damaged block or a malformed opt-out marker
refuses and changes nothing; ``# apm: generated-marking off`` opts out
(source: #3207 scope records 7714206072 and 7714504107, laws GA1-GA19).
CELL: OP=install|uninstall|prune SRC=local PRIM=skill+instruction SCOPE=project TGT=claude
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.fixtures.perf import TREE_RECIPES, build_tree, serve_offline
from tests.integration._install_audit_replay_kit import (
    NO_POLICY,
    ReplayWorld,
    apm_package,
    write,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackage, LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-DOC-gitattributes-generated-marking"),
    pytest.mark.promise("P-INV-I2"),
]

_TARGET = "claude"
_ALPHA_LINES = (
    "/.claude/rules/alpha-style.md linguist-generated",
    "/.claude/skills/alpha-skill/SKILL.md linguist-generated",
)
_BETA_LINES = ("/.claude/skills/beta-skill/SKILL.md linguist-generated",)
_OPT_OUT = "# apm: generated-marking off"
# A locked project is re-marked only once it opts in (ruling A on #6355).
_OPTED_IN = b"# apm: generated-marking on\n*.md text\n"
_CHECK = "generated-marking"
_AUDITS = {
    "text": ("audit",),
    "json": ("audit", "--ci", "-f", "json"),
    "sarif": ("audit", "--ci", "-f", "sarif"),
}
# CI markers disable the verdict replay; the fast-path cell needs it.
_NO_HIT = ("CI", "GITHUB_ACTIONS", "TF_BUILD", "BUILD_ID", "GITLAB_CI", "BUILDKITE")


def _block(key: str, lines: tuple[str, ...], nl: str = "\n") -> str:
    body = "".join(f"{line}{nl}" for line in lines)
    return f"# BEGIN apm generated files: {key}{nl}{body}# END apm generated files: {key}{nl}"


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(root).parts
    }


def _check_attr(repo: Path, path: str) -> str:
    out = subprocess.run(
        ["git", "check-attr", "linguist-generated", "--", path],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return out.rsplit(": ", 1)[-1].strip()


class _World:
    def __init__(self, tmp_path: Path, apm_binary_path: Path, *, repo_at_project: bool = True):
        isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
        # Outside CI: a CI marker makes install --frozen, which never writes the block.
        self.env = {k: v for k, v in isolated.subprocess_env().items() if k not in _NO_HIT}
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
        self.packages = LocalPackageFactory(isolated.work_root)
        self.alpha = self._package("alpha")
        self.packages.add_instruction(
            self.alpha, "alpha-style", "---\napplyTo: '**'\n---\nUse tabs.\n"
        )
        self.beta = self._package("beta")
        self.project = self.packages.create("consumer", targets=(_TARGET,))
        self.root = self.project.root
        self.repo = self.root if repo_at_project else isolated.work_root
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.attributes = self.repo / ".gitattributes"

    def _package(self, name: str) -> LocalPackage:
        package = self.packages.create(name)
        skill = f"---\nname: {name}-skill\ndescription: d\n---\nBody\n"
        self.packages.add_skill(package, f"{name}-skill", skill)
        return package

    def depend(self, *packages: LocalPackage) -> None:
        for package in packages:
            self.packages.add_relative_dependency(self.project, package)

    def apm(self, *args: str) -> CommandResult:
        result = self.runner.run(args, cwd=self.root, env=self.env)
        for stream in (result.stdout, result.stderr):
            assert stream.isascii(), _evidence(result)
        return result

    def ok(self, *args: str) -> CommandResult:
        result = self.apm(*args)
        assert result.returncode == 0, _evidence(result)
        return result


def test_install_writes_only_the_block_and_a_repeat_is_byte_and_mtime_stable(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha)

    first = world.ok("install")

    # GA1/GA3/GA13: a repository without .gitattributes gets only the block,
    # with exact anchored file paths (no skill directory, no lockfile line).
    assert world.attributes.read_bytes() == _block("/", _ALPHA_LINES).encode()
    # GA15b: the first write prints one [i] line naming the marker and the docs.
    hint = [line for line in first.stdout.splitlines() if _OPT_OUT in line]
    assert len(hint) == 1 and hint[0].startswith("[i] "), _evidence(first)
    assert "install-packages/#mark-deployed-files-as-generated" in hint[0], _evidence(first)
    assert _check_attr(world.repo, ".claude/skills/alpha-skill/SKILL.md") == "set"
    assert _check_attr(world.repo, "apm.yml") == "unspecified"

    stat_before = world.attributes.stat().st_mtime_ns
    tree_before = _tree(world.root)
    again = world.ok("install")

    # GA4/I2: the converged repeat writes nothing and does not repeat the hint.
    assert world.attributes.stat().st_mtime_ns == stat_before
    assert _tree(world.root) == tree_before
    assert _OPT_OUT not in again.stdout, _evidence(again)

    # A --frozen install (CI's default) reproduces the lock and never writes the block.
    world.attributes.write_bytes(_OPTED_IN)
    world.ok("install", "--frozen")
    assert world.attributes.read_bytes() == _OPTED_IN
    world.ok("install")
    assert world.attributes.read_bytes() == _block("/", _ALPHA_LINES).encode() + _OPTED_IN

    # GA17/C16: audit is unchanged by the block.
    audit = world.apm("audit", "--ci")
    assert audit.returncode == 0, _evidence(audit)


@pytest.mark.parametrize(
    ("user_bytes", "nl", "bom"),
    [
        pytest.param(
            b"*.bin filter=lfs diff=lfs merge=lfs -text\n"
            b"/.claude/rules/alpha-style.md -linguist-generated",
            "\n",
            b"",
            id="lf-lfs-negation-no-final-newline",
        ),
        pytest.param(
            b"\xef\xbb\xbf* text=auto\r\n/.claude/rules/alpha-style.md -linguist-generated\r\n",
            "\r\n",
            b"\xef\xbb\xbf",
            id="crlf-bom-negation",
        ),
    ],
)
def test_user_bytes_survive_and_user_overrides_win(
    tmp_path: Path, apm_binary_path: Path, user_bytes: bytes, nl: str, bom: bytes
) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha)
    world.attributes.write_bytes(user_bytes)

    world.ok("install")

    # GA2/GA3/GA9: block inserted at the top (after a BOM) in the file's EOL,
    # every user byte kept, and the user's later negation wins.
    expected = bom + _block("/", _ALPHA_LINES, nl).encode() + user_bytes[len(bom) :]
    assert world.attributes.read_bytes() == expected
    assert _check_attr(world.repo, ".claude/rules/alpha-style.md") == "unset"
    assert _check_attr(world.repo, ".claude/skills/alpha-skill/SKILL.md") == "set"

    # GA7: removing the last package removes exactly the block; user bytes stay.
    world.ok("uninstall", "../alpha")
    assert world.attributes.read_bytes() == user_bytes


def test_block_follows_the_lock_through_uninstall_delete_edit_and_prune(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha, world.beta)
    world.ok("install")
    both = tuple(sorted(_ALPHA_LINES + _BETA_LINES))
    assert world.attributes.read_bytes() == _block("/", both).encode()

    # GA5: uninstall removes exactly the departed package's lines, and says so.
    removed = world.ok("uninstall", "../beta")
    assert "[i] Updated generated-file marking in .gitattributes" in removed.stdout, _evidence(
        removed
    )
    assert world.attributes.read_bytes() == _block("/", _ALPHA_LINES).encode()

    # GA10: a deleted block stays deleted in a locked project until it opts in;
    # then the next install re-creates it.
    world.attributes.write_bytes(b"*.md text\n")
    world.ok("install")
    assert world.attributes.read_bytes() == b"*.md text\n"
    world.attributes.write_bytes(_OPTED_IN)
    world.ok("install")
    assert world.attributes.read_bytes() == _block("/", _ALPHA_LINES).encode() + _OPTED_IN

    # GA10: hand edits inside the block are replaced by the canonical lines.
    edited = _block("/", ("/README.md linguist-generated",)).encode() + b"*.md text\n"
    world.attributes.write_bytes(edited)
    world.ok("install")
    assert world.attributes.read_bytes() == _block("/", _ALPHA_LINES).encode() + b"*.md text\n"

    # GA7: the last uninstall leaves only the user's bytes.
    world.ok("uninstall", "../alpha")
    assert world.attributes.read_bytes() == b"*.md text\n"


def test_fast_paths_keep_a_deleted_block_deleted_until_opted_in(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    # Git-sourced packages: the only installs the verdict replay and fast apply serve.
    tree = build_tree(TREE_RECIPES["tree-10"], tmp_path / "tree")
    with serve_offline(tree, tmp_path / "world") as served:
        project = tmp_path / "project"
        shutil.copytree(tree.project, project)
        subprocess.run(["git", "init", "-q", str(project)], check=True)
        env = {k: v for k, v in served.env.items() if k not in _NO_HIT}

        def install(mode: str) -> CommandResult:
            result = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=600).run(
                ("install",), cwd=project, env={**env, "APM_INSTALL_FAST_PATH": mode}
            )
            assert result.returncode == 0, _evidence(result)
            return result

        install("verdict")
        attributes = project / ".gitattributes"
        block = attributes.read_bytes()
        assert block.startswith(b"# BEGIN apm generated files: /\n"), block
        assert block.count(b" linguist-generated\n") >= 10, block
        warm = [install("verdict") for _ in range(3)]
        assert any("verdict record: hit" in run.stderr for run in warm), [r.stderr for r in warm]
        assert attributes.read_bytes() == block

        # GA16: a deleted block is a miss for the recorded no-op, never a silent
        # replay. A locked project is never marked unasked, so it stays deleted.
        attributes.write_bytes(b"*.md text\n")
        kept = install("trace")
        assert "verified-state record" not in kept.stderr, _evidence(kept)
        assert attributes.read_bytes() == b"*.md text\n"
        # The opt-in line brings it back through the owner on the fast path.
        opted_in = b"# apm: generated-marking on\n*.md text\n"
        attributes.write_bytes(opted_in)
        restored = install("trace")
        assert "install fast path: no-op" in restored.stderr, _evidence(restored)
        assert attributes.read_bytes() == block + opted_in
        # The hint replaces the opt-in line; adding 'off' beside it would refuse.
        hint = restored.stdout + restored.stderr
        assert "replace '# apm: generated-marking on' with" in hint, _evidence(restored)


@pytest.mark.parametrize("before", ["pins-only", "installed-row", "mcp-only"])
def test_the_first_install_after_an_init_pin_creates_the_block(
    tmp_path: Path, apm_binary_path: Path, before: str
) -> None:
    """#6550 (QL ruling A): a lock holding only init pins has had no install, so the
    first install creates the block. A lock with an installed row, or installed MCP
    state and no rows, is an existing locked project: never given one unasked (#3207)."""
    world = _World(tmp_path, apm_binary_path)
    if before == "installed-row":
        world.depend(world.alpha)
        world.ok("install")
        world.attributes.unlink()
    elif before == "mcp-only":
        manifest = world.root / "apm.yml"
        data = yaml.safe_load(manifest.read_text("utf-8"))
        server = {"name": "managed-stdio", "registry": False, "transport": "stdio"}
        server.update(command="echo", args=["hello"])
        data.setdefault("dependencies", {})["mcp"] = [server]
        manifest.write_text(yaml.safe_dump(data, sort_keys=False), "utf-8")
        world.ok("install")
        assert "managed-stdio" in (world.root / "apm.lock.yaml").read_text("utf-8")
        assert not world.attributes.exists()
    skill = world.root / ".claude" / "skills" / "review"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: review\ndescription: r\n---\nR\n", "ascii")
    world.ok("init", "--discover", "--apply", "--yes")
    assert "./.claude/skills/review" in (world.root / "apm.lock.yaml").read_text("utf-8")
    assert not world.attributes.exists()
    world.depend(world.beta)

    installed = world.ok("install")

    if before != "pins-only":
        assert not world.attributes.exists(), _evidence(installed)
    else:
        text = world.attributes.read_text("utf-8")
        assert text.startswith("# BEGIN apm generated files: /\n"), _evidence(installed)
        assert f"{_BETA_LINES[0]}\n" in text, text


def test_a_trusted_post_install_command_keeps_the_pins_only_first_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6658 review (QL; red at 6e30c3a8): a trusted post-install command clears the
    invocation memos (core/lifecycle_scripts.py), which held the lock the command
    started with, so the first install after a pins-only apply wrote no block and no
    later install could add one. The decision is taken once, before the run."""
    world = _World(tmp_path, apm_binary_path)
    skill = world.root / ".claude" / "skills" / "review"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: review\ndescription: r\n---\nR\n", "ascii")
    world.ok("init", "--discover", "--apply", "--yes")
    manifest = world.root / "apm.yml"
    data = yaml.safe_load(manifest.read_text("utf-8"))
    data["lifecycle"] = {"post-install": [{"type": "command", "run": "true"}]}
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), "utf-8")
    world.ok("lifecycle", "trust")
    world.depend(world.beta)

    installed = world.ok("install")
    first = world.attributes.read_text("utf-8") if world.attributes.exists() else ""
    again = world.ok("install")

    assert first.startswith("# BEGIN apm generated files: /\n"), _evidence(installed)
    assert f"{_BETA_LINES[0]}\n" in first, first
    assert world.attributes.read_text("utf-8") == first, _evidence(again)


def _git(cwd: Path, *args: str) -> str:
    identity = (
        "-c",
        "user.name=apm",
        "-c",
        "user.email=apm@example.invalid",
        "-c",
        "commit.gpgsign=false",
    )
    return subprocess.run(
        ["git", *identity, *args], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout


def test_frozen_clone_stays_clean_and_audit_only_warns_on_drift(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha)
    world.ok("install")
    _git(world.root, "add", "-A")
    _git(world.root, "commit", "-qm", "deps")
    block = world.attributes.read_bytes()

    # GA14: a fresh clone's install --frozen leaves .gitattributes and git status alone.
    clone = world.root.parent / "clone"
    subprocess.run(["git", "clone", "-q", str(world.root), str(clone)], check=True)
    frozen = world.runner.run(("install", "--frozen"), cwd=clone, env=world.env)
    assert frozen.returncode == 0, _evidence(frozen)
    assert (clone / ".gitattributes").read_bytes() == block
    assert _git(clone, "status", "--porcelain") == ""
    assert _OPT_OUT not in frozen.stdout, _evidence(frozen)

    # GA14: audit names block drift as one WARN-level check and keeps its exit code,
    # in text (one stderr line), JSON (one warned check) and SARIF (one warning).
    baseline = {fmt: world.apm(*args) for fmt, args in _AUDITS.items()}
    for result in baseline.values():
        assert "generated-marking" not in result.stdout + result.stderr, _evidence(result)
    # A locked project without a block that has not opted in is not drift.
    world.attributes.write_bytes(b"*.md text\n")
    for args in _AUDITS.values():
        quiet = world.apm(*args)
        assert "generated-marking" not in quiet.stdout + quiet.stderr, _evidence(quiet)
    for drifted, state in (
        (b"# apm: generated-marking on\n*.md text\n", "has no APM block"),
        (_block("/", ("/stale.md linguist-generated",)).encode(), "has a stale APM block"),
    ):
        world.attributes.write_bytes(drifted)
        runs = {fmt: world.apm(*args) for fmt, args in _AUDITS.items()}
        for fmt, result in runs.items():
            assert result.returncode == baseline[fmt].returncode, _evidence(result)
        text = [line for line in runs["text"].stderr.splitlines() if "generated-marking" in line]
        assert len(text) == 1 and text[0].startswith("[!] generated-marking: "), text
        assert state in text[0], text
        checks = [c for c in json.loads(runs["json"].stdout)["checks"] if c["name"] == _CHECK]
        assert len(checks) == 1 and checks[0]["passed"] and checks[0]["warned"], checks
        assert state in checks[0]["message"], checks
        sarif = json.loads(runs["sarif"].stdout)["runs"][0]["results"]
        flagged = [r for r in sarif if r["ruleId"] == _CHECK]
        assert [r["level"] for r in flagged] == ["warning"], sarif
        assert world.attributes.read_bytes() == drifted
        # An advisory warning is not a warn-enforced policy violation.
        summary = world.apm("audit", "--ci")
        assert "switches to block" not in summary.stdout + summary.stderr, _evidence(summary)

    # An unreadable lockfile leaves its diagnosis to the lockfile checks: the
    # structured reports still render.
    lock = world.root / "apm.lock.yaml"
    readable = lock.read_bytes()
    lock.write_text(
        readable.decode().replace("lockfile_version: '4'", "lockfile_version: '999'"),
        encoding="utf-8",
    )
    for fmt in ("json", "sarif"):
        unreadable = world.apm(*_AUDITS[fmt])
        assert unreadable.returncode == 1, _evidence(unreadable)  # lockfile-exists fails
        assert "not evaluated" in json.dumps(json.loads(unreadable.stdout)), _evidence(unreadable)
    lock.write_bytes(readable)

    # GA15: a repository opted out with the marker line gets no finding, in text,
    # JSON and SARIF alike, and the exit code is unchanged.
    world.attributes.write_bytes(f"{_OPT_OUT}\n".encode())
    for fmt, args in _AUDITS.items():
        result = world.apm(*args)
        assert result.returncode == baseline[fmt].returncode, _evidence(result)
        assert "generated-marking" not in result.stdout + result.stderr, _evidence(result)
        assert world.attributes.read_bytes() == f"{_OPT_OUT}\n".encode()


@pytest.mark.parametrize("form", [(), ("--format", "json")], ids=["text", "json"])
def test_update_from_a_subdirectory_keeps_the_project_block(
    tmp_path: Path, apm_binary_path: Path, form: tuple[str, ...]
) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha)
    world.ok("install")
    block = world.attributes.read_bytes()
    subdir = world.root / "src"
    subdir.mkdir()

    # apm update discovers the project above the working directory; the block
    # follows that project's lock, not one keyed by the subdirectory.
    world.attributes.write_bytes(_OPTED_IN)
    # A no-op JSON update finalizes the block exactly like text mode.
    result = world.runner.run(("update", "--yes", *form), cwd=subdir, env=world.env)
    assert result.returncode == 0, _evidence(result)
    assert world.attributes.read_bytes() == block + _OPTED_IN
    assert not (subdir / ".gitattributes").exists()


def test_prune_matches_a_fresh_install_and_full_cleanup_deletes_an_apm_created_file(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha, world.beta)
    world.ok("install")

    # GA8: dropping beta from apm.yml then pruning yields the fresh-install block.
    manifest = world.project.manifest_path
    text = manifest.read_text(encoding="utf-8")
    manifest.write_text(
        "\n".join(line for line in text.splitlines() if "beta" not in line) + "\n",
        encoding="utf-8",
    )
    world.ok("prune")
    assert world.attributes.read_bytes() == _block("/", _ALPHA_LINES).encode()

    # GA7: the file APM created disappears when no deployed file remains.
    world.ok("uninstall", "../alpha")
    assert not world.attributes.exists()


def test_subdirectory_project_anchors_entries_from_the_repository_root(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path, repo_at_project=False)
    world.depend(world.alpha)

    world.ok("install")

    # GA12: the repository-root file, paths prefixed by the project subpath.
    sub = "/" + world.root.relative_to(world.repo).as_posix()
    lines = tuple(f"{sub}{line}" for line in _ALPHA_LINES)
    assert world.attributes.read_bytes() == _block(sub, lines).encode()
    assert not (world.root / ".gitattributes").exists()
    rel = world.root.relative_to(world.repo).as_posix()
    assert _check_attr(world.repo, f"{rel}/.claude/skills/alpha-skill/SKILL.md") == "set"


_DAMAGED = [
    pytest.param(
        b"# BEGIN apm generated files: /\n/x linguist-generated\n*.md text\n",
        "marker",
        id="begin-without-end",
    ),
    pytest.param(
        b"*.md text\n<<<<<<< HEAD\n/a linguist-generated\n=======\n>>>>>>> other\n",
        "conflict",
        id="merge-conflict-markers",
    ),
    pytest.param(
        b"# apm: generated-marking of\n*.md text\n", "generated-marking", id="bad-opt-out"
    ),
]


@pytest.mark.parametrize(("damaged", "named"), _DAMAGED)
def test_damaged_markers_refuse_and_change_nothing(
    tmp_path: Path, apm_binary_path: Path, damaged: bytes, named: str
) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha)
    world.attributes.write_bytes(damaged)
    before = _tree(world.root)

    result = world.apm("install")

    # GA10/C13: fail closed with a named diagnostic, no partial write anywhere.
    assert result.returncode != 0, _evidence(result)
    assert named in (result.stdout + result.stderr).lower(), _evidence(result)
    assert ".gitattributes" in result.stdout + result.stderr, _evidence(result)
    assert world.attributes.read_bytes() == damaged
    assert _tree(world.root) == before


@pytest.mark.parametrize(("damaged", "named"), _DAMAGED)
def test_damaged_file_warns_under_frozen_and_refuses_otherwise(
    tmp_path: Path, apm_binary_path: Path, damaged: bytes, named: str
) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha)
    world.ok("install")
    world.attributes.write_bytes(damaged)
    stat_before = world.attributes.stat().st_mtime_ns
    tree_before = _tree(world.root)

    # #3207 amendment 3: explicit --frozen and CI-implied --frozen (CI set, lock
    # present, no flag) leave the file untouched, warn naming the problem, exit 0.
    explicit = world.runner.run(("install", "--frozen"), cwd=world.root, env=world.env)
    assert explicit.returncode == 0, _evidence(explicit)
    warned = [line for line in explicit.stdout.splitlines() if ".gitattributes" in line]
    assert warned and warned[0].startswith("[!] ") and named in warned[0].lower(), warned
    assert world.attributes.read_bytes() == damaged
    assert world.attributes.stat().st_mtime_ns == stat_before

    implied = world.runner.run(("install",), cwd=world.root, env={**world.env, "CI": "true"})
    assert implied.returncode == 0, _evidence(implied)
    warned = [line for line in implied.stdout.splitlines() if ".gitattributes" in line]
    assert warned and warned[0].startswith("[!] ") and named in warned[0].lower(), warned
    assert world.attributes.read_bytes() == damaged
    assert world.attributes.stat().st_mtime_ns == stat_before

    # A normal install refuses with exit 1 and writes nothing.
    normal = world.runner.run(("install",), cwd=world.root, env=world.env)
    assert normal.returncode == 1, _evidence(normal)
    assert named in (normal.stdout + normal.stderr).lower(), _evidence(normal)
    assert world.attributes.read_bytes() == damaged
    assert _tree(world.root) == tree_before


def test_opt_out_marker_leaves_the_file_untouched(tmp_path: Path, apm_binary_path: Path) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha, world.beta)
    user = f"{_OPT_OUT}\n*.md text\n".encode()
    world.attributes.write_bytes(user)

    first = world.ok("install")
    # GA15: marker present -> write nothing, no hint.
    assert world.attributes.read_bytes() == user
    assert _OPT_OUT not in first.stdout, _evidence(first)

    # An existing block is kept as is once the repository opts out.
    kept = _block("/", ("/old.md linguist-generated",)).encode() + user
    world.attributes.write_bytes(kept)
    world.ok("uninstall", "../beta")
    assert world.attributes.read_bytes() == kept


def test_each_project_keeps_its_own_block_and_a_new_one_goes_on_top(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """GA3/GA12: one block per project in a monorepo, each following its own lock."""
    world = _World(tmp_path, apm_binary_path, repo_at_project=False)
    world.depend(world.alpha)
    second = world.packages.create("consumer2", targets=(_TARGET,))
    world.packages.add_relative_dependency(second, world.beta)
    third = world.packages.create("consumer3", targets=(_TARGET,))
    world.packages.add_relative_dependency(third, world.beta)

    def apm_in(project: LocalPackage, *args: str) -> None:
        result = world.runner.run(args, cwd=project.root, env=world.env)
        assert result.returncode == 0, _evidence(result)

    def block(project: LocalPackage, lines: tuple[str, ...]) -> str:
        key = "/" + project.root.relative_to(world.repo).as_posix()
        return _block(key, tuple(f"{key}{line}" for line in lines))

    apm_in(world.project, "install")
    apm_in(second, "install")
    assert world.attributes.read_text() == block(second, _BETA_LINES) + block(
        world.project, _ALPHA_LINES
    )

    # A third project's block is inserted at the top; the others do not move.
    apm_in(third, "install")
    expected = (
        block(third, _BETA_LINES) + block(second, _BETA_LINES) + block(world.project, _ALPHA_LINES)
    )
    assert world.attributes.read_text() == expected

    # Each block follows only its own project's lock.
    apm_in(second, "uninstall", "../beta")
    assert world.attributes.read_text() == block(third, _BETA_LINES) + block(
        world.project, _ALPHA_LINES
    )


def test_paths_git_cannot_match_exactly_are_skipped_with_a_warning(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """GA1/GA13: a path with a space or a non-ASCII character is skipped, never widened."""
    world = _World(tmp_path, apm_binary_path)
    skill_dir = next(world.alpha.root.rglob("alpha-skill/SKILL.md")).parent
    (skill_dir / "my notes.md").write_text("notes\n", encoding="utf-8")
    (skill_dir / "caf\u00e9.md").write_text("cafe\n", encoding="utf-8")
    world.depend(world.alpha)

    result = world.ok("install")

    warned = sorted(line for line in result.stdout.splitlines() if "Not marked generated" in line)
    assert warned == [
        "[!] Not marked generated in .gitattributes: '.claude/skills/alpha-skill/caf\\xe9.md'",
        "[!] Not marked generated in .gitattributes: '.claude/skills/alpha-skill/my notes.md'",
    ], _evidence(result)
    assert world.attributes.read_bytes() == _block("/", _ALPHA_LINES).encode()
    assert (world.root / ".claude/skills/alpha-skill/my notes.md").is_file()


def test_an_empty_user_file_is_deleted_with_the_last_entry(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """GA7: a 0-byte .gitattributes holding only the block goes when the block goes."""
    world = _World(tmp_path, apm_binary_path)
    world.attributes.write_bytes(b"")
    world.depend(world.alpha)
    world.ok("install")
    assert world.attributes.read_bytes() == _block("/", _ALPHA_LINES).encode()

    world.ok("uninstall", "../alpha")

    assert not world.attributes.exists()


@pytest.mark.parametrize(
    "user_bytes",
    [
        pytest.param(b"\n", id="one-blank-line"),
        pytest.param(b"# team note\n", id="one-comment-line"),
        pytest.param(b"\xef\xbb\xbf", id="bom-only"),
    ],
)
def test_a_file_with_any_other_content_is_never_deleted(
    tmp_path: Path, apm_binary_path: Path, user_bytes: bytes
) -> None:
    """#3207 amendment 4: only a file holding solely APM's block may be deleted."""
    world = _World(tmp_path, apm_binary_path)
    world.attributes.write_bytes(user_bytes)
    world.depend(world.alpha)
    world.ok("install")
    assert world.attributes.read_bytes() != user_bytes

    world.ok("uninstall", "../alpha")

    assert world.attributes.read_bytes() == user_bytes


@pytest.mark.parametrize(("damaged", "named"), _DAMAGED)
def test_a_refused_package_install_changes_nothing(
    tmp_path: Path, apm_binary_path: Path, damaged: bytes, named: str
) -> None:
    """GA10: `apm install <pkg>` can never be frozen, so it refuses before any write."""
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha)
    world.ok("install")
    world.attributes.write_bytes(damaged)
    manifest = world.project.manifest_path
    mtime = manifest.stat().st_mtime_ns
    before = _tree(world.root)

    for env in (world.env, {**world.env, "CI": "true"}):
        refused = world.runner.run(("install", "../beta"), cwd=world.root, env=env)
        assert refused.returncode == 1, _evidence(refused)
        assert named in (refused.stdout + refused.stderr).lower(), _evidence(refused)
        assert _tree(world.root) == before  # apm.yml, apm.lock.yaml and deployed files
        assert manifest.stat().st_mtime_ns == mtime


@pytest.mark.parametrize(("damaged", "named"), _DAMAGED)
def test_a_refused_bundle_install_changes_nothing(
    tmp_path: Path, apm_binary_path: Path, damaged: bytes, named: str
) -> None:
    """GA10: `apm install ./bundle` refuses a damaged .gitattributes before it deploys."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    producer = world.sources / "bundler"
    apm_package(producer, "bundler")
    write(
        producer / "apm.yml",
        "name: bundler\nversion: 1.0.0\ndescription: b\nlicense: MIT\ndependencies:\n  apm: []\n",
    )
    world.apm("install", NO_POLICY, "--target", "claude", cwd=producer)
    world.apm("pack", "-o", str(tmp_path / "out"), cwd=producer)
    artifact = tmp_path / "out" / "bundler-1.0.0"
    project = world.project
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [claude]\n")
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    (project / ".gitattributes").write_bytes(damaged)
    mtime = (project / "apm.yml").stat().st_mtime_ns
    before = _tree(project)

    refused = world.apm("install", str(artifact), NO_POLICY, expect=1)

    assert named in (refused.stdout + refused.stderr).lower(), _evidence(refused)
    assert _tree(project) == before
    assert not (project / "apm.lock.yaml").exists()
    assert (project / "apm.yml").stat().st_mtime_ns == mtime


def _home_trees(env: dict[str, str]) -> dict[str, dict[str, bytes]]:
    roots = {Path(env["HOME"]), Path(env.get("APM_HOME", env["HOME"]))}
    return {str(root): _tree(root) if root.exists() else {} for root in sorted(roots)}


def test_an_unusable_github_host_refuses_before_the_marking_preflight(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """T-043 review: the host guard runs before the lifecycle lock the marking owner takes."""
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha)
    env = {**world.env, "GITHUB_HOST": "not a host"}
    # A fresh update-check stamp: the once-a-day version check stays out of the diff.
    stamp = Path(env["HOME"]) / ".cache" / "apm" / "last_version_check"
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_bytes(b"")
    homes, project = _home_trees(env), _tree(world.root)

    refused = world.runner.run(("install",), cwd=world.root, env=env)

    assert refused.returncode == 1, _evidence(refused)
    assert "GITHUB_HOST" in refused.stdout + refused.stderr, _evidence(refused)
    assert _home_trees(env) == homes  # no lifecycle lock or APM_HOME state written
    assert _tree(world.root) == project


def test_update_without_a_project_reaches_self_update_despite_a_damaged_file(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """T-043 review: with no apm.yml, `apm update` forwards to self-update unblocked."""
    world = _World(tmp_path, apm_binary_path)
    elsewhere = world.root.parent / "not-a-project"
    elsewhere.mkdir()
    subprocess.run(["git", "init", "-q", str(elsewhere)], check=True)
    damaged = b"*.md text\n<<<<<<< HEAD\n/a linguist-generated\n=======\n>>>>>>> other\n"
    (elsewhere / ".gitattributes").write_bytes(damaged)
    # A dead local proxy: self-update can never reach the network or run an installer.
    dead = "http://127.0.0.1:9"
    env = {**world.env, "HTTPS_PROXY": dead, "HTTP_PROXY": dead, "NO_PROXY": ""}

    forwarded = subprocess.run(
        [str(apm_binary_path), "update"],
        cwd=elsewhere,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )

    output = forwarded.stdout + forwarded.stderr
    assert "Forwarding for back-compat" in output, output
    assert "conflict markers" not in output, output
    assert (elsewhere / ".gitattributes").read_bytes() == damaged


def _interactive_update(world: _World, answer: bytes) -> subprocess.CompletedProcess[str]:
    """`apm update` on a terminal stdin, answering its prompt with *answer*."""
    import pty  # noqa: F401  (POSIX only: a pseudo-terminal makes stdin a TTY)

    controller, terminal = os.openpty()
    try:
        os.write(controller, answer + b"\n")
        return subprocess.run(
            [str(world.runner_binary), "update"],
            cwd=world.root,
            env=world.env,
            stdin=terminal,
            capture_output=True,
            text=True,
            timeout=300,
        )
    finally:
        os.close(controller)
        os.close(terminal)


@pytest.mark.skipif(os.name == "nt", reason="needs a POSIX pseudo-terminal")
@pytest.mark.parametrize(
    "before", [_OPTED_IN, b"# apm: generated-marking on\n"], ids=["stale-block", "opt-in-only"]
)
def test_a_declined_update_leaves_gitattributes_untouched(
    tmp_path: Path, apm_binary_path: Path, before: bytes
) -> None:
    """#6485: declining an interactive `apm update` marks nothing; accepting still marks."""
    world = _World(tmp_path, apm_binary_path)
    world.runner_binary = apm_binary_path
    skill = next(world.alpha.root.rglob("alpha-skill/SKILL.md"))
    world.depend(world.alpha)
    world.ok("install")
    skill.write_text("---\nname: alpha-skill\ndescription: d\n---\nBody v2\n", encoding="utf-8")
    world.attributes.write_bytes(before)
    tree = _tree(world.root)

    declined = _interactive_update(world, b"n")

    assert declined.returncode == 0, declined.stdout + declined.stderr
    assert "No changes applied." in declined.stdout, declined.stdout
    assert "generated" not in declined.stdout, declined.stdout
    assert _tree(world.root) == tree
    assert world.attributes.read_bytes() == before

    # Control: accepting the same update still marks the deployed files.
    accepted = _interactive_update(world, b"y")
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    assert world.attributes.read_bytes() == _block("/", _ALPHA_LINES).encode() + before


@pytest.mark.parametrize(
    "commands",
    [(("install",),), (("install",), ("update", "--yes"))],
    ids=["install", "update"],
)
def test_a_dotfiles_repository_at_home_is_never_marked(
    tmp_path: Path, apm_binary_path: Path, commands: tuple[tuple[str, ...], ...]
) -> None:
    """A `~/.git` dotfiles repository is not the project's repository (utils.paths owner)."""
    world = _World(tmp_path, apm_binary_path)
    shutil.rmtree(world.root / ".git")
    home = world.root.parent  # the project lives under this HOME
    subprocess.run(["git", "init", "-q", str(home)], check=True)
    env = {**world.env, "HOME": str(home), "USERPROFILE": str(home)}  # Path.home() on Windows
    # A fresh update-check stamp: the once-a-day version check stays offline.
    stamp = home / ".cache" / "apm" / "last_version_check"
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_bytes(b"")
    world.depend(world.alpha)

    for command in commands:
        ran = world.runner.run(command, cwd=world.root, env=env)

        assert ran.returncode == 0, _evidence(ran)
        assert (world.root / "apm.lock.yaml").exists(), _evidence(ran)
        assert not (home / ".gitattributes").exists(), _evidence(ran)
        assert not world.attributes.exists(), _evidence(ran)
        assert "generated" not in ran.stdout, _evidence(ran)


def test_a_monorepo_subproject_under_home_is_still_marked(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control for the dotfiles cell: only a repository AT home or above is skipped.

    ~/work is the monorepo (its own .git) and ~/work/consumer has no .git, so
    the block lands in ~/work/.gitattributes and no other file under ~ appears.
    """
    world = _World(tmp_path, apm_binary_path, repo_at_project=False)
    home = world.repo.parent
    assert not (world.root / ".git").exists()
    env = {**world.env, "HOME": str(home), "USERPROFILE": str(home)}  # Path.home() on Windows
    world.depend(world.alpha)

    installed = world.runner.run(("install",), cwd=world.root, env=env)

    assert installed.returncode == 0, _evidence(installed)
    sub = "/" + world.root.relative_to(world.repo).as_posix()
    lines = tuple(f"{sub}{line}" for line in _ALPHA_LINES)
    assert world.attributes.read_bytes() == _block(sub, lines).encode()
    assert sorted(home.rglob(".gitattributes")) == [world.attributes]


def _claim_directory_only(lock_path: Path, directory: str) -> None:
    """Rewrite *lock_path* to the legacy shape that records *directory* but none of its files."""
    import yaml

    data = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    below = directory + "/"
    for dependency in data["dependencies"]:
        if directory in dependency.get("deployed_files", []):
            dependency["deployed_files"] = [
                p for p in dependency["deployed_files"] if not p.startswith(below)
            ]
            hashes = dependency.get("deployed_file_hashes", {})
            dependency["deployed_file_hashes"] = {
                k: v for k, v in hashes.items() if not k.startswith(below)
            }
    data["deployments"] = [d for d in data["deployments"] if not d["value"].startswith(below)]
    lock_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def test_a_directory_only_claim_is_marked_file_by_file(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6489: a lock that claims a skill directory, not its files, still marks each file."""
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha, world.beta)
    world.ok("install")
    lock = world.root / "apm.lock.yaml"
    _claim_directory_only(lock, ".claude/skills/alpha-skill")

    # Uninstalling beta keeps alpha's legacy directory claim and re-syncs the block.
    world.ok("uninstall", "../beta")

    assert ".claude/skills/alpha-skill\n" in lock.read_text(encoding="utf-8")
    assert world.attributes.read_bytes() == _block("/", _ALPHA_LINES).encode()
    assert _check_attr(world.root, ".claude/skills/alpha-skill/SKILL.md") == "set"
    audit = world.apm("audit")
    assert "generated-marking" not in audit.stdout + audit.stderr, _evidence(audit)
    # A re-install records the files again; the block stays byte-identical.
    block = world.attributes.read_bytes()
    world.ok("install")
    assert world.attributes.read_bytes() == block


def test_a_project_root_claim_never_marks_the_whole_project(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6489: a "." lock entry would hide every file in review; it marks nothing."""
    import yaml

    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha, world.beta)
    world.ok("install")
    lock = world.root / "apm.lock.yaml"
    data = yaml.safe_load(lock.read_text(encoding="utf-8"))
    for dependency in data["dependencies"]:
        if dependency["name"] == "alpha":
            dependency["deployed_files"] += [".", "./"]
    row = next(d for d in data["deployments"] if d["value"] == ".claude/skills/alpha-skill")
    data["deployments"] += [{**row, "value": value} for value in (".", "./")]
    lock.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    removed = world.apm("uninstall", "../beta")

    assert removed.returncode == 0, _evidence(removed)
    assert world.attributes.read_bytes() == _block("/", _ALPHA_LINES).encode()
    for own in (".gitattributes", "apm.yml", "apm.lock.yaml"):
        assert _check_attr(world.root, own) == "unspecified", own


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="chmod cannot make a directory unreadable"
)
def test_an_unlistable_claim_keeps_audit_exit_code_and_reports_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6489: a read error is reported once as "not fully evaluated", never as clean."""
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha)
    world.ok("install")
    skill = ".claude/skills/alpha-skill"
    _claim_directory_only(world.root / "apm.lock.yaml", skill)
    block = world.attributes.read_bytes()

    (world.root / skill).chmod(0)
    try:
        unlisted = world.apm("audit")
        # Control: the same unreadable tree with marking opted out. Other audit
        # checks see the read error too; the marking check adds no exit code.
        world.attributes.write_bytes(f"{_OPT_OUT}\n".encode() + block)
        control = world.apm("audit")
        world.attributes.write_bytes(block)
    finally:
        (world.root / skill).chmod(0o755)

    assert unlisted.returncode == control.returncode, _evidence(unlisted) + _evidence(control)
    assert "generated-marking" not in control.stdout + control.stderr, _evidence(control)
    lines = [line for line in unlisted.stderr.splitlines() if "generated-marking" in line]
    assert lines == [
        f"[!] generated-marking: .gitattributes not fully evaluated: could not list '{skill}'"
    ], _evidence(unlisted)
    assert world.attributes.read_bytes() == block


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="chmod cannot make a directory unreadable"
)
def test_an_unopted_locked_project_is_never_walked_for_marking(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6621: a locked project with no block and no opt-in line is never marked, so an
    unlistable claim prints no warning from a syncing command, no audit line, and no
    exit change."""
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha)
    world.ok("install")
    skill = ".claude/skills/alpha-skill"
    _claim_directory_only(world.root / "apm.lock.yaml", skill)
    unopted = b"*.md text\n"
    world.attributes.write_bytes(unopted)

    (world.root / skill).chmod(0)
    try:
        audit = world.apm("audit")
        # Control: the same unreadable tree with marking opted out.
        world.attributes.write_bytes(f"{_OPT_OUT}\n".encode() + unopted)
        control = world.apm("audit")
        world.attributes.write_bytes(unopted)
        # prune runs the same marking owner as install without writing the skill.
        synced = world.apm("prune")
    finally:
        (world.root / skill).chmod(0o755)

    assert audit.returncode == control.returncode, _evidence(audit) + _evidence(control)
    assert "generated-marking" not in audit.stdout + audit.stderr, _evidence(audit)
    assert synced.returncode == 0, _evidence(synced)
    assert "could not be listed" not in synced.stdout + synced.stderr, _evidence(synced)
    assert "generated-marking" not in synced.stdout + synced.stderr, _evidence(synced)
    assert world.attributes.read_bytes() == unopted


def test_an_upgraded_install_with_an_unlisted_claim_stays_silent(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6621: Ben's first install after the upgrade, in a locked project with no block
    and no opt-in, never reports an unlisted claim (here: an MCP config no adapter can
    name) and writes nothing: .gitattributes, the lock and git status are unchanged."""
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha)
    world.ok("install")
    unopted = b"*.md text\n"
    world.attributes.write_bytes(unopted)
    lock = (world.root / "apm.lock.yaml").read_bytes()
    status = _git(world.repo, "status", "--porcelain")
    env = {**world.env, "MCP_REGISTRY_URL": "not a url"}

    installed = world.runner.run(("install",), cwd=world.root, env=env)

    output = installed.stdout + installed.stderr
    assert installed.returncode == 0, _evidence(installed)
    assert "could not be named" not in output, _evidence(installed)
    assert "generated-marking" not in output, _evidence(installed)
    assert world.attributes.read_bytes() == unopted
    assert (world.root / "apm.lock.yaml").read_bytes() == lock
    assert _git(world.repo, "status", "--porcelain") == status


def test_an_unopted_locked_project_never_walks_a_refused_claim(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6621: authorization is decided before any claim is walked, so an unopted
    locked project with a project-root claim prints nothing and writes nothing."""
    import yaml

    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha)
    world.ok("install")
    lock = world.root / "apm.lock.yaml"
    data = yaml.safe_load(lock.read_text(encoding="utf-8"))
    data["dependencies"][0]["deployed_files"] += ["."]
    lock.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    locked = lock.read_bytes()
    unopted = b"*.md text\n"
    world.attributes.write_bytes(unopted)

    synced = world.apm("prune")

    output = synced.stdout + synced.stderr
    assert synced.returncode == 0, _evidence(synced)
    assert "Not marking generated files" not in output, _evidence(synced)
    assert "generated-marking" not in output, _evidence(synced)
    assert lock.read_bytes() == locked
    assert world.attributes.read_bytes() == unopted


def test_an_opted_in_project_hears_why_no_block_appears(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6621: an opted-in project with no block whose every claim is unlisted (an MCP
    config no adapter can name) is told why; the file keeps its bytes."""
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha)
    world.ok("install")
    world.attributes.write_bytes(_OPTED_IN)
    env = {**world.env, "MCP_REGISTRY_URL": "not a url"}

    installed = world.runner.run(("install",), cwd=world.root, env=env)

    output = installed.stdout + installed.stderr
    assert installed.returncode == 0, _evidence(installed)
    assert output.count("could not be named") == 1, _evidence(installed)
    assert world.attributes.read_bytes() == _OPTED_IN


def test_a_legacy_locked_project_upgrades_without_a_block(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6621: a project on the legacy apm.lock filename already has a lock, so the
    install that migrates it never creates a block; only the lock rename shows."""
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha)
    world.ok("install")
    world.attributes.unlink()
    (world.root / "apm.lock.yaml").rename(world.root / "apm.lock")
    _git(world.repo, "add", "-A")
    _git(world.repo, "commit", "-qm", "a project an older APM installed")

    installed = world.apm("install")

    output = installed.stdout + installed.stderr
    assert installed.returncode == 0, _evidence(installed)
    assert not world.attributes.exists(), _evidence(installed)
    assert "generated-marking" not in output, _evidence(installed)
    prefix = world.root.relative_to(world.repo).as_posix().strip(".") + "/"
    old, new = f"{prefix.lstrip('/')}apm.lock", f"{prefix.lstrip('/')}apm.lock.yaml"
    changed = {line[3:] for line in _git(world.repo, "status", "--porcelain").splitlines()}
    assert changed and changed <= {old, new, f"{old} -> {new}"}, changed


def test_audit_checks_each_file_under_a_directory_only_claim(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6489: audit expects the files under a claimed directory, and names one missing once."""
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha)
    world.ok("install")
    _claim_directory_only(world.root / "apm.lock.yaml", ".claude/skills/alpha-skill")

    current = world.apm("audit")
    assert "generated-marking" not in current.stdout + current.stderr, _evidence(current)

    skill_line = "/.claude/skills/alpha-skill/SKILL.md linguist-generated"
    missing = _block("/", tuple(line for line in _ALPHA_LINES if line != skill_line))
    world.attributes.write_text(missing, encoding="utf-8")
    drifted = world.apm("audit")
    assert drifted.returncode == current.returncode, _evidence(drifted)
    lines = [line for line in drifted.stderr.splitlines() if "generated-marking" in line]
    assert len(lines) == 1 and "has a stale APM block" in lines[0], _evidence(drifted)
    assert world.attributes.read_text(encoding="utf-8") == missing


def test_the_decide_diagnostic_never_calls_a_stale_block_a_no_op(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6415: APM_INSTALL_FAST_PATH=decide counts block freshness. A current block is a
    no-op; a stale one is reported as a change, and deciding writes nothing."""
    from apm_cli.install.fast_entry import DECIDE_EXIT

    tree = build_tree(TREE_RECIPES["tree-10"], tmp_path / "tree")
    with serve_offline(tree, tmp_path / "world") as served:
        project = tmp_path / "project"
        shutil.copytree(tree.project, project)
        subprocess.run(["git", "init", "-q", str(project)], check=True)
        env = {k: v for k, v in served.env.items() if k not in _NO_HIT}
        runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=600)

        def install(mode: str, *args: str, **extra: str) -> CommandResult:
            run_env = {**env, **extra, "APM_INSTALL_FAST_PATH": mode}
            if mode != "decide":
                return runner.run(("install", *args), cwd=project, env=run_env)
            from tests.utils.lifecycle_evidence import expect_output_violation

            why = f"the decide seam exits DECIDE_EXIT={DECIDE_EXIT} by design; the cell asserts it"
            with expect_output_violation("I8", reason=why):
                return runner.run(("install", *args), cwd=project, env=run_env)

        assert install("verdict").returncode == 0
        attributes = project / ".gitattributes"
        block = attributes.read_bytes()
        assert block.count(b" linguist-generated\n") >= 10, block

        current = install("decide")
        assert current.returncode == DECIDE_EXIT, _evidence(current)
        assert "install fast path: no-op" in current.stderr, _evidence(current)

        lines = block.splitlines(keepends=True)
        stale = b"".join(line for line in lines if line != lines[1])
        attributes.write_bytes(stale)
        tree_before = _tree(project)

        decided = install("decide")

        assert decided.returncode == DECIDE_EXIT, _evidence(decided)
        assert "install fast path:" in decided.stderr, _evidence(decided)
        assert "no-op" not in decided.stderr, _evidence(decided)
        assert attributes.read_bytes() == stale and _tree(project) == tree_before

        # A frozen run (explicit or CI-implied) never syncs the block, so deciding one
        # over the same stale block is a no-op, as the real frozen run proves.
        for args, extra in ((("--frozen",), {}), ((), {"CI": "true"})):
            frozen = install("decide", *args, **extra)
            assert frozen.returncode == DECIDE_EXIT, _evidence(frozen)
            assert "install fast path: no-op" in frozen.stderr, _evidence(frozen)
        replayed = install("verdict", "--frozen")
        assert replayed.returncode == 0, _evidence(replayed)
        assert attributes.read_bytes() == stale, _evidence(replayed)


@pytest.mark.parametrize(("damaged", "named"), _DAMAGED)
def test_a_damaged_file_refusal_line_carries_the_error_symbol(
    tmp_path: Path, apm_binary_path: Path, damaged: bytes, named: str
) -> None:
    """#6415: the damaged-file refusal is one line that starts with [x]."""
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha)
    world.attributes.write_bytes(damaged)

    result = world.apm("install")

    said = result.stdout + result.stderr
    lines = [
        line for line in said.splitlines() if ".gitattributes" in line and named in line.lower()
    ]
    assert result.returncode == 1 and len(lines) == 1, _evidence(result)
    assert lines[0].startswith("[x] "), _evidence(result)
    assert world.attributes.read_bytes() == damaged


def _deployed_claims(lock: bytes) -> set[str]:
    """Every deployed file path apm.lock.yaml records, dependency rows and local rows."""
    import yaml

    data = yaml.safe_load(lock.decode("utf-8")) or {}
    # Local claims are a flat path list; dependency rows carry deployed_files.
    claims = set(data.get("local_deployed_files") or [])
    for row in data.get("dependencies") or []:
        claims.update(row.get("deployed_files") or [])
    return claims


def test_a_path_a_surviving_package_still_needs_keeps_its_line(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6415: gamma is shared by alpha and beta; removing beta keeps gamma's line,
    byte for byte, and the block lists exactly what apm.lock.yaml still records."""
    world = _World(tmp_path, apm_binary_path)
    gamma = world._package("gamma")
    world.packages.add_relative_dependency(world.alpha, gamma)
    world.packages.add_relative_dependency(world.beta, gamma)
    world.depend(world.alpha, world.beta)
    world.ok("install")
    gamma_line = "/.claude/skills/gamma-skill/SKILL.md linguist-generated"
    shared = tuple(sorted((*_ALPHA_LINES, *_BETA_LINES, gamma_line)))
    assert world.attributes.read_bytes() == _block("/", shared).encode()

    world.ok("uninstall", "../beta")

    survivors = tuple(sorted((*_ALPHA_LINES, gamma_line)))
    assert world.attributes.read_bytes() == _block("/", survivors).encode()
    lock = (world.root / "apm.lock.yaml").read_bytes()
    marked = {line.split(" ", 1)[0].lstrip("/") for line in survivors}
    assert {c for c in _deployed_claims(lock) if not c.endswith("/")} >= marked, lock
    # Converged: a repeat install changes neither file's bytes.
    attributes_before, lock_before = world.attributes.read_bytes(), lock
    world.ok("install")
    assert world.attributes.read_bytes() == attributes_before
    assert (world.root / "apm.lock.yaml").read_bytes() == lock_before


def test_gitattributes_is_never_recorded_in_the_lock(tmp_path: Path, apm_binary_path: Path) -> None:
    """#6415: the block APM writes is never an APM-deployed file in apm.lock.yaml,
    through install, a repeat, uninstall and prune."""
    # Control: the oracle sees a claim in either place the lock records one.
    for recorded in (
        b"local_deployed_files:\n- .gitattributes\n",
        b"dependencies:\n- repo_url: o/r\n  deployed_files:\n  - .gitattributes\n",
    ):
        assert any(c.endswith(".gitattributes") for c in _deployed_claims(recorded)), recorded
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha, world.beta)
    lock_path = world.root / "apm.lock.yaml"
    for step in (("install",), ("install",), ("uninstall", "../beta"), ("prune",)):
        world.ok(*step)
        lock = lock_path.read_bytes()
        assert b".gitattributes" not in lock, (step, lock)
        assert not any(c.endswith(".gitattributes") for c in _deployed_claims(lock)), step
    assert world.attributes.read_bytes() == _block("/", _ALPHA_LINES).encode()


def test_after_a_failed_install_the_block_matches_what_is_deployed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6415: an install that fails part way (beta is refused after alpha resolved)
    commits nothing, so the block keeps marking exactly what is deployed, never the
    intended work: .gitattributes and apm.lock.yaml keep their bytes."""
    world = _World(tmp_path, apm_binary_path)
    world.depend(world.alpha)
    world.ok("install")
    lock_path = world.root / "apm.lock.yaml"
    attributes_before, lock_before = world.attributes.read_bytes(), lock_path.read_bytes()
    assert attributes_before == _block("/", _ALPHA_LINES).encode()
    outside = tmp_path / "outside.txt"
    outside.write_text("not the package's\n", encoding="utf-8")
    skill = next(world.beta.root.rglob("SKILL.md")).parent
    (skill / "escape.md").symlink_to(outside)
    world.depend(world.beta)

    failed = world.apm("install")

    assert failed.returncode == 1, _evidence(failed)
    assert world.attributes.read_bytes() == attributes_before
    assert lock_path.read_bytes() == lock_before
    assert b"beta-skill" not in world.attributes.read_bytes()
    assert not (world.root / ".claude" / "skills" / "beta-skill").exists()
