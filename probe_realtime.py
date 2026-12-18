"""探测 Token Plan 网关的 WebSocket 实时语音端点。"""
import asyncio, json, os, sys
import websockets

KEY = os.environ.get("TOKEN_PLAN_API_KEY", "")
MODEL = "qwen-audio-3.0-realtime-plus"

# 候选端点：token-plan 专属域名 + dashscope 标准域名，路径变体
ENDPOINTS = [
    f"wss://token-plan.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime?model={MODEL}",
    f"wss://dashscope.aliyuncs.com/api-ws/v1/realtime?model={MODEL}",
    f"wss://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/realtime?model={MODEL}",
]

async def probe(url):
    print(f"\n=== {url} ===")
    headers = {"Authorization": f"Bearer {KEY}"}
    try:
        async with websockets.connect(
            url, additional_headers=headers, open_timeout=15, ping_interval=None
        ) as ws:
            print("  [握手成功] WebSocket 已建立")
            # 发一个 session.update 事件（DashScope realtime 协议）
            evt = {
                "event_id": "evt_1",
                "type": "session.update",
                "session": {
                    "modalities": ["text"],
                    "model": MODEL,
                    "input_audio_format": "pcm16",
                    "input_audio_transcription": {"model": "qwen-audio-asr"},
                },
            }
            await ws.send(json.dumps(evt))
            print("  [已发] session.update")
            try:
                resp = await asyncio.wait_for(ws.recv(), timeout=12)
                print(f"  [收到] {resp[:600]}")
            except asyncio.TimeoutError:
                print("  [超时] 12 秒内无事件返回")
    except Exception as e:
        msg = str(e)
        print(f"  [失败] {type(e).__name__}: {msg[:300]}")

async def main():
    for u in ENDPOINTS:
        await probe(u)

asyncio.run(main())
