"""评测运行时隔离：每个执行器使用独立临时数据目录，重复运行不累积历史状态。"""

from __future__ import annotations

import os
import tempfile


def isolate_runtime(name: str) -> str:
    configured = os.environ.get("PLATFORM_DATA_DIR")
    if configured:
        return configured
    directory = tempfile.mkdtemp(prefix=f"platform-eval-{name}-")
    os.environ["PLATFORM_DATA_DIR"] = directory
    return directory
