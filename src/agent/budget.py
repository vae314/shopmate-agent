"""三重预算：步数 / 工具调用 / token。超限直接终止并降级转人工。"""
from dataclasses import dataclass

from .. import settings
from .errors import BudgetExceeded


@dataclass
class Budget:
    max_steps: int = None  # type: ignore[assignment]
    max_tool_calls: int = None  # type: ignore[assignment]
    max_tokens: int = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        self.max_steps = self.max_steps or settings.MAX_STEPS
        self.max_tool_calls = self.max_tool_calls or settings.MAX_TOOL_CALLS
        self.max_tokens = self.max_tokens or settings.MAX_TOKENS

    def check_step(self, used: int) -> None:
        if used >= self.max_steps:
            raise BudgetExceeded(
                "步数超过上限 %d" % self.max_steps,
                user_message="这个问题需要人工协助，我已为你转接售后同事。",
            )

    def check_tool_call(self, used: int) -> None:
        if used >= self.max_tool_calls:
            raise BudgetExceeded(
                "工具调用超过上限 %d" % self.max_tool_calls,
                user_message="操作步骤过多，我先把情况记录并转人工处理。",
            )

    def check_tokens(self, used: int) -> None:
        if used >= self.max_tokens:
            raise BudgetExceeded(
                "token 超过上限 %d" % self.max_tokens,
                user_message="本次会话过长，我转人工继续为你处理。",
            )

    def as_dict(self) -> dict:
        return {
            "max_steps": self.max_steps,
            "max_tool_calls": self.max_tool_calls,
            "max_tokens": self.max_tokens,
        }
