"""Name the console window of a scheduled script (Windows).

A scheduled task that calls ``python.exe`` directly opens a console window
titled with the interpreter's path, which says nothing about what runs in
it.  The ``.cmd`` wrappers set a title of their own; the tasks registered
by the setup page do not.  Each scheduled script therefore names its own
window, unless a wrapper already gave it an ARCHILLES title.

Elsewhere, and without a console, this is a no-op that reports ``False``.
"""

from __future__ import annotations

import sys

#: Titles that start with this were set on purpose and are kept.
TITLE_PREFIX = "Archilles"


def choose_title(current: str, wanted: str) -> str | None:
    """The title to set, or ``None`` to keep the current one."""
    if current.strip().lower().startswith(TITLE_PREFIX.lower()):
        return None
    return wanted


def name_console_window(title: str) -> bool:
    """Set the console title unless a wrapper already named the window."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        buffer = ctypes.create_unicode_buffer(1024)
        if not kernel32.GetConsoleTitleW(buffer, len(buffer)):
            return False  # no console attached
        new_title = choose_title(buffer.value, title)
        if new_title is None:
            return False
        return bool(kernel32.SetConsoleTitleW(new_title))
    except (AttributeError, OSError):
        return False
