"""Harness-neutral native plugin activation: lock records, layout and settings."""

# Where Claude Code reads file-based managed settings, per OS (os, directory
# template): https://code.claude.com/docs/en/managed-settings. One table for
# the managed-policy reader (claude_managed_policy) and the reader inventory
# (lens.readers.records); kept here so neither adds an import to the other.
CLAUDE_MANAGED_ROOTS: tuple[tuple[str, str], ...] = (
    ("macos", "/Library/Application Support/ClaudeCode"),
    ("linux", "/etc/claude-code"),
    ("windows", "%ProgramFiles%/ClaudeCode"),
)
