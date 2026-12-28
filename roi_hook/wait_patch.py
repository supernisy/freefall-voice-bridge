# -*- coding: utf-8 -*-
"""智能等待补丁（S1 加速）——运行时注入 freefall，不改上游源码文件。

原始行为：planner 写 `wait MS` → `Executor._post_events` 里 `await asyncio.sleep(ms/1000)`，无条件干等满。
本补丁：把 sleep 事件换成「轮询屏幕、看到变化并稳定就提前继续，最多等到 MS」：
  - 每 poll 秒抓一张 64×40 灰度缩略图（PIL ImageGrab，底边 5% 任务栏带不参与比较）；
  - 与起始基线比较，≥ min_cells 个格子灰度差 ≥ cell_thr → 认为画面「变了」；
  - 变了之后连续 settle 秒不再变化 → 认为界面已画稳 → 提前结束（仍受 MS 上限约束）；
  - MS 内始终没变 → 等满 MS（与原行为一致）；截图不可用 / 抓帧异常 → 回退等满；
  - killswitch 已停 → 立即返回。
上游语义不变（只降等待时间，不改动作顺序/坐标/安全判定）；日志行 `[等待] wait 1500 → 320ms（…）`。

开关：环境变量 FREEFALL_SMART_WAIT=on|off（voice_bridge --smart-wait / bridge.toml smart_wait）。
可调：FREEFALL_SMART_WAIT_POLL 秒（默认 0.10）/ _SETTLE 秒（默认 0.12）。
"""
from __future__ import annotations

import asyncio
import os
import time

THUMB_SIZE = (64, 40)
MASK_BOTTOM_RATIO = 0.05
CELL_THR = 10.0          # 单格灰度差阈值（过滤光标闪烁/轻微压缩抖动）
MIN_CELLS = 4            # 至少这么多格显著变化才算「画面变了」
POLL_SEC = 0.10          # 轮询间隔（读 env 可调）
SETTLE_SEC = 0.12        # 变化后要求画面连续的稳定时长


def _env_sec(name, default):
    try:
        v = float(os.environ.get(name, "") or default)
        return max(0.02, min(2.0, v))
    except (TypeError, ValueError):
        return default


# 模块级可注入点（单测替换，不碰真屏）
GRAB = None          # callable() -> bytes thumbnail 或 None；None=默认 grab_thumb
WAIT_SLEEP = None    # callable(sec) -> awaitable；None=asyncio.sleep
WAIT_NOW = None      # callable() -> float 秒；None=time.monotonic
LOG = print


def img_to_thumb(img, size=THUMB_SIZE, mask_bottom_ratio=MASK_BOTTOM_RATIO):
    """PIL 图 → 缩略灰度像素 bytes（去掉底边任务栏带；用于帧差比较）。"""
    from PIL import Image
    w, h = int(size[0]), int(size[1])
    g = img.convert("L").resize((w, h), Image.BILINEAR)
    rows = max(1, int(round(h * (1.0 - float(mask_bottom_ratio)))))
    return g.tobytes()[: w * rows]


def grab_thumb():
    """抓当前整个屏幕 → 缩略灰度 bytes；失败返回 None（不抛）。"""
    try:
        from PIL import ImageGrab
        return img_to_thumb(ImageGrab.grab())
    except Exception:
        return None


def cell_diff(a, b, cell_thr=CELL_THR):
    """两张缩略图逐格比较 → 灰度差 ≥ cell_thr 的格子数（int）；缺失/长度不一致视为全变了。"""
    if not a or not b:
        return 255
    if len(a) != len(b):
        return 255
    n = 0
    for x, y in zip(a, b):
        if abs(int(x) - int(y)) >= cell_thr:
            n += 1
    return n


def format_wait_log(requested_ms, waited_ms, reason, checks=0):
    """等待日志行（纯函数）。reason: changed/full/fallback/stopped/zero。"""
    tail = {
        "changed": "画面变化后稳定，提前 %.0fms" % max(0.0, requested_ms - waited_ms),
        "full": "画面未变，等满",
        "fallback": "截图不可用，等满",
        "stopped": "已刹车，立即结束",
        "zero": "无需等待",
    }.get(reason, reason)
    extra = (" · 采样%d次" % checks) if checks else ""
    return "[等待] wait %s → %.0fms（%s%s）" % (requested_ms, waited_ms, tail, extra)


