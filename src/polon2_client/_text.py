"""Making text from server responses safe to show and to log."""

from __future__ import annotations

import unicodedata

#: Unicode categories replaced with a space: control characters (``Cc``:
#: newlines, tabs, ESC of terminal escape sequences, NUL…), format characters
#: (``Cf``: e.g. right-to-left overrides that reorder text on screen) and
#: line/paragraph separators (``Zl``, ``Zp``).
_UNSAFE_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})

ELLIPSIS = "…"


def clean_text(value, limit: int) -> str:
    """Server-supplied text made fit for an exception message or a log line.

    Control and format characters become spaces, runs of whitespace are
    collapsed to one space, and text longer than ``limit`` characters is cut
    and ends with an ellipsis (the result is at most ``limit`` characters).
    ``None`` gives an empty string; other non-strings are converted with
    ``str()``.
    """
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    value = "".join(
        " " if unicodedata.category(ch) in _UNSAFE_CATEGORIES else ch for ch in value
    )
    value = " ".join(value.split())
    if len(value) > limit:
        value = value[: max(limit - len(ELLIPSIS), 0)].rstrip() + ELLIPSIS
    return value
