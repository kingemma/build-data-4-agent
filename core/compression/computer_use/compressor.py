"""§7.3 CUA 轨迹压缩器。包装本地 OpenCUA DataProcessor 的归约语义。"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from core.errors import PlatformError
from core.models import CompressedSegment, UnifiedEvent
from core.semantic_layer.payload_store import PayloadStore

POLICY_PATH = (
    Path(__file__).resolve().parent.parent.parent.parent / "semantics" / "trajectory_filters.yaml"
)
OPENCUA_DATA_PROCESS = (
    Path(__file__).resolve().parent.parent.parent.parent
    / "third_party" / "OpenCUA" / "data" / "data-process"
)


class TrajectoryCompressor:
    def __init__(
        self,
        payload_store: PayloadStore,
        *,
        policy_id: str = "traj-filter-v1",
        use_local_opencua: bool = False,
    ) -> None:
        self._payload_store = payload_store
        self._policy = self._load_policy(policy_id)
        self._use_local_opencua = use_local_opencua

    @staticmethod
    def _load_policy(policy_id: str) -> dict[str, Any]:
        with POLICY_PATH.open(encoding="utf-8") as handle:
            document = yaml.safe_load(handle)
        for policy in document["policies"]:
            if policy["policy_id"] == policy_id:
                return policy
        raise PlatformError(f"轨迹过滤策略不存在: {policy_id}", code="POLICY_NOT_FOUND")

    async def compress(
        self, events: list[UnifiedEvent], intent: str, token_budget: int
    ) -> CompressedSegment:
        backend = self._backend()
        ordered = sorted(events, key=lambda event: event.event_time)
        if not ordered:
            raise PlatformError("轨迹窗口内无可用事件", code="EMPTY_WINDOW")
        payloads = [await self._payload_store.load(event.payload_ref) for event in ordered]
        accepted = [
            (event, payload) for event, payload in zip(ordered, payloads)
            if self._accepted(payload)
        ]
        actions = self._reduce(accepted)
        steps = self._match_states(actions)
        if self._use_local_opencua:
            self._validate_with_opencua(steps)

        content = {
            "trace_id": str(accepted[0][1].get("trace_id", "unknown")) if accepted else "unknown",
            "steps": steps,
            "filtered_out": len(ordered) - len(accepted),
            "policy_id": self._policy["policy_id"],
            "policy_version": self._policy["version"],
            "backend": backend,
            "degraded": False,
        }
        if self._estimate(content) > token_budget and len(steps) > 1:
            content["steps"] = steps[::2]
        return CompressedSegment(
            modality="computer_use",
            content=content,
            token_estimate=self._estimate(content),
            sampling_strategy={
                "name": "opencua_dataprocessor_v1",
                "parameters": {
                    "backend": backend,
                    "policy_version": self._policy["version"],
                    "intent": intent,
                },
            },
            source_event_ids=[event.event_id for event, _ in accepted],
        )

    def _accepted(self, payload: dict[str, Any]) -> bool:
        if self._policy["success_only"] and not payload.get("success", True):
            return False
        if self._policy["human_verified_required"] and not payload.get("human_verified", False):
            return False
        return float(payload.get("confidence", 1.0)) >= float(self._policy["min_confidence"])

    @staticmethod
    def _reduce(
        accepted: list[tuple[UnifiedEvent, dict[str, Any]]]
    ) -> list[dict[str, Any]]:
        actions: list[dict[str, Any]] = []
        index = 0
        while index < len(accepted):
            event, payload = accepted[index]
            kind = payload.get("event_type")
            if kind == "mouse_move":
                group = [event]
                cursor = index
                while cursor + 1 < len(accepted):
                    next_event, next_payload = accepted[cursor + 1]
                    if next_payload.get("event_type") != "mouse_move":
                        break
                    group.append(next_event)
                    cursor += 1
                next_is_click = (
                    cursor + 1 < len(accepted)
                    and accepted[cursor + 1][1].get("event_type") == "click"
                )
                if next_is_click:
                    click_event, click_payload = accepted[cursor + 1]
                    actions.append({
                        "action": "click",
                        "args": {"x": click_payload.get("x"), "y": click_payload.get("y")},
                        "start": group[0].event_time,
                        "events": group + [click_event],
                        "entries": accepted[index : cursor + 2],
                    })
                    index = cursor + 2
                    continue
                actions.append({
                    "action": "moveTo",
                    "args": {"x": payload.get("x"), "y": payload.get("y")},
                    "start": event.event_time,
                    "events": group,
                    "entries": accepted[index : cursor + 1],
                })
                index = cursor + 1
                continue
            if kind == "scroll":
                total = 0
                group = [event]
                cursor = index
                while (
                    cursor + 1 < len(accepted)
                    and accepted[cursor + 1][1].get("event_type") == "scroll"
                ):
                    cursor += 1
                    group.append(accepted[cursor][0])
                    total += int(accepted[cursor][1].get("delta", 0))
                total += int(payload.get("delta", 0))
                actions.append({
                    "action": "scroll", "args": {"delta": total},
                    "start": event.event_time, "events": group,
                    "entries": accepted[index : cursor + 1],
                })
                index = cursor + 1
                continue
            if kind in {"keydown", "keyup"}:
                keys: list[str] = []
                group = [event]
                cursor = index
                while cursor + 1 < len(accepted) and accepted[cursor + 1][1].get("event_type") in {
                    "keydown", "keyup"
                }:
                    cursor += 1
                    group.append(accepted[cursor][0])
                    key = accepted[cursor][1].get("key")
                    if key and key not in keys:
                        keys.append(key)
                first_key = payload.get("key")
                if first_key and first_key not in keys:
                    keys.insert(0, first_key)
                modifiers = {"ctrl", "shift", "alt", "cmd"}
                action = "hotkey" if any(key.lower() in modifiers for key in keys) else "write"
                actions.append({
                    "action": action, "args": {"keys": keys},
                    "start": event.event_time, "events": group,
                    "entries": accepted[index : cursor + 1],
                })
                index = cursor + 1
                continue
            if kind == "click":
                actions.append({
                    "action": "click",
                    "args": {"x": payload.get("x"), "y": payload.get("y")},
                    "start": event.event_time, "events": [event],
                    "entries": [accepted[index]],
                })
            index += 1
        return actions

    @staticmethod
    def _match_states(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        steps: list[dict[str, Any]] = []
        previous_hash: str | None = None
        for action in actions:
            state_frame = None
            for event, payload in action["entries"]:
                frame_hash = payload.get("frame_hash")
                if frame_hash is not None and frame_hash != previous_hash:
                    state_frame = event.payload_ref
                    previous_hash = frame_hash
                    break
            if state_frame is None and action["entries"]:
                state_frame = action["entries"][-1][0].payload_ref
            steps.append({
                "step_index": len(steps),
                "action": action["action"],
                "args": action["args"],
                "state_frame_ref": state_frame,
                "timestamp": action["start"].astimezone(timezone.utc).isoformat(),
                "source_event_ids": [event.event_id for event, _ in action["entries"]],
            })
        return steps

    def _backend(self) -> str:
        if not self._use_local_opencua:
            return "baseline_offline"
        if not OPENCUA_DATA_PROCESS.exists():
            raise PlatformError(
                "本地 OpenCUA DataProcessor 不存在，拒绝静默回退到公网",
                code="OPENCUA_UNAVAILABLE",
            )
        path = str(OPENCUA_DATA_PROCESS)
        if path not in sys.path:
            sys.path.insert(0, path)
        return "opencua_local"

    @staticmethod
    def _validate_with_opencua(steps: list[dict[str, Any]]) -> None:
        try:
            from src.schema.action import (
                GUIAction,
                GUIActionType,
                GUIElement,
                PyAutoGUIAction,
            )
            from src.schema.trajectory import Trajectory
        except ImportError as exc:
            raise PlatformError(
                "本地 OpenCUA DataProcessor 依赖缺失，拒绝静默回退",
                code="OPENCUA_UNAVAILABLE",
            ) from exc

        content = []
        for step in steps:
            action_type = GUIActionType(step["action"])
            target = GUIElement(
                bbox=(0.1, 0.1, 0.2, 0.2), image_size=(1920, 1080), text=step["action"]
            )
            content.append(
                GUIAction(
                    instruction=step["action"],
                    observation=step["state_frame_ref"],
                    guiactions=[
                        PyAutoGUIAction(action_type=action_type, target=target, args=step["args"])
                    ],
                )
            )
        Trajectory(task_id="m2-trajectory", type="end2end", content=content)

    @staticmethod
    def _estimate(content: dict[str, Any]) -> int:
        serialized = json.dumps(content, ensure_ascii=False, separators=(",", ":"))
        return max(1, len(serialized) // 4)
