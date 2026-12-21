"""流式播报分句器（add-streaming-tts，v0.21.0）——把整段播报文本切成适合 TTS 逐句合成的句子。

业界做法（不自己瞎枚举）：
  - 规则式分句借自 LiveKit Agents `livekit/agents/tokenize/_basic_sent.py`（Apache-2.0）：
      先保护缩写 / 域名 / 小数点 / 连点（换成占位符，不误切）→ 句末标点 run `[.!?。！？]+`
      （或换行）标成切点 → 相邻短句合并，长度超过 `min_sentence_len` 才成句（避免 TTS 碎句）。
      其思路源自 https://stackoverflow.com/a/31505798 。
  - 中文播报的补充：
      1) 短句拼接不加空格（LiveKit 的英文实现会插 " "，中文会读成停顿不自然；ASCII 单词间仍补空格）；
      2) `max_sentence_len` 上限——超过时在逗号 / 顿号 / 分号 / 冒号 / 空白等弱标点处切，
         括号（（）()【】[]《》「」『』）内不切；找不到弱标点才硬切（中文长回答首句能早出声）。

纯函数、无 I/O；`TtsAnnouncer.say` 用 `split_sentences(msg)` 逐句合成 + 预取（边播边合成下一句）。
"""
import re

MIN_SENTENCE_LEN = 10   # 短于它的句子合并到下一句（LiveKit 默认 20，中文信息密度高用 10）
MAX_SENTENCE_LEN = 46   # 超过它的句子在弱标点处切开（首句尽量早些合成出声）

_PRD = "\uE000"   # 私用区占位符：不是句末的「.」保护用（输入文本不会含这个字符）
_STOP = "\uE001"  # 句末切点标记

_PUNCT_RUN = re.compile(r"(?<![.!?。！？…])([.!?。！？…]+)([”’\"'』」）)]*)")
_ESPACE_ONLY = "\u3000"


def _protect(text):
    """把「不是句末的句点」换成占位符（思路同 LiveKit `_basic_sent.py` 的 <prd> 保护）。"""
    t = re.sub(r"(Mr|St|Mrs|Ms|Dr)[.]", lambda m: m.group(1) + _PRD, text)
    t = re.sub(r"[.](com|net|org|io|gov|edu|me)(?![A-Za-z])", lambda m: _PRD + m.group(1), t)
    t = re.sub(r"(?<=[0-9])\.(?=[0-9])", _PRD, t)            # 1.2 / 192.168.1.1 / 3.5s
    t = re.sub(r"\.{2,}", lambda m: _PRD * len(m.group(0)), t)  # 英文连点 ... 不逐点切
    t = re.sub(r"(^|\s)([A-Za-z])[.] ", lambda m: m.group(1) + m.group(2) + _PRD + " ", t)  # 首字母缩写
    t = re.sub(r"(?<![A-Za-z])([A-Za-z])[.]([A-Za-z])[.]([A-Za-z])[.]",
               lambda m: m.group(1) + _PRD + m.group(2) + _PRD + m.group(3) + _PRD, t)
    t = re.sub(r"(?<![A-Za-z])([A-Za-z])[.]([A-Za-z])[.]",
               lambda m: m.group(1) + _PRD + m.group(2) + _PRD, t)
    return t


def _raw_pieces(text):
    """按句末标点（含连着的闭合引号/括号）与换行切成原始片段（未做短句合并）。"""
    t = _protect(text)
    t = _PUNCT_RUN.sub(lambda m: m.group(1) + m.group(2) + _STOP, t)
    t = re.sub(r"[\r\n]+", _STOP, t)
    t = t.replace(_PRD, ".")
    return [p.strip() for p in t.split(_STOP) if p and p.strip()]


def _join(a, b):
    """拼接相邻句：中文直接拼；两侧都是 ASCII 字母数字时补一个空格（英文读得顺）。"""
    if not a:
        return b
    if not b:
        return a
    if a[-1].isspace() or b[0].isspace():
        return (a + b).strip()
    left_word = a[-1].isascii() and (a[-1].isalnum() or a[-1] in ".!?,;:")
    right_word = b[0].isascii() and b[0].isalnum()
    if left_word and right_word:
        return a + " " + b
    return a + b


_OPEN_BRACKETS = "（(【[《「『<"
_CLOSE_BRACKETS = "）)】]》」』>"
_WEAK_PUNCT = "，,、；;：:" + _ESPACE_ONLY + " \t"


def _split_long(seg, min_len, max_len):
    """超长片段切块：优先在括号外的弱标点处切（且该块 ≥ min_len），找不到才在 max_len 处硬切。"""
    out = []
    n = len(seg)
    i = 0
    while i < n:
        if n - i <= max_len:
            piece = seg[i:].strip()
            if piece:
                out.append(piece)
            break
        lim = min(i + max_len, n)
        depth = 0
        cut = -1
        for j in range(i, lim):
            ch = seg[j]
            if ch in _OPEN_BRACKETS:
                depth += 1
            elif ch in _CLOSE_BRACKETS:
                depth = max(0, depth - 1)
            elif depth == 0 and ch in _WEAK_PUNCT and (j + 1 - i) >= min_len:
                cut = j + 1
        if cut < 0:
            cut = lim
        piece = seg[i:cut].strip()
        if piece:
            out.append(piece)
        i = cut
        while i < n and seg[i].isspace():
            i += 1
    return out


def split_sentences(text, min_len=MIN_SENTENCE_LEN, max_len=MAX_SENTENCE_LEN):
    """把播报文本切成句子列表（保留原标点；空文本返回 []）。

    - 相邻短句合并到超过 min_len 才成句（LiveKit 规则）；末尾过短残句并回上一句；
    - 单句超过 max_len 的按弱标点切块（括号内不切），首句能更早合成出声；
    - 数字小数点 / 域名 / 英文缩写不误切。
    """
    try:
        min_len = max(1, int(min_len))
        max_len = max(min_len + 1, int(max_len))
    except (TypeError, ValueError):
        min_len, max_len = MIN_SENTENCE_LEN, MAX_SENTENCE_LEN
    t = str(text or "").strip()
    if not t:
        return []

    pieces = _raw_pieces(t)
    merged = []
    buff = ""
    for p in pieces:
        buff = _join(buff, p)
        if len(buff) > min_len:
            merged.append(buff)
            buff = ""
    if buff:
        if merged and len(buff) <= min_len:
            merged[-1] = _join(merged[-1], buff)   # 尾巴太短（「嗯。」）并回上一句更自然
        else:
            merged.append(buff)

    out = []
    for seg in merged:
        if len(seg) <= max_len:
            out.append(seg)
        else:
            out.extend(_split_long(seg, min_len, max_len))
    return [s for s in (x.strip() for x in out) if s]


__all__ = ["split_sentences", "MIN_SENTENCE_LEN", "MAX_SENTENCE_LEN"]
