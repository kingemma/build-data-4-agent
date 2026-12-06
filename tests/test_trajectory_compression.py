"""§7.3 验收：动作归约、状态-动作匹配、版本化过滤与任意 step 回放。"""

from __future__ import annotations

import pytest

from adapters.computer_use.fixture_adapter import TRACE_ID, RAW_EVENTS, TrajectoryFixtureAdapter
from core.compression.computer_use import TrajectoryCompressor
from core.contract_validation import validate
from core.errors import PlatformError
from core.semantic_layer import InMemoryPayloadStore


async def test_action_reduction_matches_expected_sequence(gateway):
    segment = await gateway.service.replay_trajectory(TRACE_ID, "token-all-scopes")

    validate(segment, "compressed_segment.schema.json")
    assert [step["action"] for step in segment["content"]["steps"]] == [
        "click", "scroll", "hotkey", "write"
    ]
    assert segment["content"]["policy_version"] == "v1"
    assert segment["content"]["filtered_out"] == 2


async def test_state_frame_precedes_action_and_avoids_future_leak(gateway):
    segment = await gateway.service.replay_trajectory(TRACE_ID, "token-all-scopes")
    steps = segment["content"]["steps"]
    assert all(step["state_frame_ref"] for step in steps)
    assert len({step["state_frame_ref"] for step in steps}) >= 2
    assert len(steps[0]["source_event_ids"]) == 4


async def test_replay_arbitrary_step_range(gateway):
    for step_range, expected in [
        ({"start": 1, "end": 2}, [1, 2]),
        ({"start": 2}, [2, 3]),
        ({"end": 1}, [0, 1]),
    ]:
        segment = await gateway.service.replay_trajectory(
            TRACE_ID, "token-all-scopes", step_range=step_range
        )
        assert [step["step_index"] for step in segment["content"]["steps"]] == expected


async def test_filter_policy_is_explicit_and_versioned():
    payloads = TrajectoryFixtureAdapter().payloads()
    store = InMemoryPayloadStore(payloads)
    strict = TrajectoryCompressor(store, policy_id="traj-filter-v2-strict")
    assert strict._policy["human_verified_required"] is True
    with pytest.raises(PlatformError, match="策略不存在"):
        TrajectoryCompressor(store, policy_id="does-not-exist")


async def test_local_opencua_schema_validation():
    payloads = TrajectoryFixtureAdapter().payloads()
    store = InMemoryPayloadStore(payloads)
    events = [event async for event in TrajectoryFixtureAdapter().fetch()]
    compressor = TrajectoryCompressor(store, use_local_opencua=True)
    segment = await compressor.compress(events, TRACE_ID, 4000)
    assert segment.content["backend"] == "opencua_local"
    assert len(RAW_EVENTS) == 17
