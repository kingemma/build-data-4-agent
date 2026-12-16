"""安全加固组件：AST LIMIT 护栏、双引擎注入检测、三要素熔断与安全配置。"""

from core.security.circuit_breaker import FACTORS, ThreeFactorCircuitBreaker
from core.security.config import (
    AstLimitSettings,
    CircuitBreakerSettings,
    DualEngineSettings,
    HitlSettings,
    SecurityDocument,
    SecuritySettings,
    SecurityStore,
    resolve_security_path,
)
from core.security.dual_engine import DualEngineGuard, DualEngineResult
from core.security.limits import (
    AST_MAX_FILTERS,
    AST_MAX_JOINS,
    AST_MAX_LIMIT,
    AST_MAX_NODES,
    enforce_ast_limits,
)
from core.security.service import SecurityService
from core.security.store import SecurityRuntimeStore

__all__ = [
    "AST_MAX_FILTERS",
    "AST_MAX_JOINS",
    "AST_MAX_LIMIT",
    "AST_MAX_NODES",
    "AstLimitSettings",
    "CircuitBreakerSettings",
    "DualEngineGuard",
    "DualEngineResult",
    "DualEngineSettings",
    "FACTORS",
    "HitlSettings",
    "SecurityDocument",
    "SecurityRuntimeStore",
    "SecurityService",
    "SecuritySettings",
    "SecurityStore",
    "ThreeFactorCircuitBreaker",
    "enforce_ast_limits",
    "resolve_security_path",
]
