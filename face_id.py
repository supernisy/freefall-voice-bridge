"""本地人脸身份识别（add-face-identity，P1-2，v0.35.0）：认出主人 / 陌生人 / 未知。

设计（全本地、不联网识别、不落盘图像）：
  - 特征提取：OpenCV Zoo 的 SFace ONNX（112x112 RGB，/128 归一化，128 维 L2 特征），
    用 onnxruntime CPU 推理（本机已装 onnxruntime，无需 insightface / cv2.face）。
    ONNX 模型首次使用时下载到 <数据目录>/sface_2021dec.onnx（38MB，可用 FREEFALL_FACE_MODEL 指定）。
  - 存储：<数据目录>/face_model.npz（embs / who / threshold / updated），
    默认数据目录 ~/.freefall-bridge（可用 FREEFALL_FACE_DIR 隔离），不进仓库。
  - 注册：enroll(who, frames) 录 3~5 张主人脸 → 每帧取最大人脸裁剪（含 25% 边距）→ 112x112 → 特征；
    识别：identify(frame) -> (who, score)，who ∈ owner | stranger | unknown，score 为最大余弦相似度。
  - 依赖/模型缺失一律抛 FaceUnavailable（可捕获）→ eyes_watch / voice_bridge 降级为「只报在场，身份 unknown」。
  - 测试可注入假 embedder / 假 detector，不依赖模型文件。

用法：
  python eyes.py enroll-face --frames 5          # 录 5 张主人脸 → face_model.npz
  python face_id.py info                         # 看模型状态（是否注册 / ONNX 是否就绪）
"""
from __future__ import annotations

import io
import os
import sys
import threading
import time

import numpy as np

DEFAULT_FACE_DIR = os.path.join(os.path.expanduser("~"), ".freefall-bridge")
FACE_DIR = DEFAULT_FACE_DIR          # 测试可改 / 用 FREEFALL_FACE_DIR 环境变量覆盖
FACE_MODEL_NAME = "face_model.npz"
BACKUP_NAME = "face_model.bak.npz"
ONNX_NAME = "sface_2021dec.onnx"
SFACE_URL = ("https://media.githubusercontent.com/media/opencv/opencv_zoo/main/"
             "models/face_recognition_sface/face_recognition_sface_2021dec.onnx")
EMBED_DIM = 128
FACE_SIZE = 112
CROP_MARGIN = 0.25                  # 人脸框外扩 25%，多带一点额头/下巴，SFace 更稳
DEFAULT_THRESHOLD = 0.32            # 余弦相似度阈值（SFace 官方对齐脸 0.363；未对齐裁剪略放宽）
MAX_ENROLL_EMBS = 30                # 每人最多保留 30 条特征
ONNX_DOWNLOAD_TIMEOUT = 180


class FaceError(RuntimeError):
    """人脸模块通用错误（解码/未检到人脸/特征失败等）。"""


class FaceUnavailable(FaceError):
    """识别能力不可用（onnxruntime 缺失 / ONNX 模型缺失或下载失败 / 未注册人脸）。"""


# ============================================================
# 1) 路径
# ============================================================
def face_dir():
    """数据目录：FREEFALL_FACE_DIR 环境变量 > 模块 FACE_DIR（默认 ~/.freefall-bridge）。"""
    return os.environ.get("FREEFALL_FACE_DIR") or FACE_DIR


def default_model_path():
    return os.path.join(face_dir(), FACE_MODEL_NAME)


def onnx_model_path():
    return os.environ.get("FREEFALL_FACE_MODEL") or os.path.join(face_dir(), ONNX_NAME)


# ============================================================
# 2) 帧解码 / 人脸检测 / 裁剪
# ============================================================
def to_rgb(frame):
    """把 JPEG bytes / PIL Image / RGB ndarray 统一成 HxWx3 uint8 RGB ndarray。"""
    try:
        if isinstance(frame, (bytes, bytearray, memoryview)):
            from PIL import Image
            img = Image.open(io.BytesIO(bytes(frame))).convert("RGB")
            return np.asarray(img, dtype=np.uint8)
        if hasattr(frame, "convert") and hasattr(frame, "size"):
            return np.asarray(frame.convert("RGB"), dtype=np.uint8)
        arr = np.asarray(frame)
        if arr.dtype != np.uint8:
            arr = np.clip(arr, 0, 255).astype(np.uint8)
        if arr.ndim == 2:
            arr = np.stack([arr] * 3, axis=-1)
        elif arr.ndim == 3 and arr.shape[2] >= 3:
            arr = arr[:, :, :3]
        else:
            raise FaceError(f"不支持的帧形状：{arr.shape}")
        return np.ascontiguousarray(arr)
    except FaceError:
        raise
    except Exception as e:
        raise FaceError(f"帧解码失败：{type(e).__name__}: {e}")


