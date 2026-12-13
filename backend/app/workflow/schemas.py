from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class WorkflowRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoice_id: str = Field(..., min_length=1, max_length=64)
    correlation_id: str | None = Field(default=None, max_length=64)
    bank_account: str | None = Field(default=None, max_length=128)
    routing_code: str | None = Field(default=None, max_length=64)
    raw_notes: str | None = Field(default=None, max_length=2000)


class WorkflowRunResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoice_id: str
    status: str
    requires_hitl: bool
    reason_codes: list[str]
    approval_task_id: str | None


class ApprovalResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject", "request_info"]
    note: str = Field(default="", max_length=1000)


class ApprovalResolveResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    task_status: str
    invoice_id: str
    invoice_status: str


class ApprovalTaskItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    invoice_id: str
    invoice_number: str
    vendor_name: str
    amount: str
    currency: str
    reason_code: str
    task_status: str
    invoice_status: str