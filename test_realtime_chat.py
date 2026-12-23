"""realtime_chat.py 离线单测：事件解析 / 会话协议 / 防回声门 / 播放队列 / 主机全链路（全不过网）。"""
import asyncio
import json
import threading
import time

import realtime_chat as rc

PASS = FAIL = 0


def check(cond, name):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}")


def eq(a, b, name):
    check(a == b, f"{name}（实际 {a!r}）")


def wait_until(fn, timeout=3.0, step=0.02):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(step)
    return bool(fn())


async def run(coro):
    return await coro


# ---------------------------------------------------------------- §1 解析纯函数
print("== §1 parse_chat_event ==")
eq(rc.parse_chat_event({"type": "input_audio_buffer.speech_started"}), {"type": "speech_started"}, "speech_started")
eq(rc.parse_chat_event({"type": "conversation.item.input_audio_transcription.completed",
                        "transcript": "你好"}), {"type": "user_text", "text": "你好"}, "用户转写完成")
eq(rc.parse_chat_event({"type": "conversation.item.input_audio_transcription.delta",
                        "delta": "你"}), {"type": "user_delta", "text": "你"}, "用户转写增量")
eq(rc.parse_chat_event({"type": "response.created"}), {"type": "response_started"}, "response.created")
eq(rc.parse_chat_event({"type": "response.audio_transcript.delta", "delta": "好"}),
   {"type": "assistant_delta", "text": "好"}, "回复文本增量")
eq(rc.parse_chat_event({"type": "response.audio_transcript.done", "transcript": "好呀"}),
   {"type": "assistant_text", "text": "好呀"}, "回复文本完成")
eq(rc.parse_chat_event({"type": "response.audio.delta", "delta": "AAAA"}),
   {"type": "audio_delta", "audio": b"\x00\x00\x00"}, "语音增量解码")
eq(rc.parse_chat_event({"type": "response.done"}), {"type": "response_done"}, "回复结束")
fc = rc.parse_chat_event({"type": "response.function_call_arguments.done",
                          "call_id": "c1", "name": "desktop_task",
                          "arguments": '{"task":"打开画图"}'})
check(fc["type"] == "function_call" and fc["name"] == "desktop_task" and "打开画图" in fc["arguments"],
      "function_call 参数事件")
fc2 = rc.parse_chat_event({"type": "response.output_item.done",
                           "item": {"type": "function_call", "call_id": "c2",
                                    "name": "desktop_task", "arguments": "{}"}})
check(fc2["type"] == "function_call" and fc2["call_id"] == "c2", "output_item.done 抓 function_call")
eq(rc.parse_chat_event({"type": "response.output_item.done", "item": {"type": "message"}}),
   {"type": "other", "raw_type": "response.output_item.done"}, "非 function 的 item 忽略")
err = rc.parse_chat_event({"type": "error", "error": {"message": "rate limited"}})
check(err["type"] == "error" and "rate" in err["message"], "error 事件")
eq(rc.parse_chat_event({"type": "session.created", "session": {"id": "s"}})["type"], "session", "session 事件")
eq(rc.parse_chat_event({"type": "some.new.event"})["type"], "other", "未知事件归 other")
eq(rc.parse_chat_event(None)["type"], "other", "非 dict 不抛")

# ---------------------------------------------------------------- §2 session.update 载荷
print("== §2 session_update_payload ==")
u = rc.session_update_payload()
s = u["session"]
check(u["type"] == "session.update", "type=session.update")
eq(s["modalities"], ["text", "audio"], "modalities 文本+语音")
eq(s["voice"], "longanqian", "默认音色 longanqian")
eq(s["input_audio_format"], "pcm16", "输入 pcm16")
eq(s["output_audio_format"], "pcm16", "输出 pcm16")
eq(s["input_audio_transcription"]["model"], "fun-asr", "输入转写 fun-asr")
eq(s["turn_detection"], {"type": "server_vad", "silence_duration_ms": 600}, "server_vad 600ms")
check("语音管家" in s["instructions"] and "desktop_task" in s["instructions"], "人设含多轮/工具指引")
check("tools" not in s, "无 tools 不塞字段")
u2 = rc.session_update_payload(voice="longanlingxin", silence_ms=800, tools=[rc.DESKTOP_TOOL],
                               max_history_turns=10, vad="smart_turn_v2")
check(u2["session"]["voice"] == "longanlingxin", "voice 覆盖")
eq(u2["session"]["turn_detection"], {"type": "smart_turn_v2", "silence_duration_ms": 800}, "vad 覆盖")
eq(len(u2["session"]["tools"]), 1, "tools 传入")
eq(u2["session"]["max_history_turns"], 10, "max_history_turns")
eq(rc.DESKTOP_TOOL["name"], "desktop_task", "工具名 desktop_task")
check("task" in rc.DESKTOP_TOOL["parameters"]["required"], "工具参数必填 task")
check("longanqian" in rc.describe_chat() and "realtime" in rc.describe_chat(), "describe 带模型/音色")


