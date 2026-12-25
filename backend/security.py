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
    """Hash a plaintext password using Argon2id (memory-hard, salted)."""
    return _password_hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """Verify a plaintext password against a stored Argon2 hash.

    Returns ``False`` (never raises) for eval users with ``password_hash=None``,
    corrupt hashes, or mismatches so login handlers can always return a uniform
    401 error without leaking why verification failed.
    """
    if not password_hash:
        return False
    try:
        return _password_hasher.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def generate_token() -> tuple[str, str]:
    """Generate a high-entropy opaque bearer token and its SHA-256 hex digest.

    Why we hash tokens:
        Only the SHA-256 digest is persisted in ``api_tokens``. If the database
        is ever leaked, attackers still cannot replay active bearer tokens.

    Returns:
        ``(raw_token, sha256_hex_hash)``. The raw value is shown once to the
        caller and never written to the database or logs.
    """
    raw = secrets.token_urlsafe(32)
    return raw, hash_token(raw)


def hash_token(raw_token: str) -> str:
    """Compute the SHA-256 hex digest used to look up bearer tokens in the DB."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def issue_token(
    db: Session,
    user_id: str,
    kind: str,
    name: str = "default",
    ttl: timedelta | None = None,
) -> tuple[str, ApiToken]:
    """Create and persist a new ``ApiToken`` row for ``user_id``.

    Parameters:
        db: Open SQLAlchemy session.
        user_id: Owner user UUID.
        kind: One of ``"session"`` (14d), ``"mcp"`` (90d), or ``"eval"`` (7d).
        name: Human-readable label shown on the Account screen.
        ttl: Optional explicit expiry duration overriding the kind default.

    Returns:
        ``(raw_token, persisted_token_row)``. The plaintext ``raw_token`` is
        returned ONLY here and cannot be recovered later.

    Side effects:
        Inserts a new row into ``api_tokens`` and commits immediately.
    """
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
    """Authenticate a raw bearer token and return ``(user, token_row)`` if valid.

    Checks performed in order:
        1. Hashes ``raw_token`` and looks up the matching ``api_tokens`` row.
        2. Rejects soft-revoked tokens (``revoked_at is not None``).
        3. Rejects expired tokens (normalized to UTC to avoid SQLite naive errors).
        4. Verifies the owning ``User`` still exists.

    Returns:
        ``(User, ApiToken)`` when valid, otherwise ``None`` (read-only).
    """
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
    """Parse an HTTP ``Authorization: Bearer <token>`` header.

    Raises HTTP 401 with ``WWW-Authenticate: Bearer`` if the header is missing,
    uses another scheme, or contains an empty token.
    """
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
    """FastAPI dependency returning ``(User, ApiToken)`` for protected routes.

    Used by logout and token-aware endpoints that need both the authenticated
    user and the specific token row being presented. Raises HTTP 401 on failure.
    """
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
    """FastAPI dependency unwrapping only the authenticated ``User`` instance."""
    return auth[0]


class InMemoryRateLimiter:
    """Thread-safe per-process sliding-window rate limiter (used for auth/eval routes).

    Why in-memory:
        Avoids adding Redis for a free-tier single-instance deployment. Resets
        on restart, which is acceptable for brute-force throttling on login and
        eval-token creation.
    """

    def __init__(self, max_requests: int, window_seconds: int) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        """Record a hit for ``key`` or raise HTTP 429 if the window quota is full.

        State change:
            Prunes expired monotonic timestamps from ``self._hits[key]`` and
            appends the current timestamp when allowed.
        """
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._hits[key]
            # Drop hits that have slid outside the rolling time window.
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
        """Clear all recorded rate-limit buckets (used by tests between runs)."""
        with self._lock:
            self._hits.clear()


auth_rate_limiter = InMemoryRateLimiter(max_requests=30, window_seconds=60)
eval_token_rate_limiter = InMemoryRateLimiter(max_requests=60, window_seconds=60)


def client_ip(request: Request) -> str:
    """Extract the caller's IP address, preferring the first ``X-Forwarded-For`` hop.

    Reverse proxies like Render forward the real client IP via
    ``X-Forwarded-For``; falling back to ``request.client.host`` handles local runs.
    """
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client:
        return request.client.host
    return "unknown"


class TwiggyTokenVerifier(TokenVerifier):
    """MCP SDK ``TokenVerifier`` that authenticates ``/mcp`` requests via ``api_tokens``.

    Why this exists:
        Every MCP tool executes *after* this verifier succeeds, binding
        ``AccessToken.subject`` to ``user.id``. Because user identity comes from
        the verified bearer token, no MCP tool ever needs to accept ``user_id``
        as an untrusted LLM/client argument.
    """

    def __init__(self, resource_url: str | None = None) -> None:
        self.resource_url = resource_url

    async def verify_token(self, token: str) -> AccessToken | None:
        """Validate a bearer token from an MCP client against the database.

        Opens a short-lived DB session (closed immediately after lookup) and
        returns an ``AccessToken`` carrying ``subject=user.id`` and
        ``scopes=["twiggy"]``, or ``None`` if invalid, revoked, or expired.
        """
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
