"""RESEARCH (#5838 L3): the local re-pass record replays only an unchanged re-pass.

S93: one input-mutation cell per input the full path reads. Each mutates a world
holding a fresh record, asserts the next run falls through (a miss), and that its
output and resulting state are byte-identical to the full path's on a twin world
with the same mutation and the fast path killed.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import shutil
import stat
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.fixtures.perf.offline import isolated_environment
from tests.fixtures.perf.plugins import _plugin
from tests.utils.apm_launcher import apm_command, guarded_env, is_engine_command

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.promise("P-PERF-count-budgets"),
    pytest.mark.skipif(os.name != "posix", reason="the local re-pass record is POSIX only"),
]

_TRACE = "[i] verdict record: "
_ELAPSED = re.compile(r"in \d+\.\ds\.")


def tree_digest(root: Path) -> tuple[str, int]:
    """sha256 over the relative POSIX path and bytes of every file, plus the count."""
    digest = hashlib.sha256()
    files = sorted((p.relative_to(root).as_posix(), p) for p in root.rglob("*") if p.is_file())
    for rel, path in files:
        data = path.read_bytes()
        digest.update(f"{rel}\0{len(data)}\0".encode())
        digest.update(data)
    return digest.hexdigest()[:16], len(files)


_APM: list[str] = []


@pytest.fixture(autouse=True)
def _cli(apm_binary_path: Path) -> None:
    """Every world runs the CLI the integration suite resolves."""
    _APM[:] = [str(apm_binary_path)]


def _apm() -> list[str]:
    return list(_APM)


class _World:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.isolated, env = isolated_environment(root / "env")
        self.env = {**env, "APM_GITHUB_AUTH_FIRST": "0", "APM_INSTALL_FAST_PATH": "verdict"}
        self.home = self.isolated.home
        rng = random.Random(5838)  # noqa: S311 - a deterministic fixture
        self.plugins = []
        for index in range(2):
            plugin = root / "src" / f"np{index:02d}"
            _plugin(plugin, f"np{index:02d}", [1, 2], rng)
            self.plugins.append(plugin)
        (self.home / ".config" / "opencode").mkdir(parents=True)
        # A Claude user's churning settings file and an unrelated document.
        (self.home / ".claude.json").write_text("{}", encoding="utf-8")
        (self.home / "Documents").mkdir()
        (self.home / "Documents" / "notes.txt").write_text("a\n", encoding="utf-8")
        self.argv = ["install", "-g", "--target", "opencode", *map(str, self.plugins)]

    @property
    def skills(self) -> Path:
        # #5831: user-scope OpenCode skills deploy to the shared ~/.agents/skills.
        return self.home / ".agents" / "skills"

    def install(self, *, kill: bool = False, umask: int = 0o022) -> subprocess.CompletedProcess:
        env = {**self.env, "APM_INSTALL_FAST_PATH": "0"} if kill else self.env
        return subprocess.run(
            [*_apm(), *self.argv],
            cwd=self.home,
            env=guarded_env(env) if is_engine_command(_APM) else env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            preexec_fn=lambda: os.umask(umask),
        )

    def record(self) -> Path:
        (path,) = (self.isolated.config_root / "verdicts").glob("repass-*.rec")
        return path

    def state(self) -> tuple[str, str, str]:
        """Deployed tree, lockfile and APM home package images, root-normalized."""
        lock = (self.isolated.config_root / "apm.lock.yaml").read_text(encoding="utf-8")
        lock = lock.replace(str(self.root), "<root>").replace(self.root.as_posix(), "<root>")
        modules = self.isolated.config_root / "apm_modules"
        modes = sorted(
            (p.relative_to(self.skills).as_posix(), p.stat().st_mode)
            for p in self.skills.rglob("*")
        )
        return (
            tree_digest(self.skills)[0] + hashlib.sha256(repr(modes).encode()).hexdigest()[:8],
            hashlib.sha256(lock.encode()).hexdigest()[:16],
            tree_digest(modules)[0] if modules.is_dir() else "-",
        )


def _trace(result: subprocess.CompletedProcess) -> list[str]:
    return [line[len(_TRACE) :] for line in result.stderr.splitlines() if line.startswith(_TRACE)]


def _out(result: subprocess.CompletedProcess, world: _World) -> str:
    text = result.stdout.replace(str(world.root), "<root>").replace(world.root.as_posix(), "<root>")
    return _ELAPSED.sub("in Xs.", text)


def _recorded(root: Path) -> _World:
    world = _World(root)
    for expected in (None, "recorded"):
        result = world.install()
        assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
        if expected:
            assert any(t.startswith(expected) for t in _trace(result)), result.stderr[-2000:]
    return world


def test_an_unchanged_re_pass_replays_the_recorded_output_and_writes_nothing(tmp_path) -> None:
    world = _recorded(tmp_path / "w")
    recorded = world.install(kill=True)
    before = world.state()
    files = {p: p.stat().st_mtime_ns for p in world.home.rglob("*") if p.is_file()}

    hit = world.install()

    assert hit.returncode == 0
    assert _trace(hit) == ["hit"]
    assert _out(hit, world) == _out(recorded, world)
    assert world.state() == before
    assert {p: p.stat().st_mtime_ns for p in world.home.rglob("*") if p.is_file()} == files


def test_a_recording_run_never_moves_the_git_checkout_cache_roots_ctime(tmp_path) -> None:
    """T-current (#5384): every cache open chmodded checkouts_v1, moving its ctime, so under
    load the recording run saw the root it listed change within the racy grain and its
    replay missed. Opening the cache now leaves an owner-only root untouched."""
    world = _recorded(tmp_path / "w")
    cache = (
        Path(world.env["APM_CACHE_DIR"])
        if "APM_CACHE_DIR" in world.env
        else world.isolated.cache_root
    )
    root = cache / "git" / "checkouts_v1"
    assert root.is_dir()
    before = root.stat().st_ctime_ns

    world.install(kill=True)

    assert root.stat().st_ctime_ns == before
    assert _trace(world.install()) == ["hit"]


def test_a_permission_change_before_any_read_still_records_and_replays(tmp_path) -> None:
    """#5384 record: opening the cache no longer chmods an unchanged root, so this cell
    keeps the read set's permission-change path exercised. A source file's mode changes
    (no content change) before the run reads it; the run falls through, still writes the
    local re-pass record, and the next unchanged run replays it."""
    world = _recorded(tmp_path / "w")
    source = world.plugins[0] / ".claude-plugin" / "plugin.json"
    content = source.read_bytes()
    source.chmod(0o600)
    time.sleep(0.1)  # past the same-device tick lag: the change precedes the run

    seeded = world.install()

    assert seeded.returncode == 0, seeded.stdout[-2000:] + seeded.stderr[-2000:]
    trace = _trace(seeded)
    assert any(t.startswith("miss") for t in trace), seeded.stderr[-2000:]
    assert any(t.startswith("recorded") for t in trace), seeded.stderr[-2000:]
    assert source.read_bytes() == content
    assert stat.S_IMODE(source.stat().st_mode) == 0o600
    assert _trace(world.install()) == ["hit"]


def _edit_source(w: _World) -> None:
    path = w.plugins[0] / "skills" / "np00-s0" / "SKILL.md"
    path.write_text(path.read_text(encoding="utf-8") + "\nmore\n", encoding="utf-8")


def _add_source(w: _World) -> None:
    (w.plugins[1] / "skills" / "np01-s1" / "references" / "extra.md").write_text("x\n")


def _drop_source(w: _World) -> None:
    (w.plugins[1] / "skills" / "np01-s1" / "references" / "ref0.md").unlink()


def _edit_deployed(w: _World) -> None:
    (w.skills / "np00-s0" / "SKILL.md").write_text("user edit\n", encoding="utf-8")


def _drop_deployed(w: _World) -> None:
    (w.skills / "np01-s0" / "SKILL.md").unlink()


def _foreign_file(w: _World) -> None:
    (w.skills / "np00-s0" / "foreign.md").write_text("foreign\n", encoding="utf-8")


def _foreign_skill(w: _World) -> None:
    (w.skills / "mine").mkdir()
    (w.skills / "mine" / "SKILL.md").write_text("---\nname: mine\n---\n", encoding="utf-8")


def _edit_image(w: _World) -> None:
    image = next((w.isolated.config_root / "apm_modules").rglob("SKILL.md"))
    image.write_text("tampered\n", encoding="utf-8")


def _edit_lock(w: _World) -> None:
    lock = w.isolated.config_root / "apm.lock.yaml"
    lock.write_text(lock.read_text(encoding="utf-8").replace("1.0.0", "1.0.1", 1), encoding="utf-8")


def _edit_manifest(w: _World) -> None:
    manifest = w.isolated.config_root / "apm.yml"
    manifest.write_text(manifest.read_text(encoding="utf-8") + "\n", encoding="utf-8")


def _edit_config(w: _World) -> None:
    (w.isolated.config_root / "config.json").write_text(json.dumps({"auto_integrate": True}))


def _untargeted_claude_root(w: _World) -> None:
    # Not a target of this run (--target opencode): no install reads it.
    (w.home / ".claude").mkdir()


def _untargeted_copilot_root(w: _World) -> None:
    (w.home / ".copilot").mkdir()


def _named_component_swapped_for_a_link(w: _World) -> None:
    # A named component above the skills root (~/.agents; OpenCode user skills
    # deploy to ~/.agents/skills, #5831) becomes a link to a byte-identical copy:
    # the full path judges it as a user link (R-5720).
    shutil.move(str(w.home / ".agents"), str(w.root / "dotfiles-agents"))
    (w.home / ".agents").symlink_to(w.root / "dotfiles-agents", target_is_directory=True)


def _home_recreated(w: _World) -> None:
    # HOME replaced at the same path with the same contents (a restore, a profile
    # migration): its device/inode bind the deployment receipts, so it is an input.
    old = w.root / "home-before"
    w.home.rename(old)
    w.home.mkdir(mode=stat.S_IMODE(os.lstat(old).st_mode))
    for entry in list(old.iterdir()):
        entry.rename(w.home / entry.name)


def _new_apm_source_root(w: _World) -> None:
    # The user scope's own sources (~/.apm/), new since the recording run (#6054).
    skill = w.home / ".apm" / "skills" / "mine"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: mine\ndescription: mine\n---\nbody\n")


def _env_change(w: _World) -> None:
    w.env["APM_VERBOSE"] = "1"


def _policy_cache(w: _World) -> None:
    cache = Path(w.env["APM_CACHE_DIR"]) if "APM_CACHE_DIR" in w.env else w.isolated.cache_root
    (cache / "policy_v1").mkdir(parents=True, exist_ok=True)
    (cache / "policy_v1" / "x.json").write_text("{}")


def _plugin_manifest(w: _World) -> None:
    path = w.plugins[0] / ".claude-plugin" / "plugin.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**data, "version": "1.0.1"}), encoding="utf-8")


def _reorder_paths(w: _World) -> None:
    w.argv = [*w.argv[:4], *reversed(w.argv[4:])]


def _target_spelling(w: _World) -> None:
    w.argv = ["install", "--global", "--target=opencode", *w.argv[4:]]


def _source_symlink(w: _World) -> None:
    path = w.plugins[0] / "skills" / "np00-s0" / "SKILL.md"
    twin = w.root / "outside-SKILL.md"
    twin.write_bytes(path.read_bytes())
    path.unlink()
    path.symlink_to(twin)


def _exec_bit(w: _World) -> None:
    path = w.plugins[1] / "skills" / "np01-s1" / "SKILL.md"
    path.chmod(path.stat().st_mode | 0o100)


def _hard_link(w: _World) -> None:
    os.link(w.plugins[0] / "skills" / "np00-s1" / "SKILL.md", w.root / "linked-SKILL.md")


def _fifo_in_source(w: _World) -> None:
    os.mkfifo(w.plugins[0] / "skills" / "np00-s0" / "references" / "pipe.md")


def _key_world_readable(w: _World) -> None:
    (w.isolated.config_root / "verdict.key").chmod(0o644)


def _tampered_record(w: _World) -> None:
    path = w.record()
    data = bytearray(path.read_bytes())
    data[-2] ^= 0x01
    path.write_bytes(bytes(data))


MUTATIONS = {
    f.__name__.lstrip("_"): f
    for f in (
        _add_source,
        _drop_deployed,
        _drop_source,
        _edit_config,
        _edit_deployed,
        _edit_image,
        _edit_lock,
        _edit_manifest,
        _edit_source,
        _env_change,
        _exec_bit,
        _fifo_in_source,
        _hard_link,
        _key_world_readable,
        _reorder_paths,
        _source_symlink,
        _tampered_record,
        _target_spelling,
        _foreign_file,
        _foreign_skill,
        _home_recreated,
        _named_component_swapped_for_a_link,
        _new_apm_source_root,
        _plugin_manifest,
    )
}


def _unrelated_home_file(w: _World) -> None:
    (w.home / "Documents" / "notes.txt").write_text("b\n", encoding="utf-8")


def _new_home_entry(w: _World) -> None:
    # A top-level entry no install reads (a download, a tool's cache dir).
    (w.home / "Downloads").mkdir()


def _claude_json_churn(w: _World) -> None:
    (w.home / ".claude.json").write_text(json.dumps({"numStartups": 7}), encoding="utf-8")


# Drift OUTSIDE the recorded read set: the full path never reads it, so the
# record still serves, and its output and state equal the full path's.
OUTSIDE = {
    f.__name__.lstrip("_"): f
    for f in (
        _claude_json_churn,
        _new_home_entry,
        _policy_cache,
        _unrelated_home_file,
        _untargeted_claude_root,
        _untargeted_copilot_root,
    )
}


@pytest.mark.parametrize("mutation", sorted(MUTATIONS))
def test_every_input_mutation_falls_through_to_the_full_path(tmp_path, mutation) -> None:
    world, twin = _recorded(tmp_path / "w"), _recorded(tmp_path / "t")
    MUTATIONS[mutation](world)
    MUTATIONS[mutation](twin)

    fell = world.install()
    full = twin.install(kill=True)

    assert not any(line == "hit" for line in _trace(fell)), fell.stderr[-2000:]
    assert fell.returncode == full.returncode
    assert _out(fell, world) == _out(full, twin)
    if full.returncode == 0:
        assert world.state() == twin.state()


@pytest.mark.parametrize("drift", sorted(OUTSIDE))
def test_drift_outside_the_read_set_still_replays_the_full_paths_result(tmp_path, drift) -> None:
    world, twin = _recorded(tmp_path / "w"), _recorded(tmp_path / "t")
    OUTSIDE[drift](world)
    OUTSIDE[drift](twin)

    hit = world.install()
    full = twin.install(kill=True)

    assert _trace(hit) == ["hit"], hit.stderr[-2000:]
    assert hit.returncode == full.returncode == 0
    assert _out(hit, world) == _out(full, twin)
    assert world.state() == twin.state()


def _auto_detected(root: Path) -> _World:
    world = _World(root)
    world.argv = ["install", "-g", *map(str, world.plugins)]  # targets detected from HOME
    for expected in (None, "recorded"):
        result = world.install()
        assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
        if expected:
            assert any(t.startswith(expected) for t in _trace(result)), result.stderr[-2000:]
    return world


@pytest.mark.parametrize("root", [".claude", ".copilot"])
def test_a_new_target_root_of_an_auto_detected_run_still_misses(tmp_path, root) -> None:
    """A top-level entry the run's target detection names is an input: never a hit."""
    world, twin = _auto_detected(tmp_path / "w"), _auto_detected(tmp_path / "t")
    (world.home / root).mkdir()
    (twin.home / root).mkdir()

    fell = world.install()
    full = twin.install(kill=True)

    changed = f"{world.home.resolve() / root}"
    assert any(t.startswith("miss (inputs changed: ") and changed in t for t in _trace(fell)), (
        fell.stderr[-2000:]
    )
    assert fell.returncode == full.returncode == 0
    assert _out(fell, world) == _out(full, twin)


def test_a_record_copied_from_another_home_does_not_replay(tmp_path) -> None:
    mine, theirs = _recorded(tmp_path / "mine"), _recorded(tmp_path / "theirs")
    mine.record().write_bytes(theirs.record().read_bytes())

    result = mine.install()

    assert result.returncode == 0
    assert "hit" not in _trace(result)
    assert mine.record().read_bytes() != theirs.record().read_bytes()


def test_concurrent_identical_re_passes_print_the_same_and_change_nothing(tmp_path) -> None:
    world = _recorded(tmp_path / "w")
    recorded = _out(world.install(kill=True), world)
    before = world.state()

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: world.install(), range(2)))

    assert [r.returncode for r in results] == [0, 0]
    assert world.state() == before
    # A hit never prints a diagnostic of its own (a busy lock is a silent miss).
    assert all(_out(r, world) == recorded for r in results if _trace(r) == ["hit"])


