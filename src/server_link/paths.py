# SPDX-License-Identifier: GPL-3.0-or-later
"""Where Server Link keeps things (all in the home folder of whoever runs it)."""

import os
import sys

WINDOWS = sys.platform == "win32"

# the server package adds this file: the machine is a server (its admin decides for it)
SERVER_MARK = os.environ.get("SERVER_LINK_SERVER_MARK") or (
    os.path.join(os.environ.get("PROGRAMDATA") or "C:\\ProgramData", "Server Link", "server") if WINDOWS
    else "/usr/share/server-link/server")


def _xdg(var, default, windows):
    if os.environ.get(var):
        return os.environ[var]
    if WINDOWS:  # (%LOCALAPPDATA%\Server Link\config, …)
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local")
        return os.path.join(base, "Server Link", windows)
    return os.path.expanduser(default)


def config():
    return os.path.join(_xdg("XDG_CONFIG_HOME", "~/.config", "config"), "server-link")


def state():
    return os.path.join(_xdg("XDG_STATE_HOME", "~/.local/state", "state"), "server-link")


def data():
    return os.path.join(_xdg("XDG_DATA_HOME", "~/.local/share", "data"), "server-link")


def received():
    """Where files other machines send end up (a folder per sender)."""
    return os.path.join(os.path.expanduser("~"), "Server Link", "Received")


def is_server():
    return os.path.exists(SERVER_MARK)


def version():
    here = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else ""
    for p in ([os.path.join(here, "VERSION")] if here else []) + [
            "/usr/share/server-link/version", os.path.join(os.path.dirname(__file__), "..", "..", "VERSION")]:
        try:
            with open(p) as f:
                return f.read().strip() or "dev"
        except OSError:
            pass
    return "dev"
