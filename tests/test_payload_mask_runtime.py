"""列 mask 接入运行时数据路径。"""

from __future__ import annotations

from pathlib import Path

from core.governance.data_policy import DataPolicyStore


async def test_column_mask_applies_to_mcp_payloads(gateway, tmp_path: Path):
    baseline = await gateway.service.describe_video("camera-1", "token-all-scopes")
    assert any(item["text"] == "第 1 段字幕" for item in baseline["content"]["subtitles"])

    store = DataPolicyStore(tmp_path / "data_policies.yaml")
    store.replace(
        {
            "video:read": {
                "columns": {"analytics.video.frames": {"mask": ["subtitle"]}}
            }
        }
    )
    gateway.service._permissions._data_policy_store = store

    masked = await gateway.service.describe_video("camera-1", "token-all-scopes")

    subtitles = [item["text"] for item in masked["content"]["subtitles"]]
    assert subtitles
    assert all(text == "***" for text in subtitles)
    assert "第 1 段字幕" not in str(masked)

    traces = await gateway.service._trace_feedback.traces_v2(tenant="acme")
    assert any(
        decision.kind == "column" and decision.decision == "mask"
        for trace in traces
        for decision in trace.policy_decisions
    )


async def test_column_mask_does_not_break_numeric_aggregation(gateway, tmp_path: Path):
    store = DataPolicyStore(tmp_path / "data_policies.yaml")
    store.replace(
        {
            "sales:read": {
                "columns": {"analytics.sales.orders": {"mask": ["amount"]}}
            }
        }
    )
    gateway.service._permissions._data_policy_store = store

    result = await gateway.service.search_context("订单金额", "token-sales-read")

    fact = next(
        item for item in result["facts"]
        if item["metric_urn"] == "urn:metric:order_amount:v1"
    )
    assert fact["value"] == 0.0
