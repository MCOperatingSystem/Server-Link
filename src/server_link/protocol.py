# SPDX-License-Identifier: GPL-3.0-or-later
"""What every machine agrees on: the port, the network name of the service, the network
code and the services a machine can share.

Joining: the admin's app shows the network code (10 letters and digits). The new machine
proves it knows the code with an HMAC that also covers the fingerprint of the certificate
it actually sees and its own key, and the admin answers with an HMAC of its own over the
certificate it signed. So a device in the middle can't join or pretend to be the admin,
and the code never crosses the network. 5 wrong codes lock joining for 10 minutes."""

import hashlib
import hmac
import os
import re
import secrets

APP = "server-link"
PORT = int(os.environ.get("SERVER_LINK_PORT") or 47820)  # each machine's HTTPS port (next free if taken)
SERVICE_TYPE = "_server-link._tcp.local."
CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"   # no 0/O or 1/I mix-ups
CODE_LENGTH = 10
CODE_TRIES = 5
LOCK_MINUTES = 10
# on each machine, only for its own apps (127.0.0.1): where inside nodes plug into channels
CHANNEL_PORT = int(os.environ.get("SERVER_LINK_CHANNEL_PORT") or 47850)

# What travels between machines. The admin makes channels (any number of each kind
# between any two machines, one way or both ways); what a channel is plugged into on a
# machine is that machine's own inside setup.
CHANNEL_TYPES = {
    "text": {"label": "Text", "color": "#e07b20"},
    "files": {"label": "Files", "color": "#2f7fd6"},
    "video": {"label": "Live video", "color": "#c8508c"},
    "audio": {"label": "Live audio", "color": "#3aa845"},
    "input": {"label": "Mouse & keyboard", "color": "#9a9aa8"},
}

KINDS = {"pc": "Computer", "server": "Server", "phone": "Phone"}


def new_code():
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def normalize_code(text):
    """What the player typed, as the code: spaces and dashes dropped, in capitals."""
    return re.sub(r"[^A-Za-z0-9]", "", text or "").upper()


def format_code(code):
    return code[:5] + "-" + code[5:]


def code_ok(code):
    return len(code) == CODE_LENGTH and all(c in CODE_ALPHABET for c in code)


def _mac(code, *parts):
    return hmac.new(code.encode(), "|".join(parts).encode(), hashlib.sha256).hexdigest()


def join_proof(code, fingerprint, nonce, public_key_pem):
    return _mac(code, "join", fingerprint, nonce, hashlib.sha256(public_key_pem.encode()).hexdigest())


def admin_proof(code, fingerprint, nonce, cert_pem):
    return _mac(code, "admin", fingerprint, nonce, hashlib.sha256(cert_pem.encode()).hexdigest())


def ask_check(fingerprint, nonce, public_key_pem):
    """Asking to join without the code: a number both screens show. If the admin sees the same
    number as the machine asking, nobody is in between (their connection is the real one)."""
    raw = f"server-link-ask|{fingerprint}|{nonce}|{hashlib.sha256(public_key_pem.encode()).hexdigest()}"
    n = int(hashlib.sha256(raw.encode()).hexdigest()[:8], 16) % 1000000
    return f"{n // 1000:03d} {n % 1000:03d}"


def same(a, b):
    return hmac.compare_digest(str(a), str(b))
