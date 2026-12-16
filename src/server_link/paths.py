# SPDX-License-Identifier: GPL-3.0-or-later
"""Where Server Link keeps things (all in the home folder of whoever runs it)."""

import os

# the server package adds this file: the machine is a server (its admin decides for it)
SERVER_MARK = os.environ.get("SERVER_LINK_SERVER_MARK", "/usr/share/server-link/server")


def _xdg(var, default):
    return os.environ.get(var) or os.path.expanduser(default)


def config():
    return os.path.join(_xdg("XDG_CONFIG_HOME", "~/.config"), "server-link")


def state():
    return os.path.join(_xdg("XDG_STATE_HOME", "~/.local/state"), "server-link")


def data():
    return os.path.join(_xdg("XDG_DATA_HOME", "~/.local/share"), "server-link")


def received():
    """Where files other machines send end up (a folder per sender)."""
    return os.path.join(os.path.expanduser("~"), "Server Link", "Received")


def is_server():
    return os.path.exists(SERVER_MARK)


def version():
    for p in ("/usr/share/server-link/version",
              os.path.join(os.path.dirname(__file__), "..", "..", "VERSION")):
        try:
            with open(p) as f:
                return f.read().strip() or "dev"
        except OSError:
            pass
    return "dev"
