"""Harness 编排层（add-harness-orchestration，v0.13.0）——把整套语音/文字座舱流程收进可观测的编排器。

固定阶段（发生才出现）：
    ear（耳朵，ASR 收句）→ gate（闸门）→ voiceprint（声纹）→ memory（记忆）
    → hand（执行器）→ broadcast（播报）→ persist（落档）

职责边界：
  - 只做编排观测与播报出口，不改任何业务判定（闸门/刹车/召回/执行仍由 voice_bridge 等决定）
  - 每轮 `TurnTrace` 记录各段 ms / status / note；结束打印一行 `[编排] …`
  - 会话级 `Harness` 汇总各阶段 avg/p95/max，结束打印 `[编排汇总] …`
  - 可选 JSONL trace（每轮一行）供 `eval_harness.py` 离线评测消费
  - 播报出口可插拔（`get_announcer` / `register_announcer`）：`console`（打印 `[播报] …`）/ `off`（静默）
    / `tts`（真实语音：合成→播放 + 保留 `[播报]` 文本；提供方见 tts_providers.py）
  - 播报热停（add-tts-hotstop）：`hot_stop_hit`（短句停词判定）、`echo_like`（防自己播报回声误掐）、
    `TtsAnnouncer.stop()`（分块播放可被打断）；语音层在播报中半开耳朵，喊「停」立刻掐播报
  - 播报抢话（add-voice-barge-in）：`echo_residual`（从听到文本剥掉播报回声，提取用户新话）——
    供给 voice_bridge 在播报中听到非停词新指令时打断播报并转执行
  - 任何写文件/播报异常静默降级，绝不阻断主流程
"""
import json
import math
import os
import queue
import re
import threading
import time
from collections import Counter, OrderedDict
from difflib import SequenceMatcher

from stream_tts import split_sentences

STAGES = ("ear", "gate", "voiceprint", "memory", "hand", "broadcast", "persist")
STAGE_LABELS = {
    "ear": "耳朵", "gate": "闸门", "voiceprint": "声纹", "memory": "记忆",
    "hand": "执行", "broadcast": "播报", "persist": "落档", "confirm": "确认闸",
}
STAGE_ORDER = {n: i for i, n in enumerate(STAGES)}
TEXT_MAX = 80          # trace 中用户话语最大字符数（单行）
NOTE_MAX = 80          # 段备注最大字符数
MSG_MAX = 120          # 播报文本最大字符数
DIGEST_MS = 1


def _short(text, limit=TEXT_MAX):
    """压成单行并截断（换行/多空格折叠），用于 trace 与备注。"""
    s = " ".join(str(text or "").split())
    return s[:limit]


def _r(x):
    return round(float(x), 3)


class Span:
    """一个阶段的实测记录。"""
    __slots__ = ("name", "ms", "status", "note")

    def __init__(self, name, ms, status="ok", note=""):
        self.name = name
        self.ms = _r(max(0.0, ms))
        self.status = status or "ok"
        self.note = _short(note, NOTE_MAX)

    def to_dict(self):
        return {"name": self.name, "label": STAGE_LABELS.get(self.name, self.name),
                "ms": self.ms, "status": self.status, "note": self.note}


class _Stage:
    """阶段计时上下文（同步/异步 with 皆可）。异常自动标 error 并继续抛出。"""

    def __init__(self, trace, name, status="ok", note="", clock=None):
        self.trace = trace
        self.name = name
        self.status = status or "ok"
        self.note = note or ""
        self._clock = clock or trace.clock
        self._t0 = None

    def __enter__(self):
        self._t0 = self._clock()
        return self

    def __exit__(self, et, ev, tb):
        ms = (self._clock() - self._t0) * 1000.0 if self._t0 is not None else 0.0
        status, note = self.status, self.note
        if et is not None:
            status = "error"
            if not note:
                note = type(ev).__name__ if ev is not None else "error"
        self.trace._add(Span(self.name, ms, status, note))
        return False

    async def __aenter__(self):
        return self.__enter__()

    async def __aexit__(self, et, ev, tb):
        return self.__exit__(et, ev, tb)


