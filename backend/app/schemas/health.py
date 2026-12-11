from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class RecordCreate(BaseModel):
    record_type: Literal["weight", "sleep", "blood_pressure", "diet"]
    value: dict[str, Any]
    unit: str | None = Field(default=None, max_length=30)
    measured_at: datetime
    idempotency_key: str = Field(min_length=1, max_length=200)
    confirmed: bool = False

    @field_validator("measured_at")
    @classmethod
    def measured_at_requires_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("measured_at must include a timezone")
        return value

    @model_validator(mode="after")
    def validate_confirmed_record(self) -> "RecordCreate":
        if not self.confirmed:
            raise ValueError("health record must be explicitly confirmed")
        if self.record_type == "weight":
            raw = self.value.get("value")
            if not isinstance(raw, (int, float)) or isinstance(raw, bool) or raw <= 0:
                raise ValueError("weight value must be a positive number")
            if self.unit not in {"kg", "lb"}:
                raise ValueError("weight unit must be kg or lb")
        elif self.record_type == "sleep":
            duration = self.value.get("duration_minutes")
            has_duration = isinstance(duration, (int, float)) and not isinstance(duration, bool) and duration > 0
            has_interval = bool(self.value.get("start_at")) and bool(self.value.get("end_at"))
            if not (has_duration or has_interval):
                raise ValueError("sleep requires a positive duration_minutes or a start_at/end_at interval")
        elif self.record_type == "blood_pressure":
            systolic = self.value.get("systolic")
            diastolic = self.value.get("diastolic")
            values_are_positive = all(
                isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
                for value in (systolic, diastolic)
            )
            if not values_are_positive:
                raise ValueError("blood_pressure requires positive systolic and diastolic values")
            if self.unit != "mmHg":
                raise ValueError("blood_pressure unit must be mmHg")
        elif self.record_type == "diet":
            description = self.value.get("description")
            if not isinstance(description, str) or not description.strip():
                raise ValueError("diet requires a non-empty description")
        return self
