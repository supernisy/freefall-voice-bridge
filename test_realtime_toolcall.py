"""测试 Token Plan 实时模型能否在音频流中直接吐 function call（click）。"""
import asyncio, json, os, base64, wave
import websockets

KEY = os.environ.get("TOKEN_PLAN_API_KEY", "")
MODEL = "qwen-audio-3.0-realtime-plus"
URL = f"wss://token-plan.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime?model={MODEL}"
WAV = os.path.join(os.path.dirname(__file__), "voice_sample.wav")

def read_pcm16(path):
    with wave.open(path, "rb") as w:
        return w.readframes(w.getnframes())

TOOLS = [{
    "type": "function",
    "name": "click",
    "description": "Click at a screen coordinate",
    "parameters": {
        "type": "object",
        "properties": {
            "x": {"type": "integer", "description": "x pixel"},
            "y": {"type": "integer", "description": "y pixel"},
        },
        "required": ["x", "y"],
    },
}]

async def main():
    pcm = read_pcm16(WAV)
    async with websockets.connect(
        URL, additional_headers={"Authorization": f"Bearer {KEY}"},
        open_timeout=15, ping_interval=None, max_size=2**22,
    ) as ws:
        await ws.send(json.dumps({
            "type": "session.update",
            "session": {
                "modalities": ["text"],
                "input_audio_format": "pcm16",
                "input_audio_transcription": {"model": "fun-asr"},
                "turn_detection": {"type": "server_vad", "silence_duration_ms": 400},
                "tools": TOOLS,
                "tool_choice": "auto",
                "instructions": "You are a computer-use agent. When the user asks to click something, call the click tool. Otherwise reply briefly.",
            },
        }))
        print("[session]", json.loads(await asyncio.wait_for(ws.recv(), 10)).get("type"))
        for i in range(0, len(pcm), 1280):
            await ws.send(json.dumps({
                "type": "input_audio_buffer.append",
                "audio": base64.b64encode(pcm[i:i+1280]).decode(),
            }))
            await asyncio.sleep(0.04)
        # 显式提交音频缓冲，触发响应
        await ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
        await ws.send(json.dumps({"type": "response.create"}))
        print("[已推音频 + commit + response.create]")
        saw_tool = False
        try:
            for _ in range(50):
                ev = json.loads(await asyncio.wait_for(ws.recv(), 1.2))
                t = ev.get("type", "")
                if "function_call" in t or "tool" in t.lower():
                    saw_tool = True
                    print(f"[TOOL EVENT {t}]", json.dumps(ev, ensure_ascii=False)[:400])
                elif t in ("response.function_call_arguments.done", "response.output_item.done"):
                    print(f"[{t}]", json.dumps(ev, ensure_ascii=False)[:400])
                elif t == "response.done":
                    print("[response.done]", json.dumps(ev.get("response", {}).get("output", []), ensure_ascii=False)[:500])
                    break
        except asyncio.TimeoutError:
            pass
        print("\n=== 结论 ===", "✅ 支持实时 function call" if saw_tool else "❌ 该 realtime 模型未吐 tool call")
asyncio.run(main())