def test_a_different_umask_falls_through_with_the_full_paths_modes(tmp_path) -> None:
    world, twin = _recorded(tmp_path / "w"), _recorded(tmp_path / "t")
    for w in (world, twin):
        shutil.rmtree(w.skills / "np00-s0")  # so the run creates files under the new umask

    fell = world.install(umask=0o077)
    full = twin.install(kill=True, umask=0o077)

    assert "hit" not in _trace(fell)
    assert fell.returncode == full.returncode == 0
    assert _out(fell, world) == _out(full, twin)
    assert world.state() == twin.state()


# A sitecustomize for the recording run: another writer appends to one source file
# when _settle starts, after the engine read it (#6053 thread a, Gate B's probe).
_CONCURRENT_EDIT = """
import importlib.abc, importlib.util, os, sys

FLAG, EDIT = os.environ["REPASS_EDIT_FLAG"], os.environ["REPASS_EDIT_FILE"]
# A time-preserving tool (cp -p, rsync -t, tar x): same size, mtime restored.
RESTORE = os.environ.get("REPASS_RESTORE_MTIME") == "1"


def _edit():
    from apm_cli.install import read_set

    saved = list(read_set._ACTIVE)
    read_set._ACTIVE.clear()
    read_set._bind(None)
    try:
        os.unlink(FLAG)
        if RESTORE:
            before = os.stat(EDIT)
            data = open(EDIT, "rb").read()
            with open(EDIT, "r+b") as handle:
                handle.write(data.swapcase())
            os.utime(EDIT, ns=(before.st_atime_ns, before.st_mtime_ns))
            return
        with open(EDIT, "a", encoding="utf-8") as handle:
            handle.write("\\nconcurrent edit\\n")
    finally:
        read_set._ACTIVE.extend(saved)
        read_set._bind(saved[-1] if saved else None)


class _Loader(importlib.abc.Loader):
    def __init__(self, inner):
        self.inner = inner

    def create_module(self, spec):
        return self.inner.create_module(spec)

    def exec_module(self, module):
        self.inner.exec_module(module)
        real = module._settle

        def settle(*args, **kwargs):
            if os.path.exists(FLAG):
                _edit()
            return real(*args, **kwargs)

        module._settle = settle


class _Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name != "apm_cli.install.local_repass_record":
            return None
        sys.meta_path.remove(self)
        try:
            spec = importlib.util.find_spec(name)
        finally:
            sys.meta_path.insert(0, self)
        if spec is not None:
            spec.loader = _Loader(spec.loader)
        return spec


sys.meta_path.insert(0, _Finder())
"""


