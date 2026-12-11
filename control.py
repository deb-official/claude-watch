"""Answering from the phone: passkeys (Face ID), one-time pairing codes, and the audit log.

Every action from the phone carries a fresh WebAuthn assertion with user verification (Face ID),
made with a passkey that was registered using a one-time code shown on the Mac (`./ctl.sh pair`).
What an action does to a session is decided in server.py; nothing here touches Claude Code.
"""
import json
import os
import secrets
import subprocess
import threading
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
CONFIG_FILE = os.path.join(DATA, "control.json")    # {"enabled": bool, "rp_id": "<mac>.<tailnet>.ts.net"}
PASSKEYS_FILE = os.path.join(DATA, "passkeys.json")
AUDIT_FILE = os.path.join(DATA, "control.log")

PAIR_TTL = 600        # a pairing code works once, for 10 minutes
PAIR_TRIES = 5        # wrong codes before the code is thrown away
SETUP_TTL = 300       # finish setting up the passkey within 5 minutes of entering the code
CHALLENGE_TTL = 120   # confirm an action within 2 minutes of fetching its challenge
MAX_CHALLENGES = 50

_lock = threading.RLock()
_pairing = {}         # {"code", "expires", "tries"}
_setups = {}          # token -> {"challenge", "expires"}
_challenges = {}      # id -> {"challenge", "expires"}
_cfg = {"mtime": None, "data": {}}


class Refused(Exception):
    """The phone is not allowed to do this (wrong code, expired, unknown passkey, failed check)."""


def _write_private(path, obj):
    os.makedirs(DATA, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(obj, fh, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


# ---- Settings -----------------------------------------------------------------------------------

def config():
    try:
        mtime = os.path.getmtime(CONFIG_FILE)
    except OSError:
        return {}
    with _lock:
        if mtime != _cfg["mtime"]:
            try:
                with open(CONFIG_FILE) as fh:
                    data = json.load(fh)
            except Exception:
                data = {}
            _cfg.update(mtime=mtime, data=data if isinstance(data, dict) else {})
        return dict(_cfg["data"])


def update_config(**changes):
    with _lock:
        cfg = config()
        cfg.update(changes)
        _write_private(CONFIG_FILE, cfg)
        _cfg["mtime"] = None


def enabled():
    """`./ctl.sh control off` turns answering from the phone off without removing any passkey."""
    return config().get("enabled", True) is not False


def _tailscale_name():
    for ts in ("/Applications/Tailscale.app/Contents/MacOS/Tailscale", "/opt/homebrew/bin/tailscale",
               "/usr/local/bin/tailscale"):
        if os.path.exists(ts):
            try:
                out = subprocess.run([ts, "status", "--json"], capture_output=True, text=True, timeout=5).stdout
                return (json.loads(out).get("Self") or {}).get("DNSName", "").rstrip(".")
            except Exception:
                return ""
    return ""


def rp_id():
    """The web address the phone uses (this Mac's name on your tailnet); passkeys are bound to it."""
    rp = config().get("rp_id")
    if not rp:
        rp = _tailscale_name()
        if rp:
            update_config(rp_id=rp)
    return rp


def origin():
    return "https://" + rp_id()


# ---- Passkeys -----------------------------------------------------------------------------------

def passkeys():
    try:
        with open(PASSKEYS_FILE) as fh:
            keys = json.load(fh)
        return keys if isinstance(keys, list) else []
    except Exception:
        return []


def paired():
    return len(passkeys())


def remove_passkeys(key_id=None):
    """Forget one passkey (or all of them)."""
    with _lock:
        keys = [k for k in passkeys() if key_id is not None and k.get("id") != key_id]
        _write_private(PASSKEYS_FILE, keys)
    return len(keys)


def new_pairing_code():
    code = f"{secrets.randbelow(10 ** 6):06d}"
    with _lock:
        _pairing.clear()
        _pairing.update(code=code, expires=time.time() + PAIR_TTL, tries=0)
    audit("pairing code issued")
    return code


def _take_pairing_code(code):
    with _lock:
        if not _pairing or time.time() > _pairing["expires"]:
            _pairing.clear()
            return False
        if secrets.compare_digest(str(code or "").strip(), _pairing["code"]):
            _pairing.clear()
            return True
        _pairing["tries"] += 1
        if _pairing["tries"] >= PAIR_TRIES:
            _pairing.clear()
        return False


def begin_setup(code):
    """Step 1 of setting up a phone: check the code from the Mac, return the passkey options."""
    from webauthn import generate_registration_options, options_to_json
    from webauthn.helpers import base64url_to_bytes
    from webauthn.helpers.structs import (AuthenticatorAttachment, AuthenticatorSelectionCriteria,
                                          PublicKeyCredentialDescriptor, ResidentKeyRequirement,
                                          UserVerificationRequirement)
    rp = rp_id()
    if not rp:
        raise Refused("The Mac doesn't know its Tailscale name. Is Tailscale running?")
    if not _take_pairing_code(code):
        audit("pairing refused", reason="wrong or expired code")
        raise Refused("That code is wrong or has expired. Run ./ctl.sh pair on the Mac for a new one.")
    opts = generate_registration_options(
        rp_id=rp, rp_name="Claude Watch", user_name="claude-watch", user_display_name="Claude Watch",
        user_id=secrets.token_bytes(16), timeout=120000,
        authenticator_selection=AuthenticatorSelectionCriteria(
            authenticator_attachment=AuthenticatorAttachment.PLATFORM,
            resident_key=ResidentKeyRequirement.PREFERRED,
            user_verification=UserVerificationRequirement.REQUIRED),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(k["id"])) for k in passkeys()])
    token = secrets.token_urlsafe(18)
    with _lock:
        _setups.clear()  # one setup at a time
        _setups[token] = {"challenge": opts.challenge, "expires": time.time() + SETUP_TTL}
    return token, json.loads(options_to_json(opts))


