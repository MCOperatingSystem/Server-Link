# SPDX-License-Identifier: GPL-3.0-or-later
"""What differs between Linux, Windows and Mac: starting Server Link's own helpers,
notifications, the clipboard, running a command."""

import os
import shutil
import subprocess
import sys

WINDOWS = sys.platform == "win32"
LINUX = sys.platform.startswith("linux")
MAC = sys.platform == "darwin"
FROZEN = bool(getattr(sys, "frozen", False))  # (the Windows and Mac builds: one program, no Python next to it)


def entry():
    """The server-link script (when run from Python)."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for p in (os.path.join(here, "server-link"), "/usr/bin/server-link"):
        if os.path.exists(p):
            return p
    return "server-link"


def command(*args):
    """The command line that runs Server Link itself with these arguments."""
    if FROZEN:
        exe = sys.executable
        gui = os.path.join(os.path.dirname(exe), "Server Link.exe")
        if WINDOWS and os.path.exists(gui) and not (args and args[0] not in _QUIET):
            exe = gui  # (no console window for the background parts)
        elif MAC:
            exe = os.path.join(os.path.dirname(exe), "Server Link")  # (the app itself: macOS asks its questions for it)
        return [exe, *args]
    return [sys.executable, entry(), *args]


# what runs without a console window on Windows (everything but the command line)
_QUIET = {"--daemon", "--control-window", "--messenger", "--call-window", "--vm-window", "--machine-window", "--vm-screen", "--input-here", "--screencast"}


def hide_consoles():
    """Windows: programs Server Link starts (ffmpeg…) don't open console windows."""
    if not WINDOWS:
        return
    flag = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    original = subprocess.Popen.__init__

    def init(self, *a, **kw):
        if not kw.get("creationflags"):
            kw["creationflags"] = flag
        kw.pop("start_new_session", None)
        return original(self, *a, **kw)
    subprocess.Popen.__init__ = init


def bundled_tools():
    """Windows build: ffmpeg and friends come with it, in the tools folder next to it."""
    if FROZEN:
        tools = os.path.join(os.path.dirname(sys.executable), "tools")
        if os.path.isdir(tools) and tools not in os.environ.get("PATH", ""):
            os.environ["PATH"] = tools + os.pathsep + os.environ.get("PATH", "")


