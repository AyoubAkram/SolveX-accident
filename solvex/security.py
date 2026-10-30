"""HMAC request authentication and abuse controls for the single-process MVP."""

import hashlib
import hmac
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Annotated, Iterable, Mapping

from fastapi import Header, HTTPException, Request

from solvex import storage

logger = logging.getLogger(__name__)

ALLOWED_ROLES = {"device", "operator", "gateway"}
SIGNATURE_HEADERS = {
    "key_id": "x-solvex-key-id",
    "timestamp": "x-solvex-timestamp",
    "nonce": "x-solvex-nonce",
    "signature": "x-solvex-signature",
}


@dataclass(frozen=True)
class Principal:
    key_id: str
    role: str
    secret: bytes = field(repr=False)


def load_client_keys() -> dict[str, Principal]:
    raw = os.environ.get("SOLVEX_CLIENT_KEYS", "{}")
    try:
        configured = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError("SOLVEX_CLIENT_KEYS must contain a JSON object") from exc
    if not isinstance(configured, dict):
        raise RuntimeError("SOLVEX_CLIENT_KEYS must contain a JSON object")

    clients = {}
    seen_secrets = set()
    for key_id, entry in configured.items():
        if not isinstance(key_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", key_id):
            raise RuntimeError("SOLVEX_CLIENT_KEYS contains an invalid key ID")
        if not isinstance(entry, dict) or set(entry) != {"secret", "role"}:
            raise RuntimeError(f"SOLVEX_CLIENT_KEYS entry {key_id!r} must have secret and role")
        secret = entry["secret"]
        role = entry["role"]
        if not isinstance(role, str) or role not in ALLOWED_ROLES:
            raise RuntimeError(f"SOLVEX_CLIENT_KEYS entry {key_id!r} has an invalid role")
        if not isinstance(secret, str) or not re.fullmatch(r"[0-9a-fA-F]{64,}", secret) or len(secret) % 2:
            raise RuntimeError(f"SOLVEX_CLIENT_KEYS entry {key_id!r} needs a hex secret of at least 32 bytes")
        secret_bytes = bytes.fromhex(secret)
        if secret_bytes in seen_secrets:
            raise RuntimeError("Each SolveX client must have a unique secret")
        seen_secrets.add(secret_bytes)
        clients[key_id] = Principal(key_id, role, secret_bytes)
    return clients


def _http_error(status_code: int, code: str, message: str, **headers: str) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message},
        headers=headers or None,
    )


def _canonical_message(
    method: str,
    path: str,
    timestamp: str,
    nonce: str,
    idempotency_key: str,
    body: bytes,
) -> bytes:
    body_digest = hashlib.sha256(body).hexdigest()
    canonical = "\n".join(
        (method.upper(), path, timestamp, nonce, idempotency_key, body_digest)
    )
    return canonical.encode("utf-8")


def create_signature(
    secret: bytes,
    method: str,
    path: str,
    timestamp: str,
    nonce: str,
    idempotency_key: str,
    body: bytes,
) -> str:
    """Create the lowercase-hex signature used by browser and service clients."""
    return hmac.new(
        secret,
        _canonical_message(method, path, timestamp, nonce, idempotency_key, body),
        hashlib.sha256,
    ).hexdigest()


def _limit_for_role(role: str) -> int:
    setting = {
        "device": "SOLVEX_DEVICE_RATE_LIMIT_PER_MINUTE",
        "operator": "SOLVEX_OPERATOR_RATE_LIMIT_PER_MINUTE",
        "gateway": "SOLVEX_GATEWAY_RATE_LIMIT_PER_MINUTE",
    }[role]
    default = 30 if role in {"device", "gateway"} else 120
    try:
        value = int(os.environ.get(setting, str(default)))
    except ValueError as exc:
        raise RuntimeError(f"{setting} must be a positive integer") from exc
    if value < 1:
        raise RuntimeError(f"{setting} must be a positive integer")
    return value


def _signature_age() -> int:
    try:
        value = int(os.environ.get("SOLVEX_SIGNATURE_MAX_AGE_SECONDS", "300"))
    except ValueError as exc:
        raise RuntimeError("SOLVEX_SIGNATURE_MAX_AGE_SECONDS must be a positive integer") from exc
    if value < 1 or value > 3600:
        raise RuntimeError("SOLVEX_SIGNATURE_MAX_AGE_SECONDS must be between 1 and 3600")
    return value


