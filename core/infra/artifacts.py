"""生产启动制品校验：MANIFEST commit、状态与本地路径必须一致。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import yaml

from core.errors import ComponentUnavailableError
from core.infra.config import RuntimeConfig

ROOT = Path(__file__).resolve().parents[2]


def verify_runtime_artifacts(config: RuntimeConfig) -> None:
    """生产环境只允许已安装/已构建组件，且 HEAD 必须匹配固定 commit。"""
    if not config.is_production:
        return

    manifest_path = ROOT / "third_party" / "MANIFEST.yaml"
    with manifest_path.open(encoding="utf-8") as handle:
        manifest = yaml.safe_load(handle)

    problems: list[str] = []
    for project in manifest.get("projects", []):
        name = str(project.get("name", "unknown"))
        status = str(project.get("status", "unknown"))
        commit = project.get("commit")
        if status not in {"installed_editable", "built", "checked_out"} or not commit:
            problems.append(f"{name}:{status}")
            continue
        path = ROOT / str(project.get("path", ""))
        if not path.exists():
            problems.append(f"{name}:missing_path")
            continue
        head = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        if head != commit:
            problems.append(f"{name}:head_mismatch")

    if problems:
        raise ComponentUnavailableError(
            "生产启动制品校验失败: " + ", ".join(sorted(problems))
        )
