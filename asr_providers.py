"""输入层 ASR 通道细分（openspec: split-input-layer）——「耳朵」可换、可本地、可接新 AI。

原来音频层（实时 WS 连接 / session.update / 事件字段解析）和语音桥主循环焊死在一起。
本模块把「音频 → 转写事件流」抽成统一契约 AsrChannel，语音桥（闸门/刹车/记忆/执行器）只认事件：

    class AsrChannel:
        name: str
        capabilities: frozenset
        async def open(self)           # 连接 / 加载模型（握手），失败抛异常
        async def send(self, pcm)      # 送入一段 PCM（16k s16le mono bytes）
        async def commit(self)         # 结束当前音频段（云端=commit；本地=立即收句）
        async def recv(self, timeout=None) -> dict   # 归一化事件；超时抛 asyncio.TimeoutError
        async def close(self)

归一化事件（与具体 provider 无关）：
    {"type": "delta", "text": 累积全句}      # 流式滚字用；text 为从本句开头到当前的累积文本
    {"type": "completed", "text": 整句}      # 本句说完（本地/云端都可能先 delta 后 completed）
    {"type": "speech_started"}               # 新句开始（重置句状态）
    {"type": "speech_stopped"}               # 说完（进入静默判定）
    {"type": "other", "raw": {...}}          # 其他事件（忽略）

内置 provider：
  - dashscope：Token Plan 实时 WS（默认 qwen-audio-3.0-realtime-plus + fun-asr，云端流式）
  - local：sherpa-onnx SenseVoice-Small 离线本地（纯 CPU、无 key；增量复解做流式滚字，VAD 释放后收句）
新增 provider：继承 AsrChannel 并 @register，在 voice_bridge 里通过 --asr / bridge.toml 切换。
"""
import asyncio
import base64
import glob
import importlib.util
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
SR = 16000
CHUNK = 1280  # 80ms

DEFAULT_REALTIME_MODEL = "qwen-audio-3.0-realtime-plus"
DEFAULT_STT_MODEL = "fun-asr"
REALTIME_URL = "wss://token-plan.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime?model={model}"

# ---- 本地 SenseVoice 模型定位（与 DSH 语音共用本机已有模型文件）----
SENSEVOICE_MIN_ONNX = ("model.int8.onnx", "model.onnx")


def _resolve_sensevoice_path(p):
    """把候选路径解析成 (onnx, tokens)；不可用返回 None。p 可为目录或 .onnx 文件。"""
    if not p:
        return None
    p = os.path.expanduser(os.path.expandvars(str(p)))
    if os.path.isdir(p):
        for name in SENSEVOICE_MIN_ONNX:
            cand = os.path.join(p, name)
            tk = os.path.join(p, "tokens.txt")
            if os.path.isfile(cand) and os.path.isfile(tk):
                return cand, tk
        onnxs = sorted(glob.glob(os.path.join(p, "*.onnx")))
        tk = os.path.join(p, "tokens.txt")
        if onnxs and os.path.isfile(tk):
            return onnxs[0], tk
        return None
    if os.path.isfile(p):
        tk = os.path.join(os.path.dirname(p), "tokens.txt")
        if os.path.isfile(tk):
            return p, tk
    return None


def find_sensevoice_model(model_path=None):
    """定位本地 SenseVoice 模型。返回 (onnx_path, tokens_path) 或 (None, 原因)。
    显式 model_path 只认该路径（错路径明确报不可用，不偷偷换模型）。"""
    if model_path:
        r = _resolve_sensevoice_path(model_path)
        if r:
            return r
        return None, f"显式模型路径不可用: {model_path}（需 .onnx 与同目录 tokens.txt）"
    cands = []
    envp = os.environ.get("FREEFALL_SENSEVOICE_MODEL")
    if envp:
        cands.append(envp)
    cands.append(os.path.join(HERE, "models", "sensevoice"))
    cands.append(os.path.expanduser("~/.dsh/voice/sensevoice"))
    for p in cands:
        r = _resolve_sensevoice_path(p)
        if r:
            return r
    return None, ("未找到 SenseVoice 模型（用 --asr-model 指定，或放到 models/sensevoice/，"
                  "或确认 ~/.dsh/voice/sensevoice 存在；依赖 pip install sherpa-onnx）")


class AsrChannel:
    """ASR 通道契约基类。"""
    name = "base"
    capabilities = frozenset()

    def available(self):
        """(ok, why)：启动前可用性检查（模型/依赖是否就绪）。"""
        return True, ""

    def describe(self):
        return self.name

    async def open(self):
        raise NotImplementedError

    async def send(self, pcm):
        raise NotImplementedError

    async def commit(self):
        pass

    async def recv(self, timeout=None):
        raise NotImplementedError

    async def close(self):
        pass


