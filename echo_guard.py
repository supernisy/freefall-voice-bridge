"""人机同说区分 / 防自循环回声防火墙（add-echo-guard，v0.27.0）。

为什么需要它：
  电脑播报走扬声器 → 麦克风会听到自己；同时用户也可能在说话（双讲）。
  只按「字符重合」比对，遇到 ASR 把同音字听错（已经→以经、记→计）、句尾语气词、数字读法，
  或被合成/播放截断的部分，容易把电脑的话当成用户新指令（自循环），
  或把「电脑回声 + 用户新话」整句丢掉（抢话失效）/ 剥不干净。

做法（纯文本层，快、离线、可单测；不依赖声学 AEC）：
  1) 音色无关的「拼音音节序列」比对：中文按无声调拼音（pypinyin），英文数字按小写字符；
     同音错字天然等价；标点空格全部忽略。
  2) 只把连续 ≥2 个音节的匹配块当回声（避免用户话里碰巧同字的单字被误剥）。
  3) 分类三态：
       echo   —— 听到的基本都是电脑刚说过的话（残余为空 / 只剩数字刻度的噪声）
       mixed  —— 电脑回声 + 用户新话共存（双讲）：返回剥掉回声后的「人说的部分」
       human  —— 与电脑刚说的话无关：原样当用户指令
     听到回声覆盖 < ECHO_MIX_COVER（0.4）或电脑那侧覆盖 < ECHO_SPOKEN_COVER（0.55）的零星重合
     → 当 human，不剥（防止用户短指令被误剥字）。
  4) EchoGuard 账本：记录最近若干句电脑实际播报文本（含 token 流式增量 on_partial 更新），
     播报结束后再保留 ttl（默认 6s）：用于播后尾巴/迟到转写/循环复读的拦截。

独立模块：不 import 桥；Bridge 负责喂播报文本与调用 classify。测试 `test_echo_guard.py`。
"""
import re
import time
from difflib import SequenceMatcher

try:
    from pypinyin import lazy_pinyin as _lazy_pinyin
    PINYIN_AVAILABLE = True
except Exception:  # pragma: no cover - 无 pypinyin 退化到逐字比对（仍可挡住整句回声）
    _lazy_pinyin = None
    PINYIN_AVAILABLE = False

DEFAULT_TTL = 6.0          # 播报结束后仍参与回声比对的窗口（秒）
DEFAULT_MAX_ENTRIES = 6    # 账本最多记最近几句
MIN_BLOCK = 2              # 只有连续 ≥2 音节的匹配块才算回声（单字「停」不算自己）
ECHO_MIX_COVER = 0.4       # 听到文本里至少多少比例是回声，才考虑「双讲剥离」
ECHO_SPOKEN_COVER = 0.55   # 被匹配的回声至少要覆盖电脑那句话的多少比例（防用户话里偶然同词被误剥）
ECHO_PURE_COVER = 0.85     # 播后过滤：覆盖度高于此且残余很短 → 整句丢弃

_CJK = "\u3400-\u4dbf\u4e00-\u9fff"
_CJK_RE = re.compile(f"[{_CJK}]")
_PUNCT_RE = re.compile(r"[\s，,。.！!？?：:、~～…\-—_\"“”‘’'()（）\[\]【】{}]+")
_NUMISH = set("0123456789零〇一二三四五六七八九十百千万亿两点秒分毫")


def normalize_text(text):
    """小写 + 去空白标点（与 harness._squash 同口径；用于候选/残余输出）。"""
    return _PUNCT_RE.sub("", str(text or "").lower())


def _is_cjk(ch):
    return bool(_CJK_RE.match(ch))


def tokens(text):
    """把文本切成 [(key, char)]：中文逐字取无声调拼音（整段送 lazy_pinyin 保多音字上下文），
    英文数字逐字符小写；标点/空白跳过。char 用于把残余还原成原文。"""
    s = str(text or "")
    out = []
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if _is_cjk(ch):
            j = i
            while j < n and _is_cjk(s[j]):
                j += 1
            run = s[i:j]
            pys = None
            if _lazy_pinyin is not None:
                try:
                    pys = list(_lazy_pinyin(run))
                except Exception:
                    pys = None
            if pys and len(pys) == len(run):
                for c, py in zip(run, pys):
                    key = str(py).strip().lower() or c
                    out.append((key, c))
            else:
                for c in run:
                    out.append((c, c))
            i = j
        elif ch.isascii() and ch.isalnum():
            out.append((ch.lower(), ch))
            i += 1
        else:
            i += 1
    return out


def _numeric_like(residual):
    """残余是否只是数字/时间/单位片段（如播报「耗时 1.0s」被听成「耗时十秒」的「十秒」）。"""
    r = str(residual or "")
    return bool(r) and all((c in _NUMISH) or c.isdigit() or c in ".·" for c in r)


class EchoVerdict:
    """回声判定结果：label ∈ empty/echo/mixed/human；residual=剥掉回声后的文本（mixed/human 有效）。"""
    __slots__ = ("label", "residual", "coverage", "matched")

    def __init__(self, label, residual="", coverage=0.0, matched=0):
        self.label = label
        self.residual = residual
        self.coverage = float(coverage)
        self.matched = int(matched)

    def __repr__(self):
        return (f"EchoVerdict({self.label!r}, residual={self.residual!r}, "
                f"coverage={self.coverage:.2f}, matched={self.matched})")

    def __eq__(self, other):
        if not isinstance(other, EchoVerdict):
            return NotImplemented
        return (self.label, self.residual, self.matched) == (other.label, other.residual, other.matched)


