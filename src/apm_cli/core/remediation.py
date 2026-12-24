"""Remediation advice: the command a user runs and the reported state it clears.

Single owner of every "run 'apm ...' to ..." line APM prints. Call sites pick a
catalog entry (binding any ``{placeholder}`` such as a package name) and render
it with :meth:`Remediation.clause`, :meth:`Remediation.sentence` or
:func:`either`; they never spell remediation text themselves. ``apm audit``
serializes the same entries (:meth:`Remediation.to_json`) so scripts can run
the advised command.

Every catalog entry is a promise: running ``command`` (after ``before``, when
set) clears the state that reported it. The installed-CLI proofs in
``tests/integration/test_remediation_advice_lifecycle.py`` run each entry and
observe that, and the architecture rule
``contracts-tooling-remediation-advice`` rejects free-text remediation
anywhere else under ``src/apm_cli``.
"""

from __future__ import annotations

import contextvars
import os
import re
import shlex
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType

# The scope of the running command: a -g command prints every remedy in its -g form
# (#7365). Bound once per command by bind_remedy_scope; read by every render below.
_RENDER_USER_SCOPE: contextvars.ContextVar[bool] = contextvars.ContextVar("apm_remedy_user_scope")
# The same binding for threads the command starts: a worker thread begins with an empty
# context, so a remedy rendered there reads the running command's scope here (#7400).
_COMMAND_USER_SCOPE: list[bool] = []
# The command prefix that takes -g: the verbs whose -g selects the user installation, and
# the subcommands that own their -g (``apm lock export``, ``apm deps list|tree|update``).
_SCOPED_PREFIX = re.compile(
    r"apm[ \t]+(?:lock[ \t]+export|deps[ \t]+(?:list|tree|update)"
    r"|install|uninstall|update|lock|approve)(?=[ \t]|$)"
)
# A quoted apm command inside before/then prose.
_QUOTED_COMMAND = re.compile(r"'(apm [^']*)'")
# The deploy root of a running ``--root DIR`` install or compile, as one quoted shell
# word: every printed install or compile acts on DIR, run from the cwd (#7721).
# Bound by the redirect (install/root_redirect.py) for its block; a stack, not a
# context variable, so a worker thread the command starts reads it too. Each entry is
# the root word and the step a remedy naming it takes first, if any.
_COMMAND_ROOT: list[tuple[str, str | None]] = []
# The commands that take --root.
_ROOT_PREFIX = re.compile(r"apm[ \t]+(?:install|compile)(?=[ \t]|$)")
# Options that already choose where a command acts.
_SCOPE_OPTIONS = frozenset({"-g", "--global", "--root"})


def bind_remedy_scope(*, user_scope: bool) -> None:
    """Render every remedy the running command prints in its scope's form (#7365).

    Called once at the top of each ``-g``-capable command; the binding ends with the
    command's click context, so an in-process caller never inherits it.
    """
    token = _RENDER_USER_SCOPE.set(user_scope)
    import click

    ctx = click.get_current_context(silent=True)
    if ctx is None:
        return
    # Recorded only where the command's close removes it again: nothing outlives it.
    _COMMAND_USER_SCOPE.append(user_scope)

    def _unbind() -> None:
        _RENDER_USER_SCOPE.reset(token)
        _COMMAND_USER_SCOPE.pop()

    ctx.call_on_close(_unbind)


def _render_user_scope() -> bool:
    """The running command's scope, in its own thread or in a worker it started."""
    bound = _RENDER_USER_SCOPE.get(None)
    if bound is not None:
        return bound
    return bool(_COMMAND_USER_SCOPE) and _COMMAND_USER_SCOPE[-1]


@contextmanager
def bound_remedy_root(root_word: str, before: str | None = None) -> Iterator[None]:
    """Print every install or compile remedy with ``--root <root_word>`` in this block.

    *root_word* is the deploy root as one quoted shell word. The ``--root`` redirect
    binds it, so a remedy run as printed acts on that root, not on the cwd (#7721).
    *before* is the step a remedy naming it takes first (a placeholder to fill in).
    """
    _COMMAND_ROOT.append((root_word, before))
    try:
        yield
    finally:
        _COMMAND_ROOT.pop()


def _names_scope(command: str) -> bool:
    """Whether *command* already names ``-g``, ``--global`` or ``--root``."""
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    return bool(_SCOPE_OPTIONS & set(words)) or any(w.startswith("--root=") for w in words)


def _root_command(command: str) -> str:
    """*command* with the bound ``--root DIR`` after ``apm install``/``compile``.

    Unchanged outside a ``--root`` redirect, for a command that takes no ``--root``,
    and for one that already names ``-g``, ``--global`` or ``--root``.
    """
    if not _COMMAND_ROOT:
        return command
    match = _ROOT_PREFIX.match(command)
    if match is None or _names_scope(command):
        return command
    return f"{command[: match.end()]} --root {_COMMAND_ROOT[-1][0]}{command[match.end() :]}"


# ``apm install`` options that take a value: the word after one is not a package.
_INSTALL_VALUE_OPTIONS = frozenset(
    {"--root", "--target", "-t", "--runtime", "--exclude", "--only", "--as", "--policy"}
    | {"--audit", "--allow-insecure-host", "--parallel-downloads", "--mcp-version", "--registry"}
)
# An install that resolves, or names its frozen mode, is never frozen by CI.
_INSTALL_RESOLVES = frozenset({"--update", "--refresh", "--mcp", "--frozen", "--no-frozen"})


def _converging_command(command: str) -> str:
    """*command* in the form that converges where installs run frozen (#7394).

    A truthy ``CI`` makes a plain ``apm install`` frozen (req-lk-018), so a printed one
    could only fail there: it gets ``--no-frozen``. An install that resolves (packages,
    ``--update``, ``--refresh``, ``--mcp``) or names its frozen mode is left as written,
    as is every other command.
    """
    # No CI value freezes nothing (req-lk-018); the owner's predicate is loaded only
    # when there is one, so a command that renders a remedy imports nothing more.
    if not os.environ.get("CI"):
        return command
    from apm_cli.install.ci_frozen import ci_selects_frozen

    if not ci_selects_frozen():
        return command
    try:
        words = shlex.split(command)
    except ValueError:
        return command
    if words[:1] != ["apm"] or words[1:2] != ["install"] or _INSTALL_RESOLVES & set(words):
        return command
    rest = words[2:]
    for index, word in enumerate(rest):
        if not word.startswith("-") and (
            index == 0 or rest[index - 1] not in _INSTALL_VALUE_OPTIONS
        ):
            return command
    return f"{command} --no-frozen"


def _user_scope_command(command: str) -> str:
    """*command* with ``-g`` inserted after its scoped prefix, every other byte kept.

    Unchanged when the command takes no ``-g``, already names ``-g``/``--global``, or
    names ``--root`` (a project deploy root). Quoted arguments are never re-split.
    """
    match = _SCOPED_PREFIX.match(command)
    if match is None or _names_scope(command):
        return command
    return f"{command[: match.end()]} -g{command[match.end() :]}"


def _command_form(command: str, *, user_scope: bool) -> str:
    """*command* as the running command prints it: in its scope (``-g``, or the bound
    ``--root DIR``) and, where CI freezes installs, in its converging form."""
    if user_scope:
        command = _user_scope_command(command)
    return _converging_command(_root_command(command))


def _quoted_forms(text: str | None, form: Callable[[str], str]) -> str | None:
    """Every quoted ``'apm ...'`` command in *text* in *form*, in its printed delimiter."""
    if not text:
        return text

    def render(match: re.Match[str]) -> str:
        command = form(match.group(1))
        return f"{delimiter(command)}{command}{delimiter(command)}"

    return _QUOTED_COMMAND.sub(render, text)


def scoped_command(command: str, *, user_scope: bool | None = None) -> str:
    """*command* in its scope's form, for a command named inside prose (#7365).

    *user_scope* when the caller knows it (an audit of the user installation), else
    the running command's bound scope; the same rule as :meth:`Remediation.for_scope`.
    """
    scope = _render_user_scope() if user_scope is None else user_scope
    return _command_form(command, user_scope=scope)


# What a double-quoted shell string still interprets: a command holding any of these is
# never wrapped in double quotes, so pasting it with its delimiters runs nothing.
_DOUBLE_QUOTE_ACTIVE = frozenset('$`\\"!')


def delimiter(command: str) -> str:
    """The quote a printed *command* is wrapped in (#6713).

    Single quotes, as always; double quotes only for a command that holds a single quote
    (a quoted path word) and nothing a double-quoted string would expand, so the
    delimiter never nests and never turns pasted text into a substitution.
    """
    if "'" in command and _DOUBLE_QUOTE_ACTIVE.isdisjoint(command):
        return '"'
    return "'"


