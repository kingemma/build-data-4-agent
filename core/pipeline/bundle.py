"""CI/CD Bundle：导出可校验的声明式配置包（连接器 + 管线 + 质量规则 + 校验和）。"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from core.pipeline.models import (
    BundleDocument,
    BundleManifest,
    ConnectorDocument,
    PipelineBundleContent,
    PipelineDocument,
)

BUNDLE_SCHEMA_VERSION = "1.0.0"


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def compute_content_checksum(content: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(content).encode("utf-8")).hexdigest()


def build_bundle_document(
    *,
    tenant: str,
    actor: str,
    label: str = "",
    version: str = "1.0.0",
    connectors_document: dict[str, Any],
    pipelines_document: dict[str, Any],
    quality_rules_document: dict[str, Any] | None = None,
) -> BundleDocument:
    content = PipelineBundleContent(
        connectors=connectors_document,
        pipelines=pipelines_document,
        quality_rules=quality_rules_document,
    )
    content_payload = content.model_dump(mode="json")
    checksum = compute_content_checksum(content_payload)
    manifest = BundleManifest(
        schema_version=BUNDLE_SCHEMA_VERSION,
        checksum=checksum,
        artifact_counts={
            "connectors": len(connectors_document.get("connectors", [])),
            "pipelines": len(pipelines_document.get("pipelines", [])),
            "quality_rules": len((quality_rules_document or {}).get("rules", [])),
        },
    )
    return BundleDocument(
        tenant=tenant,
        label=label,
        version=version,
        created_at=datetime.now(timezone.utc),
        created_by=actor,
        manifest=manifest,
        content=content,
    )


def verify_bundle_document(bundle: BundleDocument | dict[str, Any]) -> dict[str, Any]:
    issues: list[str] = []
    try:
        document = (
            bundle
            if isinstance(bundle, BundleDocument)
            else BundleDocument.model_validate(bundle)
        )
    except ValidationError as exc:
        return {
            "valid": False,
            "expected_checksum": None,
            "actual_checksum": None,
            "issues": [f"bundle 模型校验失败: {exc}"],
            "artifact_counts": {},
            "bundle_id": None,
        }
    content_payload = document.content.model_dump(mode="json")
    actual_checksum = compute_content_checksum(content_payload)
    if actual_checksum != document.manifest.checksum:
        issues.append(
            f"checksum 不一致: manifest={document.manifest.checksum} actual={actual_checksum}"
        )
    if document.manifest.schema_version != BUNDLE_SCHEMA_VERSION:
        issues.append(
            f"schema_version 不受支持: {document.manifest.schema_version}"
        )
    try:
        ConnectorDocument.model_validate(document.content.connectors)
    except ValidationError as exc:
        issues.append(f"连接器内容非法: {exc}")
    try:
        PipelineDocument.model_validate(document.content.pipelines)
    except ValidationError as exc:
        issues.append(f"管线内容非法: {exc}")
    if document.content.quality_rules is not None:
        try:
            from core.quality.models import QualityRuleDocument

            QualityRuleDocument.model_validate(document.content.quality_rules)
        except ValidationError as exc:
            issues.append(f"质量规则内容非法: {exc}")
    return {
        "valid": not issues,
        "expected_checksum": document.manifest.checksum,
        "actual_checksum": actual_checksum,
        "issues": issues,
        "artifact_counts": dict(document.manifest.artifact_counts),
        "bundle_id": document.bundle_id,
        "schema_version": document.manifest.schema_version,
    }


def verify_bundle_file(path: str | Path) -> dict[str, Any]:
    target = Path(path)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "valid": False,
            "expected_checksum": None,
            "actual_checksum": None,
            "issues": [f"bundle 文件读取失败: {exc}"],
            "artifact_counts": {},
            "bundle_id": None,
        }
    return verify_bundle_document(raw)


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) != 2 or arguments[0] != "verify":
        print("用法: python -m core.pipeline.bundle verify <bundle.json>", file=sys.stderr)
        return 2
    result = verify_bundle_file(arguments[1])
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
