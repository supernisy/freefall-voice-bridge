"""ROI 裁剪送视觉（add-roi-crop-vision）——运行时注入 freefall，不改上游源码文件。

原理（虚拟显示区域）：
  - freefall 把「上一个 inspect 框定的区域」当成新的临时显示屏：截图后端只抓这块区域（原生像素，长边封顶 1280，不放大），
    帧的 DisplayGeometry 改写为该子区域 → 提示词尺寸、命令解析、点击/拖拽/滚动/高亮的 Mapping 全部原生按 ROI 坐标工作，零坐标换算。
  - ROI 帧额外抓一张 320 宽全屏缩略图，随请求附在 ROI 图之后并在 user 文本里说明「Image 1 是当前视图，Image N 是缩略图仅供定位」。
  - inspect 成功后同步刷新一帧 ROI 截图（清空 ring + 重置变更门控），下一轮立即可用；ROI 变更瞬间丢弃陈旧抓帧。
  - 连续 2 轮未命中（本轮无动作 / 重复动作被跳过 / 回复说找不到）→ 回退全屏；inspect 区域占全屏比例 > 阈值（默认 0.60）不启用 ROI。
  - 每次模型请求打印 `[ROI] mode=roi|full|off img=WxH[+thumb] in=.. out=..`，供 on/off 实测对比 token。
开关：环境变量 FREEFALL_ROI=on|off（voice_bridge --roi / bridge.toml roi）。
"""
from __future__ import annotations

import atexit
import os
import re
import threading
import time

MODE = os.environ.get("FREEFALL_ROI", "off").strip().lower()
MAX_RATIO = float(os.environ.get("FREEFALL_ROI_MAX_RATIO", "0.60"))
MISS_LIMIT = int(os.environ.get("FREEFALL_ROI_MISSES", "2"))
THUMB_W = int(os.environ.get("FREEFALL_ROI_THUMB_W", "320"))
MIN_SIDE = 48
NOTFOUND_RE = re.compile(
    r"(can'?t\s+(?:see|find|locate)|cannot\s+(?:see|find|locate)|not\s+visible|not\s+(?:in\s+view|on\s+screen)|"
    r"unable\s+to\s+(?:see|find|locate)|看不清|找不到|看不到|看不见|未看到|无法看到|无法找到|没有找到|不在.*?(?:视野|画面|截图)内)",
    re.I,
)


class _State:
    def __init__(self):
        self.lock = threading.Lock()
        self.full = None          # DisplayGeometry 整屏
        self.capturer = None      # 最近注册的 Capturer
        self.roi = None           # 全局 pt 矩形 (x, y, w, h)；None=全屏
        self.gen = 0              # ROI 代次：抓帧期间 ROI 变更则丢弃陈旧帧
        self.miss = 0             # 连续未命中轮数
        self.cur_reply = []       # 本次 stream 的文本增量
        self.last_reply = ""      # 最近一次 stream 的完整回复
        self.thumb = None         # 全屏 320 宽缩略图 Frame
        self.stats = {
            "calls": 0, "roi_calls": 0, "full_calls": 0, "off_calls": 0,
            "in_tokens": 0, "out_tokens": 0,
            "roi_in": 0, "full_in": 0, "off_in": 0,
            "roi_out": 0, "full_out": 0, "off_out": 0,
            "inspect": 0, "roi_switches": 0, "misses": 0, "fallbacks": 0,
            "roi_frames": 0, "full_frames": 0, "stale_dropped": 0,
        }


ST = _State()


def fit_long(width: int, height: int, max_edge: int):
    """长边封顶、不放大（与 freefall.capture.gate.fit_size 同义）。"""
    long_edge = max(width, height)
    if long_edge <= max_edge:
        return width, height
    k = max_edge / long_edge
    return max(1, round(width * k)), max(1, round(height * k))


def clip_rect(full, rect):
    """把全局矩形裁到整屏范围内；返回 (x, y, w, h)，全空时 w/h 为 0。"""
    fx, fy, fw, fh = full.x, full.y, full.width_pt, full.height_pt
    x, y, w, h = rect
    x0, y0 = max(fx, x), max(fy, y)
    x1, y1 = min(fx + fw, x + w), min(fy + fh, y + h)
    return x0, y0, max(0.0, x1 - x0), max(0.0, y1 - y0)


