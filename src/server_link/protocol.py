# SPDX-License-Identifier: GPL-3.0-or-later
"""What the server and the client agree on: the port, the network name of the service,
and pairing.

Pairing: the server shows a one-time code (10 letters and digits, about 50 bits, good for
10 minutes, 5 wrong tries). The client proves it knows the code with an HMAC that also
covers the fingerprint of the server's certificate it actually sees, and the server
answers with an HMAC of its own over the new token. So a device in the middle (with its
own certificate) can neither pair nor make the client trust it, and the code never
crosses the network. After pairing every request carries the token, and the client only
talks to the certificate it paired with."""

import hashlib
import hmac
import re
import secrets

APP = "server-link"
PORT = 47820                         # the server's HTTPS port (the next free one if taken)
SERVICE_TYPE = "_server-link._tcp.local."
CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"   # no 0/O or 1/I mix-ups
CODE_LENGTH = 10
CODE_MINUTES = 10
CODE_TRIES = 5
AI_PORT = 11436                      # on the client: Local AI's models on the home server
FILES_FIRST_PORT = 47830             # on the client: each server's files (WebDAV)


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


def client_proof(code, fingerprint, nonce):
    return _mac(code, "client", fingerprint, nonce)


def server_proof(code, fingerprint, nonce, token):
    return _mac(code, "server", fingerprint, nonce, token)


def same(a, b):
    return hmac.compare_digest(str(a), str(b))


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()
