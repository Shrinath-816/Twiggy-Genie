"""Security utilities: Argon2 password hashing, SHA-256 opaque tokens, rate limiters, and MCP token verifier.
Authenticates both FastAPI Bearer routes and remote /mcp requests against api_tokens with expiry and revocation checks.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import Depends, Header, HTTPException, Request, status
from mcp.server.auth.provider import AccessToken, TokenVerifier
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import SessionLocal, as_utc, get_db, utcnow
from backend.models import ApiToken, User

MCP_REQUIRED_SCOPE = "twiggy"

SESSION_TTL = timedelta(days=14)
MCP_TOKEN_TTL = timedelta(days=90)
EVAL_TOKEN_TTL = timedelta(days=7)

_password_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _password_hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    if not password_hash:
        return False
    try:
        return _password_hasher.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def generate_token() -> tuple[str, str]:
    """Return (raw_token, sha256_hex_hash). Only the hash is stored in the DB."""
    raw = secrets.token_urlsafe(32)
    return raw, hash_token(raw)


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def issue_token(
    db: Session,
    user_id: str,
    kind: str,
    name: str = "default",
    ttl: timedelta | None = None,
) -> tuple[str, ApiToken]:
    if ttl is None:
        if kind == "session":
            ttl = SESSION_TTL
        elif kind == "mcp":
            ttl = MCP_TOKEN_TTL
        elif kind == "eval":
            ttl = EVAL_TOKEN_TTL
        else:
            raise ValueError(f"Unknown token kind: {kind}")

    raw, digest = generate_token()
    record = ApiToken(
        user_id=user_id,
        token_hash=digest,
        kind=kind,
        name=name,
        expires_at=utcnow() + ttl,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return raw, record


def resolve_user_from_token(db: Session, raw_token: str) -> tuple[User, ApiToken] | None:
    """Lookup user & token by raw bearer token, enforcing expiration."""
    if not raw_token:
        return None
    digest = hash_token(raw_token)
    token_row = db.scalar(select(ApiToken).where(ApiToken.token_hash == digest))
    if token_row is None:
        return None
    if token_row.revoked_at is not None:
        return None
    exp = as_utc(token_row.expires_at)
    if exp is None or exp <= utcnow():
        return None
    user = db.get(User, token_row.user_id)
    if user is None:
        return None
    return user, token_row


def extract_bearer(authorization: str | None) -> str:
    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "UNAUTHORIZED", "message": "Missing Authorization header"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "UNAUTHORIZED", "message": "Invalid Bearer token format"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    return parts[1].strip()


def get_current_auth(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> tuple[User, ApiToken]:
    raw = extract_bearer(authorization)
    resolved = resolve_user_from_token(db, raw)
    if resolved is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "UNAUTHORIZED", "message": "Invalid or expired token"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    return resolved


def get_current_user(auth: tuple[User, ApiToken] = Depends(get_current_auth)) -> User:
    return auth[0]


class InMemoryRateLimiter:
    """Simple thread-safe sliding-window per-IP rate limiter for auth and eval-token."""

    def __init__(self, max_requests: int, window_seconds: int) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._hits[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail={
                        "code": "RATE_LIMITED",
                        "message": "Too many requests. Please wait and try again.",
                    },
                )
            bucket.append(now)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


auth_rate_limiter = InMemoryRateLimiter(max_requests=30, window_seconds=60)
eval_token_rate_limiter = InMemoryRateLimiter(max_requests=60, window_seconds=60)


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client:
        return request.client.host
    return "unknown"


class TwiggyTokenVerifier(TokenVerifier):
    """MCP TokenVerifier validating per-user opaque SHA-256 bearer tokens against api_tokens."""

    def __init__(self, resource_url: str | None = None) -> None:
        self.resource_url = resource_url

    async def verify_token(self, token: str) -> AccessToken | None:
        if not token or not token.strip():
            return None
        with SessionLocal() as db:
            resolved = resolve_user_from_token(db, token.strip())
            if resolved is None:
                return None
            user, token_row = resolved
            exp = as_utc(token_row.expires_at)
            expires_epoch = int(exp.timestamp()) if exp is not None else None
            return AccessToken(
                token=token.strip(),
                client_id=f"twiggy-{token_row.kind}-{token_row.id[:8]}",
                scopes=[MCP_REQUIRED_SCOPE],
                expires_at=expires_epoch,
                resource=self.resource_url,
                subject=user.id,
            )
