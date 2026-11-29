"""Model Pydantic (T2.x) — nama kelas = 04-api-spec.md §3.

Semua enum pakai Literal identik dengan CHECK DDL (03-database-schema.md §1).
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, SecretStr

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")

TargetStatus = Literal["queued", "active", "blocked", "completed", "quarantined"]
Platform = Literal["hackerone", "bugcrowd", "yeswehack", "intigriti", "vdp", "independent", "internal"]
AssetType = Literal["web", "api", "mobile", "cidr"]
AreaStatus = Literal["pending", "probed", "closed", "blocked"]
GateName = Literal["registration_captcha", "exploit_verification", "scope_expansion"]
RequiredAction = Literal["manual_token_input", "approve_scope", "confirm_poc"]
ApprovalStatus = Literal["pending", "approved", "rejected"]
Severity = Literal["low", "medium", "high", "critical"]
FindingStatus = Literal["draft", "verifying", "valid", "invalid", "submitted",
                       "accepted", "duplicate", "out_of_scope"]
FindingCategory = Literal["valid", "invalid", "staging"]
EventSeverity = Literal["info", "warn", "error", "critical"]
RunRole = Literal["worker", "verifier"]
RunStatus = Literal["running", "succeeded", "failed", "timeout", "killed", "orphaned"]
# Agent runtime (03-database-schema.md §2, F-18/F-21).
ApiMode = Literal["chat_completions", "responses"]
Role = Literal["worker", "verifier", "judge", "triage"]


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
    priority: int | None = Field(default=None, ge=0, le=1000000)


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
    priority: int = 100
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
    dedup_key: str | None = None  # fingerprint bebas (host+path+param+class)


class FindingStatusUpdate(BaseModel):
    status: FindingStatus
    verification_proof: str | None = None
    category: FindingCategory | None = None


class FindingSummary(BaseModel):
    id: str
    target_id: str
    area_id: str | None
    title: str
    bug_class: str
    severity: Severity
    category: FindingCategory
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


# --- Agent runtime: provider, model, role settings (04-api-spec.md §3, §5) ---
# Aturan keras #6: `api_key` hanya *masuk* (write-only) lewat SecretStr —
# SecretStr membuat repr/model_dump tidak pernah memuat nilai mentah.


class ProviderIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    base_url: str = Field(min_length=1, pattern=r"^https?://")
    api_key: SecretStr = Field(min_length=1)
    api_mode: ApiMode = "chat_completions"


class ProviderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    base_url: str | None = Field(default=None, min_length=1, pattern=r"^https?://")
    api_key: SecretStr | None = Field(default=None, min_length=1)
    api_mode: ApiMode | None = None
    enabled: bool | None = None


class Provider(BaseModel):
    """Respons provider — TIDAK memuat `api_key` maupun `api_key_ref`."""

    id: str
    name: str
    base_url: str
    api_mode: ApiMode
    enabled: bool
    created_at: str
    updated_at: str


class ModelEntry(BaseModel):
    provider_id: str
    model_id: str
    context_length: int | None = None
    fetched_at: str


class ProviderTestOut(BaseModel):
    ok: bool
    latency_ms: int
    tested_at: str
    models: list[ModelEntry]


class RoleSettingIn(BaseModel):
    provider_id: str
    model_id: str = Field(min_length=1)
    temperature: float = Field(default=0.2, ge=0, le=2)
    max_steps: int = Field(default=60, ge=1)
    context_compact_ratio: float = Field(default=0.8, gt=0, le=1)


class RoleSetting(BaseModel):
    role: Role
    provider_id: str | None
    model_id: str | None
    temperature: float | None
    max_steps: int | None
    context_compact_ratio: float | None
    context_length: int | None
    updated_at: str | None
    applies_to: Literal["next_runs"] = "next_runs"


class AgentMessage(BaseModel):
    run_id: str
    seq: int
    role: Literal["system", "user", "assistant", "tool"]
    content: str | None
    tool_calls: list | None = None
    tool_call_id: str | None
    created_at: str


class ToolInvocation(BaseModel):
    run_id: str
    seq: int
    tool_name: Literal["run_tool", "http_request", "list_areas", "report_area",
                      "report_finding", "request_gate", "heartbeat", "finish"]
    args: dict
    target_host: str | None
    in_scope: bool | None
    exit_code: int | None
    output_excerpt: str | None
    duration_ms: int | None
    created_at: str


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
