"""Short-lived, hospital-scoped sessions for the hospital dashboard."""

import hashlib
import hmac
import json
import os
import secrets
import threading
import time

SESSION_COOKIE = "solvex_hospital_session"
SESSION_SECONDS = 8 * 60 * 60
_sessions: dict[str, tuple[str, float, bool]] = {}
_lock = threading.Lock()


def _configured_access_codes() -> dict[str, str]:
    raw = os.environ.get("SOLVEX_HOSPITAL_ACCESS_CODES", "{}")
    try:
        configured = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError("SOLVEX_HOSPITAL_ACCESS_CODES must contain a JSON object") from exc
    if not isinstance(configured, dict):
        raise RuntimeError("SOLVEX_HOSPITAL_ACCESS_CODES must contain a JSON object")
    if any(
        not isinstance(name, str)
        or not name.strip()
        or not isinstance(code, str)
        or len(code) < 32
        for name, code in configured.items()
    ):
        raise RuntimeError("Each hospital dashboard access code must be at least 32 characters.")
    return configured


def verify_hospital_access_code(hospital_name: str, supplied_code: str) -> bool:
    access_codes = _configured_access_codes()
    configured_code = access_codes.get(hospital_name, "")
    supplied_digest = hashlib.sha256(supplied_code.encode("utf-8")).digest()
    configured_digest = hashlib.sha256(configured_code.encode("utf-8")).digest()
    matches = hmac.compare_digest(configured_digest, supplied_digest)
    return bool(configured_code) and matches


def hospital_demo_mode_enabled() -> bool:
    return os.environ.get("SOLVEX_HOSPITAL_DEMO_MODE", "false").strip().lower() == "true"


def verify_hospital_demo_code(supplied_code: str) -> bool:
    configured_code = os.environ.get("SOLVEX_HOSPITAL_DEMO_CODE", "demo123")
    if not configured_code:
        return False
    supplied_digest = hashlib.sha256(supplied_code.encode("utf-8")).digest()
    configured_digest = hashlib.sha256(configured_code.encode("utf-8")).digest()
    return hmac.compare_digest(configured_digest, supplied_digest)


def create_hospital_session(hospital_name: str, demo: bool = False) -> str:
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with _lock:
        _sessions[digest] = (hospital_name, time.time() + SESSION_SECONDS, demo)
    return token


def get_hospital_for_session(token: str | None) -> str | None:
    if not token:
        return None
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now = time.time()
    with _lock:
        for session_digest, (_, expires_at, _) in list(_sessions.items()):
            if expires_at <= now:
                _sessions.pop(session_digest, None)
        session = _sessions.get(digest)
    return session[0] if session else None


def is_hospital_demo_session(token: str | None) -> bool:
    if not token:
        return False
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with _lock:
        session = _sessions.get(digest)
    return bool(session and session[1] > time.time() and session[2])


def delete_hospital_session(token: str | None) -> None:
    if not token:
        return
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with _lock:
        _sessions.pop(digest, None)
