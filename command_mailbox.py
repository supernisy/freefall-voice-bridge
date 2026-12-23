"""指令邮箱（add-command-mailbox，v0.20.0）：任务执行中听到的话不丢。

背景（2026-12-21 用户反馈）：执行 A 指令期间说 B，旧逻辑一律 `[过滤] 任务期间听到的话不执行` 丢弃；
但用户改口/补一句时，B 不应该消失。业界做法（Kiro Steer/Queue/Cancel、OpenAI Realtime 打断与取消分离）：
  - Queue 排队：任务执行中听到的新话入邮箱，当前任务结束后自动接着执行（FIFO）
  - Steer 改口：话里带改口/更正标记 → 清空旧队列、中止当前任务、新话排最前
  - Cancel 停止：停止词路径（即时刹车 / 层2）照旧生效，并清空邮箱（停止 = 全停，不用再补话）

改口判定的词表与规则不自己拍脑袋枚举——v0.21.0 起借自开源项目 xubochen520/voice-ctl
（`voice_ctl/lexicon.py` 的 CORRECTION_MARKERS / NEGATIONS / TRAILING_GLUE 与
`detect_correction` 的两条规则）：
  - 更正标记（说错了/不对/呸/口误/当我没说…）：从最右标记开始试——
    A. 标记后面还跟着一条像样的新指令（标记在句首/停顿后，或后面以开关动词开头）→ 改口，取后半句；
    B. 标记在句尾或整句只有标记（「打开记事本，不对」「呸」「说错了」）→ 整句作废（只停不执行）。
  - voice-ctl 的「算了/取消」不进更正标记（实测「打开微信，算了」会误作废整句）。
  - 额外保留我们自己的替换引导词「改成/改为/换成/换个/应该是」（桌面通用指令没有固定的开关动词）。

本模块只放纯逻辑（判定/队列/分类），不碰 asyncio / 进程；语音桥接线在 voice_bridge.py。
"""
import re
import time
from collections import deque

MAILBOX_MAX = 5           # 邮箱容量上限（防止连续说话堆太长；满了明确提示丢弃）
MAILBOX_MODES = ("on", "off")

# ---- 词表/规则：借自 xubochen520/voice-ctl（voice_ctl/lexicon.py），按其注释里的实测教训保留 ----
_PUNCT = " \t\r\n,，。.!！?？、;；:：~～…\"'“”‘’「」『』()（）【】"
# 停顿分隔符写成显式字符类（voice-ctl 教训：不能写 [,，。;；!！?？\s] 这种区间，会把汉字当分隔符）
_CLAUSE_SEP = re.compile(r"[,，。.．;；:：!！?？~～、\s]+")
TRAILING_GLUE = ("一下子", "一下", "好不好", "好吗", "好么", "谢谢", "吧", "啊", "呀", "呢", "哦", "嘛", "了")
OPEN_VERBS = ("打开", "开启", "启动", "运行", "开一下", "开个", "进入", "切换到", "切换至", "切到", "跳到", "去", "上", "开")
CLOSE_VERBS = ("关闭", "关掉", "关了", "关上", "退出", "结束", "停止", "终止", "关")
FORCE_VERBS = ("强制关闭", "强制关掉", "强制退出", "强制结束", "强行关闭", "强行关掉", "强行结束",
               "强行退出", "结束进程", "杀掉", "杀死", "干掉")
NEGATIONS = ("不要", "不是", "别", "不用", "不想", "不必", "不需要", "无需", "不许", "不能", "先别")
_NEG_LEAD_RE = re.compile(r"^(?:%s)" % "|".join(sorted(NEGATIONS, key=len, reverse=True)))

# 自我更正标记（voice-ctl CORRECTION_MARKERS + 桌面口语常见变体）
CORRECTION_MARKERS = (
    "呸呸呸", "我呸", "呸", "说错了", "我说错了", "说错", "讲错了", "口误",
    "不对不对", "不对", "重说", "重新说", "当我没说",
    "改口", "搞错了", "搞错", "错了",
    "不是这个", "不是那个",
)
# 替换引导词：最后一个标记之后就是新指令（「不是打开记事本，改成打开计算器」→ 打开计算器）
_STEER_REPLACE_RE = re.compile(r"(?:改成|改为|换成|换个|应该是|重来)[，,：:\s]*")

