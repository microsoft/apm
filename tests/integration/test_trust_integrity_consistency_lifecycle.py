"""Trust and integrity consistency across bundle, uninstall, update and unpack (#4027).

Hermetic chains against the installed CLI:

* a local bundle install resolves org policy as a package install does, so
  a cold policy cache still applies org ``executables.deny_all`` and an
  unavailable policy under ``fetch_failure_default: block`` fails closed;
* uninstall's survivor rebuild reads trust through the same policy-outcome
  owner, so an unverifiable org policy fails closed instead of dropping the
  org layer;
* ``apm update`` on an unchanged commit rebuilds a modified cache copy from
  its commit with a warning; when the commit can no longer be fetched it
  refuses, names the package and leaves the lock untouched, while a moved
  commit is accepted;
* ``apm update`` verifies an unchanged registry version against its locked
  hash, while a new registry version re-locks (#4125);
* ``apm unpack`` never deploys executable content;
* the ``apm audit --ci`` drift replay and the lifecycle script gate route the
  org policy outcome as install does (#4079).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import zipfile
from pathlib import Path

import pytest

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.security.executables import local_bundle_approval_key
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._lockfile_compat_kit import assert_newer_warning_once
from tests.integration._policy_scope_kit import (
    ORG,
    PolicyScopeWorld,
    PublishedPackage,
    file_digest,
    lock_repo_urls,
    output,
    run_step,
    tree_snapshot,
    write,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_github_https_fixture import (
    local_github_https_fixture,
    openssl_executable,
)
from tests.utils.local_scripted_https_proxy import (
    ScriptedHttpsProxy,
    ScriptedRequest,
    ScriptedResponse,
    local_scripted_https_proxy,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.skipif(os.name == "nt", reason="posix hook scripts"),
    pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI not available"),
]

_POLICY = {"name": "contoso-policy", "version": "1.0.0", "enforcement": "block"}


def _hooked_tree(root: Path, name: str) -> None:
    write(
        root / "apm.yml",
        f"name: {name}\nversion: 1.0.0\ndescription: hooks\nlicense: MIT\n"
        "targets: [claude]\ndependencies:\n  apm: []\n",
    )
    write(
        root / ".apm" / "skills" / f"{name}-skill" / "SKILL.md",
        f"---\nname: {name}-skill\ndescription: {name} skill\n---\n# {name}\n",
    )
    hook = {
        "hooks": {
            "PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/x.sh"}]}
            ]
        }
    }
    write(root / ".apm" / "hooks" / "hooks.json", json.dumps(hook))
    script = root / ".apm" / "hooks" / "scripts" / "x.sh"
    write(script, f"#!/bin/sh\necho {name}\n")
    script.chmod(0o755)


def _publish_hooked(world: PolicyScopeWorld, name: str) -> PublishedPackage:
    source = world.isolated.package_root / name
    _hooked_tree(source, name)
    repository = world.repositories.create(name, source_tree=source)
    commit = world.repositories.commit(repository, message=f"{name} v1.0.0")
    world.repositories.tag(repository, "v1.0.0", commit)
    published = PublishedPackage(name=name, repository=repository, commit=commit)
    world.packages[name] = published
    return published


def _runner(apm_binary_path: Path) -> ApmLifecycleRunner:
    return ApmLifecycleRunner((str(apm_binary_path),), scenario_timeout_seconds=900)


def _packed_hook_bundle(
    world: PolicyScopeWorld, runner: ApmLifecycleRunner, env: dict, out: Path, *fmt: str
) -> Path:
    producer = world.isolated.work_root / "hookpkg"
    _hooked_tree(producer, "hookpkg")
    (producer / ".claude").mkdir()
    run_step(runner, ("install", "--no-policy"), cwd=producer, env=env, step="producer-install")
    run_step(runner, ("pack", "-o", str(out), *fmt), cwd=producer, env=env, step="pack")
    return out / "hookpkg-1.0.0"


def _bundle_key(bundle: Path) -> str:
    info = detect_local_bundle(bundle)
    return local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )


def _allow(project: Path, key: str) -> None:
    manifest = load_yaml(project / "apm.yml")
    manifest["executables"] = {"allow": {key: {"hooks": True}}}
    dump_yaml(manifest, project / "apm.yml")


def _hooks_deployed(project: Path) -> bool:
    settings = project / ".claude" / "settings.json"
    return settings.exists() and "PreToolUse" in settings.read_text(encoding="utf-8")


def test_local_bundle_applies_org_policy_on_a_cold_cache(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    world.publish_policy({**_POLICY, "executables": {"deny_all": True}})
    runner = _runner(apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        bundle = _packed_hook_bundle(world, runner, env, tmp_path / "out")
        project = world.consumer(targets=("claude",))
        (project / ".claude").mkdir()
        _allow(project, _bundle_key(bundle))
        world.clear_policy_cache()

        result = run_step(
            runner, ("install", str(bundle)), cwd=project, env=env, step="bundle-cold-cache"
        )

        assert not _hooks_deployed(project), output(result)

        # Control: without the org ceiling the same approved bundle deploys hooks.
        world.publish_policy(_POLICY)
        world.clear_policy_cache()
        result = run_step(
            runner, ("install", str(bundle)), cwd=project, env=env, step="bundle-control"
        )
        assert _hooks_deployed(project), output(result)


def test_local_bundle_fails_closed_when_policy_is_unavailable_under_block(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    runner = _runner(apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        bundle = _packed_hook_bundle(world, runner, env, tmp_path / "out")
        project = world.consumer(
            targets=("claude",), extra={"policy": {"fetch_failure_default": "block"}}
        )
        (project / ".claude").mkdir()
        _allow(project, _bundle_key(bundle))
        before = sorted(p.relative_to(project).as_posix() for p in project.rglob("*"))

        # A dry-run previews without failing and writes nothing.
        preview = run_step(
            runner,
            ("install", str(bundle), "--dry-run"),
            cwd=project,
            env=env,
            step="bundle-unavailable-block-dry-run",
        )
        assert "[dry-run]" in output(preview), output(preview)
        assert not _hooks_deployed(project)
        assert sorted(p.relative_to(project).as_posix() for p in project.rglob("*")) == before

        result = run_step(
            runner,
            ("install", str(bundle)),
            cwd=project,
            env=env,
            step="bundle-unavailable-block",
            expected=1,
        )

        assert "fetch_failure_default=block" in output(result)
        assert not _hooks_deployed(project)
        after = sorted(p.relative_to(project).as_posix() for p in project.rglob("*"))
        assert after == before


def test_uninstall_survivor_rebuild_fails_closed_on_unverifiable_policy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    hooked = _publish_hooked(world, "pkg-hooked")
    other = world.publish_package("pkg-b")
    world.publish_policy(_POLICY)
    runner = _runner(apm_binary_path)
    project = world.consumer(
        dependencies=[f"{hooked.slug}#v1.0.0", f"{other.slug}#v1.0.0"],
        targets=("claude",),
        extra={"executables": {"allow": {f"{ORG}/pkg-hooked": {"hooks": True}}}},
    )
    (project / ".claude").mkdir()

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        run_step(runner, ("install",), cwd=project, env=env, step="install")
        assert _hooks_deployed(project)

        manifest = load_yaml(project / "apm.yml")
        manifest["policy"] = {"hash": f"sha256:{'0' * 64}"}
        dump_yaml(manifest, project / "apm.yml")
        settings_before = file_digest(project / ".claude" / "settings.json")

        result = run_step(
            runner,
            ("uninstall", other.slug),
            cwd=project,
            env=env,
            step="uninstall-hash-mismatch",
            expected=1,
        )

        text = output(result)
        assert "hash mismatch" in text.lower(), text
        assert "no APM writes were made" in text, text
        # The refusal comes before the first write (#4185): nothing is removed
        # and the survivor's hooks are neither rebuilt nor re-admitted.
        assert lock_repo_urls(project) == {hooked.slug, other.slug}
        assert file_digest(project / ".claude" / "settings.json") == settings_before


def _cached_checkout(world: PolicyScopeWorld, name: str) -> list[Path]:
    return [
        path
        for path in world.isolated.cache_root.rglob("SKILL.md")
        if f"{name}-skill" in path.parent.name
    ]


def _drop_committed_skill(pkg: PublishedPackage, env: dict) -> None:
    """Remove the skill blob of the locked commit from the served repository."""
    origin = pkg.repository.origin
    rel = f".apm/skills/{pkg.name}-skill/SKILL.md"
    blob = _git(origin, env, "rev-parse", f"{pkg.commit.sha}:{rel}").strip()
    loose = origin / "objects" / blob[:2] / blob[2:]
    assert loose.is_file(), loose
    loose.chmod(0o644)
    loose.unlink()


def test_update_refuses_a_modified_cache_copy_it_cannot_rebuild(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    pkg = world.publish_package("pkg-a")
    runner = _runner(apm_binary_path)
    project = world.consumer(dependencies=[f"{pkg.slug}#v1.0.0"])

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        run_step(runner, ("install", "--no-policy"), cwd=project, env=env, step="install")
        cached = _cached_checkout(world, "pkg-a")
        assert cached, sorted(str(p) for p in world.isolated.cache_root.rglob("*"))[:80]
        altered = b"# altered\n"
        for path in cached:
            path.write_bytes(altered)
        shutil.rmtree(project / "apm_modules")
        # The tag still resolves, but the commit can no longer be fetched.
        _drop_committed_skill(pkg, world.git_env())
        lock_before = file_digest(project / "apm.lock.yaml")
        project_before = tree_snapshot(project, exclude=(".git", "apm_modules"))

        result = run_step(
            runner,
            ("update", "--yes"),
            cwd=project,
            env=env,
            step="update-same-commit",
            expected=1,
        )

        text = " ".join(output(result).split())
        assert re.search(
            r"Cached copy of \S*pkg-a \(\S+ @ [0-9a-f]{12}\) failed verification against its commit",
            text,
        ), output(result)
        assert re.search(r"\[x\][^\[]*contoso/pkg-a", text), output(result)
        assert file_digest(project / "apm.lock.yaml") == lock_before
        assert tree_snapshot(project, exclude=(".git", "apm_modules")) == project_before
        modules = project / "apm_modules"
        assert not any(
            path.read_bytes() == altered for path in modules.rglob("*") if path.is_file()
        ), sorted(str(path) for path in modules.rglob("*"))


def test_update_accepts_new_content_for_a_moved_commit(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    pkg = world.publish_package("pkg-a")
    runner = _runner(apm_binary_path)
    project = world.consumer(dependencies=[pkg.slug])

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        run_step(runner, ("install", "--no-policy"), cwd=project, env=env, step="install")
        before = load_yaml(project / "apm.lock.yaml")["dependencies"][0]
        skill = pkg.repository.worktree / ".apm" / "skills" / "pkg-a-skill" / "SKILL.md"
        skill.write_text(skill.read_text(encoding="utf-8") + "v2\n", encoding="utf-8")
        world.repositories.commit(pkg.repository, message="pkg-a v2")

        result = run_step(
            runner, ("update", "--yes", "--verbose"), cwd=project, env=env, step="update-moved"
        )

        after = load_yaml(project / "apm.lock.yaml")["dependencies"][0]
        assert after["resolved_commit"] != before["resolved_commit"]
        assert after["content_hash"] != before["content_hash"]
        text = "".join(output(result).split())
        assert "Newlockedcontentfor1dependency" in text, output(result)
        assert after["content_hash"] in text, output(result)

        # Nothing moved, so nothing is reported.
        again = run_step(runner, ("update", "--yes"), cwd=project, env=env, step="update-again")
        assert "New locked content" not in output(again), output(again)


_REGISTRY_HOST = "registry.corp.example"
_GUIDE = ".github/instructions/guide.instructions.md"


def _registry_archive(version: str, body: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as package:
        for name, text in (
            ("apm.yml", f"name: widget\nversion: {version}\ndescription: fixture\n"),
            (
                ".apm/instructions/guide.instructions.md",
                f"---\napplyTo: '**'\ndescription: guide\n---\n# {body}\n",
            ),
        ):
            info = zipfile.ZipInfo(name, date_time=(2000, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            package.writestr(info, text)
    return buffer.getvalue()


def _archive_hash(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


class _RegistryWorld:
    """A consumer of ``acme/widget`` from a scripted REST registry, policy on.

    PROMISE: source.ref_cache_coherent -- a registry package is its name plus
    exact version; ``apm update`` re-locks only a moved version (#4125).
    CELL: OP=update SRC=registry PRIM=instruction SCOPE=project TGT=copilot
    """

    def __init__(self, tmp_path: Path, apm_binary_path: Path) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        self.runner = _runner(apm_binary_path)
        self.archives = {"1.0.0": _registry_archive("1.0.0", "one")}
        self.project = self.isolated.work_root / "consumer"
        write(self.project / ".github" / "copilot-instructions.md", "# c\n")
        write(
            self.project / "apm.yml",
            "name: consumer\nversion: 1.0.0\ndescription: registry consumer\n"
            "targets: [copilot]\n"
            f"registries:\n  fixture:\n    url: https://{_REGISTRY_HOST}/apm\n"
            "  default: fixture\ndependencies:\n  apm:\n    - acme/widget#^1.0.0\n",
        )

    def handle(self, request: ScriptedRequest) -> ScriptedResponse:
        tail = request.path.rstrip("/").split("/v1/packages/acme/widget/", 1)[-1]
        if tail == "versions":
            entries = [
                {
                    "version": version,
                    "digest": hashlib.sha256(data).hexdigest(),
                    "published_at": "2026-01-01T00:00:00Z",
                }
                for version, data in self.archives.items()
            ]
            body = json.dumps({"versions": entries}).encode()
            return ScriptedResponse(200, {"Content-Type": "application/json"}, body)
        version = tail.removeprefix("versions/").removesuffix("/download")
        if version in self.archives:
            return ScriptedResponse(
                200, {"Content-Type": "application/zip"}, self.archives[version]
            )
        return ScriptedResponse(404)

    def serve(self):
        return local_scripted_https_proxy(self.isolated.root / "tls", {_REGISTRY_HOST: self.handle})

    def run(self, env: dict, *args: str, step: str, expected: int = 0):
        result = run_step(
            self.runner, args, cwd=self.project, env=env, step=step, expected=expected
        )
        for stream in (result.stdout, result.stderr):
            assert stream.isascii(), output(result)
            status = [line.strip() for line in stream.splitlines() if line.startswith("[")]
            assert len(status) == len(set(status)), output(result)
        return result

    def install(self, proxy: ScriptedHttpsProxy) -> dict:
        env = proxy.child_environment(self.isolated.subprocess_env())
        env["APM_NON_INTERACTIVE"] = "1"
        self.run(env, "experimental", "enable", "registries", step="enable")
        self.run(env, "install", step="install")
        return env

    def locked(self) -> dict:
        return load_yaml(self.project / "apm.lock.yaml")["dependencies"][0]

    def snapshot(self) -> tuple[LifecycleStateSnapshot, dict[str, str]]:
        state = LifecycleStateSnapshot.capture(self.project, targets=("copilot",))
        return state, tree_snapshot(self.project, exclude=(".git", "apm_modules"))


def _changed(before: dict[str, str], after: dict[str, str]) -> set[str]:
    return {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}


def test_update_refuses_altered_bytes_for_an_unchanged_registry_version(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _RegistryWorld(tmp_path, apm_binary_path)
    with world.serve() as proxy:
        env = world.install(proxy)
        locked = world.locked()
        assert locked["version"] == "1.0.0", locked
        altered = _registry_archive("1.0.0", "altered")
        world.archives["1.0.0"] = altered
        shutil.rmtree(world.project / "apm_modules")
        state_before, files_before = world.snapshot()

        result = world.run(env, "update", "--yes", step="update-same-version", expected=1)

        state_after, files_after = world.snapshot()
        assert state_after == state_before, output(result)
        assert _changed(files_before, files_after) == set(), output(result)
        text = output(result)
        flat = "".join(text.split())
        assert "[x]" in text, text
        assert "Contenthashmismatchforacme/widgetversion1.0.0" in flat, text
        assert f"expected{locked['resolved_hash']},got{_archive_hash(altered)}" in flat, text

        # Printed hint: clean the cache and retry; the same bytes still fail closed.
        world.run(env, "cache", "clean", "--yes", step="hint-cache-clean")
        world.run(env, "update", "--yes", step="hint-retry", expected=1)
        assert world.snapshot()[1] == files_after

        # Printed hint: drop the lock entry and run apm install to accept the bytes.
        lock = load_yaml(world.project / "apm.lock.yaml")
        lock["dependencies"] = []
        dump_yaml(lock, world.project / "apm.lock.yaml")
        hinted = world.run(env, "install", step="hint-install")
        accepted = world.locked()
        assert (accepted["version"], accepted["resolved_hash"]) == ("1.0.0", _archive_hash(altered))
        # The dropped entry took its deployment record, so the file is announced as
        # skipped with the move-aside remedy, never --force (RA-008).
        hinted_text = " ".join(output(hinted).split())
        assert "1 file skipped -- local files exist, not managed by APM" in hinted_text, hinted_text
        assert "Move the local files aside, then run 'apm install'" in hinted_text, hinted_text
        assert "--force" not in hinted_text, hinted_text
        guide = world.project / _GUIDE
        guide.rename(guide.with_name(guide.name + ".aside"))
        world.run(env, "install", step="hint-move-aside-install")
        assert "altered" in guide.read_text(encoding="utf-8")


def test_update_accepts_a_new_registry_version(tmp_path: Path, apm_binary_path: Path) -> None:
    world = _RegistryWorld(tmp_path, apm_binary_path)
    with world.serve() as proxy:
        env = world.install(proxy)
        locked = world.locked()

        # An unchanged version whose bytes match the lock re-downloads and is accepted.
        shutil.rmtree(world.project / "apm_modules")
        world.run(env, "cache", "clean", "--yes", step="cold-cache")
        state_before, files_before = world.snapshot()
        world.run(env, "update", "--yes", step="update-same-version-intact")
        assert world.snapshot() == (state_before, files_before)
        assert world.locked()["resolved_hash"] == locked["resolved_hash"]

        world.archives["1.1.0"] = _registry_archive("1.1.0", "two")
        state_before, files_before = world.snapshot()

        result = world.run(env, "update", "--yes", "--verbose", step="update-moved-version")

        state_after, files_after = world.snapshot()
        assert _changed(files_before, files_after) == {"apm.lock.yaml", _GUIDE}, output(result)
        assert state_after.manifest_bytes == state_before.manifest_bytes
        after = world.locked()
        assert after["version"] == "1.1.0", after
        assert after["resolved_hash"] == _archive_hash(world.archives["1.1.0"])
        assert after["content_hash"] != locked["content_hash"]
        assert "two" in (world.project / _GUIDE).read_text(encoding="utf-8")
        flat = "".join(output(result).split())
        assert "Newlockedcontentfor1dependency" in flat, output(result)
        assert after["content_hash"] in flat, output(result)

        # I2: the converged update changes no bytes and reports nothing new.
        again = world.run(env, "update", "--yes", step="update-again")
        assert world.snapshot() == (state_after, files_after)
        assert "New locked content" not in output(again), output(again)


def _packed_hooked_dependency_bundle(
    world: PolicyScopeWorld, runner: ApmLifecycleRunner, env: dict, out: Path
) -> Path:
    """Pack a ``--format apm`` bundle whose dependency deploys hooks."""
    hooked = world.packages["pkg-hooked"]
    producer = world.consumer(
        "producer",
        dependencies=[f"{hooked.slug}#v1.0.0"],
        targets=("claude",),
        extra={"executables": {"allow": {hooked.slug: {"hooks": True}}}},
    )
    (producer / ".claude").mkdir()
    run_step(runner, ("install", "--no-policy"), cwd=producer, env=env, step="producer")
    assert _hooks_deployed(producer)
    run_step(
        runner, ("pack", "--format", "apm", "-o", str(out)), cwd=producer, env=env, step="pack"
    )
    return next(out.iterdir())


def test_unpack_refuses_executable_content(tmp_path: Path, apm_binary_path: Path) -> None:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    _publish_hooked(world, "pkg-hooked")
    runner = _runner(apm_binary_path)
    target = world.isolated.work_root / "target"
    target.mkdir()
    (target / ".claude").mkdir()

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        bundle = _packed_hooked_dependency_bundle(world, runner, env, tmp_path / "out")

        result = run_step(
            runner, ("unpack", str(bundle)), cwd=target, env=env, step="unpack", expected=1
        )

    text = output(result)
    assert "Refusing to unpack" in text, text
    # Rich may wrap the long path, so compare with all whitespace removed.
    assert "".join(f"apm install {bundle}".split()) in "".join(text.split()), text
    assert not any((target / ".claude").iterdir())
    assert [p.name for p in target.iterdir()] == [".claude"]


def _user_manifest(root: Path, grants: dict, target: str) -> None:
    dump_yaml(
        {
            "name": "user",
            "version": "0.1.0",
            "targets": [target],
            "executables": {"allow": grants},
        },
        root / "apm.yml",
    )


def _user_hooks_deployed(home: Path, target: str) -> bool:
    if target == "claude":
        return _hooks_deployed(home)
    hooks = home / ".copilot" / "hooks"
    return hooks.is_dir() and any(hooks.rglob("*"))


@pytest.mark.parametrize("target", ["claude", "copilot"])
def test_global_bundle_reads_user_scope_from_apm_home_outside_home(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    runner = _runner(apm_binary_path)
    env = world.isolated.subprocess_env()
    bundle = _packed_hook_bundle(world, runner, env, tmp_path / "out")
    key = _bundle_key(bundle)
    home = world.isolated.home
    apm_home = tmp_path / "elsewhere" / "apm-home"
    apm_home.mkdir(parents=True)
    env = {**env, "APM_HOME": str(apm_home)}
    (home / f".{target}").mkdir(exist_ok=True)
    # A grant under ~/.apm is not the user scope when APM_HOME points elsewhere.
    (home / ".apm").mkdir(exist_ok=True)
    _user_manifest(home / ".apm", {key: {"hooks": True}}, target)
    _user_manifest(apm_home, {}, target)

    result = run_step(
        runner,
        ("install", "-g", str(bundle), "--no-policy"),
        cwd=world.isolated.work_root,
        env=env,
        step="global-bundle-ungranted",
    )

    assert not _user_hooks_deployed(home, target), output(result)
    assert (apm_home / "apm.lock.yaml").is_file()
    assert not (home / ".apm" / "apm.lock.yaml").exists()
    assert not (home / "apm.lock.yaml").exists()

    # Control: the grant in APM_HOME admits the same bundle's hooks.
    _user_manifest(apm_home, {key: {"hooks": True}}, target)
    result = run_step(
        runner,
        ("install", "-g", str(bundle), "--no-policy"),
        cwd=world.isolated.work_root,
        env=env,
        step="global-bundle-granted",
    )
    assert _user_hooks_deployed(home, target), output(result)
    lock = load_yaml(apm_home / "apm.lock.yaml")
    assert any(path.endswith("/x.sh") for path in lock.get("local_deployed_files") or []), lock


_COPILOT_HOOK = ".github/hooks/hookpkg-hooks.json"


def _target_hooks_deployed(project: Path, target: str) -> bool:
    if target == "copilot":
        return (project / _COPILOT_HOOK).is_file()
    return _hooks_deployed(project)


def _bundle_hook_world(
    tmp_path: Path, apm_binary_path: Path, *, alias: str | None = None, target: str = "claude"
):
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    runner = _runner(apm_binary_path)
    env = world.isolated.subprocess_env()
    bundle = _packed_hook_bundle(world, runner, env, tmp_path / "out")
    project = world.consumer(targets=(target,))
    if target == "claude":
        (project / ".claude").mkdir()
    _allow(project, _bundle_key(bundle))
    args = ("install", str(bundle), "--no-policy", *(("--as", alias) if alias else ()))
    result = run_step(runner, args, cwd=project, env=env, step="bundle-granted")
    assert _target_hooks_deployed(project, target), output(result)
    return world, runner, env, bundle, project


def _revoke(project: Path) -> None:
    manifest = load_yaml(project / "apm.yml")
    manifest["executables"] = {"allow": {}}
    dump_yaml(manifest, project / "apm.yml")


@pytest.mark.parametrize("target", ["claude", "copilot"])
@pytest.mark.parametrize(
    "command",
    [
        ("install", "--no-policy"),
        ("install", "--no-policy", "--frozen"),
        ("update", "--yes"),
        ("prune",),
    ],
    ids=["install", "frozen", "update", "prune"],
)
def test_revoked_bundle_grant_retires_its_hooks(
    tmp_path: Path, apm_binary_path: Path, command: tuple[str, ...], target: str
) -> None:
    _world, runner, env, _bundle, project = _bundle_hook_world(
        tmp_path, apm_binary_path, target=target
    )
    _revoke(project)
    locked = (project / "apm.lock.yaml").read_bytes()

    frozen = "--frozen" in command
    result = run_step(
        runner, command, cwd=project, env=env, step="after-revoke", expected=1 if frozen else 0
    )

    assert "approval no longer granted" in output(result), output(result)
    if frozen:
        # Retiring drops lock rows only a plain install writes: --frozen refuses,
        # writes nothing, says the hooks stay live, and names that install (#7605).
        text = output(result)
        assert _target_hooks_deployed(project, target), text
        assert (project / "apm.lock.yaml").read_bytes() == locked, text
        assert "hooks stay deployed and active until the install named above" in text, text
        # The printed remedy, at this project-scope cell's scope: no -g.
        remedy = re.search(r"run '(apm install[^'<]*)' to retire", text)
        assert remedy and remedy.group(1) == "apm install", text
        result = run_step(runner, ("install", "--no-policy"), cwd=project, env=env, step="remedy")
    assert not _target_hooks_deployed(project, target), output(result)
    lock = load_yaml(project / "apm.lock.yaml")
    if target == "copilot":
        assert _COPILOT_HOOK not in lock.get("local_deployed_files", []), lock
    run_step(runner, ("audit", "--ci", "--no-policy"), cwd=project, env=env, step="audit")


def test_changed_bundle_content_retires_its_approved_hooks(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    _world, runner, env, bundle, project = _bundle_hook_world(tmp_path, apm_binary_path)
    before = load_yaml(project / "apm.lock.yaml").get("local_deployed_files") or []
    assert any(path.endswith("/x.sh") for path in before), before
    producer = bundle.parent.parent / "producer-changed"
    shutil.copytree(_world.isolated.work_root / "hookpkg", producer)
    write(producer / ".apm" / "hooks" / "scripts" / "x.sh", "#!/bin/sh\necho changed\n")
    changed_out = tmp_path / "changed"
    run_step(runner, ("pack", "-o", str(changed_out)), cwd=producer, env=env, step="repack")
    changed = changed_out / "hookpkg-1.0.0"
    assert _bundle_key(changed) != _bundle_key(bundle)

    result = run_step(
        runner, ("install", str(changed), "--no-policy"), cwd=project, env=env, step="changed"
    )

    assert not _hooks_deployed(project), output(result)
    lock = load_yaml(project / "apm.lock.yaml")
    deployed = lock.get("local_deployed_files") or []
    assert not any(path.endswith("/x.sh") for path in deployed), lock
    assert not any((project / path).exists() for path in before if path.endswith("/x.sh"))
    assert "Retired hooks from local bundle 'hookpkg'" in output(result), output(result)
    assert _bundle_key(changed) in output(result), output(result)
    run_step(runner, ("audit", "--ci", "--no-policy"), cwd=project, env=env, step="audit")


def test_copilot_bundle_hook_without_a_record_fails_closed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    _world, runner, env, _bundle, project = _bundle_hook_world(
        tmp_path, apm_binary_path, target="copilot"
    )
    (project / ".github" / "apm-hooks.json").unlink()

    result = run_step(runner, ("install", "--no-policy"), cwd=project, env=env, step="no-record")

    assert not _target_hooks_deployed(project, "copilot"), output(result)
    assert "no approval record" in " ".join(output(result).split()), output(result)


def test_audit_flags_a_revoked_bundle_hook_before_install_retires_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    _world, runner, env, _bundle, project = _bundle_hook_world(tmp_path, apm_binary_path)
    run_step(runner, ("audit", "--ci", "--no-policy"), cwd=project, env=env, step="audit-ok")
    _revoke(project)

    result = run_step(
        runner, ("audit", "--ci", "--no-policy"), cwd=project, env=env, step="audit", expected=1
    )

    assert "local-bundle-hooks" in output(result), output(result)
    assert "hookpkg: approval no longer granted" in output(result), output(result)
    assert _hooks_deployed(project)
    run_step(runner, ("install", "--no-policy"), cwd=project, env=env, step="retire")
    assert not _hooks_deployed(project)
    run_step(runner, ("audit", "--ci", "--no-policy"), cwd=project, env=env, step="audit-clean")


def test_approved_bundle_hooks_survive_install_and_alias_follows_its_key(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    _world, runner, env, _bundle, project = _bundle_hook_world(
        tmp_path, apm_binary_path, alias="team-hooks"
    )
    for command in (("install", "--no-policy"), ("install", "--no-policy", "--frozen")):
        result = run_step(runner, command, cwd=project, env=env, step="approved")
        assert _hooks_deployed(project), output(result)

    _revoke(project)
    result = run_step(runner, ("install", "--no-policy"), cwd=project, env=env, step="revoked")

    assert not _hooks_deployed(project), output(result)
    assert "local bundle 'team-hooks'" in " ".join(output(result).split()), output(result)


def test_bundle_hook_without_a_recorded_key_fails_closed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    _world, runner, env, _bundle, project = _bundle_hook_world(tmp_path, apm_binary_path)
    sidecar = project / ".claude" / "apm-hooks.json"
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    for entries in data.values():
        for entry in entries:
            entry["_apm_source"] = "local-bundle::hookpkg"
    sidecar.write_text(json.dumps(data), encoding="utf-8")

    result = run_step(runner, ("install", "--no-policy"), cwd=project, env=env, step="no-key")

    assert not _hooks_deployed(project), output(result)
    text = " ".join(output(result).split())
    assert "no approval record" in text, text
    assert "apm install <bundle>" in text, text


@pytest.mark.parametrize("target", ["claude", "copilot"])
def test_org_deny_all_retires_deployed_bundle_hooks(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    world.publish_policy(_POLICY)
    runner = _runner(apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        bundle = _packed_hook_bundle(world, runner, env, tmp_path / "out")
        project = world.consumer(targets=(target,))
        if target == "claude":
            (project / ".claude").mkdir()
        _allow(project, _bundle_key(bundle))
        result = run_step(runner, ("install", str(bundle)), cwd=project, env=env, step="granted")
        assert _target_hooks_deployed(project, target), output(result)

        world.publish_policy({**_POLICY, "executables": {"deny_all": True}})
        world.clear_policy_cache()
        result = run_step(runner, ("install",), cwd=project, env=env, step="deny-all")

    assert not _target_hooks_deployed(project, target), output(result)


@pytest.mark.parametrize("target", ["claude", "copilot"])
def test_reinstalling_an_approved_bundle_records_a_missing_key(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """A project from before the approval record keeps its hooks on reinstall."""
    _world, runner, env, bundle, project = _bundle_hook_world(
        tmp_path, apm_binary_path, target=target
    )
    key = _bundle_key(bundle)
    if target == "claude":
        sidecar = project / ".claude" / "apm-hooks.json"
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        for entries in data.values():
            for entry in entries:
                entry["_apm_source"] = "local-bundle::hookpkg"
        sidecar.write_text(json.dumps(data), encoding="utf-8")
    else:
        (project / ".github" / "apm-hooks.json").unlink()

    result = run_step(
        runner, ("install", str(bundle), "--no-policy"), cwd=project, env=env, step="reinstall"
    )

    assert _target_hooks_deployed(project, target), output(result)
    record = project / (".claude" if target == "claude" else ".github") / "apm-hooks.json"
    assert key in record.read_text(encoding="utf-8")
    run_step(runner, ("install", "--no-policy"), cwd=project, env=env, step="kept")
    assert _target_hooks_deployed(project, target)


# -- apm unpack uses the shared install owners (#4080) -------------------------


def _packed_skill_bundle(
    world: PolicyScopeWorld, runner: ApmLifecycleRunner, env: dict, out: Path
) -> Path:
    """Pack a ``--format apm`` bundle whose one dependency is ``contoso/pkg-a``.

    The producer packs outside the org policy (``apm pack`` refuses a denied
    dependency), so the bundle reaches the consumer whose unpack is judged.
    """
    pkg = world.packages["pkg-a"]
    producer = world.consumer("producer", dependencies=[f"{pkg.slug}#v1.0.0"], targets=("claude",))
    (producer / ".claude").mkdir()
    run_step(runner, ("install", "--no-policy"), cwd=producer, env=env, step="producer")
    unpoliced = {**env, "APM_POLICY_DISABLE": "1"}
    run_step(
        runner,
        ("pack", "--format", "apm", "-o", str(out)),
        cwd=producer,
        env=unpoliced,
        step="pack",
    )
    return next(out.iterdir())


def _unpack_target(world: PolicyScopeWorld, name: str = "target", **kwargs) -> Path:
    target = world.consumer(name, targets=("claude",), **kwargs)
    (target / ".claude").mkdir()
    return target


_SKILL = ".claude/skills/pkg-a-skill/SKILL.md"


def _unpack(bundle: Path, target: Path) -> tuple[str, ...]:
    # The restore contract of microsoft/apm-action: ``apm unpack <bundle> -o <dir>``.
    return ("unpack", str(bundle), "-o", str(target))


def test_unpack_applies_org_dependency_policy(tmp_path: Path, apm_binary_path: Path) -> None:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    world.publish_package("pkg-a")
    world.publish_policy({**_POLICY, "dependencies": {"deny": [f"{ORG}/pkg-a"]}})
    runner = _runner(apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        bundle = _packed_skill_bundle(world, runner, env, tmp_path / "out")
        target = _unpack_target(world)
        before = tree_snapshot(target)

        result = run_step(
            runner, _unpack(bundle, target), cwd=target, env=env, step="denied", expected=1
        )

        assert f"{ORG}/pkg-a" in _ascii_output(result), output(result)
        assert tree_snapshot(target) == before, output(result)

        # A preview reports the block, exits 0 and writes nothing.
        preview = run_step(
            runner, (*_unpack(bundle, target), "--dry-run"), cwd=target, env=env, step="preview"
        )
        assert "Would be blocked by policy" in output(preview), output(preview)
        assert tree_snapshot(target) == before, output(preview)

        # The printed escape hatch deploys the same bundle.
        hatch = {**env, "APM_POLICY_DISABLE": "1"}
        result = run_step(runner, _unpack(bundle, target), cwd=target, env=hatch, step="hatch")
        assert (target / _SKILL).is_file(), output(result)


def test_unpack_applies_org_target_policy(tmp_path: Path, apm_binary_path: Path) -> None:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    world.publish_package("pkg-a")
    world.publish_policy({**_POLICY, "compilation": {"target": {"allow": ["copilot"]}}})
    runner = _runner(apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        bundle = _packed_skill_bundle(world, runner, env, tmp_path / "out")
        target = _unpack_target(world)
        before = tree_snapshot(target)

        result = run_step(
            runner, _unpack(bundle, target), cwd=target, env=env, step="target", expected=1
        )

    text = _ascii_output(result)
    assert "[x]" in text, text
    assert "claude" in text, text
    assert tree_snapshot(target) == before, text


def test_unpack_reports_warn_policy_violations_and_deploys(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    world.publish_package("pkg-a")
    world.publish_policy(
        {**_POLICY, "enforcement": "warn", "dependencies": {"deny": [f"{ORG}/pkg-a"]}}
    )
    runner = _runner(apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        bundle = _packed_skill_bundle(world, runner, env, tmp_path / "out")
        target = _unpack_target(world)

        result = run_step(runner, _unpack(bundle, target), cwd=target, env=env, step="warned")

    text = " ".join(_ascii_output(result).split())
    assert f"denied by pattern: {ORG}/pkg-a" in text, text
    assert (target / _SKILL).is_file()


def test_unpack_refuses_altered_bytes_when_policy_requires_hashes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    world.publish_package("pkg-a")
    world.publish_policy({**_POLICY, "security": {"integrity": {"require_hashes": True}}})
    runner = _runner(apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        bundle = _packed_skill_bundle(world, runner, env, tmp_path / "out")

        # The intact bundle deploys and records its hashes.
        intact = _unpack_target(world, "intact")
        run_step(runner, _unpack(bundle, intact), cwd=intact, env=env, step="intact")
        assert (intact / _SKILL).read_bytes() == (bundle / _SKILL).read_bytes()
        hashes = load_yaml(intact / "apm.lock.yaml")["local_deployed_file_hashes"]
        assert set(hashes) == {_SKILL}, hashes

        (bundle / _SKILL).write_text("# altered\n", encoding="utf-8")
        target = _unpack_target(world)
        before = tree_snapshot(target)

        result = run_step(
            runner, _unpack(bundle, target), cwd=target, env=env, step="altered", expected=1
        )

    assert "[x]" in output(result), output(result)
    assert _SKILL in "".join(output(result).split()), output(result)
    assert tree_snapshot(target) == before


def test_unpack_fails_closed_when_policy_is_unavailable_under_block(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    world.publish_package("pkg-a")
    runner = _runner(apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        bundle = _packed_skill_bundle(world, runner, env, tmp_path / "out")
        target = _unpack_target(world, extra={"policy": {"fetch_failure_default": "block"}})
        before = tree_snapshot(target)

        result = run_step(
            runner, _unpack(bundle, target), cwd=target, env=env, step="unavailable", expected=1
        )

    text = output(result)
    assert "[x]" in text, text
    assert "fetch_failure_default=block" in text, text
    assert tree_snapshot(target) == before


_STRAY = ".github/agents/a.md"
_MAPPED = ".github/skills/pkg-a-skill/SKILL.md"


@pytest.mark.parametrize("pack_target", ["bogus", "claude", None])
def test_unpack_refuses_files_its_target_policy_cannot_place(
    tmp_path: Path, apm_binary_path: Path, pack_target: str | None
) -> None:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    world.publish_package("pkg-a")
    world.publish_policy({**_POLICY, "compilation": {"target": {"allow": ["claude"]}}})
    runner = _runner(apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        bundle = _packed_skill_bundle(world, runner, env, tmp_path / "out")
        write(bundle / _STRAY, "# stray\n")
        lock = load_yaml(bundle / "apm.lock.yaml")
        lock["dependencies"][0]["deployed_files"].append(_STRAY)
        if pack_target is None:
            del lock["pack"]["target"]
        else:
            lock["pack"]["target"] = pack_target
        dump_yaml(lock, bundle / "apm.lock.yaml")
        target = _unpack_target(world)
        before = tree_snapshot(target)

        result = run_step(
            runner, _unpack(bundle, target), cwd=target, env=env, step="placed", expected=1
        )

    text = _ascii_output(result)
    assert "[x]" in text, text
    assert "Unpacked" not in text, text
    assert tree_snapshot(target) == before, text


def _write_lockfile_case(project: Path, case: str) -> None:
    lock = project / "apm.lock.yaml"
    if case == "malformed":
        lock.write_text("lockfile_version: '1'\ndependencies: [\n", encoding="utf-8")
    elif case == "newer":
        lock.write_text(
            "lockfile_version: '1'\napm_version: 999.0.0\ndependencies: []\n", encoding="utf-8"
        )
    else:
        real = project / "real.lock.yaml"
        real.write_text("lockfile_version: '1'\ndependencies: []\n", encoding="utf-8")
        lock.symlink_to(real.name)


@pytest.mark.parametrize("case", ["malformed", "symlink"])
def test_unpack_refuses_an_unwritable_project_lockfile_before_writing(
    tmp_path: Path, apm_binary_path: Path, case: str
) -> None:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    world.publish_package("pkg-a")
    world.publish_policy(_POLICY)
    runner = _runner(apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        bundle = _packed_skill_bundle(world, runner, env, tmp_path / "out")
        project = _unpack_target(world)
        _write_lockfile_case(project, case)
        before = tree_snapshot(project)

        result = run_step(
            runner, _unpack(bundle, project), cwd=project, env=env, step=case, expected=1
        )

    text = _ascii_output(result)
    assert "[x]" in text, text
    assert "Unpacked" not in text, text
    assert tree_snapshot(project) == before, text
    assert not (project / _SKILL).exists()


def test_unpack_warns_and_unpacks_over_a_newer_project_lockfile(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5549: a project lockfile a newer APM stamped in a readable format only warns.

    unpack runs, records the bundle's files, stamps the running APM and never
    carries bundle-only keys into the project lockfile.
    """
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    world.publish_package("pkg-a")
    world.publish_policy(_POLICY)
    runner = _runner(apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        bundle = _packed_skill_bundle(world, runner, env, tmp_path / "out")
        running = str(load_yaml(bundle / "apm.lock.yaml")["apm_version"])
        project = _unpack_target(world)
        _write_lockfile_case(project, "newer")
        before = tree_snapshot(project)

        result = run_step(runner, _unpack(bundle, project), cwd=project, env=env, step="newer")

    _ascii_output(result)
    assert_newer_warning_once(result, "999.0.0", running)
    after = tree_snapshot(project)
    assert set(after) - set(before) == {_SKILL}
    assert {k for k in before if after.get(k) != before[k]} == {"apm.lock.yaml"}
    lock = load_yaml(project / "apm.lock.yaml")
    assert lock["local_deployed_files"] == [_SKILL]
    assert str(lock["apm_version"]) == running
    assert "pack" not in lock, sorted(lock)


def test_unpack_verifies_cross_target_mapped_files_under_require_hashes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    pkg = world.publish_package("pkg-a")
    world.publish_policy({**_POLICY, "security": {"integrity": {"require_hashes": True}}})
    runner = _runner(apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        producer = world.consumer(
            "producer", dependencies=[f"{pkg.slug}#v1.0.0"], targets=("claude",)
        )
        (producer / ".claude").mkdir()
        run_step(runner, ("install", "--no-policy"), cwd=producer, env=env, step="producer")
        assert (producer / _SKILL).is_file()
        out = tmp_path / "out"
        run_step(
            runner,
            ("pack", "--format", "apm", "--target", "copilot", "-o", str(out)),
            cwd=producer,
            env=env,
            step="pack-copilot",
        )
        bundle = next(out.iterdir())
        assert (bundle / _MAPPED).is_file()

        # The remapped file carries its locked hash and deploys.
        mapped = _unpack_target(world, "mapped")
        run_step(runner, _unpack(bundle, mapped), cwd=mapped, env=env, step="mapped")
        assert (mapped / _MAPPED).read_bytes() == (bundle / _MAPPED).read_bytes()

        # Altered bytes at the remapped path are refused.
        (bundle / _MAPPED).write_text("# altered\n", encoding="utf-8")
        altered = _unpack_target(world, "altered")
        before = tree_snapshot(altered)
        result = run_step(
            runner, _unpack(bundle, altered), cwd=altered, env=env, step="altered", expected=1
        )

    assert f"Hash mismatch: {_MAPPED}" in " ".join(output(result).split()), output(result)
    assert tree_snapshot(altered) == before


def _plain_dir(world: PolicyScopeWorld, name: str, *, project: bool) -> Path:
    """A non-git output directory, optionally an APM project root."""
    root = world.isolated.work_root / name
    (root / ".claude").mkdir(parents=True)
    if project:
        write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\ntargets: [claude]\n")
    return root


def _ascii_output(result) -> str:
    text = output(result)
    assert text.isascii(), text
    return text


def test_unpack_records_deployed_files_in_the_project_lockfile(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    world.publish_package("pkg-a")
    kept = world.publish_package("pkg-b")
    world.publish_policy(_POLICY)
    runner = _runner(apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        bundle = _packed_skill_bundle(world, runner, env, tmp_path / "out")
        project = _unpack_target(world, dependencies=[f"{kept.slug}#v1.0.0"])
        run_step(runner, ("install",), cwd=project, env=env, step="install-kept")
        kept_skill = ".claude/skills/pkg-b-skill/SKILL.md"
        assert (project / kept_skill).is_file()
        locked_deps = load_yaml(project / "apm.lock.yaml")["dependencies"]
        before = tree_snapshot(project)

        result = run_step(runner, _unpack(bundle, project), cwd=project, env=env, step="unpack")

        _ascii_output(result)
        after = tree_snapshot(project)
        assert set(after) - set(before) == {_SKILL}
        assert {k for k in before if after.get(k) != before[k]} == {"apm.lock.yaml"}
        lock = load_yaml(project / "apm.lock.yaml")
        # Existing lock entries survive; the bundle files are added beside them.
        assert lock["dependencies"] == locked_deps
        assert lock["local_deployed_files"] == [_SKILL]
        assert lock["local_deployed_file_hashes"][_SKILL].startswith("sha256:")

        # Converged: unpacking again into the default output (cwd) changes no bytes.
        run_step(runner, ("unpack", str(bundle)), cwd=project, env=env, step="unpack-again")
        assert tree_snapshot(project) == after

        # A later install keeps the recorded files.
        run_step(runner, ("install",), cwd=project, env=env, step="install")
        assert (project / _SKILL).read_bytes() == (bundle / _SKILL).read_bytes()
        assert load_yaml(project / "apm.lock.yaml")["local_deployed_files"] == [_SKILL]
        assert (project / kept_skill).is_file()
        assert load_yaml(project / "apm.lock.yaml")["dependencies"] == locked_deps

        # The record is what audit reads: altered bytes are reported.
        audit = ("audit", "--ci", "--no-drift")
        run_step(runner, audit, cwd=project, env=env, step="audit-clean")
        (project / _SKILL).write_text("# altered\n", encoding="utf-8")
        result = run_step(runner, audit, cwd=project, env=env, step="audit-altered", expected=1)
    assert "content-integrity" in output(result), output(result)
    assert _SKILL in "".join(output(result).split()), output(result)


def test_unpack_into_a_project_keeps_unapproved_executables_out(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    _publish_hooked(world, "pkg-hooked")
    runner = _runner(apm_binary_path)
    project = _plain_dir(world, "project", project=True)
    before = tree_snapshot(project)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        bundle = _packed_hooked_dependency_bundle(world, runner, env, tmp_path / "out")
        result = run_step(
            runner, _unpack(bundle, project), cwd=project, env=env, step="unpack", expected=1
        )

    assert "Refusing to unpack" in output(result), output(result)
    assert tree_snapshot(project) == before
    assert not _hooks_deployed(project)


def test_unpack_into_a_non_project_dir_announces_and_writes_no_lockfile(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    world.publish_package("pkg-a")
    runner = _runner(apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        bundle = _packed_skill_bundle(world, runner, env, tmp_path / "out")
    output_dir = _plain_dir(world, "restore", project=False)

    result = run_step(
        runner,
        _unpack(bundle, output_dir),
        cwd=output_dir,
        env=world.isolated.subprocess_env(),
        step="unpack",
    )

    text = " ".join(_ascii_output(result).split())
    assert "[i] unpack output is not tracked: the output directory has no apm.yml." in text
    assert set(tree_snapshot(output_dir)) == {_SKILL}

    # The printed hint: unpacking into an APM project records the files.
    write(output_dir / "apm.yml", "name: restore\nversion: 1.0.0\ntargets: [claude]\n")
    run_step(
        runner,
        _unpack(bundle, output_dir),
        cwd=output_dir,
        env=world.isolated.subprocess_env(),
        step="unpack-into-project",
    )
    assert load_yaml(output_dir / "apm.lock.yaml")["local_deployed_files"] == [_SKILL]


# -- restore-style unpack into a checkout with a tracked lockfile (#4556) ------


def _git(checkout: Path, env: dict, *args: str) -> str:
    import subprocess

    return subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args],
        cwd=checkout,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _committed_checkout(
    world: PolicyScopeWorld, name: str, files: dict[str, bytes], env: dict
) -> Path:
    """A git checkout whose only commit holds *files*, as a CI checkout of a ref."""
    checkout = world.isolated.work_root / name
    for rel, data in files.items():
        (checkout / rel).parent.mkdir(parents=True, exist_ok=True)
        (checkout / rel).write_bytes(data)
    _git(checkout, env, "init", "-q", "--initial-branch=main")
    _git(checkout, env, "add", "-A")
    _git(
        checkout,
        env,
        "-c",
        "user.name=ci",
        "-c",
        "user.email=ci@example.com",
        "commit",
        "-q",
        "-m",
        "ref",
    )
    return checkout


def _restore_world(tmp_path: Path, apm_binary_path: Path):
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    world.publish_package("pkg-a")
    world.publish_policy(_POLICY)
    return world, _runner(apm_binary_path)


@pytest.mark.parametrize("deployed", ["untracked", "committed"])
def test_unpack_restore_leaves_a_tracked_lockfile_unchanged(
    tmp_path: Path, apm_binary_path: Path, deployed: str
) -> None:
    world, runner = _restore_world(tmp_path, apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        bundle = _packed_skill_bundle(world, runner, env, tmp_path / "out")
        producer = world.isolated.work_root / "producer"
        tracked = ("apm.yml", "apm.lock.yaml") + ((_SKILL,) if deployed == "committed" else ())
        checkout = _committed_checkout(
            world, "checkout", {rel: (producer / rel).read_bytes() for rel in tracked}, env
        )
        lock_before = (checkout / "apm.lock.yaml").read_bytes()

        run_step(runner, _unpack(bundle, checkout), cwd=checkout, env=env, step="restore")

        assert (checkout / _SKILL).read_bytes() == (bundle / _SKILL).read_bytes()
        assert (checkout / "apm.lock.yaml").read_bytes() == lock_before
        status = _git(checkout, env, "status", "--porcelain", "--", "apm.yml", "apm.lock.yaml")
        assert status == "", status
        run_step(runner, ("audit", "--ci", "--no-drift"), cwd=checkout, env=env, step="audit")


def test_unpack_records_a_file_the_tracked_lockfile_claims_with_another_hash(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, runner = _restore_world(tmp_path, apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        bundle = _packed_skill_bundle(world, runner, env, tmp_path / "out")
        producer = world.isolated.work_root / "producer"
        lock = load_yaml(producer / "apm.lock.yaml")
        stale = "sha256:" + "0" * 64
        claims = [d for d in lock["dependencies"] if _SKILL in d.get("deployed_file_hashes", {})]
        rows = [row for row in lock.get("deployments", []) if row["value"] == _SKILL]
        assert claims and rows, lock
        for dep in claims:
            dep["deployed_file_hashes"][_SKILL] = stale
        for row in rows:
            row["content_hash"] = stale
        dump_yaml(lock, producer / "apm.lock.yaml")
        checkout = _committed_checkout(
            world,
            "checkout",
            {rel: (producer / rel).read_bytes() for rel in ("apm.yml", "apm.lock.yaml")},
            env,
        )

        run_step(runner, _unpack(bundle, checkout), cwd=checkout, env=env, step="restore")

    recorded = load_yaml(checkout / "apm.lock.yaml")
    assert recorded["local_deployed_files"] == [_SKILL]
    digest = recorded["local_deployed_file_hashes"][_SKILL]
    assert digest.startswith("sha256:") and digest != stale


def test_unpack_waits_for_the_lifecycle_lock(tmp_path: Path, apm_binary_path: Path) -> None:
    import subprocess
    import time

    from filelock import FileLock

    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    world.publish_package("pkg-a")
    world.publish_policy(_POLICY)
    runner = _runner(apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        bundle = _packed_skill_bundle(world, runner, env, tmp_path / "out")
        target = _unpack_target(world)
        lock_path = world.isolated.home / ".apm-local" / ".apm-lifecycle.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        holder = FileLock(str(lock_path))
        holder.acquire()
        try:
            proc = subprocess.Popen(
                [str(apm_binary_path), *_unpack(bundle, target)],
                cwd=target,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and proc.poll() is None:
                time.sleep(0.2)
            still_waiting = proc.poll() is None
            deployed_while_held = (target / _SKILL).exists()
        finally:
            holder.release()
        text, _ = proc.communicate(timeout=300)

    assert still_waiting, text
    assert not deployed_while_held, text
    assert proc.returncode == 0, text
    assert "Another APM operation is running" in text, text
    assert (target / _SKILL).is_file(), text


def _age_policy_cache(world: PolicyScopeWorld, seconds: int) -> None:
    metas = list((world.isolated.cache_root / "policy_v1").rglob("*.meta.json"))
    assert metas, "expected a populated policy cache"
    for meta_path in metas:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["cached_at"] = meta["cached_at"] - seconds
        meta_path.write_text(json.dumps(meta), encoding="utf-8")


def _serve_unparseable_policy(world: PolicyScopeWorld) -> None:
    assert world.policy_repository is not None
    write(world.policy_repository.worktree / "apm-policy.yml", "- not-a-mapping\n")
    world.repositories.commit(world.policy_repository, message="policy")


def _pin_mismatched_policy_hash(project: Path) -> None:
    manifest = load_yaml(project / "apm.yml")
    manifest["policy"] = {"hash": f"sha256:{'0' * 64}"}
    dump_yaml(manifest, project / "apm.yml")


def _stale_policy_with_fetch_failure_block(world: PolicyScopeWorld, project: Path) -> None:
    _age_policy_cache(world, 2 * 3600)
    _serve_unparseable_policy(world)


@pytest.mark.parametrize(
    ("policy", "make_blocking", "expected"),
    [
        (_POLICY, lambda _world, project: _pin_mismatched_policy_hash(project), "hash mismatch"),
        (
            {**_POLICY, "fetch_failure": "block"},
            _stale_policy_with_fetch_failure_block,
            "fetch_failure=block",
        ),
    ],
    ids=["hash-mismatch", "cached-stale-fetch-failure-block"],
)
def test_audit_ci_replay_routes_policy_outcome_like_install(
    tmp_path: Path, apm_binary_path: Path, policy: dict, make_blocking, expected: str
) -> None:
    """The ``audit --ci`` drift replay reads org policy through outcome routing."""
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    hooked = _publish_hooked(world, "pkg-hooked")
    world.publish_policy(policy)
    runner = _runner(apm_binary_path)
    project = world.consumer(
        dependencies=[f"{hooked.slug}#v1.0.0"],
        targets=("claude",),
        extra={"executables": {"allow": {f"{ORG}/pkg-hooked": {"hooks": True}}}},
    )
    (project / ".claude").mkdir()

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        run_step(runner, ("install",), cwd=project, env=env, step="install")
        assert _hooks_deployed(project)
        run_step(runner, ("audit", "--ci"), cwd=project, env=env, step="audit-control")

        make_blocking(world, project)
        shutil.rmtree(project / "apm_modules")

        result = run_step(
            runner, ("audit", "--ci"), cwd=project, env=env, step="audit-replay", expected=1
        )
        text = output(result)
        assert "[x]" in text, text
        assert "Blocked by org policy" in " ".join(text.split()), text
        assert expected in " ".join(text.split()), text

        # Parity: install refuses the same policy outcome.
        install = run_step(
            runner, ("install",), cwd=project, env=env, step="install-parity", expected=1
        )
        assert expected in " ".join(output(install).split()), output(install)


def test_lifecycle_scripts_are_suppressed_when_org_policy_cannot_be_resolved(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A policy discovery error suppresses lifecycle scripts with a warning."""
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    world.publish_policy(
        {**_POLICY, "extends": f"{ORG}/.github", "executables": {"deny_all": True}}
    )
    marker = world.isolated.root / "fired.log"
    project = world.consumer(
        extra={
            "lifecycle": {
                "pre-compile": [{"type": "command", "bash": f"echo pre-compile >> '{marker}'"}]
            }
        }
    )
    runner = _runner(apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        run_step(runner, ("lifecycle", "trust"), cwd=project, env=env, step="trust")
        world.clear_policy_cache()

        result = run_step(
            runner, ("compile",), cwd=project, env=env, step="compile-cycle", expected=(0, 1)
        )

        assert not marker.exists(), output(result)
        assert "org policy could not be enforced" in output(result), output(result)

        # Control: a resolvable policy without the ceiling lets the script fire.
        world.publish_policy(_POLICY)
        world.clear_policy_cache()
        result = run_step(
            runner, ("compile",), cwd=project, env=env, step="compile-control", expected=(0, 1)
        )
        assert marker.exists(), output(result)


def test_one_prune_retires_revoked_bundle_hooks_and_removes_an_orphan(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Prune's own lockfile write keeps the rows the hook re-check dropped."""
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    pkg = world.publish_package("pkg-a")
    runner = _runner(apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        bundle = _packed_hook_bundle(world, runner, env, tmp_path / "out")
        project = world.consumer(dependencies=[f"{pkg.slug}#v1.0.0"], targets=("copilot",))
        _allow(project, _bundle_key(bundle))
        run_step(runner, ("install", "--no-policy"), cwd=project, env=env, step="dep")
        result = run_step(
            runner, ("install", str(bundle), "--no-policy"), cwd=project, env=env, step="bundle"
        )
        assert _target_hooks_deployed(project, "copilot"), output(result)
        assert lock_repo_urls(project) == {pkg.slug}

        manifest = load_yaml(project / "apm.yml")
        manifest["dependencies"]["apm"] = []
        manifest["executables"] = {"allow": {}}
        dump_yaml(manifest, project / "apm.yml")
        result = run_step(runner, ("prune",), cwd=project, env=env, step="prune")

    text = output(result)
    assert not _target_hooks_deployed(project, "copilot"), text
    assert "approval no longer granted" in text, text
    assert lock_repo_urls(project) == set(), text
    lock = load_yaml(project / "apm.lock.yaml") or {}
    assert _COPILOT_HOOK not in (lock.get("local_deployed_files") or []), lock
    assert _COPILOT_HOOK not in {row.get("value") for row in lock.get("deployments") or []}, lock


def _deny(project: Path, key: str) -> None:
    manifest = load_yaml(project / "apm.yml")
    manifest["executables"] = {"allow": {key: {"hooks": True}}, "deny": {key: {"hooks": True}}}
    dump_yaml(manifest, project / "apm.yml")


def _bundle_hook_residue(project: Path) -> list[str]:
    """Every file under a harness root that is or registers the bundle hook script."""
    residue = []
    for root in (".claude", ".github"):
        for path in sorted((project / root).rglob("*")):
            if not path.is_file() or path.name == "apm-hooks.json":
                continue
            if path.name == "x.sh" or "scripts/x.sh" in path.read_text(encoding="utf-8"):
                residue.append(path.relative_to(project).as_posix())
    return residue


def _lock_bundle_rows(project: Path) -> set[str]:
    lock = load_yaml(project / "apm.lock.yaml") or {}
    rows = set(lock.get("local_deployed_files") or [])
    rows.update(row.get("value") for row in lock.get("deployments") or [])
    return {row for row in rows if row and "/hooks/" in row}


@pytest.mark.parametrize("target", ["claude", "copilot"])
@pytest.mark.parametrize("trigger", ["revoked", "bundle-deny", "org-deny-all"])
def test_bundle_reinstall_retires_hooks_trust_no_longer_admits(
    tmp_path: Path, apm_binary_path: Path, trigger: str, target: str
) -> None:
    """#4216: reinstalling a bundle re-evaluates the hooks it deployed (I4, I3, I7)."""
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    world.publish_policy(_POLICY)
    runner = _runner(apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        bundle = _packed_hook_bundle(world, runner, env, tmp_path / "out")
        key = _bundle_key(bundle)
        project = world.consumer(targets=(target,))
        if target == "claude":
            (project / ".claude").mkdir()
        _allow(project, key)
        result = run_step(runner, ("install", str(bundle)), cwd=project, env=env, step="granted")
        assert _bundle_hook_residue(project), output(result)
        assert _lock_bundle_rows(project), output(result)

        if trigger == "revoked":
            _revoke(project)
        elif trigger == "bundle-deny":
            _deny(project, key)
        else:
            world.publish_policy({**_POLICY, "executables": {"deny_all": True}})
            world.clear_policy_cache()
        result = run_step(runner, ("install", str(bundle)), cwd=project, env=env, step="reinstall")
        text = " ".join(output(result).split())

        assert _bundle_hook_residue(project) == [], text
        assert _lock_bundle_rows(project) == set(), text
        assert "Retired hooks from local bundle 'hookpkg'" in text, text
        assert text.count("Retired hooks from local bundle") == 1, text

        # Paired probe: install --frozen and audit --ci agree on the retired state.
        frozen = runner.run(("install", "--frozen"), scenario_id="frozen", cwd=project, env=env)
        audit = runner.run(("audit", "--ci"), scenario_id="audit", cwd=project, env=env)
        assert (frozen.returncode, audit.returncode) == (0, 0), output(frozen) + output(audit)
        assert _bundle_hook_residue(project) == []


def test_frozen_and_audit_refuse_alike_a_git_row_without_content_hash_under_require_hashes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """I3: with require_hashes, a git lock row without content_hash fails both readers.

    ``apm install --frozen`` and ``apm audit --ci`` reach one verdict on the same
    lockfile: both exit 1 and name the row, and neither writes the project,
    the lockfile or ``apm_modules``.
    """
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    pkg = world.publish_package("pkg-a")
    world.publish_policy({**_POLICY, "security": {"integrity": {"require_hashes": True}}})
    runner = _runner(apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        project = world.consumer(dependencies=[f"{pkg.slug}#v1.0.0"])
        run_step(runner, ("install",), cwd=project, env=env, step="install")
        run_step(runner, ("audit", "--ci"), cwd=project, env=env, step="audit-clean")
        run_step(runner, ("install", "--frozen"), cwd=project, env=env, step="frozen-clean")

        lock_path = project / "apm.lock.yaml"
        lock = load_yaml(lock_path)
        rows = [row for row in lock["dependencies"] if row["repo_url"] == pkg.slug]
        assert len(rows) == 1 and rows[0].pop("content_hash"), rows
        dump_yaml(lock, lock_path)
        before = tree_snapshot(project)

        audit = run_step(
            runner, ("audit", "--ci"), cwd=project, env=env, step="audit-unhashed", expected=1
        )
        assert tree_snapshot(project) == before, "I5: audit --ci wrote"
        frozen = run_step(
            runner,
            ("install", "--frozen"),
            cwd=project,
            env=env,
            step="frozen-unhashed",
            expected=1,
        )
        assert tree_snapshot(project) == before, "I7: refused frozen install wrote"
        # Refused before resolution: no package is reported as acquired (RA-001).
        assert "[+]" not in frozen.stdout, frozen.stdout

    # The row is named by its dependency key, never a redacted URL (RA-002).
    sentence = (
        "security.integrity.require_hashes is enabled but these locked dependencies "
        f"have no content hash (fail-closed): {pkg.slug}."
    )
    # Both readers refuse on stderr; stdout never carries the refusal.
    for result in (audit, frozen):
        assert sentence in " ".join(result.stderr.split()), result.stderr
        assert sentence not in " ".join(result.stdout.split()), result.stdout
        assert "redacted" not in output(result), output(result)


def test_frozen_and_audit_agree_on_a_git_row_without_content_hash_by_default(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """I3: without require_hashes both readers accept the row alike (security.md defaults)."""
    world = PolicyScopeWorld(tmp_path, dict(os.environ))
    pkg = world.publish_package("pkg-a")
    runner = _runner(apm_binary_path)

    with local_github_https_fixture(tmp_path / "certs", world.served_repositories()) as fx:
        env = fx.child_environment(world.git_env())
        project = world.consumer(dependencies=[f"{pkg.slug}#v1.0.0"])
        run_step(runner, ("install", "--no-policy"), cwd=project, env=env, step="install")
        lock_path = project / "apm.lock.yaml"
        lock = load_yaml(lock_path)
        rows = [row for row in lock["dependencies"] if row["repo_url"] == pkg.slug]
        assert len(rows) == 1 and rows[0].pop("content_hash"), rows
        dump_yaml(lock, lock_path)
        before = tree_snapshot(project, exclude=(".git", "apm_modules"))

        for args, step in (
            (("audit", "--ci", "--no-policy"), "audit-unhashed"),
            (("install", "--frozen", "--no-policy"), "frozen-unhashed"),
        ):
            result = run_step(runner, args, cwd=project, env=env, step=step)
            assert tree_snapshot(project, exclude=(".git", "apm_modules")) == before, step
            if step == "audit-unhashed":
                # #4453: one advisory names the row and the knob that requires hashes.
                advisory = [
                    line for line in result.stderr.splitlines() if "without a content hash" in line
                ]
                assert len(advisory) == 1, result.stderr
                text = " ".join(result.stderr.split())
                assert f"verified by commit only: {pkg.slug}." in text, result.stderr
                assert "security.integrity.require_hashes: true" in text, result.stderr