def detect_faces(rgb, detector=None):
    """检测人脸框 [(x, y, w, h), ...]，按面积从大到小排序；detector 可注入。"""
    if detector is None:
        import eyes as eyes_mod
        det = eyes_mod.default_face_detector
    else:
        det = detector
    try:
        boxes = det(rgb) or []
    except FaceError:
        raise
    except Exception as e:
        raise FaceUnavailable(f"人脸检测失败：{type(e).__name__}: {e}")
    out = []
    for b in boxes:
        try:
            x, y, w, h = (int(v) for v in b[:4])
        except Exception:
            continue
        if w > 0 and h > 0:
            out.append((x, y, w, h))
    out.sort(key=lambda b: b[2] * b[3], reverse=True)
    return out


def crop_face(rgb, box, margin=CROP_MARGIN, size=FACE_SIZE):
    """按人脸框（外扩 margin）裁剪并缩放到 size x size RGB。"""
    h, w = rgb.shape[:2]
    x, y, bw, bh = box
    mx = int(round(bw * margin))
    my = int(round(bh * margin))
    x0 = max(0, x - mx)
    y0 = max(0, y - my)
    x1 = min(w, x + bw + mx)
    y1 = min(h, y + bh + my)
    if x1 - x0 < 2 or y1 - y0 < 2:
        raise FaceError("人脸框超出画面")
    crop = rgb[y0:y1, x0:x1]
    try:
        from PIL import Image
        img = Image.fromarray(crop).resize((int(size), int(size)), Image.BILINEAR)
        return np.asarray(img, dtype=np.uint8)
    except Exception as e:
        raise FaceError(f"人脸裁剪失败：{type(e).__name__}: {e}")


# ============================================================
# 3) 特征提取器：SFace ONNX（onnxruntime）
# ============================================================
def _l2_normalize(vec):
    v = np.asarray(vec, dtype=np.float32).reshape(-1)
    n = float(np.linalg.norm(v))
    if n <= 1e-8:
        return v
    return v / n


class SFaceEmbedder:
    """SFace ONNX 特征提取（112x112 RGB → 128 维 L2 归一化特征）。
    首次调用才加载 onnxruntime/模型；模型文件缺失时自动下载一次（可关 download=False）。"""

    name = "sface-onnx"

    def __init__(self, path=None, download=True):
        self.path = path
        self.download = bool(download)
        self._sess = None
        self._in_name = None
        self._out_name = None
        self._lock = threading.Lock()

    def _model_file(self):
        return self.path or onnx_model_path()

    def ensure(self):
        """加载 ONNX 会话；缺 onnxruntime 或模型文件（且下载失败）抛 FaceUnavailable。"""
        if self._sess is not None:
            return self._sess
        with self._lock:
            if self._sess is not None:
                return self._sess
            try:
                import onnxruntime as ort
            except Exception as e:
                raise FaceUnavailable(f"onnxruntime 未安装或加载失败：{type(e).__name__}")
            path = self._model_file()
            if not os.path.isfile(path):
                if not self.download:
                    raise FaceUnavailable(f"SFace 模型缺失：{path}")
                _download_file(SFACE_URL, path)
            try:
                so = ort.SessionOptions()
                so.log_severity_level = 3   # 只报错：屏蔽 SFace 导出的 graph 优化告警刷屏
                sess = ort.InferenceSession(path, sess_options=so,
                                            providers=["CPUExecutionProvider"])
                ins = sess.get_inputs()
                outs = sess.get_outputs()
                self._in_name = ins[0].name
                self._out_name = outs[0].name
                self._sess = sess
            except Exception as e:
                raise FaceUnavailable(f"SFace 模型加载失败：{type(e).__name__}: {e}")
        return self._sess

    def embed(self, face_rgb):
        """112x112 RGB → L2 归一化 128 维特征。"""
        sess = self.ensure()
        img = np.asarray(face_rgb, dtype=np.uint8)
        if img.ndim != 3 or img.shape[2] < 3:
            raise FaceError(f"特征输入不是 RGB 图像：{img.shape}")
        img = img[:, :, :3]
        if img.shape[0] != FACE_SIZE or img.shape[1] != FACE_SIZE:
            from PIL import Image
            img = np.asarray(Image.fromarray(img).resize((FACE_SIZE, FACE_SIZE), Image.BILINEAR),
                             dtype=np.uint8)
        # OpenCV FaceRecognizerSF 同口径：blobFromImage(scale=1/128, swapRB=true) → RGB/128，NCHW
        blob = (img.astype(np.float32) / 128.0).transpose(2, 0, 1)[None, ...]
        try:
            out = sess.run([self._out_name], {self._in_name: blob})[0]
        except Exception as e:
            raise FaceError(f"SFace 推理失败：{type(e).__name__}: {e}")
        vec = np.asarray(out, dtype=np.float32).reshape(-1)
        if vec.size < EMBED_DIM:
            raise FaceError(f"SFace 输出维度异常：{vec.size}")
        return _l2_normalize(vec[:EMBED_DIM])