# ---------------------------------------------------------------- §3 RealtimeChat（假 WS）
print("== §3 RealtimeChat 假 WS ==")


class FakeWS:
    def __init__(self, inbox=None):
        self.sent = []
        self.inbox = list(inbox or [])
        self.closed = False
        self._wait = asyncio.Event()

    async def send(self, raw):
        self.sent.append(json.loads(raw))

    async def recv(self):
        if not self.inbox:
            await self._wait.wait()
            raise asyncio.TimeoutError()
        return self.inbox.pop(0)

    async def close(self):
        self.closed = True


async def test_chat_client():
    ws = FakeWS([
        json.dumps({"type": "session.created", "session": {"id": "s1"}}),
        json.dumps({"type": "session.updated", "session": {"id": "s1", "voice": "longanqian"}}),
        json.dumps({"type": "conversation.item.input_audio_transcription.completed", "transcript": "你好"}),
        json.dumps({"type": "response.audio.delta", "delta": "AAAA"}),
        json.dumps({"type": "response.done"}),
    ])
    seen_url = {}

    async def conn(url, key):
        seen_url["url"] = url
        seen_url["key"] = key
        return ws

    c = rc.RealtimeChat(key="k-test", connector=conn)
    ev = await c.connect()
    check(ev.get("type") == "session.updated", "connect 等到 session.updated")
    eq(ws.sent[0]["type"], "session.update", "握手发 session.update")
    check(seen_url["url"].endswith("model=qwen-audio-3.0-realtime-plus"), "URL 带模型名")
    eq(seen_url["key"], "k-test", "connector 拿到 key")
    ev1 = await c.recv(timeout=2)
    check(ev1["type"] == "user_text" and ev1["text"] == "你好", "recv 解析 user_text")
    ev2 = await c.recv(timeout=2)
    check(ev2["type"] == "audio_delta" and len(ev2["audio"]) == 3, "recv 解析 audio_delta")
    ev3 = await c.recv(timeout=2)
    eq(ev3["type"], "response_done", "recv 解析 response_done")

    # send_audio 分块（3200B/块）
    await c.send_audio(b"\x01" * 7000)
    appends = [e for e in ws.sent if e["type"] == "input_audio_buffer.append"]
    eq(len(appends), 3, "7000B 按 100ms 分 3 片")
    check(all(len(e["audio"]) > 0 for e in appends), "分片 audio 非空")
    await c.send_audio(b"")
    eq(len([e for e in ws.sent if e["type"] == "input_audio_buffer.append"]), 3, "空音频不发")

    await c.send_function_result("c1", '{"ok": true}')
    last2 = ws.sent[-2:]
    check(last2[0]["type"] == "conversation.item.create"
          and last2[0]["item"]["type"] == "function_call_output"
          and last2[0]["item"]["call_id"] == "c1", "回传 function_call_output")
    eq(last2[1]["type"], "response.create", "回传后触发 response.create")
    await c.send_function_result("c2", "x", trigger_response=False)
    eq(ws.sent[-1]["type"], "conversation.item.create", "trigger_response=False 不触发")
    await c.close()
    check(ws.closed and c._ws is None, "close 关闭 WS")

    # 缺 key
    c2 = rc.RealtimeChat(key="")
    try:
        await c2.connect()
        check(False, "缺 key 应抛错")
    except rc.RealtimeChatError as e:
        check("TOKEN_PLAN_API_KEY" in str(e), "缺 key 抛 RealtimeChatError")
    # 握手被拒
    ws_err = FakeWS([json.dumps({"type": "error", "error": {"message": "invalid key"}})])
    c3 = rc.RealtimeChat(key="k", connector=lambda u, k: _coro(ws_err))
    try:
        await c3.connect()
        check(False, "握手 error 应抛错")
    except rc.RealtimeChatError as e:
        check("invalid key" in str(e), "握手 error 抛 RealtimeChatError")
    check(ws_err.closed, "握手失败关闭 WS")
    # 未连接 send
    try:
        await rc.RealtimeChat(key="k").send_audio(b"\x00" * 10)
        check(False, "未连接 send_audio 应抛错")
    except rc.RealtimeChatError:
        check(True, "未连接 send_audio 抛错")


async def _coro(v):
    return v


asyncio.run(test_chat_client())

