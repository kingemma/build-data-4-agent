"""检索配置加载：config/retrieval.yaml 缺失或非法时 fail-closed。"""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from pydantic import ValidationError

from core.errors import ContractViolationError
from core.retrieval.models import RetrievalConfig

RETRIEVAL_CONFIG_PATH = (
    Path(__file__).resolve().parent.parent.parent / "config" / "retrieval.yaml"
)


def load_retrieval_config(path: Path = RETRIEVAL_CONFIG_PATH) -> RetrievalConfig:
    if not path.exists():
        raise ContractViolationError(f"检索配置文件不存在: {path}")
    try:
        with path.open(encoding="utf-8") as handle:
            document = yaml.safe_load(handle)
        if not isinstance(document, dict):
            raise ValueError("retrieval.yaml 顶层必须是映射")
        return RetrievalConfig(**document)
    except ValidationError as exc:
        raise ContractViolationError(f"检索配置校验失败: {exc}") from exc
    except (ValueError, yaml.YAMLError) as exc:
        raise ContractViolationError(f"检索配置格式无效: {exc}") from exc


def save_retrieval_config(config: RetrievalConfig, path: Path = RETRIEVAL_CONFIG_PATH) -> None:
    """写回 YAML 使用临时文件 + os.replace，避免中断留下半截配置。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        yaml.safe_dump(
            config.model_dump(mode="json"), handle, allow_unicode=True, sort_keys=False
        )
    os.replace(temporary, path)