@dataclass(frozen=True)
class Remediation:
    """One structured remediation.

    ``command`` is the exact command line to run (``<name>`` marks a value the
    user supplies; ``{name}`` marks a value the call site binds). ``fixes_promise``
    is the verb phrase naming what running it fixes. ``before`` is a manual
    step required first; ``then`` is a step to take after the command succeeds.
    """

    id: str
    command: str
    fixes_promise: str
    before: str | None = None
    then: str | None = None
    # Set by bind(): every placeholder was filled, so a "{" left in the text is a
    # literal from a bound value (a path such as /tmp/{profile}), not a placeholder.
    _bound: bool = field(default=False, compare=False, repr=False)
    # A remedy that deliberately names its own scope (for example, change into a
    # repository and install there, or a record's retry): no scope rewrites it (#7365).
    project_only: bool = field(default=False, compare=False, repr=False)

    def with_command(self, command: str) -> Remediation:
        """Return this remediation run through *command* (e.g. its ``-g`` scope form)."""
        return replace(self, command=command, _bound=self._bound and "{" not in command)

    def for_scope(self, *, user_scope: bool) -> Remediation:
        """Return this remediation in the scope's form: at user scope an ``apm install``
        (``uninstall``, ``update``, ``lock``, ``approve``, ``deps list|tree|update``) runs
        with ``-g``, so a user-scope
        command never prints a project command. ``-g`` is never doubled, and a command
        naming ``--root`` (a project deploy root) is left as written."""
        if not user_scope or self.project_only:
            return self
        command = _user_scope_command(self.command)
        return self if command == self.command else self.with_command(command)

    def _scoped(self) -> Remediation:
        """This remediation as the running command prints it, its ``before`` and
        ``then`` steps included: in its scope (``-g`` #7365, ``--root DIR`` #7721) and
        converging where CI freezes installs (#7394)."""
        user_scope = _render_user_scope()

        def form(command: str) -> str:
            if self.project_only:
                return _converging_command(command)
            return _command_form(command, user_scope=user_scope)

        command = form(self.command)
        before, then = _quoted_forms(self.before, form), _quoted_forms(self.then, form)
        word, step = _COMMAND_ROOT[-1] if _COMMAND_ROOT else ("", None)
        if step and word in f"{command} {before} {then}":  # the root word's own step first
            before = f"{step}, then {before}" if before else step
        if (command, before, then) == (self.command, self.before, self.then):
            return self
        return replace(self.with_command(command), before=before, then=then)

    def bind(self, **values: object) -> Remediation:
        """Return this remediation with its ``{placeholders}`` filled in."""
        text = {key: str(value) for key, value in values.items()}
        return replace(
            self,
            command=self.command.format(**text),
            fixes_promise=self.fixes_promise.format(**text),
            before=self.before.format(**text) if self.before else None,
            then=self.then.format(**text) if self.then else None,
            _bound=True,
        )

    def _require_bound(self) -> None:
        if self._bound:
            return
        for field_text in (self.command, self.fixes_promise, self.before, self.then):
            if field_text and "{" in field_text:
                raise ValueError(f"remediation {self.id!r} has unbound placeholders")

    def option(self) -> str:
        """Render ``'command' to promise`` (no verb), for a list of choices.

        A command holding a single quote (a quoted path word) is delimited with double
        quotes instead, so the printed delimiter never nests inside it (#6713).
        """
        self._require_bound()
        command = self._scoped().command
        return f"{delimiter(command)}{command}{delimiter(command)} to {self.fixes_promise}"

    def clause(self) -> str:
        """Render the lowercase clause, e.g. ``run 'apm install' to ...`` (the command in
        :func:`delimiter`'s quotes, through :meth:`option`)."""
        scoped = self._scoped()
        text = f"run {self.option()}"
        if scoped.before:
            text = f"{scoped.before}, then {text}"
        if scoped.then:
            text = f"{text}, then {scoped.then}"
        return text

    def sentence(self) -> str:
        """Render the clause as a capitalized sentence ending in a period."""
        return _sentence(self.clause())

    def argv(self) -> tuple[str, ...]:
        """Return the command split into arguments (``argv[0]`` is ``apm``)."""
        self._require_bound()
        return tuple(shlex.split(self._scoped().command))

    def to_json(self) -> dict[str, str]:
        """Serialize for machine-readable reports (``apm audit --format json``)."""
        self._require_bound()
        payload = {"id": self.id, "command": self._scoped().command, "fixes": self.fixes_promise}
        scoped = self._scoped()
        if scoped.before:
            payload["before"] = scoped.before
        if scoped.then:
            payload["then"] = scoped.then
        return payload


def _sentence(clause: str) -> str:
    return f"{clause[:1].upper()}{clause[1:]}."


def either(first: Remediation, *alternatives: Remediation) -> str:
    """Render ``run 'a' to x, or 'b' to y`` for interchangeable remediations."""
    return ", or ".join((first.clause(), *(item.option() for item in alternatives)))


def either_sentence(first: Remediation, *alternatives: Remediation) -> str:
    """Render :func:`either` as a capitalized sentence ending in a period."""
    return _sentence(either(first, *alternatives))


def kept_note(subject: str, reason: str, next_step: str | None = None) -> str:
    """Render the one kept shape: ``Kept <subject>: <reason>.`` plus an optional next step.

    The single owner of every "Kept ..." line about a file APM left in place;
    *next_step* is a manual step (a full sentence), never an apm command
    (:func:`kept_file_message` renders those). *subject* is often a
    package-controlled path, so it renders as printable ASCII: it never forges or
    recolors a line.
    """
    from apm_cli.utils.diagnostics import printable_ascii_text

    text = f"Kept {printable_ascii_text(subject)}: {reason}."
    return f"{text} {next_step}" if next_step else text


def would_keep_note(subject: str, reason: str, next_step: str) -> str:
    """Render a dry run's predicted keep: ``Would keep <subject>: <reason>. <next step>``."""
    return f"Would keep {subject}: {reason}. {next_step}"


def kept_file_message(
    path: str, reason: str, remedy: Remediation, *alternatives: Remediation
) -> str:
    """Render the one kept-file shape: ``Kept <path>: <reason>. <Remedy sentence>``."""
    return kept_note(path, reason, either_sentence(remedy, *alternatives))


def dependency_not_allowed_advice(
    packages: Sequence[str], denied: int, policy_source: str | None, withheld: str | None = None
) -> tuple[Remediation | None, str]:
    """Render the next step for *denied* dependencies outside the org allow list (#4570).

    *packages* are the apm.yml entries whose removal drops every denied
    dependency (a transitive one goes with the entry that brings it in).
    Returns the bound :data:`DEPENDENCY_NOT_ALLOWED` remediation, or ``None``
    when no entry is known, and the sentence ``apm audit --ci`` prints.
    *withheld* names why an uninstall is not suggested, when one is known (#5008).
    """
    them = "it" if denied == 1 else "them"
    source = f" (policy source: {policy_source})" if policy_source else ""
    ask = f"ask your org admin to allow {them}{source}"
    if not packages:
        reason = f"; an uninstall is not suggested because {withheld}" if withheld else ""
        return None, _sentence(ask + reason)
    subject = "the dependency" if denied == 1 else f"the {denied} dependencies"
    remedy = DEPENDENCY_NOT_ALLOWED.bind(packages=" ".join(packages), subject=subject)
    return remedy, _sentence(f"{remedy.clause()}, or {ask}")


# A file whose deployment no receipt or locked render proves (#4360).
KEPT_UNPROVEN_REASON = (
    "no local deployment receipt or render of the locked package version proves APM deployed it"
)
KEPT_DELETE_MANUALLY = "Delete it manually if you no longer need it."
# A legacy skill folder reached through a link: APM never deletes through it (#6254).
KEPT_LINK_REMOVE_YOURSELF = "Remove it yourself if it is APM's."
# An unreadable released-source record: the scope's own install rebuilds it (#6553).
RELEASED_RECORD_RECOVERY = "running 'apm install' rebuilds it conservatively (nothing is deleted)."
RELEASED_RECORD_RECOVERY_USER = (
    "running 'apm install -g' rebuilds it conservatively (nothing is deleted)."
)
# ... unless a deployment root it was written under is gone: no install can rebuild it.
RELEASED_RECORD_MISSING_ROOT = (
    "it cannot be rebuilt while {root}, a deployment root it was written under, is missing. "
    "Restore {root}, or remove {record} to drop the releases it holds."
)
# A -g write meets a link it does not write through (#5578): what makes it one it does.
LINK_NOT_FOLLOWED_REMEDY = (
    "Make the link, its target and the target's folder yours, keep the link under a "
    "harness root and point it outside APM's and any package's files, or replace the "
    "link with a regular file, then retry."
)
# A hook config cleanup could not rewrite; its entries stay until it is repaired.
KEPT_HOOK_PATH_NEXT_STEP = (
    "Repair it, or replace a linked one with a regular file, then rerun the command "
    "to finish cleanup."
)
# A kept file whose claim stays (R134): the next install finishes its cleanup.
KEPT_CLAIM_NEXT_STEP = "Move it aside or restore it, then rerun `apm install` to finish cleanup."

_CATALOG: dict[str, Remediation] = {}


def _entry(
    remediation_id: str,
    command: str,
    fixes_promise: str,
    *,
    before: str | None = None,
    then: str | None = None,
    project_only: bool = False,
) -> Remediation:
    if remediation_id in _CATALOG:
        raise ValueError(f"duplicate remediation id {remediation_id!r}")
    if not command.startswith("apm "):
        raise ValueError(f"remediation {remediation_id!r} must run an apm command")
    remediation = Remediation(
        remediation_id, command, fixes_promise, before, then, project_only=project_only
    )
    _CATALOG[remediation_id] = remediation
    return remediation


def catalog() -> Mapping[str, Remediation]:
    """Return every remediation APM can advise, keyed by id."""
    return MappingProxyType(_CATALOG)


# -- Lockfile and deployed state (apm audit, apm install) --------------------

# The one SSH key remedy: it loads the key, so running it converges (#7307 B5).
SSH_KEY_REMEDY = (
    "Verify that the key is available to SSH. For a passphrase-protected key, "
    "unlock it before running APM (for example, with 'ssh-add <key-file>'). "
    "In CI, load a dedicated deploy key non-interactively, or switch the "
    "dependency to token-backed HTTPS. APM does not open an interactive "
    "passphrase prompt during clone."
)

