# SPDX-License-Identifier: GPL-3.0-or-later
"""The server's own certificate (made once, never expires) and a client that only
trusts the certificate it paired with."""

import hashlib
import http.client
import os
import ssl
import subprocess


class TlsError(Exception):
    pass


def ensure_cert(folder):
    """(cert path, key path), made with openssl the first time."""
    cert, key = os.path.join(folder, "cert.pem"), os.path.join(folder, "key.pem")
    if os.path.exists(cert) and os.path.exists(key):
        return cert, key
    os.makedirs(folder, mode=0o700, exist_ok=True)
    old = os.umask(0o077)
    try:
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt",
                        "ec_paramgen_curve:prime256v1", "-nodes", "-days", "36500",
                        "-subj", "/CN=server-link", "-keyout", key + ".tmp", "-out", cert + ".tmp"],
                       check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError) as e:
        raise TlsError("Couldn't make the server's certificate (is openssl installed?)") from e
    finally:
        os.umask(old)
    os.replace(key + ".tmp", key)
    os.replace(cert + ".tmp", cert)
    return cert, key


def fingerprint_der(der):
    return hashlib.sha256(der).hexdigest()


def fingerprint_file(cert):
    with open(cert) as f:
        return fingerprint_der(ssl.PEM_cert_to_DER_cert(f.read()))


def server_context(cert, key):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert, key)
    return ctx


def _client_context():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    # the certificate is checked by its fingerprint instead (it's the server's own)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


class WrongServer(TlsError):
    """The computer at the address isn't the server that was paired."""


class PinnedConnection(http.client.HTTPSConnection):
    """HTTPS to a home server. pin=None (pairing only) accepts any certificate and
    remembers its fingerprint in .fingerprint; otherwise anything else is refused."""

    def __init__(self, host, port, pin=None, timeout=15, connect_timeout=3):
        super().__init__(host, port, timeout=timeout, context=_client_context())
        self.pin = pin
        self.fingerprint = None
        self.connect_timeout = connect_timeout

    def connect(self):
        # (a switched-off server is noticed in seconds; a long answer may take minutes)
        wait, self.timeout = self.timeout, min(self.timeout, self.connect_timeout)
        try:
            super().connect()
        finally:
            self.timeout = wait
        self.sock.settimeout(wait)
        der = self.sock.getpeercert(binary_form=True)
        self.fingerprint = fingerprint_der(der or b"")
        if self.pin is not None and self.fingerprint != self.pin:
            self.sock.close()
            raise WrongServer("A different computer answered at the server's address.")

