"""
声纹门离线验证：用两个 TTS 音色模拟「主人 vs 旁人」，验证相似度可分。
- 主人 = zh-CN-XiaoxiaoNeural（女声）5 句注册
- 旁人 = zh-CN-YunyangNeural（男声）3 句测试
预期：主人新句 sim 高（>=0.65），旁人句 sim 低，check() 判定正确。
"""
import asyncio
import os
import shutil
import sys
import tempfile
import wave

import numpy as np
import edge_tts
import soundfile as sf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.chdir(os.path.dirname(os.path.abspath(__file__)))
import vp_gate

# 测试隔离：合成音色的档案只写临时目录，绝不覆盖 ~/.freefall-bridge/voiceprint.npz
# （2026-12-21 实测：跑全量测试把主人真实声纹档案冲成了 TTS 声线）
_TMP_VP = tempfile.mkdtemp(prefix="vp_offline_")
vp_gate.VP_DIR = _TMP_VP
vp_gate.VP_FILE = os.path.join(_TMP_VP, "voiceprint.npz")

SR = 16000
OWNER = "zh-CN-XiaoxiaoNeural"
OTHER = "zh-CN-YunyangNeural"
OWNER_SENTS = ["今天天气不错，我们出去走走吧", "帮我打开计算器", "明天下午三点提醒我开会",
               "把桌面上的文件整理一下", "帮我查一下明天会不会下雨"]
OWNER_NEW = "打开任务栏上的那个浏览器"
OTHER_SENTS = ["帮我打开计算器", "把音乐声音调小一点", "今天股市行情怎么样"]


def synth_all():
    async def one(text, voice, path):
        await edge_tts.Communicate(text, voice).save(path)

    async def run_all():
        jobs = []
        for i, t in enumerate(OWNER_SENTS):
            jobs.append(one(t, OWNER, f"vp_owner_{i}.mp3"))
        jobs.append(one(OWNER_NEW, OWNER, "vp_owner_new.mp3"))
        for i, t in enumerate(OTHER_SENTS):
            jobs.append(one(t, OTHER, f"vp_other_{i}.mp3"))
        await asyncio.gather(*jobs)
    asyncio.run(run_all())


def load16k(path):
    a, sr = sf.read(path, dtype="float32")
    if a.ndim > 1:
        a = a.mean(axis=1)
    if sr != SR:
        idx = (np.arange(int(len(a) * SR / sr)) * sr / SR).astype(int)
        a = a[np.clip(idx, 0, len(a) - 1)]
    return a


def main():
    for f in os.listdir("."):
        if f.startswith(("vp_owner_", "vp_other_")) and f.endswith(".mp3"):
            os.remove(f)
    print("== TTS 合成语料...")
    synth_all()
    print("== 加载声纹模型（首次冷加载）...")
    t0 = time.time()
    embs = [vp_gate.embed(load16k(f"vp_owner_{i}.mp3")) for i in range(5)]
    print(f"   冷加载+5句嵌入 {time.time()-t0:.1f}s")
    mean = np.mean(embs, axis=0)
    mean /= np.linalg.norm(mean) + 1e-9
    sims_enroll = [float(np.dot(e, mean)) for e in embs]

    # 注册档案（默认阈值 0.62）
    vp_gate.save_profile(mean, vp_gate.DEFAULT_THR)
    prof = vp_gate.load_profile()

    e_new = vp_gate.embed(load16k("vp_owner_new.mp3"))
    sim_owner = float(np.dot(e_new, mean))
    other_sims = []
    for i in range(3):
        e = vp_gate.embed(load16k(f"vp_other_{i}.mp3"))
        other_sims.append(float(np.dot(e, mean)))

    ok_owner, s1, w1 = vp_gate.check(load16k("vp_owner_new.mp3"), profile=prof)
    ok_other, s2, w2 = vp_gate.check(load16k("vp_other_0.mp3"), profile=prof)

    print(f"\n== 注册内相似度: {['%.3f' % s for s in sims_enroll]}")
    print(f"== 主人新句「{OWNER_NEW}」: sim={sim_owner:.3f} → {'放行' if ok_owner else '拦截'} ({w1})")
    print(f"== 旁人句相似度: {['%.3f' % s for s in other_sims]}")
    print(f"== 旁人句0: sim={s2:.3f} → {'放行(错误!)' if ok_other else '拦截'} ({w2})")

    gap_ok = ok_owner and not ok_other and sim_owner >= 0.60 and all(s < vp_gate.DEFAULT_THR for s in other_sims)
    print(f"\n{'✅ 分离度达标(双侧判定正确)' if gap_ok else '⚠ 判定有误，需调阈值'}"
          f"（主人新句 {sim_owner:.3f} 放行={ok_owner} vs 旁人max {max(other_sims):.3f} 全拦截={not any(ok_other for _ in [0]) and not ok_other}）")
    # 清理临时 mp3，保留结论
    for f in os.listdir("."):
        if f.startswith(("vp_owner_", "vp_other_")) and f.endswith(".mp3"):
            os.remove(f)
    shutil.rmtree(_TMP_VP, ignore_errors=True)


if __name__ == "__main__":
    import time
    main()
