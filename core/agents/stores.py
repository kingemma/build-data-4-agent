"""声明式存储：Agent/流水线定义与 workspace_rule YAML，原子写回、版本递增、fail-closed。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from core.agents.models import (
    AgentDefinition,
    AgentDocument,
    AgentPipelineDefinition,
    WorkspaceRule,
    WorkspaceRuleDocument,
    utc_now,
)
from core.errors import ContractViolationError
from core.infra import env_keys

DEFAULT_AGENTS_PATH = (
    Path(__file__).resolve().parent.parent.parent / "config" / "agents.yaml"
)
DEFAULT_WORKSPACE_RULES_PATH = (
    Path(__file__).resolve().parent.parent.parent / "config" / "workspace_rules.yaml"
)


def resolve_agents_path(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path)
    override = os.getenv(env_keys.AGENTS_PATH)
    if override:
        return Path(override)
    return DEFAULT_AGENTS_PATH


def resolve_workspace_rules_path(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path)
    override = os.getenv(env_keys.WORKSPACE_RULES_PATH)
    if override:
        return Path(override)
    return DEFAULT_WORKSPACE_RULES_PATH


class AgentStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self._path = resolve_agents_path(path)

    @property
    def path(self) -> Path:
        return self._path

    def load_document(self) -> AgentDocument:
        if not self._path.exists():
            raise ContractViolationError(f"Agent 声明文件不存在: {self._path}")
        try:
            with self._path.open(encoding="utf-8") as handle:
                raw = yaml.safe_load(handle)
            return AgentDocument.model_validate(raw or {})
        except ContractViolationError:
            raise
        except Exception as exc:
            raise ContractViolationError(f"Agent 声明文件非法: {self._path}: {exc}") from exc

    def list_agents(self) -> list[AgentDefinition]:
        return list(self.load_document().agents)

    def get_agent(self, agent_id: str) -> AgentDefinition | None:
        for agent in self.load_document().agents:
            if agent.agent_id == agent_id:
                return agent
        return None

    def list_pipelines(self) -> list[AgentPipelineDefinition]:
        return list(self.load_document().pipelines)

    def get_pipeline(self, pipeline_id: str) -> AgentPipelineDefinition | None:
        for pipeline in self.load_document().pipelines:
            if pipeline.pipeline_id == pipeline_id:
                return pipeline
        return None

    def upsert_agent(
        self, agent: AgentDefinition, *, actor: str = "system"
    ) -> AgentDefinition:
        document = self.load_document()
        existing = next(
            (item for item in document.agents if item.agent_id == agent.agent_id),
            None,
        )
        now = utc_now()
        if existing is not None:
            updated = agent.model_copy(
                update={
                    "revision": existing.revision + 1,
                    "created_at": existing.created_at,
                    "created_by": existing.created_by,
                    "updated_at": now,
                }
            )
            candidate = [
                updated if item.agent_id == agent.agent_id else item
                for item in document.agents
            ]
            stored = updated
        else:
            created = agent.model_copy(
                update={
                    "revision": 1,
                    "created_by": (
                        agent.created_by
                        if agent.created_by and agent.created_by != "system"
                        else actor
                    ),
                    "created_at": agent.created_at or now,
                    "updated_at": now,
                }
            )
            candidate = [*document.agents, created]
            stored = created
        validated = self._validate(document, candidate, document.pipelines)
        self._write(validated.model_dump(mode="json"))
        return next(
            item for item in validated.agents if item.agent_id == stored.agent_id
        )

    def delete_agent(self, agent_id: str) -> bool:
        document = self.load_document()
        referenced = [
            pipeline.pipeline_id
            for pipeline in document.pipelines
            if any(step.agent_id == agent_id for step in pipeline.steps)
        ]
        if referenced:
            raise ContractViolationError(
                f"Agent {agent_id} 被流水线引用，禁止删除: {', '.join(sorted(referenced))}"
            )
        remaining = [item for item in document.agents if item.agent_id != agent_id]
        if len(remaining) == len(document.agents):
            return False
        validated = self._validate(document, remaining, document.pipelines)
        self._write(validated.model_dump(mode="json"))
        return True

    def upsert_pipeline(
        self, pipeline: AgentPipelineDefinition, *, actor: str = "system"
    ) -> AgentPipelineDefinition:
        document = self.load_document()
        existing = next(
            (
                item
                for item in document.pipelines
                if item.pipeline_id == pipeline.pipeline_id
            ),
            None,
        )
        now = utc_now()
        if existing is not None:
            updated = pipeline.model_copy(
                update={
                    "revision": existing.revision + 1,
                    "created_at": existing.created_at,
                    "created_by": existing.created_by,
                    "updated_at": now,
                }
            )
            candidate = [
                updated if item.pipeline_id == pipeline.pipeline_id else item
                for item in document.pipelines
            ]
            stored = updated
        else:
            created = pipeline.model_copy(
                update={
                    "revision": 1,
                    "created_by": (
                        pipeline.created_by
                        if pipeline.created_by and pipeline.created_by != "system"
                        else actor
                    ),
                    "created_at": pipeline.created_at or now,
                    "updated_at": now,
                }
            )
            candidate = [*document.pipelines, created]
            stored = created
        validated = self._validate(document, document.agents, candidate)
        self._write(validated.model_dump(mode="json"))
        return next(
            item
            for item in validated.pipelines
            if item.pipeline_id == stored.pipeline_id
        )

    def delete_pipeline(self, pipeline_id: str) -> bool:
        document = self.load_document()
        remaining = [
            item for item in document.pipelines if item.pipeline_id != pipeline_id
        ]
        if len(remaining) == len(document.pipelines):
            return False
        validated = self._validate(document, document.agents, remaining)
        self._write(validated.model_dump(mode="json"))
        return True

    @staticmethod
    def _validate(
        document: AgentDocument,
        agents: list[AgentDefinition],
        pipelines: list[AgentPipelineDefinition],
    ) -> AgentDocument:
        try:
            return AgentDocument.model_validate(
                {
                    "version": document.version,
                    "agents": [item.model_dump(mode="json") for item in agents],
                    "pipelines": [item.model_dump(mode="json") for item in pipelines],
                }
            )
        except ValidationError as exc:
            raise ContractViolationError(f"Agent 声明校验失败: {exc}") from exc

    def _write(self, document: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_suffix(".yaml.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            yaml.safe_dump(document, handle, allow_unicode=True, sort_keys=False)
        os.replace(temporary, self._path)


class WorkspaceRuleStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self._path = resolve_workspace_rules_path(path)

    @property
    def path(self) -> Path:
        return self._path

    def load_document(self) -> WorkspaceRuleDocument:
        if not self._path.exists():
            raise ContractViolationError(f"工作区规则文件不存在: {self._path}")
        try:
            with self._path.open(encoding="utf-8") as handle:
                raw = yaml.safe_load(handle)
            return WorkspaceRuleDocument.model_validate(raw or {})
        except ContractViolationError:
            raise
        except Exception as exc:
            raise ContractViolationError(f"工作区规则文件非法: {self._path}: {exc}") from exc

    def list_rules(self) -> list[WorkspaceRule]:
        return list(self.load_document().rules)

    def get_rule(self, rule_id: str) -> WorkspaceRule | None:
        for rule in self.load_document().rules:
            if rule.rule_id == rule_id:
                return rule
        return None

    def upsert_rule(
        self, rule: WorkspaceRule, *, actor: str = "system"
    ) -> WorkspaceRule:
        document = self.load_document()
        existing = next(
            (item for item in document.rules if item.rule_id == rule.rule_id), None
        )
        now = utc_now()
        if existing is not None:
            updated = rule.model_copy(
                update={
                    "version": existing.version + 1,
                    "revision": existing.revision + 1,
                    "created_at": existing.created_at,
                    "created_by": existing.created_by,
                    "updated_at": now,
                }
            )
            candidate = [
                updated if item.rule_id == rule.rule_id else item
                for item in document.rules
            ]
            stored = updated
        else:
            created = rule.model_copy(
                update={
                    "version": 1,
                    "revision": 1,
                    "created_by": (
                        rule.created_by
                        if rule.created_by and rule.created_by != "system"
                        else actor
                    ),
                    "created_at": rule.created_at or now,
                    "updated_at": now,
                }
            )
            candidate = [*document.rules, created]
            stored = created
        validated = self._validate(document, candidate)
        self._write(validated.model_dump(mode="json"))
        return next(
            item for item in validated.rules if item.rule_id == stored.rule_id
        )

    def delete_rule(self, rule_id: str) -> bool:
        document = self.load_document()
        remaining = [item for item in document.rules if item.rule_id != rule_id]
        if len(remaining) == len(document.rules):
            return False
        validated = self._validate(document, remaining)
        self._write(validated.model_dump(mode="json"))
        return True

    @staticmethod
    def _validate(
        document: WorkspaceRuleDocument, rules: list[WorkspaceRule]
    ) -> WorkspaceRuleDocument:
        try:
            return WorkspaceRuleDocument.model_validate(
                {
                    "version": document.version,
                    "rules": [item.model_dump(mode="json") for item in rules],
                }
            )
        except ValidationError as exc:
            raise ContractViolationError(f"工作区规则校验失败: {exc}") from exc

    def _write(self, document: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_suffix(".yaml.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            yaml.safe_dump(document, handle, allow_unicode=True, sort_keys=False)
        os.replace(temporary, self._path)
