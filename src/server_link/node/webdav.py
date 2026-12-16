# SPDX-License-Identifier: GPL-3.0-or-later
"""The shared folders as a WebDAV drive (what Dolphin, Nautilus and Windows can open as a
network folder). The top level lists the shared folders by name; nothing outside them
can be reached (also not through links that point out of them)."""

import email.utils
import mimetypes
import os
import shutil
import tempfile
import urllib.parse
import uuid
from xml.sax.saxutils import escape

CHUNK = 1 << 20


class DavError(Exception):
    def __init__(self, code, text=""):
        super().__init__(text)
        self.code = code
        self.text = text


def _http_date(ts):
    return email.utils.formatdate(ts, usegmt=True)


class Drive:
    """shares: {name: folder or {"path", "writable", "quota": (folder, bytes)}}. prefix: how
    the caller's URLs start ("/files/", or "/" through the caller's own forwarder)."""

    def __init__(self, shares):
        self.shares, self.writable, self.quota = {}, {}, {}
        for n, p in shares.items():
            if isinstance(p, str):
                p = {"path": p, "writable": True}
            self.shares[n] = os.path.realpath(os.path.expanduser(p["path"]))
            self.writable[n] = bool(p.get("writable", True))
            if p.get("quota"):
                self.quota[n] = p["quota"]

    def check_write(self, h, share, adding=0):
        if not self.writable.get(share):
            _drain(h)
            raise DavError(403, "You can only look at this folder, not change it.")
        q = self.quota.get(share)
        if q:
            root, limit = q
            if _size(root) + adding > limit:
                _drain(h)
                raise DavError(507, f"That computer doesn't take more than {limit / 1024 ** 3:.0f} GB of files. "
                                    "Ask them to make room (or raise their limit).")

    # ------------------------------------------------------------------ paths
    def split(self, rel):
        """URL path below the prefix -> (share name or None, folder of the share, real path or None)."""
        parts = [urllib.parse.unquote(p) for p in rel.split("/") if p not in ("", ".")]
        if any(p == ".." or "\0" in p for p in parts):
            raise DavError(403)
        if not parts:
            return None, None, None
        share = parts[0]
        base = self.shares.get(share)
        if base is None:
            raise DavError(404)
        target = os.path.realpath(os.path.join(base, *parts[1:]))
        if os.path.commonpath([base, target]) != base:
            raise DavError(403)
        return share, base, target

    # ------------------------------------------------------------------ the request
    def handle(self, h, method, rel, prefix):
        """Answers one request on handler h (http.server's). rel: the path below prefix."""
        try:
            fn = getattr(self, "do_" + method.upper(), None)
            if fn is None:
                raise DavError(405)
            fn(h, rel, prefix)
        except DavError as e:
            _drain(h)
            _send(h, e.code, (e.text or "").encode(), "text/plain; charset=utf-8")
        except FileNotFoundError:
            _drain(h)
            _send(h, 404, b"")
        except PermissionError:
            _drain(h)
            _send(h, 403, b"The server isn't allowed to touch that file.")
        except OSError as e:
            _drain(h)
            _send(h, 507 if e.errno == 28 else 500, str(e).encode())

    def do_OPTIONS(self, h, rel, prefix):
        h.send_response(200)
        h.send_header("Allow", "OPTIONS, GET, HEAD, PUT, DELETE, MKCOL, COPY, MOVE, PROPFIND, PROPPATCH, LOCK, UNLOCK")
        h.send_header("DAV", "1, 2")
        h.send_header("MS-Author-Via", "DAV")
        h.send_header("Content-Length", "0")
        h.end_headers()

    def do_PROPFIND(self, h, rel, prefix):
        _drain(h)
        depth = h.headers.get("Depth", "1")
        share, base, target = self.split(rel)
        entries = []
        here = prefix + "/".join(urllib.parse.quote(p) for p in rel.strip("/").split("/") if p)
        if share is None:
            entries.append(_entry(prefix, None, "Shared folders"))
            if depth != "0":
                for name, folder in sorted(self.shares.items()):
                    if os.path.isdir(folder):
                        entries.append(_entry(prefix + urllib.parse.quote(name) + "/", folder, name))
        else:
            if not os.path.exists(target):
                raise DavError(404)
            isdir = os.path.isdir(target)
            entries.append(_entry(here + ("/" if isdir and not here.endswith("/") else ""), target))
            if isdir and depth != "0":
                with os.scandir(target) as it:
                    for e in sorted(it, key=lambda e: e.name):
                        sub = os.path.realpath(e.path)
                        if os.path.commonpath([base, sub]) != base:
                            continue  # a link out of the shared folder: not shown
                        href = here.rstrip("/") + "/" + urllib.parse.quote(e.name)
                        entries.append(_entry(href + ("/" if os.path.isdir(sub) else ""), sub, e.name))
        body = ('<?xml version="1.0" encoding="utf-8"?>\n<D:multistatus xmlns:D="DAV:">'
                + "".join(entries) + "</D:multistatus>").encode()
        _send(h, 207, body, 'application/xml; charset="utf-8"')

    def do_PROPPATCH(self, h, rel, prefix):
        _drain(h)
        share, _base, target = self.split(rel)
        if share is None or not os.path.exists(target):
            raise DavError(404)
        href = prefix + rel.lstrip("/")
        body = ('<?xml version="1.0" encoding="utf-8"?>\n<D:multistatus xmlns:D="DAV:"><D:response>'
                f"<D:href>{escape(href)}</D:href><D:propstat><D:prop/>"
                "<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response></D:multistatus>").encode()
        _send(h, 207, body, 'application/xml; charset="utf-8"')

    def do_HEAD(self, h, rel, prefix):
        self.do_GET(h, rel, prefix, head=True)

    def do_GET(self, h, rel, prefix, head=False):
        share, _base, target = self.split(rel)
        if share is None or os.path.isdir(target):
            self._listing(h, rel, prefix, target, head)
            return
        st = os.stat(target)
        size = st.st_size
        start, end = 0, size - 1
        rng = h.headers.get("Range", "")
        partial = False
        if rng.startswith("bytes=") and "," not in rng and size:
            a, _, b = rng[6:].partition("-")
            try:
                if a:
                    start, end = int(a), min(int(b) if b else size - 1, size - 1)
                else:
                    start, end = max(0, size - int(b)), size - 1
                partial = start <= end
            except ValueError:
                partial = False
            if not partial:
                h.send_response(416)
                h.send_header("Content-Range", f"bytes */{size}")
                h.send_header("Content-Length", "0")
                h.end_headers()
                return
        h.send_response(206 if partial else 200)
        h.send_header("Content-Type", mimetypes.guess_type(target)[0] or "application/octet-stream")
        h.send_header("Content-Length", str(end - start + 1 if size else 0))
        h.send_header("Last-Modified", _http_date(st.st_mtime))
        h.send_header("ETag", f'"{st.st_ino:x}-{st.st_mtime_ns:x}-{size:x}"')
        h.send_header("Accept-Ranges", "bytes")
        if partial:
            h.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        h.end_headers()
        if head or not size:
            return
        with open(target, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                block = f.read(min(CHUNK, left))
                if not block:
                    break
                h.wfile.write(block)
                left -= len(block)

    def _listing(self, h, rel, prefix, target, head):
        if target is None:
            names = sorted(n + "/" for n, p in self.shares.items() if os.path.isdir(p))
        else:
            names = sorted(e.name + ("/" if e.is_dir() else "") for e in os.scandir(target))
        here = prefix + rel.lstrip("/")
        if not here.endswith("/"):
            here += "/"
        rows = "".join(f'<li><a href="{escape(here + urllib.parse.quote(n))}">{escape(n)}</a></li>' for n in names)
        body = f"<!DOCTYPE html><meta charset=utf-8><title>Shared folders</title><ul>{rows}</ul>".encode()
        _send(h, 200, b"" if head else body, "text/html; charset=utf-8", length=len(body))

    def do_PUT(self, h, rel, prefix):
        share, _base, target = self.split(rel)
        if share is None or target == self.shares[share]:
            _drain(h)
            raise DavError(405)
        if os.path.isdir(target):
            _drain(h)
            raise DavError(405)
        self.check_write(h, share, int(h.headers.get("Content-Length") or 0))
        folder = os.path.dirname(target)
        if not os.path.isdir(folder):
            _drain(h)
            raise DavError(409)
        existed = os.path.exists(target)
        h._drained = True  # (the body is read here)
        fd, tmp = tempfile.mkstemp(prefix=".server-link-", dir=folder)
        q = self.quota.get(share)
        room = q[1] - _size(q[0]) if q else None
        try:
            with os.fdopen(fd, "wb") as f:
                written = 0
                for block in _body(h):
                    written += len(block)
                    if room is not None and written > room:
                        raise DavError(507, "That computer's limit for received files was reached.")
                    f.write(block)
            if existed:
                shutil.copymode(target, tmp)
            else:
                os.chmod(tmp, 0o644 & ~_umask())
            os.replace(tmp, target)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        _send(h, 204 if existed else 201, b"")

    def do_DELETE(self, h, rel, prefix):
        _drain(h)
        share, _base, target = self.split(rel)
        if share is None or target == self.shares[share]:
            raise DavError(403, "A shared folder itself can't be deleted from here.")
        self.check_write(h, share)
        if os.path.isdir(target) and not os.path.islink(target):
            shutil.rmtree(target)
        else:
            os.remove(target)
        _send(h, 204, b"")

    def do_MKCOL(self, h, rel, prefix):
        _drain(h)
        share, _base, target = self.split(rel)
        if share is None or os.path.exists(target):
            raise DavError(405)
        self.check_write(h, share)
        os.makedirs(self.shares[share], exist_ok=True)
        if not os.path.isdir(os.path.dirname(target)):
            raise DavError(409)
        os.mkdir(target)
        _send(h, 201, b"")

    def _destination(self, h, prefix):
        dest = h.headers.get("Destination", "")
        path = urllib.parse.urlsplit(dest).path
        if not path.startswith(prefix.rstrip("/") + "/") and path != prefix.rstrip("/"):
            raise DavError(502, "That's not on this server.")
        return path[len(prefix.rstrip("/")):]

    def do_MOVE(self, h, rel, prefix):
        self._copy_move(h, rel, prefix, move=True)

    def do_COPY(self, h, rel, prefix):
        self._copy_move(h, rel, prefix, move=False)

    def _copy_move(self, h, rel, prefix, move):
        _drain(h)
        share, _base, src = self.split(rel)
        dshare, _dbase, dst = self.split(self._destination(h, prefix))
        if share is None or dshare is None or src == self.shares[share] or dst == self.shares[dshare]:
            raise DavError(403)
        if not os.path.exists(src):
            raise DavError(404)
        self.check_write(h, dshare, 0 if move and share == dshare else _size(src))
        if move:
            self.check_write(h, share)
        if src == dst:
            raise DavError(403)
        if os.path.isdir(src) and os.path.commonpath([src, dst]) == src:
            raise DavError(409, "A folder can't go inside itself.")
        if not os.path.isdir(os.path.dirname(dst)):
            raise DavError(409)
        existed = os.path.lexists(dst)
        if existed:
            if h.headers.get("Overwrite", "T").upper() == "F":
                raise DavError(412)
            if os.path.isdir(dst) and not os.path.islink(dst):
                shutil.rmtree(dst)
            else:
                os.remove(dst)
        if move:
            shutil.move(src, dst)
        elif os.path.isdir(src):
            shutil.copytree(src, dst, symlinks=True)
        else:
            shutil.copy2(src, dst)
        _send(h, 204 if existed else 201, b"")

    def do_LOCK(self, h, rel, prefix):
        # (no real locks: some file managers won't save without them)
        _drain(h)
        token = f"opaquelocktoken:{uuid.uuid4()}"
        body = ('<?xml version="1.0" encoding="utf-8"?>\n<D:prop xmlns:D="DAV:"><D:lockdiscovery>'
                "<D:activelock><D:locktype><D:write/></D:locktype><D:lockscope><D:exclusive/></D:lockscope>"
                f"<D:depth>0</D:depth><D:timeout>Second-3600</D:timeout><D:locktoken><D:href>{token}</D:href>"
                "</D:locktoken></D:activelock></D:lockdiscovery></D:prop>").encode()
        h.send_response(200)
        h.send_header("Lock-Token", f"<{token}>")
        h.send_header("Content-Type", 'application/xml; charset="utf-8"')
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)

    def do_UNLOCK(self, h, rel, prefix):
        _drain(h)
        _send(h, 204, b"")