@pytest.mark.parametrize(
    ("restore_mtime", "under_tmpdir"),
    [(False, False), (True, False), (False, True)],
    ids=["edit", "mtime-restored", "source-under-tmpdir"],
)
def test_a_concurrent_source_edit_before_settle_is_never_replayed_as_a_no_op(
    tmp_path, restore_mtime, under_tmpdir
) -> None:
    """#6053 (a), Gate B: a source edited after the engine read it and before the
    recording run settles is never recorded with that run's no-op result; the next
    run takes the full path and deploys the edit.

    Every run of this cell drives the source entry point: the edit is injected
    through a sitecustomize, which a frozen binary never imports, and all three
    runs must be the same build for a record to apply."""

    _APM[:] = apm_command(instrumented=True)
    world = _World(tmp_path / "w")
    if under_tmpdir:
        # #6053 H2 through recording()'s wiring: the run's tempfile.gettempdir() holds
        # the local plugin source, which must still be judged like any other input.
        world.env = {**world.env, "TMPDIR": os.path.realpath(world.plugins[0].parent)}
    edit = world.plugins[0] / "skills" / "np00-s0" / "SKILL.md"
    flag = tmp_path / "flag"
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(_CONCURRENT_EDIT, encoding="utf-8")
    first = world.install()
    assert first.returncode == 0, first.stderr[-1500:]
    world.env = {
        **world.env,
        "PYTHONPATH": str(site),
        "REPASS_EDIT_FLAG": str(flag),
        "REPASS_EDIT_FILE": str(edit),
        # Gate B W-NO-CTIME: a same-size edit that restores mtime moves only ctime.
        "REPASS_RESTORE_MTIME": "1" if restore_mtime else "0",
    }
    flag.write_text("x", encoding="utf-8")
    second = world.install()  # the no-op run that would record; the edit lands at _settle
    assert second.returncode == 0, second.stderr[-1500:]
    assert not flag.exists()
    assert not any(t.startswith("recorded") for t in _trace(second)), _trace(second)

    third = world.install()

    assert third.returncode == 0, third.stderr[-1500:]
    assert "hit" not in _trace(third), _trace(third)
    deployed = world.skills / "np00-s0" / "SKILL.md"
    assert deployed.read_text(encoding="utf-8") == edit.read_text(encoding="utf-8")


