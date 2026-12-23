"""原生实时语音对话（add-realtime-chat，v0.28.0）：qwen-audio-3.0-realtime-plus 端到端语音会话。

和原来「ASR 转文字 → planner 慢思考 → TTS 念稿」的问答式链路不同，这里直接开一条
WebSocket 实时会话，把麦克风 16k PCM 持续推给模型，模型自己维护多轮上下文并直接吐
24k 语音（+ 文本转写）回来播放，可以一句接一句连续聊、不用每句喊唤醒词。

模块分层：
  - parse_chat_event(ev)：把服务端事件压成统一小 dict（user_text / assistant_delta /
    audio_delta / response_started / response_done / function_call / error ...）——纯函数可单测；
  - RealtimeChat：WS 客户端（session.update / 推音频 / 收事件 / 回传 function 结果）；
    connector 可注入，离线测试不联网；
  - EchoGate：半双工防自回声门——模型回答中 / 扬声器还在播 / 尾音未散的窗口里，
    不把麦克风音频推给模型，避免电脑自己的声音从喇叭回到麦克风被当成「主人在说话」而自循环；
    on_interrupted() 让打断后立刻放行，不再等尾音；
  - PcmSpeaker：24kHz int16 PCM 流式播放（独立线程 + 60ms 分块写；write 可注入；
    on_ref(arr, rate) 在每块播前回调，把播放参考信号喂给本地 AEC）；
  - RealtimeChatHost：把上面拼起来——喂麦、收事件、打印 [你]/[电脑]、播放、function call；
    传入 aec（echo_cancel.BargeInAec）时，扬声器忙的窗口内麦克风帧改送本地 AEC 不上云，
    命中双讲 → 停播 + cancel_response() 取消这轮回答（--chat-aec，v0.29.0 全双工打断）；
    传入 on_task_async 时（--chat-tasks async，v0.32.0 对话与动手一条流）：desktop_task 立刻回
    function_call_output（status=started）并后台跑任务，post_task_event 入队的 [任务进展]/[任务完成]
    由 pump 循环在模型空闲时用 conversation.item.create + response.create 让它口语播报；
    任务进行中 AEC 打断 → on_cancel_task 回调（取消任务）且不再播报该任务后续事件；
  - DESKTOP_TOOL：desktop_task 工具定义——聊天中主人要操作电脑时，模型调它把原话交给
    现有电脑座舱任务链路（planner/执行器/记忆），结果回给模型由模型口语播报。

纯标准库（numpy/sounddevice/websockets 在真正用到时才 import），不落盘、不写记忆。
"""
import asyncio
import base64
import json
import os
import queue
import threading
import time

DEFAULT_MODEL = "qwen-audio-3.0-realtime-plus"
DEFAULT_URL_TMPL = "wss://token-plan.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime?model={model}"
DEFAULT_VOICE = "longanqian"
DEFAULT_STT_MODEL = "fun-asr"
KEY_ENV = "TOKEN_PLAN_API_KEY"
RATE_IN = 16000          # 麦克风输入 PCM16 16k 单声道
RATE_OUT = 24000         # 模型语音输出 PCM16 24k 单声道
DEFAULT_SILENCE_MS = 600
DEFAULT_TAIL_SEC = 0.25  # 播完后再静默这么久才恢复推麦（尾巴残响）
DEFAULT_VAD = "server_vad"
CHUNK_BYTES = 3200       # 100ms @16k PCM16（官方推荐分片）

DEFAULT_INSTRUCTIONS = (
    "你是这台 Windows 电脑的语音管家，正在和主人通过麦克风连续语音聊天。\n"
    "规则：\n"
    "1) 用简短、自然、口语化的中文回答，一般 1~2 句；不要列步骤、不要念路径或耗时数字，不要 markdown。\n"
    "2) 主人要你操作电脑（打开/关闭应用、截图、桌面点击等）时，调用 desktop_task 工具，"
    "把主人原话作为 task 传入；拿到结果后用一句口语告诉主人结果。闲聊与一般问答不要调用工具。\n"
    "3) 这是多轮对话，结合上文理解「它」「那个」「再大一点」这类指代。\n"
    "4) 不确定的事如实说，不要编造做了没做的事。\n"
    "5) 任务由后台异步执行时，你会先收到「收到，我开始做了」的提示；之后系统会发来以"
    "「[任务进展]」「[任务完成]」「[任务失败]」开头的消息，收到后用一句口语自然告诉主人进展或结果，"
    "不要重复念前缀，也不要假装是你亲手做的。"
)

