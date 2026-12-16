# SPDX-License-Identifier: GPL-3.0-or-later
"""Small JSON files, written so a crash never leaves half a file."""

import json
import os


def load(path, default=None):
    try:
        with open(path) as f:
            data = json.load(f)
        return data if default is None or isinstance(data, type(default)) else default
    except (OSError, ValueError):
        return default


def save(path, data, private=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if private else 0o644)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def mtime(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return 0


def save_text(path, text, private=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if private else 0o644)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)