# A sitecustomize for the recording run: the run itself makes a no-op chmod on an
# input (the git checkout cache root) right after the read set starts noting, before
# any read of it, as the cache used to on every open (#5384 record 7713055761).
_IN_RUN_NOOP_CHMOD = """
import importlib.abc, importlib.util, os, stat, sys

FLAG, TARGET = os.environ["REPASS_CHMOD_FLAG"], os.environ["REPASS_CHMOD_PATH"]


class _Loader(importlib.abc.Loader):
    def __init__(self, inner):
        self.inner = inner

    def create_module(self, spec):
        return self.inner.create_module(spec)

    def exec_module(self, module):
        self.inner.exec_module(module)
        real = module.start

        def start(*args, **kwargs):
            # The flag goes before the read set starts: the hook's own I/O is not the run's.
            armed = os.path.exists(FLAG)
            if armed:
                os.unlink(FLAG)
            reads = real(*args, **kwargs)
            if reads is not None and armed:
                os.chmod(TARGET, stat.S_IMODE(os.stat(TARGET).st_mode))
                verdict = "seen" if TARGET in reads.chmodded else "unseen"
                sys.__stderr__.write("REPASS_CHMOD " + verdict + "\\n")
            return reads

        module.start = start


class _Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name != "apm_cli.install.read_set":
            return None
        sys.meta_path.remove(self)
        try:
            spec = importlib.util.find_spec(name)
        finally:
            sys.meta_path.insert(0, self)
        if spec is not None:
            spec.loader = _Loader(spec.loader)
        return spec


sys.meta_path.insert(0, _Finder())
"""


