"""漂移检测纯 Python 实现：KS、PSI、Wasserstein、卡方、JS。

数值字段基于直方图对齐后计算；Wasserstein 以基线取值范围归一化（无量纲），
以便不同量纲字段共用同一阈值。分类字段按取值概率向量对齐后计算。
"""

from __future__ import annotations

import math
from typing import Any

from core.quality.models import (
    DriftMethod,
    DriftSettings,
    FieldProfile,
)

EPSILON = 1e-9


def _normalize_counts(counts: list[float]) -> list[float]:
    total = sum(counts)
    if total <= 0:
        return [0.0 for _ in counts]
    return [value / total for value in counts]


def _align_histograms(
    baseline: FieldProfile, current: FieldProfile, bins: int = 20
) -> tuple[list[float], list[float], list[float], float, float]:
    """把两组直方图重采样到公共 bin 上，返回 (lower_edges, width, p, q, range)。"""
    all_bins = [*baseline.bins, *current.bins]
    if not all_bins:
        return [0.0], 0.0, [], [], 0.0
    low = min(float(item["lower"]) for item in all_bins)
    high = max(float(item["upper"]) for item in all_bins)
    if high <= low:
        high = low + 1.0
    baseline_range = (
        max(float(baseline.max or 0.0) - float(baseline.min or 0.0), 0.0)
        if baseline.kind == "numeric"
        else 0.0
    )
    if baseline_range <= 0:
        baseline_range = max(high - low, 1.0)
    width = (high - low) / bins
    bin_count = bins if high > low else 1
    lower_edges = [low + index * width for index in range(bin_count)]

    def resample(profile: FieldProfile) -> list[float]:
        result = [0.0 for _ in range(bin_count)]
        for item in profile.bins:
            left = float(item["lower"])
            right = float(item["upper"])
            count = float(item["count"])
            if count <= 0:
                continue
            if right <= left:
                index = min(max(int((left - low) / width), 0), bin_count - 1)
                result[index] += count
                continue
            for index in range(bin_count):
                bin_left = low + index * width
                bin_right = bin_left + width
                overlap = min(right, bin_right) - max(left, bin_left)
                if overlap > 0:
                    result[index] += count * (overlap / (right - left))
        total = sum(result)
        if total > 0:
            result = [value * (sum(item["count"] for item in profile.bins) / total) for value in result]
        return result

    baseline_counts = resample(baseline)
    current_counts = resample(current)
    p = _normalize_counts(baseline_counts)
    q = _normalize_counts(current_counts)
    return lower_edges, width, p, q, baseline_range


def _categorical_vector(profile_a: FieldProfile, profile_b: FieldProfile) -> tuple[list[str], list[float], list[float]]:
    keys = sorted(set(profile_a.value_counts) | set(profile_b.value_counts))
    if not keys:
        return [], [], []
    p = _normalize_counts([float(profile_a.value_counts.get(key, 0)) for key in keys])
    q = _normalize_counts([float(profile_b.value_counts.get(key, 0)) for key in keys])
    return keys, p, q


def _ks_from_probs(p: list[float], q: list[float]) -> float:
    if not p or not q:
        return 0.0
    cumulative_p = 0.0
    cumulative_q = 0.0
    maximum = 0.0
    for value_p, value_q in zip(p, q):
        cumulative_p += value_p
        cumulative_q += value_q
        maximum = max(maximum, abs(cumulative_p - cumulative_q))
    return maximum


def _psi_from_probs(p: list[float], q: list[float]) -> float:
    if not p or not q:
        return 0.0
    total = 0.0
    for value_p, value_q in zip(p, q):
        left = max(value_p, EPSILON)
        right = max(value_q, EPSILON)
        total += (left - right) * math.log(left / right)
    return max(total, 0.0)


def _wasserstein_weighted(p: list[float], q: list[float], width: float) -> float:
    """返回 sum |CDF diff| * bin_width（单位：与输入同量纲）。"""
    if not p or not q:
        return 0.0
    cumulative_p = 0.0
    cumulative_q = 0.0
    total = 0.0
    for value_p, value_q in zip(p, q):
        cumulative_p += value_p
        cumulative_q += value_q
        total += abs(cumulative_p - cumulative_q)
    return total * max(width, 0.0)


def _js_from_probs(p: list[float], q: list[float]) -> float:
    if not p or not q:
        return 0.0
    total = 0.0
    for value_p, value_q in zip(p, q):
        middle = 0.5 * (value_p + value_q)
        if value_p > 0 and middle > 0:
            total += 0.5 * value_p * math.log2(value_p / middle)
        if value_q > 0 and middle > 0:
            total += 0.5 * value_q * math.log2(value_q / middle)
    return max(total, 0.0)


def _regularized_gamma_q(a: float, x: float) -> float:
    """上正则化不完全 gamma 函数 Q(a, x)，用于卡方分布生存函数。"""
    if x <= 0:
        return 1.0
    if a <= 0:
        return 0.0
    if x < a + 1.0:
        # 级数展开计算 P(a, x)，再取 1 - P
        term = 1.0 / a
        total = term
        n = 1
        while n < 1000:
            term *= x / (a + n)
            total += term
            if abs(term) < abs(total) * 1e-12:
                break
            n += 1
        p_value = total * math.exp(-x + a * math.log(x) - math.lgamma(a))
        return max(0.0, min(1.0, 1.0 - p_value))
    # Lentz 连分式
    tiny = 1e-30
    b = x + 1.0 - a
    c = 1.0 / tiny
    d = 1.0 / b
    h = d
    for index in range(1, 1000):
        an = -index * (index - a)
        b += 2.0
        d = an * d + b
        if abs(d) < tiny:
            d = tiny
        c = b + an / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-12:
            break
    q_value = math.exp(-x + a * math.log(x) - math.lgamma(a)) * h
    return max(0.0, min(1.0, q_value))