# 光杆否定（改口后没有新指令 / 整句作废）：只中止当前任务 + 清空队列，不把这两个字当新指令执行
STEER_BARE_NEGATIONS = {
    "不对", "不对不对", "不是", "不是这个", "不是那个", "错了", "说错", "说错了", "我说错了",
    "讲错了", "口误", "改口", "搞错", "搞错了", "呸", "呸呸呸", "我呸", "算了", "重来", "重说",
    "重新说", "当我没说", "不要", "不用", "不用了", "别",
}


def _strip(s):
    return str(s or "").strip(_PUNCT)


def _strip_trailing_glue(text, glue=TRAILING_GLUE):
    """反复剥掉句尾口头禅（「打开计算器吧」→「打开计算器」）；剥空则保留原样。"""
    s = _strip(text)
    changed = True
    while changed and s:
        changed = False
        for g in sorted(glue, key=len, reverse=True):
            if s.endswith(g) and len(s) > len(g):
                s = _strip(s[:-len(g)])
                changed = True
                break
    return s


def _clean_tail(t):
    """去掉句尾口头禅；剥完不足 2 字（「算了」→「算」）则不剥，保留原词。"""
    s = _strip(t)
    c = _strip_trailing_glue(s)
    return c if len(c) >= 2 else s


def _starts_command(text):
    """这段文字像不像一条新命令（voice-ctl `_starts_command`：以开关/强制动词开头）。"""
    c = _strip(text)
    return any(c.startswith(v) for v in OPEN_VERBS + CLOSE_VERBS + FORCE_VERBS if len(v) > 1)


def detect_correction(text):
    """自我更正检测（voice-ctl `detect_correction`）：返回 (可用文本, 是否整句作废)。

    - 从最右的更正标记开始：后面还有新指令 → (新指令, False)；标记在句尾且前面有内容 → ("", True)
    - 标记夹在词中间/后面不成立（「提醒我不对账」）→ 原样返回 (原文, False)
    - 整句就是标记（「不对」「说错了」「呸」）→ ("", True)
    """
    s = _strip(text)
    if not s:
        return s, False
    hits = []
    for m in CORRECTION_MARKERS:
        start = 0
        while True:
            i = s.find(m, start)
            if i < 0:
                break
            hits.append((i, m))
            start = i + 1
    hits.sort(key=lambda x: (x[0], len(x[1])), reverse=True)
    for i, m in hits:
        after = _strip(s[i + len(m):])
        raw_before = s[:i]
        before = _strip(raw_before)
        # 看「原始前文」的最后一个字符是不是停顿标点（strip 过会把逗号剥掉，导致永远判不出来）
        at_clause_start = (not before) or (_CLAUSE_SEP.fullmatch(raw_before[-1]) is not None)
        if after:
            if _starts_command(after) or (at_clause_start and len(after) >= 2):
                return _clean_tail(after), False
            continue
        if before:
            return "", True
        # 标记在句首、后面也没内容（「不对」）→ 下面按整句就是标记处理
    if s in CORRECTION_MARKERS or _strip_trailing_glue(s) in CORRECTION_MARKERS:
        return "", True
    return s, False