def _powershell(script, env=None, timeout=20):
    exe = shutil.which("powershell") or "powershell"
    return subprocess.run([exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
                          env=dict(os.environ, **(env or {})), capture_output=True, encoding="utf-8", errors="replace",
                          timeout=timeout)


_TOAST = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$x = $t.GetElementsByTagName('text')
$x.Item(0).AppendChild($t.CreateTextNode($env:SL_TITLE)) > $null
$x.Item(1).AppendChild($t.CreateTextNode($env:SL_TEXT)) > $null
$id = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($id).Show([Windows.UI.Notifications.ToastNotification]::new($t))
"""


def can_notify():
    return WINDOWS or MAC or bool(shutil.which("notify-send"))


def notify(title, text, app="Server Link", icon="network-server", wait=False):
    """A desktop notification. False when this computer can't show one."""
    try:
        if WINDOWS:
            env = {"SL_TITLE": title[:200], "SL_TEXT": text[:500]}
            if wait:
                return _powershell(_TOAST, env).returncode == 0
            subprocess.Popen([shutil.which("powershell") or "powershell", "-NoProfile", "-NonInteractive",
                              "-Command", _TOAST], env=dict(os.environ, **env),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        if MAC:
            argv = ["osascript", "-e", "on run a", "-e", "display notification (item 2 of a) with title (item 1 of a)",
                    "-e", "end run", title[:200], text[:1000]]
        elif shutil.which("notify-send"):
            argv = ["notify-send", f"--app-name={app}", f"--icon={icon}", title, text[:1000]]
        else:
            return False
        if wait:
            return subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10).returncode == 0
        subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def clipboard_tools():
    """(copy argv, paste argv) or None."""
    if WINDOWS:
        return "windows", "windows"
    if MAC:
        return ["pbcopy"], ["pbpaste"]
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy"):
        return ["wl-copy"], ["wl-paste", "-n"]
    if shutil.which("xclip"):
        return ["xclip", "-selection", "clipboard"], ["xclip", "-o", "-selection", "clipboard"]
    return None


def _utf8():
    """(Mac) pbcopy and pbpaste go by the language settings, which a background service doesn't have."""
    return dict(os.environ, LC_ALL="en_US.UTF-8") if MAC else None


def clipboard_set(text):
    tools = clipboard_tools()
    if not tools:
        raise RuntimeError("The clipboard needs wl-clipboard (Wayland) or xclip (X11).")
    if WINDOWS:
        r = _powershell("Set-Clipboard -Value $env:SL_CLIP", {"SL_CLIP": text})
        if r.returncode:
            raise RuntimeError("Couldn't put it on the clipboard.")
        return
    subprocess.run(tools[0], input=text.encode(), timeout=10, check=True, env=_utf8(),
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def clipboard_get():
    tools = clipboard_tools()
    if not tools:
        raise RuntimeError("The clipboard needs wl-clipboard (Wayland) or xclip (X11).")
    if WINDOWS:
        r = _powershell("[Console]::OutputEncoding = [Text.Encoding]::UTF8; Get-Clipboard -Raw")
        return (r.stdout or "").rstrip("\r\n")
    r = subprocess.run(tools[1], capture_output=True, timeout=10, env=_utf8())
    return r.stdout.decode(errors="replace") if r.returncode == 0 else ""


def shell(cmd, arg=None):
    """argv that runs a command line the way the person typed it (arg: one extra argument)."""
    if WINDOWS:
        line = cmd if arg is None else f'{cmd} "{arg.replace(chr(34), chr(39))}"'
        return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", line]
    if arg is None:
        return ["sh", "-c", cmd]
    return ["sh", "-c", cmd + ' "$1"', "sh", arg]


_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}


def safe_name(name, fallback="file"):
    """A file or folder name that works here (and on Windows): what comes from another
    machine may hold "/", or ":" and "?" that Windows refuses."""
    name = "".join("-" if c in '/\\:*?"<>|' or ord(c) < 32 else c for c in str(name or ""))
    name = name.strip().rstrip(". ")[:150].strip()
    if not name or name in (".", ".."):
        return fallback
    if name.split(".")[0].upper() in _RESERVED:
        name = "_" + name
    return name


def hold_lock(path, wait=5.0):
    """Holds a lock file for as long as this program runs: None when another program holds it
    (after waiting a little, as a restart's old program may still be going)."""
    import time
    os.makedirs(os.path.dirname(path), exist_ok=True)
    f = open(path, "a+")
    end = time.time() + wait
    while True:
        try:
            if WINDOWS:
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f
        except OSError:
            if time.time() >= end:
                f.close()
                return None
            time.sleep(0.25)


def total_ram_gb():
    """This computer's memory in GB (0 when it can't tell)."""
    try:
        if WINDOWS:
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = MemoryStatus()
            m.dwLength = ctypes.sizeof(m)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return m.ullTotalPhys / 1024 ** 3
        if MAC:
            return mac_memory()[0] / 1024 ** 3
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) / 1024 ** 2
    except (OSError, ValueError, AttributeError):
        pass
    return 0


def mac_memory():
    """(all, free) bytes of memory of this Mac. Free counts what macOS gives back when asked."""
    total = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    free = 0
    try:
        out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=10).stdout
        for line in out.splitlines():
            what, _, n = line.partition(":")
            if what in ("Pages free", "Pages inactive", "Pages speculative", "Pages purgeable"):
                free += int(n.strip(" .")) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return total, free


_ports = {}


def mac_ports():
    """{"en0": "Wi-Fi", "bridge0": "Thunderbolt Bridge"…}: what this Mac's network connections are."""
    import time
    if not _ports or time.monotonic() - _ports["at"] > 60:
        found, name = {}, ""
        try:
            out = subprocess.run(["networksetup", "-listallhardwareports"], capture_output=True, text=True,
                                 timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            out = ""
        for line in out.splitlines():
            key, _, value = line.partition(": ")
            if key == "Hardware Port":
                name = value.strip()
            elif key == "Device":
                found[value.strip()] = name
        _ports.update(at=time.monotonic(), found=found)
    return _ports["found"]
