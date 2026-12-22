"""echo_cancel.py 离线单测：环形参考缓冲 / 互相关延迟估计 / NLMS 回声消除 / 双讲打断判定。

全部合成信号，不联网不出声；真机 ERLE 另见 aec_bench.py。
"""
import math
import time

import numpy as np

import echo_cancel as ec

PASS = FAIL = 0


def check(cond, name):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}")


RATE = ec.RATE
FRAME = ec.FRAME_SAMPLES


def synth_voice(n, seed=1, freq=180.0, rate=RATE):
    """类语音合成信号：谐波 + 噪声 + 200ms 音节包络（非周期、可复现）。"""
    rng = np.random.default_rng(seed)
    t = np.arange(n, dtype=np.float64) / rate
    f0 = freq * (1.0 + 0.15 * np.sin(2 * np.pi * 0.7 * t) + 0.05 * np.sin(2 * np.pi * 2.3 * t))
    ph = np.cumsum(2 * np.pi * f0 / rate)
    sig = sum(np.sin(k * ph) / k for k in range(1, 9)) / 2.5
    sig = sig + 0.35 * rng.standard_normal(n)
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


def make_room(rate=RATE, length_ms=50, seed=3, gain=0.6):
    rng = np.random.default_rng(seed)
    k = int(rate * length_ms / 1000)
    h = rng.standard_normal(k) * np.exp(-np.arange(k) / (k * 0.25))
    h[0] += 2.0
    h = h / np.sqrt(np.sum(h * h)) * gain
    return h.astype(np.float32)


def echo_of(ref, di, h):
    out = np.zeros(len(ref), dtype=np.float32)
    conv = np.convolve(ref, h, mode="full")
    m = min(len(ref) - di, len(conv))
    if m > 0:
        out[di:di + m] = conv[:m]
    return out


# ---------------------------------------------------------------- §1 工具函数
print("== §1 工具函数 ==")
a = np.arange(1440, dtype=np.float32) / 1440.0
b = ec.resample_linear(a, 24000, 16000)
check(abs(len(b) - 960) <= 1, f"24k→16k 长度（{len(b)}）")
check(abs(float(b[0]) - 0.0) < 1e-6 and abs(float(b[-1]) - float(a[-1])) < 0.01, "重采样端点保持")
eq_same = ec.resample_linear(a, 24000, 24000)
check(len(eq_same) == len(a), "同采样率原样返回")

ring = ec.RefRing(capacity_sec=1.0, rate=100)      # cap=100
ring.push(np.arange(60, dtype=np.float32))
check(ring.total == 60, "push 累计 total")
g = ring.get(60, 10)
check(np.allclose(g, np.arange(50, 60)), "get 取尾部区间")
g2 = ring.get(80, 30)                              # [50,80)：50..59 有数据，60..79 补零
check(np.allclose(g2[:10], np.arange(50, 60)) and np.allclose(g2[10:], 0), "越界补零")
onep = ec.pcm16_to_float(np.array([0, 16384, -32768, 32767], dtype="<i2").tobytes())
check(abs(onep[1] - 0.5) < 1e-4 and abs(onep[2] + 1.0) < 1e-4 and len(onep) == 4, "pcm16→float")
# 写超容量后环形回绕，只留最近 cap 个
ring.push(np.arange(60, 120, dtype=np.float32))    # total=120, 保留 20..119
ga = ring.get(120, 10)
check(np.allclose(ga, np.arange(110, 120)), "回绕后取最新")
gb = ring.get(40, 10)                              # [30,40)：已被覆盖（total-cap=20 之后）→ 30..39 其实还保留
check(np.allclose(gb, np.arange(30, 40)), "回绕后仍能取未覆盖历史")
gc = ring.get(20, 10)                              # [10,20)：覆盖 → 全零
check(np.allclose(gc, 0), "已覆盖历史补零")
ring.reset()
check(ring.total == 0 and np.allclose(ring.get(10, 10), 0), "reset 清空")

rng = np.random.default_rng(7)
aa = rng.standard_normal(300).astype(np.float32)
bb = rng.standard_normal(80).astype(np.float32)
c1 = ec._xcorr_valid(aa, bb)
c2 = np.correlate(aa, bb, mode="valid")
check(np.allclose(c1, c2, atol=1e-3), "FFT 互相关与 np.correlate 一致")


# ---------------------------------------------------------------- §2 延迟估计 + NLMS 回声消除
print("== §2 EchoCanceller：延迟估计 + NLMS ==")
N = 4 * RATE                      # 4s
D = int(0.12 * RATE)              # 120ms 声学延迟
ref = synth_voice(N, seed=11)
h = make_room(gain=0.6)
echo = echo_of(ref, D, h)
rng = np.random.default_rng(5)
mic = echo + 0.002 * rng.standard_normal(N).astype(np.float32)

rr = ec.RefRing(capacity_sec=8.0)
rr.push(ref)                      # 参考先全部进环形缓冲（相当于参考流领先麦克风）
can = ec.EchoCanceller(rr, mu=0.55)
ratios, erles, delays = [], [], []
t0 = time.time()
for i in range(0, N - FRAME + 1, FRAME):
    info = can.feed(mic[i:i + FRAME])
    if i >= N * 0.5 and info["mic_rms"] >= 0.02:   # 后 2s 有回声的帧
        ratios.append(info["ratio"])
        erles.append(info["erle_db"])
        delays.append(info["delay_samples"])