def test_a_no_op_chmod_inside_the_recording_run_still_records_and_replays(tmp_path) -> None:
    """#5384 record: opening the cache no longer chmods an unchanged root, so this cell
    drives the read set's in-run permission-change path itself. The recording run makes
    a no-op chmod on checkouts_v1 while its read set is noting, before any read of it;
    the read set sees it, the run still writes the record, and the next run replays it.

    Every run drives the shipped console script (#6295): the chmod is injected
    through a sitecustomize, which a frozen binary never imports."""
    _APM[:] = apm_command(instrumented=True)
    world = _World(tmp_path / "w")
    cache = (
        Path(world.env["APM_CACHE_DIR"])
        if "APM_CACHE_DIR" in world.env
        else world.isolated.cache_root
    )
    root = cache / "git" / "checkouts_v1"
    flag, site = tmp_path / "flag", tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(_IN_RUN_NOOP_CHMOD, encoding="utf-8")
    world.env = {
        **world.env,
        "PYTHONPATH": str(site),
        "REPASS_CHMOD_FLAG": str(flag),
        "REPASS_CHMOD_PATH": os.path.normpath(str(root)),
    }
    first = world.install()
    assert first.returncode == 0, first.stderr[-1500:]
    assert root.is_dir()
    mode = stat.S_IMODE(root.stat().st_mode)
    flag.write_text("x", encoding="utf-8")

    recording = world.install()

    assert recording.returncode == 0, recording.stderr[-1500:]
    assert not flag.exists()
    assert "REPASS_CHMOD seen" in recording.stderr.splitlines(), recording.stderr[-1500:]
    assert any(t.startswith("recorded") for t in _trace(recording)), recording.stderr[-1500:]
    assert stat.S_IMODE(root.stat().st_mode) == mode
    assert _trace(world.install()) == ["hit"]


