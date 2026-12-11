import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, NotRequired, TypedDict
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ToolInvocation
from app.schemas import RecordCreate
from app.services.health import (
    calculate_health_trend,
    create_health_record,
    get_health_profile,
    list_health_records,
)


class AgentToolContext(TypedDict):
    session: AsyncSession
    user_id: UUID
    run_id: UUID
    thread_id: UUID
    trace_id: UUID
    permission_scopes: set[str]
    pending_record_text: NotRequired[str]
    emit_event: NotRequired[Any]


class EmptyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HealthRecordsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    record_type: Literal["weight", "sleep", "blood_pressure", "diet"] | None = None
    limit: int = Field(default=100, ge=1, le=500)


class HealthTrendInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metric: Literal["weight", "sleep", "blood_pressure", "diet"]
    start: datetime | None = None
    end: datetime | None = None


class HealthRecordToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    record_type: Literal["weight", "sleep", "blood_pressure", "diet"]
    value: dict[str, Any]
    unit: str | None = Field(default=None, max_length=30)
    measured_at: datetime
    confirmed: Literal[True]


ToolHandler = Callable[[BaseModel, AgentToolContext], Awaitable[Any]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: type[BaseModel]
    permission_scope: str
    timeout_seconds: float
    idempotent: bool
    side_effect: bool
    audit_required: bool
    handler: ToolHandler


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, tool: ToolSpec) -> None:
        if tool.name in self._tools:
            raise ValueError(f"tool already registered: {tool.name}")
        self._tools[tool.name] = tool

    async def execute(self, name: str, arguments: dict[str, Any], context: AgentToolContext) -> Any:
        tool = self._tools.get(name)
        if tool is None:
            raise ValueError(f"tool is not allowlisted: {name}")
        if tool.permission_scope not in context["permission_scopes"]:
            raise PermissionError(f"tool permission denied: {tool.permission_scope}")
        started_at = datetime.now(UTC)
        emit_event = context.get("emit_event")
        input_hash = hashlib.sha256(
            json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
        ).hexdigest()
        validated_arguments: BaseModel | None = None
        try:
            validated_arguments = tool.input_schema.model_validate(arguments)
            trace_arguments = validated_arguments.model_dump(mode="json")
            if emit_event is not None:
                await emit_event("tool.started", {"tool_name": name, "arguments": trace_arguments})
            async with asyncio.timeout(tool.timeout_seconds):
                result = await tool.handler(validated_arguments, context)
        except Exception as error:
            if tool.audit_required:
                self._add_audit(
                    tool,
                    context,
                    input_hash,
                    started_at,
                    succeeded=False,
                    error_code="TOOL_TIMEOUT" if isinstance(error, TimeoutError) else type(error).__name__,
                )
            if emit_event is not None:
                await emit_event("tool.failed", {
                    "tool_name": name,
                    "arguments": validated_arguments.model_dump(mode="json") if validated_arguments else None,
                    "error_code": "TOOL_TIMEOUT" if isinstance(error, TimeoutError) else type(error).__name__,
                })
            raise
        if tool.audit_required:
            self._add_audit(tool, context, input_hash, started_at, succeeded=True)
        if emit_event is not None:
            await emit_event("tool.completed", {"tool_name": name, "arguments": trace_arguments})
        return result

    @staticmethod
    def _add_audit(
        tool: ToolSpec,
        context: AgentToolContext,
        input_hash: str,
        started_at: datetime,
        *,
        succeeded: bool,
        error_code: str | None = None,
    ) -> None:
        context["session"].add(ToolInvocation(
            user_id=context["user_id"],
            run_id=context["run_id"],
            thread_id=context["thread_id"],
            trace_id=context["trace_id"],
            tool_name=tool.name,
            permission_scope=tool.permission_scope,
            input_hash=input_hash,
            succeeded=succeeded,
            error_code=error_code,
            started_at=started_at,
            finished_at=datetime.now(UTC),
        ))


async def _get_profile(arguments: BaseModel, context: AgentToolContext) -> Any:
    return await get_health_profile(context["session"], context["user_id"])


async def _get_records(arguments: BaseModel, context: AgentToolContext) -> Any:
    data = arguments.model_dump()
    return await list_health_records(
        context["session"], context["user_id"], data["record_type"], data["limit"]
    )


async def _get_trends(arguments: BaseModel, context: AgentToolContext) -> Any:
    data = arguments.model_dump()
    return await calculate_health_trend(
        context["session"], context["user_id"], data["metric"], data["start"], data["end"]
    )


async def _record_health(arguments: BaseModel, context: AgentToolContext) -> Any:
    tool_input = HealthRecordToolInput.model_validate(arguments.model_dump())
    record_input = RecordCreate(
        **tool_input.model_dump(),
        idempotency_key=f"agent-run:{context['run_id']}",
    )
    return await create_health_record(
        context["session"],
        context["user_id"],
        record_type=record_input.record_type,
        value=record_input.value,
        unit=record_input.unit,
        measured_at=record_input.measured_at,
        idempotency_key=record_input.idempotency_key,
        commit=False,
    )


def build_tool_registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(ToolSpec(
        name="get_health_profile",
        description="Read the authenticated user's confirmed health profile.",
        input_schema=EmptyInput,
        permission_scope="health:read",
        timeout_seconds=5,
        idempotent=True,
        side_effect=False,
        audit_required=True,
        handler=_get_profile,
    ))
    registry.register(ToolSpec(
        name="get_health_records",
        description="Read health records belonging to the authenticated user.",
        input_schema=HealthRecordsInput,
        permission_scope="health:read",
        timeout_seconds=5,
        idempotent=True,
        side_effect=False,
        audit_required=True,
        handler=_get_records,
    ))
    registry.register(ToolSpec(
        name="get_health_trends",
        description="Calculate descriptive trends from the authenticated user's records.",
        input_schema=HealthTrendInput,
        permission_scope="health:read",
        timeout_seconds=10,
        idempotent=True,
        side_effect=False,
        audit_required=True,
        handler=_get_trends,
    ))
    registry.register(ToolSpec(
        name="record_health_record",
        description="Insert a user-confirmed health record for the authenticated user.",
        input_schema=HealthRecordToolInput,
        permission_scope="health:write",
        timeout_seconds=10,
        idempotent=True,
        side_effect=True,
        audit_required=True,
        handler=_record_health,
    ))
    return registry


TOOL_REGISTRY = build_tool_registry()
