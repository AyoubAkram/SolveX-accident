"""Provider-neutral parser for the versioned SolveX SMS fallback format."""

import re
import time

from solvex.contracts import AlertIn

SMS_PREFIX = "SX1"


def normalize_sender(sender: str) -> str:
    value = sender.strip()
    if value.startswith("00"):
        value = "+" + value[2:]
    value = re.sub(r"[\s().-]", "", value)
    if value.startswith("0"):
        value = "+213" + value[1:]
    elif value.startswith("213"):
        value = "+" + value
    elif not value.startswith("+"):
        value = "+" + value
    if not re.fullmatch(r"\+[1-9][0-9]{7,14}", value):
        raise ValueError("sender must be a valid international phone number")
    return value


def parse_sms(message: str, device_id: str, now_ms: int | None = None) -> AlertIn:
    """Parse `SX1|timestamp_ms|lat|lng|impact_g|rollover|speed_kmh|victims`.

    Old timestamps are retained for delayed SMS delivery; timestamps more than
    five minutes in the future are rejected.
    """
    try:
        message.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ValueError("SMS message must use ASCII characters") from exc
    if len(message.encode("ascii")) > 160:
        raise ValueError("SMS message exceeds the 160-byte limit")

    fields = message.split("|")
    if len(fields) != 8 or fields[0] != SMS_PREFIX:
        raise ValueError("message must use the SX1 versioned format")
    _, timestamp_text, lat_text, lng_text, impact_text, rollover_text, speed_text, victims_text = fields

    if not re.fullmatch(r"[0-9]{1,16}", timestamp_text):
        raise ValueError("timestamp_ms must be a positive Unix timestamp in milliseconds")
    timestamp_ms = int(timestamp_text)
    current_time_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    if timestamp_ms <= 0 or timestamp_ms > current_time_ms + 300_000:
        raise ValueError("timestamp_ms is invalid or too far in the future")
    if rollover_text not in {"0", "1"}:
        raise ValueError("rollover must be 0 or 1")
    if not re.fullmatch(r"[1-9][0-9]?", victims_text):
        raise ValueError("victims must be an integer from 1 to 50")
    if int(victims_text) > 50:
        raise ValueError("victims must be an integer from 1 to 50")

    try:
        payload = {
            "device_id": device_id,
            "lat": float(lat_text),
            "lng": float(lng_text),
            "timestamp": float(timestamp_ms),
            "source": "sms",
            "rollover": rollover_text == "1",
            "victims": int(victims_text),
        }
        if impact_text != "-":
            payload["impact_g"] = float(impact_text)
        if speed_text != "-":
            payload["speed_before"] = float(speed_text)
        return AlertIn.model_validate(payload)
    except (ValueError, TypeError) as exc:
        raise ValueError("SMS contains an invalid alert field") from exc
