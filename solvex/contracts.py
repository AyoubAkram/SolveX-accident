"""Validated request models and API data contracts."""

from typing import Literal, Optional

from pydantic import BaseModel, Field

Status = Literal["received", "dispatched", "arrived", "closed"]


class AlertIn(BaseModel):
    device_id: str = Field(min_length=1, max_length=64)
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    accuracy: Optional[float] = Field(None, ge=0)
    timestamp: Optional[float] = None
    source: Literal["sensor", "simulated", "manual", "sms", "bystander"] = "sensor"
    impact_g: Optional[float] = Field(None, ge=0, le=500)
    rollover: Optional[bool] = None
    speed_before: Optional[float] = Field(None, ge=0, le=400)
    speed_after: Optional[float] = Field(None, ge=0, le=400)
    detection_confidence: Optional[float] = Field(None, ge=0, le=1)
    detection_reason: Optional[str] = Field(None, max_length=500)
    conscious: Optional[bool] = None
    bleeding: Optional[bool] = None
    victims: int = Field(1, ge=1, le=50)
    heart_rate: Optional[int] = Field(None, ge=20, le=250)
    severity_level: Optional[Literal["red", "orange", "green"]] = None
    severity_score: Optional[int] = Field(None, ge=0, le=100)
    severity_reason: Optional[str] = Field(None, max_length=500)


class StatusUpdate(BaseModel):
    status: Status


class DetailsUpdate(BaseModel):
    """Details a victim or bystander adds after an alert is sent."""

    conscious: Optional[bool] = None
    bleeding: Optional[bool] = None
    victims: Optional[int] = Field(None, ge=1, le=50)
    heart_rate: Optional[int] = Field(None, ge=20, le=250)
