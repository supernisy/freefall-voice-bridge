"""真机 AEC 台架（add-realtime-aec）：扬声器放「电脑」语音 + 麦克风实录，量 ERLE 与误/漏打断。

用法（会真的从扬声器出声，几秒钟）：
  python aec_bench.py                          # 纯回声：播 runs/chat_short.wav（24k 重采样），看 ERLE + 是否误触发
  python aec_bench.py --barge                  # 播 1.5s 后扬声器再叠一段「主人」语音（不进参考）→ 看能否打断
  python aec_bench.py --aec-wav a.wav --human-wav b.wav --barge-after 1.5

原理和线上一致：PcmSpeaker 播 24k PCM 时 on_ref 把每块喂给 BargeInAec 当参考；
麦克风 16k 帧喂 feed_pcm16 → 残差/ERLE/打断判定都记下来。
"""
import argparse
import sys
import threading
import time
import wave

import numpy as np

import echo_cancel as ec
import realtime_chat as rtc


def load_wav_float(path, target_rate=24000):
    with wave.open(path, "rb") as w:
        rate, ch, sw, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
        raw = w.readframes(n)
    if sw != 2:
        raise SystemExit(f"{path}: 只支持 16bit wav")
    arr = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        arr = arr.reshape(-1, ch)[:, 0]
    if rate != target_rate:
        arr = ec.resample_linear(arr, rate, target_rate)
    return arr.astype(np.float32)


