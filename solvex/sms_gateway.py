"""Opt-in Twilio SMS delivery for verified hospital destinations."""

import base64
import logging
import os
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from fastapi import HTTPException

logger = logging.getLogger(__name__)
_COOLDOWN_SECONDS = 60
_lock = threading.Lock()
_attempts: dict[tuple[str, str], float] = {}
_delivered: dict[str, float] = {}


def claim_sms_attempt(alert_id: str, phone: str) -> str:
    """Claim a hospital attempt, enforcing a 60-second per-alert cooldown."""
    now = time.monotonic()
    with _lock:
        for key, attempted_at in list(_attempts.items()):
            if now - attempted_at >= _COOLDOWN_SECONDS:
                _attempts.pop(key, None)
        for key, delivered_at in list(_delivered.items()):
            if now - delivered_at >= _COOLDOWN_SECONDS:
                _delivered.pop(key, None)

        if alert_id in _delivered:
            return "delivered"
        key = (alert_id, phone)
        if key in _attempts:
            return "cooldown"
        _attempts[key] = now
        return "claimed"


def mark_sms_delivered(alert_id: str) -> None:
    with _lock:
        _delivered[alert_id] = time.monotonic()


def send_twilio_sms(phone: str, message: str) -> None:
    """Send one SMS using credentials configured only in the server environment."""
    if os.environ.get("SOLVEX_SMS_ENABLED", "false").strip().lower() != "true":
        raise HTTPException(503, "Hospital SMS is disabled.")

    account_sid = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
    auth_token = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
    from_number = os.environ.get("TWILIO_FROM_NUMBER", "").strip()
    if not account_sid or not auth_token or not from_number:
        raise HTTPException(503, "SMS provider credentials are not configured.")

    credentials = base64.b64encode(f"{account_sid}:{auth_token}".encode("utf-8")).decode("ascii")
    request = Request(
        f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/Messages.json",
        data=urlencode({"To": phone, "From": from_number, "Body": message}).encode("utf-8"),
        headers={
            "Authorization": f"Basic {credentials}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            if response.status < 200 or response.status >= 300:
                raise HTTPException(502, "SMS provider did not accept the message.")
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        logger.warning("Twilio SMS request failed (%s).", type(exc).__name__)
        raise HTTPException(502, "SMS provider did not accept the message.") from exc