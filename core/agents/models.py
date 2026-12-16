"""多 Agent、工作区规则、Owner 审核与四层记忆模型。"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from functools import lru_cache
from typing import Any

from pydantic import Field, field_validator, model_validator

from core.contract_validation import load_tool_whitelist
from core.models import StrictModel, new_ulid

_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$"
_WORKSPACE_PATTERN = r"^(?:[a-z0-9][a-z0-9_-]{0,63}|\*)$"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}-{new_ulid()}"


@lru_cache(maxsize=1)
def _whitelist_tools() -> tuple[frozenset[str], frozenset[str]]:
    whitelist = load_tool_whitelist()
    allowed = frozenset(
        str(tool["name"]) for tool in whitelist.get("tools", [])
    )
    forbidden = frozenset(
        str(name) for name in whitelist.get("forbidden_tools", [])
    )
    return allowed, forbidden


class AgentStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class AgentRunStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class StepStatus(StrEnum):
    SUCCEEDED = "succeeded"
    DENIED = "denied"
    FAILED = "failed"
    SKIPPED = "skipped"


class ApprovalKind(StrEnum):
    CONFIG_CHANGE = "config_change"
    ACTION = "action"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class MemoryLayer(StrEnum):
    WORKING = "l1_working"
    EPISODIC = "l2_episodic"
    LONG_TERM = "l3_long_term"
    SHARED = "l4_shared"


class AgentDefinition(StrictModel):
    agent_id: str = Field(pattern=_ID_PATTERN, min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=256)
    description: str = ""
    role: str = Field(min_length=1, max_length=128)
    workspace: str = Field(pattern=_WORKSPACE_PATTERN, min_length=1)
    owner: str = Field(default="owner", min_length=1)
    status: AgentStatus = AgentStatus.ACTIVE
    allowed_tools: list[str]
    scopes: list[str] = Field(default_factory=list)
    instructions: str = ""
    tags: list[str] = Field(default_factory=list)
    revision: int = Field(default=1, ge=1)
    created_by: str = "system"
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @field_validator("workspace")
    @classmethod
    def _concrete_workspace(cls, value: str) -> str:
        if value == "*":
            raise ValueError("Agent 必须属于具体 workspace，禁止通配 *")
        return value

    @field_validator("allowed_tools")
    @classmethod
    def _valid_tools(cls, value: list[str]) -> list[str]:
        tools = [item.strip() for item in value]
        if not tools:
            raise ValueError("allowed_tools 不能为空")
        if len(set(tools)) != len(tools):
            raise ValueError("allowed_tools 不允许重复")
        allowed, forbidden = _whitelist_tools()
        for tool in tools:
            if tool in forbidden or tool not in allowed:
                raise ValueError(f"工具 {tool} 不在冻结 MCP 白名单中")
        return tools

    @field_validator("scopes")
    @classmethod
    def _valid_scopes(cls, value: list[str]) -> list[str]:
        scopes = [item.strip() for item in value]
        if len(set(scopes)) != len(scopes):
            raise ValueError("scopes 不允许重复")
        for scope in scopes:
            if not scope or ":" not in scope:
                raise ValueError(f"scope 格式非法: {scope}")
            prefix, _, action = scope.partition(":")
            if prefix == "admin" or action != "read":
                raise ValueError(f"子 Agent 只允许只读数据 scope，禁止提权: {scope}")
        return scopes

    @field_validator("tags")
    @classmethod
    def _unique_tags(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(item.strip() for item in value if item.strip()))


class AgentPipelineStep(StrictModel):
    step_id: str = Field(pattern=_ID_PATTERN, min_length=1, max_length=128)
    agent_id: str = Field(pattern=_ID_PATTERN, min_length=1, max_length=128)
    tool: str = Field(min_length=1, max_length=128)
    params: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tool")
    @classmethod
    def _valid_tool(cls, value: str) -> str:
        allowed, forbidden = _whitelist_tools()
        if value in forbidden or value not in allowed:
            raise ValueError(f"工具 {value} 不在冻结 MCP 白名单中")
        return value


class AgentPipelineDefinition(StrictModel):
    pipeline_id: str = Field(pattern=_ID_PATTERN, min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=256)
    description: str = ""
    workspace: str = Field(pattern=_WORKSPACE_PATTERN, min_length=1)
    steps: list[AgentPipelineStep] = Field(min_length=1)
    enabled: bool = True
    owner: str = "owner"
    revision: int = Field(default=1, ge=1)
    created_by: str = "system"
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @field_validator("workspace")
    @classmethod
    def _concrete_workspace(cls, value: str) -> str:
        if value == "*":
            raise ValueError("流水线必须属于具体 workspace，禁止通配 *")
        return value

    @field_validator("steps")
    @classmethod
    def _unique_steps(cls, value: list[AgentPipelineStep]) -> list[AgentPipelineStep]:
        seen: set[str] = set()
        for step in value:
            if step.step_id in seen:
                raise ValueError(f"步骤 ID 重复: {step.step_id}")
            seen.add(step.step_id)
        return value


class AgentDocument(StrictModel):
    version: str = "1.0.0"
    agents: list[AgentDefinition] = Field(default_factory=list)
    pipelines: list[AgentPipelineDefinition] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_consistency(self) -> "AgentDocument":
        agents: dict[str, AgentDefinition] = {}
        for agent in self.agents:
            if agent.agent_id in agents:
                raise ValueError(f"Agent ID 重复: {agent.agent_id}")
            agents[agent.agent_id] = agent
        pipeline_ids: set[str] = set()
        for pipeline in self.pipelines:
            if pipeline.pipeline_id in pipeline_ids:
                raise ValueError(f"流水线 ID 重复: {pipeline.pipeline_id}")
            pipeline_ids.add(pipeline.pipeline_id)
            for step in pipeline.steps:
                agent = agents.get(step.agent_id)
                if agent is None:
                    raise ValueError(
                        f"流水线 {pipeline.pipeline_id} 步骤 {step.step_id} "
                        f"引用不存在的 Agent: {step.agent_id}"
                    )
                if step.tool not in agent.allowed_tools:
                    raise ValueError(
                        f"流水线 {pipeline.pipeline_id} 步骤 {step.step_id} "
                        f"使用工具 {step.tool} 不在 Agent {step.agent_id} 的 allowed_tools 中"
                    )
        return self


class WorkspaceRule(StrictModel):
    rule_id: str = Field(pattern=_ID_PATTERN, min_length=1, max_length=128)
    workspace: str = Field(pattern=_WORKSPACE_PATTERN, min_length=1)
    title: str = Field(min_length=1, max_length=256)
    content: str = Field(min_length=1)
    priority: int = Field(default=0, ge=0, le=1000)
    enabled: bool = True
    owner: str = Field(default="owner", min_length=1)
    tags: list[str] = Field(default_factory=list)
    version: int = Field(default=1, ge=1)
    revision: int = Field(default=1, ge=1)
    created_by: str = "system"
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class WorkspaceRuleDocument(StrictModel):
    version: str = "1.0.0"
    rules: list[WorkspaceRule] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_ids(self) -> "WorkspaceRuleDocument":
        seen: set[str] = set()
        for rule in self.rules:
            if rule.rule_id in seen:
                raise ValueError(f"工作区规则 ID 重复: {rule.rule_id}")
            seen.add(rule.rule_id)
        return self


class ApprovalRequest(StrictModel):
    approval_id: str = Field(default_factory=lambda: new_id("apr"))
    tenant: str = Field(min_length=1)
    kind: ApprovalKind = ApprovalKind.CONFIG_CHANGE
    action: str = Field(min_length=1, max_length=128)
    resource_type: str = ""
    resource_id: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""
    owner: str = Field(default="owner", min_length=1)
    requested_by: str = Field(min_length=1)
    requested_at: datetime = Field(default_factory=utc_now)
    status: ApprovalStatus = ApprovalStatus.PENDING
    decided_by: str | None = None
    decided_at: datetime | None = None
    decision_reason: str = ""
    applied: bool = False
    result: dict[str, Any] = Field(default_factory=dict)


class AgentStepResult(StrictModel):
    step_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    tool: str = Field(min_length=1)
    status: StepStatus
    params: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] = Field(default_factory=dict)
    result_summary: dict[str, Any] = Field(default_factory=dict)
    error: str = ""
    error_code: str = ""
    duration_ms: int = 0
    token_used: int = 0
    fact_ids: list[str] = Field(default_factory=list)
    workspace_rules: list[str] = Field(default_factory=list)
    injection_reasons: list[str] = Field(default_factory=list)


class AgentRun(StrictModel):
    run_id: str = Field(default_factory=lambda: new_id("arun"))
    tenant: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    workspace: str = Field(min_length=1)
    objective: str = ""
    actor: str = "system"
    status: AgentRunStatus
    tool: str = ""
    steps: list[AgentStepResult] = Field(default_factory=list)
    output: dict[str, Any] = Field(default_factory=dict)
    workspace_rules: list[dict[str, Any]] = Field(default_factory=list)
    workspace_rule_ids: list[str] = Field(default_factory=list)
    memory_context: list[dict[str, Any]] = Field(default_factory=list)
    token_budget: int = Field(default=8000, ge=1)
    tokens_used: int = Field(default=0, ge=0)
    error: str = ""
    error_code: str = ""
    circuit_state: dict[str, Any] | None = None
    started_at: datetime = Field(default_factory=utc_now)
    finished_at: datetime = Field(default_factory=utc_now)


class AgentPipelineRun(StrictModel):
    pipeline_run_id: str = Field(default_factory=lambda: new_id("aprun"))
    tenant: str = Field(min_length=1)
    pipeline_id: str = Field(min_length=1)
    workspace: str = Field(min_length=1)
    objective: str = ""
    actor: str = "system"
    params: dict[str, Any] = Field(default_factory=dict)
    status: AgentRunStatus
    steps: list[AgentStepResult] = Field(default_factory=list)
    output: dict[str, Any] = Field(default_factory=dict)
    workspace_rules: list[dict[str, Any]] = Field(default_factory=list)
    workspace_rule_ids: list[str] = Field(default_factory=list)
    memory_context: list[dict[str, Any]] = Field(default_factory=list)
    token_budget: int = Field(default=8000, ge=1)
    tokens_used: int = Field(default=0, ge=0)
    error: str = ""
    error_code: str = ""
    circuit_state: dict[str, Any] | None = None
    started_at: datetime = Field(default_factory=utc_now)
    finished_at: datetime = Field(default_factory=utc_now)


class MemoryEntry(StrictModel):
    memory_id: str = Field(default_factory=lambda: new_id("mem"))
    tenant: str = Field(min_length=1)
    workspace: str = Field(min_length=1)
    layer: MemoryLayer
    session_id: str = ""
    key: str = ""
    content: str = Field(min_length=1)
    data: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    importance: float = Field(default=0.5, ge=0.0, le=1.0)
    ttl_seconds: int | None = Field(default=None, ge=1)
    expires_at: datetime | None = None
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    version: int = Field(default=1, ge=1)
    supersedes: str = ""
    created_by: str = "system"
    approved_by: str = ""
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    source_run_id: str = ""
    source_memory_id: str = ""
    source_workspace: str = ""
    shared_workspaces: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_entry(self) -> "MemoryEntry":
        if self.valid_from and self.valid_to and self.valid_to <= self.valid_from:
            raise ValueError("valid_to 必须晚于 valid_from")
        if self.layer is MemoryLayer.LONG_TERM and not self.key.strip():
            raise ValueError("L3 长期记忆必须指定非空 key")
        if self.layer is MemoryLayer.WORKING and not self.session_id.strip():
            raise ValueError("L1 工作记忆必须指定非空 session_id")
        if self.layer is MemoryLayer.SHARED:
            for workspace in self.shared_workspaces:
                if workspace != "*" and not _valid_slug(workspace):
                    raise ValueError(f"共享工作区标识非法: {workspace}")
            if not self.shared_workspaces:
                raise ValueError("L4 共享记忆必须指定 shared_workspaces")
        return self


def _valid_slug(value: str) -> bool:
    import re

    return bool(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", value))
