# SPDX-License-Identifier: GPL-3.0-or-later
"""The home server's settings, paired devices and pairing code. The settings window and
the background service share these files (same user), so neither needs the other running."""

import os
import secrets
import socket
import time

from .. import paths, protocol, store


def settings_path():
    return os.path.join(paths.server_config(), "settings.json")


def devices_path():
    return os.path.join(paths.server_config(), "devices.json")


def pairing_path():
    return os.path.join(paths.server_state(), "pairing.json")


def status_path():
    return os.path.join(paths.server_state(), "status.json")


def cert_folder():
    return os.path.join(paths.server_config(), "tls")


def default_folder():
    return os.path.join(os.path.expanduser("~"), "Shared")


def nice_hostname():
    name = socket.gethostname().split(".")[0] or "Home server"
    return name[:1].upper() + name[1:]


def load():
    s = store.load(settings_path(), {})
    changed = False
    if not s.get("id"):
        s["id"] = secrets.token_hex(8)
        changed = True
    defaults = {"name": nice_hostname(), "ai": True, "minecraft": True, "files": True,
                "folders": [{"name": "Shared", "path": default_folder()}], "port": protocol.PORT}
    for k, v in defaults.items():
        if k not in s:
            s[k] = v
            changed = True
    if changed:
        save(s)
    return s


def save(s):
    store.save(settings_path(), s)


def folders(s):
    """{name: folder} of the shared folders (the default one is made when missing)."""
    out = {}
    for f in s.get("folders") or []:
        name, path = (f.get("name") or "").strip(), os.path.expanduser(f.get("path") or "")
        if not name or not path or "/" in name:
            continue
        if path == default_folder():
            os.makedirs(path, exist_ok=True)
        out[name] = path
    return out


def unique_folder_name(s, path):
    base = os.path.basename(os.path.normpath(path)) or "Folder"
    base = base.replace("/", "-")
    taken = {f.get("name") for f in s.get("folders") or []}
    name, n = base, 2
    while name in taken:
        name, n = f"{base} {n}", n + 1
    return name


# ---------------------------------------------------------------- devices

def devices():
    return store.load(devices_path(), {})


def add_device(name):
    """A newly paired device: returns its token (only its hash is kept)."""
    token = secrets.token_urlsafe(32)
    d = devices()
    d[secrets.token_hex(6)] = {"name": (name or "A computer")[:80], "token": protocol.token_hash(token),
                               "paired": time.time(), "seen": time.time()}
    store.save(devices_path(), d, private=True)
    return token


def device_for(token):
    if not token:
        return None, None
    h = protocol.token_hash(token)
    for did, dev in devices().items():
        if protocol.same(dev.get("token", ""), h):
            return did, dev
    return None, None


def remove_device(did):
    d = devices()
    if d.pop(did, None) is not None:
        store.save(devices_path(), d, private=True)


def touch_device(did):
    d = devices()
    if did in d and time.time() - d[did].get("seen", 0) > 300:
        d[did]["seen"] = time.time()
        store.save(devices_path(), d, private=True)


# ---------------------------------------------------------------- pairing code

def start_pairing():
    """A new code for the next device (replaces any older one)."""
    code = protocol.new_code()
    store.save(pairing_path(), {"code": code, "expires": time.time() + protocol.CODE_MINUTES * 60,
                                "tries": 0, "paired": None}, private=True)
    return code


def pairing():
    """The waiting code's record, or None when none is waiting."""
    p = store.load(pairing_path(), {})
    if not p.get("code") or p.get("paired") or time.time() > p.get("expires", 0):
        return None
    if p.get("tries", 0) >= protocol.CODE_TRIES:
        return None
    return p


def pairing_record():
    return store.load(pairing_path(), {})


def stop_pairing():
    try:
        os.remove(pairing_path())
    except OSError:
        pass


def pairing_failed():
    p = store.load(pairing_path(), {})
    if p:
        p["tries"] = p.get("tries", 0) + 1
        store.save(pairing_path(), p, private=True)


def pairing_done(device_name):
    p = store.load(pairing_path(), {})
    p["paired"] = device_name
    p["code"] = None
    store.save(pairing_path(), p, private=True)
