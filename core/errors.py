"""平台业务异常。禁止用裸 Exception 兜底。"""

from __future__ import annotations


class PlatformError(Exception):
    """所有平台异常的基类。"""

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.message = message
        self.code = code


class ContractViolationError(PlatformError):
    """上游事件或下游输出不符合契约。"""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="CONTRACT_VIOLATION")


class AuthenticationError(PlatformError):
    """身份令牌无效。"""

    def __init__(self, message: str = "身份令牌无效") -> None:
        super().__init__(message, code="AUTHENTICATION_FAILED")


class PermissionDeniedError(PlatformError):
    """scope 或 tenant 不满足访问条件。拒绝必须带明确原因。"""

    def __init__(self, message: str, *, required_scope: str | None = None) -> None:
        super().__init__(message, code="PERMISSION_DENIED")
        self.required_scope = required_scope


class AmbiguousQueryError(PlatformError):
    """查询按本体消歧后仍存在多个候选指标，拒绝猜测并返回候选项。"""

    def __init__(self, message: str, candidates: list[str] | None = None) -> None:
        super().__init__(message, code="AMBIGUOUS_QUERY")
        self.candidates = list(candidates or [])


class FactNotFoundError(PlatformError):
    """指定 fact_id 不存在或当前身份不可见。"""

    def __init__(self, fact_id: str) -> None:
        super().__init__(f"fact 不存在或不可见: {fact_id}", code="FACT_NOT_FOUND")
        self.fact_id = fact_id


class QualityBlockedError(PlatformError):
    """数据被质量规则阻断，拒绝进入上下文，不降级返回部分数据。"""

    def __init__(self, message: str, *, rule_ids: list[str] | None = None) -> None:
        super().__init__(message, code="QUALITY_BLOCKED")
        self.rule_ids = list(rule_ids or [])


class QualityFactExpiredError(PlatformError):
    """质量 fact 已过 valid_to 有效期，拒绝返回。"""

    def __init__(self, fact_id: str) -> None:
        super().__init__(f"质量 fact 已过期: {fact_id}", code="FACT_EXPIRED")
        self.fact_id = fact_id


class CapabilityUnavailableError(PlatformError):
    """工具已注册但当前里程碑未实现，不返回伪造数据。"""

    def __init__(self, tool_name: str, milestone: str) -> None:
        super().__init__(
            f"工具 {tool_name} 将在 {milestone} 里程碑提供，当前不可用",
            code="CAPABILITY_UNAVAILABLE",
        )
        self.tool_name = tool_name
        self.milestone = milestone


class ComponentUnavailableError(PlatformError):
    """生产依赖组件或 SDK 缺失，启动必须 fail-closed。"""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="COMPONENT_UNAVAILABLE")


class AdapterError(PlatformError):
    """适配器统一错误类型；重试策略只识别 retryable。"""

    def __init__(self, message: str, *, code: str, retryable: bool,
                 source_id: str) -> None:
        super().__init__(message, code=code)
        self.retryable = retryable
        self.source_id = source_id


class RetryableAdapterError(AdapterError):
    def __init__(self, message: str, *, source_id: str) -> None:
        super().__init__(message, code="ADAPTER_RETRYABLE", retryable=True,
                         source_id=source_id)


class FatalAdapterError(AdapterError):
    def __init__(self, message: str, *, source_id: str) -> None:
        super().__init__(message, code="ADAPTER_FATAL", retryable=False,
                         source_id=source_id)


class AuthExpiredAdapterError(AdapterError):
    def __init__(self, message: str, *, source_id: str) -> None:
        super().__init__(message, code="ADAPTER_AUTH_EXPIRED", retryable=False,
                         source_id=source_id)


class CircuitOpenError(PlatformError):
    """三要素熔断已开启，拒绝后续执行。"""

    def __init__(
        self,
        message: str,
        *,
        tenant: str = "",
        scope: str = "",
        tripped_factors: list[str] | None = None,
    ) -> None:
        super().__init__(message, code="CIRCUIT_OPEN")
        self.tenant = tenant
        self.scope = scope
        self.tripped_factors = list(tripped_factors or [])


class ToolNotAllowedError(PlatformError):
    """子 Agent 尝试调用未授权或非白名单工具。"""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="TOOL_NOT_ALLOWED")


class InjectionBlockedError(PlatformError):
    """双引擎注入检测命中，阻断请求或返回。"""

    def __init__(self, message: str, *, reasons: list[str] | None = None) -> None:
        super().__init__(message, code="INJECTION_BLOCKED")
        self.reasons = list(reasons or [])


class ApprovalRequiredError(PlatformError):
    """高风险动作需要 Owner 审批；携带已持久化的待审批申请 ID。"""

    def __init__(
        self, approval_id: str, *, action: str = "", message: str | None = None
    ) -> None:
        super().__init__(
            message or f"动作 {action} 需要 Owner 审批，申请 ID: {approval_id}",
            code="APPROVAL_REQUIRED",
        )
        self.approval_id = approval_id
        self.action = action