DESKTOP_TOOL = {
    "type": "function",
    "name": "desktop_task",
    "description": ("把一句电脑操作任务（打开/关闭应用、截图、查资料并操作电脑桌面等）交给"
                    "这台电脑的座舱任务链路去规划执行并返回结果摘要。仅当主人明确要你操作电脑时调用；"
                    "闲聊、知识问答不要调用。"),
    "parameters": {
        "type": "object",
        "properties": {
            "task": {"type": "string", "description": "主人要求电脑做的事，尽量保留原话"},
        },
        "required": ["task"],
    },
}


class RealtimeChatError(RuntimeError):
    """实时对话会话异常（缺 key / 握手失败 / 连接已关闭）。"""


def parse_chat_event(ev):
    """服务端事件 → 统一小 dict。纯函数、不抛异常、不联网（离线单测直接喂 dict）。"""
    if not isinstance(ev, dict):
        return {"type": "other", "raw_type": ""}
    t = str(ev.get("type") or "")
    if t in ("session.created", "session.updated"):
        return {"type": "session", "kind": t, "session": ev.get("session") or {}}
    if t == "input_audio_buffer.speech_started":
        return {"type": "speech_started"}
    if t == "input_audio_buffer.speech_stopped":
        return {"type": "speech_stopped"}
    if t == "conversation.item.input_audio_transcription.delta":
        return {"type": "user_delta", "text": str(ev.get("delta") or ev.get("text") or "")}
    if t == "conversation.item.input_audio_transcription.completed":
        return {"type": "user_text", "text": str(ev.get("transcript") or ev.get("text") or "")}
    if t == "response.created":
        return {"type": "response_started"}
    if t == "response.audio_transcript.delta":
        return {"type": "assistant_delta", "text": str(ev.get("delta") or "")}
    if t == "response.audio_transcript.done":
        return {"type": "assistant_text", "text": str(ev.get("transcript") or "")}
    if t == "response.audio.delta":
        try:
            raw = base64.b64decode(ev.get("delta") or "")
        except Exception:
            raw = b""
        return {"type": "audio_delta", "audio": raw}
    if t == "response.done":
        return {"type": "response_done"}
    if t == "response.function_call_arguments.done":
        return {"type": "function_call",
                "call_id": str(ev.get("call_id") or ""),
                "name": str(ev.get("name") or ""),
                "arguments": str(ev.get("arguments") or "{}")}
    if t == "response.output_item.done":
        item = ev.get("item") or {}
        if isinstance(item, dict) and item.get("type") == "function_call":
            fn = item.get("function") if isinstance(item.get("function"), dict) else {}
            return {"type": "function_call",
                    "call_id": str(item.get("call_id") or ev.get("call_id") or ""),
                    "name": str(item.get("name") or fn.get("name") or ""),
                    "arguments": str(item.get("arguments") or fn.get("arguments") or "{}")}
        return {"type": "other", "raw_type": t}
    if t == "error":
        err = ev.get("error")
        msg = err.get("message") if isinstance(err, dict) else str(err)
        return {"type": "error", "message": str(msg or err or "unknown error")[:400]}
    return {"type": "other", "raw_type": t}


def session_update_payload(*, model=None, voice=None, instructions=None, tools=None,
                           silence_ms=None, vad=None, max_history_turns=None,
                           stt_model=None):
    """构造 session.update 事件（独立纯函数便于单测/日志检查参数）。"""
    sess = {
        "modalities": ["text", "audio"],
        "voice": voice or DEFAULT_VOICE,
        "input_audio_format": "pcm16",
        "output_audio_format": "pcm16",
        "input_audio_transcription": {"model": stt_model or DEFAULT_STT_MODEL},
        "turn_detection": {
            "type": vad or DEFAULT_VAD,
            "silence_duration_ms": int(DEFAULT_SILENCE_MS if silence_ms is None else silence_ms),
        },
        "instructions": DEFAULT_INSTRUCTIONS if instructions is None else instructions,
    }
    if tools:
        sess["tools"] = list(tools)
    if max_history_turns:
        sess["max_history_turns"] = int(max_history_turns)
    return {"type": "session.update", "session": sess}