def to_pcm16(arr):
    return (np.clip(arr, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--aec-wav", default="runs/chat_short.wav", help="电脑说的话（参考信号）")
    ap.add_argument("--human-wav", default="runs/chat_2turn.wav", help="--barge 时叠加的「主人」话")
    ap.add_argument("--barge", action="store_true", help="叠加主人语音测打断")
    ap.add_argument("--barge-after", type=float, default=1.5, help="播多久后插入主人语音（秒）")
    ap.add_argument("--barge-sec", type=float, default=2.2, help="主人语音时长（秒）")
    ap.add_argument("--volume", type=float, default=1.0, help="播放音量系数")
    ap.add_argument("--out", default="", help="把逐帧统计存 JSON 路径（可选）")
    ap.add_argument("--mic-device", default=None, help="麦克风设备号（默认系统默认）")
    ap.add_argument("--out-device", default=None, help="扬声器设备号（默认系统默认）")
    args = ap.parse_args()

    pc_audio = load_wav_float(args.aec_wav, 24000) * args.volume
    human_audio = load_wav_float(args.human_wav, 24000) * args.volume
    human_audio = human_audio[: int(args.barge_sec * 24000)]
    print(f"[台架] 电脑语音 {len(pc_audio)/24000:.2f}s（{args.aec_wav}）"
          + (f" ｜ 主人插话 {len(human_audio)/24000:.2f}s @ {args.barge_after:.1f}s" if args.barge else ""),
          flush=True)

    aec = ec.BargeInAec()
    speaker = rtc.PcmSpeaker(rate=24000, write=None, on_ref=aec.push_ref)
    if args.out_device is not None:
        import sounddevice as sd0
        sd0.default.device = [sd0.default.device[0], int(args.out_device)]
    rows = []
    stop = threading.Event()
    t0 = time.monotonic()
    human_started = [None]
    human_stop = threading.Event()

    human_stream = [None]

    def play_human():
        import sounddevice as sd
        try:
            stream = sd.OutputStream(samplerate=24000, channels=1, dtype="float32", latency="low")
            human_stream[0] = stream
            stream.start()
            human_started[0] = time.monotonic() - t0
            arr = human_audio.reshape(-1, 1)
            stream.write(arr)
            time.sleep(0.25)
            stream.stop()
            stream.close()
        except Exception as e:
            print(f"[台架] 主人语音播放失败：{type(e).__name__}: {e}", flush=True)

    def mic_cb(indata, frames, tinfo, status):
        if stop.is_set():
            return
        try:
            x = np.clip(indata[:, 0], -1.0, 1.0).astype(np.float32)
            pcm = (x * 32767.0).astype("<i2").tobytes()
            v = aec.feed_pcm16(pcm)
            rows.append({
                "t": round(time.monotonic() - t0, 3),
                "mic_rms": round(v["mic_rms"], 5),
                "res_rms": round(v["rms"], 5),
                "ratio": round(v["ratio"], 4),
                "erle_db": round(v["erle_db"], 2),
                "delay_ms": None if v["delay_ms"] is None else round(v["delay_ms"], 1),
                "conv": bool(v["converged"]),
                "barge": bool(v["barge"]),
            })
        except Exception as e:
            print(f"[台架] mic_cb 异常：{type(e).__name__}: {e}", flush=True)

    import sounddevice as sd
    speaker.start()
    micdev = args.mic_device
    if isinstance(micdev, str) and micdev.isdigit():
        micdev = int(micdev)
    stream = sd.InputStream(samplerate=16000, channels=1, dtype="float32", callback=mic_cb,
                            device=micdev)
    stream.start()
    print("[台架] 麦克风已开，开始播放…", flush=True)

    pcm = to_pcm16(pc_audio)
    block = 1440 * 2   # 60ms @24k bytes
    # 按真实节奏推块（PcmSpeaker 内部阻塞写，push 满了会排队；一次性 push 全部也可以排队播放）
    speaker.push(pcm)

    killer = threading.Timer(args.barge_after, play_human) if args.barge else None
    if killer:
        killer.start()

    # 等播放结束（speaker.busy 变 False）+ 0.8s 尾巴
    deadline = time.monotonic() + len(pc_audio) / 24000 + 3.0
    while time.monotonic() < deadline and speaker.busy():
        time.sleep(0.05)
    time.sleep(0.8)
    stop.set()
    time.sleep(0.15)
    try:
        stream.stop()
        stream.close()
    except Exception:
        pass
    speaker.close()

    # ---- 汇总 ----
    in_echo = [r for r in rows if r["mic_rms"] >= 0.02]
    conv_rows = [r for r in in_echo if r["conv"]]
    barges = [r for r in rows if r["barge"]]
    delays = [r["delay_ms"] for r in rows if r["delay_ms"] is not None]
    print(f"\n[台架] 共 {len(rows)} 帧（有声 {len(in_echo)}），麦克风峰值 RMS {max((r['mic_rms'] for r in rows), default=0):.4f}")
    if delays:
        print(f"[台架] 延迟估计 {delays[0]:.0f}ms（末值 {delays[-1]:.0f}ms）")
    if conv_rows:
        steady = conv_rows[len(conv_rows) // 3:] if len(conv_rows) > 3 else conv_rows
        erles = np.array([r["erle_db"] for r in steady])
        ratios = np.array([r["ratio"] for r in steady])
        print(f"[台架] 收敛 {len(conv_rows)}/{len(in_echo)} 帧；稳态 ERLE 中位 {np.median(erles):.1f}dB "
              f"(max {erles.max():.1f}) · 残差占比中位 {np.median(ratios):.3f}")
        first_conv = next((r["t"] for r in rows if r["conv"]), None)
        print(f"[台架] 首次收敛时刻 {first_conv}s")
    else:
        print("[台架] 从未收敛（AEC 不生效 → 不判打断）")
    print(f"[台架] 打断判定命中 {len(barges)} 帧" + (f"；首命中 t={barges[0]['t']}s"
          + (f"（主人语音开始于 {human_started[0]}s）" if human_started[0] else "") if barges else ""))
    if barges and args.barge:
        print(f"[台架] 打断响应延迟：{barges[0]['t'] - human_started[0]:.2f}s（主人开口→判定）")
    if args.out:
        import json
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False)
        print(f"[台架] 逐帧 JSON 已存 {args.out}")


if __name__ == "__main__":
    main()
