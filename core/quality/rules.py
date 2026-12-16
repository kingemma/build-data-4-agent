"""质量规则声明式存储：YAML 纳入 Git 版本管理，写入原子替换，缺失或非法 fail-closed。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

from core.errors import ContractViolationError
from core.infra import env_keys
from core.quality.models import (
    DriftMethod,
    DriftSettings,
    QualityRule,
    QualityRuleDocument,
    utc_now,
)

DEFAULT_QUALITY_RULES_PATH = (
    Path(__file__).resolve().parent.parent.parent / "config" / "quality_rules.yaml"
)


def resolve_quality_rules_path(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path)
    override = os.getenv(env_keys.QUALITY_RULES_PATH)
    if override:
        return Path(override)
    return DEFAULT_QUALITY_RULES_PATH


class QualityRuleStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self._path = resolve_quality_rules_path(path)

    @property
    def path(self) -> Path:
        return self._path

    def load_document(self) -> QualityRuleDocument:
        if not self._path.exists():
            raise ContractViolationError(f"质量规则文件不存在: {self._path}")
        try:
            with self._path.open(encoding="utf-8") as handle:
                raw = yaml.safe_load(handle)
            return QualityRuleDocument.model_validate(raw)
        except ContractViolationError:
            raise
        except Exception as exc:  # pydantic / yaml 校验失败均 fail-closed
            raise ContractViolationError(f"质量规则文件非法: {self._path}: {exc}") from exc

    def list_rules(self, *, tenant: str | None = None) -> list[QualityRule]:
        rules = self.load_document().rules
        if tenant is None:
            return list(rules)
        return [
            rule
            for rule in rules
            if rule.target.tenant is None or rule.target.tenant == tenant
        ]

    def get_rule(self, rule_id: str) -> QualityRule | None:
        for rule in self.load_document().rules:
            if rule.rule_id == rule_id:
                return rule
        return None

    def drift_settings(self) -> DriftSettings:
        return self.load_document().drift

    def fact_validity_minutes(self) -> float:
        return self.load_document().fact_validity_minutes

    def upsert_rule(self, rule: QualityRule, *, actor: str = "system") -> QualityRule:
        document = self.load_document()
        existing = next(
            (item for item in document.rules if item.rule_id == rule.rule_id), None
        )
        now = utc_now()
        if existing is not None:
            updated = rule.model_copy(
                update={
                    "version": existing.version + 1,
                    "created_at": existing.created_at,
                    "created_by": existing.created_by,
                    "updated_at": now,
                }
            )
            document.rules = [
                updated if item.rule_id == rule.rule_id else item
                for item in document.rules
            ]
            stored = updated
        else:
            created = rule.model_copy(
                update={
                    "version": 1 if rule.version <= 1 else rule.version,
                    "created_by": (
                        rule.created_by
                        if rule.created_by and rule.created_by != "system"
                        else actor
                    ),
                    "created_at": rule.created_at or now,
                    "updated_at": now,
                }
            )
            document.rules.append(created)
            stored = created
        validated = QualityRuleDocument.model_validate(document.model_dump(mode="json"))
        self._write(validated.model_dump(mode="json"))
        return next(item for item in validated.rules if item.rule_id == stored.rule_id)

    def delete_rule(self, rule_id: str) -> bool:
        document = self.load_document()
        remaining = [item for item in document.rules if item.rule_id != rule_id]
        if len(remaining) == len(document.rules):
            return False
        document.rules = remaining
        self._write(document.model_dump(mode="json"))
        return True

    def replace_document(self, document: QualityRuleDocument | dict[str, Any]) -> QualityRuleDocument:
        validated = (
            document
            if isinstance(document, QualityRuleDocument)
            else QualityRuleDocument.model_validate(document)
        )
        self._write(validated.model_dump(mode="json"))
        return validated

    def drift_thresholds(self) -> dict[DriftMethod, float]:
        settings = self.drift_settings()
        return {method: settings.threshold_for(method) for method in DriftMethod}

    def _write(self, document: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_suffix(".yaml.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            yaml.safe_dump(document, handle, allow_unicode=True, sort_keys=False)
        os.replace(temporary, self._path)
