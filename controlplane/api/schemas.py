"""Model Pydantic (T2.x) — nama kelas = 04-api-spec.md §3.

Semua enum pakai Literal identik dengan CHECK DDL (03-database-schema.md §1).
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")

TargetStatus = Literal["queued", "active", "blocked", "completed", "quarantined"]
Platform = Literal["hackerone", "bugcrowd", "yeswehack", "intigriti", "vdp", "independent", "internal"]
AssetType = Literal["web", "api", "mobile", "cidr"]
AreaStatus = Literal["pending", "probed", "closed", "blocked"]
GateName = Literal["registration_captcha", "exploit_verification", "scope_expansion"]
RequiredAction = Literal["manual_token_input", "approve_scope", "confirm_poc"]
ApprovalStatus = Literal["pending", "approved", "rejected"]
Severity = Literal["low", "medium", "high", "critical"]
FindingStatus = Literal["draft", "verifying", "valid", "invalid", "submitted"]
EventSeverity = Literal["info", "warn", "error", "critical"]
RunRole = Literal["worker", "verifier"]
RunStatus = Literal["running", "succeeded", "failed", "timeout", "killed", "orphaned"]


class TargetIn(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    program_name: str
    platform: Platform
    asset_type: AssetType
    primary_host: str
    in_scope_hosts: list[str]
    login_required: bool = False
    login_gate_note: str | None = None
    max_attempts: int = Field(default=3, ge=1)


class TargetUpdate(BaseModel):
    in_scope_hosts: list[str] | None = None
    max_attempts: int | None = Field(default=None, ge=1)
    login_gate_note: str | None = None


class Target(BaseModel):
    id: str
    program_name: str
    platform: Platform
    asset_type: AssetType
    primary_host: str
    in_scope_hosts: list[str]
    status: TargetStatus
    login_required: bool
    login_gate_note: str | None
    attempt_count: int
    max_attempts: int
    last_attempt_at: str | None
    quarantine_reason: str | None
    quarantined_at: str | None
    created_at: str
    updated_at: str
    areas_total: int
    areas_closed: int
    progress_pct: float
    pending_gate_id: str | None


class AreaIn(BaseModel):
    id: str
    scope: str
    bug_classes: list[str]


class AreaUpdate(BaseModel):
    status: AreaStatus
    blocker_reason: str | None = None
    verdict: str | None = None


class Area(BaseModel):
    id: str
    target_id: str
    scope: str
    bug_classes: list[str]
    status: AreaStatus
    blocker_reason: str | None
    verdict: str | None
    updated_at: str


class GateCheckOut(BaseModel):
    decision: Literal["allow", "hold", "deny"]
    reason_code: str
    message: str
    retry_after_seconds: int | None = None


class ApprovalIn(BaseModel):
    target_id: str
    gate_name: GateName
    required_action: RequiredAction
    context_data: dict | None = None


class ApprovalResolveIn(BaseModel):
    decision: Literal["approved", "rejected"]
    resolution_data: dict | None = None


class Approval(BaseModel):
    id: str
    target_id: str
    gate_name: GateName
    required_action: RequiredAction
    status: ApprovalStatus
    context_data: dict | None
    resolution_data: dict | None
    created_at: str
    resolved_at: str | None


class FindingIngestIn(BaseModel):
    target_id: str
    area_id: str | None = None
    title: str
    bug_class: str
    severity: Severity
    poc_markdown: str
    raw_request_response: str | None = None


class FindingStatusUpdate(BaseModel):
    status: FindingStatus
    verification_proof: str | None = None


class FindingSummary(BaseModel):
    id: str
    target_id: str
    area_id: str | None
    title: str
    bug_class: str
    severity: Severity
    status: FindingStatus
    created_at: str
    verified_at: str | None


class Finding(FindingSummary):
    poc_markdown: str
    raw_request_response: str | None
    verification_proof: str | None


class EventIn(BaseModel):
    target_id: str | None = None
    agent_id: str
    run_id: str | None = None
    event_type: str
    severity: EventSeverity = "info"
    payload: dict


class Event(BaseModel):
    id: int
    target_id: str | None
    agent_id: str
    run_id: str | None
    event_type: str
    severity: EventSeverity
    payload: dict
    created_at: str


class SwitchIn(BaseModel):
    key: Literal["scheduler_status", "kill_switch_active", "drain_mode"]
    value: int | str
    confirm: bool = False


class SwitchState(BaseModel):
    scheduler_status: Literal["active", "paused"]
    kill_switch_active: int
    drain_mode: int


class Run(BaseModel):
    id: str
    target_id: str
    role: RunRole
    pid: int | None
    pgid: int | None
    status: RunStatus
    exit_code: int | None
    started_at: str
    last_heartbeat_at: str | None
    ended_at: str | None
    end_reason: str | None


class UsageOut(BaseModel):
    window: str
    tokens_in: int
    tokens_out: int
    requests: int
    limit: int | None = None


class List(BaseModel):
    items: list
    total: int


class Error(BaseModel):
    error: dict


class HealthOut(BaseModel):
    status: str
    db: str
    orchestrator: dict
    version: str