class TurnTrace:
    """一句话的完整编排轨迹（每句独立对象，并发任务互不串台）。"""

    def __init__(self, seq, text, src="", enabled=True, clock=time.perf_counter, wall=time.time):
        self.seq = seq
        self.text = _short(text, TEXT_MAX)
        self.src = _short(src, 16)
        self.enabled = bool(enabled)
        self.clock = clock
        self.t0 = clock()
        self.wall0 = wall()
        self.spans = []
        self.outcome = ""
        self.total_ms = 0.0
        self._finished = False

    def stage(self, name, status="ok", note=""):
        return _Stage(self, name, status=status, note=note, clock=self.clock)

    def _add(self, span):
        if not self.enabled:
            return
        # 同一阶段多次出现时按发生顺序保留；展示/统计按 STAGES 规范顺序
        self.spans.append(span)

    def add_span(self, name, ms, status="ok", note=""):
        """直接补记一段（例如外部实测的耳朵耗时）。"""
        self._add(Span(name, ms, status, note))

    def set_outcome(self, outcome):
        self.outcome = _short(outcome, 40)

    def grouped(self):
        """{阶段名: [Span, ...]}（按 STAGES 规范顺序）。"""
        by = {}
        for sp in self.spans:
            by.setdefault(sp.name, []).append(sp)
        return {n: by[n] for n in sorted(by, key=lambda x: (STAGE_ORDER.get(x, 99), x))}

    def finish(self):
        """收口：计算总耗时（幂等）。"""
        if not self._finished:
            self._finished = True
            self.total_ms = _r(max(0.0, (self.clock() - self.t0) * 1000.0))
        return self

    def digest(self):
        parts = []
        for name, group in self.grouped().items():
            ms = sum(sp.ms for sp in group)
            label = STAGE_LABELS.get(name, name)
            note = group[-1].note if len(group) == 1 else ""
            if not note:
                parts.append(f"{label}={ms:.1f}ms")
            else:
                parts.append(f"{label}={ms:.1f}ms({note})")
        body = " ".join(parts) if parts else "无分段"
        return (f"[编排] #{self.seq} {self.src or '内部'} 总={self.total_ms:.1f}ms | "
                f"{body} → {self.outcome or '未标记'}")

    def to_dict(self):
        stages = []
        for name, group in self.grouped().items():
            for sp in group:
                stages.append(sp.to_dict())
        return {
            "ts": round(self.wall0, 3),
            "turn": self.seq,
            "text": self.text,
            "src": self.src,
            "outcome": self.outcome or "未标记",
            "total_ms": self.total_ms,
            "stages": stages,
        }


# ---------- 播报出口（可插拔：console / tts / off；register_announcer 可注册新出口） ----------

ECHO_TAIL_SEC = 0.7     # TTS 播完后的耳朵静音尾巴（吞掉回声迟到事件）

# ---------- 播报热停（add-tts-hotstop）：播报中喊「停/别说了」立刻掐播报 ----------
# 热停词比任务停止词更短更口语（只用于播报期间半开耳朵，不改变任务闸门停止词表）
HOT_STOP_WORDS = ("停止", "停下", "停下来", "停一下", "停", "别说了", "别念了", "别播了",
                  "不用说了", "闭上嘴", "闭嘴", "安静", "打住", "stop", "shut up")
_HOT_STRONG = ("别说了", "别念", "别播", "不用说", "闭嘴", "打住", "安静", "shut up")
_HOT_LEAD_FILLERS = "啊哎诶嗯那喂哦"
HOT_STOP_SWALLOW_SEC = 1.5   # 热停后吞掉「停一下」残余转写的窗口，防耳朵恢复后回灌闸门


def _squash(s):
    """小写 + 去空白标点（供热停/回声比对）。"""
    s = str(s or "").lower()
    return re.sub(r"[\s，,。.！!？?：:、~～…\-—_\"“”‘’'()（）]+", "", s)


def _dedup_chars(s):
    """连续重复字压成一个（「停停停」→「停」）。"""
    return re.sub(r"(.)\1+", r"\1", s)