def _size(path):
    total = 0
    if os.path.isfile(path):
        return os.path.getsize(path)
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def _umask():
    old = os.umask(0)
    os.umask(old)
    return old


def _entry(href, path, name=None):
    if path is None or os.path.isdir(path):
        st = os.stat(path) if path else None
        props = "<D:resourcetype><D:collection/></D:resourcetype>"
        ctype = ""
        length = ""
    else:
        st = os.stat(path)
        props = "<D:resourcetype/>"
        ctype = f"<D:getcontenttype>{escape(mimetypes.guess_type(path)[0] or 'application/octet-stream')}</D:getcontenttype>"
        length = f"<D:getcontentlength>{st.st_size}</D:getcontentlength>"
    name = name if name is not None else os.path.basename(path)
    extra = ""
    if st:
        extra = (f"<D:getlastmodified>{_http_date(st.st_mtime)}</D:getlastmodified>"
                 f"<D:creationdate>{email.utils.formatdate(st.st_mtime, usegmt=True)}</D:creationdate>"
                 f'<D:getetag>"{st.st_ino:x}-{st.st_mtime_ns:x}"</D:getetag>')
    return (f"<D:response><D:href>{escape(href)}</D:href><D:propstat><D:prop>"
            f"<D:displayname>{escape(name)}</D:displayname>{props}{length}{ctype}{extra}"
            "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>")


