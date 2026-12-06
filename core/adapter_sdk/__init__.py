"""L1 适配器 SDK。适配器只做拉取 → 映射 → 写出，不含业务逻辑。"""

from core.adapter_sdk.base import SourceAdapter

__all__ = ["SourceAdapter"]
