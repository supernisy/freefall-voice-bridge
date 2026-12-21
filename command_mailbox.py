"""指令邮箱（add-command-mailbox，v0.20.0）：任务执行中听到的话不丢。

背景（2026-12-21 用户反馈）：执行 A 指令期间说 B，旧逻辑一律 `[过滤] 任务期间听到的话不执行` 丢弃；
但用户改口/补一句时，B 不应该消失。业界做法（Kiro Steer/Queue/Cancel、OpenAI Realtime 打断与取消分离）：
  - Queue 排队：任务执行中听到的新话入邮箱，当前任务结束后自动接着执行（FIFO）
  - Steer 改口：话里带「不对 / 改成 / 换成 / 应该是 / 说错了…」→ 清空旧队列、中止当前任务、新话排最前
  - Cancel 停止：停止词路径（即时刹车 / 层2）照旧生效，并清空邮箱（停止 = 全停，不用再补话）

本模块只放纯逻辑（判定/队列/分类），不碰 asyncio / 进程；语音桥接线在 voice_bridge.py。
"""
import re
import time
from collections import deque

MAILBOX_MAX = 5           # 邮箱容量上限（防止连续说话堆太长；满了明确提示丢弃）
MAILBOX_MODES = ("on", "off")

# 改口（Steer）词：句首「不对 / 不是… / 说错了 / 改口 / 应该是…」或句中「改成 / 换成 / 换个 / 不是要…」
_STEER_START_RE = re.compile(
    r"^(?:不对|不是(?!吗|不|挺|很|说)|说错了?|搞错了?|改口|应该是|重来|重新(?:说|来)|换个|换成|改成|改为)")
_STEER_ANY_RE = re.compile(
    r"(?:不对|说错了?|搞错了?|改口|改成|改为|换成|换个|应该是|"
    r"不是(?:要|让|这个|这么|打开|做|那个)|不要(?:这个|打开|做|那个)|先别)")


def _clean(text):
    return str(text or "").strip().strip(" ，,。.！!？?：:、~～").lower()


def is_steer(text):
    """这句话是不是在改口（Steer）？True=改口（中止当前任务改做新话）；False=普通补充（排队）。"""
    t = _clean(text)
    if not t:
        return False
    return bool(_STEER_START_RE.search(t) or _STEER_ANY_RE.search(t))


_STEER_MARK_RE = re.compile(r"(?:改成|改为|换成|换个|重来|应该是)[，,：:\s]*")


def steer_instruction(text):
    """把改口句收敛成真正要执行的指令：
    「不是打开记事本，改成打开计算器」→「打开计算器」；「不对，打开计算器」→「打开计算器」；
    「不要打开记事本，打开计算器」→「打开计算器」；不含改口结构时原样返回（去首尾标点）。"""
    raw = str(text or "").strip()
    t = raw.strip(" ，,。.！!？?：:、~～")
    if not t:
        return ""
    # 1) 「…改成/换成/改为/应该是 X」→ 取最后一个改口标记之后
    ms = list(_STEER_MARK_RE.finditer(t))
    if ms:
        tail = t[ms[-1].end():].strip(" ，,。.！!？?：:、~～")
        if len(tail) >= 2:
            return tail
    # 2) 句首否定/改口 + 逗号/停顿：「不对，打开计算器」「不是这个，打开计算器」
    m = re.match(r"^(?:不对|不是(?!吗|不|挺|很|说)[^，,。.！!？?]{0,8}|说错了?|搞错了?|改口|不要(?:这个|打开|做|那个)?|先别)"
                 r"[，,：:\s]+(.+)$", t)
    if m:
        tail = m.group(1).strip(" ，,。.！!？?：:、~～")
        if len(tail) >= 2:
            return tail
    # 2b) 句首否定带长宾语再接逗号：「不要打开记事本，打开计算器」→ 取最后一个逗号后的指令
    if re.match(r"^(?:不要|别|不是|不对|先别|不用)", t) and ("，" in t or "," in t):
        tail = re.split(r"[，,]", t)[-1].strip(" ，,。.！!？?：:、~～")
        if len(tail) >= 2:
            return tail
    # 3) 其余原样（去首尾标点）
    return t


# 光杆否定（「不对」「不是」「重来」）：只中止当前任务 + 清空队列，不把这两个字当新指令执行
STEER_BARE_NEGATIONS = {"不对", "不是", "错了", "说错", "说错了", "搞错", "搞错了",
                        "改口", "算了", "重来", "重说", "重新说", "不是这个", "不对不对"}


class CommandMailbox:
    """任务执行中听到的话的暂存队列（FIFO；改口可插队到最前）。"""

    def __init__(self, maxlen=MAILBOX_MAX):
        try:
            self.maxlen = max(1, int(maxlen))
        except (TypeError, ValueError):
            self.maxlen = MAILBOX_MAX
        self._items = deque()

    def __len__(self):
        return len(self._items)

    def items(self):
        return list(self._items)

    def enqueue(self, text, src="执行中", front=False, ts=None):
        """入队；满员返回 None，否则返回当前排队序号（1 起）。"""
        text = str(text or "").strip()
        if not text:
            return None
        if len(self._items) >= self.maxlen:
            return None
        item = {"text": text, "src": src, "ts": time.time() if ts is None else float(ts)}
        if front:
            self._items.appendleft(item)
        else:
            self._items.append(item)
        return len(self._items)

    def pop(self):
        """取队首；空队列返回 None。"""
        return self._items.popleft() if self._items else None

    def clear(self):
        """清空队列，返回清掉的条数（停止词刹车时调用）。"""
        n = len(self._items)
        self._items.clear()
        return n
