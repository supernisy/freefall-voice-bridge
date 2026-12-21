"""实时 WS 自愈单测（2026-12-21 真机验收发现：云端 180s 空闲关会话 1007 掀翻整桥）。

覆盖 DashScopeRealtimeChannel：
  - 服务端断开（1007 "no response ... 180 seconds"）→ recv 自动重连并继续收事件，不抛异常
  - 空闲保活：空闲达到 idle_reconnect_sec（默认 120 < 服务端 180s）→ 主动重建，无事件也重建
  - 发送遇旧连接已断 → 重连后重发该帧
  - 重连失败按退避重试直到成功（幂等：并发方已重建则复用）
  - close() 后 recv 明确报"通道未打开"、不再重连
  - 主循环 recv 异常兜底不掀翻（ctypes 无需；靠通道契约 + 非法事件回 other）
全部假 WS 注入（connector），不联网。
"""
import asyncio
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import asr_providers as ap

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += (not cond)


class FakeClosed(Exception):
    pass


class FakeWS:
    """假实时 WS：首条 recv 回握手消息；之后从 inbox 取；fail 设置后 recv 抛错（模拟服务端关闭）。"""

    def __init__(self, handshake='{"type":"session.created"}'):
        self.handshake = handshake
        self.inbox = asyncio.Queue()
        self.sent = []
        self.closed = False
        self.fail = None
        self._hs_done = False

    async def send(self, data):
        if self.closed:
            raise FakeClosed("fake ws closed")
        self.sent.append(data)

    async def recv(self):
        if not self._hs_done:
            self._hs_done = True
            return self.handshake
        if self.fail is not None:
            raise self.fail
        return await self.inbox.get()

    async def close(self):
        self.closed = True


def delta_raw(text, stash=""):
    return json.dumps({"type": "input_audio_transcription.delta", "text": text, "stash": stash})


