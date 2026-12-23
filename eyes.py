"""眼睛（add-eyes-ambient-vision，v0.18.0）：摄像头看人 + 看页面。
二期（add-eyes-presence-watch，v0.19.0）：持续在场状态机 + 环境画面注入摘要见 eyes_watch.py / `watch` 子命令。

最小可用、隐私可控的「定点观察」：
  - 只在显式语音指令（语音桥 --eyes on）或手动 CLI 时打开摄像头抓一帧，抓完释放；
    不常驻、不录视频、不落盘
  - 本地在场检测：OpenCV Haar 人脸级联（纯 CPU，无云），输出 faces / face_ratio / present
  - 看页面：PIL.ImageGrab 抓一帧当前屏幕，和摄像头帧一起送多模态视觉问答
    （OpenAI 兼容 chat/completions，默认复用 planner 的模型/网关/key：qwen3.8-flash）
  - look() 组合以上步骤，任一路失败自动降级，不抛异常；test_eyes.py 全部隔离注入可测

用法：
  python eyes.py check                  # 只测摄像头 + 本地人脸检测（不联网）
  python eyes.py look                   # 抓帧 + 在场 + 多模态问答（不落盘）
  python eyes.py look --no-screen       # 只看摄像头
  python eyes.py look --question "我穿什么颜色的衣服" --json
  python eyes.py watch --duration 15    # 眼睛二期：持续在场状态机（本地采样，不联网不落盘）
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))

DEFAULT_CAMERA_INDEX = 0
DEFAULT_MAX_EDGE = 640          # 摄像头帧长边上限（JPEG 足够视觉理解，省 token/带宽）
DEFAULT_SCREEN_MAX_EDGE = 1280  # 屏幕截图长边（与 freefall 截图档一致）
DEFAULT_SCREEN_QUALITY = 80
DEFAULT_CAMERA_QUALITY = 80
DEFAULT_FACE_MIN_RATIO = 0.01   # 人脸框面积 / 画面面积 ≥ 1% 才算「在场」
DEFAULT_VISION_TIMEOUT = 60
DEFAULT_QUESTION = "看看我现在是不是在电脑前、状态怎么样，屏幕上正在显示什么？"

# 复用 planner 的默认模型/网关/key 环境变量（executors.planner_env 同口径）
from executors import (DEFAULT_PLANNER_MODEL, DEFAULT_PLANNER_BASE_URL,
                       DEFAULT_PLANNER_KEY_ENV)


class EyesError(RuntimeError):
    """眼睛通用错误（解码/问答失败等）。"""


class EyesUnavailable(EyesError):
    """摄像头或行为检测能力不可用（缺 opencv / 打不开 / 没画面）。"""


# ============================================================
# 1) 触发词：句首观察指令（语音桥 --eyes on 时分流用）
# ============================================================
_PUNCT_RE = re.compile(r"[\s，。、！？,.!?;；:：\"'“”‘’()（）【】\[\]…—\-]+")

# 句首匹配（先去掉标点空白）。刻意排除：
#   - 「看看我的文件」类任务（我 后面不能跟 的）
#   - 「眼睛疼 / 眼睛不舒服」（「眼睛」后面必须跟 看一下/看看 等动词）
#   - 「看看能不能…」等普通请求
EYES_TRIGGER_RE = re.compile(
    r"^(?:"
    r"用?眼睛(?:看一下|看下|看看|看一眼|瞧瞧|观察一下)"
    r"|(?:帮我|给我)?(?:看看|瞧瞧|看一下|看下)(?:屏幕|画面|周围|这边)(?:是什么|在显示什么|怎么样|显示什么)?"
    r"|(?:看看|瞧瞧)我(?:在不在|在干嘛|在干什么|这边|这里|现在|的状态|怎么样)?(?!的)"
    r"|你?(?:现在)?(?:看到我了吗|看得见我吗|看见我了吗|能看见我吗|在看我吗|在看什么|看到了什么|看到什么了|看到我吗)"
    r")"
)


def is_eyes_request(text):
    """句首是不是一条「眼睛」观察指令（看看我 / 看看屏幕 / 用眼睛看一下…）。"""
    s = _PUNCT_RE.sub("", str(text or ""))
    if not s:
        return False
    return bool(EYES_TRIGGER_RE.match(s))


# ============================================================
# 2) 摄像头采集（按需打开、抓完释放）
# ============================================================
class CameraSource:
    """摄像头源契约：grab_jpeg(max_edge) -> JPEG bytes。测试用假源只需实现这个方法。"""

    name = "camera"

    def grab_jpeg(self, max_edge=DEFAULT_MAX_EDGE):
        raise NotImplementedError


class Cv2Camera(CameraSource):
    """OpenCV 摄像头：DSHOW 优先，丢弃前几帧预热，长边缩到 max_edge，JPEG 编码后立刻释放。"""

    name = "opencv"

    def __init__(self, index=DEFAULT_CAMERA_INDEX, warmup_frames=5,
                 quality=DEFAULT_CAMERA_QUALITY):
        self.index = int(index)
        self.warmup_frames = max(1, int(warmup_frames))
        self.quality = int(quality)

    def grab_jpeg(self, max_edge=DEFAULT_MAX_EDGE):
        try:
            import cv2
        except Exception as e:  # ImportError / DLL 加载失败
            raise EyesUnavailable(
                f"opencv 未安装或加载失败（pip install opencv-python-headless）：{type(e).__name__}")
        cap = None
        try:
            backends = [cv2.CAP_DSHOW, cv2.CAP_ANY] if os.name == "nt" else [cv2.CAP_ANY]
            for backend in backends:
                cap = cv2.VideoCapture(self.index, backend)
                if cap is not None and cap.isOpened():
                    break
                if cap is not None:
                    cap.release()
                    cap = None
            if cap is None or not cap.isOpened():
                raise EyesUnavailable(
                    f"打不开摄像头 {self.index}（被占用 / 隐私权限 / 设备不存在）")
            frame = None
            for _ in range(self.warmup_frames):
                ok, f = cap.read()
                if ok and f is not None:
                    frame = f
            if frame is None:
                raise EyesUnavailable(f"摄像头 {self.index} 没有返回画面")
            h, w = frame.shape[:2]
            if max(h, w) > int(max_edge):
                scale = float(max_edge) / float(max(h, w))
                frame = cv2.resize(frame, (max(1, int(w * scale)), max(1, int(h * scale))),
                                   interpolation=cv2.INTER_AREA)
            ok, buf = cv2.imencode(".jpg", frame,
                                   [int(cv2.IMWRITE_JPEG_QUALITY), self.quality])
            if not ok:
                raise EyesUnavailable("摄像头画面 JPEG 编码失败")
            return buf.tobytes()
        except EyesUnavailable:
            raise
        except Exception as e:
            raise EyesUnavailable(f"摄像头抓帧失败：{type(e).__name__}: {e}")
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass


def make_camera(index=DEFAULT_CAMERA_INDEX):
    """创建摄像头源（当前唯一实现 Cv2Camera；后续接 IP 摄像头等可在此分流）。"""
    return Cv2Camera(index)


# ============================================================
# 3) 本地在场检测（OpenCV Haar；无云、无模型下载）
# ============================================================
def decode_jpeg(jpeg_bytes):
    """JPEG bytes -> RGB numpy.ndarray（失败抛 EyesError）。"""
    try:
        from PIL import Image
        import numpy as np
        img = Image.open(io.BytesIO(jpeg_bytes)).convert("RGB")
        return np.asarray(img)
    except Exception as e:
        raise EyesError(f"图像解码失败：{type(e).__name__}: {e}")


_face_cascade = None


def default_face_detector(rgb):
    """默认人脸检测：OpenCV Haar 级联（输入 RGB ndarray，返回 [(x, y, w, h), ...]）。"""
    global _face_cascade
    try:
        import cv2
    except Exception as e:
        raise EyesUnavailable(f"opencv 未安装或加载失败：{type(e).__name__}")
    if _face_cascade is None:
        path = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
        if not os.path.isfile(path):
            raise EyesUnavailable(f"缺少 Haar 人脸级联文件：{path}")
        cascade = cv2.CascadeClassifier(path)
        if cascade.empty():
            raise EyesUnavailable("Haar 人脸级联加载失败")
        _face_cascade = cascade
    try:
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        faces = _face_cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5,
                                               minSize=(40, 40))
        return [tuple(int(v) for v in f) for f in faces]
    except Exception as e:
        raise EyesError(f"人脸检测失败：{type(e).__name__}: {e}")


def analyze_frame(jpeg_bytes, detector=None, min_ratio=DEFAULT_FACE_MIN_RATIO):
    """本地分析一帧：人脸数 / 最大人脸占比 / 是否在场。detector 可注入（测试/换检测器）。"""
    rgb = decode_jpeg(jpeg_bytes)
    h, w = rgb.shape[:2]
    det = detector if detector is not None else default_face_detector
    boxes = det(rgb) or []
    boxes = [tuple(int(v) for v in b) for b in boxes if len(b) == 4]
    faces = len(boxes)
    ratio = 0.0
    if faces and w > 0 and h > 0:
        ratio = max(bw * bh for (_, _, bw, bh) in boxes) / float(w * h)
    return {
        "width": int(w),
        "height": int(h),
        "faces": faces,
        "face_ratio": round(float(ratio), 4),
        "present": bool(faces > 0 and ratio >= float(min_ratio)),
        "face_boxes": [[int(v) for v in b] for b in boxes[:5]],
    }


def presence_summary(presence):
    """把 analyze_frame 结果变成一句中文摘要。"""
    if not presence:
        return "本地人脸检测：无结果"
    faces = int(presence.get("faces") or 0)
    if faces <= 0:
        return "本地人脸检测：未见人脸"
    tag = "在场" if presence.get("present") else "人脸过小/偏边"
    return (f"本地人脸检测：{faces} 张人脸，最大占比 "
            f"{float(presence.get('face_ratio') or 0) * 100:.1f}%（{tag}）")


# ============================================================
# 4) 屏幕截图（看页面用）
# ============================================================
def _downscale_pil(img, max_edge):
    w, h = img.size
    if max(w, h) <= int(max_edge):
        return img
    scale = float(max_edge) / float(max(w, h))
    return img.resize((max(1, int(w * scale)), max(1, int(h * scale))))


def grab_screen_jpeg(max_edge=DEFAULT_SCREEN_MAX_EDGE, quality=DEFAULT_SCREEN_QUALITY,
                     grabber=None):
    """当前主屏截图 -> JPEG bytes；grabber 可注入（测试）。失败抛 EyesError。"""
    try:
        if grabber is None:
            from PIL import ImageGrab
            img = ImageGrab.grab()
        else:
            img = grabber()
        img = img.convert("RGB")
        img = _downscale_pil(img, max_edge)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=int(quality))
        return buf.getvalue()
    except Exception as e:
        raise EyesError(f"屏幕截图失败：{type(e).__name__}: {e}")


# ============================================================
# 5) 多模态视觉问答（OpenAI 兼容；默认复用 planner 配置）
# ============================================================
def vision_model():
    return (os.environ.get("FREEFALL_EYES_MODEL") or DEFAULT_PLANNER_MODEL).strip()


def vision_base_url(base_url=None):
    return (str(base_url) if base_url else
            os.environ.get("FREEFALL_EYES_BASE_URL") or DEFAULT_PLANNER_BASE_URL).strip().rstrip("/")


def vision_api_key(api_key=None):
    if api_key is not None:
        return str(api_key)
    return os.environ.get(DEFAULT_PLANNER_KEY_ENV, "")


def build_question(question=None, with_screen=True):
    """把用户原话（或默认问题）组装成视觉问答提示词。"""
    t = str(question or "").strip() or DEFAULT_QUESTION
    src = "这是摄像头画面和当前屏幕截图" if with_screen else "这是摄像头画面"
    return (f"{src}。请用简洁中文回答：{t}\n"
            "只按画面如实说；没看到人、看不清或画面里没有相关信息就直接说，不要编造。")


def build_vision_payload(question, images, model=None, max_tokens=500):
    """构造 chat/completions 请求体：图像（image_url data URL）在前，问题文本在后。"""
    content = []
    for jpg in images or []:
        b64 = base64.b64encode(jpg).decode("ascii")
        content.append({"type": "image_url",
                        "image_url": {"url": "data:image/jpeg;base64," + b64}})
    content.append({"type": "text", "text": str(question or "")})
    return {
        "model": str(model or vision_model()),
        "messages": [{"role": "user", "content": content}],
        "max_tokens": int(max_tokens),
        "temperature": 0.2,
    }


def _default_post(url, payload, headers, timeout):
    import requests
    r = requests.post(url, json=payload, headers=headers, timeout=timeout)
    r.raise_for_status()
    return r.json()


def ask_vision(question, images, *, model=None, base_url=None, api_key=None,
               timeout=DEFAULT_VISION_TIMEOUT, max_tokens=500, post=None):
    """多模态问答：images = [JPEG bytes, ...] → 回答文本；失败抛 EyesError。"""
    model = str(model or vision_model())
    base = vision_base_url(base_url)
    key = vision_api_key(api_key)
    payload = build_vision_payload(question, images, model=model, max_tokens=max_tokens)
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    post = post or _default_post
    try:
        data = post(base + "/chat/completions", payload, headers, timeout)
    except Exception as e:
        raise EyesError(f"视觉问答请求失败：{type(e).__name__}: {e}")
    try:
        content = data["choices"][0]["message"].get("content")
        if isinstance(content, list):
            content = "".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
        text = str(content or "").strip()
        if not text:
            raise EyesError("视觉问答返回空回答")
        return text
    except EyesError:
        raise
    except Exception:
        raise EyesError(f"视觉问答返回格式异常：{str(data)[:160]}")


# ============================================================
# 6) 组合：look()（抓帧 → 本地在场 → 视觉问答；全程降级不抛异常）
# ============================================================
def look(question=None, *, camera=None, screen=True, detector=None,
         max_edge=DEFAULT_MAX_EDGE, min_ratio=DEFAULT_FACE_MIN_RATIO,
         vision=None, post=None, model=None, base_url=None, api_key=None,
         timeout=DEFAULT_VISION_TIMEOUT, screen_grabber=None,
         screen_max_edge=DEFAULT_SCREEN_MAX_EDGE):
    """看一次：摄像头帧（+屏幕帧）→ 本地人脸在场 → 多模态问答。
    vision 可注入 f(question, frames)->answer；camera 缺省 make_camera(0)。
    返回 {ok, answer, presence, errors, frames, question, ms}，永不抛异常。"""
    t0 = time.time()
    errors = {}
    frames = []       # 实际送视觉的图像 bytes（顺序：摄像头、屏幕）
    names = []
    cam_jpg = None
    try:
        cam = camera if camera is not None else make_camera(DEFAULT_CAMERA_INDEX)
        cam_jpg = cam.grab_jpeg(max_edge=max_edge)
        if cam_jpg:
            frames.append(cam_jpg)
            names.append("camera")
    except Exception as e:
        errors["camera"] = str(e) or type(e).__name__
    presence = None
    if cam_jpg is not None:
        try:
            presence = analyze_frame(cam_jpg, detector=detector, min_ratio=min_ratio)
        except Exception as e:
            errors["presence"] = str(e) or type(e).__name__
    scr_jpg = None
    if screen:
        try:
            scr_jpg = grab_screen_jpeg(max_edge=screen_max_edge, grabber=screen_grabber)
            if scr_jpg:
                frames.append(scr_jpg)
                names.append("screen")
        except Exception as e:
            errors["screen"] = str(e) or type(e).__name__
    res = {"ok": False, "answer": "", "presence": presence, "errors": errors,
           "frames": names, "question": None, "ms": 0}
    if not frames:
        errors["all"] = "摄像头与屏幕都没取到画面"
        res["ms"] = round((time.time() - t0) * 1000.0, 1)
        return res
    q = build_question(question, with_screen=scr_jpg is not None)
    res["question"] = q
    try:
        if vision is None:
            ans = ask_vision(q, frames, model=model, base_url=base_url, api_key=api_key,
                             timeout=timeout, post=post)
        else:
            ans = vision(q, frames)
        res["ok"] = True
        res["answer"] = str(ans or "").strip()
    except Exception as e:
        errors["vision"] = str(e) or type(e).__name__
    res["ms"] = round((time.time() - t0) * 1000.0, 1)
    return res


# ============================================================
# 7) CLI
# ============================================================
def _print_look_result(res, prefix="[眼睛]"):
    if res.get("presence") is not None:
        print(f"  {prefix} {presence_summary(res['presence'])}", flush=True)
    elif res.get("errors", {}).get("camera"):
        print(f"  {prefix} 摄像头不可用：{res['errors']['camera']}", flush=True)
    if res.get("errors", {}).get("screen"):
        print(f"  {prefix} 屏幕截图不可用：{res['errors']['screen']}", flush=True)
    if res.get("ok"):
        print(f"  {prefix} 回答：{res.get('answer', '')}", flush=True)
    else:
        why = res.get("errors", {}).get("vision") or res.get("errors", {}).get("all") or "未知错误"
        print(f"  {prefix} 没看成：{why}", flush=True)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="眼睛：摄像头看人 + 看页面（抓一帧，不常驻不落盘）")
    sub = ap.add_subparsers(dest="cmd")
    for name in ("check", "look", "watch", "enroll-face"):
        sp = sub.add_parser(name)
        sp.add_argument("--camera", type=int, default=DEFAULT_CAMERA_INDEX, help="摄像头设备号（默认 0）")
        sp.add_argument("--max-edge", type=int, default=DEFAULT_MAX_EDGE, help="摄像头帧长边上限（默认 640）")
        sp.add_argument("--json", action="store_true", help="输出 JSON（不含图像数据；watch 为 JSON lines）")
        if name == "look":
            sp.add_argument("--question", default=None, help="要问的问题（默认：在不在电脑前/状态/屏幕显示什么）")
            sp.add_argument("--no-screen", action="store_true", help="不抓屏幕，只看摄像头")
            sp.add_argument("--model", default=None, help="视觉模型名（默认复用 planner：qwen3.8-flash）")
            sp.add_argument("--base-url", default=None, help="OpenAI 兼容网关（默认复用 planner 网关）")
        if name == "watch":
            sp.add_argument("--interval", type=float, default=2.0, help="采样间隔秒（默认 2.0）")
            sp.add_argument("--leave-sec", type=float, default=12.0, help="连续多久没脸判离开（默认 12）")
            sp.add_argument("--arrive-frames", type=int, default=2, help="连续几帧有脸判在场（默认 2）")
            sp.add_argument("--duration", type=float, default=0.0, help="跑多少秒自动退出（默认 0=Ctrl+C）")
            sp.add_argument("--identify", choices=("auto", "on", "off"), default="auto",
                            help="人脸身份识别（默认 auto：已注册人脸模型才启用；on/off 强制）")
        if name == "enroll-face":
            sp.add_argument("--who", default="owner", help="注册给谁（默认 owner）")
            sp.add_argument("--frames", type=int, default=5, help="采集几张有脸帧（默认 5，建议 3~5）")
            sp.add_argument("--interval", type=float, default=0.4, help="抓拍间隔秒（默认 0.4）")
            sp.add_argument("--timeout", type=float, default=30.0, help="最长采集秒数（默认 30）")
            sp.add_argument("--threshold", type=float, default=None, help="相似度阈值（默认 0.32）")
    args = ap.parse_args(argv)
    if args.cmd is None:
        ap.print_help()
        return 2
    if args.cmd == "enroll-face":
        import face_id as fid
        res = fid.enroll_cli(who=args.who, frames_n=args.frames, camera_index=args.camera,
                             interval=args.interval, timeout=args.timeout,
                             threshold=args.threshold,
                             on_progress=(None if args.json else (lambda s: print(s, flush=True))))
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    if args.cmd == "watch":
        import eyes_watch as ew
        identifier = None
        if args.identify in ("auto", "on"):
            try:
                import face_id as fid
                info = fid.model_info()
                if info.get("ready"):
                    identifier = fid.FaceIdentifier(threshold=None).identify
                elif args.identify == "on":
                    print(f"[眼睛] 人脸身份未启用：{info.get('reason') or '未就绪'}", flush=True)
            except Exception as e:
                print(f"[眼睛] 人脸身份初始化失败（{type(e).__name__}: {e}）→ 仅在场检测", flush=True)
        ew.watch_cli(duration=args.duration, camera_index=args.camera,
                     interval=args.interval, leave_sec=args.leave_sec,
                     arrive_frames=args.arrive_frames, max_edge=args.max_edge,
                     json_out=args.json, identifier=identifier)
        return 0
    if args.cmd == "check":
        info = {"camera_index": args.camera, "opencv": False, "frame": None}
        try:
            import cv2  # noqa: F401
            info["opencv"] = True
        except Exception as e:
            info["error"] = f"opencv 未安装或加载失败：{type(e).__name__}"
        if "error" not in info:
            try:
                jpg = make_camera(args.camera).grab_jpeg(max_edge=args.max_edge)
                info["frame"] = analyze_frame(jpg)
            except Exception as e:
                info["error"] = str(e) or type(e).__name__
        if args.json:
            print(json.dumps(info, ensure_ascii=False, indent=2))
        elif info.get("error"):
            print(f"[眼睛] check 失败：{info['error']}", flush=True)
        else:
            p = info["frame"]
            print(f"[眼睛] check OK：摄像头 {args.camera} 帧 {p['width']}x{p['height']} | "
                  f"{presence_summary(p)}", flush=True)
        return 0 if "error" not in info else 1
    # look
    res = look(args.question, camera=make_camera(args.camera),
               screen=not args.no_screen, max_edge=args.max_edge,
               model=args.model, base_url=args.base_url)
    if args.json:
        out = dict(res)
        out.pop("question", None)
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        _print_look_result(res)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
