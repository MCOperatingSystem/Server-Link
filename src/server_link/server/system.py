# SPDX-License-Identifier: GPL-3.0-or-later
"""Switching the home server's service on and off, keeping it running with nobody
logged in, and the firewall (MC OS and Fedora have one switched on)."""

import os
import shutil
import subprocess

UNIT = "server-link-server.service"


def _run(*cmd, timeout=30):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(cmd, 1, "", str(e))


def sharing():
    return _run("systemctl", "--user", "is-active", UNIT).stdout.strip() in ("active", "activating")


def set_sharing(on):
    r = _run("systemctl", "--user", "enable" if on else "disable", "--now", UNIT)
    if on and r.returncode == 0:
        set_linger(True)
    if r.returncode != 0:
        raise RuntimeError("The sharing service didn't " + ("start" if on else "stop") + ": "
                           + (r.stderr.strip() or "unknown error"))


def restart():
    _run("systemctl", "--user", "restart", UNIT)


def linger():
    user = os.environ.get("USER") or ""
    return os.path.exists(f"/var/lib/systemd/linger/{user}")


def set_linger(on):
    """Keeps the sharing (and the Minecraft servers) running after a restart with nobody
    logged in. Normally allowed without a password for one's own account."""
    r = _run("loginctl", "enable-linger" if on else "disable-linger")
    return r.returncode == 0


def firewall_blocks():
    """True when firewalld runs and doesn't let Server Link through."""
    if not shutil.which("firewall-cmd"):
        return False
    if _run("firewall-cmd", "--state", timeout=10).stdout.strip() != "running":
        return False
    r = _run("firewall-cmd", "--query-service=server-link", timeout=10)
    if r.returncode == 0:
        return False
    # (a port range that already covers it, like Fedora Workstation's 1025-65535)
    ports = _run("firewall-cmd", "--list-ports", timeout=10).stdout.split()
    for p in ports:
        rng, _, proto = p.partition("/")
        lo, _, hi = rng.partition("-")
        try:
            if proto == "tcp" and int(lo) <= 47820 <= int(hi or lo):
                return False
        except ValueError:
            pass
    return r.stdout.strip() == "no" or "INVALID_SERVICE" in r.stderr


def open_firewall():
    r = _run("pkexec", "/usr/lib/server-link-server/open-firewall", timeout=300)
    return r.returncode == 0