def describe_chat(model=None, voice=None):
    """对话模式一句话描述（横幅/日志用）。"""
    return f"{model or DEFAULT_MODEL} · 音色 {voice or DEFAULT_VOICE}（端到端语音进语音出）"


class RealtimeChat:
    """实时语音对话 WebSocket 客户端（connect / send_audio / recv / send_function_result / close）。"""

    def __init__(self, key=None, model=None, voice=None, url=None, instructions=None,
                 tools=None, silence_ms=None, vad=None, key_env=None,
                 max_history_turns=None, connector=None, timeout=10.0, stt_model=None):
        env_name = key_env or KEY_ENV
        self.key = key if key is not None else os.environ.get(env_name, "")
        self.model = (str(model or DEFAULT_MODEL)).strip()
        self.voice = (str(voice or DEFAULT_VOICE)).strip()
        self.url = url or DEFAULT_URL_TMPL.format(model=self.model)
        self.instructions = instructions
        self.tools = list(tools) if tools else None
        self.silence_ms = DEFAULT_SILENCE_MS if silence_ms is None else int(silence_ms)
        self.vad = vad or DEFAULT_VAD
        self.stt_model = stt_model or DEFAULT_STT_MODEL
        self.max_history_turns = max_history_turns
        self.connector = connector   # 测试注入 async (url, key) -> ws
        self.timeout = float(timeout)
        self._ws = None

    def session_update(self):
        return session_update_payload(
            voice=self.voice, instructions=self.instructions, tools=self.tools,
            silence_ms=self.silence_ms, vad=self.vad,
            max_history_turns=self.max_history_turns, stt_model=self.stt_model)

    async def _connect_ws(self):
        if self.connector is not None:
            return await self.connector(self.url, self.key)
        import websockets
        return await websockets.connect(
            self.url, additional_headers={"Authorization": "Bearer " + self.key},
            open_timeout=self.timeout, ping_interval=None, max_size=2 ** 24)

    async def connect(self):
        if not self.key:
            raise RealtimeChatError("未设置 " + KEY_ENV)
        ws = await self._connect_ws()
        self._ws = ws
        try:
            await ws.send(json.dumps(self.session_update(), ensure_ascii=False))
            deadline = time.monotonic() + self.timeout
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise asyncio.TimeoutError("session.updated 超时")
                raw = await asyncio.wait_for(ws.recv(), timeout=left)
                if isinstance(raw, (bytes, bytearray)):
                    raw = raw.decode("utf-8", "replace")
                ev = json.loads(raw)
                t = ev.get("type", "")
                if t == "session.updated":
                    return ev
                if t == "error":
                    raise RealtimeChatError("握手被拒：" + str(ev.get("error", ev))[:300])
                # session.created 等其它事件继续等到 session.updated
        except Exception:
            try:
                await ws.close()
            except Exception:
                pass
            self._ws = None
            raise

    async def send_event(self, ev):
        if self._ws is None:
            raise RealtimeChatError("会话未连接")
        await self._ws.send(json.dumps(ev, ensure_ascii=False))

    async def send_audio(self, pcm16, chunk=CHUNK_BYTES):
        """推麦克风 PCM16@16k 单声道（按 100ms 分片 append）。"""
        if not pcm16:
            return
        for i in range(0, len(pcm16), chunk):
            await self.send_event({
                "type": "input_audio_buffer.append",
                "audio": base64.b64encode(pcm16[i:i + chunk]).decode(),
            })

    async def send_function_result(self, call_id, output, trigger_response=True):
        """把 desktop_task 结果回填到对话里，并让模型接着说（response.create）。"""
        await self.send_event({
            "type": "conversation.item.create",
            "item": {"type": "function_call_output", "call_id": call_id, "output": str(output)},
        })
        if trigger_response:
            await self.send_event({"type": "response.create"})

    async def send_user_text(self, text, trigger_response=True):
        """注入一条 role=user 的文本消息（任务进展/完成旁白），可选让模型接着说。"""
        await self.send_event({
            "type": "conversation.item.create",
            "item": {"type": "message", "role": "user",
                     "content": [{"type": "input_text", "text": str(text)}]},
        })
        if trigger_response:
            await self.send_event({"type": "response.create"})

    async def request_response(self):
        """让模型针对当前上下文说一轮（模型空闲时由 pump 循环发）。"""
        await self.send_event({"type": "response.create"})

    async def cancel_response(self):
        """打断（barge-in）：取消正在进行中的回答（服务端结束后回 response.done）。"""
        await self.send_event({"type": "response.cancel"})

    async def recv(self, timeout=None):
        if self._ws is None:
            raise RealtimeChatError("会话未连接")
        if timeout is None:
            raw = await self._ws.recv()
        else:
            raw = await asyncio.wait_for(self._ws.recv(), timeout=float(timeout))
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8", "replace")
        try:
            ev = json.loads(raw)
        except Exception:
            return {"type": "other", "raw_type": "bad_json"}
        return parse_chat_event(ev)

    async def close(self):
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass


