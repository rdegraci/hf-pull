"""FileFilter: optional include patterns that limit a model to some Hub files."""

from __future__ import annotations

import re
from fnmatch import fnmatchcase
from typing import Any, Iterable, Mapping, Sequence, TypeVar

T = TypeVar("T")

_SEPARATORS = re.compile(r"[,\s]+")
_GLOB_CHARS = frozenset("*?[")


def parse_include(text: str | Iterable[str] | None) -> tuple[str, ...]:
    """Split operator input into include patterns.

    Accepts a comma/whitespace separated string or an iterable of strings.
    Empty input means "the whole repository". Duplicates are dropped and
    order is kept.
    """
    if text is None:
        return ()
    if isinstance(text, str):
        parts: Iterable[str] = _SEPARATORS.split(text)
    else:
        parts = (piece for item in text for piece in _SEPARATORS.split(str(item)))
    seen: list[str] = []
    for part in parts:
        pattern = part.strip()
        if pattern and pattern not in seen:
            seen.append(pattern)
    return tuple(seen)


def _glob_for(pattern: str) -> str:
    # A plain word such as ``Q8_0`` matches any path that contains it.
    if _GLOB_CHARS.isdisjoint(pattern):
        return f"*{pattern}*"
    return pattern


def path_matches(path: str, patterns: Sequence[str]) -> bool:
    """Return True when ``path`` is selected by ``patterns`` (case-insensitive).

    No patterns selects every path. ``*`` also matches ``/`` so ``*Q8_0*``
    selects both ``m-Q8_0.gguf`` and ``Q8_0/m-00001-of-00002.gguf``.
    """
    if not patterns:
        return True
    lowered = str(path).lower()
    return any(fnmatchcase(lowered, _glob_for(p).lower()) for p in patterns)


def select_files(files: Iterable[T], patterns: Sequence[str]) -> list[T]:
    """Keep inventory entries (RepoFile or mapping) whose path matches."""
    return [item for item in files if path_matches(_path_of(item), patterns)]


def _path_of(item: Any) -> str:
    if isinstance(item, Mapping):
        return str(item.get("path", ""))
    return str(getattr(item, "path", ""))
