"""死循环检测：工具名+参数哈希重复、状态指纹回退。

命中不重试、不换措辞继续绕，而是直接换策略（转人工）。
这是"模型觉得没办成但一直在办"的唯一可靠止损点。

计数口径分两种：
- 只读工具（query_order / track_logistics / ...）只在**当轮**内计数。
  用户跨轮追问同一订单是正常业务，不能判成死循环；
- 写工具（退款/退货/补券/改址）**跨轮**累计，防止同一笔操作被反复发起。
"""
from typing import List, Set, Tuple

from .errors import LoopDetected

MAX_SAME_CALL = 2


class Guard:
    def __init__(self, write_signatures: List[str] = None, fingerprints: Set[str] = None):
        # 跨轮保留的只有写操作签名；只读签名既不落库也不参与跨轮判重
        self.persisted: List[str] = list(write_signatures or [])
        self.turn: List[Tuple[str, bool]] = []
        self.fingerprints: Set[str] = set(fingerprints or [])

    def _count(self, signature: str, is_write: bool) -> int:
        same = sum(1 for s, _ in self.turn if s == signature)
        if is_write:
            same += sum(1 for s in self.persisted if s == signature)
        return same

    def check(self, signature: str, is_write: bool = False, state_fingerprint: str = "") -> None:
        same = self._count(signature, is_write)
        if same >= MAX_SAME_CALL:
            raise LoopDetected(
                "重复调用 %s 达到 %d 次" % (signature, same),
                user_message="这一步反复没有进展，我先转人工，避免让你重复等待。",
                detail={"signature": signature, "repeat": same},
            )
        if state_fingerprint and state_fingerprint in self.fingerprints:
            raise LoopDetected(
                "状态指纹回退（无新信息）",
                user_message="当前对话没有取得新进展，我转人工继续处理。",
            )
        if state_fingerprint:
            self.fingerprints.add(state_fingerprint)

    def record(self, signature: str, is_write: bool = False) -> None:
        self.turn.append((signature, is_write))

    def as_list(self) -> List[str]:
        """落库用：只保留写操作签名，避免只读查询污染下一轮判重。"""
        return (self.persisted + [s for s, is_write in self.turn if is_write])[-40:]
