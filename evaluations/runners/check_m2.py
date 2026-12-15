"""M2 DoD 执行器。用法：uv run python evaluations/runners/check_m2.py"""

from __future__ import annotations

import asyncio

import yaml

from core.contract_validation import validate
from core.context_gateway import bootstrap_gateway


async def main() -> int:
    from evaluations.runners._isolation import isolate_runtime

    isolate_runtime("m2")
    results: list[tuple[str, bool, str]] = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        results.append((name, condition, detail))

    gateway = await bootstrap_gateway()
    service = gateway.service

    video = await service.describe_video("camera-1", "token-all-scopes")
    validate(video, "compressed_segment.schema.json")
    reps = video["content"]["representatives"]
    check(
        "M2-DoD-1 30 分钟视频 ≤30 代表帧 + 对齐字幕，token 可预估",
        len(reps) <= 30
        and bool(video["content"]["subtitles"])
        and video["token_estimate"] > 0,
        f"frames={len(reps)}, subtitles={len(video['content']['subtitles'])}, "
        f"tokens={video['token_estimate']}",
    )
    check(
        "M2-DoD-1b 关键事件不漏",
        sum(1 for item in reps if item["is_key_event"]) == 2,
    )

    trajectory = await service.replay_trajectory("trace-m2-001", "token-all-scopes")
    validate(trajectory, "compressed_segment.schema.json")
    actions = [step["action"] for step in trajectory["content"]["steps"]]
    check(
        "M2-DoD-2 CUA 轨迹归约正确率通过评测集",
        actions == ["click", "scroll", "hotkey", "write"]
        and trajectory["content"]["filtered_out"] == 2,
        f"actions={actions}, filtered={trajectory['content']['filtered_out']}",
    )

    ranged = await service.replay_trajectory(
        "trace-m2-001", "token-all-scopes", step_range={"start": 1, "end": 2}
    )
    check(
        "M2-DoD-3 replay_trajectory 支持任意 step 范围",
        [step["step_index"] for step in ranged["content"]["steps"]] == [1, 2],
    )

    with open("third_party/MANIFEST.yaml", encoding="utf-8") as handle:
        manifest = yaml.safe_load(handle)
    pinned = {
        component["name"]: component.get("commit")
        for component in manifest["projects"]
        if component.get("commit")
    }
    check(
        "M2-附加 本地 clone 固定 commit 登记",
        len(pinned) >= 2 and all(pinned.values()),
        f"pinned={pinned}",
    )

    from core.governance.evaluation_metrics import MetricObservation

    service._metrics.record(
        MetricObservation(
            name="video_key_event_coverage", milestone="M2",
            value=1.0 if results[1][1] else 0.0,
        )
    )
    service._metrics.record(
        MetricObservation(
            name="trajectory_reduction_accuracy", milestone="M2",
            value=1.0 if results[2][1] else 0.0,
        )
    )

    for name, ok, detail in results:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    await service._audit.close()
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
