"""KWS 测试语料合成：edge-tts 产 mp3 → 16k 单声道 wav（含静音拼接场景）。
用法：python make_kws_wavs.py   （需要 edge-tts / soundfile）
"""
import asyncio, os
import numpy as np
import soundfile as sf

SR = 16000
HERE = os.path.dirname(os.path.abspath(__file__))

JOBS = [
    ("电脑，打开记事本", "kws_wake_open"),
    ("电脑", "kws_wake_only"),
    ("打开记事本", "kws_neg_open"),
    ("小助手，打开记事本", "kws_neg_asst"),
    ("小电脑是什么东西", "kws_neg_xdn"),
    ("今天天气真不错，我们出去走走吧", "kws_neg_chat"),
]

def load16(path):
    d, sr = sf.read(path, dtype="float32")
    if d.ndim > 1:
        d = d.mean(axis=1)
    if sr != SR:
        idx = np.arange(int(len(d) * SR / sr)) * sr / SR
        d = np.interp(idx, np.arange(len(d)), d).astype(np.float32)
    return d

async def main():
    import edge_tts
    segs = {}
    for text, name in JOBS:
        mp3 = os.path.join(HERE, name + ".mp3")
        if not os.path.isfile(mp3):
            await edge_tts.Communicate(text, "zh-CN-XiaoxiaoNeural").save(mp3)
        wav = load16(mp3)
        sf.write(os.path.join(HERE, name + ".wav"), wav, SR, subtype="PCM_16")
        segs[name] = wav
        print(f"ok {name}.wav {len(wav)/SR:.2f}s")
    # 拼接场景：唤醒词单独成句 → 停顿 1.5s → 指令（测试本地 KWS 拼接窗口）
    sil = np.zeros(int(SR * 1.5), dtype=np.float32)
    join = np.concatenate([segs["kws_wake_only"], sil, segs["kws_neg_open"]])
    sf.write(os.path.join(HERE, "kws_wake_join.wav"), join, SR, subtype="PCM_16")
    print(f"ok kws_wake_join.wav {len(join)/SR:.2f}s")
    # 拼接场景：先后一段闲聊（应本地全拦）→ 停 1s → 唤醒+指令（应只推后半段）
    gap = np.zeros(int(SR * 1.0), dtype=np.float32)
    mix = np.concatenate([segs["kws_neg_chat"], gap, segs["kws_wake_open"]])
    sf.write(os.path.join(HERE, "kws_neg_then_wake.wav"), mix, SR, subtype="PCM_16")
    print(f"ok kws_neg_then_wake.wav {len(mix)/SR:.2f}s")

if __name__ == "__main__":
    asyncio.run(main())
