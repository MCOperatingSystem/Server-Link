# SPDX-License-Identifier: GPL-3.0-or-later
"""Keys and certificates of a network.

The network's creator (the admin) makes the network's own certificate authority. Every
machine has its own key; when it joins, the admin signs a certificate for it (its name
in the certificate is its device id, the hash of its key). Machines then talk over TLS
where BOTH sides show their certificate, and both check it was signed by the network.

The admin also signs the network plan (who may use what on whom), so any machine can pass
the plan on to the others and nobody can change it on the way."""

import base64
import datetime
import functools
import hashlib
import json
import os
import ssl

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

FOREVER = datetime.timedelta(days=36500)


def new_key():
    return ec.generate_private_key(ec.SECP256R1())


def key_pem(key):
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()


def load_key(pem):
    return serialization.load_pem_private_key(pem.encode(), None)


def cert_pem(cert):
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def load_cert(pem):
    return x509.load_pem_x509_certificate(pem.encode())


def device_id(public_key):
    der = public_key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return hashlib.sha256(der).hexdigest()[:24]


def fingerprint(cert):
    return hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()


def fingerprint_der(der):
    return hashlib.sha256(der or b"").hexdigest()


def _name(cn):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _now():
    return datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)


def new_ca(network_name):
    """(key, certificate) of a new network."""
    key = new_key()
    name = _name(f"Server Link network {network_name}"[:64])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(_now()).not_valid_after(_now() + FOREVER)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                         content_commitment=False, key_encipherment=False, data_encipherment=False,
                                         key_agreement=False, encipher_only=False, decipher_only=False), critical=True)
            .sign(key, hashes.SHA256()))
    return key, cert


def self_signed(key):
    """A certificate for a machine that isn't in a network yet (only to ask to join)."""
    name = _name(device_id(key.public_key()))
    return (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(_now()).not_valid_after(_now() + FOREVER)
            .sign(key, hashes.SHA256()))


def public_pem(key):
    return key.public_key().public_bytes(serialization.Encoding.PEM,
                                         serialization.PublicFormat.SubjectPublicKeyInfo).decode()


def issue(ca_key, ca_cert, public_pem_text):
    """The admin signs a member's certificate: its name is the device id of its key."""
    pub = serialization.load_pem_public_key(public_pem_text.encode())
    if not isinstance(pub, ec.EllipticCurvePublicKey):
        raise ValueError("unsupported key")
    did = device_id(pub)
    cert = (x509.CertificateBuilder().subject_name(_name(did)).issuer_name(ca_cert.subject).public_key(pub)
            .serial_number(x509.random_serial_number()).not_valid_before(_now()).not_valid_after(_now() + FOREVER)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH,
                                                  x509.oid.ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    return did, cert


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def sign(ca_key, data):
    return base64.b64encode(ca_key.sign(canonical(data), ec.ECDSA(hashes.SHA256()))).decode()


def load_public(pem):
    return serialization.load_pem_public_key(pem.encode() if isinstance(pem, str) else pem)


def verify_key(public_key, data, signature):
    try:
        public_key.verify(base64.b64decode(signature), canonical(data), ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def verify(ca_cert, data, signature):
    try:
        ca_cert.public_key().verify(base64.b64decode(signature), canonical(data), ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def _files(folder, cert_text, key_text, ca_text=None):
    """TLS libraries want files: the machine's own folder, readable only by its user."""
    os.makedirs(folder, mode=0o700, exist_ok=True)
    paths = {}
    for name, text in (("cert.pem", cert_text), ("key.pem", key_text), ("ca.pem", ca_text)):
        if text is None:
            continue
        p = os.path.join(folder, name)
        try:
            with open(p) as f:
                same = f.read() == text
        except OSError:
            same = False
        if not same:
            fd = os.open(p + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(text)
            os.replace(p + ".tmp", p)
        paths[name] = p
    return paths


def server_context(folder, cert_text, key_text, ca_text=None):
    """Answers anyone (so machines can ask to join), but a certificate that is shown must
    be the network's: the caller is then a member, known by its device id."""
    p = _files(folder, cert_text, key_text, ca_text)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(p["cert.pem"], p["key.pem"])
    if ca_text:
        ctx.load_verify_locations(p["ca.pem"])
        ctx.verify_mode = ssl.CERT_OPTIONAL
    return ctx


def member_context(folder, cert_text, key_text, ca_text):
    """Talking to another member: both certificates must be the network's."""
    p = _files(folder, cert_text, key_text, ca_text)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(p["cert.pem"], p["key.pem"])
    ctx.load_verify_locations(p["ca.pem"])
    ctx.check_hostname = False  # (the device id is checked instead)
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def open_context():
    """Before joining: any certificate (its fingerprint goes into the join proof)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


# Every connection is TLS 1.3 with AES-256-GCM, even on the home network. Python can't limit
# TLS 1.3's ciphers, but OpenSSL answers with its own first choice (AES-256-GCM), the phones
# offer only that one, and both sides check it after the handshake and hang up otherwise.
AES256 = "TLS_AES_256_GCM_SHA384"


def is_aes256(sslsock):
    try:
        return (sslsock.cipher() or ("",))[0] == AES256
    except (ValueError, OSError):
        return False


def peer_device(sslsock):
    """The device id in a verified peer certificate, or None. The id has to be the one of the key the
    other side showed: whoever holds the network's keys can't sign a certificate in another machine's name."""
    if getattr(sslsock, "bond_device", None):  # (inside a bond: each of its connections showed it, see bond.py)
        return sslsock.bond_device
    try:
        cert = sslsock.getpeercert()
        der = sslsock.getpeercert(binary_form=True) if cert else None
    except (ValueError, OSError):
        return None
    if not cert or not der:
        return None
    for rdn in cert.get("subject", ()):
        for k, v in rdn:
            if k == "commonName":
                return v if v == _key_device(der) else None
    return None


@functools.lru_cache(maxsize=256)
def _key_device(der):
    return device_id(x509.load_der_x509_certificate(der).public_key())


def cert_device(cert_pem):
    """The device id a certificate is for (its common name), or ""."""
    try:
        from cryptography.x509.oid import NameOID
        names = load_cert(cert_pem).subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        return names[0].value if names else ""
    except (ValueError, TypeError):
        return ""