CHANNELS = {}


def register(cls):
    CHANNELS[cls.name] = cls
    return cls


def available():
    return sorted(CHANNELS)


def get_channel_class(name):
    key = str(name or "").strip().lower()
    cls = CHANNELS.get(key)
    if cls is None:
        raise ValueError("未知 ASR 通道 '%s'（可用: %s）" % (name, ", ".join(available())))
    return cls


def create(name, **kw):
    return get_channel_class(name)(**kw)


# ============================================================
# 1) dashscope：Token Plan 实时 WS（原 voice_bridge 内联逻辑抽到这里）
# ============================================================
def parse_dashscope_event(ev):
    """DashScope 实时转写事件 → 归一化事件（纯函数，便于单测/换协议适配）。
    delta：`text` 已稳定前缀 + `stash` 最新增量段，两者拼接才是累积全句。"""
    t = ev.get("type", "") if isinstance(ev, dict) else ""
    if "input_audio_transcription.delta" in t:
        d_text = ev.get("text") or ""
        d_stash = ev.get("stash") or ""
        if d_text and d_stash and d_text not in d_stash:
            d = d_text + d_stash
        else:
            d = d_stash or d_text
        return {"type": "delta", "text": d}
    if "input_audio_transcription.completed" in t:
        return {"type": "completed", "text": ev.get("transcript") or ev.get("text") or ""}
    if t == "input_audio_buffer.speech_started":
        return {"type": "speech_started"}
    if t == "input_audio_buffer.speech_stopped":
        return {"type": "speech_stopped"}
    return {"type": "other", "raw": ev}


@register
class DashScopeRealtimeChannel(AsrChannel):
    name = "dashscope"
    capabilities = frozenset({"streaming", "cloud", "server_vad", "streaming_partials"})

    def __init__(self, key=None, realtime_model=None, stt_model=None, vad_silence_ms=700):
        self.key = key if key is not None else os.environ.get("TOKEN_PLAN_API_KEY", "")
        self.realtime_model = (realtime_model or DEFAULT_REALTIME_MODEL).strip()
        self.stt_model = (stt_model or DEFAULT_STT_MODEL).strip()
        self.vad_silence_ms = int(vad_silence_ms)
        self.url = REALTIME_URL.format(model=self.realtime_model)
        self._ws = None

    def describe(self):
        return f"云端实时 WS（{self.realtime_model} + {self.stt_model}）"

    def session_update(self):
        return {
            "type": "session.update",
            "session": {
                "modalities": ["text"],
                "input_audio_format": "pcm16",
                "input_audio_transcription": {"model": self.stt_model},
                "turn_detection": {"type": "server_vad", "silence_duration_ms": self.vad_silence_ms},
                "instructions": "Transcribe what the user says faithfully in its original language.",
            },
        }

    async def open(self):
        import websockets
        self._ws = await websockets.connect(
            self.url, additional_headers={"Authorization": f"Bearer {self.key}"},
            open_timeout=15, ping_interval=None, max_size=2**22)
        await self._ws.send(json.dumps(self.session_update()))
        return json.loads(await asyncio.wait_for(self._ws.recv(), 10))

    async def send(self, pcm):
        if self._ws is None or not pcm:
            return
        for i in range(0, len(pcm), CHUNK):
            await self._ws.send(json.dumps({
                "type": "input_audio_buffer.append",
                "audio": base64.b64encode(pcm[i:i + CHUNK]).decode(),
            }))

    async def commit(self):
        if self._ws is not None:
            await self._ws.send(json.dumps({"type": "input_audio_buffer.commit"}))

    async def recv(self, timeout=None):
        if self._ws is None:
            raise ConnectionError("通道未打开")
        if timeout is None:
            raw = await self._ws.recv()
        else:
            raw = await asyncio.wait_for(self._ws.recv(), timeout)
        return parse_dashscope_event(json.loads(raw))

    async def close(self):
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass


