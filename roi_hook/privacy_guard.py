# -*- coding: utf-8 -*-
"""截图隐私脱敏内核（S2 隐私边界）——纯本地规则，不联网不调模型。

解决什么：freefall 每轮把小截图发给云端模型，屏幕上若有密码管理器 / 银行 / 支付 / 验证码
这些窗口，内容就被原样上传了。上游只给 macOS 做了按 app 排除，Windows 没有。
本模块在截图进入模型之前，把「标题命中敏感词的可见窗口」在图像上打码（马赛克或纯黑）。

对外：
  is_sensitive_title(title)            -> (bool, 命中的词)
  list_top_windows()                   -> [{"hwnd","title","rect"}]（win32gui；不可用返回 []）
  sensitive_rects_for_display(windows, display_rect, frame_size) -> 帧像素坐标矩形列表
  redact_image(img, rects, mode, block)-> PIL.Image（新图；空列表原样返回）
  redact_screen(img, display, ...)     -> (img, rects)；命中即累计 stats 并（标题组变化时）打印一行
  configure(extra_keywords, mode, block) / reset() / current_config() / effective_keywords() / stats()

坐标：windows 的 rect 是屏幕物理像素 (left, top, right, bottom)；display 是
DisplayGeometry（x/y/width_pt/height_pt）；帧图像是 downscale 之后的尺寸，
所以映射 = (屏幕座标 - display 原点) * (帧宽 / display 宽, 帧高 / display 高)。
"""
from __future__ import annotations

from PIL import Image, ImageDraw

SENSITIVE_TITLE_KEYWORDS = (
    # 密码 / 凭据管理
    "密码", "password", "passwd", "passphrase", "密码管理器", "凭据",
    "bitwarden", "1password", "keepass", "lastpass", "vault", "钥匙串", "keychain",
    "私钥", "种子词", "助记词", "恢复码", "recovery code", "recovery key",
    "双重验证", "两步验证", "2fa", "two-factor", "authenticator", "otp", "totp",
    # 支付 / 金融
    "支付", "付款", "收款码", "转账", "汇款", "钱包", "wallet", "payment", "paypal",
    "支付宝", "alipay", "微信支付", "云闪付", "信用卡", "credit card", "银行卡",
    "网银", "网上银行", "手机银行", "银行", "bank", "证券", "基金账户",
    # 身份 / 隐私
    "验证码", "verification code", "身份证", "社保", "征信", "护照", "护照号码",
)

DEFAULT_MODE = "mosaic"     # mosaic（马赛克）| black（纯黑块）
DEFAULT_BLOCK = 24          # 马赛克块边长（像素，按帧像素）

_CFG = {"extra_keywords": (), "mode": None, "block": None}
STATS = {"calls": 0, "hit_frames": 0, "rects": 0, "redacted_px": 0}
_LAST_LOGGED = None


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
def configure(extra_keywords=None, mode=None, block=None):
    """运行时配置：extra_keywords 追加；mode=mosaic|black；block=马赛克块边长（>=4）。"""
    _CFG["extra_keywords"] = tuple(
        str(x).strip() for x in (extra_keywords or ()) if str(x).strip()
    )
    m = str(mode).strip().lower() if mode is not None else None
    _CFG["mode"] = m if m in ("mosaic", "black") else None
    try:
        b = int(block) if block is not None else None
    except (TypeError, ValueError):
        b = None
    _CFG["block"] = max(4, min(256, b)) if b else None
    return current_config()


def reset():
    """恢复内置配置（测试用）。"""
    global _LAST_LOGGED
    _LAST_LOGGED = None
    for k in list(STATS):
        STATS[k] = 0
    return configure()


def current_config():
    return {"keywords": list(effective_keywords()),
            "mode": _CFG["mode"] or DEFAULT_MODE,
            "block": _CFG["block"] or DEFAULT_BLOCK}


def effective_keywords(keywords=None):
    if keywords is not None:
        return tuple(str(x).strip() for x in keywords if str(x).strip())
    return tuple(SENSITIVE_TITLE_KEYWORDS) + tuple(_CFG["extra_keywords"])


def stats():
    return dict(STATS)


# ---------------------------------------------------------------------------
# 判定
# ---------------------------------------------------------------------------
def is_sensitive_title(title, keywords=None):
    """窗口标题是否命中敏感词 → (bool, 命中词)。大小写不敏感（英文词）。"""
    s = str(title or "").strip()
    low = s.lower()
    if not low:
        return False, ""
    for kw in effective_keywords(keywords):
        k = str(kw).strip()
        if not k:
            continue
        if k in s or k.lower() in low:
            return True, k
    return False, ""


def list_top_windows():
    """可见、非最小化、带标题的顶层窗口（win32gui；不可用返回 []，绝不抛）。"""
    try:
        import win32gui
    except Exception:
        return []
    out = []
    skip_classes = {"Shell_TrayWnd", "Progman", "WorkerW", "ApplicationFrameWindow"}

    def cb(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            if win32gui.IsIconic(hwnd):
                return True
            title = str(win32gui.GetWindowText(hwnd) or "").strip()
            if not title:
                return True
            if win32gui.GetClassName(hwnd) in skip_classes:
                return True
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            if right <= left or bottom <= top:
                return True
            out.append({"hwnd": int(hwnd), "title": title,
                        "rect": (int(left), int(top), int(right), int(bottom))})
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(cb, None)
    except Exception:
        return []
    return out


def _clip_rect(x0, y0, x1, y1, w, h):
    x0 = max(0, min(w, int(round(x0))))
    y0 = max(0, min(h, int(round(y0))))
    x1 = max(0, min(w, int(round(x1))))
    y1 = max(0, min(h, int(round(y1))))
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1)


