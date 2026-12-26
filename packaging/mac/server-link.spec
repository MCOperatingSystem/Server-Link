# -*- mode: python -*-
# PyInstaller: Server Link for Mac. The Mac kit (MCOS-store/mac-kit) puts the .app around it.
# "Server Link" is the window and the background service, "server-link" the command line.
import glob
import os
from PyInstaller.utils.hooks import collect_submodules

root = os.path.abspath(os.path.join(SPECPATH, "..", ".."))
a = Analysis([os.path.join(root, "src", "server-link")], pathex=[os.path.join(root, "src")],
             hiddenimports=collect_submodules("server_link") + collect_submodules("zeroconf") + ["Quartz"],
             datas=[(os.path.join(root, "VERSION"), ".")],
             binaries=[(tool, "tools") for tool in glob.glob(os.path.join(root, "tools", "*"))],
             runtime_hooks=[], excludes=["dbus_next", "tkinter"], noarchive=False)
pyz = PYZ(a.pure)
utf8 = [("X utf8_mode=1", None, "OPTION")]
icon = "NONE"
gui = EXE(pyz, a.scripts, utf8, exclude_binaries=True, name="Server Link", console=False)
cli = EXE(pyz, a.scripts, utf8, exclude_binaries=True, name="server-link", console=True)
coll = COLLECT(gui, cli, a.binaries, a.datas, name="Server Link")
# what macOS says when it asks the person for each of these
mac_info = {
    "NSLocalNetworkUsageDescription": "Server Link finds and talks to the other computers in your home network.",
    "NSBonjourServices": ["_server-link._tcp"],
    "NSMicrophoneUsageDescription": "Only used where you plug the microphone into something in Server Link.",
    "NSCameraUsageDescription": "Only used where you plug the camera into something in Server Link.",
}