def hot_stop_hit(text, wakes=()):
    """播报热停判定：短句里的「停/别说了/闭嘴…」→ 返回命中词，否则 None。

    只认短句（剥唤醒词与标点后 ≤10 字）；长句如「停下来看看菜单」不打断播报。
    """
    core = _squash(text)
    if not core:
        return None
    for w in sorted([_squash(x) for x in (wakes or ()) if _squash(x)], key=len, reverse=True):
        if core.startswith(w):
            core = core[len(w):]
            break
    core = core.lstrip(_HOT_LEAD_FILLERS)
    if not core or len(core) > 10:
        return None
    comp = _dedup_chars(core)
    for w in HOT_STOP_WORDS:
        wc = _squash(w)
        if core == wc or comp == _dedup_chars(wc):
            return w
    # 句首「停」+ 少量尾音（「停下吧」「停一下吧」）
    if core.startswith("停") and len(core) <= 5:
        return "停"
    if core.startswith("stop"):
        return "stop"
    for w in _HOT_STRONG:
        if w in core:
            return w
    return None


def echo_like(heard, spoken):
    """识别文本是否只是自己正在播报的回声（防 TTS 念「已停止任务」把自己掐断）。"""
    h = _squash(heard)
    s = _squash(spoken)
    if not h or not s:
        return False
    if len(h) <= 1:
        # 单字（「停」）：只有播报文本本身就极短时才当回声，否则视为用户在喊停
        return len(s) <= 2 or h == s
    if h in s or s in h:
        return True
    common = sum((Counter(h) & Counter(s)).values())
    return common >= 2 and common >= 0.7 * len(h) and len(h) <= len(s) + 6


# ---------- 播报抢话（add-voice-barge-in）：从听到文本里剥掉自己播报的回声 ----------
BARGE_MIN_CHARS = 2      # 抢话候选最短有效字数（剥回声/标点后）
ECHO_MOSTLY_RATIO = 0.6  # 听到文本被播报文本覆盖 ≥ 此比例 → 判「大体是回声」


def echo_residual(heard, spoken):
    """播报回声剥离：返回听到文本里「不属于自己播报」的残余（用户新话，小写去标点形态）。

    - 纯回声（相同/听到是播报片段/模糊重合 ≥ ECHO_MOSTLY_RATIO）→ ""
    - 播报文本 + 用户插话（「已停止任务打开计算器」）→ 残余「打开计算器」
    - 完全不像回声 / 未在播报 → 原 heard（_squash 后）
    - 单字（「停」等已在热停前置处理）→ ""（不当新指令残余）
    """
    h = _squash(heard)
    s = _squash(spoken)
    if not h or len(h) <= 1:
        return ""
    if not s:
        return h
    if h == s or h in s:
        return ""
    if s in h:
        return h.replace(s, "").strip()
    if echo_like(h, s):
        return ""
    sm = SequenceMatcher(None, h, s, autojunk=False)
    blocks = sm.get_matching_blocks()
    matched = sum(b.size for b in blocks)
    if matched and matched >= ECHO_MOSTLY_RATIO * len(h):
        return ""  # 大体是回声（ASR 听错个别字的播报文本）→ 不当用户新话
    if matched:
        keep, pos = [], 0
        for b in blocks:
            if b.a > pos:
                keep.append(h[pos:b.a])
            pos = b.a + b.size
        if pos < len(h):
            keep.append(h[pos:])
        residual = "".join(keep).strip()
        return residual if len(residual) >= BARGE_MIN_CHARS else ""
    return h


class ConsoleAnnouncer:
    name = "console"
    audible = False

    def say(self, text):
        msg = _short(text, MSG_MAX)
        if not msg:
            return ""
        print(f"  [播报] {msg}", flush=True)
        return msg


class OffAnnouncer:
    name = "off"
    audible = False

    def say(self, text):
        return ""


