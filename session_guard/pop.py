"""Proof of possession helpers: ECDSA P-256 / SHA-256, DER SPKI public keys."""
import base64
import hashlib
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

HEADER = 'X-Odoo-Session-Proof'
_NONCE_RE = re.compile(r'^[0-9a-f]{32}$')


def canonical(session_identifier, nonce, ts_ms, method, target, body):
    return '\n'.join([
        'v1', session_identifier, nonce, str(ts_ms), method.upper(), target,
        hashlib.sha256(body or b'').hexdigest(),
    ]).encode()


def parse_header(value):
    """ ``v1.<ts ms>.<nonce hex>.<sig b64>`` -> (ts_ms, nonce, sig) or None """
    parts = (value or '').split('.')
    if len(parts) != 4 or parts[0] != 'v1' or not parts[1].isdigit():
        return None
    if not _NONCE_RE.match(parts[2]):
        return None
    return int(parts[1]), parts[2], parts[3]


def verify(spki_b64, message, signature_b64):
    """ Verify a WebCrypto (raw r||s) ECDSA signature. Never raises. """
    try:
        key = serialization.load_der_public_key(base64.b64decode(spki_b64))
        if not isinstance(key, ec.EllipticCurvePublicKey) or key.curve.name != 'secp256r1':
            return False
        raw = base64.b64decode(signature_b64)
        if len(raw) != 64:
            return False
        der = encode_dss_signature(int.from_bytes(raw[:32], 'big'), int.from_bytes(raw[32:], 'big'))
        key.verify(der, message, ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False
    except Exception:
        return False


def login_message(challenge):
    return ('v1-login\n' + challenge).encode()