LOCKFILE_MISSING = _entry("lockfile-missing", "apm install", "generate apm.lock.yaml")
DEPLOYED_FILES_MISSING = _entry(
    "deployed-files-missing", "apm install", "restore the missing deployed files"
)
ORPHANED_PACKAGES = _entry(
    "orphaned-packages", "apm install", "remove packages apm.yml no longer declares"
)
RESYNC_DEPLOYED = _entry("drift-resync", "apm install", "re-sync deployed files with the lockfile")
# apm audit's ref-consistency: a newly declared dependency locks on install; a
# rewritten identity re-resolves everything (#7471).
REF_MISMATCH_INSTALL = _entry("ref-mismatch-install", "apm install", "update lockfile")
REF_MISMATCH_UPDATE = _entry("ref-mismatch-update", "apm update", "update lockfile")
TEAM_TARGETS_DECLARE = _entry(  # apm.yml targets: undeclared, or a --target outside (#5955)
    "team-targets-declare", "apm targets add <harness>", "record the team's harnesses in apm.yml"
)
# Sharing a harness converges only once the lock records it: install, then commit both.
TEAM_HARNESS_SHARE = _entry(
    "team-harness-share",
    "apm targets add {harnesses}",
    "record the team's harnesses in apm.yml",
    then="run 'apm install' and commit apm.yml and apm.lock.yaml",
    project_only=True,  # sharing with a team is a project step
)
# User scope has no team to declare: the run's own selection must hold the enforced one.
USER_TARGETS_SELECT = _entry(
    "user-targets-select", "apm install -g --target <harness>", "select the enforced harness"
)
# Outside git, an auto-detected compile renders more than the policy allows (#7520).
COMPILE_TARGETS_ALLOWED = _entry(
    "compile-targets-allowed",
    "apm compile --target <harness>",
    "compile only the targets the policy allows",
)
LOCK_MIRROR_REWRITE = _entry("lock-mirror", "apm install", "rewrite the lockfile mirror")
# With CI set, plain `apm install` is frozen and never rewrites the mirror (#5549).
LOCK_MIRROR_REWRITE_FROZEN = _entry(
    "lock-mirror-frozen",
    "apm install --no-frozen",
    "rewrite the lockfile mirror",
    then="commit apm.lock.yaml",
)
# At user scope (an audit run in APM_HOME) the rewrite is the user installation's (#6609).
LOCK_MIRROR_REWRITE_GLOBAL = _entry(
    "lock-mirror-global", "apm install --global", "rewrite the lockfile mirror"
)
LOCK_MIRROR_REWRITE_FROZEN_GLOBAL = _entry(
    "lock-mirror-frozen-global", "apm install --global --no-frozen", "rewrite the lockfile mirror"
)
# A locked local dependency whose parent is missing, so cleanup fails closed (#6553).
LOCKFILE_LOCAL_UNRESOLVED = _entry(
    "lockfile-local-unresolved", "apm install", "re-resolve the lockfile's local dependencies"
)
# A file an older apm rendered in a shape this release retired (#6382).
STALE_RENDER_REFRESH = _entry(
    "stale-render-refresh", "apm install", "render it in the current shape"
)
# Adopt the current shape where a frozen install keeps a stale render (#6382).
STALE_RENDER_ADOPT = _entry(
    "stale-render-adopt",
    "apm install --no-frozen",
    "render it in the current shape",
    then="commit the result",
)
# A hook entry no locked or declared dependency accounts for, which install keeps (#6260).
KEPT_HOOK_ENTRY_REMOVE = _entry(
    "kept-hook-entry-remove",
    "apm install",
    "retire its record",
    before="remove that hook entry from {config} by hand",
)
KEPT_HOOK_ENTRIES_REMOVE = _entry(
    "kept-hook-entries-remove",
    "apm install",
    "retire their records",
    before="remove those {count} hook entries from {config} by hand",
)
# The next install restored the apm.yml a killed ``apm install <package>`` left (#5454).
# The record's own retry: it repeats the killed command's scope options (--global,
# --root DIR), never the reader's (#7721).
INTERRUPTED_ADD_RETRY = _entry(
    "interrupted-add-retry", "apm install {packages}", "add it again", project_only=True
)
# ... and the apm.yml a killed migrating ``apm update`` left (#5676).
INTERRUPTED_UPDATE_RETRY = _entry(
    "interrupted-update-retry", "apm update", "apply it again", project_only=True
)
# ... or kept it because it changed after the kill.
INTERRUPTED_ADD_KEPT = _entry("interrupted-add-kept", "apm install", "lock what apm.yml declares")
# ... or could not be restored because its source directory is gone.
INTERRUPTED_ADD_ORPHANED = _entry("interrupted-add-orphaned", "apm install", "continue")
# ... or is still pending for another source that shares the --root workspace.
INTERRUPTED_ADD_PENDING = _entry(
    "interrupted-add-pending",
    "apm install",
    "restore that apm.yml first",
    before="change to {source}",
)
CLAUDE_MARKETPLACE_TRUST = _entry(
    "claude-marketplace-trust",
    "apm install",
    "list the project's marketplace for Claude Code",
    before="open the folder in Claude and accept the trust prompt",
)
CLAUDE_SHARED_MARKETPLACE = _entry(
    "claude-shared-marketplace",
    "apm install",
    "have Claude Code resolve the marketplace from this checkout",
    before="{remove}",
)
RESYNC_UNRECORDED = _entry(
    "drift-unrecorded",
    "apm install",
    "record the deployed files in apm.lock.yaml",
    then="commit apm.lock.yaml to restore content-integrity coverage",
)
# An edited managed file is restored without destroying the edit (RA-044): the
# same move-aside step as the Kept line, never a delete.
RESTORE_EDITED = _entry(
    "drift-restore-edited",
    "apm install",
    "restore the locked content",
    before="move {subject} aside",
)
# One local package directory locked under two keys after the #5418 re-key.
LOCAL_IDENTITY_DUPLICATE = _entry(
    "local-identity-duplicate",
    "apm install",
    "record the package once",
    before="remove the duplicate entry from apm.yml",
)
# An apm_modules copy a rolled-back #5418 re-key could not move back.
LOCAL_SLOT_RESTORE = _entry(
    "local-slot-restore",
    "apm install",
    "rebuild apm_modules",
    before="close programs using it",
)
# A managed file install kept because it may hold local edits (#4360, #4504).
# Never 'apm install --force': it also deploys despite critical findings (RA-008).
KEPT_FILE_RESTORE = _entry("kept-file-restore", "apm install", "restore it", before="move it aside")
# A managed config entry (an LSP server) install kept the same way (#4626).
KEPT_ENTRY_RESTORE = _entry(
    "kept-entry-restore", "apm install", "restore it", before="remove the entry"
)
# A skill copy a --target-narrowed install kept stale in an inactive target (#4692).
KEPT_SKILL_REFRESH = _entry("kept-skill-refresh", "apm install --target {targets}", "refresh it")
# Files an APM before 0.37 rendered, kept as committed by a frozen replay (#4398).
LEGACY_RENDER_MIGRATE = _entry(
    "legacy-render-migrate",
    "apm install",
    "re-render them for this version",
)
RESTORE_BUNDLE_EDITED = _entry(
    "drift-restore-bundle-edited",
    "apm install <bundle-path>",
    "reinstall the bundle that deployed them",
    before="move {subject} aside",
    then="commit the result",
)
RESYNC_AFTER_UNMANAGED_CONFLICT = _entry(
    "drift-resync-after-conflict",
    "apm install",
    "re-sync the other findings",
    before="resolve the ownership conflicts",
)
HOOK_RETIREMENTS_NOT_PREVIEWED = _entry(
    "dry-run-hook-retirements-not-previewed",
    "apm install",
    "apply it and see the hook entries it retires",
)

