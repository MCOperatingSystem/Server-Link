# SPDX-License-Identifier: GPL-3.0-or-later
"""All the files of one's own devices (own.py says who that is): look, open, copy, put in, delete.

A path starts with a place ("Home", "Whole computer", "C:"; on a phone "Phone storage"); the empty path
lists the places. The same requests as the NAS's, signed like everything of a group:
  GET  /own/files/list?path=   GET, PUT /own/files/file?path=
  POST /own/files/delete, /own/files/mkdir {"path"}
Deleted files go to the trash. Server Link's own folder (its keys) stays closed."""

import os
import shutil
import subprocess
import urllib.parse

from .. import osdep, paths
from . import nasfiles, own, peers
from .nasfiles import NasError


def places():
    """{name: folder}"""
    out = {"Home": os.path.expanduser("~")}
    if osdep.WINDOWS:
        for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            if os.path.isdir(f"{c}:\\"):
                out[f"{c} drive"] = f"{c}:\\"
        return out
    for top in (f"/run/media/{os.environ.get('USER') or ''}", f"/media/{os.environ.get('USER') or ''}", "/Volumes"):
        if os.path.isdir(top) and not top.endswith("/"):
            try:
                out.update({osdep.safe_name(n): os.path.join(top, n) for n in sorted(os.listdir(top))})
            except OSError:
                pass
    out["Whole computer"] = "/"
    return out


def _parts(rel):
    parts = [p for p in str(rel or "").replace("\\", "/").split("/") if p not in ("", ".")]
    if ".." in parts or any("\0" in p for p in parts):
        raise NasError("That path can't be used.")
    return parts


def local_path(rel):
    """(the file or folder REL means here, is it a place itself?)"""
    parts = _parts(rel)
    if not parts:
        raise NasError("Open a folder first.")
    base = places().get(parts[0])
    if base is None:
        raise NasError("That place isn't there (any more).")
    p = os.path.join(base, *parts[1:])
    real, keep = os.path.realpath(p), os.path.realpath(paths.state_root())
    if real == keep or real.startswith(keep + os.sep):
        raise NasError("Server Link keeps its own keys there: that folder stays closed.")
    return p, len(parts) == 1


def list_here(rel=""):
    if not _parts(rel):
        return {"path": "", "entries": [{"name": n, "dir": True, "size": 0, "time": 0} for n in places()]}
    p, _ = local_path(rel)
    if not os.path.isdir(p):
        raise NasError("That folder isn't there (any more).")
    out = []
    with os.scandir(p) as it:
        for e in it:
            try:
                st, is_dir = e.stat(), e.is_dir()
            except OSError:  # (a link to nowhere)
                continue
            out.append({"name": e.name, "dir": is_dir, "size": 0 if is_dir else st.st_size, "time": st.st_mtime})
    out.sort(key=lambda x: (not x["dir"], x["name"].startswith("."), x["name"].lower()))
    return {"path": "/".join(_parts(rel)), "entries": out}


def delete_here(rel):
    p, place = local_path(rel)
    if place:
        raise NasError("That can't be deleted.")
    keep = os.path.realpath(paths.state_root())
    if keep.startswith(os.path.realpath(p) + os.sep):
        raise NasError("Server Link's own files are in there, so it can't be deleted from here.")
    try:
        from PyQt6.QtCore import QFile, QStandardPaths
        # (without this folder Qt would move the file into the folder it runs in, and call that a success)
        os.makedirs(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation), exist_ok=True)
        ok = QFile.moveToTrash(p)
        ok = ok[0] if isinstance(ok, tuple) else ok
    except ImportError:  # (a server without a screen may not have it)
        ok = subprocess.run(["gio", "trash", "--", p], capture_output=True).returncode == 0 if shutil.which("gio") else False
    if not ok:
        raise NasError("It couldn't be put in the trash there, so nothing was deleted.")


def mkdir_here(rel):
    p, place = local_path(rel)
    if not place:
        os.makedirs(p, exist_ok=True)


def write_here(rel, stream, size):
    p, place = local_path(rel)
    if place or os.path.isdir(p):
        raise NasError("Give the file a name.")
    nasfiles.write_file(p, stream, size)


def serve(h, method, path):
    from .daemon import _drain, _send_json
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(h.path).query)
    rel = (q.get("path") or [""])[0]
    try:
        if path == "/own/files/list" and method == "GET":
            return _send_json(h, 200, list_here(rel))
        if path == "/own/files/file" and method == "GET":
            p, _ = local_path(rel)
            if not os.path.isfile(p):
                return h.error(404, "That file isn't there (any more).")
            return nasfiles.send_file(h, p)
        if path == "/own/files/file" and method == "PUT":
            n = int(h.headers.get("Content-Length") or -1)
            if n < 0:
                return h.error(411, "The file's size is missing.")
            h._drained = True
            write_here(rel, h.rfile, n)
            return _send_json(h, 200, {"ok": True})
        if path in ("/own/files/delete", "/own/files/mkdir") and method == "POST":
            rel = str(h.read_json().get("path") or "")
            (delete_here if path.endswith("delete") else mkdir_here)(rel)
            return _send_json(h, 200, {"ok": True})
    except NasError as e:
        _drain(h)
        return h.error(400, str(e))
    except PermissionError:
        _drain(h)
        return h.error(403, "That needs administrator rights on that computer.")
    except OSError as e:
        _drain(h)
        return h.error(500, f"That didn't work there: {e.strerror or e}")
    _drain(h)
    return h.error(404, "Not here.")


# ---------------------------------------------------------------------- the device looking

class Device:
    """Another own device's files, with the same functions as the NAS's (nasfiles.py)."""

    def __init__(self, device):
        self.device = device

    def _call(self, method, path, data=None):
        try:
            return own.call(self.device, method, path, data, timeout=20)
        except peers.PeerError as e:
            raise NasError(str(e)) from e

    @staticmethod
    def _q(rel):
        return "?" + urllib.parse.urlencode({"path": rel}, quote_via=urllib.parse.quote)

    def listing(self, rel=""):
        return self._call("GET", "/own/files/list" + self._q(rel))

    def delete(self, rel):
        return self._call("POST", "/own/files/delete", {"path": rel})

    def mkdir(self, rel):
        return self._call("POST", "/own/files/mkdir", {"path": rel})

    def _open(self, method, rel, body=None, headers=None):
        path = "/own/files/file" + self._q(rel)
        h = dict(own.headers(self.device, method, path), **(headers or {}))
        try:
            return peers.open_request(self.device, method, path, body=body, headers=h, timeout=60, bulk=True)
        except peers.PeerError as e:
            raise NasError(str(e)) from e

    def download(self, rel, dest, progress=None):
        conn, r = self._open("GET", rel)
        try:
            if r.status >= 400:
                raise NasError(peers._error_text(r.read(), "That device said no."))
            nasfiles.save_stream(r, dest, progress)
        finally:
            conn.close()
        return dest

    def upload(self, src, rel):
        with open(src, "rb") as f:
            conn, r = self._open("PUT", rel, body=f, headers={"Content-Length": str(os.path.getsize(src))})
            try:
                raw = r.read()
                if r.status >= 400:
                    raise NasError(peers._error_text(raw, "That device said no."))
            finally:
                conn.close()
        return True