class EchoGate:
    """半双工防自回声门：模型回答中 / 喇叭还在播 / 播后尾巴窗口 → 不推麦克风音频。

    allow_mic(busy, now) 返回 True 才允许把这一帧推给模型。纯逻辑可注入时间，离线单测。
    """

    def __init__(self, tail_sec=DEFAULT_TAIL_SEC):
        self.tail_sec = float(tail_sec)
        self.responding = False
        self.interrupted = False
        self._last_busy = -1e9

    def on_response_started(self):
        self.responding = True
        self.interrupted = False

    def on_response_done(self):
        self.responding = False
        self.interrupted = False

    def on_interrupted(self):
        """主人打断（AEC 判定）：立刻退出「电脑在说话」状态，不等尾巴，马上放行麦克风。"""
        self.responding = False
        self.interrupted = True
        self._last_busy = -1e9

    def allow_mic(self, busy=False, now=None):
        now = time.monotonic() if now is None else float(now)
        if self.interrupted:
            return True
        if self.responding or busy:
            self._last_busy = now
            return False
        return (now - self._last_busy) >= self.tail_sec


def _pcm16_to_float(data):
    import numpy as np
    return np.frombuffer(data, dtype="<i2").astype("float32") / 32768.0


class PcmSpeaker:
    """24kHz int16 单声道 PCM 流式播放：push(pcm) 入队，独立线程按 60ms 块写设备。

    write(arr, rate) 可注入（测试用假播放函数）；默认用 sounddevice OutputStream。
    busy()：还有块没写完（含队列里未播的）→ 半双工门用它判断「喇叭还在响」。
    """

    def __init__(self, rate=RATE_OUT, write=None, block_ms=60, on_ref=None):
        self.rate = int(rate)
        self._write = write
        self.on_ref = on_ref      # 播每块前回调 on_ref(arr_float32, rate)：给 AEC 当参考信号（add-realtime-aec）
        self._block_bytes = max(2, int(self.rate * block_ms / 1000) * 2)
        self._q = queue.Queue()
        self._lock = threading.Lock()
        self._pending = 0
        self._closed = False
        self._thread = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._closed = False
        self._thread = threading.Thread(target=self._run, name="realtime-speaker", daemon=True)
        self._thread.start()

    def _run(self):
        stream = None
        try:
            if self._write is None:
                import sounddevice as sd
                stream = sd.OutputStream(samplerate=self.rate, channels=1,
                                         dtype="float32", latency="low")
                stream.start()
            while not self._closed:
                try:
                    item = self._q.get(timeout=0.05)
                except queue.Empty:
                    continue
                if item is None:
                    break
                try:
                    import numpy as np
                    arr = np.frombuffer(item, dtype="<i2").astype("float32") / 32768.0
                    if self.on_ref is not None:
                        try:
                            self.on_ref(arr, self.rate)
                        except Exception:
                            pass
                    if self._write is not None:
                        self._write(arr, self.rate)
                    else:
                        stream.write(arr.reshape(-1, 1))
                except Exception:
                    pass
                with self._lock:
                    self._pending = max(0, self._pending - 1)
        finally:
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass

    def push(self, pcm16):
        if self._closed or not pcm16:
            return
        for i in range(0, len(pcm16), self._block_bytes):
            with self._lock:
                self._pending += 1
            self._q.put(pcm16[i:i + self._block_bytes])

    def busy(self):
        with self._lock:
            return self._pending > 0

    def stop(self):
        """丢弃还没播的块（当前正在写的那一块 ≤60ms 自然播完）。"""
        with self._lock:
            self._pending = 0
        try:
            while True:
                self._q.get_nowait()
        except queue.Empty:
            pass

    def close(self):
        self._closed = True
        self.stop()
        self._q.put(None)
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=1.5)
        self._thread = None


