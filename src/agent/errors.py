"""显式失败：工具异常不吞、不圆场。

每个错误都带 code（给机器）、user_message（给用户）、audit（是否要记审计）。
用户看到的永远是"没办成 + 为什么 + 下一步怎么办"，而不是一个编出来的好消息。
"""
from typing import Any, Dict, Optional


class AgentError(Exception):
    code = "agent_error"
    http_status = 400

    def __init__(
        self,
        message: str,
        user_message: Optional[str] = None,
        audit: bool = False,
        detail: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(message)
        self.message = message
        self.user_message = user_message or message
        self.audit = audit
        self.detail = detail or {}

    def as_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "user_message": self.user_message,
            "detail": self.detail,
        }


class ParamError(AgentError):
    code = "param_invalid"
    http_status = 422


class PolicyViolation(AgentError):
    code = "policy_violation"
    http_status = 409


class AuthzError(AgentError):
    code = "authz_denied"
    http_status = 403
    audit = True


class ToolExecutionError(AgentError):
    code = "tool_failed"
    http_status = 502


class ToolTimeout(ToolExecutionError):
    code = "tool_timeout"


class BudgetExceeded(AgentError):
    code = "budget_exceeded"
    http_status = 429


class LoopDetected(AgentError):
    code = "loop_detected"
    http_status = 409


class ConfirmationRequired(AgentError):
    code = "confirmation_required"
    http_status = 202
