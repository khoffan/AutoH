"""Start AutoH when the user signs in to Windows (v2.2).

Uses the per-user Run key, the same value the installer's "Start with Windows"
checkbox writes, so either place can turn it on or off. Only the installed exe can
be registered: a dev run (python app/main.py) has no stable command to start.
"""
from __future__ import annotations

import os
import sys

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "AutoH"


def supported() -> bool:
    return bool(getattr(sys, "frozen", False))


def _command() -> str:
    return f'"{os.path.abspath(sys.executable)}"'


def is_enabled() -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, VALUE_NAME)
    except OSError:
        return False
    return bool(str(value).strip())


def set_enabled(enabled: bool) -> bool:
    """Returns True on success. Turning on needs the installed exe (see supported())."""
    import winreg

    if enabled and not supported():
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, _command())
            else:
                try:
                    winreg.DeleteValue(key, VALUE_NAME)
                except FileNotFoundError:
                    pass
    except OSError:
        return False
    return True
