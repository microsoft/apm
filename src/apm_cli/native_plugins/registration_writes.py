"""What one native plugin registration run wrote, per plugin (#6706).

The install summary counts a native plugin as installed only when this run
wrote something for it. Every writer of the registration reports here, and
the ``claude_plugins`` phase reads the answer after the last write:

- its root: deployed bytes, or a permission repair on unchanged bytes;
- the catalog, attributed by the plugin names it gained or lost (a byte
  repair that keeps every name concerns them all);
- a settings entry naming the plugin, or the marketplace binding (all);
- Claude's marketplace registry entry, a legacy registration moved (all);
- the lock's ``native_declared`` stamp of its row.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field


@dataclass
class RegistrationWrites:
    """Plugin names this run wrote for, among the plugins it declared."""

    keys: dict[str, str] = field(default_factory=dict)
    """``{plugin name: lock key}`` of every plugin this run declares."""
    written: set[str] = field(default_factory=set)

    def declare(self, keys: dict[str, str]) -> None:
        self.keys.update(keys)

    def plugin(self, name: str) -> None:
        self.written.add(name)

    def every(self) -> None:
        self.written.update(self.keys)

    def catalog(self, before: frozenset[str], after: Iterable[str]) -> None:
        """The catalog changed from listing *before* to listing *after*."""
        gained_or_lost = before.symmetric_difference(after)
        if gained_or_lost:
            self.written.update(gained_or_lost)
        else:
            self.every()

    def settings(self, entries: Iterable[str]) -> None:
        """Settings entries this run added or removed (``SettingsChange``)."""
        from apm_cli.native_plugins.settings import entry_plugin

        for entry in entries:
            plugin = entry_plugin(entry)
            if plugin is not None:
                self.written.add(plugin)
            else:
                self.every()

    def wrote_for(self, key: str) -> bool | None:
        """Whether this run wrote for lock *key*; ``None`` when it did not declare it."""
        names = [name for name, owner in self.keys.items() if owner == key]
        if not names:
            return None
        return any(name in self.written for name in names)
