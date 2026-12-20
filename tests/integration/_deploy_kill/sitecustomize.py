"""Simulate an install killed between deploy and the journal settling (#4863).

``tests/integration/test_abandoned_deploy_journal_replay_lifecycle.py`` puts this
directory behind the entry guard for one engine run (``apm``)
and sets ``APM_TEST_DEPLOY_FAULT``:

* ``kill``: the deploy journal's in-process restore exits the process at once
  (``os._exit``), as SIGKILL or power loss would, so the journal is abandoned.
* ``hash+kill``: also make the post-deploy ``require_hashes`` check refuse,
  then exit at the restore. Install always records a hash for a git row and
  exempts local rows, so that refusal cannot be produced from inputs alone.
* ``settle+kill``: exit when the journal is discarded, right after the
  lockfile reached disk, so the journal records a committed install.
* ``deploy+kill``: exit mid-deploy, before the next journal record once
  ``APM_TEST_DEPLOY_KILL_AFTER`` paths were journaled, written and sealed, or
  before journaling the first path ending in ``APM_TEST_DEPLOY_KILL_BEFORE``.
* ``path+kill``: exit once the write to ``APM_TEST_DEPLOY_KILL_PATH`` (POSIX,
  relative) finished, before its post-write seal.
* ``unsealed+kill``: exit once the ``APM_TEST_DEPLOY_KILL_AFTER``-th journaled
  path is written, before its post-write seal.
* ``retire+kill``: exit right after the first journaled delete is sealed
  (a retire killed partway, #5130).
* ``manifest+kill``: exit at the install's first apm.yml seal, right after
  ``apm install <package>`` wrote apm.yml (#5454).
* ``stage+kill``: exit once an atomic write staged ``APM_TEST_DEPLOY_KILL_PATH``
  (POSIX, relative) beside it, before the rename publishes it, so the staging
  file is left behind (#5395).

``APM_TEST_KILL_PHASE=<module>:<Class.method>:<before|after>`` (#6383) exits right
before or right after the first call of one journal phase, and
``APM_TEST_RAISE_PHASE=<module>:<Class.method>`` raises ``OSError`` after its first
call, so a scenario reaches rollback; ``APM_TEST_FAIL_PHASE`` raises it instead
of the call (``<module>:<function>`` works too); all compose with each other.
A private method works too: ``DeployJournal._note_intent:after`` exits once the
journal durably named the lockfile bytes about to be written, before the write.
``APM_TEST_MARK_BEFORE_LOCK=1`` brings back the pre-#6383 order, the deploy
journal named before the lockfile reaches disk: the seeded negative control.

``APM_TEST_INTERRUPT_AFTER=<path suffix>`` (#7262) interrupts the command, as
Ctrl+C would (SIGINT to itself), once the write to the
``APM_TEST_INTERRUPT_NTH``-th (default first) journaled path ending in
``/<path suffix>`` is sealed; ``@commit`` interrupts at the lockfile commit
point instead. ``APM_TEST_REFUSE_AFTER`` raises an org-policy refusal (a
check refusal, which commits nothing) at the same point instead.
``APM_TEST_INTERRUPT_PHASE=<module>:<function>:<before|after>`` interrupts right
before or right after the first call of one phase, as ``APM_TEST_KILL_PHASE`` exits;
``APM_TEST_INTERRUPT_PRESSES=2`` sends a second Ctrl+C right after the first.

Python runs only the first ``sitecustomize`` on its path, so this one runs
the next one (the isolated environment's network guard) before anything else.
"""

import os
import runpy
import sys

_seen = sys.__dict__.setdefault("_apm_test_sitecustomize_dirs", set())
_seen.add(os.path.dirname(os.path.realpath(__file__)))
for _entry in sys.path:
    _candidate = os.path.join(_entry or os.curdir, "sitecustomize.py")
    if os.path.realpath(_entry or os.curdir) not in _seen and os.path.isfile(_candidate):
        runpy.run_path(_candidate, run_name="sitecustomize")
        break

_FAULT = os.environ.get("APM_TEST_DEPLOY_FAULT", "")
_KILLED_EXIT = 137

