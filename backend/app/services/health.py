import math
from datetime import UTC, datetime
from statistics import quantiles
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import HealthProfile, HealthRecord


def serialize_record(record: HealthRecord) -> dict[str, Any]:
    return {
        "id": str(record.id),
        "record_type": record.record_type,
        "value": record.value_json,
        "unit": record.unit,
        "measured_at": record.measured_at.isoformat(),
        "source": record.source,
        "created_at": record.created_at.isoformat(),
    }


async def get_health_profile(session: AsyncSession, user_id: UUID) -> dict[str, Any]:
    profile = await session.get(HealthProfile, user_id)
    return {
        "user_id": str(user_id),
        "confirmed_fields": profile.confirmed_fields if profile else {},
        "source": "USER_PROFILE",
    }


async def list_health_records(
    session: AsyncSession,
    user_id: UUID,
    record_type: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    query = select(HealthRecord).where(HealthRecord.user_id == user_id)
    if record_type:
        query = query.where(HealthRecord.record_type == record_type)
    query = query.order_by(HealthRecord.measured_at.desc(), HealthRecord.id).limit(limit)
    records = (await session.scalars(query)).all()
    return [serialize_record(record) for record in records]


async def create_health_record(
    session: AsyncSession,
    user_id: UUID,
    *,
    record_type: str,
    value: dict[str, Any],
    unit: str | None,
    measured_at: datetime,
    idempotency_key: str,
    commit: bool = True,
) -> dict[str, Any]:
    values = {
        "user_id": user_id,
        "record_type": record_type,
        "value_json": value,
        "unit": unit,
        "measured_at": measured_at.astimezone(UTC),
        "source": "USER_INPUT",
        "idempotency_key": idempotency_key,
    }
    dialect = session.bind.dialect.name if session.bind is not None else ""
    if dialect == "postgresql":
        insert_statement = postgres_insert(HealthRecord).values(**values).on_conflict_do_nothing(
            constraint="uq_health_records_idempotency"
        ).returning(HealthRecord.id)
    elif dialect == "sqlite":
        insert_statement = sqlite_insert(HealthRecord).values(**values).on_conflict_do_nothing(
            index_elements=["user_id", "record_type", "idempotency_key"]
        ).returning(HealthRecord.id)
    else:
        raise RuntimeError(f"unsupported database dialect for idempotent health writes: {dialect}")
    inserted_id = await session.scalar(insert_statement)
    await session.flush()

    record = await session.scalar(
        select(HealthRecord).where(
            HealthRecord.user_id == user_id,
            HealthRecord.record_type == record_type,
            HealthRecord.idempotency_key == idempotency_key,
        )
    )
    if record is None:
        raise RuntimeError("Health record insert returned no row")

    if inserted_id is None:
        stored_measured_at = record.measured_at
        if stored_measured_at.tzinfo is None:
            stored_measured_at = stored_measured_at.replace(tzinfo=UTC)
        same_payload = (
            record.value_json == value
            and record.unit == unit
            and stored_measured_at.astimezone(UTC) == measured_at.astimezone(UTC)
        )
        if not same_payload:
            raise HTTPException(status_code=409, detail="idempotency key was already used for a different record")

    if commit:
        await session.commit()
    return serialize_record(record)


async def calculate_health_trend(
    session: AsyncSession,
    user_id: UUID,
    metric: str,
    start: datetime | None,
    end: datetime | None,
) -> dict[str, Any]:
    if metric not in {"weight", "sleep", "blood_pressure", "diet"}:
        raise HTTPException(status_code=422, detail="unsupported metric")

    query = select(HealthRecord).where(
        HealthRecord.user_id == user_id,
        HealthRecord.record_type == metric,
    )
    if start:
        query = query.where(HealthRecord.measured_at >= start)
    if end:
        query = query.where(HealthRecord.measured_at <= end)
    query = query.order_by(HealthRecord.measured_at, HealthRecord.id)
    records = (await session.scalars(query)).all()

    series = [serialize_record(record) for record in records]
    numeric_records: list[tuple[HealthRecord, float]] = []
    for record in records:
        raw_value = record.value_json.get("value")
        if isinstance(raw_value, (int, float)) and not isinstance(raw_value, bool) and math.isfinite(raw_value):
            numeric_records.append((record, float(raw_value)))
    numeric_values = [value for _, value in numeric_records]

    statistics: dict[str, float | None] = {"min": None, "max": None, "mean": None, "delta": None}
    if numeric_values:
        statistics = {
            "min": min(numeric_values),
            "max": max(numeric_values),
            "mean": sum(numeric_values) / len(numeric_values),
            "delta": numeric_values[-1] - numeric_values[0] if len(numeric_values) > 1 else 0.0,
        }

    units = {record.unit for record in records}
    unit = next(iter(units)) if len(units) == 1 else None
    consistent_weight_unit = metric == "weight" and len(units) == 1 and unit in {"kg", "lb"}
    warnings: list[str] = []
    if not records:
        warnings.append("no records in the requested range")
    if len(units) > 1:
        warnings.append("records use mixed units and were not aggregated")
    missing_unit_count = sum(record.unit is None for record in records) if metric == "weight" else 0
    if missing_unit_count:
        warnings.append(f"{missing_unit_count} weight records have no unit")
    if metric == "weight" and records and not consistent_weight_unit and len(units) <= 1 and not missing_unit_count:
        warnings.append("weight records use an unsupported unit and were not aggregated")
    if metric != "weight":
        warnings.append("descriptive numeric aggregation is currently implemented for weight only")
    missing_value_count = len(records) - len(numeric_records) if metric == "weight" else 0
    if missing_value_count:
        warnings.append(f"{missing_value_count} weight records have no usable numeric value")

    outlier_record_ids: list[str] = []
    if consistent_weight_unit and len(numeric_values) >= 4:
        first_quartile, _, third_quartile = quantiles(numeric_values, n=4, method="inclusive")
        interquartile_range = third_quartile - first_quartile
        lower_bound = first_quartile - 1.5 * interquartile_range
        upper_bound = third_quartile + 1.5 * interquartile_range
        outlier_record_ids = [
            str(record.id)
            for record, value in numeric_records
            if value < lower_bound or value > upper_bound
        ]
    if outlier_record_ids:
        warnings.append(
            f"{len(outlier_record_ids)} weight records fall outside the sample interquartile range; "
            "review the source values before interpreting them"
        )

    return {
        "metric": metric,
        "unit": unit,
        "range": {
            "start": start.isoformat() if start else None,
            "end": end.isoformat() if end else None,
        },
        "sample_count": len(records),
        "numeric_sample_count": len(numeric_records) if metric == "weight" else 0,
        "statistics": statistics if consistent_weight_unit else {
            "min": None,
            "max": None,
            "mean": None,
            "delta": None,
        },
        "series": series,
        "data_quality": {
            "missing_value_count": missing_value_count,
            "missing_unit_count": missing_unit_count,
            "outlier_record_ids": outlier_record_ids,
            "warnings": warnings,
        },
    }