def test_an_explicit_claude_target_never_replays_a_new_claude_root(tmp_path) -> None:
    """With --target claude, ~/.claude is an input. These local plugins install as
    Claude native plugins, whose warning line means no record is ever written (W3d
    A2), so no run replays; a re-created ~/.claude still runs the full path."""
    world, twin = _World(tmp_path / "w"), _World(tmp_path / "t")
    for w in (world, twin):
        w.argv = ["install", "-g", "--target", "claude", *map(str, w.plugins)]
        for _ in range(2):
            assert w.install().returncode == 0
        shutil.rmtree(w.home / ".claude")
        (w.home / ".claude").mkdir()

    fell = world.install()
    full = twin.install(kill=True)

    assert "hit" not in _trace(fell), fell.stderr[-2000:]
    assert any(t.startswith("no record") for t in _trace(fell)), fell.stderr[-2000:]
    assert fell.returncode == full.returncode == 0
    assert _out(fell, world) == _out(full, twin)


def _dangling_claude(world: _World) -> Path:
    real = world.home / "claude-real"
    (world.home / ".claude").symlink_to(real)
    return real


def test_a_dangling_target_root_link_that_becomes_valid_misses(tmp_path) -> None:
    """#6053 (b) regression trap, Gate B: a target root linked to a missing directory
    is keyed through its chain; once the directory exists the record no longer holds.
    The run detects its targets, so the now-valid ~/.claude is one of them."""
    world = _World(tmp_path / "w")
    world.argv = ["install", "-g", *map(str, world.plugins)]
    real = _dangling_claude(world)
    for _ in range(2):
        world.install()
    recorded = world.install()
    real.mkdir()

    after = world.install()

    assert recorded.returncode == 0 and after.returncode == 0, after.stderr[-1500:]
    assert real.is_dir()
    assert "hit" not in _trace(after), _trace(after)


