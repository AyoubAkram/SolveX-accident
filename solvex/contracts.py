"""Validated request models and API data contracts."""

from typing import Literal, Optional

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator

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


class HospitalSmsRequest(BaseModel):
    alert_id: str = Field(min_length=1, max_length=64)


class HospitalLoginIn(BaseModel):
    hospital_name: str = Field(min_length=1, max_length=200)
    access_code: str = Field(min_length=1, max_length=256)


class SignupIn(BaseModel):
    username: str = Field(min_length=3, max_length=40)
    full_name: str = Field(min_length=1, max_length=120)
    password: SecretStr = Field(min_length=10, max_length=128)
    age: Optional[int] = Field(None, ge=1, le=120)
    blood_type: Optional[
        Literal["A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-", "unknown"]
    ] = None
    has_medical_condition: Optional[bool] = None
    medical_condition: Optional[str] = Field(None, max_length=300)
    medical_consent: bool = False
    emergency_contact_name: Optional[str] = Field(None, max_length=80)
    emergency_contact_phone: Optional[str] = Field(None, min_length=5, max_length=32)
    emergency_contact_relation: Optional[str] = Field(None, max_length=80)
    emergency_contact_consent: bool = False

    @field_validator("username", "full_name")
    @classmethod
    def trim_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Field cannot be blank")
        return normalized

    @field_validator("medical_condition")
    @classmethod
    def trim_medical_condition(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @field_validator(
        "emergency_contact_name",
        "emergency_contact_phone",
        "emergency_contact_relation",
    )
    @classmethod
    def trim_emergency_contact_fields(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @model_validator(mode="after")
    def validate_medical_condition(self):
        if self.medical_consent:
            if self.age is None or self.blood_type is None or self.has_medical_condition is None:
                raise ValueError("Age, blood type, and condition status are required with medical consent.")
            if self.has_medical_condition and not self.medical_condition:
                raise ValueError("Describe the medical condition or select No.")
            if not self.has_medical_condition and self.medical_condition:
                raise ValueError("Medical condition details require Yes.")
        elif self.age is not None or self.blood_type is not None or self.medical_condition:
            raise ValueError("Medical profile details require medical consent.")

        contact_fields = (
            self.emergency_contact_name,
            self.emergency_contact_phone,
            self.emergency_contact_relation,
        )
        if self.emergency_contact_consent and not all(contact_fields):
            raise ValueError(
                "Emergency contact name, phone, and relationship are required when saving the contact."
            )
        if not self.emergency_contact_consent and any(contact_fields):
            raise ValueError("Emergency contact details require emergency-contact consent.")
        return self


class ProfileUpdateIn(BaseModel):
    blood_type: Optional[
        Literal["A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-", "unknown"]
    ] = None
    medical_consent: bool = False
    emergency_contact_name: Optional[str] = Field(None, max_length=80)
    emergency_contact_phone: Optional[str] = Field(None, min_length=5, max_length=32)
    emergency_contact_relation: Optional[str] = Field(None, max_length=80)
    emergency_contact_consent: bool = False

    @field_validator(
        "emergency_contact_name",
        "emergency_contact_phone",
        "emergency_contact_relation",
    )
    @classmethod
    def trim_profile_contact_fields(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @model_validator(mode="after")
    def validate_profile_update(self):
        if self.medical_consent and self.blood_type is None:
            raise ValueError("Choose a blood type when saving it to your profile.")
        if not self.medical_consent and self.blood_type is not None:
            raise ValueError("Saving your blood type requires health-details consent.")

        contact_fields = (
            self.emergency_contact_name,
            self.emergency_contact_phone,
            self.emergency_contact_relation,
        )
        if self.emergency_contact_consent and not all(contact_fields):
            raise ValueError(
                "Emergency contact name, phone, and relationship are required when saving the contact."
            )
        if not self.emergency_contact_consent and any(contact_fields):
            raise ValueError("Saving emergency contact details requires contact-sharing consent.")
        if not self.medical_consent and not self.emergency_contact_consent:
            raise ValueError("Select which profile details you consent to save.")
        return self


class LoginIn(BaseModel):
    username: str = Field(min_length=3, max_length=40)
    password: SecretStr = Field(min_length=1, max_length=128)

    @field_validator("username")
    @classmethod
    def trim_username(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Username cannot be blank")
        return normalized