async def smart_wait(ms, *, grab=None, stopped=None, poll_sec=None, settle_sec=None,
                     cell_thr=CELL_THR, min_cells=MIN_CELLS, log=None, sleep=None, now=None):
    """条件等待：最多等 ms 毫秒；画面变化且稳定后提前返回。
    返回 {requested_ms, waited_ms, reason, checks}；不抛异常（异常时回退等满）。"""
    requested = max(0.0, float(ms or 0))
    if requested <= 0:
        return {"requested_ms": requested, "waited_ms": 0.0, "reason": "zero", "checks": 0}
    sleep = sleep or WAIT_SLEEP or asyncio.sleep
    now = now or WAIT_NOW or time.monotonic
    poll = float(poll_sec if poll_sec is not None else _env_sec("FREEFALL_SMART_WAIT_POLL", POLL_SEC))
    settle = float(settle_sec if settle_sec is not None else _env_sec("FREEFALL_SMART_WAIT_SETTLE", SETTLE_SEC))
    g = grab or GRAB or grab_thumb
    out = log if log is not None else LOG
    t0 = now()
    deadline = t0 + requested / 1000.0
    checks = 0

    def _is_stopped():
        try:
            return bool(stopped()) if stopped is not None else False
        except Exception:
            return False

    try:
        prev = g()
    except Exception:
        prev = None
    if not prev:
        # 截图不可用：退化为原始等满
        try:
            await sleep(requested / 1000.0)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        res = {"requested_ms": requested, "waited_ms": requested, "reason": "fallback", "checks": 0}
        _say(out, res)
        return res

    changed = False
    stable_since = None
    reason = "full"
    while True:
        if _is_stopped():
            reason = "stopped"
            break
        left = deadline - now()
        if left <= 0:
            reason = "changed" if changed else "full"
            break
        try:
            await sleep(min(poll, left))
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        checks += 1
        if _is_stopped():
            reason = "stopped"
            break
        try:
            cur = g()
        except Exception:
            cur = None
        if not cur:
            continue
        d = cell_diff(prev, cur, cell_thr)
        if d >= min_cells:
            changed = True
            stable_since = None
        elif changed:
            t = now()
            if stable_since is None:
                stable_since = t
            elif (t - stable_since) >= settle:
                reason = "changed"
                break
        prev = cur
        if now() >= deadline:
            reason = "changed" if changed else "full"
            break

    waited_ms = max(0.0, (now() - t0) * 1000.0)
    res = {"requested_ms": requested, "waited_ms": round(waited_ms, 1), "reason": reason,
           "checks": checks}
    _say(out, res)
    return res


def _say(out, res):
    try:
        if callable(out):
            out(format_wait_log(res["requested_ms"], res["waited_ms"], res["reason"], res["checks"]))
    except Exception:
        pass


def _make_post_events():
    """返回替换版 Executor._post_events：逻辑与 freefall v0.3.0 同步，仅 sleep 分支换成 smart_wait。"""
    from freefall.act.events import OSEvent

    async def _post_events(self, res):
        prev = None
        count = self.user_event_count if self.live and res.command.verb == "type" else None
        before = count() if count is not None else 0
        posted = 0
        for index, ev in enumerate(res.events, 1):
            if self.killswitch.stopped:
                res.error = "stopped by kill switch"
                break
            if ev.kind == "sleep":
                await smart_wait(ev.ms, stopped=lambda: self.killswitch.stopped)
                continue
            if self.live and prev is not None and prev.kind == "mouse_move" and ev.kind == "mouse_down":
                await asyncio.sleep(0.015)  # let the target see hover before the press
            if self.killswitch.stopped:
                res.error = "stopped by kill switch"
                break
            self.backend.post(ev)
            posted = index
            if self.live and ev.kind == "unicode":
                # Backends pace each chunk synchronously. Let queued stops run
                # before the next chunk or a following command such as Enter.
                await asyncio.sleep(0)
                if self.killswitch.stopped:
                    res.error = "stopped by kill switch"
                    break
                if count is not None and count() != before:
                    res.error = "typing interrupted by user input"
                    break
            if ev.kind == "key_down" and ev.key not in self.held.keys:
                self.held.keys.append(ev.key)
            elif ev.kind == "key_up" and ev.key in self.held.keys:
                self.held.keys.remove(ev.key)
            elif ev.kind == "mouse_down":
                self.held.button = ev.button
                # `hold mouse` goes down where the last move left the pointer.
                self.pressed_at = (ev.x, ev.y) if ev.x is not None and ev.y is not None else self.pointer
            elif ev.kind == "mouse_up":
                self.held.button = None
                self.pressed_at = None
            if ev.x is not None and ev.y is not None:
                self.pointer = (ev.x, ev.y)
            prev = ev
        if self.live and res.error:
            # The CLI reports these events as posted. Omit the unsent tail.
            del res.events[posted:]

    _post_events.__name__ = "_post_events"
    _post_events.__qualname__ = "Executor._post_events"
    return _post_events


def install():
    """挂上 freefall 的 Executor._post_events（幂等）。失败只打印不影响主流程。"""
    from freefall.act.executor import Executor
    if getattr(Executor, "_ff_smart_wait", False):
        return True
    Executor._post_events = _make_post_events()
    Executor._ff_smart_wait = True
    try:
        print("  [等待] 智能等待补丁就绪：wait MS → 看到画面变化并稳定即继续（最多等满 MS）", flush=True)
    except Exception:
        pass
    return True