def test_a_dangling_untargeted_root_link_that_becomes_valid_replays_the_full_result(
    tmp_path,
) -> None:
    """With --target opencode, ~/.claude is no input: its link turning valid changes
    nothing the full path prints or writes, so a hit must equal it (#5838 D0a)."""
    world, twin = _World(tmp_path / "w"), _World(tmp_path / "t")
    reals = [_dangling_claude(w) for w in (world, twin)]
    for w in (world, twin):
        for _ in range(2):
            w.install()
    for real in reals:
        real.mkdir()

    hit = world.install()
    full = twin.install(kill=True)

    assert hit.returncode == full.returncode == 0
    assert _out(hit, world) == _out(full, twin)
    assert world.state() == twin.state()
    assert [list((w.home / "claude-real").iterdir()) for w in (world, twin)] == [[], []]


def test_a_plugin_under_the_runs_temp_dir_records_and_hits(tmp_path) -> None:
    """#6053 H2 positive control: with the run's tempfile.gettempdir() holding the
    local plugin source (realpath'd, so macOS /var links do not hide it), an unedited
    re-pass records and the next run hits; only a concurrent edit makes no record."""
    world = _World(tmp_path / "w")
    world.env = {**world.env, "TMPDIR": os.path.realpath(world.plugins[0].parent)}
    first = world.install()
    assert first.returncode == 0, first.stderr[-1500:]

    second = world.install()

    assert second.returncode == 0, second.stderr[-1500:]
    assert any(t.startswith("recorded") for t in _trace(second)), _trace(second)
    third = world.install()
    assert third.returncode == 0, third.stderr[-1500:]
    assert "hit" in _trace(third), _trace(third)


