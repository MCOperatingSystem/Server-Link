# SPDX-License-Identifier: GPL-3.0-or-later
"""Where Server Link keeps things (all in the home folder of whoever runs it)."""

import os


def _xdg(var, default):
    return os.environ.get(var) or os.path.expanduser(default)


def config():
    return os.path.join(_xdg("XDG_CONFIG_HOME", "~/.config"), "server-link")


def server_config():
    return os.path.join(_xdg("XDG_CONFIG_HOME", "~/.config"), "server-link-server")


def state():
    return os.path.join(_xdg("XDG_STATE_HOME", "~/.local/state"), "server-link")


def server_state():
    return os.path.join(_xdg("XDG_STATE_HOME", "~/.local/state"), "server-link-server")


def version():
    for p in ("/usr/share/server-link/version", "/usr/share/server-link-server/version",
              os.path.join(os.path.dirname(__file__), "..", "..", "VERSION")):
        try:
            with open(p) as f:
                return f.read().strip() or "dev"
        except OSError:
            pass
    return "dev"