def roi_plan(full, rect, max_edge, max_ratio=None, min_side=MIN_SIDE):
    """ROI 方案（纯函数）：返回 None 或 dict(rect=裁剪后全局矩形, ratio=面积占基线比, edge=ROI 抓帧 max_edge, out=(rw,rh))。
    口径：ROI 与全屏基线同像素密度（基线长边压到 max_edge），无放大；面积比 = ROI 帧面积 / 全屏基线帧面积。"""
    if max_ratio is None:
        max_ratio = MAX_RATIO
    if full is None or rect is None:
        return None
    x, y, w, h = clip_rect(full, rect)
    if w < min_side or h < min_side:
        return None
    fw_i, fh_i = int(round(full.width_pt)), int(round(full.height_pt))
    bw, bh = fit_long(fw_i, fh_i, max_edge)
    density = max(bw, bh) / max(1, fw_i, fh_i)
    rw = max(1, int(round(w * density)))
    rh = max(1, int(round(h * density)))
    rw, rh = fit_long(rw, rh, max_edge)
    ratio = (rw * rh) / max(1, bw * bh)
    if ratio > max_ratio:
        return None
    return {"rect": (x, y, w, h), "ratio": ratio, "edge": max(rw, rh), "out": (rw, rh)}


def is_miss(n_cmds, stopped, repeat_blocked, reply):
    """一轮是否算 ROI「未命中」：本轮无动作 / 重复动作被跳过 / 回复明说找不到。返回 (miss, 原因)。"""
    if not stopped and n_cmds == 0:
        return True, "本轮无动作"
    if repeat_blocked:
        return True, "重复动作被跳过"
    if NOTFOUND_RE.search(reply or ""):
        return True, "回复找不到目标"
    return False, ""