def sensitive_rects_for_display(windows, display_rect, frame_size, keywords=None):
    """把屏幕坐标里的敏感窗口矩形映射到帧像素坐标（裁剪到帧内，去重）。

    windows: [{"title":..,"rect":(l,t,r,b)}]；display_rect=(x, y, w, h) 屏幕物理像素；
    frame_size=(fw, fh) 模型看到的图像尺寸。返回 [(x0,y0,x1,y1), ...]。
    """
    fw, fh = int(frame_size[0]), int(frame_size[1])
    if fw <= 0 or fh <= 0:
        return []
    dx, dy, dw, dh = (float(v) for v in display_rect)
    if dw <= 0 or dh <= 0:
        return []
    sx, sy = fw / dw, fh / dh
    out = []
    for win in windows or ():
        try:
            title = win.get("title") or ""
            ok, _kw = is_sensitive_title(title, keywords)
            if not ok:
                continue
            left, top, right, bottom = win.get("rect") or (0, 0, 0, 0)
        except Exception:
            continue
        # 屏幕坐标 → 相对 display → 帧坐标
        rx0 = (float(left) - dx) * sx
        ry0 = (float(top) - dy) * sy
        rx1 = (float(right) - dx) * sx
        ry1 = (float(bottom) - dy) * sy
        if rx1 <= 0 or ry1 <= 0 or rx0 >= fw or ry0 >= fh:
            continue          # 与当前帧（display/ROI）不相交
        r = _clip_rect(rx0, ry0, rx1, ry1, fw, fh)
        if r is not None and r not in out:
            out.append(r)
    return out


# ---------------------------------------------------------------------------
# 图像脱敏
# ---------------------------------------------------------------------------
def _redact_rect(im, rect, mode, block):
    x0, y0, x1, y1 = rect
    w, h = x1 - x0, y1 - y0
    if w <= 0 or h <= 0:
        return
    if mode == "black":
        ImageDraw.Draw(im).rectangle([x0, y0, x1 - 1, y1 - 1], fill=(0, 0, 0))
        return
    crop = im.crop((x0, y0, x1, y1))
    sw = max(1, w // max(1, block))
    sh = max(1, h // max(1, block))
    small = crop.resize((sw, sh), Image.Resampling.BILINEAR)
    big = small.resize((w, h), Image.Resampling.NEAREST)
    im.paste(big, (x0, y0))


def redact_image(img, rects, mode=None, block=None):
    """在图像上把 rects 区域打码 → 新图（原图不动）。rects 为空返回原图。"""
    rects = [r for r in (rects or ()) if r and r[2] > r[0] and r[3] > r[1]]
    if not rects:
        return img
    m = _CFG["mode"] or DEFAULT_MODE
    if mode in ("mosaic", "black"):
        m = mode
    b = _CFG["block"] or DEFAULT_BLOCK
    if block is not None:
        try:
            b = max(4, min(256, int(block)))
        except (TypeError, ValueError):
            pass
    im = img.convert("RGB").copy() if img.mode != "RGB" else img.copy()
    w, h = im.size
    for r in rects:
        rr = _clip_rect(r[0], r[1], r[2], r[3], w, h)
        if rr is None:
            continue
        _redact_rect(im, rr, m, b)
        STATS["redacted_px"] += (rr[2] - rr[0]) * (rr[3] - rr[1])
    return im


def _display_rect(display):
    x = float(getattr(display, "x", 0) or 0)
    y = float(getattr(display, "y", 0) or 0)
    w = float(getattr(display, "width_pt", 0) or 0)
    h = float(getattr(display, "height_pt", 0) or 0)
    return (x, y, w, h)


def redact_screen(img, display, windows=None, keywords=None, mode=None, block=None):
    """截图脱敏：找敏感窗口 → 在帧上打码。返回 (新图, rects)。无命中不动图、零副作用。"""
    global _LAST_LOGGED
    STATS["calls"] += 1
    try:
        wins = list_top_windows() if windows is None else windows
    except Exception:
        return img, []
    rects = sensitive_rects_for_display(wins, _display_rect(display), img.size, keywords)
    if not rects:
        return img, []
    hit_titles = []
    for win in wins or ():
        ok, _kw = is_sensitive_title(win.get("title") or "", keywords)
        if ok and (win.get("title") or "") not in hit_titles:
            hit_titles.append(win.get("title") or "")
    out = redact_image(img, rects, mode=mode, block=block)
    STATS["hit_frames"] += 1
    STATS["rects"] += len(rects)
    key = tuple(sorted(hit_titles))
    if key != _LAST_LOGGED:
        _LAST_LOGGED = key
        names = "、".join(f"「{t[:18]}」" for t in hit_titles[:3])
        print(f"  [隐私] 已对 {len(rects)} 个敏感窗口区域打码：{names}", flush=True)
    return out, rects


if __name__ == "__main__":  # pragma: no cover - 手工自检
    print("keywords:", len(effective_keywords()))
    print("config:", current_config())
    print("sensitive:", is_sensitive_title("Bitwarden 密码管理器"))
    print("normal:", is_sensitive_title("记事本"))
