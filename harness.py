"""Harness 编排层（add-harness-orchestration，v0.13.0）——把整套语音/文字座舱流程收进可观测的编排器。

固定阶段（发生才出现）：
    ear（耳朵，ASR 收句）→ gate（闸门）→ voiceprint（声纹）→ memory（记忆）
    → hand（执行器）→ broadcast（播报）→ persist（落档）

职责边界：
  - 只做编排观测与播报出口，不改任何业务判定（闸门/刹车/召回/执行仍由 voice_bridge 等决定）
  - 每轮 `TurnTrace` 记录各段 ms / status / note；结束打印一行 `[编排] …`
  - 会话级 `Harness` 汇总各阶段 avg/p95/max，结束打印 `[编排汇总] …`
  - 可选 JSONL trace（每轮一行）供 `eval_harness.py` 离线评测消费
  - 播报出口可插拔：`console`（默认打印 `[播报] …`）/ `off`（静默）；后续 TTS 只需注册新播报器
  - 任何写文件/播报异常静默降级，绝不阻断主流程
"""
import json
import math
import os
import time

STAGES = ("ear", "gate", "voiceprint", "memory", "hand", "broadcast", "persist")
STAGE_LABELS = {
    "ear": "耳朵", "gate": "闸门", "voiceprint": "声纹", "memory": "记忆",
    "hand": "执行", "broadcast": "播报", "persist": "落档",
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


# ---------- 播报出口（可插拔：console / off；后续 TTS 注册新播报器即可） ----------

class ConsoleAnnouncer:
    name = "console"

    def say(self, text):
        msg = _short(text, MSG_MAX)
        if not msg:
            return ""
        print(f"  [播报] {msg}", flush=True)
        return msg


class OffAnnouncer:
    name = "off"

    def say(self, text):
        return ""


ANNOUNCERS = {"console": ConsoleAnnouncer(), "off": OffAnnouncer()}
ANNOUNCE_NAMES = ("console", "off")


def get_announcer(name="console"):
    """播报器工厂：未知/空 → console。"""
    key = str(name or "console").strip().lower()
    return ANNOUNCERS.get(key, ANNOUNCERS["console"])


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