def main():
    # ---------- 1. 服务端 1007 关会话 → 自动重连，后续事件照常 ----
    async def s1():
        created = []

        async def connector(url, key):
            w = FakeWS()
            if len(created) == 1:   # 第 2 条连接建立好时，预先放一条事件
                await w.inbox.put(delta_raw("好的", "打开"))
            created.append(w)
            return w

        ch = ap.create("dashscope", key="k", idle_reconnect_sec=0,
                       connector=connector, poll_step=0.01)
        hs = await ch.open()
        ws1 = created[0]
        await ws1.inbox.put(delta_raw("电脑", "打开记事本"))
        ev1 = await ch.recv(timeout=1)
        ws1.fail = FakeClosed('received 1007 (invalid frame payload data) '
                              'Your session was closed because no response was generated for 180 seconds.')
        ev2 = await ch.recv(timeout=1.0)
        await ch.close()
        return hs, ev1, ev2, created, ch

    hs, ev1, ev2, created, ch = asyncio.run(s1())
    chk(hs == {"type": "session.created"}, "open 返回握手消息")
    chk(ev1 == {"type": "delta", "text": "电脑打开记事本"}, "断前事件正常解析")
    chk(ev2 == {"type": "delta", "text": "好的打开"},
        "1007 关会话 → 自动重连后继续收事件（不抛异常不崩）")
    chk(ch.reconnects == 1 and len(created) == 2 and created[0].closed,
        "只重建一次；旧连接已关")
    chk(any("session.update" in s for s in created[1].sent),
        "新连接先发 session.update 握手")

    # ---------- 2. 空闲保活：空闲到阈值主动重建（即使无任何发送） ----
    async def s2():
        created = []

        async def connector(url, key):
            w = FakeWS()
            created.append(w)
            return w

        ch = ap.create("dashscope", key="k", idle_reconnect_sec=0.12,
                       connector=connector, poll_step=0.01)
        await ch.open()
        t0 = time.monotonic()
        timed_out = False
        try:
            await ch.recv(timeout=0.22)
        except asyncio.TimeoutError:
            timed_out = True
        el = time.monotonic() - t0
        rec = ch.reconnects
        n = len(created)
        await created[1].inbox.put(json.dumps({"type": "input_audio_buffer.speech_started"}))
        ev = await ch.recv(timeout=0.3)
        await ch.close()
        return timed_out, el, rec, n, created, ev

    timed_out, el, rec, n, created, ev = asyncio.run(s2())
    chk(timed_out and 0.18 <= el < 0.6,
        f"recv(timeout=0.22) 到点抛 TimeoutError（el={el:.2f}s）")
    chk(rec == 1 and n == 2 and created[0].closed,
        "空闲达到阈值 → 主动重建一次（旧连接已关）")
    chk(ev == {"type": "speech_started"}, "重建后的新连接事件正常收到")

    # ---------- 3. 发送遇旧连接已断 → 重建并重发当前帧 ----
    async def s3():
        created = []

        async def connector(url, key):
            w = FakeWS()
            created.append(w)
            return w

        ch = ap.create("dashscope", key="k", idle_reconnect_sec=0,
                       connector=connector, poll_step=0.01)
        await ch.open()
        ws1 = created[0]
        ws1.closed = True            # 模拟对端已关，本地还以为是好的
        pcm = b"\x01\x00" * 640      # 1280 字节 = 1 帧
        await ch.send(pcm)
        ws2 = created[1] if len(created) > 1 else None
        await ch.close()
        return ch.reconnects, created, ws2

    rec, created, ws2 = asyncio.run(s3())
    appends = [s for s in (ws2.sent if ws2 else []) if "input_audio_buffer.append" in s]
    chk(rec == 1 and len(created) == 2 and len(appends) == 1,
        "发送失败 → 重连并在新连接重发该帧（不丢不崩）")
    if appends:
        d = json.loads(appends[0])
        chk(d.get("type") == "input_audio_buffer.append" and d.get("audio"),
            "重发帧格式正确（append + base64）")

    # ---------- 4. 重连失败退避重试，直到成功；幂等复用 ----
    async def s4():
        created = []
        calls = []

        async def connector(url, key):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("net down")
            w = FakeWS()
            if len(created) == 1:
                await w.inbox.put(delta_raw("回来了"))
            created.append(w)
            return w

        old_backoff = ap.RECONNECT_BACKOFF
        ap.RECONNECT_BACKOFF = (0.01, 0.02)
        try:
            ch = ap.create("dashscope", key="k", idle_reconnect_sec=0,
                           connector=connector, poll_step=0.01)
            await ch.open()
            created[0].fail = FakeClosed('received 1007 ... 180 seconds')
            ev = await ch.recv(timeout=1.0)
            # 幂等：并发重连场景（_ws 已不是坏连接 → 不重复建）
            ok = await ch._reconnect("并发重复", bad_ws=created[0])
            await ch.close()
            return ev, len(calls), len(created), ch.reconnects, ok, created
        finally:
            ap.RECONNECT_BACKOFF = old_backoff

    ev, ncalls, ncreated, rec, ok, _ = asyncio.run(s4())
    chk(ev == {"type": "delta", "text": "回来了"},
        "首次重连失败（net down）→ 退避后再试成功并继续收事件")
    chk(ncalls == 3 and ncreated == 2 and rec == 1,
        "退避重试次数正确（open 1 + 失败 1 + 成功 1）")
    chk(ok is True, "_reconnect 幂等：另一协程已建好连接时不重复重建")

    # ---------- 5. close 后不再重连；recv 明确报未打开 ----
    async def s5():
        created = []

        async def connector(url, key):
            w = FakeWS()
            created.append(w)
            return w

        ch = ap.create("dashscope", key="k", idle_reconnect_sec=0,
                       connector=connector, poll_step=0.01)
        await ch.open()
        await ch.close()
        err = None
        try:
            await ch.recv(timeout=0.1)
        except Exception as e:
            err = e
        await ch.send(b"\x00" * 1280)   # close 后 send 静默忽略不抛
        return err, ch.reconnects, len(created), ch.is_open if hasattr(ch, "is_open") else None

    err, rec, n, _ = asyncio.run(s5())
    chk(isinstance(err, ConnectionError) and "未打开" in str(err),
        "close() 后 recv 明确报通道未打开")
    chk(rec == 0 and n == 1, "close() 后不重连；send 静默忽略")

    # ---------- 6. 非法事件/非 JSON 回 other 不崩 ----
    async def s6():
        async def connector(url, key):
            return FakeWS()

        ch = ap.create("dashscope", key="k", idle_reconnect_sec=0,
                       connector=connector, poll_step=0.01)
        await ch.open()
        ws = ch._ws
        await ws.inbox.put("not-json{")
        ev1 = await ch.recv(timeout=0.5)
        await ws.inbox.put(json.dumps({"type": "something.else"}))
        ev2 = await ch.recv(timeout=0.5)
        await ch.close()
        return ev1, ev2

    ev1, ev2 = asyncio.run(s6())
    chk(ev1.get("type") == "other" and ev2.get("type") == "other",
        "非法 JSON / 未知事件归一化为 other，不崩")

    # ---------- 7. 默认阈值与配置接线 ----------
    d = ap.create("dashscope", key="k")
    chk(ap.IDLE_RECONNECT_SEC == 120.0 and d.idle_reconnect_sec == 120.0,
        "默认空闲重建阈值 120s（< 服务端 180s 超时）")
    chk(ap.create("dashscope", key="k", idle_reconnect_sec=0).idle_reconnect_sec == 0.0,
        "idle_reconnect_sec=0 可关闭空闲重建")

    print(f"\n--- {passed} pass / {failed} fail")
    print(f"{passed}/{passed + failed} 通过")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
