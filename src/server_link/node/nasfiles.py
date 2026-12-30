# SPDX-License-Identifier: GPL-3.0-or-later
"""The NAS as a place for files: every member (computers that aren't a NAS, and phones) can look
at what's in the shared folder, download it, drop files in and delete them.

A NAS computer answers (only to the network's members, over the usual encrypted connections):
  GET  /nas/list?path=DIR      {"path", "entries": [{"name", "dir", "size", "time"}]}
  GET  /nas/file?path=FILE     the file
  PUT  /nas/file?path=FILE     a new file (Content-Length long); a file there already is replaced
  POST /nas/delete {"path"}    a file or a folder goes (the other NAS computers follow)
  POST /nas/mkdir  {"path"}
The other NAS computers get every change by themselves (the Mirror folder keeps them the same)."""

import os
import shutil
import time
import urllib.parse

from . import nas, peers

HIDDEN = (".server-link",)  # (the mirror's own files: its manifest, deleted files, half-sent files)


class NasError(Exception):
    pass


def clean(rel):
    """A path inside the shared folder ("" is the folder itself), or NasError for one that leaves it."""
    parts = [p for p in str(rel or "").replace("\\", "/").split("/") if p not in ("", ".")]
    if any(p == ".." or p.startswith(HIDDEN) for p in parts):
        raise NasError("That isn't in the NAS.")
    return "/".join(parts)


def local_path(rel):
    return os.path.join(nas.folder(), *clean(rel).split("/")) if clean(rel) else nas.folder()


def list_local(rel=""):
    base = local_path(rel)
    if not os.path.isdir(base):
        raise NasError("That folder isn't there (any more).")
    out = []
    with os.scandir(base) as it:
        for e in it:
            if e.name.startswith(HIDDEN) or e.name.endswith(".part"):
                continue
            try:
                st = e.stat()
            except OSError:
                continue
            out.append({"name": e.name, "dir": e.is_dir(), "size": 0 if e.is_dir() else st.st_size, "time": st.st_mtime})
    out.sort(key=lambda x: (not x["dir"], x["name"].lower()))
    return {"path": clean(rel), "entries": out}


def delete_local(rel):
    p = local_path(rel)
    if not clean(rel):
        raise NasError("The NAS folder itself can't be deleted.")
    if os.path.isdir(p):
        shutil.rmtree(p)
    elif os.path.exists(p):
        os.remove(p)


def mkdir_local(rel):
    if not clean(rel):
        raise NasError("Give the folder a name.")
    os.makedirs(local_path(rel), exist_ok=True)


def write_local(rel, stream, size):
    """Writes SIZE bytes from STREAM into the shared folder (half-written files never show)."""
    if not clean(rel):
        raise NasError("Give the file a name.")
    write_file(local_path(rel), stream, size)


def write_file(dest, stream, size):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"  # (the mirror leaves .part files alone)
    left = size
    try:
        with open(tmp, "wb") as f:
            while left > 0:
                block = stream.read(min(left, 1 << 20))
                if not block:
                    raise NasError("The file didn't arrive whole. Try again.")
                f.write(block)
                left -= len(block)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def send_file(h, p):
    size = os.path.getsize(p)
    h.send_response(200)
    h.send_header("Content-Type", "application/octet-stream")
    h.send_header("Content-Length", str(size))
    h.end_headers()
    with open(p, "rb") as f:
        left = size  # (exactly as much as it said, also when the file grows meanwhile)
        while left > 0:
            block = f.read(min(1 << 20, left))
            if not block:
                h.close_connection = True
                raise ConnectionError("the file got shorter")
            h.wfile.write(block)
            left -= len(block)


def save_stream(r, dest, progress=None):
    """Writes an answer's body as the file DEST (a half one never shows)."""
    tmp = dest + ".partial"
    want = int(r.headers.get("Content-Length") or -1)
    done = 0
    try:
        with open(tmp, "wb") as f:
            while block := r.read(1 << 20):
                f.write(block)
                done += len(block)
                if progress:
                    progress(done)
        if want >= 0 and done != want:
            raise NasError("The file didn't arrive whole. Try again.")
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


# ---------------------------------------------------------------------- the NAS computer's side

