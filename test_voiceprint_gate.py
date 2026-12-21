"""add-voiceprint-gate 回归：真麦声纹门整链路（2026-12-20 真麦实测连抓三轮 bug 守卫）。

1. mic_cb 累积：cur_utt_ready 必须按「样本数 ≥ 0.5s」判，按帧块数 len(cur_utt) 会永远 False
   （真麦实测：声纹门整段被静默跳过、编排里连声纹段都没有）。
2. _run_task 声纹段：主人 → 打印/轨迹 ok 并继续执行；非主人 → 拦截不执行、零注入。
3. vp_check 必须用关键字传 profile=（真麦实测：位置传参把 dict 塞进 sr → TypeError → 静默放行）。
4. 待执行阶段（声纹/记忆判定中）说「停」→ 取消，不执行（真麦实测：冷启动声纹 5s 拖到 busy 之后）。
5. vp_gate.warmup() 预热可用（把首次 5~10s 导入/加载挪到启动后台）。
"""
import asyncio
import contextlib
import io
import os
import sys
import threading
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import voice_bridge as vb
import vp_gate

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += not bool(cond)


class FakeLoop:
    def call_soon_threadsafe(self, fn, *a):
        fn(*a)


class BArgs:
    wake = ["电脑"]
    followup_sec = 25
    wake_join_sec = 10
    stop_words = {"停止", "停"}
    no_vad = False
    vad_thr = 0.01
    vp = True
    vp_thr = None
    mem = "off"
    executor = "freefall"
    workmem = "off"
    workmem_turns = 5
    workmem_ttl = 300.0
    stop_instant = True
    stop_buffer = 0.4
    fake_busy = 0
    no_log = True
    log_dir = "logs"
    wav = None
    wav2 = None
    wav_mic = False
    dry_run = True
    kws = "off"
    kws_thr = 0.25
    kws_score = 1.0
    kws_model = None
    roi = "off"
    text = None
    asr = "local"
    harness = "on"
    announce = "console"
    trace_file = None


def mkbridge():
    b = vb.Bridge(BArgs())
    b.loop = FakeLoop()
    b.kws_active = False
    return b


FR = 1280  # 80ms @ 16k
loud = np.full(FR, 0.05, dtype=np.float32).reshape(-1, 1)
quiet = np.zeros(FR, dtype=np.float32).reshape(-1, 1)

# 1. 说话 0.64s（8 块）后静音释放 → cur_utt_ready 应为 True（修复前是 False）
b = mkbridge()
for _ in range(8):
    b.mic_cb(loud, FR, None, None)
chk(b.speaking and not b.cur_utt_ready, "说话中：cur_utt_ready 尚未置位")
time.sleep(vb.VAD_RELEASE + 0.08)
b.mic_cb(quiet, FR, None, None)
chk(not b.speaking, "静音超过 VAD_RELEASE → 停推")
chk(b.cur_utt_ready is True, "修后：按样本数累积 ≥0.5s → cur_utt_ready=True（不再按帧块数）")
chk(sum(len(x) for x in b.cur_utt) >= int(vb.SR * 0.5), "声纹旁路音频 ≥0.5s")

# 2. 只说了 0.16s（2 块）→ 不足 0.5s，不应置位
b = mkbridge()
for _ in range(2):
    b.mic_cb(loud, FR, None, None)
time.sleep(vb.VAD_RELEASE + 0.08)
b.mic_cb(quiet, FR, None, None)
chk(not b.speaking and b.cur_utt_ready is False, "短于 0.5s 的说话 → cur_utt_ready=False")

# 3. _run_task：主人语音 → 声纹段 ok + 执行器照常执行
b = mkbridge()
b.execute = lambda text: 0
b.vp_prof = {"emb": np.zeros(256), "threshold": 0.62}
b.cur_utt = [np.full(vb.SR, 0.01, dtype=np.float32)]
b.cur_utt_ready = True
seen = {}


def fake_vp(audio, sr=16000, profile=None):
    # 与真实 vp_gate.check(audio_f32, sr=SR, profile=None) 同签名：
    # 若桥仍按位置把 profile 传进来，sr 会是 dict → 这里直接炸（等价线上 TypeError）
    if not isinstance(sr, int):
        raise TypeError(f"sr must be int, got {type(sr).__name__}")
    if not isinstance(profile, dict):
        raise TypeError("profile not passed by keyword")
    seen["n"] = len(audio)
    seen["profile"] = profile
    return True, 0.88, "主人"


