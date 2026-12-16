"""管线声明式存储：连接器与管线 YAML 文件，原子写回、版本递增、缺失或非法 fail-closed。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from core.errors import ContractViolationError
from core.infra import env_keys
from core.pipeline.models import (
    ConnectorDefinition,
    ConnectorDocument,
    PipelineDefinition,
    PipelineDocument,
    utc_now,
)

DEFAULT_CONNECTORS_PATH = (
    Path(__file__).resolve().parent.parent.parent / "config" / "connectors.yaml"
)
DEFAULT_PIPELINES_PATH = (
    Path(__file__).resolve().parent.parent.parent / "config" / "pipelines.yaml"
)


def resolve_connectors_path(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path)
    override = os.getenv(env_keys.PIPELINES_CONNECTORS_PATH)
    if override:
        return Path(override)
    return DEFAULT_CONNECTORS_PATH


def resolve_pipelines_path(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path)
    override = os.getenv(env_keys.PIPELINES_PATH)
    if override:
        return Path(override)
    return DEFAULT_PIPELINES_PATH


class ConnectorStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self._path = resolve_connectors_path(path)

    @property
    def path(self) -> Path:
        return self._path

    def load_document(self) -> ConnectorDocument:
        if not self._path.exists():
            raise ContractViolationError(f"连接器声明文件不存在: {self._path}")
        try:
            with self._path.open(encoding="utf-8") as handle:
                raw = yaml.safe_load(handle)
            return ConnectorDocument.model_validate(raw or {})
        except ContractViolationError:
            raise
        except Exception as exc:
            raise ContractViolationError(f"连接器声明文件非法: {self._path}: {exc}") from exc

    def list_connectors(self) -> list[ConnectorDefinition]:
        return list(self.load_document().connectors)

    def get_connector(self, connector_id: str) -> ConnectorDefinition | None:
        for connector in self.load_document().connectors:
            if connector.connector_id == connector_id:
                return connector
        return None

    def upsert_connector(
        self, connector: ConnectorDefinition, *, actor: str = "system"
    ) -> ConnectorDefinition:
        document = self.load_document()
        existing = next(
            (
                item
                for item in document.connectors
                if item.connector_id == connector.connector_id
            ),
            None,
        )
        now = utc_now()
        if existing is not None:
            updated = connector.model_copy(
                update={
                    "revision": existing.revision + 1,
                    "created_at": existing.created_at,
                    "created_by": existing.created_by,
                    "updated_at": now,
                }
            )
            document.connectors = [
                updated if item.connector_id == connector.connector_id else item
                for item in document.connectors
            ]
            stored = updated
        else:
            created = connector.model_copy(
                update={
                    "revision": 1,
                    "created_by": (
                        connector.created_by
                        if connector.created_by and connector.created_by != "system"
                        else actor
                    ),
                    "created_at": connector.created_at or now,
                    "updated_at": now,
                }
            )
            document.connectors.append(created)
            stored = created
        try:
            validated = ConnectorDocument.model_validate(document.model_dump(mode="json"))
        except ValidationError as exc:
            raise ContractViolationError(f"连接器声明校验失败: {exc}") from exc
        self._write(validated.model_dump(mode="json"))
        return next(
            item
            for item in validated.connectors
            if item.connector_id == stored.connector_id
        )

    def delete_connector(self, connector_id: str) -> bool:
        document = self.load_document()
        remaining = [
            item for item in document.connectors if item.connector_id != connector_id
        ]
        if len(remaining) == len(document.connectors):
            return False
        document.connectors = remaining
        self._write(document.model_dump(mode="json"))
        return True

    def _write(self, document: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_suffix(".yaml.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            yaml.safe_dump(document, handle, allow_unicode=True, sort_keys=False)
        os.replace(temporary, self._path)


class PipelineStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self._path = resolve_pipelines_path(path)

    @property
    def path(self) -> Path:
        return self._path

    def load_document(self) -> PipelineDocument:
        if not self._path.exists():
            raise ContractViolationError(f"管线声明文件不存在: {self._path}")
        try:
            with self._path.open(encoding="utf-8") as handle:
                raw = yaml.safe_load(handle)
            return PipelineDocument.model_validate(raw or {})
        except ContractViolationError:
            raise
        except Exception as exc:
            raise ContractViolationError(f"管线声明文件非法: {self._path}: {exc}") from exc

    def list_pipelines(self) -> list[PipelineDefinition]:
        return list(self.load_document().pipelines)

    def get_pipeline(self, pipeline_id: str) -> PipelineDefinition | None:
        for pipeline in self.load_document().pipelines:
            if pipeline.pipeline_id == pipeline_id:
                return pipeline
        return None

    def upsert_pipeline(
        self, pipeline: PipelineDefinition, *, actor: str = "system"
    ) -> PipelineDefinition:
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
                    "version": existing.version + 1,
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
                    "version": 1,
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
        try:
            validated = PipelineDocument.model_validate(
                {"version": document.version, "pipelines": [item.model_dump(mode="json") for item in candidate]}
            )
        except ValidationError as exc:
            raise ContractViolationError(f"管线声明校验失败: {exc}") from exc
        self._write(validated.model_dump(mode="json"))
        return next(
            item
            for item in validated.pipelines
            if item.pipeline_id == stored.pipeline_id
        )

    def delete_pipeline(self, pipeline_id: str) -> bool:
        document = self.load_document()
        referenced_by = [
            pipeline.pipeline_id
            for pipeline in document.pipelines
            if pipeline_id in pipeline.depends_on
        ]
        if referenced_by:
            raise ContractViolationError(
                f"管线 {pipeline_id} 被其他管线依赖，禁止删除: {', '.join(sorted(referenced_by))}"
            )
        remaining = [
            item for item in document.pipelines if item.pipeline_id != pipeline_id
        ]
        if len(remaining) == len(document.pipelines):
            return False
        document.pipelines = remaining
        self._write(document.model_dump(mode="json"))
        return True

    def _write(self, document: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_suffix(".yaml.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            yaml.safe_dump(document, handle, allow_unicode=True, sort_keys=False)
        os.replace(temporary, self._path)