def serve(h, method, path):
    """Answers /nas/... on a NAS computer (daemon.Handler h)."""
    from .daemon import _drain, _send_json
    if not nas.here_on() or not nas.on_for_network():
        _drain(h)
        return h.error(409, "That computer isn't a NAS (any more).")
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(h.path).query)
    rel = (q.get("path") or [""])[0]
    try:
        if path == "/nas/list" and method == "GET":
            return _send_json(h, 200, list_local(rel))
        if path == "/nas/file" and method == "GET":
            p = local_path(rel)
            if not clean(rel) or not os.path.isfile(p):
                return h.error(404, "That file isn't there (any more).")
            return send_file(h, p)
        if path == "/nas/file" and method == "PUT":
            n = int(h.headers.get("Content-Length") or -1)
            if n < 0:
                return h.error(411, "The file's size is missing.")
            h._drained = True
            write_local(rel, h.rfile, n)
            return _send_json(h, 200, {"ok": True})
        if path in ("/nas/delete", "/nas/mkdir") and method == "POST":
            rel = str(h.read_json().get("path") or "")
            (delete_local if path == "/nas/delete" else mkdir_local)(rel)
            return _send_json(h, 200, {"ok": True})
    except NasError as e:
        _drain(h)
        return h.error(400, str(e))
    except OSError as e:
        _drain(h)
        return h.error(500, f"The NAS couldn't do that: {e.strerror or e}")
    _drain(h)
    return h.error(404, "Not here.")


# ---------------------------------------------------------------------- everyone's side

def sources():
    """The NAS computers to use, this computer first when it's one, then the others that are on."""
    from . import state
    out = []
    if nas.here_on() and nas.on_for_network():
        out.append(None)  # (None: this computer's own folder)
    found = peers.found(max_age=600)
    me = state.identity()["device"]
    out += [d for d, on in nas.taking_part().items() if on and d != me and d in found]
    return out


def _remote(fn):
    last = None
    for d in sources():
        try:
            return fn(d)
        except peers.PeerError as e:
            last = e
    if last:
        raise NasError(str(last))
    raise NasError("No NAS computer is on right now. Turn one on (or make a computer a NAS in the Network tab).")


def listing(rel=""):
    if not nas.on_for_network():
        raise NasError("The NAS is off for this network.")
    return _remote(lambda d: list_local(rel) if d is None else
                   peers.call(d, "GET", "/nas/list?" + urllib.parse.urlencode({"path": clean(rel)})))


def download(rel, dest, progress=None):
    """Saves the NAS file REL as DEST."""
    def one(d):
        if d is None:
            shutil.copyfile(local_path(rel), dest)
            return dest
        conn, r = peers.open_request(d, "GET", "/nas/file?" + urllib.parse.urlencode({"path": clean(rel)}), timeout=30, bulk=True)
        try:
            if r.status >= 400:
                raise peers.PeerError(peers._error_text(r.read(), "The NAS said no."))
            save_stream(r, dest, progress)
            return dest
        finally:
            conn.close()
    return _remote(one)


def upload(src, rel):
    """Puts the file SRC into the NAS as REL."""
    size = os.path.getsize(src)

    def one(d):
        with open(src, "rb") as f:
            if d is None:
                write_local(rel, f, size)
                return True
            conn, r = peers.open_request(d, "PUT", "/nas/file?" + urllib.parse.urlencode({"path": clean(rel)}),
                                         body=f, headers={"Content-Length": str(size)}, timeout=60, bulk=True)
            try:
                raw = r.read()
                if r.status >= 400:
                    raise peers.PeerError(peers._error_text(raw, "The NAS said no."))
                return True
            finally:
                conn.close()
    return _remote(one)


def delete(rel):
    return _remote(lambda d: delete_local(rel) if d is None else peers.call(d, "POST", "/nas/delete", {"path": clean(rel)}))


def mkdir(rel):
    return _remote(lambda d: mkdir_local(rel) if d is None else peers.call(d, "POST", "/nas/mkdir", {"path": clean(rel)}))


def nice_size(n):
    for unit, k in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if n >= k:
            return f"{n / k:.1f} {unit}"
    return f"{n} bytes"


def when(t):
    return time.strftime("%d %b %Y %H:%M", time.localtime(t))


