"""Owner-only password verification and HMAC-signed session helpers for Akinator Admin."""
from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
import getpass
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any

ADMIN_SESSION_COOKIE = "akinator_admin_session"
DEFAULT_PBKDF2_ITERATIONS = 600_000
DEFAULT_SESSION_TTL_SECONDS = 28_800
MIN_SESSION_TTL_SECONDS = 300
MAX_SESSION_TTL_SECONDS = 86_400
MIN_SESSION_SECRET_LEN = 32
DEFAULT_DEV_ADMIN_CORS_ORIGINS: tuple[str, ...] = (
    "http://localhost:5174",
    "http://127.0.0.1:5174",
)


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(data: str) -> bytes:
    pad = "=" * ((4 - len(data) % 4) % 4)
    return base64.urlsafe_b64decode(data + pad)


def hash_password(password: str, *, iterations: int = DEFAULT_PBKDF2_ITERATIONS) -> str:
    """Hash an admin password with PBKDF2-HMAC-SHA256 and a random 16-byte salt."""
    if not isinstance(password, str) or not password:
        raise ValueError("Password must be a non-empty string")
    if iterations < 100_000:
        raise ValueError("PBKDF2 iteration count must be at least 100,000")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${_b64u_encode(salt)}${_b64u_encode(digest)}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against a stored ``pbkdf2_sha256$<iters>$<salt>$<digest>`` hash."""
    if not isinstance(password, str) or not password or not isinstance(stored_hash, str):
        return False
    parts = stored_hash.strip().split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        iterations = int(parts[1])
        if iterations < 10_000:
            return False
        salt = _b64u_decode(parts[2])
        expected_digest = _b64u_decode(parts[3])
    except (ValueError, TypeError):
        return False
    if len(salt) < 8 or not expected_digest:
        return False
    candidate = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(candidate, expected_digest)


def create_session_token(
    secret: str,
    *,
    ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS,
    now: int | None = None,
) -> tuple[str, dict[str, Any]]:
    """Create a signed stateless session token containing exp and a per-session CSRF token."""
    if not isinstance(secret, str) or len(secret) < MIN_SESSION_SECRET_LEN:
        raise ValueError(f"Admin session secret must be at least {MIN_SESSION_SECRET_LEN} characters")
    issued_at = int(time.time()) if now is None else int(now)
    ttl = max(MIN_SESSION_TTL_SECONDS, min(int(ttl_seconds), MAX_SESSION_TTL_SECONDS))
    payload = {
        "sub": "owner",
        "iat": issued_at,
        "exp": issued_at + ttl,
        "jti": secrets.token_urlsafe(16),
        "csrf": secrets.token_urlsafe(24),
    }
    encoded_payload = _b64u_encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    sig = hmac.new(secret.encode("utf-8"), encoded_payload.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded_payload}.{_b64u_encode(sig)}", payload


def verify_session_token(
    token: str,
    secret: str,
    *,
    now: int | None = None,
) -> dict[str, Any] | None:
    """Verify HMAC signature and expiration of an admin session cookie token."""
    if not isinstance(token, str) or not isinstance(secret, str) or len(secret) < MIN_SESSION_SECRET_LEN:
        return None
    if "." not in token:
        return None
    encoded_payload, encoded_sig = token.split(".", 1)
    if not encoded_payload or not encoded_sig:
        return None
    expected_sig = hmac.new(
        secret.encode("utf-8"), encoded_payload.encode("ascii"), hashlib.sha256
    ).digest()
    try:
        actual_sig = _b64u_decode(encoded_sig)
    except (ValueError, TypeError):
        return None
    if not hmac.compare_digest(actual_sig, expected_sig):
        return None
    try:
        payload = json.loads(_b64u_decode(encoded_payload).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("sub") != "owner" or not isinstance(payload.get("csrf"), str) or not payload["csrf"]:
        return None
    exp = payload.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, int):
        return None
    current_time = int(time.time()) if now is None else int(now)
    if exp <= current_time:
        return None
    return payload


@dataclass(frozen=True)
class AdminAuthConfig:
    """Runtime admin authentication and credentialed-CORS configuration."""

    password_hash: str
    session_secret: str
    session_ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS
    cors_origins: tuple[str, ...] = ()

    @property
    def is_configured(self) -> bool:
        return (
            bool(self.password_hash)
            and self.password_hash.startswith("pbkdf2_sha256$")
            and len(self.session_secret) >= MIN_SESSION_SECRET_LEN
        )


def load_admin_auth_config(*, is_production: bool = False) -> AdminAuthConfig:
    """Load admin auth configuration strictly from environment variables (fail-closed)."""
    password_hash = (os.environ.get("AKINATOR_ADMIN_PASSWORD_HASH") or "").strip()
    session_secret = (os.environ.get("AKINATOR_ADMIN_SESSION_SECRET") or "").strip()
    raw_ttl = (os.environ.get("AKINATOR_ADMIN_SESSION_TTL_SECONDS") or "").strip()
    ttl = DEFAULT_SESSION_TTL_SECONDS
    if raw_ttl:
        try:
            ttl = max(MIN_SESSION_TTL_SECONDS, min(int(raw_ttl), MAX_SESSION_TTL_SECONDS))
        except ValueError:
            ttl = DEFAULT_SESSION_TTL_SECONDS

    raw_origins = (os.environ.get("AKINATOR_ADMIN_CORS_ORIGINS") or "").strip()
    origins: list[str] = []
    if raw_origins:
        for item in raw_origins.split(","):
            cleaned = item.strip().rstrip("/")
            if cleaned and cleaned != "*":
                origins.append(cleaned)
    elif not is_production:
        origins = list(DEFAULT_DEV_ADMIN_CORS_ORIGINS)

    return AdminAuthConfig(
        password_hash=password_hash,
        session_secret=session_secret,
        session_ttl_seconds=ttl,
        cors_origins=tuple(origins),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Akinator Admin secret/password helper CLI.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("generate-secret", help="Generate a 48-byte URL-safe session signing secret.")
    hp = sub.add_parser("hash-password", help="Prompt interactively and print a PBKDF2-HMAC-SHA256 hash.")
    hp.add_argument("--iterations", type=int, default=DEFAULT_PBKDF2_ITERATIONS)
    args = parser.parse_args(argv)

    if args.cmd == "generate-secret":
        print(secrets.token_urlsafe(48))
        return 0

    pw1 = getpass.getpass("Enter new admin password: ")
    pw2 = getpass.getpass("Confirm admin password: ")
    if pw1 != pw2:
        raise SystemExit("Passwords do not match.")
    print(hash_password(pw1, iterations=args.iterations))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
