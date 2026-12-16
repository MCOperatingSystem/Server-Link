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
# on each machine, only for its own apps (127.0.0.1):
AI_PORT = int(os.environ.get("SERVER_LINK_AI_PORT") or 11436)            # Local AI on another machine
FILES_FIRST_PORT = int(os.environ.get("SERVER_LINK_FILES_PORT") or 47840)  # other machines' folders (WebDAV)

# What one machine can let another use. "options" are the admin's choices on each wire.
SERVICES = {
    "text": {"label": "Text", "color": "#e07b20", "options": {},
             "help": "Send text messages to it"},
    "files": {"label": "Files", "color": "#2f7fd6",
              "options": {"send": True, "browse": "read"},
              "help": "Send files to it, and open its shared folders"},
    "screen": {"label": "Screen", "color": "#d6486e", "options": {}, "later": True,
               "help": "See its screen"},
    "input": {"label": "Mouse & keyboard", "color": "#8c8c8c", "options": {}, "later": True,
              "help": "Use its mouse and keyboard"},
    "sound": {"label": "Sound", "color": "#2878d2", "options": {}, "later": True,
              "help": "Hear its sound or microphone"},
    "video": {"label": "Video", "color": "#c8508c", "options": {}, "later": True,
              "help": "See its camera"},
    "ai": {"label": "AI", "color": "#a05ad2", "options": {},
           "help": "Run Local AI's models on it"},
    "minecraft": {"label": "Minecraft", "color": "#3aa845", "options": {"control": True},
                  "help": "See its Minecraft servers (and start or stop them)"},
    "vm": {"label": "Virtual computers", "color": "#e1761f", "options": {}, "servers_only": True, "later": True,
           "help": "Open a virtual computer on it (servers only)"},
}

KINDS = {"pc": "Computer", "server": "Server", "phone": "Phone"}

# Rule nodes the admin can put on a wire (in a chain). They only ever narrow a wire.
RULES = {
    "time": {"label": "Time window", "color": "#c9a227",
             "options": {"days": [0, 1, 2, 3, 4, 5, 6], "start": "08:00", "end": "22:00"},
             "help": "Only works on these days, between these times (the receiving machine's clock)"},
    "size": {"label": "Size limit", "color": "#c9a227", "options": {"gb": 5}, "for": ["files"],
             "help": "At most this much in files from this sender"},
    "expires": {"label": "Expires", "color": "#c9a227", "options": {"date": ""},
                "help": "Stops working after this day"},
    "ask": {"label": "Always ask first", "color": "#c9a227", "options": {},
            "help": "Needs a yes at the receiving machine, even when it accepts changes by itself"},
    "readonly": {"label": "Look only", "color": "#c9a227", "options": {}, "for": ["files", "minecraft"],
                 "help": "Files: open folders but not change them or send. Minecraft: no start or stop"},
}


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


def same(a, b):
    return hmac.compare_digest(str(a), str(b))
