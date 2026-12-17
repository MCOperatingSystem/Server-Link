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


_blocks = (0.0, False)


def firewall_blocks():
    """True when a firewall is on that may not let Server Link through (then the app offers
    "Let Server Link through the firewall"). Asked again at most once a minute."""
    global _blocks
    if time.time() - _blocks[0] < 60:
        return _blocks[1]
    try:
        r = _win_firewall_blocks() if WINDOWS else _linux_firewall_blocks()
    except (OSError, subprocess.SubprocessError, ValueError):
        r = False
    _blocks = (time.time(), r)
    return r


def firewall_blocks_known():
    """The last answer of firewall_blocks(), without asking (for the window, which asks in
    the background)."""
    return _blocks[1]


def _linux_firewall_blocks():
    if shutil.which("firewall-cmd") and _run("firewall-cmd", "--state", timeout=10).stdout.strip() == "running":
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
    # ufw, or plain nftables/iptables (like Arch's own /etc/nftables.conf, which drops
    # everything coming in): their rules can't be read without root, so it goes by whether
    # server-link-firewall.service (which lets it through) ran since they started.
    on = [u for u in ("ufw", "nftables", "iptables", "ip6tables")
          if _run("systemctl", "is-active", f"{u}.service", timeout=10).stdout.strip() == "active"]
    if not on:
        return False
    return _run("systemctl", "is-active", "server-link-firewall.service", timeout=10).stdout.strip() != "active"


def _win_programs():
    folder = os.path.dirname(sys.executable)
    return [os.path.join(folder, n) for n in ("Server Link.exe", "server-link.exe")]


def _win_firewall_blocks():
    """Windows: a "block" rule for Server Link (made when someone pressed Cancel on Windows'
    own "allow access?" question) wins over the installer's "allow" rule."""
    from .. import osdep
    if not getattr(sys, "frozen", False):
        return False
    progs = ",".join("'" + p.replace("'", "''") + "'" for p in _win_programs())
    r = osdep._powershell(
        f"$p = @({progs}); $rules = Get-NetFirewallApplicationFilter | Where-Object {{ $p -contains $_.Program }} | "
        "Get-NetFirewallRule | Where-Object { $_.Enabled -eq 'True' -and $_.Direction -eq 'Inbound' }; "
        "if (($rules | Where-Object { $_.Action -eq 'Block' }) -or -not ($rules | Where-Object { $_.Action -eq 'Allow' })) "
        "{ 'blocked' } else { 'ok' }", timeout=30)
    return r.stdout.strip() == "blocked"


def _win_open_firewall():
    """Removes every firewall rule for Server Link's programs (Windows' own "block" ones too)
    and lets them in from the home network, after Windows' administrator question."""
    import base64
    lines = []
    for prog in _win_programs():
        q = prog.replace("'", "''")
        lines.append(f"Get-NetFirewallApplicationFilter | Where-Object {{ $_.Program -eq '{q}' }} | "
                     "Get-NetFirewallRule | Remove-NetFirewallRule")
        lines.append(f"New-NetFirewallRule -DisplayName 'Server Link' -Direction Inbound -Action Allow "
                     f"-Program '{q}' -Profile Any -RemoteAddress LocalSubnet,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,169.254.0.0/16,fe80::/10,fc00::/7 | Out-Null")
    inner = base64.b64encode("\r\n".join(lines).encode("utf-16-le")).decode()
    r = _run("powershell", "-NoProfile", "-NonInteractive", "-Command",
             "Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList "
             f"'-NoProfile','-NonInteractive','-EncodedCommand','{inner}'", timeout=300)
    return r.returncode == 0


def open_firewall():
    global _blocks
    _blocks = (0.0, False)
    if WINDOWS:
        return _win_open_firewall()
    return _run("pkexec", "/usr/lib/server-link/open-firewall", timeout=300).returncode == 0

