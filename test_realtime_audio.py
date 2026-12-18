"""推真实音频到 Token Plan WebSocket，验证实时转写+响应。"""
import asyncio, json, os, base64, wave, struct
import websockets

KEY = os.environ.get("TOKEN_PLAN_API_KEY", "")
MODEL = "qwen-audio-3.0-realtime-plus"
URL = f"wss://token-plan.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime?model={MODEL}"
WAV = os.path.join(os.path.dirname(__file__), "voice_sample.wav")

def read_pcm16(path):
    with wave.open(path, "rb") as w:
        assert w.getframerate() == 16000, w.getframerate()
        assert w.getsampwidth() == 2
        return w.readframes(w.getnframes())

async def main():
    pcm = read_pcm16(WAV)
    print(f"音频: {len(pcm)} bytes, {len(pcm)/32000:.2f}s")
    events = []
    async with websockets.connect(
        URL, additional_headers={"Authorization": f"Bearer {KEY}"},
        open_timeout=15, ping_interval=None, max_size=2**22,
    ) as ws:
        # 1. session 配置：只输出文字 + 打开服务端转写 + VAD
        await ws.send(json.dumps({
            "type": "session.update",
            "session": {
                "modalities": ["text"],
                "input_audio_format": "pcm16",
                "input_audio_transcription": {"model": "fun-asr"},
                "turn_detection": {"type": "server_vad", "silence_duration_ms": 500},
                "instructions": "把用户说的话转成中文，只回答听到的内容",
            },
        }))
        first = json.loads(await asyncio.wait_for(ws.recv(), 10))
        print("[session]", first.get("type"))

        # 2. 分块推音频（每块 20ms = 640 bytes）
        for i in range(0, len(pcm), 1280):
            chunk = pcm[i:i+1280]
            await ws.send(json.dumps({
                "type": "input_audio_buffer.append",
                "audio": base64.b64encode(chunk).decode(),
            }))
            await asyncio.sleep(0.04)  # 模拟实时节奏
        print("[音频推送完成]")

        # 3. 收事件，直到拿到转写或超时
        try:
            for _ in range(40):
                raw = await asyncio.wait_for(ws.recv(), 1.5)
                ev = json.loads(raw)
                t = ev.get("type", "")
                if "transcription" in t or "delta" in t or "text" in t.lower():
                    txt = ev.get("delta") or ev.get("text") or ev.get("transcript") or ""
                    if txt:
                        events.append((t, txt))
                        print(f"[{t}] {txt}")
                elif t in ("input_audio_buffer.speech_started", "input_audio_buffer.speech_stopped",
                           "response.created", "response.done", "error"):
                    print(f"[{t}]", json.dumps({k: v for k, v in ev.items() if k in ("error","status","type")}, ensure_ascii=False)[:200])
        except asyncio.TimeoutError:
            pass
    print("\n=== 结论 ===")
    if events:
        print("✅ 实时转写成功:", "".join(e[1] for e in events))
    else:
        print("⚠️ 未收到转写文本（可能音频内容是英文 TTS 或其他事件格式）")

asyncio.run(main())