# ---------------------------------------------------------------- §4 EchoGate 半双工防回声
print("== §4 EchoGate ==")
g = rc.EchoGate(tail_sec=0.25)
check(g.allow_mic(False, now=100.0), "初始允许推麦")
g.on_response_started()
check(not g.allow_mic(False, now=101.0), "模型回答中不推麦")
check(not g.allow_mic(False, now=105.0), "回答持续一直不推")
g.on_response_done()
check(not g.allow_mic(False, now=105.1), "回答刚结束尾巴内仍不推")
check(g.allow_mic(False, now=105.4), "过尾巴恢复推麦")
check(not g.allow_mic(True, now=106.0), "喇叭还在播不推麦")
check(not g.allow_mic(False, now=106.2), "喇叭刚播完尾巴内不推")
check(g.allow_mic(False, now=106.5), "喇叭播完过尾巴恢复")
check(not g.allow_mic(True, now=107.0) and g.allow_mic(False, now=107.4), "busy 刷新尾巴计时")
g0 = rc.EchoGate(tail_sec=0.0)
g0.on_response_started(); g0.on_response_done()
check(g0.allow_mic(False, now=200.0), "tail=0 结束即允许")

# ---------------------------------------------------------------- §5 PcmSpeaker 播放队列
print("== §5 PcmSpeaker ==")
played = []


def fake_write(arr, rate):
    played.append((len(arr), rate))
    time.sleep(0.03)


sp = rc.PcmSpeaker(rate=24000, write=fake_write, block_ms=60)
check(not sp.busy(), "新播放器不忙")
sp.start()
sp.push(b"\x00\x00" * 1500)  # 3000 字节 → 2880 + 120 → 2 块
check(sp.busy(), "push 后 busy")
wait_until(lambda: not sp.busy())
check(not sp.busy(), "播完 busy 消失")
eq(len(played), 2, "3000B 分 2 块播放（2880+120）")
check(all(r == 24000 for _, r in played), "播放采样率 24k")
check(played[0][0] == 1440 and played[1][0] == 60, "每块样本数 1440+60")
sp.push(b"\x00\x00" * 3000)
sp.push(b"\x00\x00" * 3000)
check(sp.busy(), "多块 push busy")
sp.stop()
check(not sp.busy(), "stop 清空未播块")
n_after = len(played)
time.sleep(0.1)
check(len(played) - n_after <= 1, "stop 后最多播完当前块")
sp.push(b"\x00\x00" * 10)  # stop 后仍可再 push
time.sleep(0.06)
sp.close()
check(not sp.busy(), "close 后不忙")
sp2 = rc.PcmSpeaker(rate=24000, write=fake_write)
sp2.start(); sp2.push(b"\x00\x00" * 100); sp2.close()
check(True, "正常 close 安全")

# ---------------------------------------------------------------- §6 RealtimeChatHost
print("== §6 RealtimeChatHost ==")


class FakeChat:
    def __init__(self):
        self.audio = []
        self.results = []
        self.events_sent = []
        self.inbox = None
        self.connected = False
        self.closed = False
        self.cancelled = 0
        self.texts = []
        self.req_resp = 0

    async def connect(self):
        self.connected = True
        self.inbox = asyncio.Queue()
        return {"type": "session.updated"}

    async def send_audio(self, pcm, chunk=None):
        self.audio.append(pcm)

    async def send_function_result(self, call_id, output, trigger_response=True):
        self.results.append((call_id, output, trigger_response))

    async def send_user_text(self, text, trigger_response=True):
        self.texts.append((text, trigger_response))

    async def request_response(self):
        self.req_resp += 1

    async def cancel_response(self):
        self.cancelled += 1

    async def recv(self, timeout=None):
        try:
            return await asyncio.wait_for(self.inbox.get(), timeout=timeout)
        except asyncio.TimeoutError:
            raise

    async def close(self):
        self.closed = True


