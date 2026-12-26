# SPDX-License-Identifier: GPL-3.0-or-later
"""Small JSON files, written so a crash never leaves half a file."""

import json
import os
import threading
import time


def load(path, default=None):
    for _ in range(50):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            return data if default is None or isinstance(data, type(default)) else default
        except PermissionError:  # on Windows a file that's being replaced can't be read for a moment
            if os.name != "nt":
                break
            time.sleep(0.02)
        except (OSError, ValueError):
            break
    return default


def _replace(tmp, path):
    """os.replace; on Windows a file someone is reading for a moment can't be replaced: retry."""
    for i in range(50):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == 49:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise
            time.sleep(0.02)


def _tmp(path):
    return f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"


def save(path, data, private=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = _tmp(path)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if private else 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    _replace(tmp, path)


def mtime(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return 0


def save_text(path, text, private=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = _tmp(path)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if private else 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    _replace(tmp, path)
