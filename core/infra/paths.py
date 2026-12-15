"""运行时数据目录解析：未显式配置时默认落到 .runtime/data，开发态重启不丢数据。"""

from __future__ import annotations

import os
from pathlib import Path

from core.infra import env_keys

DEFAULT_DATA_DIR = Path(".runtime") / "data"


def default_data_dir() -> Path:
    configured = os.getenv(env_keys.DATA_DIR)
    return Path(configured) if configured else DEFAULT_DATA_DIR