if _FAULT:
    from apm_cli.install import deploy_snapshot, integrity

    def _killed(*_args, **_kwargs):
        os._exit(_KILLED_EXIT)

    faults = _FAULT.split("+")
    if "manifest" in faults:
        from apm_cli.install import manifest_journal

        manifest_journal.ManifestJournal.seal = _killed
    elif "settle" in faults:
        deploy_snapshot.DeployJournal.discard = _killed
    elif "deploy" in faults:
        _after = int(os.environ.get("APM_TEST_DEPLOY_KILL_AFTER", "0") or 0)
        _before = os.environ.get("APM_TEST_DEPLOY_KILL_BEFORE", "")
        _record = deploy_snapshot.DeployJournal.record

        def _record_or_kill(self, path, **kwargs):
            # Every recorded path before this call has also been written.
            reached = str(path).replace(os.sep, "/").endswith(_before) if _before else False
            if reached or (_after and len(self.units) >= _after):
                os._exit(_KILLED_EXIT)
            return _record(self, path, **kwargs)

        deploy_snapshot.DeployJournal.record = _record_or_kill
    elif "path" in faults:
        _target = os.environ["APM_TEST_DEPLOY_KILL_PATH"]
        _seal = deploy_snapshot.DeployJournal.after_write

        def _seal_path_or_kill(self, path):
            if path.as_posix().endswith(f"/{_target}"):
                os._exit(_KILLED_EXIT)
            return _seal(self, path)

        deploy_snapshot.DeployJournal.after_write = _seal_path_or_kill
    elif "retire" in faults:
        _sealed = deploy_snapshot.DeployJournal.after_write

        def _seal_then_kill(self, path):
            _sealed(self, path)
            # A persisted journal just sealed a path that is gone: a delete finished.
            if self.root is not None and not os.path.lexists(path):
                os._exit(_KILLED_EXIT)

        deploy_snapshot.DeployJournal.after_write = _seal_then_kill
    elif "stage" in faults:
        _target = os.environ["APM_TEST_DEPLOY_KILL_PATH"]
        _replace = os.replace

        def _in_folder(name, folder_fd):
            """*name*, joined to the folder *folder_fd* holds open (a held link site)."""
            if folder_fd is None:
                return os.fspath(name)
            try:
                folder = os.readlink(f"/proc/self/fd/{folder_fd}")
            except OSError:
                import fcntl

                raw = fcntl.fcntl(folder_fd, fcntl.F_GETPATH, bytes(1024))
                folder = raw.split(b"\0", 1)[0].decode()
            return os.path.join(folder, os.fspath(name))

        def _replace_or_kill(src, dst, *args, **kwargs):
            staged = os.path.basename(os.fspath(src)).startswith("apm-atomic-")
            named = _in_folder(dst, kwargs.get("dst_dir_fd"))
            if staged and named.replace(os.sep, "/").endswith(f"/{_target}"):
                os._exit(_KILLED_EXIT)
            return _replace(src, dst, *args, **kwargs)

        os.replace = _replace_or_kill
    elif "unsealed" in faults:
        _after = int(os.environ["APM_TEST_DEPLOY_KILL_AFTER"])
        _seal = deploy_snapshot.DeployJournal.after_write

        def _seal_or_kill(self, path):
            if len(self.units) >= _after:
                os._exit(_KILLED_EXIT)
            return _seal(self, path)

        deploy_snapshot.DeployJournal.after_write = _seal_or_kill
    else:
        deploy_snapshot.DeployJournal.restore = _killed

    if "hash" in faults:
        _judge_hashes = integrity.enforce_installed_hash_policy

        def _refuse_hashes(ctx, lockfile):
            # Refuse at the post-deploy gate only; check_before_deploy passes.
            if sys._getframe(1).f_code.co_name != "check_before_lockfile":
                return _judge_hashes(ctx, lockfile)
            from apm_cli.install.phases.policy_gate import PolicyViolationError

            raise PolicyViolationError(
                "security.integrity.require_hashes is enabled but these locked "
                "dependencies have no content hash (fail-closed): pkg."
            )

        integrity.enforce_installed_hash_policy = _refuse_hashes


def _phase(spec):
    import importlib

    module, qualname = spec.rsplit(":", 1)
    owner = importlib.import_module(module)
    if "." in qualname:  # Class.method; else a module function
        owner_name, qualname = qualname.split(".")
        owner = getattr(owner, owner_name)
    return owner, qualname, getattr(owner, qualname)


_RAISE_PHASE = os.environ.get("APM_TEST_RAISE_PHASE", "")
if _RAISE_PHASE:
    _raise_owner, _raise_method, _raise_original = _phase(_RAISE_PHASE)
    _raised = [0]

    def _call_then_raise(*args, **kwargs):
        result = _raise_original(*args, **kwargs)
        _raised[0] += 1
        if _raised[0] == 1:
            raise OSError(5, "injected failure after " + _RAISE_PHASE)
        return result

    setattr(_raise_owner, _raise_method, _call_then_raise)