def validate_security_settings() -> None:
    load_client_keys()
    _signature_age()
    for role in ALLOWED_ROLES:
        _limit_for_role(role)


def _apply_rate_limit(bucket: str, limit: int) -> None:
    retry_after = storage.hit_rate_limit(bucket, limit, window_seconds=60)
    if retry_after:
        raise _http_error(
            429,
            "rate_limit_exceeded",
            "Too many requests. Retry after the supplied delay.",
            **{"Retry-After": str(retry_after)},
        )


def verify_signed_values(
    *,
    method: str,
    path: str,
    headers: Mapping[str, str],
    body: bytes,
    client_ip: str,
    allowed_roles: Iterable[str] | None = None,
) -> Principal:
    """Verify one signed request, freshness, one-time nonce, and per-client rate."""
    _apply_rate_limit(f"ip:{client_ip}", 120)
    clients = load_client_keys()
    key_id = headers.get(SIGNATURE_HEADERS["key_id"], "")
    principal = clients.get(key_id)
    if principal is None:
        logger.warning("Rejected request for unknown SolveX key ID")
        raise _http_error(401, "invalid_credentials", "Valid request credentials are required.")

    timestamp = headers.get(SIGNATURE_HEADERS["timestamp"], "")
    nonce = headers.get(SIGNATURE_HEADERS["nonce"], "")
    supplied_signature = headers.get(SIGNATURE_HEADERS["signature"], "")
    idempotency_key = headers.get("idempotency-key", "")
    if not re.fullmatch(r"[0-9]{1,12}", timestamp):
        raise _http_error(401, "invalid_signature", "The signed request is invalid.")
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,128}", nonce):
        raise _http_error(401, "invalid_signature", "The signed request is invalid.")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", supplied_signature):
        raise _http_error(401, "invalid_signature", "The signed request is invalid.")

    now = int(time.time())
    max_age = _signature_age()
    if abs(now - int(timestamp)) > max_age:
        raise _http_error(401, "expired_request", "The signed request timestamp is outside the allowed window.")

    expected = create_signature(
        principal.secret,
        method,
        path,
        timestamp,
        nonce,
        idempotency_key,
        body,
    )
    if not hmac.compare_digest(expected, supplied_signature.lower()):
        raise _http_error(401, "invalid_signature", "The signed request is invalid.")

    if not storage.claim_nonce(key_id, nonce, now + max_age * 2):
        raise _http_error(409, "replayed_request", "This signed request has already been used.")
    _apply_rate_limit(f"client:{key_id}", _limit_for_role(principal.role))
    if principal.role not in (set(allowed_roles) if allowed_roles is not None else ALLOWED_ROLES):
        raise _http_error(403, "insufficient_role", "This credential is not allowed to use this endpoint.")
    return principal


async def authenticate_request(request: Request, allowed_roles: Iterable[str]) -> Principal:
    body = await request.body()
    client_ip = request.client.host if request.client else "unknown"
    return verify_signed_values(
        method=request.method,
        path=request.url.path + (f"?{request.url.query}" if request.url.query else ""),
        headers=request.headers,
        body=body,
        client_ip=client_ip,
        allowed_roles=allowed_roles,
    )


def require_role(*roles: str):
    async def dependency(
        request: Request,
        _key_id: Annotated[
            str | None,
            Header(alias="X-SolveX-Key-Id", description="Required: configured client key ID."),
        ] = None,
        _timestamp: Annotated[
            str | None,
            Header(alias="X-SolveX-Timestamp", description="Required: Unix timestamp in seconds."),
        ] = None,
        _nonce: Annotated[
            str | None,
            Header(alias="X-SolveX-Nonce", description="Required: fresh random URL-safe nonce."),
        ] = None,
        _signature: Annotated[
            str | None,
            Header(alias="X-SolveX-Signature", description="Required: hex HMAC-SHA256 signature."),
        ] = None,
    ) -> Principal:
        return await authenticate_request(request, roles)

    return dependency