def _download_file(url, dst, timeout=ONNX_DOWNLOAD_TIMEOUT):
    """下载 ONNX 模型到 dst（临时文件 + 原子替换）；失败抛 FaceUnavailable。"""
    import urllib.request
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    tmp = dst + ".part"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "freefall-bridge/face-id"})
        with urllib.request.urlopen(req, timeout=timeout) as r, open(tmp, "wb") as f:
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
        size = os.path.getsize(tmp)
        if size < 1_000_000:
            raise FaceUnavailable(f"SFace 模型下载不完整（{size} 字节）")
        os.replace(tmp, dst)
    except FaceUnavailable:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    except Exception as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise FaceUnavailable(f"SFace 模型缺失且下载失败：{type(e).__name__}: {e}")


# ============================================================
# 4) 模型存取 / 注册 / 识别
# ============================================================
def _load_npz(path):
    if not os.path.isfile(path):
        raise FaceUnavailable(f"未注册人脸：{path}（先运行 python eyes.py enroll-face）")
    try:
        with np.load(path, allow_pickle=False) as z:
            embs = np.asarray(z["embs"], dtype=np.float32)
            if embs.ndim == 1:
                embs = embs.reshape(1, -1)
            who = str(z["who"]) if "who" in z else "owner"
            thr = float(z["threshold"]) if "threshold" in z else DEFAULT_THRESHOLD
            updated = str(z["updated"]) if "updated" in z else ""
        return {"embs": embs, "who": who, "threshold": thr, "updated": updated}
    except FaceUnavailable:
        raise
    except Exception as e:
        raise FaceUnavailable(f"人脸模型损坏：{type(e).__name__}: {e}")


def _save_npz(path, embs, who, threshold):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    if os.path.isfile(path):
        try:
            bak = os.path.join(os.path.dirname(path) or ".", BACKUP_NAME)
            import shutil
            shutil.copyfile(path, bak)
        except Exception:
            pass
    tmp = path + f".tmp.{os.getpid()}.npz"
    np.savez(tmp, embs=np.asarray(embs, dtype=np.float32), who=np.array(str(who)),
             threshold=np.array(float(threshold), dtype=np.float32),
             updated=np.array(time.strftime("%Y-%m-%d %H:%M:%S")))
    os.replace(tmp, path)


