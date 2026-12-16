"""多 Agent 服务：声明式子 Agent 与流水线执行、workspace_rule、Owner 审核、HITL 与熔断联动。"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any

from core.agents.memory import DEFAULT_WORKSPACE, MemoryService, parse_time
from core.agents.models import (
    AgentDefinition,
    AgentPipelineDefinition,
    AgentPipelineRun,
    AgentRun,
    AgentRunStatus,
    AgentStatus,
    AgentStepResult,
    ApprovalKind,
    ApprovalRequest,
    ApprovalStatus,
    MemoryEntry,
    MemoryLayer,
    StepStatus,
    WorkspaceRule,
    new_id,
    utc_now,
)
from core.agents.store import AgentRuntimeStore
from core.agents.stores import AgentStore, WorkspaceRuleStore
from core.contract_validation import load_tool_whitelist
from core.errors import (
    ApprovalRequiredError,
    CircuitOpenError,
    ContractViolationError,
    InjectionBlockedError,
    PermissionDeniedError,
    PlatformError,
    ToolNotAllowedError,
)
from core.identity import Identity, LocalTokenIssuer
from core.security.service import SecurityService

OWNER_SUBJECT = "owner"

_TEMPLATE = re.compile(r"\{([A-Za-z0-9_.]+)\}")
_HITL_ACTIONS = frozenset({"pipeline_run", "quality_rule_upsert"})


@lru_cache(maxsize=1)
def _tool_requirements() -> dict[str, frozenset[str]]:
    whitelist = load_tool_whitelist()
    return {
        str(tool["name"]): frozenset(tool.get("required_scopes", []))
        for tool in whitelist.get("tools", [])
    }


def _resolve_path(path: str, context: dict[str, Any]) -> Any:
    current: Any = context
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif (
            isinstance(current, list)
            and part.isdigit()
            and int(part) < len(current)
        ):
            current = current[int(part)]
        else:
            raise PlatformError(
                f"参数模板缺少变量: {path}", code="AGENT_PARAM_MISSING"
            )
    return current


def _render_value(value: Any, context: dict[str, Any]) -> Any:
    if isinstance(value, str):
        return _TEMPLATE.sub(
            lambda match: str(_resolve_path(match.group(1), context)), value
        )
    if isinstance(value, list):
        return [_render_value(item, context) for item in value]
    if isinstance(value, dict):
        return {key: _render_value(item, context) for key, item in value.items()}
    return value


def _extract_fact_ids(result: Any) -> list[str]:
    if not isinstance(result, dict):
        return []
    facts = result.get("facts")
    if isinstance(facts, list):
        return [
            str(fact["fact_id"])
            for fact in facts
            if isinstance(fact, dict) and fact.get("fact_id")
        ]
    fact = result.get("fact")
    if isinstance(fact, dict) and fact.get("fact_id"):
        return [str(fact["fact_id"])]
    if result.get("fact_id"):
        return [str(result["fact_id"])]
    return []


def _extract_facts(result: Any) -> list[dict[str, Any]]:
    if not isinstance(result, dict):
        return []
    facts = result.get("facts")
    if isinstance(facts, list):
        return [fact for fact in facts if isinstance(fact, dict)]
    fact = result.get("fact")
    if isinstance(fact, dict):
        return [fact]
    return []


def _token_usage(result: Any) -> int:
    if isinstance(result, dict):
        budget = result.get("budget")
        if isinstance(budget, dict):
            used = budget.get("token_used")
            if isinstance(used, int) and not isinstance(used, bool) and used > 0:
                return used
        estimate = result.get("token_estimate")
        if isinstance(estimate, int) and not isinstance(estimate, bool):
            return max(0, estimate)
    text = json.dumps(result, ensure_ascii=False, default=str)
    return max(1, len(text) // 4)


class AgentService:
    def __init__(
        self,
        *,
        gateway: Any,
        audit: Any,
        agent_store: AgentStore | None = None,
        rule_store: WorkspaceRuleStore | None = None,
        runtime_store: AgentRuntimeStore | None = None,
        security_service: SecurityService | None = None,
        memory_service: MemoryService | None = None,
        quality_service: Any | None = None,
        pipeline_service: Any | None = None,
        token_issuer: LocalTokenIssuer | None = None,
    ) -> None:
        self._gateway = gateway
        self._audit = audit
        self._agents = agent_store or AgentStore()
        self._rules = rule_store or WorkspaceRuleStore()
        self._runtime = runtime_store or AgentRuntimeStore()
        self._security = security_service or SecurityService(audit=audit)
        self._memory = memory_service or MemoryService(
            audit=audit, store=self._runtime
        )
        self._quality = quality_service
        self._pipelines = pipeline_service
        self._issuer = token_issuer

    @property
    def agent_store(self) -> AgentStore:
        return self._agents

    @property
    def rule_store(self) -> WorkspaceRuleStore:
        return self._rules

    @property
    def runtime_store(self) -> AgentRuntimeStore:
        return self._runtime

    @property
    def memory_service(self) -> MemoryService:
        return self._memory

    @property
    def security_service(self) -> SecurityService:
        return self._security

    async def _audit_write(
        self,
        *,
        subject: str,
        tenant: str,
        tool: str,
        params: dict[str, Any],
        decision: str = "allow",
        reason: str = "",
        provenance_ids: list[str] | None = None,
    ) -> None:
        await self._audit.record(
            subject=subject,
            tenant=tenant,
            tool=tool,
            param_summary=params,
            decision=decision,
            reason=reason,
            provenance_ids=provenance_ids or [],
            duration_ms=0,
        )

    @staticmethod
    def _is_owner(caller: Identity) -> bool:
        return caller.subject == OWNER_SUBJECT

    # ---- 声明式定义查询 ----

    def list_agents(self) -> list[AgentDefinition]:
        return self._agents.list_agents()

    def get_agent(self, agent_id: str) -> AgentDefinition:
        agent = self._agents.get_agent(agent_id)
        if agent is None:
            raise PlatformError(f"Agent 不存在: {agent_id}", code="AGENT_NOT_FOUND")
        return agent

    def list_agent_pipelines(self) -> list[AgentPipelineDefinition]:
        return self._agents.list_pipelines()

    def get_agent_pipeline(self, pipeline_id: str) -> AgentPipelineDefinition:
        pipeline = self._agents.get_pipeline(pipeline_id)
        if pipeline is None:
            raise PlatformError(
                f"Agent 流水线不存在: {pipeline_id}",
                code="AGENT_PIPELINE_NOT_FOUND",
            )
        return pipeline

    def list_workspace_rules(self) -> list[WorkspaceRule]:
        return self._rules.list_rules()

    def get_workspace_rule(self, rule_id: str) -> WorkspaceRule:
        rule = self._rules.get_rule(rule_id)
        if rule is None:
            raise PlatformError(
                f"工作区规则不存在: {rule_id}", code="WORKSPACE_RULE_NOT_FOUND"
            )
        return rule

    # ---- Owner 审核：Agent / 流水线 / 工作区规则变更 ----

    async def _submit_config_change(
        self,
        *,
        caller: Identity,
        action: str,
        resource_type: str,
        resource_id: str,
        payload: dict[str, Any],
        owner: str,
        reason: str,
    ) -> ApprovalRequest:
        approval = ApprovalRequest(
            tenant=caller.tenant,
            kind=ApprovalKind.CONFIG_CHANGE,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            payload=payload,
            reason=reason,
            owner=owner or OWNER_SUBJECT,
            requested_by=caller.subject,
        )
        self._runtime.save_approval(approval)
        await self._audit_write(
            subject=caller.subject,
            tenant=caller.tenant,
            tool="approval_request",
            params={
                "approval_id": approval.approval_id,
                "action": action,
                "resource_type": resource_type,
                "resource_id": resource_id,
            },
            decision="deny",
            reason=f"待 Owner 审核: {approval.approval_id}",
            provenance_ids=[f"approval://{approval.approval_id}"],
        )
        return approval

    async def propose_agent(
        self, agent: AgentDefinition, *, caller: Identity, reason: str = ""
    ) -> dict[str, Any]:
        if self._is_owner(caller):
            stored = self._agents.upsert_agent(agent, actor=caller.subject)
            await self._audit_write(
                subject=caller.subject,
                tenant=caller.tenant,
                tool="agent_upsert",
                params={
                    "agent_id": stored.agent_id,
                    "revision": stored.revision,
                    "allowed_tools": stored.allowed_tools,
                },
                provenance_ids=[f"agent://{stored.agent_id}@r{stored.revision}"],
            )
            return {
                "status": "applied",
                "applied": True,
                "agent": stored.model_dump(mode="json"),
                "approval": None,
            }
        approval = await self._submit_config_change(
            caller=caller,
            action="agent_upsert",
            resource_type="agent",
            resource_id=agent.agent_id,
            payload=agent.model_dump(mode="json"),
            owner=agent.owner,
            reason=reason,
        )
        return {
            "status": "pending",
            "applied": False,
            "agent": None,
            "approval": approval.model_dump(mode="json"),
        }

    async def propose_agent_delete(
        self, agent_id: str, *, caller: Identity, reason: str = ""
    ) -> dict[str, Any]:
        existing = self.get_agent(agent_id)
        referenced = [
            pipeline.pipeline_id
            for pipeline in self._agents.list_pipelines()
            if any(step.agent_id == agent_id for step in pipeline.steps)
        ]
        if referenced:
            raise PlatformError(
                f"Agent {agent_id} 被流水线引用，禁止删除: {', '.join(sorted(referenced))}",
                code="AGENT_IN_USE",
            )
        if self._is_owner(caller):
            deleted = self._agents.delete_agent(agent_id)
            await self._audit_write(
                subject=caller.subject,
                tenant=caller.tenant,
                tool="agent_delete",
                params={"agent_id": agent_id, "deleted": deleted},
                provenance_ids=[f"agent://{agent_id}"],
            )
            return {
                "status": "applied",
                "applied": True,
                "agent": None,
                "approval": None,
            }
        approval = await self._submit_config_change(
            caller=caller,
            action="agent_delete",
            resource_type="agent",
            resource_id=agent_id,
            payload={},
            owner=existing.owner,
            reason=reason,
        )
        return {
            "status": "pending",
            "applied": False,
            "agent": None,
            "approval": approval.model_dump(mode="json"),
        }

    async def propose_agent_pipeline(
        self,
        pipeline: AgentPipelineDefinition,
        *,
        caller: Identity,
        reason: str = "",
    ) -> dict[str, Any]:
        if self._is_owner(caller):
            stored = self._agents.upsert_pipeline(pipeline, actor=caller.subject)
            await self._audit_write(
                subject=caller.subject,
                tenant=caller.tenant,
                tool="agent_pipeline_upsert",
                params={
                    "pipeline_id": stored.pipeline_id,
                    "revision": stored.revision,
                    "steps": [step.step_id for step in stored.steps],
                },
                provenance_ids=[
                    f"agent_pipeline://{stored.pipeline_id}@r{stored.revision}"
                ],
            )
            return {
                "status": "applied",
                "applied": True,
                "pipeline": stored.model_dump(mode="json"),
                "approval": None,
            }
        approval = await self._submit_config_change(
            caller=caller,
            action="agent_pipeline_upsert",
            resource_type="agent_pipeline",
            resource_id=pipeline.pipeline_id,
            payload=pipeline.model_dump(mode="json"),
            owner=pipeline.owner,
            reason=reason,
        )
        return {
            "status": "pending",
            "applied": False,
            "pipeline": None,
            "approval": approval.model_dump(mode="json"),
        }

    async def propose_agent_pipeline_delete(
        self, pipeline_id: str, *, caller: Identity, reason: str = ""
    ) -> dict[str, Any]:
        existing = self.get_agent_pipeline(pipeline_id)
        if self._is_owner(caller):
            deleted = self._agents.delete_pipeline(pipeline_id)
            await self._audit_write(
                subject=caller.subject,
                tenant=caller.tenant,
                tool="agent_pipeline_delete",
                params={"pipeline_id": pipeline_id, "deleted": deleted},
                provenance_ids=[f"agent_pipeline://{pipeline_id}"],
            )
            return {
                "status": "applied",
                "applied": True,
                "pipeline": None,
                "approval": None,
            }
        approval = await self._submit_config_change(
            caller=caller,
            action="agent_pipeline_delete",
            resource_type="agent_pipeline",
            resource_id=pipeline_id,
            payload={},
            owner=existing.owner,
            reason=reason,
        )
        return {
            "status": "pending",
            "applied": False,
            "pipeline": None,
            "approval": approval.model_dump(mode="json"),
        }

    async def propose_workspace_rule(
        self, rule: WorkspaceRule, *, caller: Identity, reason: str = ""
    ) -> dict[str, Any]:
        if self._is_owner(caller):
            stored = self._rules.upsert_rule(rule, actor=caller.subject)
            await self._audit_write(
                subject=caller.subject,
                tenant=caller.tenant,
                tool="workspace_rule_upsert",
                params={
                    "rule_id": stored.rule_id,
                    "workspace": stored.workspace,
                    "version": stored.version,
                },
                provenance_ids=[f"workspace_rule://{stored.rule_id}@v{stored.version}"],
            )
            return {
                "status": "applied",
                "applied": True,
                "rule": stored.model_dump(mode="json"),
                "approval": None,
            }
        approval = await self._submit_config_change(
            caller=caller,
            action="workspace_rule_upsert",
            resource_type="workspace_rule",
            resource_id=rule.rule_id,
            payload=rule.model_dump(mode="json"),
            owner=rule.owner,
            reason=reason,
        )
        return {
            "status": "pending",
            "applied": False,
            "rule": None,
            "approval": approval.model_dump(mode="json"),
        }

    async def propose_workspace_rule_delete(
        self, rule_id: str, *, caller: Identity, reason: str = ""
    ) -> dict[str, Any]:
        existing = self.get_workspace_rule(rule_id)
        if self._is_owner(caller):
            deleted = self._rules.delete_rule(rule_id)
            await self._audit_write(
                subject=caller.subject,
                tenant=caller.tenant,
                tool="workspace_rule_delete",
                params={"rule_id": rule_id, "deleted": deleted},
                provenance_ids=[f"workspace_rule://{rule_id}"],
            )
            return {
                "status": "applied",
                "applied": True,
                "rule": None,
                "approval": None,
            }
        approval = await self._submit_config_change(
            caller=caller,
            action="workspace_rule_delete",
            resource_type="workspace_rule",
            resource_id=rule_id,
            payload={},
            owner=existing.owner,
            reason=reason,
        )
        return {
            "status": "pending",
            "applied": False,
            "rule": None,
            "approval": approval.model_dump(mode="json"),
        }

    # ---- 审批查询与决策 ----

    def list_approvals(
        self, tenant: str, *, status: str | None = None
    ) -> list[ApprovalRequest]:
        return self._runtime.list_approvals(tenant, status=status)

    def get_approval(self, tenant: str, approval_id: str) -> ApprovalRequest:
        approval = self._runtime.get_approval(tenant, approval_id)
        if approval is None:
            raise PlatformError(
                f"审批申请不存在: {approval_id}", code="APPROVAL_NOT_FOUND"
            )
        return approval

    @staticmethod
    def _assert_approver(approval: ApprovalRequest, caller: Identity) -> None:
        if caller.subject not in {approval.owner, OWNER_SUBJECT}:
            raise PermissionDeniedError("只有 Owner 可以审批该申请")
        if caller.subject == approval.requested_by:
            raise PermissionDeniedError("不能审批自己提交的申请")

    def _prepare_config_approval(self, approval: ApprovalRequest) -> Any:
        action = approval.action
        payload = approval.payload
        if action == "agent_upsert":
            agent = AgentDefinition.model_validate(payload)
            if approval.resource_id and agent.agent_id != approval.resource_id:
                raise ContractViolationError("审批负载 agent_id 与资源不匹配")
            return agent
        if action == "agent_delete":
            if not approval.resource_id:
                raise ContractViolationError("缺少待删除 Agent ID")
            return None
        if action == "agent_pipeline_upsert":
            pipeline = AgentPipelineDefinition.model_validate(payload)
            if approval.resource_id and pipeline.pipeline_id != approval.resource_id:
                raise ContractViolationError("审批负载 pipeline_id 与资源不匹配")
            return pipeline
        if action == "agent_pipeline_delete":
            if not approval.resource_id:
                raise ContractViolationError("缺少待删除流水线 ID")
            return None
        if action == "workspace_rule_upsert":
            rule = WorkspaceRule.model_validate(payload)
            if approval.resource_id and rule.rule_id != approval.resource_id:
                raise ContractViolationError("审批负载 rule_id 与资源不匹配")
            return rule
        if action == "workspace_rule_delete":
            if not approval.resource_id:
                raise ContractViolationError("缺少待删除规则 ID")
            return None
        if action == "memory_share":
            content = str(payload.get("content") or "").strip()
            shared = payload.get("shared_workspaces") or []
            source_workspace = str(payload.get("source_workspace") or "").strip()
            if not content or not isinstance(shared, list) or not source_workspace:
                raise ContractViolationError("共享记忆审批负载不完整")
            return payload
        raise ContractViolationError(f"未知配置审批动作: {action}")

    async def _apply_config_approval(
        self, approval: ApprovalRequest, prepared: Any
    ) -> dict[str, Any]:
        actor = approval.decided_by or approval.requested_by
        action = approval.action
        if action == "agent_upsert":
            stored = self._agents.upsert_agent(prepared, actor=approval.requested_by)
            await self._audit_write(
                subject=actor,
                tenant=approval.tenant,
                tool="agent_upsert",
                params={
                    "agent_id": stored.agent_id,
                    "revision": stored.revision,
                    "approval_id": approval.approval_id,
                },
                provenance_ids=[f"agent://{stored.agent_id}@r{stored.revision}"],
            )
            return {"agent": stored.model_dump(mode="json")}
        if action == "agent_delete":
            agent_id = approval.resource_id
            stored = self._agents.get_agent(agent_id)
            if stored is None:
                raise PlatformError(f"Agent 不存在: {agent_id}", code="AGENT_NOT_FOUND")
            referenced = [
                pipeline.pipeline_id
                for pipeline in self._agents.list_pipelines()
                if any(step.agent_id == agent_id for step in pipeline.steps)
            ]
            if referenced:
                raise PlatformError(
                    f"Agent {agent_id} 被流水线引用，禁止删除: {', '.join(sorted(referenced))}",
                    code="AGENT_IN_USE",
                )
            deleted = self._agents.delete_agent(agent_id)
            await self._audit_write(
                subject=actor,
                tenant=approval.tenant,
                tool="agent_delete",
                params={"agent_id": agent_id, "approval_id": approval.approval_id},
                provenance_ids=[f"agent://{agent_id}"],
            )
            return {"deleted": deleted, "agent_id": agent_id}
        if action == "agent_pipeline_upsert":
            stored = self._agents.upsert_pipeline(
                prepared, actor=approval.requested_by
            )
            await self._audit_write(
                subject=actor,
                tenant=approval.tenant,
                tool="agent_pipeline_upsert",
                params={
                    "pipeline_id": stored.pipeline_id,
                    "revision": stored.revision,
                    "approval_id": approval.approval_id,
                },
                provenance_ids=[
                    f"agent_pipeline://{stored.pipeline_id}@r{stored.revision}"
                ],
            )
            return {"pipeline": stored.model_dump(mode="json")}
        if action == "agent_pipeline_delete":
            pipeline_id = approval.resource_id
            self.get_agent_pipeline(pipeline_id)
            deleted = self._agents.delete_pipeline(pipeline_id)
            await self._audit_write(
                subject=actor,
                tenant=approval.tenant,
                tool="agent_pipeline_delete",
                params={
                    "pipeline_id": pipeline_id,
                    "approval_id": approval.approval_id,
                },
                provenance_ids=[f"agent_pipeline://{pipeline_id}"],
            )
            return {"deleted": deleted, "pipeline_id": pipeline_id}
        if action == "workspace_rule_upsert":
            stored = self._rules.upsert_rule(prepared, actor=approval.requested_by)
            await self._audit_write(
                subject=actor,
                tenant=approval.tenant,
                tool="workspace_rule_upsert",
                params={
                    "rule_id": stored.rule_id,
                    "workspace": stored.workspace,
                    "version": stored.version,
                    "approval_id": approval.approval_id,
                },
                provenance_ids=[
                    f"workspace_rule://{stored.rule_id}@v{stored.version}"
                ],
            )
            return {"rule": stored.model_dump(mode="json")}
        if action == "workspace_rule_delete":
            rule_id = approval.resource_id
            self.get_workspace_rule(rule_id)
            deleted = self._rules.delete_rule(rule_id)
            await self._audit_write(
                subject=actor,
                tenant=approval.tenant,
                tool="workspace_rule_delete",
                params={"rule_id": rule_id, "approval_id": approval.approval_id},
                provenance_ids=[f"workspace_rule://{rule_id}"],
            )
            return {"deleted": deleted, "rule_id": rule_id}
        if action == "memory_share":
            payload = prepared
            entry = await self._memory.write_shared(
                tenant=approval.tenant,
                source_workspace=str(payload.get("source_workspace") or ""),
                content=str(payload.get("content") or ""),
                actor=approval.requested_by,
                approved_by=actor,
                shared_workspaces=list(payload.get("shared_workspaces") or []),
                data=dict(payload.get("data") or {}),
                tags=list(payload.get("tags") or []),
                importance=float(payload.get("importance", 0.5)),
                valid_from=parse_time(payload.get("valid_from")),
                valid_to=parse_time(payload.get("valid_to")),
                source_memory_id=str(payload.get("source_memory_id") or ""),
            )
            return {"memory": entry.model_dump(mode="json")}
        raise ContractViolationError(f"未知配置审批动作: {action}")

    async def approve(
        self, approval_id: str, *, caller: Identity, reason: str = ""
    ) -> ApprovalRequest:
        approval = self.get_approval(caller.tenant, approval_id)
        self._assert_approver(approval, caller)
        if approval.status is not ApprovalStatus.PENDING:
            raise PlatformError(
                f"审批申请已处理: {approval_id}", code="APPROVAL_CONFLICT"
            )
        prepared: Any = None
        if approval.kind is ApprovalKind.CONFIG_CHANGE:
            try:
                prepared = self._prepare_config_approval(approval)
            except Exception as exc:
                if isinstance(exc, PlatformError):
                    raise
                raise ContractViolationError(f"审批负载校验失败: {exc}") from exc
        now = utc_now()
        updated = approval.model_copy(
            update={
                "status": ApprovalStatus.APPROVED,
                "decided_by": caller.subject,
                "decided_at": now,
                "decision_reason": reason,
            }
        )
        claimed = self._runtime.decide_approval(
            approval_id,
            tenant=caller.tenant,
            document=updated.model_dump(mode="json"),
        )
        if not claimed:
            raise PlatformError(
                f"审批申请已被处理: {approval_id}", code="APPROVAL_CONFLICT"
            )
        if approval.kind is ApprovalKind.CONFIG_CHANGE:
            result = await self._apply_config_approval(updated, prepared)
            updated = updated.model_copy(
                update={"applied": True, "result": result}
            )
            self._runtime.update_approval(
                approval_id,
                tenant=caller.tenant,
                document=updated.model_dump(mode="json"),
            )
        await self._audit_write(
            subject=caller.subject,
            tenant=caller.tenant,
            tool="approval_approve",
            params={
                "approval_id": approval_id,
                "action": approval.action,
                "resource_id": approval.resource_id,
                "applied": updated.applied,
            },
            provenance_ids=[f"approval://{approval_id}"],
        )
        return updated

    async def reject(
        self, approval_id: str, *, caller: Identity, reason: str = ""
    ) -> ApprovalRequest:
        approval = self.get_approval(caller.tenant, approval_id)
        self._assert_approver(approval, caller)
        if approval.status is not ApprovalStatus.PENDING:
            raise PlatformError(
                f"审批申请已处理: {approval_id}", code="APPROVAL_CONFLICT"
            )
        now = utc_now()
        updated = approval.model_copy(
            update={
                "status": ApprovalStatus.REJECTED,
                "decided_by": caller.subject,
                "decided_at": now,
                "decision_reason": reason,
            }
        )
        claimed = self._runtime.decide_approval(
            approval_id,
            tenant=caller.tenant,
            document=updated.model_dump(mode="json"),
        )
        if not claimed:
            raise PlatformError(
                f"审批申请已被处理: {approval_id}", code="APPROVAL_CONFLICT"
            )
        await self._audit_write(
            subject=caller.subject,
            tenant=caller.tenant,
            tool="approval_reject",
            params={
                "approval_id": approval_id,
                "action": approval.action,
                "resource_id": approval.resource_id,
            },
            decision="allow",
            reason=reason,
            provenance_ids=[f"approval://{approval_id}"],
        )
        return updated

    # ---- 共享记忆提案（Owner 审核） ----

    async def propose_memory_share(
        self,
        *,
        caller: Identity,
        shared_workspaces: list[str],
        workspace: str = DEFAULT_WORKSPACE,
        memory_id: str | None = None,
        content: str | None = None,
        data: dict[str, Any] | None = None,
        tags: list[str] | None = None,
        importance: float = 0.5,
        reason: str = "",
    ) -> dict[str, Any]:
        if not isinstance(shared_workspaces, list) or not shared_workspaces:
            raise PlatformError(
                "shared_workspaces 必须为非空数组", code="INVALID_PARAMETER"
            )
        source_workspace = workspace
        source_memory_id = ""
        source_content = content or ""
        source_data = dict(data or {})
        source_tags = list(tags or [])
        source_importance = importance
        if memory_id:
            entry = await self._memory.get_entry(
                memory_id, tenant=caller.tenant, workspace=workspace
            )
            source_workspace = entry.workspace
            source_memory_id = entry.memory_id
            source_content = entry.content
            source_data = dict(entry.data)
            source_tags = list(entry.tags)
            source_importance = entry.importance
        if not source_content.strip():
            raise PlatformError("共享内容不能为空", code="INVALID_PARAMETER")
        if self._is_owner(caller):
            entry = await self._memory.write_shared(
                tenant=caller.tenant,
                source_workspace=source_workspace,
                content=source_content,
                actor=caller.subject,
                approved_by=caller.subject,
                shared_workspaces=shared_workspaces,
                data=source_data,
                tags=source_tags,
                importance=source_importance,
                source_memory_id=source_memory_id,
            )
            return {
                "status": "applied",
                "applied": True,
                "memory": entry.model_dump(mode="json"),
                "approval": None,
            }
        payload = {
            "source_workspace": source_workspace,
            "source_memory_id": source_memory_id,
            "content": source_content,
            "data": source_data,
            "tags": source_tags,
            "importance": source_importance,
            "shared_workspaces": list(shared_workspaces),
        }
        approval = await self._submit_config_change(
            caller=caller,
            action="memory_share",
            resource_type="memory",
            resource_id=memory_id or source_workspace,
            payload=payload,
            owner=OWNER_SUBJECT,
            reason=reason,
        )
        return {
            "status": "pending",
            "applied": False,
            "memory": None,
            "approval": approval.model_dump(mode="json"),
        }

    # ---- HITL 高风险动作 ----

    async def _execute_high_risk(
        self, action: str, params: dict[str, Any], *, caller: Identity
    ) -> dict[str, Any]:
        if action == "pipeline_run":
            if self._pipelines is None:
                raise PlatformError("管线服务未装配", code="PIPELINE_SERVICE_UNAVAILABLE")
            pipeline_id = str(params.get("pipeline_id") or "").strip()
            if not pipeline_id:
                raise PlatformError("pipeline_run 缺少 pipeline_id", code="INVALID_PARAMETER")
            run = await self._pipelines.run_pipeline(
                pipeline_id,
                tenant=caller.tenant,
                actor=caller.subject,
                logical_date=parse_time(params.get("logical_date")),
                idempotency_key=params.get("idempotency_key"),
            )
            return run.model_dump(mode="json")
        if action == "quality_rule_upsert":
            if self._quality is None:
                raise PlatformError("质量服务未装配", code="QUALITY_SERVICE_UNAVAILABLE")
            raw_rule = params.get("rule") if isinstance(params.get("rule"), dict) else params
            if not isinstance(raw_rule, dict):
                raise PlatformError(
                    "quality_rule_upsert 缺少规则定义", code="INVALID_PARAMETER"
                )
            rule = await self._quality.upsert_rule(
                dict(raw_rule), tenant=caller.tenant, actor=caller.subject
            )
            return rule.model_dump(mode="json")
        raise PlatformError(f"未知高风险动作: {action}", code="HITL_ACTION_UNKNOWN")

    async def execute_action(
        self,
        action: str,
        params: dict[str, Any] | None = None,
        *,
        caller: Identity,
        approval_id: str | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        if action not in _HITL_ACTIONS:
            raise PlatformError(
                f"未知高风险动作: {action}", code="HITL_ACTION_UNKNOWN"
            )
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise PlatformError("params 必须为对象", code="INVALID_PARAMETER")
        settings = self._security.settings
        requires_approval = (
            action in settings.hitl.require_approval_actions
            and not self._is_owner(caller)
        )
        if requires_approval:
            if approval_id:
                approval = self.get_approval(caller.tenant, approval_id)
                if (
                    approval.kind is not ApprovalKind.ACTION
                    or approval.action != action
                ):
                    raise PlatformError(
                        f"审批单与动作不匹配: {approval.action} != {action}",
                        code="APPROVAL_CONFLICT",
                    )
                if approval.status is not ApprovalStatus.APPROVED:
                    raise PlatformError(
                        f"审批尚未通过: {approval_id}",
                        code="APPROVAL_REQUIRED",
                    )
                if approval.applied:
                    raise PlatformError(
                        f"审批单已执行，禁止重复使用: {approval_id}",
                        code="APPROVAL_CONFLICT",
                    )
                result = await self._execute_high_risk(action, params, caller=caller)
                updated = approval.model_copy(
                    update={"applied": True, "result": result}
                )
                self._runtime.update_approval(
                    approval_id,
                    tenant=caller.tenant,
                    document=updated.model_dump(mode="json"),
                )
                await self._audit_write(
                    subject=caller.subject,
                    tenant=caller.tenant,
                    tool="hitl_action",
                    params={
                        "action": action,
                        "approval_id": approval_id,
                        "params": params,
                    },
                    provenance_ids=[f"approval://{approval_id}"],
                )
                return {
                    "status": "executed",
                    "action": action,
                    "approval_id": approval_id,
                    "approval": updated.model_dump(mode="json"),
                    "result": result,
                }
            approval = ApprovalRequest(
                tenant=caller.tenant,
                kind=ApprovalKind.ACTION,
                action=action,
                resource_type="action",
                resource_id=action,
                payload=params,
                reason=reason,
                owner=OWNER_SUBJECT,
                requested_by=caller.subject,
            )
            self._runtime.save_approval(approval)
            await self._audit_write(
                subject=caller.subject,
                tenant=caller.tenant,
                tool="approval_request",
                params={
                    "approval_id": approval.approval_id,
                    "action": action,
                    "kind": ApprovalKind.ACTION.value,
                },
                decision="deny",
                reason=f"高风险动作待 Owner 审批: {approval.approval_id}",
                provenance_ids=[f"approval://{approval.approval_id}"],
            )
            raise ApprovalRequiredError(approval.approval_id, action=action)
        result = await self._execute_high_risk(action, params, caller=caller)
        await self._audit_write(
            subject=caller.subject,
            tenant=caller.tenant,
            tool="hitl_action",
            params={"action": action, "params": params, "approval_id": approval_id},
            provenance_ids=[f"hitl://{action}"],
        )
        return {
            "status": "executed",
            "action": action,
            "approval_id": approval_id,
            "approval": None,
            "result": result,
        }

    # ---- 子 Agent 工具执行 ----

    def _issue_agent_token(self, tenant: str, agent: AgentDefinition) -> str:
        issuer = self._issuer or LocalTokenIssuer.from_env()
        identity = Identity(
            subject=f"agent:{agent.agent_id}",
            tenant=tenant,
            scopes=frozenset(agent.scopes),
            source="agent",
        )
        return issuer.issue(identity)

    async def _invoke_tool(
        self, tool: str, params: dict[str, Any], token: str
    ) -> dict[str, Any]:
        gateway = self._gateway
        if tool == "list_capabilities":
            return await gateway.list_capabilities(auth_token=token)
        if tool == "search_context":
            query = params.get("query")
            if not isinstance(query, str) or not query.strip():
                raise PlatformError(
                    "search_context 缺少 query", code="INVALID_PARAMETER"
                )
            budget = params.get("token_budget", 4000)
            if isinstance(budget, bool) or not isinstance(budget, int):
                raise PlatformError(
                    "token_budget 必须为整数", code="INVALID_PARAMETER"
                )
            return await gateway.search_context(
                query,
                auth_token=token,
                as_of=parse_time(params.get("as_of")),
                token_budget=budget,
            )
        if tool == "get_fact":
            return await gateway.get_fact(
                str(params.get("fact_id") or ""), auth_token=token
            )
        if tool == "explain_provenance":
            return await gateway.explain_provenance(
                str(params.get("fact_id") or ""), auth_token=token
            )
        if tool == "query_timeseries":
            return await gateway.query_timeseries(
                dict(params.get("entity_ref") or {}),
                str(params.get("metric_urn") or ""),
                dict(params.get("window") or {}),
                str(params.get("granularity") or "hour"),
                auth_token=token,
            )
        if tool == "describe_video":
            return await gateway.describe_video(
                str(params.get("video_ref") or ""),
                auth_token=token,
                time_range=params.get("time_range"),
                granularity=params.get("granularity"),
            )
        if tool == "replay_trajectory":
            return await gateway.replay_trajectory(
                str(params.get("trace_id") or ""),
                auth_token=token,
                step_range=params.get("step_range"),
            )
        raise ToolNotAllowedError(f"工具 {tool} 不在冻结 MCP 白名单中")

    def _rules_for_workspace(self, workspace: str) -> list[WorkspaceRule]:
        rules = [
            rule
            for rule in self._rules.list_rules()
            if rule.enabled and rule.workspace in (workspace, "*")
        ]
        rules.sort(key=lambda rule: (-rule.priority, rule.rule_id))
        return rules

    @staticmethod
    def _rule_summary(rule: WorkspaceRule) -> dict[str, Any]:
        return {
            "rule_id": rule.rule_id,
            "workspace": rule.workspace,
            "title": rule.title,
            "content": rule.content,
            "priority": rule.priority,
            "version": rule.version,
        }

    @staticmethod
    def _memory_summary(entry: MemoryEntry) -> dict[str, Any]:
        return {
            "memory_id": entry.memory_id,
            "layer": entry.layer.value,
            "workspace": entry.workspace,
            "key": entry.key,
            "content": entry.content,
            "tags": list(entry.tags),
            "version": entry.version,
        }

    @staticmethod
    def _elapsed_ms(started: float) -> int:
        return int((time.perf_counter() - started) * 1000)

    @staticmethod
    def _result_summary(
        result: Any, fact_ids: list[str], token_used: int
    ) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "fact_ids": fact_ids,
            "token_used": token_used,
        }
        if isinstance(result, dict):
            for key in (
                "package_id",
                "token_estimate",
                "fact_count",
                "total_steps",
                "step_count",
            ):
                if key in result:
                    summary[key] = result[key]
            facts = result.get("facts")
            if isinstance(facts, list):
                summary["fact_count"] = len(facts)
            budget = result.get("budget")
            if isinstance(budget, dict):
                summary["budget"] = budget
        return summary

    async def _run_step(
        self,
        *,
        tenant: str,
        actor: str,
        workspace: str,
        agent: AgentDefinition,
        step_id: str,
        tool: str,
        raw_params: dict[str, Any],
        context: dict[str, Any],
        tokens_so_far: int,
        token_budget: int,
        workspace_rule_ids: list[str],
        run_ref: str,
    ) -> tuple[AgentStepResult, int, bool]:
        started = time.perf_counter()
        settings = self._security.settings
        guard = self._security.guard()
        injection_reasons: list[str] = []

        def step(
            status: StepStatus,
            *,
            params: dict[str, Any] | None = None,
            result: dict[str, Any] | None = None,
            error: str = "",
            error_code: str = "",
            token_used: int = 0,
            fact_ids: list[str] | None = None,
            reasons: list[str] | None = None,
        ) -> AgentStepResult:
            payload = result or {}
            return AgentStepResult(
                step_id=step_id,
                agent_id=agent.agent_id,
                tool=tool,
                status=status,
                params=params or {},
                result=payload if status is StepStatus.SUCCEEDED else {},
                result_summary=self._result_summary(
                    payload, list(fact_ids or []), token_used
                ),
                error=error,
                error_code=error_code,
                duration_ms=self._elapsed_ms(started),
                token_used=token_used,
                fact_ids=list(fact_ids or []),
                workspace_rules=list(workspace_rule_ids),
                injection_reasons=list(reasons or []),
            )

        try:
            rendered = _render_value(raw_params, context)
            if not isinstance(rendered, dict):
                rendered = {}
        except PlatformError as exc:
            await self._audit_write(
                subject=actor,
                tenant=tenant,
                tool="agent_tool",
                params={
                    "run_ref": run_ref,
                    "step_id": step_id,
                    "agent_id": agent.agent_id,
                    "tool": tool,
                },
                decision="deny",
                reason=exc.message,
            )
            return step(StepStatus.FAILED, error=exc.message, error_code=exc.code), 0, True

        state = self._security.circuit_state(tenant, workspace)
        if state["open"]:
            message = (
                f"熔断已开启（workspace={workspace}, 因子={','.join(state['tripped_factors'])}）"
            )
            await self._audit_write(
                subject=actor,
                tenant=tenant,
                tool="agent_tool",
                params={
                    "run_ref": run_ref,
                    "step_id": step_id,
                    "agent_id": agent.agent_id,
                    "tool": tool,
                },
                decision="deny",
                reason=message,
            )
            return (
                step(StepStatus.SKIPPED, error=message, error_code="CIRCUIT_OPEN"),
                0,
                True,
            )

        pre_scan = guard.scan(
            {"objective": context.get("objective", ""), "params": rendered}
        )
        if pre_scan.flagged:
            injection_reasons = list(pre_scan.reasons)
            self._security.record_event(
                tenant,
                workspace,
                "injection",
                {
                    "agent_id": agent.agent_id,
                    "step_id": step_id,
                    "tool": tool,
                    "phase": "input",
                    "reasons": pre_scan.reasons,
                    "run_ref": run_ref,
                },
            )
            if settings.dual_engine.block_on_detection:
                message = "双引擎注入检测命中（输入），已阻断: " + ", ".join(pre_scan.reasons)
                await self._audit_write(
                    subject=actor,
                    tenant=tenant,
                    tool="agent_tool",
                    params={
                        "run_ref": run_ref,
                        "step_id": step_id,
                        "agent_id": agent.agent_id,
                        "tool": tool,
                    },
                    decision="deny",
                    reason=message,
                )
                return (
                    step(
                        StepStatus.DENIED,
                        params=rendered,
                        error=message,
                        error_code="INJECTION_BLOCKED",
                        reasons=injection_reasons,
                    ),
                    0,
                    True,
                )

        try:
            requirements = _tool_requirements()
            if tool not in requirements or tool not in agent.allowed_tools:
                raise ToolNotAllowedError(
                    f"工具 {tool} 不在 Agent {agent.agent_id} 的 allowed_tools 或 MCP 白名单中"
                )
            required_scopes = requirements[tool]
            missing = sorted(required_scopes - set(agent.scopes))
            if missing:
                raise PermissionDeniedError(
                    f"子 Agent {agent.agent_id} scope 不足以调用工具 {tool}: 缺少 {', '.join(missing)}"
                )
        except ToolNotAllowedError as exc:
            self._security.record_event(
                tenant,
                workspace,
                "permission_denied",
                {
                    "agent_id": agent.agent_id,
                    "step_id": step_id,
                    "tool": tool,
                    "code": exc.code,
                    "message": exc.message,
                    "run_ref": run_ref,
                },
            )
            await self._audit_write(
                subject=actor,
                tenant=tenant,
                tool="agent_tool",
                params={
                    "run_ref": run_ref,
                    "step_id": step_id,
                    "agent_id": agent.agent_id,
                    "tool": tool,
                },
                decision="deny",
                reason=exc.message,
            )
            return (
                step(
                    StepStatus.DENIED,
                    params=rendered,
                    error=exc.message,
                    error_code=exc.code,
                ),
                0,
                True,
            )
        except PermissionDeniedError as exc:
            self._security.record_event(
                tenant,
                workspace,
                "permission_denied",
                {
                    "agent_id": agent.agent_id,
                    "step_id": step_id,
                    "tool": tool,
                    "code": exc.code,
                    "message": exc.message,
                    "run_ref": run_ref,
                },
            )
            await self._audit_write(
                subject=actor,
                tenant=tenant,
                tool="agent_tool",
                params={
                    "run_ref": run_ref,
                    "step_id": step_id,
                    "agent_id": agent.agent_id,
                    "tool": tool,
                },
                decision="deny",
                reason=exc.message,
            )
            return (
                step(
                    StepStatus.DENIED,
                    params=rendered,
                    error=exc.message,
                    error_code=exc.code,
                ),
                0,
                True,
            )

        tool_token = self._issue_agent_token(tenant, agent)
        try:
            result = await self._invoke_tool(tool, rendered, tool_token)
        except InjectionBlockedError as exc:
            reasons = sorted(set(injection_reasons) | set(exc.reasons))
            self._security.record_event(
                tenant,
                workspace,
                "injection",
                {
                    "agent_id": agent.agent_id,
                    "step_id": step_id,
                    "tool": tool,
                    "phase": "gateway",
                    "reasons": reasons,
                    "run_ref": run_ref,
                },
            )
            await self._audit_write(
                subject=actor,
                tenant=tenant,
                tool="agent_tool",
                params={
                    "run_ref": run_ref,
                    "step_id": step_id,
                    "agent_id": agent.agent_id,
                    "tool": tool,
                },
                decision="deny",
                reason=exc.message,
            )
            return (
                step(
                    StepStatus.DENIED,
                    params=rendered,
                    error=exc.message,
                    error_code=exc.code,
                    reasons=reasons,
                ),
                0,
                True,
            )
        except PlatformError as exc:
            if exc.code in {"PERMISSION_DENIED", "TOOL_NOT_ALLOWED"}:
                self._security.record_event(
                    tenant,
                    workspace,
                    "permission_denied",
                    {
                        "agent_id": agent.agent_id,
                        "step_id": step_id,
                        "tool": tool,
                        "code": exc.code,
                        "message": exc.message,
                        "run_ref": run_ref,
                    },
                )
                status = StepStatus.DENIED
            else:
                status = StepStatus.FAILED
            await self._audit_write(
                subject=actor,
                tenant=tenant,
                tool="agent_tool",
                params={
                    "run_ref": run_ref,
                    "step_id": step_id,
                    "agent_id": agent.agent_id,
                    "tool": tool,
                },
                decision="deny",
                reason=exc.message,
            )
            return (
                step(
                    status,
                    params=rendered,
                    error=exc.message,
                    error_code=exc.code,
                ),
                0,
                True,
            )

        if not isinstance(result, dict):
            result = {"value": result}
        post_scan = guard.scan(result)
        if post_scan.flagged:
            reasons = sorted(set(injection_reasons) | set(post_scan.reasons))
            injection_reasons = reasons
            self._security.record_event(
                tenant,
                workspace,
                "injection",
                {
                    "agent_id": agent.agent_id,
                    "step_id": step_id,
                    "tool": tool,
                    "phase": "result",
                    "reasons": reasons,
                    "run_ref": run_ref,
                },
            )
            if settings.dual_engine.block_on_detection:
                message = "双引擎注入检测命中（返回），已阻断: " + ", ".join(reasons)
                await self._audit_write(
                    subject=actor,
                    tenant=tenant,
                    tool="agent_tool",
                    params={
                        "run_ref": run_ref,
                        "step_id": step_id,
                        "agent_id": agent.agent_id,
                        "tool": tool,
                    },
                    decision="deny",
                    reason=message,
                )
                return (
                    step(
                        StepStatus.DENIED,
                        params=rendered,
                        error=message,
                        error_code="INJECTION_BLOCKED",
                        reasons=reasons,
                    ),
                    0,
                    True,
                )

        fact_ids = _extract_fact_ids(result)
        token_used = _token_usage(result)
        if tokens_so_far + token_used > token_budget:
            message = (
                f"token 预算超限: 已用 {tokens_so_far} + 本次 {token_used} > 上限 {token_budget}"
            )
            self._security.record_event(
                tenant,
                workspace,
                "budget_exceeded",
                {
                    "agent_id": agent.agent_id,
                    "step_id": step_id,
                    "tool": tool,
                    "token_budget": token_budget,
                    "tokens_used": tokens_so_far + token_used,
                    "run_ref": run_ref,
                },
            )
            await self._audit_write(
                subject=actor,
                tenant=tenant,
                tool="agent_tool",
                params={
                    "run_ref": run_ref,
                    "step_id": step_id,
                    "agent_id": agent.agent_id,
                    "tool": tool,
                },
                decision="deny",
                reason=message,
            )
            return (
                step(
                    StepStatus.DENIED,
                    params=rendered,
                    result=result,
                    error=message,
                    error_code="BUDGET_EXCEEDED",
                    token_used=token_used,
                    fact_ids=fact_ids,
                    reasons=injection_reasons,
                ),
                0,
                True,
            )

        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="agent_tool",
            params={
                "run_ref": run_ref,
                "step_id": step_id,
                "agent_id": agent.agent_id,
                "tool": tool,
                "fact_ids": fact_ids,
            },
            provenance_ids=fact_ids,
        )
        return (
            step(
                StepStatus.SUCCEEDED,
                params=rendered,
                result=result,
                token_used=token_used,
                fact_ids=fact_ids,
                reasons=injection_reasons,
            ),
            token_used,
            False,
        )

    async def _load_memory_context(
        self, tenant: str, workspace: str, objective: str, session_id: str | None
    ) -> list[dict[str, Any]]:
        entries = await self._memory.search(
            tenant=tenant,
            workspace=workspace,
            query=objective,
            session_id=session_id,
            layers=[
                MemoryLayer.WORKING,
                MemoryLayer.LONG_TERM,
                MemoryLayer.SHARED,
            ],
            limit=5,
        )
        return [self._memory_summary(entry) for entry in entries]

    # ---- Agent 运行 ----

    async def run_agent(
        self,
        agent_id: str,
        *,
        objective: str,
        tenant: str,
        actor: str,
        tool: str | None = None,
        params: dict[str, Any] | None = None,
        token_budget: int = 8000,
        session_id: str | None = None,
    ) -> AgentRun:
        agent = self.get_agent(agent_id)
        if agent.status is not AgentStatus.ACTIVE:
            raise PlatformError(f"Agent 已禁用: {agent_id}", code="AGENT_DISABLED")
        if (
            isinstance(token_budget, bool)
            or not isinstance(token_budget, int)
            or token_budget <= 0
        ):
            raise PlatformError("token_budget 必须为正整数", code="INVALID_PARAMETER")
        workspace = agent.workspace
        started = utc_now()
        try:
            self._security.ensure_closed(tenant, workspace)
        except CircuitOpenError as exc:
            await self._audit_write(
                subject=actor,
                tenant=tenant,
                tool="agent_run",
                params={"agent_id": agent_id, "objective": objective[:200]},
                decision="deny",
                reason=exc.message,
            )
            raise
        rules = self._rules_for_workspace(workspace)
        rules_summary = [self._rule_summary(rule) for rule in rules]
        rule_ids = [rule.rule_id for rule in rules]
        memory_context = await self._load_memory_context(
            tenant, workspace, objective, session_id
        )
        selected_tool = tool or (
            "search_context"
            if "search_context" in agent.allowed_tools
            else agent.allowed_tools[0]
        )
        raw_params = dict(params or {})
        if selected_tool == "search_context" and "query" not in raw_params:
            raw_params["query"] = objective
        context: dict[str, Any] = {"objective": objective, **raw_params}
        run_ref = new_id("agent_run_ref")
        step_result, token_used, _ = await self._run_step(
            tenant=tenant,
            actor=actor,
            workspace=workspace,
            agent=agent,
            step_id="run",
            tool=selected_tool,
            raw_params=raw_params,
            context=context,
            tokens_so_far=0,
            token_budget=token_budget,
            workspace_rule_ids=rule_ids,
            run_ref=run_ref,
        )
        steps = [step_result]
        succeeded = step_result.status is StepStatus.SUCCEEDED
        facts = _extract_facts(step_result.result) if succeeded else []
        output: dict[str, Any] = {
            "agent_id": agent.agent_id,
            "objective": objective,
            "instructions": agent.instructions,
            "tool": selected_tool,
            "workspace_rule_ids": rule_ids,
            "facts": facts,
        }
        if succeeded:
            output["result"] = step_result.result
        run = AgentRun(
            tenant=tenant,
            agent_id=agent.agent_id,
            workspace=workspace,
            objective=objective,
            actor=actor,
            status=AgentRunStatus.SUCCEEDED if succeeded else AgentRunStatus.FAILED,
            tool=selected_tool,
            steps=steps,
            output=output,
            workspace_rules=rules_summary,
            workspace_rule_ids=rule_ids,
            memory_context=memory_context,
            token_budget=token_budget,
            tokens_used=token_used,
            error="" if succeeded else step_result.error,
            error_code="" if succeeded else step_result.error_code,
            circuit_state=self._security.circuit_state(tenant, workspace),
            started_at=started,
            finished_at=utc_now(),
        )
        self._runtime.save_run(run)
        await self._record_episodic(
            tenant=tenant,
            workspace=workspace,
            actor=f"agent:{agent.agent_id}",
            key=f"agent_run:{run.run_id}",
            content=(
                f"agent={agent.agent_id} objective={objective[:200]} "
                f"status={run.status.value} facts={len(facts)} error={run.error[:200]}"
            ),
            tags=["agent_run", agent.agent_id, run.status.value],
            source_run_id=run.run_id,
        )
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="agent_run",
            params={
                "run_id": run.run_id,
                "agent_id": agent.agent_id,
                "workspace": workspace,
                "tool": selected_tool,
                "status": run.status.value,
                "error_code": run.error_code,
                "tokens_used": run.tokens_used,
                "workspace_rule_ids": rule_ids,
            },
            decision="allow" if succeeded else "deny",
            reason=run.error,
            provenance_ids=step_result.fact_ids,
        )
        return run

    async def run_pipeline(
        self,
        pipeline_id: str,
        *,
        objective: str,
        tenant: str,
        actor: str,
        params: dict[str, Any] | None = None,
        token_budget: int = 8000,
        session_id: str | None = None,
    ) -> AgentPipelineRun:
        pipeline = self.get_agent_pipeline(pipeline_id)
        if not pipeline.enabled:
            raise PlatformError(
                f"Agent 流水线已禁用: {pipeline_id}", code="AGENT_PIPELINE_DISABLED"
            )
        if (
            isinstance(token_budget, bool)
            or not isinstance(token_budget, int)
            or token_budget <= 0
        ):
            raise PlatformError("token_budget 必须为正整数", code="INVALID_PARAMETER")
        workspace = pipeline.workspace
        started = utc_now()
        try:
            self._security.ensure_closed(tenant, workspace)
        except CircuitOpenError as exc:
            await self._audit_write(
                subject=actor,
                tenant=tenant,
                tool="agent_pipeline_run",
                params={"pipeline_id": pipeline_id, "objective": objective[:200]},
                decision="deny",
                reason=exc.message,
            )
            raise
        rules = self._rules_for_workspace(workspace)
        rules_summary = [self._rule_summary(rule) for rule in rules]
        rule_ids = [rule.rule_id for rule in rules]
        memory_context = await self._load_memory_context(
            tenant, workspace, objective, session_id
        )
        caller_params = dict(params or {})
        context: dict[str, Any] = {"objective": objective, **caller_params}
        context["steps"] = {}
        run_ref = new_id("agent_pipeline_run_ref")
        steps_out: list[AgentStepResult] = []
        collected_facts: list[dict[str, Any]] = []
        seen_fact_ids: set[str] = set()
        final_result: dict[str, Any] = {}
        tokens_used = 0
        stop = False
        for step in pipeline.steps:
            if stop:
                steps_out.append(
                    AgentStepResult(
                        step_id=step.step_id,
                        agent_id=step.agent_id,
                        tool=step.tool,
                        status=StepStatus.SKIPPED,
                        error="前序步骤失败，已跳过",
                        error_code="SKIPPED",
                        workspace_rules=list(rule_ids),
                    )
                )
                continue
            agent = self._agents.get_agent(step.agent_id)
            if agent is None:
                steps_out.append(
                    AgentStepResult(
                        step_id=step.step_id,
                        agent_id=step.agent_id,
                        tool=step.tool,
                        status=StepStatus.FAILED,
                        error=f"Agent 不存在: {step.agent_id}",
                        error_code="AGENT_NOT_FOUND",
                        workspace_rules=list(rule_ids),
                    )
                )
                stop = True
                continue
            if agent.status is not AgentStatus.ACTIVE:
                steps_out.append(
                    AgentStepResult(
                        step_id=step.step_id,
                        agent_id=step.agent_id,
                        tool=step.tool,
                        status=StepStatus.FAILED,
                        error=f"Agent 已禁用: {step.agent_id}",
                        error_code="AGENT_DISABLED",
                        workspace_rules=list(rule_ids),
                    )
                )
                stop = True
                continue
            step_result, token_used, step_stop = await self._run_step(
                tenant=tenant,
                actor=actor,
                workspace=workspace,
                agent=agent,
                step_id=step.step_id,
                tool=step.tool,
                raw_params=step.params,
                context=context,
                tokens_so_far=tokens_used,
                token_budget=token_budget,
                workspace_rule_ids=rule_ids,
                run_ref=run_ref,
            )
            tokens_used += token_used
            steps_out.append(step_result)
            if step_result.status is StepStatus.SUCCEEDED:
                context["steps"][step.step_id] = step_result.result
                context[f"step_{step.step_id}"] = step_result.result
                facts = _extract_facts(step_result.result)
                for fact in facts:
                    fact_id = str(fact.get("fact_id") or "")
                    if fact_id and fact_id not in seen_fact_ids:
                        seen_fact_ids.add(fact_id)
                        collected_facts.append(fact)
                if facts and not context.get("fact_id"):
                    first_id = str(facts[0].get("fact_id") or "")
                    if first_id:
                        context["fact_id"] = first_id
                final_result = step_result.result
            if step_stop:
                stop = True
        succeeded = bool(steps_out) and all(
            item.status is StepStatus.SUCCEEDED for item in steps_out
        )
        first_failure = next(
            (item for item in steps_out if item.status is not StepStatus.SUCCEEDED),
            None,
        )
        output: dict[str, Any] = {
            "pipeline_id": pipeline.pipeline_id,
            "objective": objective,
            "workspace_rule_ids": rule_ids,
            "steps": {item.step_id: item.result_summary for item in steps_out},
            "facts": collected_facts,
        }
        if succeeded and final_result:
            output["result"] = final_result
        run = AgentPipelineRun(
            tenant=tenant,
            pipeline_id=pipeline.pipeline_id,
            workspace=workspace,
            objective=objective,
            actor=actor,
            params=caller_params,
            status=AgentRunStatus.SUCCEEDED if succeeded else AgentRunStatus.FAILED,
            steps=steps_out,
            output=output,
            workspace_rules=rules_summary,
            workspace_rule_ids=rule_ids,
            memory_context=memory_context,
            token_budget=token_budget,
            tokens_used=tokens_used,
            error="" if succeeded else (first_failure.error if first_failure else ""),
            error_code=(
                "" if succeeded else (first_failure.error_code if first_failure else "")
            ),
            circuit_state=self._security.circuit_state(tenant, workspace),
            started_at=started,
            finished_at=utc_now(),
        )
        self._runtime.save_pipeline_run(run)
        await self._record_episodic(
            tenant=tenant,
            workspace=workspace,
            actor=f"agent_pipeline:{pipeline.pipeline_id}",
            key=f"agent_pipeline_run:{run.pipeline_run_id}",
            content=(
                f"pipeline={pipeline.pipeline_id} objective={objective[:200]} "
                f"status={run.status.value} facts={len(collected_facts)} error={run.error[:200]}"
            ),
            tags=["agent_pipeline_run", pipeline.pipeline_id, run.status.value],
            source_run_id=run.pipeline_run_id,
        )
        await self._audit_write(
            subject=actor,
            tenant=tenant,
            tool="agent_pipeline_run",
            params={
                "pipeline_run_id": run.pipeline_run_id,
                "pipeline_id": pipeline.pipeline_id,
                "workspace": workspace,
                "status": run.status.value,
                "error_code": run.error_code,
                "tokens_used": run.tokens_used,
                "workspace_rule_ids": rule_ids,
            },
            decision="allow" if succeeded else "deny",
            reason=run.error,
            provenance_ids=[fact_id for fact_id in sorted(seen_fact_ids)],
        )
        return run

    async def _record_episodic(
        self,
        *,
        tenant: str,
        workspace: str,
        actor: str,
        key: str,
        content: str,
        tags: list[str],
        source_run_id: str,
    ) -> None:
        await self._memory.write(
            tenant=tenant,
            workspace=workspace,
            layer=MemoryLayer.EPISODIC,
            content=content,
            actor=actor,
            key=key,
            tags=tags,
            importance=0.3,
            source_run_id=source_run_id,
        )

    def list_runs(
        self, tenant: str, *, agent_id: str | None = None
    ) -> list[AgentRun]:
        return self._runtime.list_runs(tenant, agent_id=agent_id)

    def get_run(self, tenant: str, run_id: str) -> AgentRun:
        run = self._runtime.get_run(tenant, run_id)
        if run is None:
            raise PlatformError(f"Agent 运行不存在: {run_id}", code="AGENT_RUN_NOT_FOUND")
        return run

    def list_pipeline_runs(
        self, tenant: str, *, pipeline_id: str | None = None
    ) -> list[AgentPipelineRun]:
        return self._runtime.list_pipeline_runs(tenant, pipeline_id=pipeline_id)

    def get_pipeline_run(self, tenant: str, run_id: str) -> AgentPipelineRun:
        run = self._runtime.get_pipeline_run(tenant, run_id)
        if run is None:
            raise PlatformError(
                f"Agent 流水线运行不存在: {run_id}",
                code="AGENT_PIPELINE_RUN_NOT_FOUND",
            )
        return run