def classify_texts(heard, spoken_texts, *, min_block=MIN_BLOCK, mix_cover=ECHO_MIX_COVER,
                   spoken_cover=ECHO_SPOKEN_COVER):
    """核心判定：把听到的文本与最近电脑说过的若干文本做拼音级对齐。

    返回 EchoVerdict：
      - empty：heard 无有效字
      - human：没有足够长的回声重合，或只零星撞词（不剥，整句当人话）
      - echo：基本全是回声（残余为空，或只剩数字刻度类噪声）
      - mixed：回声里夹着用户新话（残余=剥掉回声后的原文，可能为 1 个字如「停」）
    防误剥双闸：听到文本被回声覆盖 ≥ mix_cover，且匹配块覆盖电脑那句话说 ≥ spoken_cover
    （用户独立说的「打开音量」碰巧和电脑说过的「打开…」同词，但只占电脑长句一小截 → 不剥）。
    """
    h_tokens = tokens(heard)
    if not h_tokens:
        return EchoVerdict("empty", "", 0.0, 0)
    texts = [t for t in (spoken_texts or ()) if t and tokens(t)]
    norm_h = normalize_text(heard)
    if not texts:
        return EchoVerdict("human", norm_h, 0.0, 0)
    h_keys = [k for k, _ in h_tokens]
    matched = set()
    best_spoken_cov = 0.0
    for sp in texts:
        s_keys = [k for k, _ in tokens(sp)]
        if not s_keys:
            continue
        sm = SequenceMatcher(None, h_keys, s_keys, autojunk=False)
        local = set()
        for a, _b, size in sm.get_matching_blocks():
            if size >= min_block:
                local.update(range(a, a + size))
        if local:
            matched |= local
            best_spoken_cov = max(best_spoken_cov, len(local) / float(len(s_keys)))
    if not matched:
        return EchoVerdict("human", norm_h, 0.0, 0)
    residual = "".join(ch for i, (_k, ch) in enumerate(h_tokens) if i not in matched)
    cov = len(matched) / float(len(h_tokens))
    if not residual:
        return EchoVerdict("echo", "", cov, len(matched))
    if cov < mix_cover or best_spoken_cov < spoken_cover:
        # 零星同字（如用户说「打开计算器」、电脑说过「打开记事本」里的「打开」）→ 不剥，整句当人话
        return EchoVerdict("human", norm_h, cov, len(matched))
    if _numeric_like(residual):
        return EchoVerdict("echo", "", cov, len(matched))
    return EchoVerdict("mixed", residual, cov, len(matched))


class EchoGuard:
    """最近电脑播报文本账本 + 分类。注入式 clock 便于单测 TTL。"""

    def __init__(self, ttl=DEFAULT_TTL, max_entries=DEFAULT_MAX_ENTRIES, clock=None):
        self.ttl = float(ttl)
        self.max_entries = max(1, int(max_entries))
        self._clock = clock or time.time
        self._entries = []   # [{"text": str, "ts": float, "active": bool}]

    def _now(self, now=None):
        return float(self._clock()) if now is None else float(now)

    def _prune(self, now):
        self._entries = [e for e in self._entries if now - e["ts"] <= self.ttl]
        if len(self._entries) > self.max_entries:
            self._entries = self._entries[-self.max_entries:]

    def begin(self, text="", now=None):
        """一次播报开始：入账一句（初始可为空，流式 on_partial 陆续 update）。"""
        now = self._now(now)
        self._prune(now)
        for e in self._entries:
            e["active"] = False
        self._entries.append({"text": str(text or ""), "ts": now, "active": True})
        if len(self._entries) > self.max_entries:
            self._entries = self._entries[-self.max_entries:]
        return self

    def update(self, text, now=None):
        """当前播报文本更新（token 流增量/固定文案回退/整段替换）。"""
        now = self._now(now)
        if not self._entries or not self._entries[-1]["active"]:
            self.begin(text, now)
            return self
        self._entries[-1]["text"] = str(text or "")
        self._entries[-1]["ts"] = now
        return self

    def finish(self, text=None, now=None):
        """本次播报结束：定稿文本、时间戳刷新到结束时刻（TTL 从播完算起）。"""
        now = self._now(now)
        active = [e for e in self._entries if e["active"]]
        if not active:
            if text:
                self.begin(text, now)
                self._entries[-1]["active"] = False
                self._entries[-1]["ts"] = now
            return self
        e = active[-1]
        if text is not None and str(text).strip():
            e["text"] = str(text)
        e["active"] = False
        e["ts"] = now
        self._prune(now)
        return self

    def remember(self, text, now=None):
        """记一句已播完的话（测试/非流式便捷入口）。"""
        now = self._now(now)
        self.begin(text, now)
        self.finish(text, now)
        return self

    def recent_texts(self, now=None):
        """TTL 内电脑说过的文本（含仍在播的当前句）。"""
        now = self._now(now)
        self._prune(now)
        return [e["text"] for e in self._entries if normalize_text(e["text"])]

    def classify(self, heard, now=None):
        """对听到的文本做回声判定（对照 TTL 内全部播报文本）。"""
        now = self._now(now)
        self._prune(now)
        return classify_texts(heard, [e["text"] for e in self._entries])

    def clear(self):
        self._entries = []
        return self


__all__ = ["PINYIN_AVAILABLE", "DEFAULT_TTL", "DEFAULT_MAX_ENTRIES", "MIN_BLOCK",
           "ECHO_MIX_COVER", "ECHO_SPOKEN_COVER", "ECHO_PURE_COVER", "normalize_text", "tokens",
           "EchoVerdict", "classify_texts", "EchoGuard"]