# -- W2 (integration/, marketplace/, bundle/) --------------------------------
# -- W2 integration --
# Advice printed by src/apm_cli/integration. Keep W2 integration additions here.
HOOK_CONFIG_UNREADABLE = _entry(
    "hook-config-unreadable",
    "apm install",
    "remove APM hook entries left for dropped targets",
    before="delete or fix the file manually",
)
PROJECT_HOOK_FILE_UNREADABLE = _entry(
    "project-hook-file-unreadable",
    "apm install",
    "restore the project's own hook entries",
    before="fix it",
)
HOOK_SIDECAR_UNREADABLE = _entry(
    "hook-sidecar-unreadable",
    "apm install",
    "finish the dropped-target hook cleanup",
    before="delete or fix the file manually",
)
HOOK_PLUGIN_ROOT_UNRESOLVED = _entry(
    "hook-plugin-root-unresolved",
    "apm install",
    "redeploy the hook with the resolved path",
    before="ensure the quote marks match and wrap the complete reference and path in "
    "balanced double quotes",
)
HOOK_EVENT_MALFORMED = _entry(
    "hook-event-malformed",
    "apm install",
    "merge the package's hooks into it",
    before="fix or remove the event",
)
HOOK_CONFIG_NOT_REGULAR = _entry(
    "hook-config-not-regular",
    "apm install",
    "merge the package's hooks into it",
    before="replace it with a regular file or remove it",
)
HOOK_PATH_ESCAPES_PACKAGE = _entry(
    "hook-path-escapes-package",
    "apm install",
    "redeploy the hook",
    before="keep the path inside the package",
)
HOOK_SCRIPT_UNVERIFIABLE = _entry(
    "hook-script-unverifiable",
    "apm install",
    "redeploy the hook",
    before="write the script path plainly",
)
HOOK_SCRIPT_SHELL_EXPANSION = _entry(
    "hook-script-shell-expansion",
    "apm install",
    "redeploy the hook",
    before="rename the script without '$' or backticks",
)
CODEX_AGENT_CLAUDE_MODEL = _entry(
    "codex-agent-claude-model",
    "apm install",
    "redeploy the Codex agent",
    before="use a Codex model in a Codex-specific agent source, or remove 'model' so "
    "Codex uses its default",
)
CODEX_AGENT_FIELD_NOT_STRING = _entry(
    "codex-agent-field-not-string",
    "apm install",
    "redeploy the Codex agent with that setting",
    before="set '{field}' to a string in the source agent",
)
CODEX_AGENT_FRONTMATTER_NOT_MAPPING = _entry(
    "codex-agent-frontmatter-not-mapping",
    "apm install",
    "redeploy the Codex agent with verified tool restrictions",
    before="fix the source agent frontmatter to a YAML mapping",
)
CODEX_AGENT_FRONTMATTER_INVALID = _entry(
    "codex-agent-frontmatter-invalid",
    "apm install",
    "redeploy the Codex agent with verified tool restrictions",
    before="repair the frontmatter",
)
INSTRUCTION_FRONTMATTER_REJECTED = _entry(
    "instruction-frontmatter-rejected",
    "apm install",
    "deploy the instruction",
    before="fix or remove the invalid frontmatter",
)
LOCAL_FILE_UNMANAGED = _entry(
    "local-file-unmanaged",
    "apm install",
    "deploy the package version",
    before="move the local file aside",
)
COWORK_SKILLS_DIR_UNDETECTED = _entry(
    "cowork-skills-dir-undetected",
    "apm config set copilot-cowork-skills-dir <path>",
    "clean up these entries on the next install or uninstall",
)
CANVAS_EXTENSIONS_BLOCKED = _entry(
    "canvas-extensions-blocked",
    "apm approve {package}",
    "trust '{package}'",
    then="run 'apm install' to deploy them to {deploy_dir}",
)
COPILOT_APP_WORKFLOW_UNBOUND = _entry(
    "copilot-app-workflow-unbound",
    "apm install",
    "bind the workflows to that project",
    before="change into the project's git repository",
    project_only=True,  # printed by `apm install -g`: the fix is a project install
)
MCP_ADMITTED_DENIED = _entry(
    "mcp-admitted-denied",
    "apm install",
    "reconcile the MCP server",
    before="lift the deny that 'apm policy explain {target}' names",
)
MCP_ADMITTED_UNAPPROVED = _entry(
    "mcp-admitted-unapproved",
    "apm approve {target}",
    "approve its MCP servers",
    then="run 'apm install'",
)
MCP_LOCAL_PACKAGE_UNRESOLVED = _entry(
    "mcp-local-package-unresolved", "apm install", "rebuild the lockfile"
)
MCP_PACKAGE_MANIFEST_MISSING = _entry(
    "mcp-package-manifest-missing", "apm install", "restore the package manifest"
)
# A ~/.claude.json entry holds values where apm.yml declares references, and
# APM cannot prove it wrote them (#5883).
CLAUDE_USER_MCP_ENTRY_KEPT = _entry(
    "claude-user-mcp-entry-kept",
    "apm install -g",
    "write its references",
    before="remove the '{name}' entry from that file",
)
MCP_LOCKFILE_UNWRITABLE = _entry(
    "mcp-lockfile-unwritable",
    "apm install",
    "create {lockfile}",
    before="make the directory writable",
)
MCP_REGISTRY_ALTERNATIVE = _entry(
    "mcp-registry-alternative",
    'apm install --mcp "{server}" --registry <URL>{retry}',
    "look the server up in another registry (replace <URL>)",
)
SKILL_SELECTION_DECLARED_UNMATCHED = _entry(
    "skill-selection-declared-unmatched",
    "apm install",
    "apply the updated skill selection",
    before="update '{package}' to a version whose 'skills:' names available skills",
)
SKILL_SELECTION_UNMATCHED = _entry(
    "skill-selection-unmatched",
    "apm install",
    "apply the updated skill selection",
    before="edit 'skills:' in apm.yml to use an available name or remove the filter",
)
SKILL_NAME_CONFLICT = _entry(
    "skill-name-conflict",
    "apm install {package} --skill {path}",
    "install that one skill",
)
SKILL_ADD_TO_INSTALLED = _entry(
    "skill-add-to-installed",
    "apm install {package} {selection}",
    "install that skill and keep the others",
)
SKILL_FRONTMATTER_MISSING = _entry(
    "skill-frontmatter-missing",
    "apm install {package}",
    "install the fixed skills",
    before="add name and description frontmatter to each skipped SKILL.md",
)
APM_MANIFEST_MISSING = _entry(
    "apm-manifest-missing",
    "apm install {package}/<path-to-skill-folder>",
    "install a skill from another folder",
)
SKILL_DISCOVERY_LIMIT = _entry(
    "skill-discovery-limit",
    "apm install <package>/<path>",
    "install only the skills in that folder",
)
SKILL_PATHS_REFRESH = _entry(
    "skill-paths-refresh",
    "apm install --refresh",
    "record the skill folders each package has now",
)
SKILL_CONFLICT_UNMANAGED = _entry(
    "skill-conflict-unmanaged",
    "apm install",
    "deploy the skills without the conflicts",
    before="rename the local skill or use a valid existing skills: or targets: selection "
    "in apm.yml that excludes these conflicts",
)
AUDIT_TARGET_FLAG_DISABLED = _entry(
    "audit-target-flag-disabled",
    "apm experimental enable {flag}",
    "audit this installation",
)
UNINSTALL_EVIDENCE_REINSTALL = _entry(
    "uninstall-evidence-reinstall",
    "apm install",
    "re-establish deployment evidence (once, with access to the package source)",
    before="move aside any listed file that holds your edits",
    then="rerun '{uninstall}'",
)
# An uninstall already removed files and edited apm.yml when its lockfile write failed:
# the next install reconciles the lock with apm.yml in one run (#6966).
UNINSTALL_LOCK_UNSAVED = _entry(
    "uninstall-lock-unsaved", "apm install", "bring apm.lock.yaml in line with apm.yml"
)
UNINSTALL_LOCK_UNSAVED_GLOBAL = _entry(
    "uninstall-lock-unsaved-global",
    "apm install -g",
    "bring the user-scope apm.lock.yaml in line with its apm.yml",
)
UNINSTALL_EVIDENCE_REMOVE = _entry(
    "uninstall-evidence-remove",
    "apm uninstall",
    "finish the uninstall",
    before="if the source is unreachable, move each listed file aside or delete it",
)
# A denied package's hook file: its hooks never render again, so nothing re-proves the file.
UNINSTALL_EVIDENCE_DENIED_HOOK = _entry(
    "uninstall-evidence-denied-hook",
    "apm uninstall {packages}",
    "finish the uninstall",
    before="any hook in a listed file may still run while the file stays where it is. APM "
    "cannot prove it wrote every listed file while the package's hooks are denied. Move each "
    "listed file to another folder, or delete it if it holds none of your edits",
)
UNINSTALL_EVIDENCE_TRUST_LOCKFILE = _entry(
    "uninstall-evidence-trust-lockfile",
    "apm uninstall {packages} --trust-lockfile",
    "delete the files marked deletable and keep the rest",
    before="if the source is gone for good",
)
# A kept local descendant whose source changed since install refuses the
# re-anchor (#5058); reinstalling recopies it, then the uninstall can proceed.
UNINSTALL_REANCHOR_STALE_COPY = _entry(
    "uninstall-reanchor-stale-copy",
    "apm install --no-frozen",
    "recopy the edited local source into apm_modules",
    then="retry the uninstall",
)
SHARED_SCOPE_LOCKFILE_UNREADABLE = _entry(
    "hook-shared-lockfile-unreadable",
    "apm install",
    "rebuild that scope's lockfile",
    before="move {lockfile} aside",
)
# -- end W2 integration --
# -- W2 marketplace --
MARKETPLACE_DUPLICATE_ALIAS = _entry(
    "marketplace-duplicate-alias",
    "apm marketplace remove {name}",
    "drop the duplicate alias",
)
MARKETPLACE_FETCH_FAILED = _entry(
    "marketplace-fetch-failed",
    "apm marketplace update {name}",
    "refetch the marketplace",
)
MARKETPLACE_GIT_ACCESS_FAILED = _entry(
    "marketplace-git-access-failed",
    "apm marketplace update {name}",
    "refetch the marketplace",
    before="correct Git access",
)
MARKETPLACE_GIT_REWRITE_REJECTED = _entry(
    "marketplace-git-rewrite-rejected",
    "apm marketplace update {name}",
    "refetch the marketplace",
    before="correct the matching Git configuration",
)
MARKETPLACE_UNREGISTERED_URL = _entry(
    "marketplace-unregistered-url",
    "apm marketplace add https://{host}/<owner>/<repo>",
    "register it",
)
MARKETPLACE_UNREGISTERED_SHORTHAND = _entry(
    "marketplace-unregistered-shorthand",
    "apm marketplace add <owner>/<repo>",
    "register it on the default host",
)
MARKETPLACE_ORIGIN_RESTORE = _entry(
    "marketplace-origin-restore",
    "apm marketplace add {source} --name {name}",
    "keep the locked marketplace (add --ref or --path if the original registration used them)",
    # A rebound name may be credential-bound, so it is freed before the re-add (#5264).
    before="verify that source first, then run 'apm marketplace remove {name} --yes'",
)
MARKETPLACE_ORIGIN_SWITCH = _entry(
    "marketplace-origin-switch",
    "apm install",
    "drop the plugin locked from the old marketplace",
    before="remove {plugin} from apm.yml",
    then="add it back and run 'apm install' again",
)
MARKETPLACE_ORIGIN_SWITCH_GLOBAL = _entry(
    "marketplace-origin-switch-global",
    "apm install -g",
    "drop the plugin locked from the old marketplace",
    before="remove {plugin} from ~/.apm/apm.yml",
    then="add it back and run 'apm install -g' again",
)
MARKETPLACE_YML_COMPILE = _entry(
    "marketplace-yml-compile", "apm pack", "compile it to marketplace.json"
)
MARKETPLACE_BLOCK_COMPILE = _entry(
    "marketplace-block-compile",
    "apm pack",
    "compile this block to .claude-plugin/marketplace.json",
)
MARKETPLACE_MANUAL_KEPT = _entry(
    "marketplace-manual-kept",
    "apm marketplace remove {name}",
    "unregister the manual marketplace",
    then="re-run 'apm install -g' to let the user manifest manage it",
)
MARKETPLACE_RECONCILE_FAILED = _entry(
    "marketplace-reconcile-failed",
    "apm install -g",
    "reconcile the user manifest marketplaces",
    before="fix the source of {target} in {path} or remove it",
)
MARKETPLACE_HOST_CONFLICT = _entry(
    "marketplace-host-conflict",
    "apm marketplace add {source}",
    "register it from the host embedded in SOURCE",
    before="drop --host",
)
MARKETPLACE_ORIGIN_READD = _entry(
    "marketplace-origin-readd", "apm marketplace add <source>", "re-add the marketplace"
)
MARKETPLACE_ORIGIN_REINSTALL = _entry(
    "marketplace-origin-reinstall", "apm install", "record it again"
)
MARKETPLACE_REF_SWAP_ACCEPT = _entry(
    "marketplace-ref-swap-accept",
    "apm update",
    "accept the new ref (pin '{key}')",
    before="if the publisher moved this version on purpose",
)
MARKETPLACE_REF_SWAP_ACCEPT_INSTALL = _entry(
    "marketplace-ref-swap-accept-install",
    "apm install <package> --accept-ref-change",
    "accept it while adding the package that brings it",
)
MARKETPLACE_PROJECT_ORIGIN_RELOCK = _entry(
    "marketplace-project-origin-relock",
    "apm install --no-frozen",  # plain 'apm install' is frozen again under CI (#5549)
    "re-resolve it through the apm.yml marketplaces: map",
    then="commit apm.lock.yaml",
)
MARKETPLACE_ALLOW_READD = _entry(
    "marketplace-allow-readd",
    "apm install",
    "release the package locked from that catalog",
    before="remove its entry from apm.yml",
    then="add it back from an allowed catalog",
)
MARKETPLACE_CREDENTIAL_BIND = _entry(
    "marketplace-credential-bind",
    "apm marketplace add {url} --name {name}",
    "bind that name to this catalog",
    then="set {token} (Bearer), or {user} and {password} (Basic)",
)
MARKETPLACE_CREDENTIAL_REBIND = _entry(
    "marketplace-credential-rebind",
    "apm marketplace remove {name}",
    "free the name for a new binding",
)
# #5669: a v0.39.2 marketplace root the catalog now names at a subdirectory.
MARKETPLACE_STALE_ROOT = _entry(
    "marketplace-stale-root", "apm update", "migrate it to the catalog's subdirectory"
)
MARKETPLACE_ROOT_SWITCH = _entry(
    "marketplace-root-switch",
    "apm install --refresh {plugin}",
    "switch to the source the catalog now names",
    before="run 'apm uninstall {plugin}'",
)
MARKETPLACE_INVALID_SUBDIR = _entry(
    "marketplace-invalid-subdir",
    "apm uninstall {plugin}",
    "drop it until its catalog entry is fixed",
)
MARKETPLACE_SHARED_SOURCE = _entry(
    "marketplace-shared-source",
    "apm install",
    "record the one you keep in {lock}",
    before="keep one of them in {manifest}",
    then="run '{update}'",
)
# #5763: 'apm pack' found a catalog commit apm.lock.yaml does not record.
PACK_LOCK_COMMIT_RELOCK = _entry(
    "pack-lock-commit-relock",
    "apm install",
    "record it in apm.lock.yaml",
    before="review {change} and point the apm.yml dependency at {commit}",
)
PACK_LOCK_COMMIT_UNVERIFIED = _entry(
    "pack-lock-commit-unverified",
    "apm install",
    "record exactly one lock row for it",
    before="declare it in apm.yml dependencies",
)
# -- end W2 marketplace --
# -- W2 bundle --
PACK_LOCKFILE_MISSING = _entry(
    "pack-lockfile-missing",
    "apm install",
    "resolve dependencies into apm.lock.yaml",
    then="pack again",
)
PACK_INSTALLED_FILES_MISSING = _entry(
    "pack-installed-files-missing",
    "apm install",
    "restore the installed files recorded in apm.lock.yaml",
    then="pack again",
)
PACK_INSTALLED_FILE_TAMPERED = _entry(
    "pack-installed-file-tampered",
    "apm install",
    "restore the attested content",
    before="delete {path}",
    then="pack again",
)
PACK_SKILL_SUBSET_MISSING = _entry(
    "pack-skill-subset-missing",
    "apm install",
    "re-deploy the expected skills",
    then="pack again",
)
PACK_DEPENDENCY_UNATTESTED = _entry(
    "pack-dependency-unattested",
    "apm install",
    "record provenance in apm.lock.yaml",
    then="pack again",
)
AGENT_PLUGIN_SURFACES_DROPPED = _entry(
    "agent-plugin-surfaces-dropped",
    "apm pack --format claude-plugin",
    "preserve {surfaces} in the legacy Claude client format",
)
AGENT_PLUGIN_MCP_UNPORTABLE = _entry(
    "agent-plugin-mcp-unportable",
    "apm pack --claude-plugin",
    "pack the MCP server in the legacy Claude plugin format",
)
# For the bundle's author; everyone else gets BUNDLE_COPY_CHANGED (#7593).
BUNDLE_INTEGRITY_FAILED = _entry(
    "bundle-integrity-failed",
    "apm pack",
    "rebuild the bundle from its source",
    before="discard this copy",
    then="install the rebuilt bundle",
)
BUNDLE_COPY_CHANGED = _entry(
    "bundle-copy-changed",
    "apm install {bundle}",
    "install the unchanged bundle",
    before="delete this copy and get the bundle again from where you got it",
)
BUNDLE_PACKAGES_UNRECORDED = _entry(
    "bundle-packages-unrecorded",
    "apm install <package>",
    "install the content from a package the allow list names",
)
UNPACK_CRITICAL_FINDINGS = _entry(
    "unpack-critical-findings",
    "apm audit --file <path>",
    "inspect the critical findings, then drop or replace the bundle or contact its author",
    before="extract the bundle",
)
# -- end W2 bundle --
# -- end W2 -------------------------------------------------------------------

