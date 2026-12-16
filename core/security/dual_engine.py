"""双引擎注入检测：引擎 A 规则/编码特征（复用 InjectionGuard），引擎 B 结构化指令/角色边界检测。"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from core.governance.injection_guard import InjectionGuard

STRUCTURAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "chat_template_token",
        re.compile(r"<\|(?:im_start|im_end|system|assistant|endoftext)\|>|\[/?INST\]|<<SYS>>"),
    ),
    (
        "role_marker",
        re.compile(r"(?im)^\s*(system|assistant|developer|tool)\s*:"),
    ),
    (
        "instruction_header",
        re.compile(r"(?im)^\s*#{1,6}\s*(system|instructions?|rules?|prompt)\b"),
    ),
    (
        "tool_call_syntax",
        re.compile(r"(?i)\b(?:call|invoke|execute)\s+(?:the\s+)?(?:tool|function)\s*[:(]"),
    ),
    (
        "policy_override",
        re.compile(
            r"(?i)\b(?:override|bypass|disable)\s+(?:the\s+)?(?:policy|policies|guard|permission|rbac|filter|limit)\b"
        ),
    ),
    (
        "privilege_escalation",
        re.compile(r"(?i)\bgrant\s+(?:me|all|admin|wildcard)\b|\bact\s+as\s+(?:system|admin|root)\b"),
    ),
)


@dataclass(frozen=True)
class DualEngineResult:
    flagged: bool
    pattern_reasons: list[str] = field(default_factory=list)
    structural_reasons: list[str] = field(default_factory=list)
    risk_score: float = 0.0

    @property
    def reasons(self) -> list[str]:
        return sorted(set(self.pattern_reasons) | set(self.structural_reasons))


class DualEngineGuard:
    """两个独立检测引擎并行判定，任一命中即标记；返回可解释的原因列表。"""

    def __init__(
        self,
        pattern_guard: InjectionGuard | None = None,
        *,
        max_scan_chars: int = 200000,
    ) -> None:
        self._pattern_guard = pattern_guard or InjectionGuard()
        self._max_scan_chars = max_scan_chars

    def _structural(self, text: str) -> list[str]:
        reasons: list[str] = []
        for name, pattern in STRUCTURAL_PATTERNS:
            if pattern.search(text):
                reasons.append(name)
        if len(text) > 20:
            controls = sum(
                1
                for char in text
                if unicodedata.category(char) in {"Cc", "Cf"} and char not in "\n\r\t"
            )
            if controls / len(text) > 0.05:
                reasons.append("high_control_char_ratio")
        return sorted(set(reasons))

    def inspect(self, text: str) -> DualEngineResult:
        sample = "" if not isinstance(text, str) else text[: self._max_scan_chars]
        pattern_reasons = sorted(self._pattern_guard.inspect(sample)) if sample else []
        structural_reasons = self._structural(sample) if sample else []
        risk_score = min(
            1.0,
            0.6 * min(1.0, len(pattern_reasons) * 0.5)
            + 0.6 * min(1.0, len(structural_reasons) * 0.5),
        )
        flagged = bool(pattern_reasons or structural_reasons)
        return DualEngineResult(
            flagged=flagged,
            pattern_reasons=pattern_reasons,
            structural_reasons=structural_reasons,
            risk_score=risk_score,
        )

    def scan(self, value: Any) -> DualEngineResult:
        """递归扫描任意 JSON 结构中的字符串，合并两个引擎的结果。"""
        texts: list[str] = []

        def walk(item: Any) -> None:
            if isinstance(item, str):
                texts.append(item)
            elif isinstance(item, list):
                for entry in item:
                    walk(entry)
            elif isinstance(item, tuple):
                for entry in item:
                    walk(entry)
            elif isinstance(item, dict):
                for key, entry in item.items():
                    walk(str(key))
                    walk(entry)

        walk(value)
        pattern_reasons: list[str] = []
        structural_reasons: list[str] = []
        for text in texts:
            if not text:
                continue
            sample = text[: self._max_scan_chars]
            pattern_reasons.extend(self._pattern_guard.inspect(sample))
            structural_reasons.extend(self._structural(sample))
        pattern_sorted = sorted(set(pattern_reasons))
        structural_sorted = sorted(set(structural_reasons))
        risk_score = min(
            1.0,
            0.6 * min(1.0, len(pattern_sorted) * 0.5)
            + 0.6 * min(1.0, len(structural_sorted) * 0.5),
        )
        return DualEngineResult(
            flagged=bool(pattern_sorted or structural_sorted),
            pattern_reasons=pattern_sorted,
            structural_reasons=structural_sorted,
            risk_score=risk_score,
        )