def finish_setup(token, credential, name):
    """Step 2: check the new passkey (made with Face ID) and keep its public key."""
    from webauthn import verify_registration_response
    from webauthn.helpers import bytes_to_base64url
    with _lock:
        setup = _setups.pop(str(token or ""), None)
    if not setup or time.time() > setup["expires"]:
        raise Refused("Setup took too long. Start again with a new code.")
    try:
        v = verify_registration_response(credential=credential, expected_challenge=setup["challenge"],
                                         expected_rp_id=rp_id(), expected_origin=origin(),
                                         require_user_verification=True)
    except Exception as e:
        audit("pairing refused", reason=str(e)[:200])
        raise Refused("The passkey didn't check out. Start again.")
    key = {"id": bytes_to_base64url(v.credential_id),
           "public_key": bytes_to_base64url(v.credential_public_key),
           "sign_count": v.sign_count,
           "name": (str(name or "").strip() or "iPhone")[:40],
           "created": time.strftime("%Y-%m-%d %H:%M %Z")}
    with _lock:
        _write_private(PASSKEYS_FILE, [k for k in passkeys() if k.get("id") != key["id"]] + [key])
    audit("phone set up", device=key["name"])
    return key


def new_challenge():
    """A one-time challenge the phone signs (with Face ID) to confirm its next action."""
    from webauthn import generate_authentication_options, options_to_json
    from webauthn.helpers import base64url_to_bytes
    from webauthn.helpers.structs import PublicKeyCredentialDescriptor, UserVerificationRequirement
    keys = passkeys()
    if not keys:
        raise Refused("Set up answering from your phone first.")
    opts = generate_authentication_options(
        rp_id=rp_id(), timeout=120000, user_verification=UserVerificationRequirement.REQUIRED,
        allow_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(k["id"])) for k in keys])
    cid = secrets.token_urlsafe(18)
    now = time.time()
    with _lock:
        for k in [k for k, c in _challenges.items() if c["expires"] < now]:
            del _challenges[k]
        while len(_challenges) >= MAX_CHALLENGES:
            del _challenges[next(iter(_challenges))]
        _challenges[cid] = {"challenge": opts.challenge, "expires": now + CHALLENGE_TTL}
    return cid, json.loads(options_to_json(opts))


def verify(cid, credential):
    """Check the phone's Face ID-confirmed answer to challenge `cid`. Returns the passkey used."""
    from webauthn import verify_authentication_response
    from webauthn.helpers import base64url_to_bytes
    with _lock:
        ch = _challenges.pop(str(cid or ""), None)
    if not ch or time.time() > ch["expires"]:
        raise Refused("The confirmation expired. Try again.")
    cred_id = credential.get("id") if isinstance(credential, dict) else None
    key = next((k for k in passkeys() if k.get("id") == cred_id), None)
    if not key:
        audit("action refused", reason="unknown passkey")
        raise Refused("This phone isn't set up on the Mac any more. Set it up again.")
    try:
        v = verify_authentication_response(credential=credential, expected_challenge=ch["challenge"],
                                           expected_rp_id=rp_id(), expected_origin=origin(),
                                           credential_public_key=base64url_to_bytes(key["public_key"]),
                                           credential_current_sign_count=int(key.get("sign_count") or 0),
                                           require_user_verification=True)
    except Exception as e:
        audit("action refused", device=key.get("name"), reason=str(e)[:200])
        raise Refused("Face ID confirmation didn't check out. Try again.")
    with _lock:
        keys = passkeys()
        for k in keys:
            if k.get("id") == key["id"]:
                k["sign_count"] = v.new_sign_count
                k["last_used"] = time.strftime("%Y-%m-%d %H:%M %Z")
        _write_private(PASSKEYS_FILE, keys)
    return key


# ---- Audit log ----------------------------------------------------------------------------------

def audit(action, **fields):
    line = json.dumps({"time": time.strftime("%Y-%m-%d %H:%M:%S %Z"), "action": action,
                       **{k: v for k, v in fields.items() if v not in (None, "")}}, ensure_ascii=False)
    with _lock:
        os.makedirs(DATA, exist_ok=True)
        with open(AUDIT_FILE, "a") as fh:
            fh.write(line + "\n")
        os.chmod(AUDIT_FILE, 0o600)
