"""共享测试夹具。"""

from __future__ import annotations

import pytest

from core.context_gateway import bootstrap_gateway


@pytest.fixture
async def gateway():
    instance = await bootstrap_gateway()
    yield instance
    await instance.service._audit.close()