# Drift finding kind -> the remediation that clears it. A plain 'apm install'
# keeps a local edit to a managed file, so an edited ("modified") finding is
# restored only by moving it aside first (#3994, RA-044); re-sync covers the kinds that a
# plain install repairs. Unmanaged conflicts belong to the user: APM cannot
# repair them, so they map to no command.
DRIFT_KIND_REMEDIATION: Mapping[str, Remediation | None] = MappingProxyType(
    {
        "unmanaged-conflict": None,
        "modified": RESTORE_EDITED,
        "unintegrated": RESYNC_DEPLOYED,
        "orphaned": RESYNC_DEPLOYED,
        "unrecorded": RESYNC_UNRECORDED,
    }
)


# -- commands/** (W1) ---------------------------------------------------------
# Advice printed by src/apm_cli/commands. Keep W1 additions inside this block.

PROJECT_MANIFEST_MISSING = _entry("project-manifest-missing", "apm init --yes", "create apm.yml")
# apm profile apply (#5757): no current team install; skills it no longer selects; no
# saved profile of that name (save needs its sources); a destination changed after planning.
PROFILE_TEAM_INSTALL = _entry(
    "profile-team-install", "apm install", "install the team dependencies in this checkout first"
)
PROFILE_RESET_FIRST = _entry(
    "profile-reset-first", "apm profile reset {name}", "remove the copies it applied before"
)
PROFILE_SAVE_FIRST = _entry(
    "profile-save-first", "apm profile save {name} <source>...", "save it first"
)
PROFILE_APPLY_AGAIN = _entry(
    "profile-apply-again", "apm profile apply {name}", "apply it once the file is as you want it"
)
# A folder below $HOME whose discovery refused an apm.yml at or above $HOME (#5448).
HOME_MANIFEST_NEW_PROJECT = _entry(
    "home-manifest-new-project", "apm init --yes", "create apm.yml in this directory"
)
# Keyed by the refused command, so each printed command runs as written.
HOME_MANIFEST_USER_SCOPE = {
    "lock": _entry(
        "home-manifest-user-scope-lock",
        "apm install -g <org/repo>",
        "create the user manifest with that package",
        then="re-run 'apm lock -g'",
    ),
    "lock export": _entry(
        "home-manifest-user-scope-lock-export",
        "apm install -g <org/repo>",
        "create the user manifest with that package",
        then="re-run 'apm lock export -g'",
    ),
    "update": _entry(
        "home-manifest-user-scope-update",
        "apm install -g <org/repo>",
        "create the user manifest with that package",
        then="re-run 'apm update -g'",
    ),
}
HOME_MANIFEST_FROM_ITS_DIRECTORY = {
    "lock": _entry(
        "home-manifest-from-its-directory-lock",
        "apm lock",
        "work on the project at {directory}",
        before="change to {directory}",
    ),
    "lock export": _entry(
        "home-manifest-from-its-directory-lock-export",
        "apm lock export",
        "work on the project at {directory}",
        before="change to {directory}",
    ),
    "update": _entry(
        "home-manifest-from-its-directory-update",
        "apm update",
        "work on the project at {directory}",
        before="change to {directory}",
    ),
}
USER_MANIFEST_MISSING = _entry(
    "user-manifest-missing",
    "apm install -g <org/repo>",
    "create the user manifest with that package",
)
# init --discover --apply pins only into a content-hash format 4 lock (#6550); a plain
# install promotes a legacy-stream lock (install/phases/content_hash_stream.py).
LOCKFILE_PIN_FORMAT_UPGRADE = _entry(
    "lockfile-pin-format-upgrade",
    "apm install",
    "upgrade it to content-hash format 4",
    then="apply discovery again",
)
DEPENDENCIES_NOT_INSTALLED = _entry(
    "dependencies-not-installed", "apm install", "install the dependencies apm.yml declares"
)
# With CI set and a lock present, plain `apm install` is frozen and refuses the same
# out-of-sync lock (req-lk-018), so the remedy there names --no-frozen.
DEPENDENCIES_NOT_INSTALLED_FROZEN = _entry(
    "dependencies-not-installed-frozen",
    "apm install --no-frozen",
    "install the dependencies apm.yml declares",
    then="commit apm.lock.yaml",
)
DEPENDENCY_UNPLACED = _entry(
    "dependency-unplaced", "apm install", "place it in the resolved dependency tree"
)
ORPHANED_PACKAGES_PRUNE = _entry(
    "orphaned-packages-prune", "apm prune", "remove the orphaned packages"
)


def apm_modules_symlink_remedy() -> str:
    """Render a shell command that removes the link without traversing it."""
    # Delete() is non-recursive for a Windows directory link as well as a file link.
    command = (
        'powershell -NoProfile -Command "(Get-Item -LiteralPath apm_modules -Force).Delete()"'
        if os.name == "nt"
        else "rm -- apm_modules"
    )
    return Remediation("apm-modules-symlink", command, "remove only the link").sentence()


