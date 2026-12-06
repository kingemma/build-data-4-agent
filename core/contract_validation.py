"""运行时契约校验。模块只依赖 contracts/，不依赖任何具体实现。"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from core.errors import ContractViolationError

CONTRACTS_DIR = Path(__file__).resolve().parent.parent / "contracts"


@lru_cache(maxsize=8)
def load_schema(schema_name: str) -> dict[str, Any]:
    path = CONTRACTS_DIR / schema_name
    if not path.exists():
        raise ContractViolationError(f"契约文件不存在: {path}")
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def validate(instance: Any, schema_name: str) -> None:
    """校验实例是否符合指定契约；不符合则抛出带上下文的业务异常。"""
    schema = load_schema(schema_name)
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = sorted(validator.iter_errors(instance), key=lambda error: list(error.path))
    if errors:
        details = "; ".join(
            f"{'./'.join(str(part) for part in error.absolute_path) or '<root>'}: {error.message}"
            for error in errors[:5]
        )
        raise ContractViolationError(f"{schema_name} 校验失败: {details}")


def load_tool_whitelist() -> dict[str, Any]:
    import yaml

    path = CONTRACTS_DIR / "mcp_tools.yaml"
    with path.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)
