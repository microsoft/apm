"""Render one command word that cmd.exe and PowerShell both read literally."""

import re

_WINDOWS_SPECIAL = frozenset(" \t\"&|^%$<>()!;,'`@{}")
# Expanded even inside double quotes: a backtick escape or "$name", "${", "$(" by
# PowerShell, "%name%" by cmd. The two shells share no escape for these.
_EXPANDED_IN_QUOTES = re.compile(r"`|\$[A-Za-z0-9_:{($?^]|%[^%]+%")


def windows_word_requires_placeholder(word: str) -> bool:
    """Whether cmd or PowerShell could change *word* even inside double quotes."""
    return _EXPANDED_IN_QUOTES.search(word) is not None


def windows_word(word: str) -> str:
    """Double-quote a word a shell would split or interpret; keep backslashes.

    A word no quoting keeps literal in both shells becomes a placeholder, so the
    printed command never reaches a different path.
    """
    if windows_word_requires_placeholder(word):
        return '"<path>"'
    if word and not _WINDOWS_SPECIAL.intersection(word):
        return word
    return '"' + word.replace('"', '""') + '"'