class FaceIdentifier:
    """人脸识别器：持有模型文件路径，可注入 embedder / detector / threshold（测试用）。"""

    def __init__(self, model_path=None, embedder=None, detector=None, threshold=None):
        self.model_path = model_path or default_model_path()
        self.embedder = embedder
        self.detector = detector
        self.threshold = threshold

    def _embedder(self):
        if self.embedder is None:
            self.embedder = SFaceEmbedder()
        return self.embedder

    def ready(self):
        """模型文件 + 特征提取依赖是否就绪（不触发下载；供 watcher 启动前判断）。"""
        if not os.path.isfile(self.model_path):
            return False
        if self.embedder is not None:
            return True
        return os.path.isfile(onnx_model_path())

    def embed_frame(self, frame):
        """一帧 → (L2 特征 或 None, 最大人脸框 或 None)。没人脸返回 (None, None)。"""
        rgb = to_rgb(frame)
        boxes = detect_faces(rgb, detector=self.detector)
        if not boxes:
            return None, None
        face = crop_face(rgb, boxes[0])
        emb = _l2_normalize(self._embedder().embed(face))
        return emb, boxes[0]

    def identify(self, frame):
        """识别一帧 → (who, score)；who ∈ owner | stranger | unknown。
        模型未注册/依赖缺失抛 FaceUnavailable（供调用方降级）；没人脸返回 ("unknown", 0.0)。"""
        data = _load_npz(self.model_path)
        rgb = to_rgb(frame)
        boxes = detect_faces(rgb, detector=self.detector)
        if not boxes:
            return ("unknown", 0.0)
        face = crop_face(rgb, boxes[0])
        try:
            emb = _l2_normalize(self._embedder().embed(face))
        except FaceUnavailable:
            raise
        except FaceError as e:
            raise FaceUnavailable(f"特征提取失败：{e}")
        embs = data["embs"]
        if embs.size == 0 or embs.shape[1] != emb.size:
            raise FaceUnavailable(f"人脸模型维度不匹配（模型 {embs.shape} vs 特征 {emb.shape}）")
        sims = embs @ emb
        score = float(np.max(sims))
        thr = float(self.threshold if self.threshold is not None else data["threshold"])
        if score >= thr:
            who = data["who"] or "owner"
            return ("owner" if who in ("owner", "主人") else who, round(score, 4))
        return ("stranger", round(score, 4))


def enroll(who, frames, *, model_path=None, embedder=None, detector=None,
           threshold=None, margin=CROP_MARGIN):
    """录入人脸特征：frames 为 JPEG bytes / RGB ndarray 的可迭代（单帧也可直接传）。
    每帧检最大人脸 → 裁剪 → 特征；跳过没人脸的帧；一条特征都没有则抛 FaceError（不落盘）。
    返回 {"ok": True, "who", "n", "skipped", "path", "threshold"}。"""
    path = model_path or default_model_path()
    embd = embedder if embedder is not None else SFaceEmbedder()
    if isinstance(frames, (bytes, bytearray, memoryview, np.ndarray)):
        frames = [frames]
    embs = []
    skipped = 0
    for fr in list(frames or []):
        try:
            rgb = to_rgb(fr)
            boxes = detect_faces(rgb, detector=detector)
            if not boxes:
                skipped += 1
                continue
            face = crop_face(rgb, boxes[0], margin=margin)
            embs.append(_l2_normalize(embd.embed(face)))
        except FaceUnavailable:
            raise
        except FaceError:
            skipped += 1
        except Exception:
            skipped += 1
    if not embs:
        raise FaceError("没有检测到可用人脸（未写入）；请正对摄像头重试")
    mat = np.stack(embs, axis=0).astype(np.float32)[-MAX_ENROLL_EMBS:]
    thr = float(DEFAULT_THRESHOLD if threshold is None else threshold)
    _save_npz(path, mat, who or "owner", thr)
    return {"ok": True, "who": who or "owner", "n": int(mat.shape[0]),
            "skipped": int(skipped), "path": path, "threshold": thr}


def identify(frame, *, model_path=None, embedder=None, detector=None, threshold=None):
    """模块级便捷入口：等价 FaceIdentifier(...).identify(frame)。"""
    return FaceIdentifier(model_path=model_path, embedder=embedder, detector=detector,
                          threshold=threshold).identify(frame)


def ready(model_path=None):
    """是否已注册且依赖就绪（不触发下载）。"""
    return FaceIdentifier(model_path=model_path).ready()


def model_info(model_path=None):
    """模型状态摘要（供横幅/CLI/降级日志）。"""
    p = model_path or default_model_path()
    op = onnx_model_path()
    info = {"exists": False, "path": p, "who": "", "count": 0, "threshold": DEFAULT_THRESHOLD,
            "updated": "", "onnx": os.path.isfile(op), "onnx_path": op,
            "ready": False, "reason": ""}
    if not os.path.isfile(p):
        info["reason"] = "未注册人脸（python eyes.py enroll-face）"
        return info
    try:
        data = _load_npz(p)
        info.update({"exists": True, "who": data["who"], "count": int(data["embs"].shape[0]),
                     "threshold": round(float(data["threshold"]), 4), "updated": data["updated"]})
    except FaceUnavailable as e:
        info["reason"] = str(e)
        return info
    if not info["onnx"]:
        info["reason"] = f"SFace 模型缺失：{op}"
        return info
    info["ready"] = True
    return info


