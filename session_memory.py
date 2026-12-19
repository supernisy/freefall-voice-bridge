"""语音会话工作记忆（add-session-working-memory，v0.10.0）——座舱短期指代上下文。

车机记忆的灵魂：用户说「再大一点」「换一个」「刚才那个」「把它关掉」时，这些指代需要
锚定到刚刚那几轮任务上。座舱长期记忆（cabin_memory.py / LMR）管「偏好、场景、经历」，
本模块只管「刚才那几句话」：

  - 进程内、仅本机内存，不落盘、不跨会话（重启即清空）
  - 只保存最近 N 轮（默认 5 轮）、每轮 TTL 过期即丢（默认 300 秒）、注入有字节预算（≤600B）
  - 每轮记录：用户这句话（截断）、成功/失败、耗时、执行器提供的动作摘要（可选，≤3 条）
  - 执行前生成 [会话上下文] 段交给 planner（随 planner prompt 上云，有预算上限，不是全量历史）
  - 不替代 LMR 长期记忆；`--mem off` 关闭长期记忆时，短期上下文仍独立生效（反之 `--workmem off` 亦然）
  - 任何异常静默降级为空上下文，绝不卡主流程
"""
import re
import time
from collections import deque
from dataclasses import dataclass, field

WORKMEM_TURNS = 5         # 默认保留最近几轮
WORKMEM_TTL_SEC = 300.0   # 每轮有效期（秒）
WORKMEM_BUDGET = 600      # 注入 planner 的 [会话上下文] 段字节上限
TURN_TEXT_MAX = 60        # 单轮用户话语最大字符数
ACTION_KEEP = 3           # 每轮保留的动作摘要条数
ACTION_CHARS = 60         # 单条动作摘要最大字符数
HEADER = "[会话上下文]（最近几轮任务，仅本机短期记忆；指代/省略句请结合它理解）"


@dataclass
class Turn:
    text: str
    ok: bool
    ts: float
    elapsed: float = 0.0
    actions: tuple = field(default_factory=tuple)


def _flat(text, limit):
    """压成单行并截断（防止换行破坏注入段落结构）。"""
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return s[:limit]


def _age(now, ts):
    d = max(0, int(now - ts))
    if d < 60:
        return f"{d}秒前"
    if d < 3600:
        return f"{d // 60}分钟前"
    return f"{d // 3600}小时前"


class WorkingMemory:
    """进程内短期任务环（最近 N 轮 + TTL + 节流打包）。clock 可注入便于单测。"""

    def __init__(self, max_turns=WORKMEM_TURNS, ttl_sec=WORKMEM_TTL_SEC):
        self.max_turns = max(1, int(max_turns))
        self.ttl_sec = float(ttl_sec)
        self._turns = deque()  # 旧 → 新

    def clear(self):
        self._turns.clear()

    def _drop_expired(self, now):
        while self._turns and now - self._turns[0].ts > self.ttl_sec:
            self._turns.popleft()

    def add(self, text, ok=True, elapsed=0.0, actions=None, now=None):
        """任务执行完成后记一轮；空文本忽略。返回 Turn 或 None。"""
        t = _flat(text, TURN_TEXT_MAX)
        if not t:
            return None
        now = time.time() if now is None else float(now)
        acts = []
        for a in actions or ():
            a = _flat(a, ACTION_CHARS)
            if a and a not in acts:
                acts.append(a)
        turn = Turn(text=t, ok=bool(ok), ts=now, elapsed=max(0.0, float(elapsed or 0.0)),
                    actions=tuple(acts[-ACTION_KEEP:]))
        self._turns.append(turn)
        while len(self._turns) > self.max_turns:
            self._turns.popleft()
        self._drop_expired(now)
        return turn

    def recent(self, now=None):
        """有效轮次（旧→新）。"""
        now = time.time() if now is None else float(now)
        self._drop_expired(now)
        return list(self._turns)

    def build_context(self, now=None, budget=WORKMEM_BUDGET):
        """生成注入 planner 的 [会话上下文] 段（最新一轮在最前）；无有效轮次返回 ""。
        总字节数（UTF-8）严格 ≤ budget。"""
        now = time.time() if now is None else float(now)
        turns = self.recent(now)
        if not turns or budget <= 0:
            return ""
        lines = [HEADER]
        used = len(HEADER.encode("utf-8"))
        labels = ("上一句", "再上一句")
        for i, t in enumerate(reversed(turns)):
            label = labels[i] if i < len(labels) else "更早"
            res = "成功" if t.ok else "失败"
            block = [f"- {label}（{_age(now, t.ts)}，{res}）：{t.text}"]
            if t.actions:
                block.append("  - 动作：" + "；".join(t.actions))
            add = sum(len(x.encode("utf-8")) + 1 for x in block)
            if used + add > budget:
                if i == 0:
                    # 连最新一轮都放不下：至少放截断的主行（不丢上一句指代锚点）
                    room = budget - used - 4
                    if room > 8:
                        b = block[0].encode("utf-8")
                        while len(b) + used + 1 > budget and len(b) > 4:
                            b = b[:-1]
                        lines.append(b.decode("utf-8", "ignore") + "…")
                break
            lines.extend(block)
            used += add
        out = "\n".join(lines)
        if len(out.encode("utf-8")) > budget:
            b = out.encode("utf-8")[:budget]
            out = b.decode("utf-8", "ignore")
        return out