def install():
    """挂钩 freefall：Capturer.capture_once（ROI 抓帧）+ Loop._inspect（ROI 切换）+ provider.stream（缩略图与用量）+ Loop._turn（未命中回退）。"""
    # 延迟导入：此时 freefall 已可导入（editable 安装）
    from freefall.act.mapping import Mapping
    from freefall.brain import loop as loop_mod
    from freefall.capture import capturer as cap_mod
    from freefall.capture.gate import encode_jpeg
    from freefall.providers.openai_compatible import OpenAICompatibleProvider
    from freefall.types import DisplayGeometry, Frame

    orig_capture_once = cap_mod.Capturer.capture_once
    orig_capturer_init = cap_mod.Capturer.__init__
    orig_inspect = loop_mod.Brain._inspect
    orig_turn = loop_mod.Brain._turn
    orig_stream = OpenAICompatibleProvider.stream

    # ---------- 几何工具（核心纯函数在模块级：fit_long/clip_rect/roi_plan/is_miss） ----------
    def roi_effective(full, rect):
        """rect → (子区域 DisplayGeometry, 面积比, 原因, ROI 抓帧 max_edge)；无效返回 (None, ratio, why, 0)。"""
        if full is None or rect is None:
            return None, 0.0, "no-roi", 0
        max_edge = getattr(ST.capturer, "_ff_max_edge", None) or getattr(ST.capturer, "max_edge", 1280)
        plan = roi_plan(full, rect, max_edge)
        if plan is None:
            x, y, w, h = clip_rect(full, rect)
            if w < MIN_SIDE or h < MIN_SIDE:
                return None, 0.0, f"过小({w:.0f}x{h:.0f})", 0
            bw, bh = fit_long(int(round(full.width_pt)), int(round(full.height_pt)), max_edge)
            density = max(bw, bh) / max(1, int(round(full.width_pt)), int(round(full.height_pt)))
            rw, rh = fit_long(max(1, int(round(w * density))), max(1, int(round(h * density))), max_edge)
            ratio = (rw * rh) / max(1, bw * bh)
            return None, ratio, f"占比 {ratio:.0%} > 阈值 {MAX_RATIO:.0%}", 0
        x, y, w, h = plan["rect"]
        g = DisplayGeometry(display_id=full.display_id, x=float(x), y=float(y), width_pt=float(w),
                            height_pt=float(h), scale=full.scale, is_main=full.is_main)
        return g, plan["ratio"], "", plan["edge"]

    # ---------- Capturer 抓帧 ----------
    def patched_init(self, backend, display, clock, ring=None, **kw):
        orig_capturer_init(self, backend, display, clock, ring, **kw)
        self._ff_full = display
        self._ff_max_edge = self.max_edge
        self._ff_lock = threading.RLock()  # 串行化后台抓帧线程与 inspect 后的同步刷新（防 display/max_edge 被并发改写）
        ST.capturer = self
        if ST.full is None:
            ST.full = display

    def patched_capture_once(self):
        if MODE != "on" or ST.full is None:
            return orig_capture_once(self)
        with self._ff_lock:
            return _capture_locked(self)

    def _capture_locked(self):
        full = getattr(self, "_ff_full", None) or ST.full
        with ST.lock:
            roi = ST.roi
            gen = ST.gen
        sub = None
        edge = 0
        if roi is not None:
            sub, _ratio, _why, edge = roi_effective(full, roi)
        self.display = sub if sub is not None else full
        saved_edge = self.max_edge
        if sub is not None and edge:
            self.max_edge = edge  # ROI 按与全屏基线同密度缩放（不放大）
        try:
            frame = orig_capture_once(self)
        finally:
            self.display = full
            self.max_edge = saved_edge
        if frame is None:
            return None
        if gen != ST.gen:
            ST.stats["stale_dropped"] += 1  # ROI 切换期间的陈旧几何帧：丢弃不推
            return None
        frame.meta["ff_roi"] = sub is not None
        ST.stats["roi_frames" if sub is not None else "full_frames"] += 1
        if sub is not None:
            # 全屏 320 宽缩略图（每帧独立抓取，供定位兜底）
            try:
                img = self.backend.grab(full, THUMB_W)
                ST.thumb = Frame(jpeg=encode_jpeg(img, 65), width=img.width, height=img.height,
                                 t=frame.t, label="overview thumbnail")
            except Exception:
                ST.thumb = None
        else:
            ST.thumb = None
        return frame

    # ---------- ROI 切换 + 立即刷新一帧 ----------
    def refresh(loop, label):
        cap = ST.capturer
        if cap is None:
            return
        ring = getattr(loop, "ring", None) or getattr(cap, "ring", None)
        f = None
        lock = getattr(cap, "_ff_lock", None)
        try:
            if lock is not None:
                lock.acquire()
            try:
                cap.gate.last_thumb = None
                cap.gate.last_kept_t = None
            except Exception:
                pass
            if ring is not None:
                try:
                    with ring._lock:
                        ring._frames.clear()
                except Exception:
                    pass
            try:
                f = cap.capture_once()
            except Exception as exc:
                print(f"  [ROI] 同步抓帧失败: {type(exc).__name__}: {exc}", flush=True)
        finally:
            if lock is not None:
                lock.release()
        with ST.lock:
            roi = ST.roi
        if f is not None:
            if roi is not None:
                x, y, w, h = roi
                print(f"  [ROI] {label} → 下一轮起 ROI ({x:.0f},{y:.0f},{w:.0f}x{h:.0f}) 截图 {f.width}x{f.height}+缩略图{THUMB_W}", flush=True)
            else:
                print(f"  [ROI] {label} → 下一轮起回退全屏 {f.width}x{f.height}", flush=True)
        else:
            print(f"  [ROI] {label} → ROI 状态已更新（同步抓帧未产出，等后台下一帧）", flush=True)

    def apply_roi(loop, rect, why):
        full = ST.full
        eff_rect = None
        if rect is not None:
            sub, ratio, err, _edge = roi_effective(full, rect)
            if sub is not None:
                eff_rect = (sub.x, sub.y, sub.width_pt, sub.height_pt)
            else:
                print(f"  [ROI] {why} 不启用 ROI（{err}）→ 全屏", flush=True)
        with ST.lock:
            changed = (ST.roi != eff_rect)
            ST.roi = eff_rect
            if changed:
                ST.gen += 1
                if eff_rect is not None:
                    ST.stats["roi_switches"] += 1
        ST.miss = 0
        refresh(loop, why)

    def patched_inspect(self, cmd, frame):
        before = len(self.extra_images)
        orig_inspect(self, cmd, frame)
        ST.stats["inspect"] += 1
        if MODE != "on":
            return
        if len(self.extra_images) <= before:
            print("  [ROI] inspect 失败/越界 → ROI 不变（维持当前视图）", flush=True)
            return
        a = cmd.args
        m = Mapping.for_frame(frame)
        gx = m.origin_x + a["x"] * m.width_pt / max(1, m.shot_w)
        gy = m.origin_y + a["y"] * m.height_pt / max(1, m.shot_h)
        gw = a["w"] * m.width_pt / max(1, m.shot_w)
        gh = a["h"] * m.height_pt / max(1, m.shot_h)
        apply_roi(self, (gx, gy, gw, gh), f"inspect {a['x']},{a['y']},{a['w']},{a['h']}")

    # ---------- 模型请求：附缩略图 + 用量日志 ----------
    async def patched_stream(self, messages, *, images=(), tools=(), max_tokens=800):
        from dataclasses import replace

        imgs = list(images)
        msgs = messages
        main = imgs[0] if imgs else None
        roi_used = False
        ST.cur_reply = []
        if MODE == "on" and main is not None and main.meta.get("ff_roi") and ST.thumb is not None:
            thumb = ST.thumb
            imgs.append(thumb)
            n = len(imgs)
            hint = (
                f"\n\n(Image 1 is the current active view, {main.width}x{main.height} px: all coordinates you write "
                f"are pixels in Image 1. Image {n} is a {thumb.width}px-wide low-resolution overview thumbnail of the "
                f"entire screen, included only so you can tell what part of the screen Image 1 covers; do not read "
                f"coordinates off the thumbnail.)"
            )
            if msgs and msgs[-1].role == "user":
                msgs = list(msgs)
                msgs[-1] = replace(msgs[-1], content=msgs[-1].content + hint)
            roi_used = True
        try:
            async for chunk in orig_stream(self, msgs, images=imgs, tools=tools, max_tokens=max_tokens):
                ST.cur_reply.append(str(chunk))
                yield chunk
        finally:
            ST.last_reply = "".join(ST.cur_reply)
            tm = getattr(self, "timing", None)
            it = getattr(tm, "input_tokens", None)
            ot = getattr(tm, "output_tokens", None)
            kind = "off" if MODE != "on" else ("roi" if roi_used else "full")
            with ST.lock:
                s = ST.stats
                s["calls"] += 1
                s[f"{kind}_calls"] += 1
                if it:
                    s["in_tokens"] += it
                    s[f"{kind}_in"] += it
                if ot:
                    s["out_tokens"] += ot
                    s[f"{kind}_out"] += ot
            dims = f"{main.width}x{main.height}" if main is not None else "-"
            if roi_used:
                dims += f"+thumb{ST.thumb.width if ST.thumb else THUMB_W}"
            print(f"  [ROI] mode={kind} img={dims} in={it} out={ot}", flush=True)

    # ---------- 每轮结束：未命中计数与回退 ----------
    async def patched_turn(self, turn):
        ST.cur_reply = []
        res = await orig_turn(self, turn)
        if MODE == "on":
            try:
                if getattr(getattr(self, "killswitch", None), "stopped", False):
                    return res
                n_cmds, stopped = res if isinstance(res, tuple) and len(res) == 2 else (0, False)
                with ST.lock:
                    roi_on = ST.roi is not None
                if not roi_on:
                    ST.miss = 0
                else:
                    blocked = bool(getattr(self, "_repeat_blocked", None))
                    missed, why = is_miss(n_cmds, stopped, blocked, ST.last_reply)
                    if missed:
                        ST.miss += 1
                        ST.stats["misses"] += 1
                        print(f"  [ROI] 未命中 {ST.miss}/{MISS_LIMIT}（{why}）", flush=True)
                        if ST.miss >= MISS_LIMIT:
                            ST.stats["fallbacks"] += 1
                            apply_roi(self, None, f"连续 {MISS_LIMIT} 轮未命中")
                    else:
                        ST.miss = 0
            except Exception as exc:
                print(f"  [ROI] 判断异常（忽略）: {type(exc).__name__}: {exc}", flush=True)
        return res

    def summary():
        s = ST.stats
        if s["calls"] == 0:
            return
        print(
            f"  [ROI统计] 请求 {s['calls']} 次（roi={s['roi_calls']} full={s['full_calls']} off={s['off_calls']}）| "
            f"in_tokens 合计 {s['in_tokens']}（roi={s['roi_in']} full={s['full_in']} off={s['off_in']}）| "
            f"out_tokens {s['out_tokens']} | inspect {s['inspect']} 次 → ROI 切换 {s['roi_switches']} 次 · "
            f"未命中 {s['misses']} · 回退 {s['fallbacks']} | 抓帧 roi={s['roi_frames']} full={s['full_frames']} 陈旧丢弃 {s['stale_dropped']}",
            flush=True,
        )

    cap_mod.Capturer.__init__ = patched_init
    cap_mod.Capturer.capture_once = patched_capture_once
    loop_mod.Brain._inspect = patched_inspect
    loop_mod.Brain._turn = patched_turn
    OpenAICompatibleProvider.stream = patched_stream
    atexit.register(summary)
    print(f"  [ROI] 补丁就绪 mode={MODE} max_ratio={MAX_RATIO:.0%} miss_limit={MISS_LIMIT} thumb_w={THUMB_W}", flush=True)
