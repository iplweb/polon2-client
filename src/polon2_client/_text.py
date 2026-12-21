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
    # Cut early so that a huge body (up to the response size limit) is not
    # cleaned character by character only to be thrown away. Collapsing
    # whitespace can shorten the text, hence the margin.
    cut = len(value) > limit * 4
    value = value[: limit * 4]
    value = "".join(
        " " if unicodedata.category(ch) in _UNSAFE_CATEGORIES else ch for ch in value
    )
    value = " ".join(value.split())
    if cut or len(value) > limit:
        value = value[: max(limit - len(ELLIPSIS), 0)].rstrip() + ELLIPSIS
    return value
