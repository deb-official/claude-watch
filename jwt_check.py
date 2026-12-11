"""Test helper: check a Web Push 'Authorization: vapid t=..., k=...' header the way a push service does."""
import base64
import json
import time

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature


def _b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def verify(header, expected_public_key, expected_aud):
    scheme, _, rest = header.partition(" ")
    assert scheme.lower() == "vapid", header
    parts = dict(p.strip().split("=", 1) for p in rest.split(","))
    assert parts["k"] == expected_public_key, "k= must be our VAPID public key"
    head, claims, sig = parts["t"].split(".")
    assert json.loads(_b64d(head))["alg"] == "ES256"
    c = json.loads(_b64d(claims))
    assert c["aud"] == expected_aud, c
    assert c["sub"].startswith(("mailto:", "https:")), c
    assert time.time() < c["exp"] <= time.time() + 24 * 3600, "Apple rejects exp more than 24 h ahead"
    raw = _b64d(sig)
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), _b64d(parts["k"]))
    pub.verify(der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