def test_a_records_directory_others_can_write_makes_no_record_and_no_probe(tmp_path) -> None:
    """#5838 record v3 Ta-1, cell (2): the record's own directories are judged before
    the listing probe creates anything inside them; a records directory others can
    write makes no record, and the probe never runs there."""
    world = _World(tmp_path / "w")
    first = world.install()
    assert first.returncode == 0, first.stderr[-1500:]
    records = world.isolated.config_root / "verdicts"
    records.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(records, 0o720)  # group may write: not private

    second = world.install()

    assert second.returncode == 0, second.stderr[-1500:]
    assert any("records directory not private" in t for t in _trace(second)), _trace(second)
    assert not (records / ".listing-probe").exists()
    assert not list(records.glob("repass-*.rec"))


def test_a_dangling_link_at_the_records_directory_makes_no_record_and_the_install_passes(
    tmp_path,
) -> None:
    """Ta-1 (AUD): a link left where the records directory belongs refuses the record;
    the install's own result stands."""
    world = _World(tmp_path / "w")
    first = world.install()
    assert first.returncode == 0, first.stderr[-1500:]
    records = world.isolated.config_root / "verdicts"
    if records.is_dir():
        for entry in records.iterdir():
            entry.unlink()
        records.rmdir()
    records.symlink_to(tmp_path / "nowhere")

    second = world.install()

    assert second.returncode == 0, second.stderr[-1500:]
    assert any(t.startswith("no record") for t in _trace(second)), _trace(second)
    assert records.is_symlink() and not (tmp_path / "nowhere").exists()


def test_a_file_at_the_listing_probe_path_still_records_and_hits(tmp_path) -> None:
    """N1 (TA-NO-ISDIR): a regular file at records/.listing-probe only costs the device
    proof: the re-pass still records (on the conservative grain) and the next run hits."""
    world = _World(tmp_path / "w")
    first = world.install()
    assert first.returncode == 0, first.stderr[-1500:]
    records = world.isolated.config_root / "verdicts"
    records.mkdir(mode=0o700, parents=True, exist_ok=True)
    (records / ".listing-probe").write_bytes(b"not a directory")
    import time

    time.sleep(2.5)  # past the 2 s grain an unproven device keeps

    second = world.install()

    assert second.returncode == 0, second.stderr[-1500:]
    assert any(t.startswith("recorded") for t in _trace(second)), _trace(second)
    third = world.install()
    assert third.returncode == 0, third.stderr[-1500:]
    assert "hit" in _trace(third), _trace(third)
    assert (records / ".listing-probe").read_bytes() == b"not a directory"
