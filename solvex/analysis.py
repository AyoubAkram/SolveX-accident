"""Shared result shapes for the severity and hospital recommendation team.

The analysis algorithm is intentionally not implemented yet. Add pure
compute_severity() and recommend_hospitals() functions here, and keep source
hospital records in data/ so the backend can wire them into alert creation.
"""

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
