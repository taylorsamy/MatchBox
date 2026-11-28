"""
Passwords and session cookies for the admin page.

Requests from this computer need no password (that includes everything the relay tunnel
proxies, which the relay has already authenticated).  From other devices, two passwords
open the admin page:

- the **admin password**, set in the Remote Access settings and stored only as a salted
  SHA-256 hash (``admin_password_salt`` / ``admin_password_hash``).  The relay receives the
  hash too, so the same password opens this instance through the relay.  Accepted only while
  ``tunnel_allow_admin`` is on.
- the **Browser Password** (``tunnel_password``), shared with event staff; the relay also
  uses it for this instance.

Logins get an HMAC-signed ``mb_session`` cookie (24 h).  The signing key mixes a random
per-install ``session_secret`` with both passwords, so changing either one logs everyone out.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from matchbox import MatchBoxConfig

SESSION_COOKIE = "mb_session"
SESSION_SECONDS = 86400
# Config fields that must never be sent to, or set directly by, the web admin page
SECRET_FIELDS: tuple[str, ...] = ("admin_password_salt", "admin_password_hash", "session_secret")


def hash_password(password: str, salt: bytes | None = None) -> tuple[str, str]:
    """(salt hex, SHA-256 hex of salt + password): the format the relay server checks."""
    salt = salt if salt is not None else secrets.token_bytes(16)
    return salt.hex(), hashlib.sha256(salt + password.encode()).hexdigest()


def set_admin_password(config: MatchBoxConfig, password: str) -> None:
    """Store a new admin password (only its hash), or remove it with ''."""
    if password:
        config.admin_password_salt, config.admin_password_hash = hash_password(password)
    else:
        config.admin_password_salt = config.admin_password_hash = ""


def admin_password_set(config: MatchBoxConfig) -> bool:
    return bool(config.admin_password_hash and config.admin_password_salt)


def login_configured(config: MatchBoxConfig) -> bool:
    """Whether any password can open the admin page from another device."""
    return bool(config.tunnel_password) or (config.tunnel_allow_admin and admin_password_set(config))


def check_password(config: MatchBoxConfig, password: str) -> bool:
    """True if ``password`` is the Browser Password or (when allowed) the admin password."""
    if not password:
        return False
    if config.tunnel_password and hmac.compare_digest(password.encode(), config.tunnel_password.encode()):
        return True
    if config.tunnel_allow_admin and admin_password_set(config):
        try:
            salt = bytes.fromhex(config.admin_password_salt)
        except ValueError:
            return False
        return hmac.compare_digest(hash_password(password, salt)[1], config.admin_password_hash)
    return False


def _session_key(config: MatchBoxConfig) -> bytes:
    material = "\0".join((config.tunnel_password, config.admin_password_hash)).encode()
    return hmac.new(config.session_secret.encode(), material, hashlib.sha256).digest()


def make_session_cookie(config: MatchBoxConfig) -> str:
    """A signed ``mb_session`` value: ``_local:<expiry>:<signature>``."""
    payload = f"_local:{int(time.time()) + SESSION_SECONDS}"
    signature = hmac.new(_session_key(config), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}:{signature}"


def cookie_value(cookie_header: str, name: str) -> str | None:
    """One cookie's value from a Cookie header.

    Parsed by hand: ``http.cookies.SimpleCookie`` gives up on the whole header when another
    site on the same host left a cookie it can't parse (JSON or quotes in a value), and then
    a valid login cookie would be ignored."""
    for part in cookie_header.split(";"):
        key, sep, value = part.strip().partition("=")
        if sep and key.strip() == name:
            return value.strip().strip('"')
    return None


def check_session_cookie(config: MatchBoxConfig, cookie_header: str) -> bool:
    value = cookie_value(cookie_header, SESSION_COOKIE)
    if not value:
        return False
    parts = value.split(":")
    if len(parts) != 3:
        return False
    instance_id, expiry_str, signature = parts
    try:
        expiry = int(expiry_str)
    except ValueError:
        return False
    if time.time() > expiry:
        return False
    expected = hmac.new(_session_key(config), f"{instance_id}:{expiry_str}".encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature, expected)
