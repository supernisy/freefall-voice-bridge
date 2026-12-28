# -*- coding: utf-8 -*-
"""截图脱敏补丁（S2 隐私边界）——运行时注入 freefall，不改上游源码文件。

挂钩 `freefall.capture.backends.MSSBackend.grab`（Windows 截图后端；ROI 模式下 display 是 ROI
子区域，同样按它的 x/y/宽高映射）：拿到 PIL 图后调用 `privacy_guard.redact_screen`，把
「窗口标题命中敏感词」的区域打码，再把图交给后续门控/编码/上传。异常一律原图放行，不阻断。

开关：环境变量 FREEFALL_PRIVACY=on|off（voice_bridge --privacy / bridge.toml privacy）。
"""
from __future__ import annotations

import privacy_guard as pg


def install(backend_cls=None):
    """给截图后端类打补丁（幂等）。默认 MSSBackend；测试可传自己的假类。"""
    if backend_cls is None:
        from freefall.capture.backends import MSSBackend as backend_cls
    grab = getattr(backend_cls, "grab", None)
    if grab is None:
        return False
    if getattr(grab, "_ff_privacy", False):
        return True
    orig = grab

    def wrapped(self, display, max_edge):
        img = orig(self, display, max_edge)
        try:
            out, rects = pg.redact_screen(img, display)
            return out if rects else img
        except Exception:
            return img

    wrapped._ff_privacy = True
    wrapped._ff_privacy_orig = orig
    backend_cls.grab = wrapped
    return True
