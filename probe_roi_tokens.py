"""测量视觉 token 用量：同一句提示词分别配 全屏 1280x720 / ROI 600x400+缩略图320 / ROI 300x200+缩略图320 / 纯文本，
读取网关返回的 prompt_tokens，折算「图像 token」降幅（add-roi-crop-vision 验证脚本）。
用法：src-freefall/.venv/Scripts/python.exe probe_roi_tokens.py   （需 TOKEN_PLAN_API_KEY）
"""
import base64, io, json, os, sys
import httpx
from PIL import Image, ImageGrab

BASE = os.environ.get("FREEFALL_BASE_URL", "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1")
KEY = os.environ.get("TOKEN_PLAN_API_KEY", "")
MODEL = os.environ.get("ROI_PROBE_MODEL", "qwen3.8-flash")
TEXT = "用一句话描述这张截图里有什么。"
THUMB_W = 320


def jpg(img, q=70):
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=q)
    return buf.getvalue()


def data_url(b):
    return "data:image/jpeg;base64," + base64.b64encode(b).decode()


def ask(images, text=TEXT):
    parts = [{"type": "image_url", "image_url": {"url": data_url(b)}} for b in images]
    if text:
        parts.append({"type": "text", "text": text})
    payload = {"model": MODEL, "messages": [{"role": "user", "content": parts}],
               "stream": True, "max_tokens": 64, "stream_options": {"include_usage": True}}
    usage = None
    with httpx.Client(timeout=90) as c:
        with c.stream("POST", f"{BASE}/chat/completions", headers={"authorization": f"Bearer {KEY}"},
                      json=payload) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if line.startswith("data: ") and line.strip() != "data: [DONE]":
                    ev = json.loads(line[6:])
                    if ev.get("usage"):
                        usage = ev["usage"]
    return usage or {}


def main():
    shot = ImageGrab.grab()
    fw, fh = shot.size
    k = 1280 / max(fw, fh)
    base = shot.resize((round(fw * k), round(fh * k)), Image.Resampling.BILINEAR)
    bw, bh = base.size
    thumb = shot.resize((THUMB_W, round(fh * THUMB_W / fw)), Image.Resampling.BILINEAR)

    def roi(rx, ry, rw, rh):
        x0, y0 = int(rx * fw / bw), int(ry * fh / bh)
        x1, y1 = int((rx + rw) * fw / bw), int((ry + rh) * fh / bh)
        return shot.crop((x0, y0, x1, y1)).resize((rw, rh), Image.Resampling.BILINEAR)

    cases = [
        ("纯文本(无图)", []),
        ("全屏基线", [jpg(base)]),
        ("ROI 600x400+缩略图320", [jpg(roi(0, 0, 600, 400)), jpg(thumb, 65)]),
        ("ROI 300x200+缩略图320", [jpg(roi(0, 0, 300, 200)), jpg(thumb, 65)]),
        ("ROI 600x400 仅 ROI", [jpg(roi(0, 0, 600, 400))]),
    ]
    res = {}
    for name, imgs in cases:
        u = ask(imgs)
        pt = u.get("prompt_tokens")
        res[name] = pt
        print(f"{name}: prompt_tokens={pt} bytes={[len(b) for b in imgs]}", flush=True)
    t0 = res["纯文本(无图)"]
    if t0:
        full = res["全屏基线"] - t0
        print(f"\n图像 token：全屏≈{full}")
        for name in ("ROI 600x400+缩略图320", "ROI 300x200+缩略图320", "ROI 600x400 仅 ROI"):
            v = res[name] - t0
            print(f"  {name}: 图像≈{v} → 相比全屏 {(v/full - 1)*100:+.1f}%（省 {(1 - v/full)*100:.1f}%）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