ANNOUNCE_TIMEOUT_SEC = 20.0   # 播报后等 response.done 的兜底超时（防止偶发丢事件卡住播报队列）


class RealtimeChatHost:
    """实时对话主机：麦克风喂入 → WS → 播放/打印/任务工具调用。桥只用 start/feed_mic/run/stop。"""

    def __init__(self, chat, speaker=None, gate=None, on_task=None,
                 on_user_text=None, on_assistant_text=None, log=None, aec=None,
                 on_task_async=None, on_cancel_task=None):
        self.chat = chat
        self.speaker = speaker or PcmSpeaker()
        self.gate = gate or EchoGate()
        self.aec = aec                          # echo_cancel.BargeInAec；None=原半双工静音门
        if aec is not None and getattr(self.speaker, "on_ref", None) is None:
            # 播放器每播一块就把参考信号推给 AEC（声卡实际播出的 24k → AEC 内部转 16k 对齐）
            self.speaker.on_ref = aec.push_ref
        self.on_task = on_task                 # async/sync (name, args) -> str（同步阻塞旧路径）
        self.on_task_async = on_task_async     # (call_id, task) -> None|awaitable（异步任务，add-chat-act-stream）
        self.on_cancel_task = on_cancel_task   # AEC 打断时取消进行中任务（无参回调）
        self.on_user_text = on_user_text
        self.on_assistant_text = on_assistant_text
        self.log = log or print
        self._mic_q = queue.Queue(maxsize=400)
        self._stop = False
        self._handled_calls = set()
        self._resp_buf = []
        self._reply_open = False
        self._user_buf = []
        self._user_open = False
        self._barge_pending = False             # 打断待发 response.cancel（pump 循环消费）
        self._drop_audio = False                # 打断后丢弃这轮残留的 audio_delta
        # 异步任务 / 播报队列（add-chat-act-stream）
        self._task_lock = threading.Lock()
        self._task_events = []                  # 待播报的 [任务进展]/[任务完成] 事件
        self._task_gen = 0                      # 任务代号：打断取消后旧任务事件作废
        self._active_task = None                # {call_id, gen, text, cancelled}
        self._ack_pending = False               # 已回 function_call_output，待模型空闲时发 response.create
        self._announcing = False                # 正在让模型口播（等 response.done）
        self._announce_deadline = 0.0
        self.stats = {"turns": 0, "user_texts": 0, "reply_texts": 0,
                      "audio_bytes": 0, "task_calls": 0, "errors": 0,
                      "dropped_frames": 0, "barge_ins": 0, "aec_frames": 0,
                      "task_done": 0, "task_cancelled": 0}

    # ---- 异步任务事件（voice_bridge / 回调线程可调）----
    def post_task_event(self, ev):
        """投递任务事件（线程安全）。task_progress：{type, text}；task_done：{type, ok, text}。
        无进行中任务或任务代号不匹配（已被打断取消）→ 丢弃。"""
        if not isinstance(ev, dict):
            return
        e = dict(ev)
        e.setdefault("ts", time.time())
        t = e.get("type")
        with self._task_lock:
            at = self._active_task
            if t in ("task_progress", "task_done"):
                if at is None or at.get("cancelled"):
                    return
                gen = e.get("gen")
                if gen is not None and gen != at.get("gen"):
                    return
                e["gen"] = at.get("gen")
                if t == "task_done":
                    self._active_task = None
                    self.stats["task_done"] += 1
            self._task_events.append(e)

    def _pop_task_event(self):
        with self._task_lock:
            if not self._task_events:
                return None
            return self._task_events.pop(0)

    def _announce_ok(self, now=None):
        """模型空闲（没在回答、喇叭没在播、没有正在等回应的播报）才允许下一条播报。"""
        now = time.monotonic() if now is None else now
        if self._announcing:
            if now < self._announce_deadline:
                return False
            self._announcing = False
        return (not self.gate.responding) and (not self.speaker.busy())

    def _cancel_active_task(self):
        """打断时取消进行中的任务：作废事件队列 + 调 on_cancel_task（每次任务只调一次）。"""
        with self._task_lock:
            at = self._active_task
            if at is None or at.get("cancelled"):
                return
            at["cancelled"] = True
            self._active_task = None
            self._task_events = [e for e in self._task_events
                                 if e.get("gen") != at.get("gen")]
        self._task_gen += 1
        self.stats["task_cancelled"] += 1
        cb = self.on_cancel_task
        if cb is not None:
            try:
                r = cb()
                if asyncio.iscoroutine(r):
                    try:
                        asyncio.get_running_loop().create_task(r)
                    except RuntimeError:
                        r.close()
            except Exception as e:
                self.stats["errors"] += 1
                self.log(f"[打断] 取消任务回调异常：{type(e).__name__}: {e}", flush=True)
        self.log(f"\n[打断] 取消进行中的任务「{str(at.get('text') or '')[:60]}」", flush=True)

    # ---- 音频输入（麦克风回调线程调用）----
    def feed_mic(self, pcm16, now=None):
        """喂一帧 16k PCM16 麦克风数据；半双工门关/队列满时丢弃并返回 False。

        AEC 模式（self.aec 非空）：电脑正在出声（speaker.busy）时本帧不进服务端，
        而是送本地 AEC 做回声消除 + 双讲判定；判定主人开口 → 停播 + 取消回答 + 放行麦克风；
        没判定 → 丢弃（等价半双工），等下一帧继续听。
        """
        if self._stop or not pcm16:
            return False
        if (self.aec is not None and not self.gate.interrupted
                and self.speaker.busy()):
            self.stats["aec_frames"] += 1
            try:
                verdict = self.aec.feed_pcm16(pcm16)
            except Exception:
                verdict = None
            if verdict is None or not verdict.get("barge"):
                self.stats["dropped_frames"] += 1
                return False
            self._do_barge_in(verdict)
            self.stats["dropped_frames"] += 1
            return False
        if not self.gate.allow_mic(self.speaker.busy(), now):
            self.stats["dropped_frames"] += 1
            return False
        try:
            self._mic_q.put_nowait(pcm16)
            return True
        except queue.Full:
            self.stats["dropped_frames"] += 1
            return False

    def _do_barge_in(self, verdict=None):
        """打断：停播（丢未播块）+ 退出回答状态马上放行麦克风 + 让 pump 循环发 response.cancel；
        若有进行中的异步任务一并取消（on_cancel_task），后续不再播报该任务事件。"""
        self.stats["barge_ins"] += 1
        was_responding = bool(self.gate.responding)
        self.gate.on_interrupted()
        self.speaker.stop()
        self._drop_audio = True
        self._ack_pending = False
        self._announcing = False
        self._cancel_active_task()
        if was_responding:
            self._barge_pending = True
        v = verdict or {}
        extra = ""
        if v.get("delay_ms") is not None:
            extra = (f"（延迟 {v['delay_ms']:.0f}ms · ERLE {v.get('erle_db', 0.0):.1f}dB"
                     f" · 残差占比 {v.get('ratio', 0.0):.2f}）")
        self.log(f"\n[打断] 主人开口插话 → 停止播报、这轮回答作废{extra}", flush=True)

    def stop(self):
        self._stop = True

    async def _pump_loop(self):
        while not self._stop:
            if self._barge_pending:
                self._barge_pending = False
                fn = getattr(self.chat, "cancel_response", None)
                if fn is not None:
                    try:
                        await fn()
                    except Exception as e:
                        self.stats["errors"] += 1
                        self.log(f"[打断] 取消回答失败：{type(e).__name__}: {e}", flush=True)
            try:
                # 异步任务：先发「收到」的唤醒回答（模型空闲才发），再播报队列里的任务事件
                if self._ack_pending and self._announce_ok():
                    self._ack_pending = False
                    await self._send_response_create()
                if self._announce_ok():
                    ev = self._pop_task_event()
                    if ev is not None:
                        await self._emit_task_event(ev)
            except Exception as e:
                self.stats["errors"] += 1
                self._announcing = False
                self.log(f"[做事] 播报失败：{type(e).__name__}: {e}", flush=True)
            try:
                pcm = self._mic_q.get_nowait()
            except queue.Empty:
                await asyncio.sleep(0.01)
                continue
            try:
                await self.chat.send_audio(pcm)
            except Exception as e:
                self.stats["errors"] += 1
                self.log(f"[对话] 发送音频失败：{type(e).__name__}: {e}", flush=True)
                await asyncio.sleep(0.05)

    async def _send_response_create(self):
        """让模型就当前上下文说一轮（ack 回执后 / 播报动作后），并标记「等 response.done」。"""
        self._announcing = True
        self._announce_deadline = time.monotonic() + ANNOUNCE_TIMEOUT_SEC
        fn = getattr(self.chat, "request_response", None)
        if fn is not None:
            await fn()
        else:
            se = getattr(self.chat, "send_event", None)
            if se is not None:
                await se({"type": "response.create"})

    async def _emit_task_event(self, ev):
        """把任务事件变成一条 role=user 旁白（[任务进展]/[任务完成]/[任务失败]）让模型口语播报。"""
        t = ev.get("type")
        if t == "task_progress":
            txt = "[任务进展] " + str(ev.get("text") or "")
        elif t == "task_done":
            ok = bool(ev.get("ok", True))
            txt = ("[任务完成] " if ok else "[任务失败] ") + str(ev.get("text") or "")
        else:
            return
        self.log(f"[播报] {txt[:100]}", flush=True)
        self._announcing = True
        self._announce_deadline = time.monotonic() + ANNOUNCE_TIMEOUT_SEC
        fn = getattr(self.chat, "send_user_text", None)
        if fn is not None:
            await fn(txt, trigger_response=True)
        else:
            await self._send_response_create()

    async def _recv_loop(self):
        while not self._stop:
            try:
                ev = await self.chat.recv(timeout=0.5)
            except asyncio.TimeoutError:
                continue
            except RealtimeChatError as e:
                self.log(f"[对话] {e}", flush=True)
                break
            except Exception as e:
                self.stats["errors"] += 1
                self.log(f"[对话] 连接异常：{type(e).__name__}: {e}", flush=True)
                break
            try:
                await self.handle_event(ev)
            except Exception as e:
                self.stats["errors"] += 1
                self.log(f"[对话] 处理事件异常：{type(e).__name__}: {e}", flush=True)

    async def handle_event(self, ev):
        t = ev.get("type")
        if t == "user_delta":
            # 转写增量实时显示：先出 [你] 前缀，边识别边打（completed 常晚于模型开答，整句后补会倒序）
            d = ev.get("text") or ""
            if d:
                if not self._user_open:
                    self._user_open = True
                    self.log("\n[你] ", end="", flush=True)
                self._user_buf.append(d)
                self.log(d, end="", flush=True)
        elif t == "user_text":
            text = (ev.get("text") or "").strip()
            if self._user_open:
                self.log("", flush=True)
                self._user_open = False
                if not text:
                    text = "".join(self._user_buf).strip()
            elif text:
                self.log(f"\n[你] {text}", flush=True)
            self._user_buf = []
            if text:
                self.stats["user_texts"] += 1
                if self.on_user_text:
                    self.on_user_text(text)
        elif t == "response_started":
            self.gate.on_response_started()
            self._drop_audio = False
            self._resp_buf = []
            self._reply_open = False
        elif t == "assistant_delta":
            d = ev.get("text") or ""
            if d:
                if not self._reply_open:
                    self._reply_open = True
                    self.log("\n[电脑] ", end="", flush=True)
                self._resp_buf.append(d)
                self.log(d, end="", flush=True)
        elif t == "assistant_text":
            if not self._reply_open and ev.get("text"):
                self._reply_open = True
                self._resp_buf.append(ev["text"])
                self.log("\n[电脑] " + ev["text"], end="", flush=True)
        elif t == "audio_delta":
            audio = ev.get("audio") or b""
            if audio and not self._drop_audio:
                self.stats["audio_bytes"] += len(audio)
                self.speaker.push(audio)
        elif t == "response_done":
            self.gate.on_response_done()
            self._drop_audio = False
            self._announcing = False
            if self._reply_open:
                self.log("", flush=True)
                self._reply_open = False
            self.stats["turns"] += 1
            text = "".join(self._resp_buf).strip()
            if text:
                self.stats["reply_texts"] += 1
                if self.on_assistant_text:
                    self.on_assistant_text(text)
            self._resp_buf = []
        elif t == "function_call":
            await self._handle_function_call(ev)
        elif t == "error":
            self.stats["errors"] += 1
            self.log(f"\n[对话错误] {ev.get('message')}", flush=True)

    async def _handle_function_call(self, ev):
        call_id = str(ev.get("call_id") or "")
        if call_id and call_id in self._handled_calls:
            return
        if call_id:
            self._handled_calls.add(call_id)
        name = str(ev.get("name") or "")
        args_s = ev.get("arguments") or "{}"
        try:
            args = json.loads(args_s) if isinstance(args_s, str) else dict(args_s or {})
        except Exception:
            args = {}
        self.stats["task_calls"] += 1
        self.log(f"\n[电脑·工具] {name} → {str(args_s)[:160]}", flush=True)
        if self.on_task_async is not None:
            # 对话与动手一条流（add-chat-act-stream）：立刻回执、不阻塞收包；任务在后台跑
            await self._start_async_task(call_id, name, args, str(args_s)[:160])
            return
        if self.on_task is None:
            out = json.dumps({"ok": False, "error": "任务工具未接入（纯聊天模式）"}, ensure_ascii=False)
        else:
            try:
                res = self.on_task(name, args)
                if asyncio.iscoroutine(res):
                    res = await res
                out = res if isinstance(res, str) else json.dumps(res, ensure_ascii=False)
            except Exception as e:
                out = json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False)
        try:
            await self.chat.send_function_result(call_id, out)
        except Exception as e:
            self.stats["errors"] += 1
            self.log(f"[对话] 回传工具结果失败：{type(e).__name__}: {e}", flush=True)

    async def _start_async_task(self, call_id, name, args, raw_args):
        """异步任务入口：立刻回 function_call_output（status=started），后台跑 on_task_async。"""
        task = str((args or {}).get("task") or raw_args or "").strip()
        self._task_gen += 1
        gen = self._task_gen
        with self._task_lock:
            self._active_task = {"call_id": call_id, "gen": gen, "text": task, "cancelled": False}
        self.log(f"\n[做事] 任务：{task[:140]}", flush=True)
        ack = json.dumps({"status": "started", "message": "收到，我开始做了"}, ensure_ascii=False)
        try:
            await self.chat.send_function_result(call_id, ack, trigger_response=False)
            self._ack_pending = True
        except Exception as e:
            self.stats["errors"] += 1
            self.log(f"[做事] 回执发送失败：{type(e).__name__}: {e}", flush=True)
        asyncio.create_task(self._run_task_async(call_id, name, args, task, gen))

    async def _run_task_async(self, call_id, name, args, task, gen):
        """后台跑异步任务：on_task_async 可能是异步函数或阻塞函数（丢线程执行），结果回来入队播报。"""
        try:
            res = await asyncio.to_thread(self.on_task_async, call_id, task)
            if asyncio.iscoroutine(res):
                res = await res
        except asyncio.CancelledError:
            return
        except Exception as e:
            res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        with self._task_lock:
            at = self._active_task
            current = bool(at is not None and at.get("gen") == gen and not at.get("cancelled"))
        if not current:
            return   # 已被打断取消：不再播报
        if res is None:
            return   # 回调自行负责 post_task_event（进度/完成）
        if isinstance(res, str):
            try:
                data = json.loads(res)
            except Exception:
                data = {"ok": True, "result": res}
        elif isinstance(res, dict):
            data = res
        else:
            data = {"ok": True, "result": str(res)}
        if not isinstance(data, dict):
            data = {"ok": True, "result": str(data)}
        ok = bool(data.get("ok", True))
        text = str(data.get("result") or data.get("message") or data.get("error")
                   or ("任务完成了" if ok else "任务没成功"))
        self.log(f"[做事·完] {'成功' if ok else '失败'}：{text[:120]}", flush=True)
        self.post_task_event({"type": "task_done", "ok": ok, "text": text[:300],
                              "call_id": call_id, "gen": gen})

    async def run(self):
        """连接 → 起收事件/推音频两路循环 → 直到 stop/连接结束；结束后收拾播放器与连接。"""
        self.speaker.start()
        self._stop = False
        try:
            await self.chat.connect()
            recv = asyncio.create_task(self._recv_loop())
            pump = asyncio.create_task(self._pump_loop())

            async def _wait_stop():
                while not self._stop:
                    await asyncio.sleep(0.1)

            stopper = asyncio.create_task(_wait_stop())
            try:
                done, pending = await asyncio.wait(
                    {recv, pump, stopper}, return_when=asyncio.FIRST_COMPLETED)
                for t in pending:
                    t.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
            finally:
                for t in (recv, pump, stopper):
                    if not t.done():
                        t.cancel()
        finally:
            self.speaker.close()
            await self.chat.close()
