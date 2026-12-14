"""统一资产目录。"""

from core.catalog.models import AssetKind, AssetRecord, Namespace
from core.catalog.store import AssetCatalog

__all__ = ["AssetCatalog", "AssetKind", "AssetRecord", "Namespace"]