def chi_square_test(
    baseline_counts: list[float], current_counts: list[float]
) -> tuple[float, float, int]:
    """两样本卡方检验：对零频 bin 做 +0.5 平滑，期望按当前总量缩放基线概率。

    返回 (卡方统计量, p 值, 自由度)；零期望导致的除零与稀疏 bin 偏差均已规避。
    """
    pairs = [
        (max(float(base), 0.0), max(float(cur), 0.0))
        for base, cur in zip(baseline_counts, current_counts)
    ]
    total_current = sum(cur for _, cur in pairs)
    total_base = sum(base for base, _ in pairs)
    if total_current <= 0 or total_base <= 0 or not pairs:
        return 0.0, 1.0, 0
    smoothing = 0.5
    bin_count = len(pairs)
    baseline_mass = total_base + smoothing * bin_count
    statistic = 0.0
    effective_bins = 0
    for base, cur in pairs:
        probability = (base + smoothing) / baseline_mass
        expected = total_current * probability
        if expected <= 0:
            continue
        statistic += (cur - expected) ** 2 / expected
        effective_bins += 1
    degrees = max(effective_bins - 1, 0)
    if degrees <= 0:
        return 0.0, 1.0, 0
    p_value = _regularized_gamma_q(degrees / 2.0, statistic / 2.0)
    return statistic, p_value, degrees


def compute_drift(
    baseline: FieldProfile,
    current: FieldProfile,
    method: DriftMethod,
    settings: DriftSettings | None = None,
    threshold: float | None = None,
) -> dict[str, Any]:
    """计算单字段单方法的漂移结果，返回 statistic/threshold/drifted/p_value/details。"""
    settings = settings or DriftSettings()
    resolved_threshold = (
        float(threshold) if threshold is not None else settings.threshold_for(method)
    )
    details: dict[str, Any] = {
        "baseline_kind": baseline.kind,
        "current_kind": current.kind,
        "baseline_count": baseline.count,
        "current_count": current.count,
    }
    if baseline.kind == "numeric" or current.kind == "numeric":
        lower_edges, width, p, q, baseline_range = _align_histograms(baseline, current)
        details["bins"] = len(p)
        details["bin_width"] = width
        if method == DriftMethod.KS:
            statistic = _ks_from_probs(p, q)
            drifted = statistic >= resolved_threshold
        elif method == DriftMethod.PSI:
            statistic = _psi_from_probs(p, q)
            drifted = statistic >= resolved_threshold
        elif method == DriftMethod.WASSERSTEIN:
            raw = _wasserstein_weighted(p, q, width)
            statistic = raw / baseline_range if baseline_range > 0 else raw
            details["raw_wasserstein"] = raw
            drifted = statistic >= resolved_threshold
        elif method == DriftMethod.JS:
            statistic = _js_from_probs(p, q)
            drifted = statistic >= resolved_threshold
        else:
            baseline_counts = [value * sum(item["count"] for item in baseline.bins) for value in p]
            current_counts = [value * sum(item["count"] for item in current.bins) for value in q]
            statistic, p_value, degrees = chi_square_test(baseline_counts, current_counts)
            details["degrees_of_freedom"] = degrees
            details["p_value"] = p_value
            drifted = p_value < resolved_threshold
            return {
                "statistic": max(statistic, 0.0),
                "threshold": resolved_threshold,
                "drifted": drifted,
                "p_value": p_value,
                "details": details,
            }
        return {
            "statistic": max(statistic, 0.0),
            "threshold": resolved_threshold,
            "drifted": drifted,
            "p_value": None,
            "details": details,
        }

    keys, p, q = _categorical_vector(baseline, current)
    details["categories"] = len(keys)
    if not p or not q:
        return {
            "statistic": 0.0,
            "threshold": resolved_threshold,
            "drifted": False,
            "p_value": None,
            "details": details,
        }
    if method == DriftMethod.KS:
        statistic = _ks_from_probs(p, q)
        drifted = statistic >= resolved_threshold
    elif method == DriftMethod.PSI:
        statistic = _psi_from_probs(p, q)
        drifted = statistic >= resolved_threshold
    elif method == DriftMethod.WASSERSTEIN:
        statistic = _wasserstein_weighted(p, q, 1.0)
        drifted = statistic >= resolved_threshold
    elif method == DriftMethod.JS:
        statistic = _js_from_probs(p, q)
        drifted = statistic >= resolved_threshold
    else:
        baseline_counts = [float(baseline.value_counts.get(key, 0)) for key in keys]
        current_counts = [float(current.value_counts.get(key, 0)) for key in keys]
        statistic, p_value, degrees = chi_square_test(baseline_counts, current_counts)
        details["degrees_of_freedom"] = degrees
        details["p_value"] = p_value
        return {
            "statistic": max(statistic, 0.0),
            "threshold": resolved_threshold,
            "drifted": p_value < resolved_threshold,
            "p_value": p_value,
            "details": details,
        }
    return {
        "statistic": max(statistic, 0.0),
        "threshold": resolved_threshold,
        "drifted": drifted,
        "p_value": None,
        "details": details,
    }