class TtsAnnouncer:
    """真实 TTS 播报出口（--announce tts）：合成 → 播放，同时保留 `[播报]` 文本行。

    - provider: auto（默认，按 tts_providers.resolve 链 edge→sapi 逐个尝试）/ edge / sapi
    - voice / rate: 透传提供方（rate 形如 "+10%"）
    - audible=True：语音层据此在播报期间与尾部静默耳朵（防听到自己）
    - 失败自动降级下一个提供方；全失败则退回纯文字 `[播报]`，绝不抛异常
    - 成功合成结果按句 LRU 缓存（≤24 条），重复播报不再联网/合成
    - 流式播报（add-streaming-tts，stream=True 默认）：先按 stream_tts.split_sentences 分句，
      后台线程顺序合成并预取下一句，主线程播当前句——首句合成完立刻出声，不等整段；
      热停/抢话立刻掐断当前句并丢弃未播句；stream=False 回退整段合成后一次播放
    """
    name = "tts"
    audible = True
    CACHE_MAX = 24

    def __init__(self, provider=None, voice=None, rate=None, player=None, echo=True,
                 echo_fn=None, tail_sec=ECHO_TAIL_SEC, stream=True):
        self.provider_name = str(provider or "auto").strip().lower() or "auto"
        try:
            import tts_voices
            self.voice = tts_voices.resolve_voice(voice) or None
        except Exception:
            self.voice = voice or None
        self.rate = rate or None
        self.echo = bool(echo)
        self._echo = echo_fn or (lambda s: print(s, flush=True))
        self._player = player
        self.tail_sec = float(tail_sec)
        self.stream = bool(stream)
        self._chain = None
        self._cache = OrderedDict()
        self._cache_lock = threading.Lock()
        self._gen = 0                      # 播报轮次号（旧轮收尾不覆盖新轮状态）
        self._warned = False
        self.last_provider = ""
        self.last_synth_ms = 0.0
        self.last_play_ms = 0.0
        self.last_sentences = 0            # 最近一次 say 分了几句
        self.last_error = ""
        self.speaking = False
        self.speak_until = 0.0
        self.interrupted = False          # 本轮播报是否被热停掐断
        self._stop_ev = threading.Event()  # 热停事件：合成期/播放分块循环检查

    def _resolve(self):
        if self._chain is not None:
            return self._chain
        try:
            import tts_providers as tp
            self._chain = tp.resolve(self.provider_name)
            if not self._chain:
                if self.provider_name == "auto":
                    self.last_error = "无可用 TTS 提供方（edge-tts/soundfile 或 Windows SAPI 缺失）"
                else:
                    self.last_error = tp.unavailable_reason(self.provider_name)
        except Exception as e:
            self._chain = []
            self.last_error = f"{type(e).__name__}: {e}"
        return self._chain

    def describe(self):
        chain = self._resolve()
        if not chain:
            return f"未就绪（{self.last_error or '无可用提供方'}）→ 仅文字播报"
        names = "+".join(getattr(p, "name", "?") for p in chain)
        try:
            import tts_voices
            vl = tts_voices.voice_label(self.voice) if self.voice else "默认"
        except Exception:
            vl = self.voice or "默认"
        return f"{names}（{self.provider_name}，音色 {vl}；失败自动降级）"

    def in_speech(self):
        """是否正在出声（含播后尾巴）：语音层据此静默耳朵防回声。"""
        return self.speaking or time.time() < self.speak_until

    def stop(self):
        """热停：立刻打断正在合成/播放的播报；返回是否确实打断（当时在播/在合成）。"""
        if not self.speaking:
            return False
        self.interrupted = True
        self._stop_ev.set()
        try:
            import tts_providers as tp
            tp.stop_playback()
        except Exception:
            pass
        return True

    def _play(self, samples, sr):
        ev = self._stop_ev
        if self._player is not None:
            # 兼容旧的双参假 player（samples, sr）；三参（samples, sr, stop_event）优先
            import inspect
            try:
                params = list(inspect.signature(self._player).parameters.values())
                pos = [x for x in params if x.kind in (x.POSITIONAL_ONLY, x.POSITIONAL_OR_KEYWORD)]
                var = any(x.kind == x.VAR_POSITIONAL for x in params)
                takes_ev = var or len(pos) >= 3
            except (TypeError, ValueError):
                takes_ev = False
            return self._player(samples, sr, ev) if takes_ev else self._player(samples, sr)
        import tts_providers as tp
        return tp.play_clip(samples, sr, ev)

    def _synth_sentence(self, sentence, chain):
        """合成单句 → (clip|None, errs, synth_ms)；LRU 缓存命中直接返回 0 耗时（缓存读写加锁，可在线程里调）。"""
        key = (sentence, self.voice, self.rate)
        with self._cache_lock:
            clip = self._cache.get(key)
            if clip is not None:
                self._cache.move_to_end(key)
                return clip, [], 0.0
        synth_ms = 0.0
        errs = []
        for prov in chain:
            t0 = time.perf_counter()
            try:
                samples, sr = prov.synthesize(sentence, voice=self.voice, rate=self.rate)
                synth_ms += (time.perf_counter() - t0) * 1000.0
                if samples is None or len(samples) == 0:
                    raise RuntimeError("合成结果为空")
                clip = (samples, int(sr), getattr(prov, "name", "?"))
                with self._cache_lock:
                    self._cache[key] = clip
                    while len(self._cache) > self.CACHE_MAX:
                        self._cache.popitem(last=False)
                return clip, [], synth_ms
            except Exception as e:
                synth_ms += (time.perf_counter() - t0) * 1000.0
                errs.append(f"{getattr(prov, 'name', '?')}: {type(e).__name__}: {e}")
        return None, errs, synth_ms

    def _speak_iter(self, sents_iter, on_partial=None, echo_done=False):
        """逐句流式播报引擎（say / say_stream 共用）：
        后台线程按序取句（列表或可阻塞生成流）→ 逐句合成预取 → 主线程边收边播；
        首句合成完立刻播，播第 N 句时后台已在取/合成第 N+1 句。热停/抢话（stop）立刻
        掐当前句、丢弃未播句。返回累计收到的文本（截 MSG_MAX）；内部不向调用方抛异常。"""
        chain = self._resolve()
        if not chain:
            parts = []
            try:
                for s in sents_iter:
                    parts.append(str(s))
                    if on_partial is not None:
                        try:
                            on_partial("".join(parts))
                        except Exception:
                            pass
            except Exception as e:
                print(f"  [嘴巴] 生成文本流异常（{type(e).__name__}）→ 仅文字播报", flush=True)
            self.last_sentences = len(parts)
            full = _short("".join(parts), MSG_MAX)
            if full and echo_done and self.echo:
                try:
                    self._echo(f"  [播报] {full}")
                except Exception:
                    pass
            if not self._warned:
                self._warned = True
                print(f"  [TTS] 不可用（{self.last_error or '无可用提供方'}）→ 仅文字播报", flush=True)
            return full
        self._gen += 1
        my_gen = self._gen
        self.interrupted = False
        ev = threading.Event()          # 本轮热停事件（每轮独立，旧轮残留不影响新轮）
        self._stop_ev = ev
        self.speaking = True            # 合成期 + 播放期都算「在播」：期间热停可掐
        self.last_synth_ms = 0.0
        self.last_play_ms = 0.0
        self.last_sentences = 0
        touched = False                 # 尝试过播放（成功或被设备拒）→ 保留播后回声尾巴
        q = queue.Queue()
        got = []                        # 已收到的句子（按序；生成线程写）

        def _worker():
            try:
                for idx, s in enumerate(sents_iter):
                    if ev.is_set():
                        break
                    s = str(s)
                    got.append(s)
                    self.last_sentences = idx + 1
                    if on_partial is not None:
                        try:
                            on_partial("".join(got))
                        except Exception:
                            pass
                    clip, errs, sms = self._synth_sentence(s, chain)
                    q.put((idx, s, clip, errs, sms))
            except Exception as e:
                self.last_error = f"生成文本流异常: {type(e).__name__}: {e}"[:200]
                print(f"  [嘴巴] 生成文本流异常（{type(e).__name__}）→ 仅文字播报", flush=True)
            finally:
                q.put(None)

        th = threading.Thread(target=_worker, name="fftts-synth", daemon=True)
        th.start()
        fail_printed = False
        try:
            while True:
                try:
                    item = q.get(timeout=0.05)
                except queue.Empty:
                    if ev.is_set() or not th.is_alive():
                        break
                    continue
                if item is None:
                    break
                _idx, _sent, clip, errs, sms = item
                self.last_synth_ms += sms
                if ev.is_set():
                    self.interrupted = True
                    break
                if clip is None:
                    self.last_error = "; ".join(errs)[:200]
                    if not fail_printed:
                        fail_printed = True
                        print(f"  [TTS] 播报失败（{self.last_error}）→ 仅文字播报", flush=True)
                    continue
                samples, sr, pname = clip
                self.last_provider = pname
                touched = True
                try:
                    t0 = time.perf_counter()
                    self._play(samples, sr)
                    self.last_play_ms += (time.perf_counter() - t0) * 1000.0
                    self.last_error = ""
                except Exception as e:
                    self.last_error = f"播放失败: {type(e).__name__}: {e}"
                    print(f"  [TTS] {self.last_error} → 仅文字播报", flush=True)
                if ev.is_set():
                    self.interrupted = True
                    break
            full = _short("".join(got), MSG_MAX)
            if echo_done and full and self.echo:
                try:
                    self._echo(f"  [播报] {full}")
                except Exception:
                    pass
            return full
        finally:
            ev.set()           # 通知预取线程收工（正常播完/被打断都收尾）
            if self._gen == my_gen:   # 已有新一轮播报接管 → 不动它的状态
                self.speaking = False
                if self.interrupted:
                    self.speak_until = 0.0        # 已掐断：没有尾巴，耳朵立刻恢复
                elif touched:
                    self.speak_until = time.time() + self.tail_sec

    def say(self, text):
        """播报一句（流式：分句 → 后台线程逐句合成/预取 → 主线程边收边播）。

        首句合成完立刻播放，播第 N 句时后台已合成第 N+1 句；`stream=False` 或整段只有一句时
        等价于旧的整段合成播放。热停/抢话（stop）立刻掐断当前句并丢弃未播句。返回截断后的文本。"""
        msg = _short(text, MSG_MAX)
        if not msg:
            return ""
        if self.echo:
            try:
                self._echo(f"  [播报] {msg}")
            except Exception:
                pass
        sents = split_sentences(msg) if self.stream else [msg]
        if not sents:
            sents = [msg]
        self._speak_iter(iter(sents))
        return msg

    def say_stream(self, sentence_iter, on_partial=None):
        """生成侧句子流播报（add-mouth-token-stream，v0.25.0）：边收句 → 边合成 → 边播。

        sentence_iter 可为阻塞生成器（LLM token 流按句切好）；on_partial(累计文本) 每收一句回调
        （语音层据此实时更新回声比对文本）；结束时打印一次 `[播报] 全文`。
        返回累计收到的文本；生成异常/空返回 ""（由桥回退固定文案），不向调用方抛异常。"""
        return self._speak_iter(sentence_iter, on_partial=on_partial, echo_done=True)


