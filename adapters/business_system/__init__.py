"""业务系统接入。生产环境替换为 Airbyte MCP，此处为可复现的离线夹具。"""

from adapters.business_system.fixture_adapter import FixtureBusinessSystemAdapter

__all__ = ["FixtureBusinessSystemAdapter"]
