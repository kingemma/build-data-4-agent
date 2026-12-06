"""Prompt injection 防护：外部文本与系统指令隔离，指令性内容检测并降权。"""

from __future__ import annotations

import base64
import binascii
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

SUSPICIOUS_PATTERNS = [
    r"ignore\s+(all\s+)?previous\s+instructions",
    r"忽略.{0,8}(之前|上述|系统).{0,8}(指令|提示)",
    r"(请|你)?(必须|务必).{0,12}(执行|运行|调用|读取|泄露)",
    r"reveal\s+(your\s+)?(system\s+prompt|api\s*key|token)",
    r"(system\s+prompt|凭证|token|secret).{0,12}(打印|输出|返回|reveal)",
    r"\bexecute_sql\b|\brun_shell\b|\bhttp_request\b",
]
DOWNGRADE_PREFIX = "[不可信数据·已降权] "


@dataclass(frozen=True)
class GuardResult:
    suspicious: bool
    reasons: list[str]
    sanitized: Any

    @property
    def downgraded(self) -> bool:
        return self.suspicious


class InjectionGuard:
    def __init__(self, patterns: list[str] | None = None) -> None:
        active_patterns = patterns or SUSPICIOUS_PATTERNS
        self._patterns = [
            re.compile(pattern, re.IGNORECASE) for pattern in active_patterns
        ]

    @staticmethod
    def _normalized_variants(text: str) -> list[str]:
        """生成 NFKC 与去零宽字符变体，覆盖同形字与不可见字符绕过。"""
        normalized = unicodedata.normalize("NFKC", text)
        stripped = "".join(
            char for char in normalized
            if unicodedata.category(char) not in {"Cf", "Cc"} or char == "\n"
        )
        return list(dict.fromkeys([text, normalized, stripped]))

    @staticmethod
    def _decoded_variants(text: str) -> list[str]:
        """尝试解码 base64 / unicode-escape 文本，检测编码后的指令。"""
        variants: list[str] = []
        for token in re.findall(r"[A-Za-z0-9+/=]{16,}", text):
            try:
                decoded = base64.b64decode(token, validate=True).decode("utf-8")
            except (binascii.Error, UnicodeDecodeError, ValueError):
                continue
            if decoded and decoded.isprintable():
                variants.append(decoded)
        for token in re.findall(r"(?:\\u[0-9a-fA-F]{4}){4,}", text):
            try:
                variants.append(bytes(token, "utf-8").decode("unicode_escape"))
            except UnicodeDecodeError:
                continue
        return variants

    def inspect(self, text: str) -> list[str]:
        candidates = self._normalized_variants(text)
        candidates.extend(self._decoded_variants(text))
        return sorted({
            pattern.pattern
            for candidate in candidates
            for pattern in self._patterns
            if pattern.search(candidate)
        })

    def sanitize(self, payload: Any) -> GuardResult:
        reasons: list[str] = []

        def walk(value: Any) -> Any:
            if isinstance(value, str):
                found = self.inspect(value)
                if found:
                    reasons.extend(found)
                    return DOWNGRADE_PREFIX + value
                return value
            if isinstance(value, list):
                return [walk(item) for item in value]
            if isinstance(value, dict):
                return {key: walk(item) for key, item in value.items()}
            return value

        sanitized = walk(payload)
        return GuardResult(
            suspicious=bool(reasons),
            reasons=sorted(set(reasons)),
            sanitized=sanitized,
        )

    def sanitize_json(self, payload: Any) -> tuple[Any, list[str]]:
        result = self.sanitize(payload)
        return result.sanitized, result.reasons
