"""评测指标持久化：评测运行器与 Admin API 跨实例共享观测值。

回归目标：fresh server 的 GET /api/v1/evaluations 必须能看到运行器写入的观测。
"""

from __future__ import annotations

from pathlib import Path

from core.governance.evaluation_metrics import METRIC_NAMES, MetricObservation, MetricsRegistry
from core.governance.metrics_store import SqliteMetricsStore


def test_sqlite_metrics_store_shares_observations_across_instances(tmp_path: Path):
    """两个独立 store 指向同一文件：一个写入，另一个可读——模拟跨进程。"""
    db = tmp_path / "metrics.sqlite3"
    writer = SqliteMetricsStore(db)
    reader = SqliteMetricsStore(db)
    for name in METRIC_NAMES:
        writer.record(MetricObservation(name=name, milestone="M3", value=1.0))

    summary = MetricsRegistry(reader).summary()

    assert all(item["value"] is not None for item in summary["metrics"])
    assert summary["observation_count"] >= 5

def test_fresh_admin_api_reads_runner_observations(tmp_path: Path, monkeypatch):
    """运行器写入后，全新启动的 Admin API 能读到五项数值（跨进程语义）。"""
    from fastapi.testclient import TestClient

    from core.admin_api.app import create_admin_app
    from core.context_gateway.server import create_gateway
    from core.governance.evaluation_metrics import MetricsRegistry

    db = tmp_path / "shared.sqlite3"
    monkeypatch.setenv("PLATFORM_METRICS_DB", str(db))

    # 模拟评测运行器：独立 registry 写入自己的 store（由环境指向共享文件）。
    runner_gateway = create_gateway()
    for name in METRIC_NAMES:
        runner_gateway.service._metrics.record(
            MetricObservation(name=name, milestone="M3", value=0.8)
        )

    # 模拟 fresh server：全新 gateway + Admin API，从同一文件读取。
    fresh_gateway = create_gateway()
    client = TestClient(create_admin_app(fresh_gateway))
    response = client.get(
        "/api/v1/evaluations", headers={"X-Auth-Token": "token-admin"}
    )
    assert response.status_code == 200
    body = response.json()
    assert all(item["value"] is not None for item in body["metrics"])
    assert body["observation_count"] >= 5
    assert MetricsRegistry is not None  # 兼容导入仍可用
