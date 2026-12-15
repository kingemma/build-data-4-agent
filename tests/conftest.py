"""共享测试夹具。"""

from __future__ import annotations

import pytest

from core.context_gateway import bootstrap_gateway


@pytest.fixture(autouse=True)
def _isolated_data_dir(tmp_path_factory, monkeypatch):
    """每个用例使用独立数据目录，避免默认持久化目录在用例间串数据。"""
    data_dir = tmp_path_factory.mktemp("platform-data")
    monkeypatch.setenv("PLATFORM_DATA_DIR", str(data_dir))
    return data_dir


@pytest.fixture
async def gateway():
    instance = await bootstrap_gateway()
    yield instance
    await instance.service._audit.close()