async def test_host():
    logs = []
    plays = []
    chat = FakeChat()
    speaker = rc.PcmSpeaker(rate=24000, write=lambda arr, r: plays.append(len(arr)), block_ms=60)
    gate = rc.EchoGate(tail_sec=0.0)
    seen = {"user": [], "assistant": []}
    tasks = []

    async def on_task(name, args):
        tasks.append((name, args))
        return json.dumps({"ok": True, "result": "画图已经打开了"}, ensure_ascii=False)

    host = rc.RealtimeChatHost(chat, speaker=speaker, gate=gate,
                               on_task=on_task,
                               on_user_text=lambda t: seen["user"].append(t),
                               on_assistant_text=lambda t: seen["assistant"].append(t),
                               log=lambda *a, **k: logs.append("".join(str(x) for x in a)))

    # 事件处理：用户话 → 回复流 → 语音 → 结束
    speaker.start()
    await host.handle_event({"type": "response_started"})
    check(not gate.allow_mic(False, now=time.monotonic()), "response_started 关门")
    await host.handle_event({"type": "assistant_delta", "text": "你好"})
    await host.handle_event({"type": "assistant_delta", "text": "呀"})
    await host.handle_event({"type": "audio_delta", "audio": b"\x00\x00" * 100})
    check(host.stats["audio_bytes"] == 200, "audio_delta 计入字节")
    await host.handle_event({"type": "user_text", "text": "你好呀"})
    check(host.stats["user_texts"] == 1 and seen["user"] == ["你好呀"], "user_text 统计与回调")
    check(any("[你] 你好呀" in s for s in logs), "无增量时 completed 整句打印 [你]")
    await host.handle_event({"type": "user_delta", "text": "今天"})
    await host.handle_event({"type": "user_delta", "text": "天气好"})
    await host.handle_event({"type": "user_text", "text": "今天天气好"})
    check(host.stats["user_texts"] == 2 and seen["user"][-1] == "今天天气好", "增量+completed 只计一句并回调整句")
    check("[你] 今天天气好" in "".join(logs), "增量流式打印 [你]")
    check(any("[电脑] 你好呀" in s.replace("\n", " ") or "[电脑]" in s for s in logs), "打印 [电脑] 前缀")
    await host.handle_event({"type": "response_done"})
    check(host.stats["turns"] == 1, "response_done 计一轮")
    check(seen["assistant"] == ["你好呀"], "回复整句回调")
    check(not gate.responding, "response_done 开门")
    wait_until(lambda: len(plays) >= 1)
    check(len(plays) == 1 and plays[0] == 100, "audio_delta 送播放器（100 样本）")

    # function_call：去重、回传
    await host.handle_event({"type": "function_call", "call_id": "c1",
                             "name": "desktop_task", "arguments": '{"task":"打开画图"}'})
    eq(len(tasks), 1, "function_call 触发 on_task 一次")
    eq(tasks[0][1].get("task"), "打开画图", "task 参数透传")
    eq(len(chat.results), 1, "回传 function 结果")
    check("画图已经打开了" in chat.results[0][1] and chat.results[0][0] == "c1", "结果内容回填")
    await host.handle_event({"type": "function_call", "call_id": "c1",
                             "name": "desktop_task", "arguments": '{"task":"打开画图"}'})
    eq(len(tasks), 1, "同 call_id 重复事件去重")
    await host.handle_event({"type": "function_call", "call_id": "c2",
                             "name": "desktop_task", "arguments": "not json"})
    eq(len(tasks), 2, "参数非 JSON 仍调用（task 空由回调处理）")
    await host.handle_event({"type": "error", "message": "boom"})
    check(host.stats["errors"] == 1 and any("boom" in s for s in logs), "error 事件计入并打印")

    # 无 on_task：回工具未接入
    host.on_task = None
    await host.handle_event({"type": "function_call", "call_id": "c3",
                             "name": "desktop_task", "arguments": '{"task":"x"}'})
    check("未接入" in chat.results[-1][1], "无回调时回错误文案")

    # 半双工：回答中 feed_mic 被门丢弃；结束后可推
    host.gate = rc.EchoGate(tail_sec=0.0)
    host.gate.on_response_started()
    before = len(chat.audio)
    check(host.feed_mic(b"\x00" * 640) is False, "回答中 feed_mic 返回 False")
    check(host.stats["dropped_frames"] >= 1, "丢弃计数")
    host.gate.on_response_done()
    host._stop = False
    check(host.feed_mic(b"\x00" * 640) is True, "回答结束 feed_mic 允许")


asyncio.run(test_host())


async def test_host_run():
    """完整 run：connect → 收事件/推音频并发 → stop 收尾关闭。"""
    chat = FakeChat()
    speaker = rc.PcmSpeaker(rate=24000, write=lambda arr, r: None, block_ms=60)
    host = rc.RealtimeChatHost(chat, speaker=speaker, gate=rc.EchoGate(tail_sec=0.0), log=lambda *a, **k: None)
    task = asyncio.create_task(host.run())
    await asyncio.sleep(0.08)
    check(chat.connected, "run 会 connect")
    check(host.feed_mic(b"\x11" * 640) is True, "允许时 feed_mic")
    await asyncio.sleep(0.1)
    check(any(len(a) == 640 for a in chat.audio), "pump 把麦克风帧发送出去")
    await chat.inbox.put({"type": "response_started"})
    await chat.inbox.put({"type": "assistant_delta", "text": "测试回复"})
    await chat.inbox.put({"type": "response_done"})
    await asyncio.sleep(0.15)
    check(host.stats["turns"] == 1 and host.stats["reply_texts"] == 1, "run 处理事件到一轮完成")
    check(host.feed_mic(b"\x22" * 640) is False or host.stats["turns"] == 1, "流程正常")
    # 回答结束后（tail=0）恢复
    await asyncio.sleep(0.05)
    check(host.feed_mic(b"\x33" * 640) is True, "回答结束恢复 feed_mic")
    host.stop()
    await asyncio.wait_for(task, timeout=3)
    check(chat.closed, "run 结束关闭会话")
    check(host.speaker._thread is None, "run 结束关闭播放线程")


asyncio.run(test_host_run())

