"""The JSON contract (docs/api-contract.md). frontend/src/types/contract.ts mirrors it."""

from enum import Enum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_MESSAGE_CHARS = 2000


class Status(str, Enum):
    resolved = "resolved"
    failed = "failed"
    awaiting = "awaiting"


class Resolution(str, Enum):
    exchange = "exchange"
    refund = "refund"
    none = "none"


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: UUID | None = Field(None, description="Omit to start a new conversation.")
    message: str = Field(..., min_length=1, max_length=MAX_MESSAGE_CHARS)

    @field_validator("message")
    @classmethod
    def not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("message must not be blank")
        return v.strip()


class ToolUsed(BaseModel):
    name: str
    status: Literal["success", "error"]


class ResolutionData(BaseModel):
    order_id: str | None = None
    resolution: Resolution = Resolution.none
    refund_reference: str | None = None
    escalation_ticket: str | None = None
    sources: list[str] = []   # receipt passages behind an answer, e.g. "ORD-1003.pdf#page=1"


class SuggestedAction(BaseModel):
    label: str
    value: str


class ChatResponse(BaseModel):
    session_id: UUID
    status: Status
    reply: str
    toolsUsed: list[ToolUsed] = []
    data: ResolutionData = ResolutionData()
    suggestedActions: list[SuggestedAction] = []


class ErrorCode(str, Enum):
    VALIDATION_ERROR = "VALIDATION_ERROR"
    SESSION_NOT_FOUND = "SESSION_NOT_FOUND"
    SESSION_BUSY = "SESSION_BUSY"
    RATE_LIMITED = "RATE_LIMITED"
    MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
    UPSTREAM_UNAVAILABLE = "UPSTREAM_UNAVAILABLE"
    UPSTREAM_TIMEOUT = "UPSTREAM_TIMEOUT"
    NOT_FOUND = "NOT_FOUND"
    INTERNAL_ERROR = "INTERNAL_ERROR"


# Whether retrying the same request can succeed, and the HTTP status for each code.
RETRYABLE = {
    ErrorCode.VALIDATION_ERROR: (False, 400),
    ErrorCode.SESSION_NOT_FOUND: (False, 404),
    ErrorCode.NOT_FOUND: (False, 404),
    ErrorCode.SESSION_BUSY: (True, 409),
    ErrorCode.RATE_LIMITED: (True, 429),
    ErrorCode.INTERNAL_ERROR: (True, 500),
    ErrorCode.UPSTREAM_UNAVAILABLE: (True, 502),
    ErrorCode.MODEL_UNAVAILABLE: (True, 503),
    ErrorCode.UPSTREAM_TIMEOUT: (True, 504),
}


class ErrorBody(BaseModel):
    code: ErrorCode
    message: str
    retryable: bool
    request_id: str | None = None


class ErrorEnvelope(BaseModel):
    error: ErrorBody


# --- Server-Sent Events (POST /v1/chat/stream) --------------------------------

class SessionEvent(BaseModel):
    session_id: UUID


class StatusEvent(BaseModel):
    tool: str
    message: str


class ToolResultEvent(BaseModel):
    tool: str
    status: Literal["success", "error"]


class Turn(BaseModel):
    role: Literal["customer", "agent"]
    text: str


class SessionView(BaseModel):
    session_id: UUID
    turns: list[Turn]
    data: ResolutionData