# ============================================================
# 5) CLI：enroll-face（采集 + 注册）/ info
# ============================================================
def enroll_cli(who="owner", frames_n=5, camera_index=0, camera=None, detector=None,
               interval=0.4, timeout=30.0, embedder=None, model_path=None,
               threshold=None, on_progress=None):
    """从摄像头采集 frames_n 张有人脸的帧并注册（auto 模式，无需按键）。
    返回 {"ok", "who", "n", "skipped", "path", "threshold", "captured", "reason"}，不抛异常。"""
    say = on_progress or (lambda s: print(s, flush=True))
    frames_n = max(1, int(frames_n))
    cap_n = max(frames_n, 3)
    captured = []
    cam = camera
    t0 = time.time()
    say(f"[身份] 录入{who}人脸：请正对摄像头，需采集 {frames_n} 张（有脸自动抓拍，Ctrl+C 取消）")
    try:
        while len(captured) < frames_n:
            if timeout and (time.time() - t0) > float(timeout):
                break
            try:
                if cam is None:
                    import eyes as eyes_mod
                    cam = eyes_mod.make_camera(int(camera_index))
                jpg = cam.grab_jpeg()
            except Exception as e:
                return {"ok": False, "who": who, "n": 0, "captured": 0,
                        "reason": f"摄像头不可用：{e}"}
            try:
                rgb = to_rgb(jpg)
                boxes = detect_faces(rgb, detector=detector)
            except Exception:
                boxes = []
            if boxes:
                captured.append(jpg)
                say(f"[身份] 已采集 {len(captured)}/{frames_n} 张（人脸框 {boxes[0][2]}x{boxes[0][3]}）")
            time.sleep(max(0.05, float(interval)))
    except KeyboardInterrupt:
        say("[身份] 已取消录入")
        return {"ok": False, "who": who, "n": 0, "captured": len(captured), "reason": "用户取消"}
    if not captured:
        return {"ok": False, "who": who, "n": 0, "captured": 0,
                "reason": f"{float(timeout):.0f}s 内未检测到人脸"}
    try:
        res = enroll(who, captured[:cap_n], model_path=model_path, embedder=embedder,
                     detector=detector, threshold=threshold)
    except Exception as e:
        return {"ok": False, "who": who, "n": 0, "captured": len(captured),
                "reason": f"{type(e).__name__}: {e}"}
    res.update({"captured": len(captured)})
    say(f"[身份] 录入成功：{res['who']} {res['n']} 条特征 → {res['path']}（阈值 {res['threshold']}）")
    return res


def main(argv=None):
    import argparse
    import json
    ap = argparse.ArgumentParser(description="本地人脸身份（SFace ONNX）：注册 / 查看状态")
    sub = ap.add_subparsers(dest="cmd")
    pi = sub.add_parser("info")
    pi.add_argument("--json", action="store_true")
    pe = sub.add_parser("enroll")
    pe.add_argument("--who", default="owner")
    pe.add_argument("--frames", type=int, default=5)
    pe.add_argument("--camera", type=int, default=0)
    pe.add_argument("--interval", type=float, default=0.4)
    pe.add_argument("--timeout", type=float, default=30.0)
    pe.add_argument("--threshold", type=float, default=None)
    pe.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "info" or args.cmd is None:
        info = model_info()
        if getattr(args, "json", False):
            print(json.dumps(info, ensure_ascii=False, indent=2))
        else:
            if info["ready"]:
                print(f"[身份] 已注册：{info['who']} {info['count']} 条特征（阈值 {info['threshold']}）"
                      f" · SFace 模型就绪 · {info['path']}", flush=True)
            else:
                print(f"[身份] 未就绪：{info['reason']} · {info['path']}", flush=True)
        return 0 if info["ready"] else 1
    if args.cmd == "enroll":
        res = enroll_cli(who=args.who, frames_n=args.frames, camera_index=args.camera,
                         interval=args.interval, timeout=args.timeout, threshold=args.threshold,
                         on_progress=(None if not args.json else (lambda s: None)))
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
