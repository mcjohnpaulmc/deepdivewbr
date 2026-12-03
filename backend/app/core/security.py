"""Signed tokens: sessions, the OAuth state cookie and CSRF tokens.

* Sessions are HMAC-SHA256 signed, expire, and carry the user's
  ``session_version``. Deactivating a user or changing their role or practices
  bumps the version, which ends every existing session immediately.
* The OAuth state cookie binds ``state``, ``nonce`` and the PKCE verifier to
  the browser that started sign-in, for 10 minutes.
* ``session_secret_previous`` allows rotating the signing secret without signing everyone out.
* CSRF uses a double-submit token (cookie + header) plus an Origin check.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any

from app.core.errors import AppError, ErrorCode


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Signer:
    def __init__(self, secret: str, purpose: str, previous: str = "") -> None:
        # a separate key per purpose, so a token for one use can't be replayed as another
        self._key = hmac.new(secret.encode(), purpose.encode(), hashlib.sha256).digest()
        # Rotation: tokens signed with the previous secret are still accepted until they expire; new ones always use the current secret.
        self._old = hmac.new(previous.encode(), purpose.encode(), hashlib.sha256).digest() if previous else None

    def sign(self, payload: dict[str, Any], ttl_s: int, now: float | None = None) -> str:
        body = dict(payload, _e=int((time.time() if now is None else now) + ttl_s))
        raw = json.dumps(body, separators=(",", ":"), sort_keys=True).encode()
        return f"{_b64(raw)}.{_b64(hmac.new(self._key, raw, hashlib.sha256).digest())}"

    def verify(self, token: str, now: float | None = None) -> dict[str, Any]:
        try:
            body, sig = token.split(".", 1)
            raw = _unb64(body)
            keys = [self._key] + ([self._old] if self._old else [])
            if not any(hmac.compare_digest(sig, _b64(hmac.new(k, raw, hashlib.sha256).digest())) for k in keys):
                raise ValueError("bad signature")
            data: dict[str, Any] = json.loads(raw)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            raise AppError(ErrorCode.NOT_AUTHENTICATED, "Invalid or tampered token") from exc
        if int(data.get("_e", 0)) < (time.time() if now is None else now):
            raise AppError(ErrorCode.NOT_AUTHENTICATED, "Session expired; please sign in again")
        return data


@dataclass(frozen=True)
class SessionClaims:
    user_id: str
    session_version: int
    csrf: str


class SessionManager:
    def __init__(self, secret: str, ttl_minutes: int, previous: str = "") -> None:
        self.signer = Signer(secret, "session", previous)
        self.ttl = ttl_minutes * 60

    def issue(self, user_id: str, session_version: int, now: float | None = None) -> tuple[str, str]:
        csrf = secrets.token_urlsafe(24)
        return self.signer.sign({"u": user_id, "v": session_version, "c": csrf}, self.ttl, now), csrf

    def verify(self, token: str, now: float | None = None) -> SessionClaims:
        d = self.signer.verify(token, now)
        return SessionClaims(str(d["u"]), int(d["v"]), str(d["c"]))


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = _b64(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge


def constant_eq(a: str, b: str) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a.encode(), b.encode())
