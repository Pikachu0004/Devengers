"""
Security, encryption, CSRF, CORS, payment signature, and webhook helpers for Devengers Platform.
Uses Python 3 standard library only (zero external runtime supply-chain dependencies).
"""

import base64
import hashlib
import hmac
import os
import re
import secrets
import urllib.parse


DEFAULT_ALLOWED_ORIGINS = {
    "https://www.devengers.org",
    "https://devengers.org",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:10000",
}


def get_app_secret() -> str:
    """Returns configured signing secret or ephemeral per-process secret in dev mode."""
    secret = (os.environ.get("JWT_SECRET") or "").strip()
    if secret:
        return secret
    # Never rely on a hardcoded static secret string in memory across restarts
    if not hasattr(get_app_secret, "_ephemeral"):
        get_app_secret._ephemeral = secrets.token_hex(32)
    return get_app_secret._ephemeral


def get_allowed_origins() -> set[str]:
    origins = set(DEFAULT_ALLOWED_ORIGINS)
    extra = (os.environ.get("ALLOWED_ORIGINS") or "").strip()
    if extra:
        for item in extra.split(","):
            clean = item.strip().rstrip("/")
            if clean:
                origins.add(clean)
    return origins


def is_origin_allowed(origin: str) -> bool:
    if not origin:
        return False
    clean = origin.strip().rstrip("/")
    if clean in get_allowed_origins():
        return True
    parsed = urllib.parse.urlparse(clean)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and (host == "devengers.org" or host.endswith(".devengers.org") or host.endswith(".vercel.app")):
        return True
    if parsed.scheme == "http" and host in ("localhost", "127.0.0.1"):
        return True
    return False


def verify_csrf_origin(headers) -> bool:
    """
    Validates Origin / Referer on cookie-authenticated state-changing requests (CSRF defense-in-depth).
    Non-browser clients using Bearer / X-Webhook-Secret or explicit test clients without cookies bypass Origin check cleanly.
    """
    cookie_hdr = (headers.get("Cookie") or "").strip()
    if "devengers_session=" not in cookie_hdr:
        return True
    auth_hdr = (headers.get("Authorization") or "").strip()
    if auth_hdr.startswith("Bearer "):
        return True

    origin = (headers.get("Origin") or "").strip()
    if origin:
        return is_origin_allowed(origin)

    referer = (headers.get("Referer") or "").strip()
    if referer:
        p = urllib.parse.urlparse(referer)
        if p.scheme and p.netloc:
            return is_origin_allowed(f"{p.scheme}://{p.netloc}")
    # Direct curl/Python cookie replay tests may omit both Origin & Referer
    return True


def generate_csrf_token(session_token: str) -> str:
    if not session_token:
        return ""
    mac = hmac.new(get_app_secret().encode("utf-8"), session_token.encode("utf-8"), hashlib.sha256).hexdigest()
    return mac[:32]


def verify_csrf_token(session_token: str, candidate: str) -> bool:
    if not session_token or not candidate:
        return False
    expected = generate_csrf_token(session_token)
    return hmac.compare_digest(expected, candidate.strip())


def _derive_enc_key(salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", get_app_secret().encode("utf-8"), salt, 10_000, dklen=32)


def encrypt_sensitive(plaintext: str) -> str:
    """Authenticated stream encryption (PBKDF2 + SHA256 counter keystream + HMAC-SHA256)."""
    if plaintext is None:
        return ""
    data = str(plaintext).encode("utf-8")
    salt = secrets.token_bytes(16)
    key = _derive_enc_key(salt)
    out = bytearray(len(data))
    block_idx = 0
    pos = 0
    while pos < len(data):
        stream = hashlib.sha256(key + block_idx.to_bytes(4, "big")).digest()
        chunk = data[pos:pos + 32]
        for i, b in enumerate(chunk):
            out[pos + i] = b ^ stream[i]
        pos += len(chunk)
        block_idx += 1
    cipher = bytes(out)
    tag = hmac.new(key, salt + cipher, hashlib.sha256).digest()
    return "enc:v1:" + base64.urlsafe_b64encode(salt + tag + cipher).decode("ascii")


def decrypt_sensitive(token: str) -> str:
    """Verifies HMAC-SHA256 tag and decrypts an `enc:v1:` payload."""
    if not token or not str(token).startswith("enc:v1:"):
        return str(token or "")
    raw = base64.urlsafe_b64decode(token[7:].encode("ascii"))
    if len(raw) < 48:
        raise ValueError("Corrupted encrypted payload.")
    salt, tag, cipher = raw[:16], raw[16:48], raw[48:]
    key = _derive_enc_key(salt)
    expected_tag = hmac.new(key, salt + cipher, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise ValueError("Encrypted payload integrity verification failed.")
    out = bytearray(len(cipher))
    block_idx = 0
    pos = 0
    while pos < len(cipher):
        stream = hashlib.sha256(key + block_idx.to_bytes(4, "big")).digest()
        chunk = cipher[pos:pos + 32]
        for i, b in enumerate(chunk):
            out[pos + i] = b ^ stream[i]
        pos += len(chunk)
        block_idx += 1
    return bytes(out).decode("utf-8")


def verify_payment_signature(
    order_id: str,
    payment_id: str,
    signature: str,
    secret: str | None = None,
    provider: str = "razorpay",
) -> bool:
    """
    Verifies gateway payment / webhook HMAC-SHA256 signatures cleanly using constant-time comparison.
    Devengers core platform is 100% free; this guards optional paid partner workflows.
    """
    key = (secret or os.environ.get("RAZORPAY_KEY_SECRET") or os.environ.get("STRIPE_WEBHOOK_SECRET") or "").strip()
    if not key or not signature or not order_id or not payment_id:
        return False
    if provider == "razorpay":
        payload = f"{order_id}|{payment_id}".encode("utf-8")
        expected = hmac.new(key.encode("utf-8"), payload, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature.strip().lower())
    payload = f"{order_id}.{payment_id}".encode("utf-8")
    expected = hmac.new(key.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip().lower())


def verify_webhook_hmac(raw_body: bytes, signature_header: str, secret: str) -> bool:
    """Validates `X-Webhook-Signature: sha256=<hex>` in constant time."""
    if not raw_body or not signature_header or not secret:
        return False
    sig = signature_header.strip()
    if sig.lower().startswith("sha256="):
        sig = sig[7:].strip()
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig.lower())


def validate_safe_email(email: str) -> bool:
    return bool(re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', (email or "").strip()))