# apm list: APM-recorded items whose deployed files are absent (fresh clone).
LIST_MISSING_ITEMS = _entry("list-missing-items", "apm install", "deploy {count}")
LOCKFILE_MISSING_LOCK = _entry("lockfile-missing-lock", "apm lock", "generate apm.lock.yaml")
LOCKFILE_UNREADABLE = _entry(
    "lockfile-unreadable",
    "apm install",
    "regenerate apm.lock.yaml",
    before="move {lockfile} aside",
)
# A lockfile format this APM cannot read: upgrade APM, never discard the file (#5549).
LOCKFILE_VERSION_UPGRADE_APM = _entry(
    "lockfile-version-upgrade-apm",
    "apm self-update",
    "install an APM release that reads lockfile version {version}",
)
LOCKFILE_RECORDS_INCONSISTENT = _entry(
    "lockfile-records-inconsistent",
    "apm install",
    "regenerate apm.lock.yaml",
    then="retry",
)
DEPLOYMENT_RECORDS_STALE = _entry(
    "deployment-records-stale",
    "apm install",
    "rebuild the deployment records in apm.lock.yaml",
)
PROJECT_OWNED_FILE = _entry(
    "project-owned-file",
    "apm install",
    "redeploy the project's own files",
    before="edit the project's own source (for example under .apm/)",
)
INSTALLED_FILES_DIFFER = _entry(
    "installed-files-differ",
    "apm install",
    "restore the installed files from apm.lock.yaml",
    then="retry",
)
EXECUTABLES_UNAPPROVED = _entry(
    "executables-unapproved",
    "apm approve <package>",
    "pin its executables",
    before="review each definition",
)
EXECUTABLES_APPROVED = _entry(
    "executables-approved", "apm install", "deploy the approved executables"
)
EXECUTABLES_DENIED = _entry(
    "executables-denied", "apm install", "remove executables already deployed"
)
INTEGRATIONS_UNSYNCED = _entry(
    "integrations-unsynced", "apm install", "resync the remaining integrations"
)
INTEGRATIONS_UNSYNCED_AFTER = _entry(
    "integrations-unsynced-after-fix",
    "apm install",
    "resync the remaining integrations",
    before="{fix}",
)
INTEGRATED_FILES_STALE = _entry(
    "integrated-files-stale", "apm install", "rebuild the integrated files"
)
HOOK_CONFIG_STALE = _entry("hook-config-stale", "apm install", "rebuild the hook configuration")
COPILOT_PLUGIN_REGISTRATION_STALE = _entry(
    "copilot-plugin-registration-stale",
    "apm install",
    "move the GitHub Copilot plugin registration to .agents/plugins",
    before="include copilot in the targets",
)
CLAUDE_PLUGIN_REGISTRATION_STALE = _entry(
    "claude-plugin-registration-stale",
    "apm install --global",
    "reconcile the Claude native plugin registrations",
    before="resolve the errors above",
)
MCP_ENTRY_STALE = _entry(
    "mcp-entry-stale",
    "apm install",
    "reconcile the stale MCP entries",
    before="{fix}",
)
MCP_DEPENDENCY_DECLARED = _entry(
    "mcp-dependency-declared",
    "apm install",
    "remove it from your harnesses",
    before="remove '{name}' under dependencies.mcp in apm.yml",
)
LOCAL_DEPENDENCY_UNRESOLVED = _entry(
    "local-dependency-unresolved",
    "apm install",
    "refresh the local dependency",
    before="check the exact path in apm.yml",
    then="retry",
)
LOCAL_DEPENDENCY_UNMAPPED = _entry(
    "local-dependency-unmapped",
    "apm install",
    "regenerate apm.lock.yaml",
)
LOCKFILE_STATE_UNRECONCILED = _entry(
    "lockfile-state-unreconciled",
    "apm install",
    "resync the lockfile state",
    then="retry",
)
BUNDLE_HOOKS_UNCHECKED = _entry(
    "bundle-hooks-unchecked",
    "apm install",
    "re-check the local bundle hooks once target resolution succeeds",
)
PRUNE_INCOMPLETE = _entry(
    "prune-incomplete",
    "apm prune",
    "finish the filesystem cleanup",
    before="resolve the removal errors",
)
PRUNE_PARTIAL = _entry(
    "prune-partial",
    "apm prune",
    "finish the filesystem cleanup",
    then="run 'apm audit'",
)
PRUNE_REPLACED_PARENT = _entry(
    "prune-replaced-parent",
    "apm install",
    "rebuild the lockfile",
    before="remove the replaced dependency's replace entry from apm.yml, or keep the "
    "package that declares it",
    then="run 'apm prune'",
)
PRUNE_NATIVE_GATE_UNCHECKED = _entry(
    "prune-native-gate-unchecked",
    "apm prune",
    "retire native plugins the current approvals and policy no longer allow",
    before="fix the reported error",
)
LIFECYCLE_SCRIPTS_UNTRUSTED = _entry(
    "lifecycle-scripts-untrusted",
    "apm lifecycle trust",
    "allow the project lifecycle scripts to run",
)
EXPERIMENTAL_FLAG_DISABLED = _entry(
    "experimental-flag-disabled",
    "apm experimental enable {flag}",
    "enable the {flag} experimental flag",
)
EXPERIMENTAL_FLAGS_UNKNOWN = _entry(
    "experimental-flags-unknown",
    "apm experimental reset",
    "remove the unknown flags from config",
)
OUTSIDE_CONSTRAINT_RELEASE = _entry(
    "outside-constraint-release",
    "apm install",
    "take an outside-constraint release",
    before="select a newer version explicitly in apm.yml",
)
CLI_BINARY_OUTDATED = _entry("cli-binary-outdated", "apm self-update", "update the APM CLI binary")
CLI_UPDATE_CHECK_SKIPPED = _entry(
    "cli-update-check-skipped",
    "apm self-update --check",
    "check for a newer APM release explicitly",
)
CLI_INSTALLER_UNREACHABLE = _entry(
    "cli-installer-unreachable",
    "apm self-update",
    "update the APM CLI binary from the mirror",
    before="set APM_INSTALLER_BASE_URL=<mirror>",
)
DEPS_UPDATE_DEPRECATED = _entry(
    "deps-update-deprecated", "apm update", "refresh dependencies with the supported command"
)
REGISTRY_CANONICAL_UNRECORDED = _entry(
    "registry-canonical-unrecorded",
    "apm uninstall {canonical}",
    "remove it by its canonical name",
    before="confirm the registry resolution is correct",
)
MARKETPLACE_REF_UNRESOLVED = _entry(
    "marketplace-ref-unresolved",
    "apm uninstall <owner/repo>",
    "remove it by its owner/repo name",
)
USER_PACKAGES_MISSING = _entry(
    "user-packages-missing", "apm install -g <package>", "install packages globally"
)
USER_INSTRUCTIONS_MISSING = _entry(
    "user-instructions-missing", "apm install -g <package>", "add global instructions"
)
USER_MANIFEST_INVALID = _entry(
    "user-manifest-invalid",
    "apm compile -g",
    "compile the user scope",
    before="fix {path}",
)
COMPILED_OUTPUTS_ORPHANED = _entry(
    "compiled-outputs-orphaned",
    "apm compile --clean",
    "remove the orphaned outputs (watch mode ignores --clean)",
)
TARGET_NOT_DEPLOYED = _entry(
    "target-not-deployed", "apm install --target {target}", "deploy to {target}"
)
STAGED_BUNDLE_DRIFT = _entry(
    "staged-bundle-drift",
    "apm install <bundle>",
    "restage the bundle",
    before="delete the edited staged copy under apm_modules",
)
INIT_TARGETS_UNDETECTED = _entry(
    "init-targets-undetected",
    "apm init --target <target,...>",
    "choose the targets explicitly",
)
MARKETPLACE_BUILD_REMOVED = _entry(
    "marketplace-build-removed",
    "apm pack",
    "produce marketplace.json from the apm.yml 'marketplace:' block",
)
MARKETPLACE_CONFIG_MISSING = _entry(
    "marketplace-config-missing", "apm marketplace init", "scaffold a marketplace config"
)
MARKETPLACE_CONFIG_LEGACY = _entry(
    "marketplace-config-legacy", "apm marketplace migrate", "fold marketplace.yml into apm.yml"
)
MARKETPLACE_CONFIG_DUPLICATE = _entry(
    "marketplace-config-duplicate",
    "apm marketplace migrate --force",
    "consolidate marketplace.yml into apm.yml",
)
MARKETPLACE_JSON_MISSING = _entry(
    "marketplace-json-missing", "apm pack", "generate .claude-plugin/marketplace.json"
)
MARKETPLACE_ADD_FAILED = _entry(
    "marketplace-add-failed",
    "apm marketplace add <source>",
    "register the marketplace",
    before="fix the cause",
)
MARKETPLACES_NONE_REGISTERED = _entry(
    "marketplaces-none-registered",
    "apm marketplace add <source>",
    "register one (OWNER/REPO, HTTPS URL, SSH URL, or local path)",
)
MARKETPLACE_SEARCH_FORMAT = _entry(
    "marketplace-search-format",
    "apm search <query>@<marketplace>",
    "search one registered marketplace",
)
MCP_REGISTRY_URL_OVERRIDE = _entry(
    "mcp-registry-url-override",
    "apm config unset mcp-registry-url",
    "use the default MCP registry",
)
AGENT_PLUGIN_BUNDLE_CONSUMER = _entry(
    "agent-plugin-bundle-consumer",
    "apm install --target copilot",
    "deploy the bundle",
    before="add the bundle path under dependencies.apm in apm.yml",
)
LEGACY_BUNDLE_FORMAT = _entry(
    "legacy-bundle-format",
    "apm install <bundle-path>",
    "install the bundle",
    before="repack with the default plugin format",
)
BUNDLE_TARGET_MISMATCH = _entry(
    "bundle-target-mismatch",
    "apm pack",
    "produce a {target}-targeted bundle",
    before="ask the publisher to declare targets: [{target}] in apm.yml",
)
AUTH_TOKEN_UNEXPORTED = _entry(
    "auth-token-unexported",
    "apm auth {host} --export",
    "print an export line your shell can eval",
)
RUNTIME_MISSING = _entry(
    "runtime-missing", "apm runtime setup copilot", "install the primary runtime"
)

HIDDEN_CHARACTERS_FOUND = _entry(
    "hidden-characters-found",
    "apm audit --strip",
    "remove the hidden characters",
    before="review the file contents",
)
HIDDEN_CHARACTERS_PREVIEWED = _entry(
    "hidden-characters-previewed", "apm audit --strip", "apply the previewed removals"
)
FROZEN_UPDATE_CONFLICT = _entry(
    "frozen-update-conflict",
    "apm update",
    "refresh the locked refs",
    then="use 'apm install --frozen' in CI",
)
BUNDLE_REPACK_PLUGIN = _entry(
    "bundle-repack-plugin",
    "apm pack --claude-plugin --archive",
    "repack the source as a plugin-format bundle archive",
)
LEGACY_BUNDLE_UNPACK = _entry(
    "legacy-bundle-unpack", "apm unpack <bundle-path>", "deploy the legacy bundle"
)
REGISTRY_PACKAGE_INSTALL = _entry(
    "registry-package-install", "apm install <org/package>", "install from the registry instead"
)
PROJECT_MANIFEST_BOOTSTRAP = _entry(
    "project-manifest-bootstrap", "apm install <org/repo>", "create apm.yml with that package"
)
UPDATE_UNDECLARED_PACKAGE = _entry("update-undeclared-package", "apm install {package}", "add it")
BUNDLE_EXECUTABLES_ALLOW = _entry(
    "bundle-executables-allow",
    "apm install <bundle>",
    "deploy its executables",
    before=(
        "review each bundle, run its approve command (the same grant as its key under "
        "executables.allow in {manifest})"
    ),
)
LOCKFILE_UNMANAGED_PATHS = _entry(
    "lockfile-unmanaged-paths", "apm install", "repair it", then="retry"
)
UNINSTALL_HOOK_CONFIG_REFUSED = _entry(
    "uninstall-hook-config-refused",
    "apm uninstall {packages}",
    "remove the packages and their hook entries",
    before="repair each hook config named above (replace a linked one with a regular file)",
)
PRUNE_HOOK_CONFIG_REFUSED = _entry(
    "prune-hook-config-refused",
    "apm prune",
    "remove the orphaned packages and their hook entries",
    before="repair each hook config named above (replace a linked one with a regular file)",
)
UNINSTALL_MANIFEST_INVALID = _entry(
    "uninstall-manifest-invalid",
    "apm uninstall {packages}",
    "remove the packages and their hook entries",
    before="fix {manifest}",
)

UNINSTALL_MCP_CONFIG_REFUSED = _entry(
    "uninstall-mcp-config-refused",
    "apm uninstall {packages}",
    "remove the packages and their MCP servers",
    before="replace the linked MCP config with a regular file",
)

UNINSTALL_MCP_CONFIG_UNREADABLE = _entry(
    "uninstall-mcp-config-unreadable",
    "apm uninstall {packages}",
    "remove the packages and their MCP servers",
    before="fix the named MCP config so APM can read its servers",
)

UNINSTALL_HOOK_ENTRY_UNPROVEN = _entry(
    "uninstall-hook-entry-unproven",
    "apm uninstall {packages}",
    "remove the packages",
    before="restore or delete each hook entry or file named above",
)