ANNOUNCERS = {"console": ConsoleAnnouncer(), "off": OffAnnouncer()}
ANNOUNCE_NAMES = ("console", "tts", "off")
ANNOUNCER_FACTORIES = {
    "console": lambda **kw: ANNOUNCERS["console"],
    "tts": lambda **kw: TtsAnnouncer(**kw),
    "off": lambda **kw: ANNOUNCERS["off"],
}


def announce_names():
    """当前可用播报出口名（含 register_announcer 注册的）。"""
    return tuple(ANNOUNCER_FACTORIES.keys())


def register_announcer(name, factory):
    """注册自定义播报出口：name -> 可调用工厂（**kw → 带 say(text)->str 的对象）或现成对象。"""
    key = str(name or "").strip().lower()
    if not key:
        raise ValueError("播报器名称不能为空")
    if callable(factory):
        ANNOUNCER_FACTORIES[key] = factory
    else:
        ANNOUNCER_FACTORIES[key] = lambda **kw: factory
        ANNOUNCERS[key] = factory
    return key


def get_announcer(name="console", **opts):
    """播报器工厂：未知/空 → console；tts 可带 provider/voice/rate 等参数。"""
    key = str(name or "console").strip().lower()
    if key not in ANNOUNCER_FACTORIES:
        key = "console"
    factory = ANNOUNCER_FACTORIES[key]
    try:
        return factory(**opts)
    except TypeError:
        try:
            return factory()
        except Exception:
            return ANNOUNCERS["console"]
    except Exception:
        return ANNOUNCERS["console"]


