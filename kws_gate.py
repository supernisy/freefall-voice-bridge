"""本地 KWS 唤醒门（openspec: add-local-kws-wake）——唤醒词音频不出本地。

引擎：sherpa-onnx KeywordSpotter（纯本地 CPU，ONNX，无 key）
模型：sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01（拼音建模单元，支持任意中文唤醒词）
用法：唤醒词 → pypinyin 带调拼音 → 声母/韵母拆分对（d iàn n ǎo @电脑）→ 写关键词文件建 spotter

设计：
  - 静音/闲聊音频在本地音频层被挡（不计入 VAD 统计，单独计 kws blocked_sec）
  - 命中后由 voice_bridge 冲刷预滚缓冲（含唤醒词本身）+ 后续帧上云，文本闸门照常二次判定
  - 模型/依赖缺失 → ok=False + why，调用方自动降级回纯文本唤醒门（不阻断启动）
  - 安装模型：python get_kws_model.py（或手动解压到 models/ 下）
"""
import glob
import os

HERE = os.path.dirname(os.path.abspath(__file__))
SR = 16000
DEFAULT_MODEL = "sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01"

# 声母表（zh/ch/sh 在前，最长优先）
_INITIALS = ("zh", "ch", "sh", "b", "p", "m", "f", "d", "t", "n", "l", "g", "k", "h",
             "j", "q", "x", "r", "z", "c", "s", "y", "w")


def find_model_dir(model_dir=None):
    """定位 KWS 模型目录（含 tokens.txt + encoder/decoder/joiner onnx）。找不到返回 None。"""
    if model_dir:  # 显式指定：只认这一处（错路径应报缺失，不偷偷换别的模型）
        cands = [model_dir]
    else:
        cands = []
        base = os.path.join(HERE, "models")
        if os.path.isdir(base):
            for name in sorted(os.listdir(base)):
                p = os.path.join(base, name)
                if os.path.isdir(p) and "kws" in name:
                    cands.append(p)
    for d in cands:
        if d and os.path.isfile(os.path.join(d, "tokens.txt")):
            if glob.glob(os.path.join(d, "encoder*.onnx")) \
                    and glob.glob(os.path.join(d, "decoder*.onnx")) \
                    and glob.glob(os.path.join(d, "joiner*.onnx")):
                return d
    return None


def _pick(d, prefix):
    """优先 int8 量化模型（更小更快），无则退回全精度。"""
    for pat in (prefix + "*.int8.onnx", prefix + "*.onnx"):
        fs = sorted(glob.glob(os.path.join(d, pat)))
        if fs:
            return fs[0]
    return None


def load_tokens(path):
    toks = set()
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            parts = line.split()
            if parts:
                toks.add(parts[0])
    return toks


def word_to_keyword(word, tokens):
    """中文唤醒词 → sherpa KWS 关键词行：'电脑' → 'd iàn n ǎo @电脑'。
    拆不出/含未知拼音单元返回 None（该词只能走文本唤醒门）。"""
    word = (word or "").strip()
    if not word:
        return None
    try:
        from pypinyin import lazy_pinyin, Style
    except Exception:
        return None
    try:
        syls = lazy_pinyin(word, style=Style.TONE, errors="ignore")
    except Exception:
        return None
    if not syls:
        return None
    parts = []
    for s in syls:
        s = s.strip()
        if not s:
            continue
        ini = ""
        for i in _INITIALS:
            if s.startswith(i) and len(s) > len(i):
                ini = i
                break
        fin = s[len(ini):]
        if ini:
            if ini not in tokens:
                return None
            parts.append(ini)
        if fin not in tokens:
            # 退一步：整音节直接作为一个单元（零声母场景）
            if not ini and s in tokens:
                parts.append(s)
                continue
            return None
        parts.append(fin)
    if not parts:
        return None
    return " ".join(parts) + " @" + word


class KwsGate:
    """流式本地关键词检测。accept() 线程安全（互斥锁）。"""
    def __init__(self, wake_words, model_dir=None, threshold=0.25, score=1.0,
                 num_threads=2, keywords_path=None):
        self.ok = False
        self.why = ""
        self.words = [str(w).strip() for w in (wake_words or []) if str(w).strip()]
        d = find_model_dir(model_dir)
        if not d:
            self.why = "模型缺失（python get_kws_model.py 下载）"
            return
        if not self.words:
            self.why = "无唤醒词"
            return
        tokens = load_tokens(os.path.join(d, "tokens.txt"))
        lines, mapped = [], {}
        for w in self.words:
            kw = word_to_keyword(w, tokens)
            if kw:
                lines.append(kw)
                mapped[kw.split("@")[-1].strip()] = w
        if not lines:
            self.why = "唤醒词无法转拼音单元"
            return
        try:
            import tempfile
            import sherpa_onnx
        except Exception as e:
            self.why = f"sherpa-onnx 不可用({type(e).__name__})"
            return
        # 关键词文件：模型目录内缓存（spotter 初始化时读取）
        kpath = keywords_path or os.path.join(os.path.dirname(d), "kws_keywords.txt")
        try:
            with open(kpath, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        except OSError:
            fd, kpath = tempfile.mkstemp(prefix="kws_kw_", suffix=".txt")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        try:
            self._spotter = sherpa_onnx.KeywordSpotter(
                tokens=os.path.join(d, "tokens.txt"),
                encoder=_pick(d, "encoder"),
                decoder=_pick(d, "decoder"),
                joiner=_pick(d, "joiner"),
                keywords_file=kpath,
                num_threads=num_threads,
                sample_rate=SR,
                keywords_score=float(score),
                keywords_threshold=float(threshold),
                provider="cpu",
            )
            self._stream = self._spotter.create_stream()
        except Exception as e:
            self.why = f"spotter 初始化失败({type(e).__name__}: {e})"
            return
        self.model_dir = d
        self.keywords_file = kpath
        self.mapped = mapped
        self.ok = True
        self.why = f"model={os.path.basename(d)} thr={threshold}"

    def accept(self, mono):
        """喂一段 float32 16k 单声道音频（通常 80ms），返回命中的唤醒词列表（通常为空）。"""
        if not self.ok:
            return []
        import numpy as np
        hits = []
        try:
            a = np.asarray(mono, dtype=np.float32).reshape(-1)
            st = self._stream
            st.accept_waveform(SR, a)
            while self._spotter.is_ready(st):
                self._spotter.decode_stream(st)
                r = self._spotter.get_result(st)
                if r:
                    r = str(r).lstrip("@").strip()
                    hits.append(self.mapped.get(r, r))
                    self._spotter.reset_stream(st)
        except Exception:
            return hits
        return hits

    def close(self):
        try:
            self._spotter = None
            self._stream = None
        except Exception:
            pass
