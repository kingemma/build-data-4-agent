"""治理 Agent：确定性实现 PII 识别、质量规则推荐、元数据补齐、根因诊断与规则沉淀。

不依赖 LLM 与外部服务：所有结论由剖析结果、规则、告警与资产目录确定性推导，
保证离线可复现、可评测；建议必须经人工接受后才写入规则或资产目录。
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from core.catalog.models import AssetRecord
from core.models import UnifiedEvent
from core.quality.engine import flatten_payload, is_missing
from core.quality.models import (
    AgentAnalysis,
    AgentSuggestion,
    PIIDetection,
    QualityAlert,
    QualityProfile,
    QualityRule,
    RootCauseDiagnosis,
    RuleType,
    Severity,
    SuggestionKind,
    TargetSelector,
    new_id,
)

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
PHONE_RE = re.compile(r"^(?:\+?86[- ]?)?1[3-9]\d{9}$")
ID_CARD_RE = re.compile(r"^\d{17}[\dXx]$")
BANK_CARD_RE = re.compile(r"^\d{16,19}$")

KEY_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"e_?mail", re.IGNORECASE), "email"),
    (re.compile(r"phone|mobile|tel", re.IGNORECASE), "phone"),
    (re.compile(r"id_?card|idcard|ssn|passport", re.IGNORECASE), "id_document"),
    (re.compile(r"bank_?card|card_?no|cardnumber", re.IGNORECASE), "bank_card"),
    (re.compile(r"address", re.IGNORECASE), "address"),
    (re.compile(r"(full_?name|customer_?name|real_?name|user_?name)$", re.IGNORECASE), "personal_name"),
]


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "field"


def _text_of(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float):
            return str(int(value)) if value.is_integer() else str(value)
        return str(value)
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def classify_pii_value(value: Any) -> str | None:
    text = _text_of(value)
    if not text:
        return None
    if EMAIL_RE.match(text):
        return "email"
    if ID_CARD_RE.match(text):
        return "id_document"
    if PHONE_RE.match(text):
        return "phone"
    if BANK_CARD_RE.match(text):
        return "bank_card"
    return None


def classify_pii_field(field: str) -> str | None:
    leaf = field.split(".")[-1]
    for pattern, category in KEY_PATTERNS:
        if pattern.search(leaf):
            return category
    return None


class GovernanceAgent:
    """无状态治理分析器；持久化与审计由 QualityService 负责。"""

    def detect_pii(
        self, entries: list[tuple[UnifiedEvent, dict[str, Any] | None]]
    ) -> list[PIIDetection]:
        return _detect_pii(entries)

    def recommend_rules(
        self,
        *,
        tenant: str,
        target: TargetSelector,
        profile: QualityProfile,
        entries: list[tuple[UnifiedEvent, dict[str, Any] | None]],
        pii_fields: set[str],
        existing_rule_ids: set[str],
    ) -> list[dict[str, Any]]:
        recommendations: list[dict[str, Any]] = []
        used_ids: set[str] = set(existing_rule_ids)

        def unique_id(base: str) -> str:
            candidate = base
            index = 2
            while candidate in used_ids:
                candidate = f"{base}-{index}"
                index += 1
            used_ids.add(candidate)
            return candidate

        selector = TargetSelector(
            tenant=tenant,
            source_id=target.source_id,
            entity_type=target.entity_type,
            asset_ref=target.asset_ref,
        )
        target_slug = _slug(
            target.asset_ref
            or target.entity_type
            or target.source_id
            or "all"
        )
        fields = profile.fields

        # 1) 完整性：存在缺失或空值的字段
        for field in sorted(fields):
            field_profile = fields[field]
            if field_profile.count == 0 or field_profile.null_count == 0:
                continue
            present_ratio = field_profile.non_null_count / field_profile.count
            rule_id = unique_id(
                f"qr-agent-{target_slug}-{_slug(field)}-completeness"
            )
            rule = {
                "rule_id": rule_id,
                "name": f"治理推荐：{field} 完整性",
                "description": (
                    f"基于剖析：{field} 缺失 {field_profile.null_count}/{field_profile.count}，"
                    f"建议完整率不低于 {round(max(0.0, present_ratio - 0.05), 2)}"
                ),
                "type": RuleType.COMPLETENESS.value,
                "severity": Severity.WARNING.value,
                "blocking": False,
                "target": selector.model_dump(mode="json"),
                "params": {
                    "field": field,
                    "min_ratio": round(max(0.0, present_ratio - 0.05), 2),
                },
                "tags": ["agent", "completeness"],
            }
            recommendations.append(
                {
                    "rule": rule,
                    "reason": f"{field} 观测缺失率 {field_profile.null_ratio:.2%}",
                }
            )

        # 2) 唯一性：主键类字段且当前无重复
        for field in sorted(fields):
            field_profile = fields[field]
            leaf = field.split(".")[-1].lower()
            if not (leaf == "id" or leaf.endswith("_id")):
                continue
            if field_profile.non_null_count < 2:
                continue
            if field_profile.distinct_count != field_profile.non_null_count:
                continue
            rule_id = unique_id(
                f"qr-agent-{target_slug}-{_slug(field)}-uniqueness"
            )
            rule = {
                "rule_id": rule_id,
                "name": f"治理推荐：{field} 唯一性",
                "description": f"基于剖析：{field} 当前 {field_profile.non_null_count} 条取值唯一，建议持续约束",
                "type": RuleType.UNIQUENESS.value,
                "severity": Severity.WARNING.value,
                "blocking": False,
                "target": selector.model_dump(mode="json"),
                "params": {"fields": [field], "max_duplicate_ratio": 0.0},
                "tags": ["agent", "uniqueness"],
            }
            recommendations.append(
                {
                    "rule": rule,
                    "reason": f"{field} 为标识类字段且当前唯一",
                }
            )

        # 3) 有效性：低基数枚举或数值范围
        for field in sorted(fields):
            field_profile = fields[field]
            if field_profile.non_null_count == 0 or field in pii_fields:
                continue
            if field_profile.kind == "numeric":
                if field_profile.min is None or field_profile.max is None:
                    continue
                rule_id = unique_id(
                    f"qr-agent-{target_slug}-{_slug(field)}-validity"
                )
                rule = {
                    "rule_id": rule_id,
                    "name": f"治理推荐：{field} 取值有效性",
                    "description": (
                        f"基于剖析观测范围 [{field_profile.min}, {field_profile.max}]，"
                        f"建议约束数值范围"
                    ),
                    "type": RuleType.VALIDITY.value,
                    "severity": Severity.WARNING.value,
                    "blocking": False,
                    "target": selector.model_dump(mode="json"),
                    "params": {
                        "field": field,
                        "min_value": field_profile.min,
                        "max_value": field_profile.max,
                        "max_invalid_ratio": 0.0,
                    },
                    "tags": ["agent", "validity"],
                }
                recommendations.append(
                    {
                        "rule": rule,
                        "reason": f"{field} 观测范围 {field_profile.min}..{field_profile.max}",
                    }
                )
            elif (
                field_profile.kind in {"string", "boolean"}
                and 0 < field_profile.distinct_count <= 12
                and "__other__" not in field_profile.value_counts
            ):
                allowed = sorted(
                    key for key in field_profile.value_counts if key != "__other__"
                )
                if field_profile.kind == "boolean":
                    allowed = [key == "true" for key in allowed]
                rule_id = unique_id(
                    f"qr-agent-{target_slug}-{_slug(field)}-validity"
                )
                rule = {
                    "rule_id": rule_id,
                    "name": f"治理推荐：{field} 枚举有效性",
                    "description": f"基于剖析：{field} 仅出现 {len(allowed)} 个取值，建议做枚举约束",
                    "type": RuleType.VALIDITY.value,
                    "severity": Severity.WARNING.value,
                    "blocking": False,
                    "target": selector.model_dump(mode="json"),
                    "params": {
                        "field": field,
                        "allowed_values": allowed,
                        "max_invalid_ratio": 0.0,
                    },
                    "tags": ["agent", "validity"],
                }
                recommendations.append(
                    {
                        "rule": rule,
                        "reason": f"{field} 为低基数枚举（{len(allowed)} 个取值）",
                    }
                )

        # 4) 新鲜度：按 source_id 推荐
        sources = sorted({event.source_id for event, _ in entries})
        for source_id in sources:
            source_events = [event for event, _ in entries if event.source_id == source_id]
            if not source_events:
                continue
            latest = max(event.event_time for event in source_events)
            age_minutes = max(
                (profile.as_of - latest).total_seconds() / 60.0, 0.0
            )
            recommended = max(60.0, round(age_minutes * 2 + 60.0, 1))
            rule_id = unique_id(
                f"qr-agent-{target_slug}-{_slug(source_id)}-freshness"
            )
            rule = {
                "rule_id": rule_id,
                "name": f"治理推荐：{source_id} 新鲜度",
                "description": (
                    f"基于剖析：最新事件 {latest.isoformat()}，距参考时间 {age_minutes:.1f} 分钟"
                ),
                "type": RuleType.FRESHNESS.value,
                "severity": Severity.WARNING.value,
                "blocking": False,
                "target": selector.model_copy(
                    update={"source_id": source_id}
                ).model_dump(mode="json"),
                "params": {"max_age_minutes": recommended},
                "tags": ["agent", "freshness"],
            }
            recommendations.append(
                {
                    "rule": rule,
                    "reason": f"{source_id} 最新事件延迟 {age_minutes:.1f} 分钟",
                }
            )
        return recommendations

    def suggest_metadata(
        self,
        *,
        target: TargetSelector,
        assets: list[AssetRecord],
        profile: QualityProfile,
        pii_detections: list[PIIDetection],
    ) -> list[dict[str, Any]]:
        suggestions: list[dict[str, Any]] = []
        pii_fields = {item.field for item in pii_detections}
        for asset in assets:
            add_tags: list[str] = []
            add_fields: dict[str, str] = {}
            combined_fields = set(asset.fields) | set(profile.fields)
            if any(
                field in pii_fields
                or field.split(".")[-1] in {
                    pii_field.split(".")[-1] for pii_field in pii_fields
                }
                for field in combined_fields
            ):
                if "pii" not in asset.tags:
                    add_tags.append("pii")
            if "quality-monitored" not in asset.tags:
                add_tags.append("quality-monitored")
            for field in sorted(profile.fields):
                if field in asset.fields:
                    continue
                field_profile = profile.fields[field]
                add_fields[field] = (
                    f"质量剖析推断类型 {field_profile.kind}"
                    + ("（疑似敏感字段）" if field in pii_fields else "")
                )
            if not add_tags and not add_fields:
                continue
            suggestions.append(
                {
                    "asset_ref": asset.full_name,
                    "add_tags": add_tags,
                    "add_fields": add_fields,
                }
            )
        return suggestions

    def analyze(
        self,
        *,
        tenant: str,
        target: TargetSelector,
        entries: list[tuple[UnifiedEvent, dict[str, Any] | None]],
        profile: QualityProfile,
        assets: list[AssetRecord],
        existing_rule_ids: set[str],
    ) -> tuple[AgentAnalysis, list[AgentSuggestion]]:
        run_id = new_id("agent")
        pii_detections = self.detect_pii(entries)
        pii_fields = {item.field for item in pii_detections}
        rule_recommendations = self.recommend_rules(
            tenant=tenant,
            target=target,
            profile=profile,
            entries=entries,
            pii_fields=pii_fields,
            existing_rule_ids=existing_rule_ids,
        )
        metadata_suggestions = self.suggest_metadata(
            target=target,
            assets=assets,
            profile=profile,
            pii_detections=pii_detections,
        )
        suggestions: list[AgentSuggestion] = []
        for detection in pii_detections:
            asset_ref = target.asset_ref or (
                assets[0].full_name if len(assets) == 1 else None
            )
            suggestions.append(
                AgentSuggestion(
                    tenant=tenant,
                    kind=SuggestionKind.PII_DETECTION,
                    title=f"识别敏感字段 {detection.field}（{detection.category}）",
                    description=(
                        f"字段 {detection.field} 命中 {detection.category} 规则，"
                        f"置信度 {detection.confidence}，建议打标 pii 并按列脱敏/拒绝策略治理"
                    ),
                    target=target,
                    payload={
                        "field": detection.field,
                        "category": detection.category,
                        "confidence": detection.confidence,
                        "sample_count": detection.sample_count,
                        "suggested_tag": detection.suggested_tag,
                        "asset_ref": asset_ref,
                    },
                    source_run_id=run_id,
                )
            )
        for item in rule_recommendations:
            rule = item["rule"]
            suggestions.append(
                AgentSuggestion(
                    tenant=tenant,
                    kind=SuggestionKind.RULE_RECOMMENDATION,
                    title=rule["name"],
                    description=item["reason"],
                    target=target,
                    payload=item,
                    source_run_id=run_id,
                )
            )
        for item in metadata_suggestions:
            suggestions.append(
                AgentSuggestion(
                    tenant=tenant,
                    kind=SuggestionKind.METADATA_COMPLETION,
                    title=f"补齐资产元数据 {item['asset_ref']}",
                    description=(
                        f"建议新增标签 {item['add_tags']}，补全字段说明 "
                        f"{len(item['add_fields'])} 个"
                    ),
                    target=target,
                    payload=item,
                    source_run_id=run_id,
                )
            )
        analysis = AgentAnalysis(
            run_id=run_id,
            tenant=tenant,
            target=target,
            analyzed_events=len(entries),
            analyzed_assets=len(assets),
            pii_detections=pii_detections,
            rule_suggestions=rule_recommendations,
            metadata_suggestions=metadata_suggestions,
            suggestion_ids=[item.suggestion_id for item in suggestions],
        )
        return analysis, suggestions

    def diagnose(
        self,
        *,
        tenant: str,
        alert: QualityAlert | None,
        related_alerts: list[QualityAlert],
        related_drifts: list[dict[str, Any]],
        rules: list[QualityRule],
    ) -> RootCauseDiagnosis:
        run_id = new_id("agent")
        if alert is None:
            return RootCauseDiagnosis(
                run_id=run_id,
                tenant=tenant,
                root_cause="未找到可诊断的告警",
                confidence=0.0,
                evidence=["请求的告警不存在或不属于当前租户"],
                remediation=["确认告警 ID 后重试"],
            )
        rule = next((item for item in rules if item.rule_id == alert.rule_id), None)
        evidence: list[str] = [f"告警 {alert.alert_id}: {alert.message}"]
        remediation: list[str] = []
        confidence = 0.7
        target = rule.target if rule is not None else TargetSelector(tenant=tenant)
        drift_evidence = [
            item
            for item in related_drifts
            if alert.field is None or item.get("field") == alert.field
        ]
        if drift_evidence:
            evidence.append(
                "同期漂移: "
                + ", ".join(
                    f"{item.get('field')}:{item.get('method')}={item.get('statistic')}"
                    for item in drift_evidence[:5]
                )
            )
        other_alerts = [
            item.alert_id
            for item in related_alerts
            if item.alert_id != alert.alert_id
            and (alert.field is None or item.field == alert.field)
        ]
        if other_alerts:
            evidence.append(f"关联告警 {len(other_alerts)} 条: {', '.join(other_alerts[:5])}")

        if alert.kind.value == "drift":
            field = alert.field or "未知字段"
            source = target.source_id or "上游数据源"
            if len({item.get("field") for item in drift_evidence}) > 1:
                root_cause = (
                    f"上游数据源 {source} 多个字段分布同时漂移，疑似上游批次或口径整体变化"
                )
                confidence = 0.85
            else:
                root_cause = f"字段 {field} 分布相对基线发生显著漂移（上游批次或口径变化）"
                confidence = 0.78
            remediation = [
                f"核对上游数据源 {source} 最近批次与字段 {field} 的取值分布",
                "确认是否为合法业务口径/范围变化；确属合法则刷新基线剖析",
                "若为异常批次，回滚/重跑上游同步后重新剖析并复核告警",
            ]
        elif alert.kind.value == "rule_violation" and rule is not None:
            field = alert.field or rule.primary_field or "目标数据"
            if rule.type == RuleType.FRESHNESS:
                root_cause = (
                    f"数据源 {target.source_id or '上游'} 近期无最新事件或同步延迟，数据不再新鲜"
                )
                confidence = 0.85
                remediation = [
                    "检查连接器调度与上游同步任务是否停滞",
                    "确认源端是否有新数据产生，必要时触发补抓",
                    "重跑质量评估确认新鲜度恢复",
                ]
            elif rule.type == RuleType.COMPLETENESS:
                root_cause = f"上游字段 {field} 缺失（脏数据或上游 schema 变更）"
                confidence = 0.85
                remediation = [
                    f"检查上游数据源 {target.source_id or '源端'} 字段 {field} 的产出与 schema 变更",
                    "回溯缺失事件并补数；若为 schema 变更需同步更新映射与规则",
                    "重跑质量评估确认完整率恢复",
                ]
            elif rule.type == RuleType.UNIQUENESS:
                root_cause = f"字段 {field} 出现重复值，疑似上游重复投递或主键生成冲突"
                confidence = 0.8
                remediation = [
                    "检查上游投递幂等与重试配置",
                    "对重复批次去重并核验主键生成逻辑",
                    "重跑质量评估确认唯一性恢复",
                ]
            elif rule.type == RuleType.VALIDITY:
                root_cause = f"字段 {field} 出现超出有效域/枚举的脏值"
                confidence = 0.8
                remediation = [
                    "检查上游映射/ETL 对字段的转换逻辑",
                    "若取值属新合法枚举需更新规则并升版本，否则回滚脏批次",
                    "重跑质量评估确认有效率恢复",
                ]
            else:
                root_cause = f"跨字段一致性约束被破坏（{rule.params.get('left_field')} 与右侧取值矛盾）"
                confidence = 0.78
                remediation = [
                    "核查上游对应字段的计算口径是否同步变更",
                    "抽取违规事件复核并修复源数据",
                    "重跑质量评估确认一致性恢复",
                ]
            if drift_evidence:
                evidence.append(f"字段 {field} 同期存在分布漂移，可能加剧规则失败")
                confidence = min(0.95, confidence + 0.05)
        else:
            root_cause = "质量规则评估失败，需结合剖析与上游日志进一步定位"
            remediation = ["查看对应运行记录与违规事件样例", "重跑剖析并核对上游批次"]

        if alert.metrics:
            evidence.append(f"告警指标: {alert.metrics}")
        return RootCauseDiagnosis(
            run_id=run_id,
            tenant=tenant,
            alert_id=alert.alert_id,
            target=target,
            root_cause=root_cause,
            confidence=confidence,
            evidence=evidence,
            remediation=remediation,
            related_alerts=other_alerts,
            related_drifts=drift_evidence,
        )


def _detect_pii(
    entries: list[tuple[UnifiedEvent, dict[str, Any] | None]]
) -> list[PIIDetection]:
    samples: dict[str, list[Any]] = {}
    for _, payload in entries:
        if not isinstance(payload, dict):
            continue
        for field, value in flatten_payload(payload).items():
            samples.setdefault(field, []).append(value)
    detections: list[PIIDetection] = []
    for field in sorted(samples):
        values = [value for value in samples[field] if not is_missing(value)]
        if not values:
            continue
        value_hits: Counter[str] = Counter()
        for value in values:
            category = classify_pii_value(value)
            if category:
                value_hits[category] += 1
        key_category = classify_pii_field(field)
        if value_hits:
            top_category, top_count = value_hits.most_common(1)[0]
            ratio = top_count / len(values)
            if key_category == top_category:
                confidence = min(0.99, max(0.85, 0.7 + 0.3 * ratio))
            else:
                confidence = min(0.95, 0.55 + 0.4 * ratio)
            detections.append(
                PIIDetection(
                    field=field,
                    category=top_category,
                    confidence=round(confidence, 2),
                    sample_count=top_count,
                )
            )
        elif key_category:
            detections.append(
                PIIDetection(
                    field=field,
                    category=key_category,
                    confidence=0.75,
                    sample_count=len(values),
                )
            )
    return detections
