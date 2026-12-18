"""逐帧诊断：麦克风是否收音 / WS 是否收到音频 / VAD 是否断句 / 转写是否吐字"""
import asyncio, base64, json, os, time
import numpy as np
import sounddevice as sd
import websockets

KEY = os.environ.get("TOKEN_PLAN_API_KEY") or ""
MODEL = "qwen-audio-3.0-realtime-plus"
URL = f"wss://token-plan.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime?model={MODEL}"
SR = 16000
DUR = 75

async def main():
    print("=== 输入设备列表 ===", flush=True)
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0:
            print(f"  [{i}] {d['name']} (默认 {d['default_samplerate']}Hz)", flush=True)

    q, energy = [], {"peak": 0.0, "rms": 0.0}
    def cb(indata, frames, t, status):
        a = indata.reshape(-1)
        energy["peak"] = max(energy["peak"], float(np.abs(a).max()))
        energy["rms"] = max(energy["rms"], float(np.sqrt((a*a).mean())))
        q.append((a * 32767).astype("<i2").tobytes())

    stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32", callback=cb)
    start = time.time()
    stream.start()
    print(f"[麦克风已开] 运行 {DUR}s — 请现在对着麦克风说：点击屏幕左下角的开始按钮", flush=True)
    end = start + DUR

    audio_chunks = 0
    async with websockets.connect(URL, additional_headers={"Authorization": f"Bearer {KEY}"},
                                  open_timeout=15, ping_interval=None, max_size=2**22) as ws:
        await ws.send(json.dumps({"type": "session.update", "session": {
            "modalities": ["text"],
            "input_audio_format": "pcm16",
            "input_audio_transcription": {"model": "fun-asr"},
            "turn_detection": {"type": "server_vad", "silence_duration_ms": 700},
            "instructions": "Transcribe what the user says faithfully in its original language.",
        }}))
        print("[WS] 已连:", json.loads(await asyncio.wait_for(ws.recv(), 10)).get("type"), flush=True)

        async def pump():
            nonlocal audio_chunks
            while time.time() < end:
                if q:
                    pcm = q.pop(0)
                    await ws.send(json.dumps({"type": "input_audio_buffer.append",
                                              "audio": base64.b64encode(pcm).decode()}))
                    audio_chunks += 1
                await asyncio.sleep(0.05)

        ptask = asyncio.create_task(pump())
        last_report = 0
        try:
            while time.time() < end:
                try:
                    ev = json.loads(await asyncio.wait_for(ws.recv(), timeout=0.5))
                except asyncio.TimeoutError:
                    ev = None
                if ev:
                    t = ev.get("type", "")
                    if "speech_started" in t:
                        print("  [EVT] 检测到开始说话 (speech_started)", flush=True)
                    elif "speech_stopped" in t:
                        print("  [EVT] 检测到说完 (speech_stopped)", flush=True)
                    elif "transcription.delta" in t:
                        txt = ev.get("text") or ev.get("delta") or ""
                        if txt:
                            print(f"  [转写] {txt[:70]}", flush=True)
                    elif "transcription.completed" in t or t == "response.done":
                        print(f"  [EVT] {t}", flush=True)
                if time.time() - last_report >= 3:
                    last_report = time.time()
                    print(f"  [状态] 音频帧 {audio_chunks} | 麦克风峰值 {energy['peak']:.4f} | rms {energy['rms']:.4f}", flush=True)
        finally:
            ptask.cancel()
            stream.stop(); stream.close()
    print("=== 诊断结束 ===", flush=True)

if __name__ == "__main__":
    if not KEY:
        print("NO KEY"); raise SystemExit(1)
    asyncio.run(main())