elapsed = time.time() - t0
final_delay = can._delay
check(final_delay is not None and abs(final_delay - D) <= 64,
      f"延迟估计准（估计 {final_delay} vs 真值 {D} 样本）")
erle_ss = float(np.median(erles))
check(erle_ss > 15.0, f"稳态 ERLE > 15dB（中位 {erle_ss:.1f}dB）")
check(float(np.median(ratios)) < 0.18, f"稳态残差占比 < 0.18（中位 {np.median(ratios):.3f}）")
check(all(d is not None and abs(d - D) <= 64 for d in delays), "锁定后延迟稳定")
check(time.time() - t0 < 8.0, f"200 帧处理耗时 {elapsed:.2f}s（预算 8s）")


# ---------------------------------------------------------------- §3 BargeInDetector 纯逻辑
print("== §3 BargeInDetector ==")
det = ec.BargeInDetector(min_frames=4, ratio_thr=0.42, abs_thr=0.012, warmup_frames=10)
# 未收敛：永不触发
check(all(not det.feed(0.2, 0.2, False) for _ in range(20)), "未收敛不触发")
det.reset()
out = [det.feed(0.2, 0.2, True) for _ in range(10)]
check(not any(out), "warmup 帧内不触发")
hits = [det.feed(0.05, 0.08, True) for _ in range(4)]   # ratio 0.625 ≥0.42, rms 0.05≥0.012
check(hits[:3] == [False, False, False] and hits[3] is True, "连续 4 帧命中才触发")
det.reset()
for i in range(10):
    det.feed(0.001, 0.001, True)
seq = [det.feed(0.05, 0.08, True), det.feed(0.05, 0.08, True), det.feed(0.005, 0.02, True),
       det.feed(0.05, 0.08, True), det.feed(0.05, 0.08, True), det.feed(0.05, 0.08, True),
       det.feed(0.05, 0.08, True)]
check(seq == [False, False, False, False, False, False, True], "中间断一帧要重数")
det.reset()
for i in range(10):
    det.feed(0.001, 0.001, True)
check(all(not det.feed(0.05, 0.2, True) for _ in range(8)), "ratio 不够不触发（0.25 < 0.42）")
# 低电平：res 0.004 虽 ratio=1 但 abs_thr 不过
det2 = ec.BargeInDetector(min_frames=4, ratio_thr=0.42, abs_thr=0.012, warmup_frames=10)
for i in range(10):
    det2.feed(0.001, 0.001, True)
check(all(not det2.feed(0.004, 0.004, True) for _ in range(8)), "太小声不触发（abs_thr）")


# ---------------------------------------------------------------- §4 双讲打断（合成全链路）
print("== §4 BargeInAec：纯回声不触发 / 主人插话触发 ==")


def run_scenario(mic_wave, ref_wave, **det_kw):
    ring_ = ec.RefRing(capacity_sec=8.0)
    ring_.push(ref_wave)
    aec = ec.BargeInAec(ref=ring_, canceller=ec.EchoCanceller(ring_, mu=0.55),
                        detector=ec.BargeInDetector(**det_kw))
    first = None
    infos = []
    for i in range(0, len(mic_wave) - FRAME + 1, FRAME):
        r = aec.feed_pcm16((np.clip(mic_wave[i:i + FRAME], -1, 1) * 32767).astype("<i2").tobytes())
        infos.append(r)
        if r["barge"] and first is None:
            first = i
    return first, infos, aec


# (a) 纯回声（模型说话 4s）：不应误触发
first, infos, aec = run_scenario(mic, ref, min_frames=4, ratio_thr=0.42, abs_thr=0.012, warmup_frames=10)
check(first is None, f"纯回声 4s 不误触发打断（{len(infos)} 帧，barge={aec.barge_ins}）")
conv_at = next((i for i, r in enumerate(infos) if r["converged"]), None)
check(conv_at is not None and conv_at * FRAME / RATE < 1.2,
      f"AEC 收敛时间 < 1.2s（第 {None if conv_at is None else conv_at} 帧）")

# (b) 第 2.0s 主人开口说话（叠加在回声上）：应在 ~100ms 内触发，且只触发一次
n2 = N
speech = synth_voice(n2, seed=22, freq=240.0)
gate = np.zeros(n2, dtype=np.float32)
start = 2 * RATE
gate[start:] = 1.0
human = speech * gate * 1.4
mic_dt = np.clip(mic + human, -1.0, 1.0)
first, infos, aec2 = run_scenario(mic_dt, ref, min_frames=4, ratio_thr=0.42, abs_thr=0.012, warmup_frames=10)
check(first is not None and abs(first - start) <= int(0.25 * RATE),
      f"双讲在第 {None if first is None else round(first / RATE, 2)}s 触发（真值 2.00s）")
if first is not None:
    fine = first - int(0.3 * RATE)
    check(all(not infos[i]["barge"] for i in range(0, max(0, fine // FRAME))),
          "双讲前无打断")
check(aec2.barge_ins >= 1, f"双讲阶段持续可检出（累计 {aec2.barge_ins} 次命中）")

# (c) 静音 / 只有底噪：不触发
sil = (0.001 * np.random.default_rng(9).standard_normal(N)).astype(np.float32)
first_s, infos_s, _ = run_scenario(sil, ref, min_frames=4, ratio_thr=0.42, abs_thr=0.012, warmup_frames=10)
check(first_s is None, "底噪不触发")

print(f"\n==== {PASS} passed, {FAIL} failed ====")
if FAIL:
    raise SystemExit(1)