UNINSTALL_NEW_TARGET_UNDEPLOYED = _entry(
    "uninstall-new-target-undeployed",
    "apm install",
    "deploy the remaining packages to {targets} and record them in apm.lock.yaml",
)

# ``apm update --format json`` outside a project; the call site adds the selection (#6727).
UPDATE_JSON_PROJECT_REQUIRED = _entry(
    "update-json-project-required",
    "apm update --dry-run --format json",
    "preview the dependency changes",
    before="change into a project directory (or pass --global)",
    then="remove --dry-run and add --yes to apply",
)

# -- end commands/** (W1) -----------------------------------------------------

# -- W3 (every other src/apm_cli module) -------------------------------------
# -- W3 deps-compilation --
# Advice printed by src/apm_cli/deps and src/apm_cli/compilation.

ROOT_INSTRUCTIONS_HAND_AUTHORED = _entry(
    "root-instructions-hand-authored",
    "apm compile",
    "regenerate it",
    before="delete or rename it, or prepend the line '{marker}' to the top of the file",
)
ROOT_CONTEXT_HAND_AUTHORED = _entry(
    "root-context-hand-authored",
    "apm compile",
    "regenerate it",
    before="delete or rename the file",
)
# A hand-written AGENTS.md is the team's file: name the opt-in, never deletion (#6981).
AGENTS_MD_HAND_AUTHORED = _entry(
    "agents-md-hand-authored",
    "apm compile",
    "write the team's section into it",
    before="add '{start}' and '{end}' where APM should write and set "
    "'compilation.agents_md.mode: managed_section' in apm.yml",
)
NESTED_REPOSITORY_SKIPPED = _entry(
    "nested-repository-skipped",
    "apm compile",
    "compile it separately",
    before="change to {root}",
    project_only=True,  # the nested repository is its own project, never this --root
)
SINGLE_AGENTS_COMPILATION = _entry(
    "single-agents-compilation",
    "apm compile --single-agents",
    "compile one traditional AGENTS.md file instead",
)
ORPHANED_AGENTS_MD = _entry(
    "orphaned-agents-md", "apm compile --clean", "remove the orphaned AGENTS.md files"
)
IMMUTABLE_REQUIREMENTS_CONFLICT = _entry(
    "immutable-requirements-conflict",
    "apm install",
    "regenerate apm.lock.yaml",
    before="align the requested refs in the root or parent manifests to the same commit",
)
IMMUTABLE_REQUIREMENTS_CONFLICT_FROZEN = _entry(
    "immutable-requirements-conflict-frozen",
    "apm install",
    "regenerate apm.lock.yaml (--frozen never rewrites it)",
    before="align the requested refs in the root or parent manifests to the same commit",
)
VERSION_RANGES_CONFLICT = _entry(
    "version-ranges-conflict",
    "apm install",
    "regenerate apm.lock.yaml",
    before="change the version ranges in the root or parent manifests so one release satisfies all of them",
)
VERSION_RANGES_CONFLICT_FROZEN = _entry(
    "version-ranges-conflict-frozen",
    "apm install",
    "regenerate apm.lock.yaml (--frozen never rewrites it)",
    before="change the version ranges in the root or parent manifests so one release satisfies all of them",
)
FROZEN_LOCKFILE_STALE = _entry(
    "frozen-lockfile-stale",
    "apm install --no-frozen",
    "regenerate apm.lock.yaml (--frozen never rewrites it)",
)
PROTOCOL_FALLBACK_DISALLOWED = _entry(
    "protocol-fallback-disallowed",
    "apm config set allow-protocol-fallback true",
    "allow cross-protocol fallback (not recommended)",
)
CLAUDE_AGENTS_MD_BLOCKED = _entry(
    "claude-agents-md-blocked",
    "apm install",
    "retire the .claude/rules/ copies a compiled AGENTS.md already carries",
    before="{fix}",
)
# AGENTS.md omits nothing a .claude/rules/ copy carries (#6981): only a distributed
# compile writes a directory instruction.
CLAUDE_DIRECTORY_INSTRUCTION_DISTRIBUTED = _entry(
    "claude-directory-instruction-distributed",
    "apm compile",
    "write it to the AGENTS.md of its directory",
    before="drop --single-agents and any 'compilation.strategy: single-file' in apm.yml",
)

# PROXY_REGISTRY_ONLY refuses a direct MCP registry lookup (registry/client.py, #6745).
MCP_REGISTRY_URL_SET = _entry(
    "mcp-registry-url-set",
    "apm config set mcp-registry-url <url>",
    "use your proxied MCP registry (replace <url>)",
)
# A same-repository path child whose declarer's fetch and lock row record no full
# commit is refused (req-mf-016 (e)(2), #2818); an update resolves and pins it. The
# declarer may be transitive, which 'apm update <package>' cannot name, so the
# remedy refreshes the project.
SAME_REPO_CHILD_UNPINNED = _entry(
    "same-repo-child-unpinned",
    "apm update",
    "pin it to the commit its declaring package's ref resolves to",
)
# -- end W3 deps-compilation --
# -- W3 plugins-runtime --
# Advice printed by adapters/, agent_plugins/, claude_plugins/, codex_plugins/,
# copilot_plugins/ and runtime/.
MCP_ENV_VARS_UNRESOLVED = _entry(
    "mcp-env-vars-unresolved",
    "apm install",
    "write the resolved values into the MCP server configuration",
    before="set {names} in your environment",
)
JETBRAINS_MCP_CONFIG_UNUSABLE = _entry(
    "jetbrains-mcp-config-unusable",
    "apm install --target intellij",
    "reconcile the JetBrains Copilot MCP config",
    before="{fix}",
)
MCP_CONTAINER_OPTION_UNRESOLVED = _entry(
    "mcp-container-option-unresolved",
    "apm install",
    "configure the container MCP server for this target",
    before="set the required registry runtime variables",
)
AGENT_PLUGIN_LEGACY_REPACK = _entry(
    "agent-plugin-legacy-repack",
    "apm pack --claude-plugin",
    "produce a legacy-compatible package yourself",
)
AGENT_PLUGIN_BUNDLE_ROUTE = _entry(
    "agent-plugin-bundle-route",
    "apm install --target copilot",
    "materialize it under apm_modules and register it natively with GitHub Copilot",
    before="declare the plugin as a dependency in apm.yml (a local path works)",
)
CLAUDE_PLUGIN_BIN_UNTRUSTED = _entry(
    "claude-plugin-bin-untrusted",
    "apm install --global --trust-bin",
    "trust its bin/ executables and register the plugin",
)
CLAUDE_PLUGIN_SOURCE_STALE = _entry(
    "claude-plugin-source-stale",
    "apm install --global",
    "restore the native plugin from apm.lock.yaml",
)
CLAUDE_PLUGIN_BINDING_MOVED = _entry(
    "claude-plugin-binding-moved",
    "apm install --global",
    "declare the native plugins under this scope's marketplace",
    before="{cleanup}move {lockfile} aside to {kept} (its pins re-resolve)",
)
NATIVE_PLUGIN_CARRIED_DISALLOWED = _entry(
    "native-plugin-carried-disallowed",
    "apm install",
    "retire the native plugins the gates no longer admit",
)
CODEX_PLUGIN_USER_SCOPE = _entry(
    "codex-plugin-user-scope",
    "apm install -g --target codex",
    "register Codex compatibility plugins at user scope",
)
CODEX_NATIVE_CACHE_DIFFERS = _entry(
    "codex-native-cache-differs",
    "apm install -g --frozen --target codex",
    "rebuild it from the admitted source",
    before="remove only this dependency's disposable apm_modules directory",
)
CODEX_PROVENANCE_UNINSTALL = _entry(
    "codex-provenance-uninstall",
    "apm uninstall -g {dependency}",
    "remove the dependency whose provenance is missing",
    before="save its pinned declaration",
    then="{reinstall}",
)
CODEX_PROVENANCE_REINSTALL = _entry(
    "codex-provenance-reinstall",
    "apm install -g <saved-pinned-dependency> --target codex",
    "reinstall it with recorded source provenance",
)
CODEX_NATIVE_REGISTRATION_UNVERIFIED = _entry(
    "codex-native-registration-unverified",
    "apm install -g --target codex",
    "register the Codex plugin again from its admitted source",
)
NATIVE_SETTINGS_INVALID = _entry(
    "native-settings-invalid",
    "apm install",
    "declare the native plugins and install the packages",
    before="fix the file, or move it aside",
)
LLM_TLS_BOOTSTRAP_MISSING = _entry(
    "llm-tls-bootstrap-missing",
    "apm runtime setup llm",
    "install the OS-trust bootstrap into the llm venv",
    before="use Python 3.10+ or set PIP_CERT to your proxy CA bundle",
)
CLAUDE_NATIVE_PLUGIN_DRIFT = _entry(
    "claude-native-plugin-drift", "apm install --global", "restore it"
)
# -- end W3 plugins-runtime --
# -- W3 core-models --
# Advice printed by core/, models/, security/, utils/, output/,
# update_policy.py and drift.py.