# ============================================================
# 2) local：sherpa-onnx SenseVoice-Small 离线本地（无 key、CPU）
# ============================================================
@register
class LocalSenseVoiceChannel(AsrChannel):
    """本地离线转写通道：sherpa-onnx OfflineRecognizer (SenseVoice-Small int8)。

    音频进入内部队列 → 后台 worker 累积成句：
      - 说话期间每 partial_step 秒复解一次累积音频 → 推 delta（流式滚字 + 即时刹车看得见「停」）
      - 输入静默 silence_sec（VAD 释放后 mic_cb 停止推帧）→ 解码整句 → completed
      - commit()：立即收句（--wav 直喂路径用）
      - 单句最长 max_utt_sec 秒，超出先收后继续（--no-vad 连续流降级）
    """
    name = "local"
    capabilities = frozenset({"streaming", "local", "cpu", "auto_vad", "streaming_partials"})

    def __init__(self, model_path=None, num_threads=2, silence_sec=0.2,
                 partial_step_sec=0.5, min_speech_sec=0.15, max_utt_sec=12.0, language="auto"):
        self._model_arg = model_path
        self.num_threads = int(num_threads)
        self.silence_sec = float(silence_sec)
        self.partial_step = float(partial_step_sec)
        self.min_samples = max(1, int(SR * float(min_speech_sec)))
        self.max_samples = max(self.min_samples, int(SR * float(max_utt_sec)))
        self.language = language
        self._rec = None
        self._inbox = None
        self._events = None
        self._worker_task = None
        self.why = ""

    def available(self):
        if importlib.util.find_spec("sherpa_onnx") is None:
            return False, "sherpa_onnx 未安装（pip install sherpa-onnx）"
        m, t = find_sensevoice_model(self._model_arg)
        if not m:
            return False, t
        self._onnx, self._tokens = m, t
        return True, m

    def describe(self):
        return (f"本地 SenseVoice-Small int8（离线·CPU·无 key；"
                f"模型={os.path.basename(getattr(self, '_onnx', '')) or '?'}）")

    def _load_recognizer(self):
        import sherpa_onnx
        return sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=self._onnx, tokens=self._tokens, num_threads=self.num_threads,
            use_itn=True, language=self.language)

    def _decode_sync(self, samples):
        import numpy as np
        if self._rec is None:
            return ""
        s = self._rec.create_stream()
        s.accept_waveform(SR, np.asarray(samples, dtype=np.float32))
        self._rec.decode_stream(s)
        return (s.result.text or "").strip()

    async def _decode(self, samples):
        try:
            return await asyncio.to_thread(self._decode_sync, samples)
        except Exception:
            return ""

    async def open(self):
        ok, why = self.available()
        if not ok:
            raise RuntimeError(why)
        self._rec = await asyncio.to_thread(self._load_recognizer)
        self._inbox = asyncio.Queue()
        self._events = asyncio.Queue()
        self._worker_task = asyncio.create_task(self._worker())
        return {"type": "local_ready", "model": self._onnx}

    async def send(self, pcm):
        if self._inbox is not None and pcm:
            self._inbox.put_nowait(pcm)

    async def commit(self):
        if self._inbox is not None:
            self._inbox.put_nowait(None)  # 立即收句哨兵

    async def recv(self, timeout=None):
        if self._events is None:
            raise ConnectionError("通道未打开")
        if timeout is None:
            return await self._events.get()
        return await asyncio.wait_for(self._events.get(), timeout)

    async def close(self):
        task, self._worker_task = self._worker_task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._rec = None
        self._inbox = None
        self._events = None

    async def _emit_final(self, utt):
        text = await self._decode(utt)
        if text:
            await self._events.put({"type": "delta", "text": text})
        await self._events.put({"type": "speech_stopped"})
        await self._events.put({"type": "completed", "text": text})

    async def _worker(self):
        import numpy as np
        partial_step_samples = max(1, int(SR * self.partial_step))
        utt = np.zeros(0, dtype=np.float32)
        last_partial = 0
        try:
            while True:
                item = None
                if not self._inbox.empty():
                    item = self._inbox.get_nowait()
                else:
                    try:
                        item = await asyncio.wait_for(self._inbox.get(), timeout=self.silence_sec)
                    except asyncio.TimeoutError:
                        if len(utt) >= self.min_samples:
                            await self._emit_final(utt)
                        utt = np.zeros(0, dtype=np.float32)
                        last_partial = 0
                        continue
                if item is None:  # commit：立即收句
                    if len(utt) >= self.min_samples:
                        await self._emit_final(utt)
                    utt = np.zeros(0, dtype=np.float32)
                    last_partial = 0
                    continue
                a = np.frombuffer(item, dtype="<i2").astype(np.float32) / 32768.0
                if len(utt) == 0:
                    await self._events.put({"type": "speech_started"})
                utt = np.concatenate([utt, a]) if len(utt) else a.astype(np.float32)
                if len(utt) > self.max_samples:  # 连续流兜底：先收句再继续
                    await self._emit_final(utt[:self.max_samples])
                    utt = np.zeros(0, dtype=np.float32)
                    last_partial = 0
                    continue
                if len(utt) >= self.min_samples and len(utt) - last_partial >= partial_step_samples:
                    text = await self._decode(utt)
                    if text:
                        await self._events.put({"type": "delta", "text": text})
                    last_partial = len(utt)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            await self._events.put({"type": "error", "msg": f"{type(e).__name__}: {e}"})
