"""时序压缩器：分层聚合 + 变点检测 + 异常段原始精度保留。"""

from core.compression.timeseries.compressor import Point, TimeseriesCompressor

__all__ = ["Point", "TimeseriesCompressor"]
