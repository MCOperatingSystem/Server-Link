# -*- mode: python -*-
# PyInstaller: Server Link for Windows, one folder with two programs sharing everything:
# "Server Link.exe" (the window and the background service, no console) and
# "server-link.exe" (the command line). Built by build.ps1.
import os
from PyInstaller.utils.hooks import collect_submodules

root = os.path.abspath(os.path.join(SPECPATH, "..", ".."))
a = Analysis([os.path.join(root, "src", "server-link")], pathex=[os.path.join(root, "src")],
             hiddenimports=collect_submodules("server_link") + collect_submodules("zeroconf"),
             # (copied into the work machines as they are)
             datas=[(os.path.join(root, "src", "server_link", "work", "*.py"), os.path.join("server_link", "work"))],
             excludes=["dbus_next", "tkinter"], noarchive=False)
pyz = PYZ(a.pure)
utf8 = [("X utf8_mode=1", None, "OPTION")]  # (files are UTF-8 like on Linux)
gui = EXE(pyz, a.scripts, utf8, exclude_binaries=True, name="Server Link", console=False,
          icon=os.environ.get("SERVER_LINK_ICON") or None)
cli = EXE(pyz, a.scripts, utf8, exclude_binaries=True, name="server-link", console=True)
coll = COLLECT(gui, cli, a.binaries, a.datas, name="Server Link")
