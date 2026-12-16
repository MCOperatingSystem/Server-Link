# SPDX-License-Identifier: GPL-3.0-or-later
"""The background service, staying on with nobody logged in, and the firewall."""

import os
import shutil
import subprocess

UNIT = "server-link.service"


def _run(*cmd, timeout=30):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(cmd, 1, "", str(e))


def running():
    return _run("systemctl", "--user", "is-active", UNIT).stdout.strip() in ("active", "activating")


def start():
    """Switches the service on; restarts it when it's still an older Server Link (after an update)."""
    from .. import paths, store
    if os.environ.get("SERVER_LINK_VM"):
        return  # (a VM's own window: its service is run by this computer's)
    _run("systemctl", "--user", "enable", "--now", UNIT)
    info = store.load(os.path.join(paths.state(), "service.json"), {})
    if running() and info.get("version") != paths.version():
        restart()


def restart():
    _run("systemctl", "--user", "restart", UNIT)


def linger():
    return os.path.exists(f"/var/lib/systemd/linger/{os.environ.get('USER') or ''}")


def set_linger(on):
    """Keeps the service (and Minecraft servers) running after a restart with nobody logged
    in. Normally allowed without a password for one's own account."""
    return _run("loginctl", "enable-linger" if on else "disable-linger").returncode == 0


def firewall_blocks():
    """True when firewalld runs and doesn't let Server Link through."""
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
