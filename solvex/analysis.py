"""Shared severity and hospital recommendation helpers for the alert system."""

from typing import Literal, TypedDict


class SeverityResult(TypedDict):
    score: int
    level: Literal["red", "orange", "green"]
    reasons: list[str]


class HospitalRecommendation(TypedDict):
    name: str
    lat: float
    lng: float
    distance_km: float
    eta_min: int
    capabilities: list[str]
    why: str


class AnalysisResult(TypedDict):
    severity: SeverityResult
    hospitals: list[HospitalRecommendation]


def compute_severity(data: dict) -> SeverityResult:
    """Estimate an alert severity from sensor and victim-reported data.

    This is a triage aid for dispatcher review, not a medical diagnosis.
    """
    impact_g = float(data.get("impact_g") or 0)
    speed_before = float(data.get("speed_before") or 0)
    speed_after_value = data.get("speed_after")
    speed_after = float(speed_after_value) if speed_after_value is not None else None
    rollover = bool(data.get("rollover"))
    victims = max(1, int(data.get("victims") or 1))
    conscious = data.get("conscious")
    bleeding = data.get("bleeding")

    score = 0
    reasons: list[str] = []

    if impact_g >= 10:
        score += 45
        reasons.append("very high impact")
    elif impact_g >= 6:
        score += 28
        reasons.append("high impact")
    elif impact_g >= 3:
        score += 14
        reasons.append("moderate impact")

    if speed_before >= 80:
        score += 25
        reasons.append("high speed")
    elif speed_before >= 50:
        score += 15
        reasons.append("moderate speed")

    if speed_after is not None and speed_before >= 30 and speed_before - speed_after >= 25:
        score += 10
        reasons.append("major speed drop after impact")

    if rollover:
        score += 20
        reasons.append("rollover")

    if victims > 1:
        score += min(15, (victims - 1) * 8)
        reasons.append("multiple victims")

    if conscious is False:
        score += 10
        reasons.append("victim unconscious")

    if bleeding is True:
        score += 10
        reasons.append("bleeding reported")

    if score >= 70:
        level: Literal["red", "orange", "green"] = "red"
    elif score >= 35:
        level = "orange"
    else:
        level = "green"

    return {
        "score": min(score, 100),
        "level": level,
        "reasons": reasons or ["low-risk pattern"],
    }


def recommend_hospitals(_data: dict | None = None) -> list[HospitalRecommendation]:
    """Return a small set of realistic demo hospitals for the dashboard."""
    return [
        {
            "name": "University Hospital Center",
            "lat": 36.755,
            "lng": 3.061,
            "distance_km": 2.4,
            "eta_min": 8,
            "capabilities": ["trauma", "orthopedic", "ICU"],
            "why": "Nearest trauma center with emergency surgery capacity",
        },
        {
            "name": "Emergency Care Center",
            "lat": 36.770,
            "lng": 3.045,
            "distance_km": 4.1,
            "eta_min": 12,
            "capabilities": ["general surgery", "ambulance support"],
            "why": "Suitable for urgent stabilization and transfer",
        },
    ]