vb.vp_check = fake_vp
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(b._run_task("打开记事本", "麦克风"))
out = buf.getvalue()
sp = {x.name: x for x in b.harness.turns[-1].spans}
chk("[声纹] 主人(sim=0.880, 主人)" in out, "主人语音：打印 [声纹] 主人(sim=…)")
chk("voiceprint" in sp and sp["voiceprint"].status == "ok"
    and "主人 sim=0.88" in sp["voiceprint"].note, "主人语音：编排轨迹含声纹段 ok")
chk(seen.get("n") == vb.SR, "声纹判定拿到整段音频（1.0s）")
chk(seen.get("profile") is b.vp_prof, "声纹判定以关键字 profile= 拿到档案（不再位置传入 sr）")
chk(b.harness.turns[-1].outcome == "任务成功" and "[听懂] 打开记事本" in out,
    "主人语音：进 [听懂] 并执行成功")

# 4. _run_task：非主人 → 拦在声纹门，不执行、不暴露任务、身份 guest
b = mkbridge()
called = []
b.execute = lambda text: (called.append(text), 0)[1]
b.vp_prof = {"emb": np.zeros(256), "threshold": 0.62}
b.cur_utt = [np.full(vb.SR, 0.01, dtype=np.float32)]
b.cur_utt_ready = True
vb.vp_check = lambda audio, sr=16000, profile=None: (False, 0.41, "低于阈值0.62")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(b._run_task("打开记事本", "麦克风"))
out = buf.getvalue()
tr = b.harness.turns[-1]
sp = {x.name: x for x in tr.spans}
chk("非主人声音(sim=0.410" in out and tr.outcome == "声纹拦截", "非主人语音：丢弃并记 声纹拦截")
chk(not called and "[听懂]" not in out, "非主人语音：不调用执行器、不进 [听懂]")
chk(sp.get("voiceprint") is not None and sp["voiceprint"].status == "blocked"
    and "非主人 sim=0.41" in sp["voiceprint"].note, "非主人语音：编排声纹段 blocked")
chk(b.vp_stat["checked"] == 1 and b.vp_stat["blocked"] == 1, "声纹统计 checked/blocked 计数正确")


# 5. 待执行阶段（声纹判定还没回来）说「停」→ 取消，不进执行
async def _case_prep_cancel():
    b = mkbridge()
    called = []
    b.execute = lambda text: (called.append(text), 0)[1]
    b.vp_prof = {"emb": np.zeros(256), "threshold": 0.62}
    b.cur_utt = [np.full(vb.SR * 2, 0.01, dtype=np.float32)]
    b.cur_utt_ready = True
    gate_open = threading.Event()
    gate_go = threading.Event()

    def slow_vp(audio, sr=16000, profile=None):
        gate_open.set()
        gate_go.wait(3)
        return True, 0.93, "主人"

    vb.vp_check = slow_vp
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        task = asyncio.create_task(b._run_task("打开记事本", "麦克风"))
        await asyncio.to_thread(gate_open.wait, 3)
        killed = await b.stop_task("停止")
        gate_go.set()
        await task
    out = buf.getvalue()
    tr = b.harness.turns[-1]
    return b, called, killed, out, tr


b, called, killed, out, tr = asyncio.run(_case_prep_cancel())
chk(killed is True, "待执行阶段说停：stop_task 返回 True（刹到了）")
chk("[刹车] 停止 → 已取消待执行任务" in out, "待执行阶段说停：打印已取消待执行任务")
chk(not called and "[听懂]" not in out and "已取消待执行任务（尚未开始执行）" in out,
    "待执行阶段说停：不执行、不进 [听懂]")
chk(tr.outcome == "已取消（待执行）" and b.busy is False, "待执行阶段说停：编排 outcomes=已取消（待执行）且 busy=False")


# 6. 没有任务、也不在待执行阶段 → 说停仍报「当前没有任务在执行」
async def _case_no_task():
    b = mkbridge()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        killed = await b.stop_task("停止")
    return killed, buf.getvalue()


killed, out = asyncio.run(_case_no_task())
chk(killed is False and "当前没有任务在执行" in out, "空闲时说停：返回 False + 无任务提示")


# 7. vp_gate.warmup()：预热成功且加载编码器（后续 check 不再付冷启动）
t0 = time.time()
ok = vp_gate.warmup()
chk(ok is True and vp_gate._ENCODER is not None, f"vp_gate.warmup() 成功并加载编码器（{time.time()-t0:.1f}s）")
t0 = time.time()
ok2 = vp_gate.warmup()
chk(ok2 is True and time.time() - t0 < 2.0, "重复 warmup 秒级内返回（模型已缓存）")