# ---------- 统计工具 ----------

def _avg(vals):
    return sum(vals) / len(vals) if vals else 0.0


def _pct(vals, p):
    """最近秩百分位（p∈[0,100]）。"""
    if not vals:
        return 0.0
    s = sorted(vals)
    k = max(1, min(len(s), int(math.ceil(p / 100.0 * len(s)))))
    return s[k - 1]


class Harness:
    """会话级编排器：创建 TurnTrace、落盘 JSONL、打印 digest 与会话汇总。"""

    def __init__(self, enabled=True, trace_path=None, echo=True,
                 clock=time.perf_counter, wall=time.time):
        self.enabled = bool(enabled)
        self.echo = bool(echo)
        self.trace_path = trace_path or None
        self.clock = clock
        self.wall = wall
        self.turns = []
        self._seq = 0
        self._fp = None
        self._session_done = False
        self.write_errors = 0

    def begin(self, text, src="", ear_ms=None, ear_note=""):
        """开启一轮编排轨迹（seq 从 1 递增）。ear_ms 给出时补记耳朵段。"""
        self._seq += 1
        t = TurnTrace(self._seq, text, src, enabled=self.enabled, clock=self.clock, wall=self.wall)
        if ear_ms is not None:
            t.add_span("ear", ear_ms, "ok", ear_note or "收句")
        return t

    def finish(self, trace):
        """结束一轮：计算总耗时、记录、写 JSONL、打印 digest（幂等，禁用时静默）。"""
        if trace is None:
            return None
        trace.finish()
        if not self.enabled:
            return trace
        # 防止同一 trace 被重复 finish（只记一次）
        if any(x is trace for x in self.turns):
            return trace
        self.turns.append(trace)
        self._write(trace)
        if self.echo:
            try:
                print(trace.digest(), flush=True)
            except Exception:
                pass
        return trace

    def _write(self, trace):
        if not self.trace_path:
            return
        try:
            if self._fp is None:
                d = os.path.dirname(os.path.abspath(self.trace_path))
                if d:
                    os.makedirs(d, exist_ok=True)
                self._fp = open(self.trace_path, "a", encoding="utf-8")
            self._fp.write(json.dumps(trace.to_dict(), ensure_ascii=False) + "\n")
            self._fp.flush()
        except Exception:
            self.write_errors += 1

    def close(self):
        try:
            if self._fp is not None:
                self._fp.close()
        except Exception:
            pass
        self._fp = None

    def report(self):
        """会话汇总：总轮数、结果分布、总耗时与各阶段 avg/p50/p95/max。"""
        outcomes = {}
        total_per_turn = []
        stage_turn_ms = {}  # name -> 每轮该阶段总耗时列表（含该段的轮才计）
        for t in self.turns:
            key = t.outcome or "未标记"
            outcomes[key] = outcomes.get(key, 0) + 1
            total_per_turn.append(t.total_ms)
            for name, group in t.grouped().items():
                stage_turn_ms.setdefault(name, []).append(sum(sp.ms for sp in group))
        stages = {}
        for name in sorted(stage_turn_ms, key=lambda x: (STAGE_ORDER.get(x, 99), x)):
            vals = stage_turn_ms[name]
            stages[name] = {
                "n": len(vals), "avg_ms": _r(_avg(vals)), "p50_ms": _r(_pct(vals, 50)),
                "p95_ms": _r(_pct(vals, 95)), "max_ms": _r(max(vals)),
            }
        return {
            "turns": len(self.turns),
            "outcomes": outcomes,
            "total": ({"n": len(total_per_turn), "avg_ms": _r(_avg(total_per_turn)),
                       "p50_ms": _r(_pct(total_per_turn, 50)),
                       "p95_ms": _r(_pct(total_per_turn, 95)),
                       "max_ms": _r(max(total_per_turn) if total_per_turn else 0.0)}),
            "stages": stages,
        }

    def summary_line(self):
        rep = self.report()
        if not rep["turns"]:
            return ""
        oc = " / ".join(f"{k}{'×' + str(v) if v > 1 else ''}" for k, v in rep["outcomes"].items())
        parts = [f"[编排汇总] {rep['turns']} 轮（{oc}）",
                 f"总 avg={rep['total']['avg_ms']:.1f} p95={rep['total']['p95_ms']:.1f}ms"]
        for name, st in rep["stages"].items():
            parts.append(f"{STAGE_LABELS.get(name, name)}×{st['n']} "
                         f"{st['avg_ms']:.1f}/{st['p95_ms']:.1f}ms")
        return " | ".join(parts)

    def finish_session(self):
        """会话收尾：打印一次汇总并关文件（幂等）。"""
        if self._session_done:
            return
        self._session_done = True
        self.close()
        if not (self.enabled and self.echo and self.turns):
            return
        try:
            print(self.summary_line(), flush=True)
        except Exception:
            pass