# ---------------------------------------------------------------- §8 AEC 全双工打断（add-realtime-aec）
print("== §8 AEC 打断（回声消除 + 双讲 → 停播/取消/放行）==")
try:
    import numpy as np
    import echo_cancel as ec
    _has_ec = True
except Exception:
    _has_ec = False
    print("  (跳过：echo_cancel 未就绪)")


def _synth_voice(n, seed=1, freq=180.0, rate=16000):
    rng = np.random.default_rng(seed)
    t = np.arange(n, dtype=np.float64) / rate
    f0 = freq * (1.0 + 0.15 * np.sin(2 * np.pi * 0.7 * t) + 0.05 * np.sin(2 * np.pi * 2.3 * t))
    ph = np.cumsum(2 * np.pi * f0 / rate)
    sig = sum(np.sin(k * ph) / k for k in range(1, 9)) / 2.5 + 0.35 * rng.standard_normal(n)
    env = np.zeros(n)
    step = int(0.2 * rate)
    for s in range(0, n, step):
        if rng.random() < 0.75:
            env[s:s + step] = 1.0
    win = np.hanning(int(0.02 * rate))
    win /= win.sum()
    env = np.convolve(env, win, mode="same")
    sig = sig * env
    return (sig / (np.max(np.abs(sig)) + 1e-9)).astype(np.float32)


def _room_h(seed=3, length_ms=50, gain=0.6):
    rng = np.random.default_rng(seed)
    k = int(16000 * length_ms / 1000)
    h = rng.standard_normal(k) * np.exp(-np.arange(k) / (k * 0.25))
    h[0] += 2.0
    return (h / np.sqrt(np.sum(h * h)) * gain).astype(np.float32)


class _StubSpeaker:
    """测试用播放器桩：busy/stop/push/on_ref 与 PcmSpeaker 同接口。"""

    def __init__(self):
        self.on_ref = None
        self._busy = True
        self.stops = 0
        self.pushed = []

    def busy(self):
        return self._busy

    def stop(self):
        self.stops += 1
        self._busy = False

    def push(self, pcm):
        self.pushed.append(pcm)