# 8. 假任务占位被刹车：立刻结束（不再睡满 20s）且记任务失败（真麦实测：刹车后仍播报「任务完成」）
async def _case_fakebusy_stop():
    b = mkbridge()
    b.args = type("A", (), dict(vars(BArgs)) )()
    b.args.fake_busy = 20
    b.cur_utt_ready = False
    buf = io.StringIO()
    t0 = time.time()
    with contextlib.redirect_stdout(buf):
        task = asyncio.create_task(b._run_task("打开记事本", "麦克风"))
        for _ in range(60):
            if b.busy:
                break
            await asyncio.sleep(0.05)
        busy_seen = b.busy
        killed = await b.stop_task("停止")
        await asyncio.wait_for(task, 3)
    return b, busy_seen, killed, time.time() - t0, buf.getvalue()


b, busy_seen, killed, el, out = asyncio.run(_case_fakebusy_stop())
chk(busy_seen and killed is True, "假任务执行中刹车：stop_task 返回 True")
chk(el < 3.0, f"假任务被刹后立刻收尾（{el:.2f}s，不再睡满 20s）")
chk("假任务结束（被刹车终止）" in out and "任务失败（退出码" in out and "任务完成（耗时" not in out,
    "假任务被刹：播报任务失败、不播报任务完成")
chk(b.harness.turns[-1].outcome == "任务失败" and b.busy is False and b.proc is None,
    "假任务被刹：编排记任务失败、busy/proc 复位")

# 9. 缓冲别名回归（2026-12-21 真麦实测）：sounddevice 回调的 indata 是复用缓冲，
#    cur_utt 若存视图 → 所有块都指向最后一帧 → 声纹判定的是静音尾帧（主人连续 sim=0.619 被误拦）
b = mkbridge()
reuse = np.zeros((FR, 1), dtype=np.float32)  # 模拟同一个复用缓冲
for i in range(8):
    reuse[:] = 0.05 + i * 0.01  # 每帧往同一块内存写不同值
    b.mic_cb(reuse, FR, None, None)
chk(len(b.cur_utt) >= 8, f"缓冲复用：累积 8 块（实际 {len(b.cur_utt)}）")
vals = [float(x[0]) for x in b.cur_utt[:8]]
chk(len(set(vals)) == 8 and abs(vals[0] - 0.05) < 1e-6,
    f"缓冲复用：每块保留各自历史值、不被后帧覆盖（{vals[:3]}…）")
chk([float(x[0]) for x in b.cur_utt[:8]] == vals,
    "缓冲复用：cur_utt 各块不共享内存（append 前已 copy）")

# 10. completed 早于 VAD 静音释放（cur_utt_ready 还是 False，但缓冲已 ≥0.5s）→ 仍要过声纹门
b = mkbridge()
b.execute = lambda text: 0
b.vp_prof = {"emb": np.zeros(256), "threshold": 0.62}
b.cur_utt = [np.full(vb.SR, 0.01, dtype=np.float32)]
b.cur_utt_ready = False
seen10 = {}


def fake_vp10(audio, sr=16000, profile=None):
    seen10["n"] = len(audio)
    return True, 0.81, "主人"


vb.vp_check = fake_vp10
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(b._run_task("打开记事本", "麦克风"))
out = buf.getvalue()
chk(seen10.get("n") == vb.SR, "早到 completed：按缓冲样本数判定并拿到 1.0s 音频（不再跳过声纹门）")
chk("[声纹] 主人(sim=0.810" in out and b.cur_utt == [] and b.cur_utt_ready is False,
    "早到 completed：声纹判定执行、消费后清空缓冲（防残留音频误判下一句）")

# 11. 短于 0.5s 的缓冲 + ready=False → 跳过声纹门（不判短句，也不拿旧缓冲）
b = mkbridge()
b.execute = lambda text: 0
b.vp_prof = {"emb": np.zeros(256), "threshold": 0.62}
b.cur_utt = [np.zeros(FR * 2, dtype=np.float32)]  # 0.16s
b.cur_utt_ready = False
called11 = []
vb.vp_check = lambda audio, sr=16000, profile=None: (called11.append(1) or True, 0.9, "主人")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(b._run_task("打开记事本", "文字"))
chk(not called11, "短缓冲(<0.5s)：不调声纹判定（放行走后续闸门）")

print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
