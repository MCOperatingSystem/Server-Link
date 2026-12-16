# SPDX-License-Identifier: GPL-3.0-or-later
"""The background service, staying on with nobody logged in, and the firewall."""

import os
import shutil
import subprocess
import sys
import time

UNIT = "server-link.service"
WINDOWS = sys.platform == "win32"


def _service_info():
    from .. import paths, store
    return store.load(os.path.join(paths.state(), "service.json"), {})


def _pid_alive(pid):
    """(Windows) is that program still running?"""
    import ctypes
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, int(pid))  # (PROCESS_QUERY_LIMITED_INFORMATION)
    if not h:
        return False
    code = ctypes.c_ulong()
    ok = k.GetExitCodeProcess(h, ctypes.byref(code))
    k.CloseHandle(h)
    return bool(ok) and code.value == 259  # (STILL_ACTIVE)


def _win_running():
    pid = _service_info().get("pid")
    try:
        return bool(pid) and _pid_alive(pid)
    except (OSError, ValueError, AttributeError):
        return False


def _win_start():
    from .. import osdep
    subprocess.Popen(osdep.command("--daemon"), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, creationflags=0x08000000 | 0x00000008)  # (no window, detached)
    for _ in range(30):
        time.sleep(0.2)
        if _win_running():
            return


def _win_stop():
    pid = _service_info().get("pid")
    if pid and _win_running():
        _run("taskkill", "/PID", str(pid), "/F")
        for _ in range(25):
            if not _win_running():
                break
            time.sleep(0.2)


def _run(*cmd, timeout=30):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(cmd, 1, "", str(e))


def running():
    if WINDOWS:
        return _win_running()
    return _run("systemctl", "--user", "is-active", UNIT).stdout.strip() in ("active", "activating")


def start():
    """Switches the service on; restarts it when it's still an older Server Link (after an update)."""
    from .. import paths, store
    if os.environ.get("SERVER_LINK_VM"):
        return  # (a VM's own window: its service is run by this computer's)
    if WINDOWS:
        if not _win_running():
            _win_start()
    else:
        _run("systemctl", "--user", "enable", "--now", UNIT)
    info = store.load(os.path.join(paths.state(), "service.json"), {})
    if running() and info.get("version") != paths.version():
        restart()


def restart():
    if WINDOWS:
        _win_stop()
        _win_start()
        return
    _run("systemctl", "--user", "restart", UNIT)


def linger():
    if WINDOWS:
        return True  # (it starts with Windows: the installer puts it in Startup)
    return os.path.exists(f"/var/lib/systemd/linger/{os.environ.get('USER') or ''}")


def set_linger(on):
    """Keeps the service (and Minecraft servers) running after a restart with nobody logged
    in. Normally allowed without a password for one's own account."""
    if WINDOWS:
        return True
    return _run("loginctl", "enable-linger" if on else "disable-linger").returncode == 0


def firewall_blocks():
    """True when firewalld runs and doesn't let Server Link through. (On Windows the installer
    lets it through the firewall.)"""
    if not shutil.which("firewall-cmd"):
        return False
    if _run("firewall-cmd", "--state", timeout=10).stdout.strip() != "running":
        return False
    r = _run("firewall-cmd", "--query-service=server-link", timeout=10)
    if r.returncode == 0:
        return False
    for p in _run("firewall-cmd", "--list-ports", timeout=10).stdout.split():
        rng, _, proto = p.partition("/")
        lo, _, hi = rng.partition("-")
        try:
            if proto == "tcp" and int(lo) <= 47820 <= int(hi or lo):
                return False
        except ValueError:
            pass
    return r.stdout.strip() == "no" or "INVALID_SERVICE" in r.stderr


def open_firewall():
    return _run("pkexec", "/usr/lib/server-link/open-firewall", timeout=300).returncode == 0
