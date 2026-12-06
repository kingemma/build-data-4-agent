"""Admin API：后端 → 前端唯一入口，与 MCP 共享权限网关和语义层。"""

from core.admin_api.app import create_admin_app

__all__ = ["create_admin_app"]