def steer_instruction(text):
    """把改口句收敛成真正要执行的指令；返回 "" 表示「只停不执行」（光杆否定 / 整句作废）。

    「不是打开记事本，改成打开计算器」→「打开计算器」；「不对，打开计算器」→「打开计算器」；
    「不要打开记事本，打开计算器」→「打开计算器」；「不对」「说错了」「打开记事本，不对」→ ""；
    非改口句原样返回（去首尾标点）。"""
    raw = str(text or "").strip()
    t = _strip(raw)
    if not t:
        return ""
    # 1) 替换引导词：取最后一个「改成/改为/换成/换个/应该是/重来」之后
    ms = list(_STEER_REPLACE_RE.finditer(t))
    if ms:
        tail = _clean_tail(t[ms[-1].end():])
        if len(tail) >= 2:
            return tail
        # 「改成」后面没内容 → 继续走更正标记/否定路径
    # 2) 自我更正标记（voice-ctl 规则）
    usable, voided = detect_correction(t)
    if voided:
        return ""
    if usable != t:
        return _strip(usable)
    # 3) 句首否定（「不要打开记事本，打开计算器」/「不是打开记事本」）
    if _NEG_LEAD_RE.match(t):
        segs = [x for x in _CLAUSE_SEP.split(t) if _strip(x)]
        if len(segs) >= 2:
            tail = _clean_tail(segs[-1])
            if len(tail) >= 2 and not _NEG_LEAD_RE.match(tail):
                return tail
        return ""   # 整句就是否定 → 只停不执行
    return t


def is_steer(text):
    """这句话是不是在改口（Steer）？True=改口（中止当前任务改做新话/只停）；False=普通补充（排队）。"""
    t = _strip(text)
    if not t:
        return False
    return steer_instruction(t) != t


# ---- 改口续做（add-midtask-redirect，v0.33.0）----
REDIRECT_MAX_DEFAULT = 3       # 同一任务连续改口上限；超过退化为普通排队（防死循环）
AMEND_MAX_LEN = 400            # 续做指令总长上限（超出截断原任务尾部）

_AMEND_HEAD = "原任务："
_AMEND_MID = "。主人改口："
_AMEND_TAIL = "。请在当前屏幕状态基础上继续，只做改口后的要求，不要重头再来。"


def amend(base_task, steer_text, max_len=AMEND_MAX_LEN):
    """把「原任务 + 主人改口」拼成续做指令（纯函数）。

    base 为空 → 返回 steer 原文（无原任务时退化为普通改口）；
    否则返回固定模板；超过 max_len 时优先截断原任务尾部（加「…」），仍超则截改口要求尾部。
    """
    base = _strip(base_task)
    steer = _strip(steer_text)
    try:
        max_len = int(max_len)
    except (TypeError, ValueError):
        max_len = AMEND_MAX_LEN
    if max_len <= 0:
        return ""
    if not base:
        return steer[:max_len]
    if not steer:
        return base[:max_len]
    fixed = len(_AMEND_HEAD) + len(_AMEND_MID) + len(_AMEND_TAIL)
    room = max_len - fixed
    if room <= 0:
        return (base + steer)[:max_len]
    full_b = len(base)
    full_s = len(steer)
    if full_b + full_s <= room:
        return f"{_AMEND_HEAD}{base}{_AMEND_MID}{steer}{_AMEND_TAIL}"
    # 先只截原任务尾部，保住改口要求全文
    room_b = room - full_s
    if room_b >= 2:
        return f"{_AMEND_HEAD}{base[:room_b - 1]}…{_AMEND_MID}{steer}{_AMEND_TAIL}"
    # 原任务/改口都太长：各分一半预算（原任务至少留 1 字）
    room_b = max(1, room // 2)
    room_s = max(1, room - room_b)
    b = base if full_b <= room_b else (base[:room_b - 1] + "…")
    s = steer if full_s <= room_s else (steer[:room_s - 1] + "…")
    return f"{_AMEND_HEAD}{b}{_AMEND_MID}{s}{_AMEND_TAIL}"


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

    def enqueue(self, text, src="执行中", front=False, ts=None, base_task=None, redirects=None):
        """入队；满员返回 None，否则返回当前排队序号（1 起）。
        base_task/redirects：改口续做条目附带「原任务」与连续改口次数（供接力执行时保留基准）。"""
        text = str(text or "").strip()
        if not text:
            return None
        if len(self._items) >= self.maxlen:
            return None
        item = {"text": text, "src": src, "ts": time.time() if ts is None else float(ts)}
        if base_task is not None or redirects is not None:
            item["base_task"] = str(base_task or "")
            item["redirects"] = int(redirects or 0)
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
