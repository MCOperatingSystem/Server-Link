# SPDX-License-Identifier: GPL-3.0-or-later
"""Each paired server's files in the file manager's sidebar (Dolphin and GTK file
managers), and opening them."""

import os
import re
import shutil
import subprocess
from xml.sax.saxutils import escape


def url(port, kde=None):
    kde = _kde() if kde is None else kde
    return f"{'webdav' if kde else 'dav'}://127.0.0.1:{port}/"


def _kde():
    desktop = (os.environ.get("XDG_CURRENT_DESKTOP") or "").lower()
    return "kde" in desktop or (not desktop and shutil.which("dolphin") is not None)


def _xbel():
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"),
                        "user-places.xbel")


def _gtk():
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
                        "gtk-3.0", "bookmarks")


def _mark(sid):
    return f"server-link-{re.sub(r'[^A-Za-z0-9]', '', sid)}"


def add(sid, name, port):
    remove(sid, port)
    path = _xbel()
    if os.path.exists(path):
        with open(path) as f:
            text = f.read()
        entry = (f'  <bookmark href="{url(port, True)}">\n   <title>{escape(name)}</title>\n   <info>\n'
                 '    <metadata owner="http://freedesktop.org">\n'
                 '     <bookmark:icon name="network-server"/>\n    </metadata>\n'
                 f'    <metadata owner="http://www.kde.org">\n     <ID>{_mark(sid)}</ID>\n'
                 '    </metadata>\n   </info>\n  </bookmark>\n')
        if "</xbel>" in text:
            _write(path, text.replace("</xbel>", entry + "</xbel>", 1))
    gtk = _gtk()
    if os.path.isdir(os.path.dirname(gtk)) or not _kde():
        lines = _lines(gtk)
        lines.append(f"{url(port, False)} {name}")
        os.makedirs(os.path.dirname(gtk), exist_ok=True)
        _write(gtk, "\n".join(lines) + "\n")


def remove(sid, port=None):
    path = _xbel()
    if os.path.exists(path):
        with open(path) as f:
            text = f.read()
        new = re.sub(r"[ \t]*<bookmark [^>]*>(?:(?!</bookmark>).)*?<ID>" + re.escape(_mark(sid))
                     + r"</ID>.*?</bookmark>\n?", "", text, flags=re.S)
        if new != text:
            _write(path, new)
    if port:
        gtk = _gtk()
        lines = _lines(gtk)
        keep = [ln for ln in lines if not ln.startswith(url(port, False))]
        if keep != lines:
            _write(gtk, "\n".join(keep) + ("\n" if keep else ""))


def _lines(path):
    try:
        with open(path) as f:
            return [ln.rstrip("\n") for ln in f if ln.strip()]
    except OSError:
        return []


def _write(path, text):
    with open(path + ".tmp", "w") as f:
        f.write(text)
    os.replace(path + ".tmp", path)


def open_files(port):
    """Opens the server's shared folders in the file manager."""
    for app, kde in (("dolphin", True), ("nautilus", False), ("nemo", False), ("thunar", False)):
        exe = shutil.which(app)
        if exe and (kde == _kde() or app != "dolphin"):
            subprocess.Popen([exe, url(port, kde)], start_new_session=True)
            return True
    exe = shutil.which("xdg-open")
    if exe:
        subprocess.Popen([exe, url(port)], start_new_session=True)
        return True
    return False

