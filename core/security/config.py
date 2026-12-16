"""智能体与安全加固配置：熔断阈值、AST LIMIT 上限、HITL 动作白名单与双引擎检测开关。"""

from __future__ import annotations

import os
from pathlib import Path

import yaml

from core.errors import ContractViolationError
from core.infra import env_keys
from core.models import StrictModel
from pydantic import Field, field_validator

DEFAULT_SECURITY_PATH = (
    Path(__file__).resolve().parent.parent.parent / "config" / "security.yaml"
)


def resolve_security_path(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path)
    override = os.getenv(env_keys.SECURITY_PATH)
    if override:
        return Path(override)
    return DEFAULT_SECURITY_PATH


class CircuitBreakerSettings(StrictModel):
    permission_denied_threshold: int = Field(default=3, ge=1)
    injection_threshold: int = Field(default=1, ge=1)
    budget_threshold: int = Field(default=2, ge=1)
    window_minutes: float = Field(default=60.0, gt=0.0)

    def threshold_for(self, factor: str) -> int:
        mapping = {
            "permission_denied": self.permission_denied_threshold,
            "injection": self.injection_threshold,
            "budget_exceeded": self.budget_threshold,
        }
        if factor not in mapping:
            raise ValueError(f"未知熔断因子: {factor}")
        return mapping[factor]


class AstLimitSettings(StrictModel):
    max_limit: int = Field(default=1000, ge=1, le=100000)
    max_joins: int = Field(default=5, ge=0)
    max_filters: int = Field(default=20, ge=0)
    max_nodes: int = Field(default=50, ge=1)


class HitlSettings(StrictModel):
    require_approval_actions: list[str] = Field(
        default_factory=lambda: ["quality_rule_upsert", "pipeline_run"]
    )

    @field_validator("require_approval_actions")
    @classmethod
    def _non_empty_unique(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value]
        if any(not item for item in cleaned):
            raise ValueError("hitl.require_approval_actions 不允许空动作名")
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("hitl.require_approval_actions 不允许重复")
        return cleaned


class DualEngineSettings(StrictModel):
    block_on_detection: bool = True
    max_scan_chars: int = Field(default=200000, ge=1)


class SecuritySettings(StrictModel):
    circuit_breaker: CircuitBreakerSettings = Field(default_factory=CircuitBreakerSettings)
    ast: AstLimitSettings = Field(default_factory=AstLimitSettings)
    hitl: HitlSettings = Field(default_factory=HitlSettings)
    dual_engine: DualEngineSettings = Field(default_factory=DualEngineSettings)


class SecurityDocument(StrictModel):
    version: str = "1.0.0"
    security: SecuritySettings = Field(default_factory=SecuritySettings)


class SecurityStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self._path = resolve_security_path(path)

    @property
    def path(self) -> Path:
        return self._path

    def load_document(self) -> SecurityDocument:
        if not self._path.exists():
            raise ContractViolationError(f"安全配置文件不存在: {self._path}")
        try:
            with self._path.open(encoding="utf-8") as handle:
                raw = yaml.safe_load(handle)
            return SecurityDocument.model_validate(raw or {})
        except ContractViolationError:
            raise
        except Exception as exc:
            raise ContractViolationError(f"安全配置文件非法: {self._path}: {exc}") from exc

    def load_settings(self) -> SecuritySettings:
        return self.load_document().security