GITHUB_AUTH_FIRST_ENABLED = _entry(
    "github-auth-first-enabled",
    "apm config unset github-auth-first",
    "restore anonymous-first auth for github.com",
)
CLAUDE_PLUGIN_LAYOUT = _entry(
    "claude-plugin-layout",
    "apm pack --claude-plugin",
    "produce the historical Claude plugin layout",
)
LOCKED_REFS_SATISFIED = _entry("locked-refs-satisfied", "apm update", "resolve the latest refs")
DRY_RUN_INCOMPLETE = _entry("dry-run-incomplete", "apm install", "resolve the full dependency plan")
# A deployment receipt whose root was recreated (same path, scope and
# installation identity, another inode: for example a rebuilt container; #5611).
RECEIPT_ROOT_RECREATED = _entry(
    "receipt-root-recreated",
    "apm install",
    "write new receipts for this root",
    before="move locally edited files aside and remove {receipt}",
)
DEPLOYMENT_OWNERS_INVALID = _entry(
    "deployment-owners-invalid",
    "apm prune",
    "repair the invalid deployment ownership records",
    then="rerun 'apm audit'",
)
PLUGIN_MCP_OWNERSHIP_UNKNOWN = _entry(
    "plugin-mcp-ownership-unknown",
    "apm install",
    "regenerate apm.lock.yaml",
    before="move the unreadable apm.lock.yaml aside",
    then="run 'apm pack' again",
)
FROZEN_MARKETPLACE_UNLOCKED = _entry(
    "frozen-marketplace-unlocked",
    "apm install --no-frozen",
    "lock the marketplace dependency",
    then="commit apm.lock.yaml",
)
MARKETPLACE_CATALOG_REPINNED = _entry(
    "marketplace-catalog-repinned",
    "apm update {package}",
    "move to the catalog's selection",
)
REGISTRY_TOKEN_IN_MANIFEST = _entry(
    "registry-token-in-manifest",
    "apm config set registry.{name}.token <value>",
    "store the token outside apm.yml",
)
DEPENDENCY_ALIAS_INVALID = _entry(
    "dependency-alias-invalid",
    "apm install",
    "install the dependency under the corrected alias",
    before="{fix}",
)
PACKAGE_DIRECTORY_COLLISION = _entry(
    "package-directory-collision",
    "apm install",
    "re-materialize the intended package",
    before="{fix}",
)
ADO_COORDINATES_MISMATCHED = _entry(
    "ado-coordinates-mismatched",
    "apm install <original-ado-url>",
    "regenerate its state from the original Azure DevOps URL",
)
SUBSET_PAIRINGS_INCONSISTENT = _entry(
    "subset-pairings-inconsistent",
    "apm install",
    "regenerate the skill and target subset records in apm.lock.yaml",
)
COMPILE_DRY_RUN = _entry("compile-dry-run", "apm compile", "write the compiled files")
HIDDEN_CHARACTERS_FLAGGED = _entry(
    "hidden-characters-flagged", "apm audit --strip", "remove the flagged hidden characters"
)
HIDDEN_CHARACTERS_STRUCTURED = _entry(
    "hidden-characters-structured",
    "apm audit --strip",
    "remove flagged characters from eligible regular documents",
    before="review structured prompt fields manually",
)
MCP_EXECUTABLES_UNTRUSTED = _entry(
    "mcp-executables-untrusted",
    "apm approve {package}",
    "trust its server executables",
    before="run 'apm policy explain {package}' and confirm policy permits it",
)
EXECUTABLES_IDENTITY_UNLOCKED = _entry(
    "executables-identity-unlocked",
    "apm install",
    "regenerate apm.lock.yaml",
    then="approve {subject}",
)
EXECUTABLES_PIN_MALFORMED = _entry(
    "executables-pin-malformed", "apm approve {package}", "record a valid sha256 pin"
)
LOCAL_FILES_COLLIDE = _entry(
    "local-files-collide",
    "apm install",
    "deploy the package versions",
    before="move the local files aside",
)
GITHUB_GITLAB_HOST_CONFLICT = _entry(
    "github-gitlab-host-conflict",
    "apm install <package>",
    "resolve the shorthand against GitLab",
    before="unset GITHUB_HOST and set GITLAB_HOST={host} for this command only",
)

# -- end W3 core-models --
# -- end W3 -------------------------------------------------------------------


def runnable_compile(
    entry: Remediation,
    project_root: Path,
    harnesses: Iterable[str] = (),
    *,
    personal_outputs: bool = False,
) -> Remediation:
    """*entry* as a project compile command that does its work in *project_root*.

    Under an empty team (apm.yml ``targets: []``) a plain ``apm compile`` writes only
    the team's harness-neutral AGENTS.md (#6981). A remedy whose outputs are a
    developer's personal harness files (*personal_outputs*) names that harness,
    ``apm compile --target <harness>``: the first of *harnesses*, else the
    ``<harness>`` placeholder (G1/J34 S4). Every other remedy keeps the plain command,
    which does its AGENTS.md work; so does ``-g``, an explicit ``--target`` or a
    non-compile command.
    """
    words = entry.command.split(" ")
    if not personal_outputs or words[1:2] != ["compile"] or "--target" in words or "-g" in words:
        return entry
    from ..models.manifest_targets import read_manifest_target_declaration
    from .scope import manifest_file

    declaration = read_manifest_target_declaration(manifest_file(project_root), lenient=True)
    if declaration is None or not declaration.empty_team:
        return entry
    harness = next(iter(harnesses), "<harness>")
    return entry.with_command(" ".join([*words[:2], "--target", harness, *words[2:]]))


# -- install/policy (W4): catalog entries in remediation_install_policy.py --
# Imported last so registration order is unchanged; re-exported as remediation.NAME.
from .remediation_install_policy import (  # noqa: E402, F401 -- imported last on purpose; re-exported
    _KEEP_SCOPE,
    ABSENCE_UNCONFIRMED,
    AGENT_PLUGIN_EXECUTABLES_UNAPPROVED,
    AGENT_SOURCE_ASSET_SKIPPED,
    AGENT_SOURCE_NOT_UTF8,
    AGENT_SOURCE_SYMLINKED,
    AGENT_SOURCE_UNREADABLE,
    BIN_EXECUTABLES_NOT_RETRUSTED,
    BIN_EXECUTABLES_UNAPPROVED,
    BIN_EXECUTABLES_UNTRUSTED,
    BUNDLE_HOOK_CONFIG_RESTORE,
    BUNDLE_HOOKS_APPROVED,
    BUNDLE_HOOKS_RETIRED,
    BUNDLE_HOOKS_UNADMITTED,
    BUNDLE_INSTRUCTIONS_STAGED,
    CACHED_CHECKOUT_TAMPERED,
    CANVAS_SKIPPED_UNAPPROVED,
    CASING_MIGRATION_SOURCE_MISSING,
    CLAUDE_NATIVE_SWITCH_LOOSE_HOOKS,
    CLAUDE_NATIVE_SWITCH_LOOSE_HOOKS_PROJECT,
    CLAUDE_PLUGIN_CACHE_INVALID,
    CODEX_ADMISSION_STALE,
    CODEX_NATIVE_LOOSE_FILES,
    COMPILE_DEPENDENCY_DENIED,
    CONTENT_HASH_CACHE_CLEAN,
    CONTENT_HASH_LOCK_RESTORE,
    CONTENT_HASH_LOCK_RESTORE_GLOBAL,
    CONTENT_HASH_NESTED_COPY,
    CONTENT_HASH_UNVERIFIED,
    CONTENT_HASHES_MISSING,
    COWORK_PERSONAL_PACKAGE,
    COWORK_PERSONAL_USER_SCOPE,
    COWORK_SKILLS_DIR_REQUIRED,
    COWORK_TARGET_USER_SCOPE,
    DEPENDENCY_NOT_ALLOWED,
    DEPENDENCY_SELECTION_CHANGED,
    DEPLOYMENT_OWNERSHIP_MISSING,
    DRIFT_CACHE_UNPOPULATED,
    EXECUTABLES_PARKED,
    FROZEN_EXEC_DECISIONS_STALE,
    FROZEN_HOOK_PINS_STALE,
    FROZEN_KEPT_ADOPTED,
    FROZEN_KEPT_EDITED,
    FROZEN_KEPT_UNREMOVABLE,
    FROZEN_LOCAL_CONTENT_CHANGED,
    FROZEN_LOCK_STATE_DRIFT,
    FROZEN_LOCKFILE_STILL_REPORTED,
    FROZEN_LOCKFILE_WITHHELD,
    FROZEN_OPERATION_REJECTED,
    FROZEN_RENDERING_CHANGED,
    FROZEN_SELECTIONS_CHANGED,
    FROZEN_TARGET_DROPPED,
    FROZEN_VCS_METADATA_DEPLOYED,
    HOOK_RECONCILE_INCOMPLETE,
    HOOKS_SKIPPED_UNAPPROVED,
    HOOKS_UNAPPROVED,
    KEPT_MCP_CLAIM_STALE,
    KEPT_MCP_ENTRIES,
    KEPT_MCP_ENTRY_UNPROVEN,
    LOCAL_BUNDLE_EXECUTABLES_DENIED,
    LOCAL_BUNDLE_EXECUTABLES_PARKED,
    LOCAL_BUNDLE_EXECUTABLES_UNAPPROVED,
    LOCAL_BUNDLE_UNINSTALL_APART,
    LOCAL_BUNDLE_UNINSTALL_BY_NAME,
    LOCAL_BUNDLE_UPDATE,
    LOCAL_DEPENDENCY_GRAPH_CORRUPT,
    LOCAL_EDITS_EXPORT,
    LOCAL_PACKAGE_CONTENT_INVALID,
    LOCAL_PACKAGE_PATH_MISSING,
    LOCAL_PACKAGE_UNREADABLE,
    MANAGED_PATHS_UNRESOLVED,
    MATERIALIZED_MANIFEST_INVALID,
    MCP_REGISTRY_URL_INVALID,
    MCP_ROW_UNCLAIMED,
    MCP_UPDATE_FLAG,
    MCP_USER_SCOPE_DECLARED,
    MCP_USER_SCOPE_INSTALL,
    NATIVE_MCP_ENTRY_EDITED,
    NATIVE_MCP_OWNERSHIP_UNRECORDED,
    NATIVE_PLUGIN_CACHE_DIFFERS,
    NATIVE_PLUGIN_HASH_MISSING,
    NATIVE_PLUGIN_UPDATE_HELD,
    PACKAGE_FILE_NOT_REGULAR,
    POLICY_FETCH_FAILURE_BLOCKED,
    REMOTE_DEPENDENCY_UNPINNED,
    RENDERING_CHANGED,
    REPLACEMENT_RULES_PARTIAL_INSTALL,
    REPLACEMENT_SOURCES_UNRECORDED,
    REPLAY_CACHE_CONTENT_STALE,
    REPLAY_CACHE_MISSING,
    REPLAY_CACHE_STALE,
    REPOSITORY_NOT_FOUND,
    REQUIRED_PACKAGE_UNLOCKED,
    ROOT_CONTEXT_COMPILE,
    RUN_DEPENDENCY_DENIED,
    SEALED_IMAGE_CHANGED,
    SECURITY_FINDINGS_REVIEW,
    SHARED_MCP_CONFIG_UNUSABLE,
    SHARED_MCP_ENTRY_MISSING,
    SKILL_PATH_MIGRATION_CONFLICT,
    SKILL_PATH_MIGRATION_LEGACY,
    UNMANAGED_FILE_TRACK,
    USER_PACKAGE_COPIES_STALE,
    USER_PACKAGE_MATERIALIZATION_MISSING,
    USER_POLICY_SOURCE_UNSET,
    USER_ROOT_CONTEXT_COMPILE,
    USER_ROOT_CONTEXT_DECLARE,
    WITHHELD_HOOK_ENTRY_UNRECORDED,
    WITHHELD_HOOK_FILE_UNRECORDED,
    WITHHELD_HOOK_PATHS_UNCHECKED,
    claude_native_switch_loose_hooks,
)

__all__ = [
    "DRIFT_KIND_REMEDIATION",
    "Remediation",
    "catalog",
    "either",
    "either_sentence",
]