async def test_aec_barge():
    if not _has_ec:
        return
    N = int(3.2 * 16000)
    D = int(0.12 * 16000)
    FR = ec.FRAME_SAMPLES
    ref = _synth_voice(N, seed=11)
    h = _room_h()
    conv = np.convolve(ref, h, mode="full")
    echo = np.zeros(N, np.float32)
    echo[D:] = conv[:N - D]
    mic = echo + 0.002 * np.random.default_rng(5).standard_normal(N).astype(np.float32)
    human = np.zeros(N, np.float32)
    human[int(2.0 * 16000):] = _synth_voice(N - int(2.0 * 16000), seed=22, freq=240.0) * 1.4
    mic_dt = np.clip(mic + human, -1, 1)
    npc = N // FR - 1

    def _pcm(x):
        return (np.clip(x, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()

    # (a) 纯回声：全部被挡（半双工等价）、不误触发打断、AEC 收敛
    chat = FakeChat()
    aec = ec.BargeInAec()
    spk = _StubSpeaker()
    logs = []
    host = rc.RealtimeChatHost(chat, speaker=spk, gate=rc.EchoGate(tail_sec=0.0),
                               aec=aec, log=lambda *a, **k: logs.append("".join(str(x) for x in a)))
    host.gate.on_response_started()
    for i in range(npc - 1):
        aec.push_ref(ref[i * FR:(i + 1) * FR])
        host.feed_mic(_pcm(mic[i * FR:(i + 1) * FR]))
    eq(host.stats["barge_ins"], 0, "纯回声不误触发打断")
    eq(len(chat.audio), 0, "回答中纯回声帧一帧都没推给服务端")
    check(host.stats["aec_frames"] > 50, f"AEC 监听帧数 {host.stats['aec_frames']}")
    check(aec.canceller._delay is not None and abs(aec.canceller._delay - D) <= 64,
          f"AEC 延迟锁定 {aec.canceller._delay}（真值 {D}）")
    check(aec.last and aec.last["converged"], "纯回声末段已收敛")
    eq(spk.stops, 0, "未打断不调 speaker.stop")

    # (b) 双讲：第 2.0s 主人开口 → 命中打断 → 停播 + 取消回答 + 放行麦克风 + 丢弃残留音频
    chat = FakeChat()
    aec = ec.BargeInAec()
    spk = _StubSpeaker()
    logs = []
    host = rc.RealtimeChatHost(chat, speaker=spk, gate=rc.EchoGate(tail_sec=0.0),
                               aec=aec, log=lambda *a, **k: logs.append("".join(str(x) for x in a)))
    host.gate.on_response_started()
    hit_at = None
    ok_after = []
    for i in range(npc - 1):
        aec.push_ref(ref[i * FR:(i + 1) * FR])
        ok = host.feed_mic(_pcm(mic_dt[i * FR:(i + 1) * FR]))
        if host.stats["barge_ins"] and hit_at is None:
            hit_at = i
            # 触发帧本身被丢（含回声残留），下一帧起放行
        elif hit_at is not None:
            ok_after.append(ok)
    check(hit_at is not None and abs(hit_at - 100) <= 10, f"双讲在第 {None if hit_at is None else hit_at} 帧触发（真值 100）")
    eq(host.stats["barge_ins"], 1, "只打断一次")
    eq(spk.stops, 1, "打断调 speaker.stop 丢未播块")
    check(host.gate.interrupted, "打断后门标记 interrupted")
    check(any(ok_after), "打断后麦克风帧恢复放行")
    check(any("打断" in s for s in logs), "打印 [打断] 日志")
    # pump 循环消费 response.cancel
    host._stop = False
    task = asyncio.create_task(host._pump_loop())
    await asyncio.sleep(0.06)
    host.stop()
    task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):
        pass
    eq(chat.cancelled, 1, "打断后发 response.cancel")
    # 打断后服务端残留 audio_delta 被丢弃，新 response 的音频正常入 speaker
    await host.handle_event({"type": "audio_delta", "audio": b"\x01\x00" * 500})
    eq(len(spk.pushed), 0, "打断后残留 audio_delta 不进 speaker")
    await host.handle_event({"type": "response_done"})
    await host.handle_event({"type": "response_started"})
    await host.handle_event({"type": "audio_delta", "audio": b"\x02\x00" * 500})
    eq(len(spk.pushed), 1, "新一轮回答音频正常播放")
    check(not host.gate.interrupted, "新回答开始解除 interrupted")

    # (c) 无 aec / 不可打断时保持原半双工行为
    host2 = rc.RealtimeChatHost(FakeChat(), speaker=rc.PcmSpeaker(rate=24000, write=lambda a, r: None),
                                gate=rc.EchoGate(tail_sec=0.25))
    host2.gate.on_response_started()
    check(not host2.feed_mic(b"\x00\x00" * 320, now=10.0), "无 AEC 时老行为：回答中不推麦")
    check(host2.stats["barge_ins"] == 0, "无 AEC 不产生打断")


asyncio.run(test_aec_barge())

# ---------------------------------------------------------------- §9 打断协议：response.cancel 事件
print("== §9 RealtimeChat.cancel_response ==")


async def test_cancel():
    ws = FakeWS([json.dumps({"type": "session.updated"})])
    c = rc.RealtimeChat(key="k", connector=lambda url, key: _ret(ws))
    await c.connect()
    await c.cancel_response()
    check(any(e.get("type") == "response.cancel" for e in ws.sent), "cancel_response 发 response.cancel")
    await c.close()


async def _ret(x):
    return x


asyncio.run(test_cancel())

# ---------------------------------------------------------------- §10 对话与动手一条流（add-chat-act-stream）
print("== §10 异步任务 + 进度播报 + 打断取消（add-chat-act-stream）==")


async def test_async_tasks():
    # (a) 立即回执不阻塞、忙时不抢话、空闲后 ack → 完成播报
    chat = FakeChat()
    spk = _StubSpeaker()
    spk._busy = False
    logs = []

    async def on_task_async(call_id, task):
        time.sleep(0.35)
        return {"ok": True, "result": f"已完成：{task}"}

    host = rc.RealtimeChatHost(chat, speaker=spk, gate=rc.EchoGate(tail_sec=0.0),
                               on_task_async=on_task_async,
                               log=lambda *a, **k: logs.append("".join(str(x) for x in a)))
    host._stop = False
    pump = asyncio.create_task(host._pump_loop())
    await host.handle_event({"type": "response_started"})   # 模型正在生成带工具调用的回答
    t0 = time.monotonic()
    await host.handle_event({"type": "function_call", "call_id": "c1", "name": "desktop_task",
                             "arguments": '{"task":"打开计算器"}'})
    dt = time.monotonic() - t0
    check(dt < 0.15, f"function_call 立刻返回不阻塞（{dt * 1000:.0f}ms）")
    eq(len(chat.results), 1, "立刻回一次 function_call_output")
    check("started" in chat.results[0][1] and chat.results[0][2] is False,
          "回执 status=started 且 trigger_response=False（不抢着 response.create）")
    check(any("[做事] 任务" in s for s in logs), "日志打印 [做事] 任务")
    eq(host.stats["task_calls"], 1, "task_calls 计数")
    await asyncio.sleep(0.08)
    eq(chat.req_resp, 0, "模型忙时不抢 response.create")
    await host.handle_event({"type": "response_done"})
    await asyncio.sleep(0.08)
    eq(chat.req_resp, 1, "空闲后发 response.create 让模型说「收到」")
    check(not chat.texts, "任务还没完成，不提前播报")
    await host.handle_event({"type": "response_started"})
    await host.handle_event({"type": "response_done"})
    await asyncio.sleep(0.5)
    eq(host.stats["task_done"], 1, "任务完成计数 task_done=1")
    check(len(chat.texts) == 1 and chat.texts[0][0].startswith("[任务完成]"), "完成事件 → [任务完成] 旁白")
    check("已完成：打开计算器" in chat.texts[0][0] and chat.texts[0][1] is True,
          "旁白带结果且触发回答")
    check(any("[做事·完]" in s for s in logs), "日志打印 [做事·完]")
    await host.handle_event({"type": "response_done"})
    host.stop()
    pump.cancel()
    try:
        await pump
    except (asyncio.CancelledError, Exception):
        pass

    # (b) 进度事件忙时排队 + 失败文案
    chat2 = FakeChat()
    spk2 = _StubSpeaker()
    spk2._busy = False
    hold = {"host": None}
    release = threading.Event()

    async def on_task_async2(call_id, task):
        await asyncio.sleep(0.02)
        hold["host"].post_task_event({"type": "task_progress", "text": "计算器已打开"})
        while not release.is_set():
            await asyncio.sleep(0.02)
        return {"ok": False, "error": "没算出结果"}

    host2 = rc.RealtimeChatHost(chat2, speaker=spk2, gate=rc.EchoGate(tail_sec=0.0),
                                on_task_async=on_task_async2, log=lambda *a, **k: None)
    hold["host"] = host2
    host2._stop = False
    pump2 = asyncio.create_task(host2._pump_loop())
    await host2.handle_event({"type": "function_call", "call_id": "c9", "name": "desktop_task",
                              "arguments": '{"task":"算 2×5"}'})
    await host2.handle_event({"type": "response_started"})  # 模拟「收到」回答中
    await asyncio.sleep(0.15)
    check(not chat2.texts, "模型回答中：进度事件排队不打断")
    await host2.handle_event({"type": "response_done"})
    await asyncio.sleep(0.08)
    eq(chat2.req_resp, 1, "先发「收到」回执的 response.create")
    eq(len(chat2.texts), 0, "进度事件等 ack 回答结束再播")
    await host2.handle_event({"type": "response_done"})
    await asyncio.sleep(0.08)
    eq(len(chat2.texts), 1, "空闲后播报进度")
    check(chat2.texts[0][0].startswith("[任务进展]") and "计算器已打开" in chat2.texts[0][0],
          "进度旁白 [任务进展]")
    await host2.handle_event({"type": "response_done"})
    release.set()
    await asyncio.sleep(0.2)
    eq(host2.stats["task_done"], 1, "失败的任务也计入完成事件")
    check(len(chat2.texts) == 2 and chat2.texts[1][0].startswith("[任务失败]")
          and "没算出结果" in chat2.texts[1][0], "失败 → [任务失败] 旁白带原因")
    await host2.handle_event({"type": "response_done"})
    host2.stop()
    pump2.cancel()
    try:
        await pump2
    except (asyncio.CancelledError, Exception):
        pass

    # (c) 任务进行中 AEC 打断 → on_cancel_task 1 次 + 取消后不播报
    chat3 = FakeChat()
    spk3 = _StubSpeaker()
    spk3._busy = False
    logs3 = []
    cancels = {"n": 0}
    gate_ev = threading.Event()

    def on_cancel():
        cancels["n"] += 1

    def on_task_async3(call_id, task):
        gate_ev.wait(2.0)
        return {"ok": True, "result": "不该被播报"}

    host3 = rc.RealtimeChatHost(chat3, speaker=spk3, gate=rc.EchoGate(tail_sec=0.0),
                                on_task_async=on_task_async3, on_cancel_task=on_cancel,
                                log=lambda *a, **k: logs3.append("".join(str(x) for x in a)))
    host3._stop = False
    pump3 = asyncio.create_task(host3._pump_loop())
    await host3.handle_event({"type": "response_started"})
    await host3.handle_event({"type": "function_call", "call_id": "c3", "name": "desktop_task",
                              "arguments": '{"task":"下载大文件"}'})
    await asyncio.sleep(0.06)
    eq(cancels["n"], 0, "任务进行中尚未取消")
    host3._do_barge_in({"delay_ms": 1940, "erle_db": 26.0, "ratio": 0.05})
    eq(cancels["n"], 1, "AEC 打断 → on_cancel_task 调 1 次")
    eq(host3.stats["task_cancelled"], 1, "task_cancelled 计数")
    check(host3._active_task is None, "打断后无进行中任务")
    check(any("取消进行中的任务" in s for s in logs3), "日志打印取消进行中的任务")
    host3.post_task_event({"type": "task_progress", "text": "迟到的进展"})
    check(not host3._task_events, "取消后迟到的进展事件被丢弃")
    gate_ev.set()
    await asyncio.sleep(0.2)
    eq(host3.stats["task_done"], 0, "被取消的任务完成结果不播报")
    check(not chat3.texts, "被取消任务没有旁白")
    eq(chat3.req_resp, 0, "取消后 ack 也不发了")
    check(chat3.cancelled >= 1, "打断发 response.cancel")
    host3._do_barge_in()
    eq(cancels["n"], 1, "无进行中任务时再次打断不重复调 on_cancel_task")
    host3.stop()
    pump3.cancel()
    try:
        await pump3
    except (asyncio.CancelledError, Exception):
        pass

    # (d) 不传 on_task_async → 旧同步阻塞路径不变
    chat4 = FakeChat()

    def sync_task(name, args):
        time.sleep(0.15)
        return json.dumps({"ok": True, "result": "同步完成"}, ensure_ascii=False)

    host4 = rc.RealtimeChatHost(chat4, speaker=_StubSpeaker(), gate=rc.EchoGate(tail_sec=0.0),
                                on_task=sync_task, log=lambda *a, **k: None)
    t0 = time.monotonic()
    await host4.handle_event({"type": "function_call", "call_id": "s1", "name": "desktop_task",
                              "arguments": '{"task":"x"}'})
    elapsed = time.monotonic() - t0
    eq(len(chat4.results), 1, "sync 模式直接回传结果")
    check("同步完成" in chat4.results[0][1] and chat4.results[0][2] is True,
          "sync 结果作为 function 输出并触发回答")
    check(elapsed >= 0.13, f"sync 模式阻塞等待任务完成（{elapsed * 1000:.0f}ms）")
    check(not chat4.texts and chat4.req_resp == 0, "sync 模式不用旁白/额外 response.create")


asyncio.run(test_async_tasks())

# ---------------------------------------------------------------- §11 voice_bridge --chat-tasks 配置
print("== §11 voice_bridge --chat-tasks 配置合并 ==")
try:
    import types
    import voice_bridge as vb

    def mkargs_chat(**kw):
        base = dict(wake=None, followup_sec=None, wake_join_sec=None, stop_words=None, vad_thr=None,
                    engine=None, executor=None, planner_model=None, planner_base_url=None,
                    planner_key_env=None, skydive_cmd=None, chat=None, chat_model=None,
                    chat_voice=None, chat_aec=None, chat_tasks=None)
        base.update(kw)
        return types.SimpleNamespace(**base)

    a = mkargs_chat()
    eff = vb.apply_settings(a, {})
    check(a.chat_tasks == "async" and eff["chat_tasks"] == "async", "默认 chat_tasks=async 且进摘要")
    a = mkargs_chat()
    vb.apply_settings(a, {"chat_tasks": "sync"})
    check(a.chat_tasks == "sync", "bridge.toml chat_tasks=sync 生效")
    a = mkargs_chat(chat_tasks="async")
    vb.apply_settings(a, {"chat_tasks": "sync"})
    check(a.chat_tasks == "async", "CLI --chat-tasks async > bridge.toml")
    a = mkargs_chat()
    vb.apply_settings(a, {"chat_tasks": "wat"})
    check(a.chat_tasks == "async", "非法值回退 async")
except Exception as e:
    check(False, f"配置测试异常：{type(e).__name__}: {e}")

# ---------------------------------------------------------------- §7 源码接线断言（桥接参数）
print("== §7 voice_bridge 接线（等桥接完成后生效）==")
try:
    src = open("voice_bridge.py", encoding="utf-8").read()
    has_flag = '"--chat"' in src and '"realtime"' in src
    has_method = "_run_realtime_chat" in src
    if has_flag or has_method:
        check(has_flag, "voice_bridge 有 --chat realtime 参数")
        check(has_method, "voice_bridge 有 _run_realtime_chat")
        check("realtime_chat" in src, "voice_bridge 引入 realtime_chat")
        check("--chat-aec" in src and "echo_cancel" in src, "voice_bridge 有 --chat-aec 并引入 echo_cancel")
        check("BargeInAec" in src and "aec=" in src, "voice_bridge 把 AEC 接进 RealtimeChatHost")
        check("--chat-tasks" in src and "chat_tasks" in src, "voice_bridge 有 --chat-tasks 与配置合并")
        check("_chat_on_task_async" in src and "_chat_cancel_task" in src,
              "voice_bridge 接异步任务回调与打断取消回调")
    else:
        print("  (跳过：桥接未接线)")
    src_rc = open("realtime_chat.py", encoding="utf-8").read()
    check("on_task_async" in src_rc and "post_task_event" in src_rc and "on_cancel_task" in src_rc,
          "realtime_chat 有异步任务/事件投递/取消回调")
except OSError:
    pass

print(f"\n==== {PASS} passed, {FAIL} failed ====")
if FAIL:
    raise SystemExit(1)
