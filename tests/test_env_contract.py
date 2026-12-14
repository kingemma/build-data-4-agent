"""配置契约：.env.example、代码 env key、compose/Dockerfile 引用必须一致。"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_EXAMPLE = ROOT / "infra" / ".env.example"
COMPOSE = ROOT / "infra" / "docker-compose.yml"
DOCKERFILE_WEB = ROOT / "infra" / "Dockerfile.web"


def _example_keys() -> set[str]:
    keys: set[str] = set()
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        keys.add(stripped.split("=", 1)[0].strip())
    return keys


def test_env_example_exists_and_is_nonempty():
    assert ENV_EXAMPLE.exists(), "缺少 infra/.env.example"
    assert _example_keys(), ".env.example 未声明任何配置项"


def test_code_env_keys_match_env_example():
    from core.infra import env_keys

    assert set(env_keys.ALL_KEYS) == _example_keys()


def test_all_os_env_literals_in_core_are_registered():
    from core.infra import env_keys

    patterns = [
        re.compile(r'os\.getenv\(\s*"([A-Z][A-Z0-9_]*)"'),
        re.compile(r'os\.environ\.get\(\s*"([A-Z][A-Z0-9_]*)"'),
        re.compile(r'os\.environ\[\s*"([A-Z][A-Z0-9_]*)"'),
    ]
    found: set[str] = set()
    for path in (ROOT / "core").rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        for pattern in patterns:
            found.update(pattern.findall(source))
    # 代码必须统一通过 env_keys 常量引用（任何残留字面量都属于未登记项）。
    assert found <= set(env_keys.ALL_KEYS), f"未登记的环境变量字面量: {sorted(found - set(env_keys.ALL_KEYS))}"
    usages = 0
    for path in (ROOT / "core").rglob("*.py"):
        usages += len(re.findall(r"env_keys\.[A-Z][A-Z0-9_]*", path.read_text(encoding="utf-8")))
    assert usages >= 20, "代码未统一使用 env_keys 常量，测试失去意义"


def test_frontend_vite_keys_declared_in_env_example():
    keys = _example_keys()
    found: set[str] = set()
    for path in (ROOT / "web" / "src").rglob("*"):
        if path.suffix not in {".ts", ".vue"}:
            continue
        found.update(re.findall(r"VITE_[A-Z0-9_]+", path.read_text(encoding="utf-8")))
    assert found, "未扫描到任何 VITE_ 引用"
    assert found <= keys, f".env.example 缺少前端变量: {sorted(found - keys)}"


def test_compose_and_dockerfile_reference_declared_keys():
    keys = _example_keys()
    compose = COMPOSE.read_text(encoding="utf-8")
    referenced = set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)", compose))
    assert referenced <= keys, f"compose 引用了未声明变量: {sorted(referenced - keys)}"

    dockerfile = DOCKERFILE_WEB.read_text(encoding="utf-8")
    args = set(re.findall(r"^ARG\s+(VITE_[A-Z0-9_]+)", dockerfile, re.MULTILINE))
    vite_keys = {key for key in keys if key.startswith("VITE_")}
    assert args == vite_keys, f"Dockerfile.web ARGs 与 VITE_ 变量不一致: {args ^ vite_keys}"