def _send(h, code, body, ctype=None, length=None):
    h.send_response(code)
    if ctype:
        h.send_header("Content-Type", ctype)
    h.send_header("Content-Length", str(len(body) if length is None else length))
    h.end_headers()
    if body:
        h.wfile.write(body)


def _body(h):
    """The request's body in pieces (Content-Length or chunked)."""
    if h.headers.get("Transfer-Encoding", "").lower() == "chunked":
        while True:
            line = h.rfile.readline(65537)
            size = int(line.split(b";")[0].strip() or b"0", 16)
            if size == 0:
                while h.rfile.readline(65537) not in (b"\r\n", b"\n", b""):
                    pass
                return
            left = size
            while left:
                block = h.rfile.read(min(CHUNK, left))
                if not block:
                    raise ConnectionError("cut off")
                left -= len(block)
                yield block
            h.rfile.readline(3)
        return
    left = int(h.headers.get("Content-Length") or 0)
    while left > 0:
        block = h.rfile.read(min(CHUNK, left))
        if not block:
            raise ConnectionError("cut off")
        left -= len(block)
        yield block


def _drain(h):
    """Reads away a body nobody wants, so the connection can be used again."""
    if getattr(h, "_drained", False):
        return
    h._drained = True
    try:
        for _ in _body(h):
            pass
    except (ConnectionError, ValueError, OSError):
        h.close_connection = True


body_reader = _body