_FAIL_PHASE = os.environ.get("APM_TEST_FAIL_PHASE", "")
if _FAIL_PHASE:
    _fail_owner, _fail_name, _ = _phase(_FAIL_PHASE)

    def _fail_instead(*args, **kwargs):
        raise OSError(5, "injected failure instead of " + _FAIL_PHASE)

    setattr(_fail_owner, _fail_name, _fail_instead)

_KILL_PHASE = os.environ.get("APM_TEST_KILL_PHASE", "")
if _KILL_PHASE:
    _kill_spec, _kill_side = _KILL_PHASE.rsplit(":", 1)
    _kill_owner, _kill_method, _kill_original = _phase(_kill_spec)
    _kill_calls = [0]

    def _killing(*args, **kwargs):
        _kill_calls[0] += 1
        first = _kill_calls[0] == 1
        if first and _kill_side == "before":
            os._exit(_KILLED_EXIT)
        result = _kill_original(*args, **kwargs)
        if first and _kill_side == "after":
            os._exit(_KILLED_EXIT)
        return result

    setattr(_kill_owner, _kill_method, _killing)

if os.environ.get("APM_TEST_MARK_BEFORE_LOCK"):
    from apm_cli.install import transaction as _transaction

    _release = _transaction.InstallTransaction.release_deploy_targets

    def _release_and_mark_early(self):
        from apm_cli.deps.lockfile import get_lockfile_path
        from apm_cli.deps.lockfile_write_authority import (
            before_lockfile_commit,
            staged_lockfile_text,
        )
        from apm_cli.install.deploy_snapshot import lockfile_identity

        _release(self)

        def mark():
            journal = self._deploy_journal
            text = staged_lockfile_text(get_lockfile_path(self.apm_modules_dir.parent))
            if journal is not None and text is not None:
                journal.mark_commit(lockfile_identity(text))

        before_lockfile_commit(mark)

    _transaction.InstallTransaction.release_deploy_targets = _release_and_mark_early

_STOP_AT = os.environ.get("APM_TEST_INTERRUPT_AFTER") or os.environ.get("APM_TEST_REFUSE_AFTER")
if _STOP_AT:
    import signal

    from apm_cli.deps import lockfile_write_authority as _authority
    from apm_cli.install import deploy_snapshot as _snapshot

    def _stop() -> None:
        if os.environ.get("APM_TEST_INTERRUPT_AFTER"):
            os.kill(os.getpid(), signal.SIGINT)  # KeyboardInterrupt, as Ctrl+C raises
            return
        from apm_cli.install.errors import PolicyViolationError

        raise PolicyViolationError(f"injected org-policy refusal after {_STOP_AT}")

    if _STOP_AT == "@commit":
        _commit = _authority._commit

        def _stop_then_commit(scope):
            _stop()
            return _commit(scope)

        _authority._commit = _stop_then_commit
    else:
        _left = [int(os.environ.get("APM_TEST_INTERRUPT_NTH", "1"))]
        _sealed_write = _snapshot.DeployJournal.after_write

        def _seal_then_stop(self, path):
            result = _sealed_write(self, path)
            if path.as_posix().endswith(f"/{_STOP_AT}"):
                _left[0] -= 1
                if _left[0] == 0:
                    _stop()
            return result

        _snapshot.DeployJournal.after_write = _seal_then_stop

_INTERRUPT_PHASE = os.environ.get("APM_TEST_INTERRUPT_PHASE", "")
if _INTERRUPT_PHASE:
    import signal

    _int_spec, _int_side = _INTERRUPT_PHASE.rsplit(":", 1)
    _int_owner, _int_name, _int_original = _phase(_int_spec)
    _int_calls = [0]
    # APM_TEST_INTERRUPT_PRESSES=2: a second Ctrl+C right after the first, which after a
    # lockfile commit is the one that stops at once (#6519).
    _int_presses = int(os.environ.get("APM_TEST_INTERRUPT_PRESSES") or "1")

    def _press() -> None:
        for _ in range(_int_presses):
            os.kill(os.getpid(), signal.SIGINT)

    def _interrupting(*args, **kwargs):
        _int_calls[0] += 1
        first = _int_calls[0] == 1
        if first and _int_side == "before":
            _press()
        result = _int_original(*args, **kwargs)
        if first and _int_side == "after":
            _press()
        return result

    setattr(_int_owner, _int_name, _interrupting)
