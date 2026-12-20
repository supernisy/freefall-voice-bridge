"""
voiceprint gate — 本地声纹门（提案 add-voiceprint-gate，规格域 voice-gate）。
只听主人的：句子触发前用本地声纹嵌入比对，非主人语音直接丢弃，不执行任务。

原理：resemblyzer(VoxCeleb 预训练 d-vector, CPU ~几十ms/句) 把整段语音编码成
256 维嵌入；主人在注册期录 5 句取均值作为模板，运行期算 cosine 相似度，
低于阈值判「非主人」。模型懒加载（首句时 ~1-3s），失败静默放行绝不卡主流程。

用法：
  python vp_gate.py enroll                # 引导注册：录 5 句 → voiceprint.npz
  python vp_gate.py enroll --non-owner 3  # 追加录 3 段非主人样本，自动校准阈值
  python vp_gate.py test x.wav            # 测一段音频与主人的相似度
  python vp_gate.py check                 # 查看当前声纹状态

存储：~/.freefall-bridge/voiceprint.npz（不进仓库，含 emb/threshold/元数据）。
"""
import os
import sys
import time
import wave

import numpy as np

VP_DIR = os.path.join(os.path.expanduser("~"), ".freefall-bridge")
VP_FILE = os.path.join(VP_DIR, "voiceprint.npz")
SR = 16000
MIN_SEC = 0.8          # 少于 0.8s 的段不判（太短嵌入不可靠）→ 放行走文本闸门
DEFAULT_THR = 0.62     # resemblyzer 经验值：同人 ~0.75+，异人 ~0.35-0.55

_ENCODER = None  # 懒加载单例


def _get_encoder():
    global _ENCODER
    if _ENCODER is None:
        from resemblyzer import VoiceEncoder
        _ENCODER = VoiceEncoder("cpu")
    return _ENCODER


def load_profile():
    """读注册档案。返回 None 或 dict(emb, threshold, enrolled_at, thr_note)。"""
    if not os.path.isfile(VP_FILE):
        return None
    try:
        d = np.load(VP_FILE, allow_pickle=True)
        return {"emb": d["emb"], "threshold": float(d["threshold"]),
                "enrolled_at": str(d.get("enrolled_at", "?"))}
    except Exception:
        return None


def embed(audio_f32, sr=SR):
    """float32 单声道音频 → 256 维嵌入（内部裁剪静音）。"""
    from resemblyzer import preprocess_wav
    a = np.asarray(audio_f32, dtype=np.float32)
    if sr != SR:
        idx = (np.arange(int(len(a) * SR / sr)) * sr / SR).astype(int)
        a = a[np.clip(idx, 0, len(a) - 1)]
    return _get_encoder().embed_utterance(preprocess_wav(a))


def warmup():
    """预热：提前做掉 torch/librosa 导入 + 模型加载 + 首次 embed 的一次性开销
    （真麦实测冷启动首次声纹判定要 5~10s，会把「说指令→马上说停」拖成误判无任务）。
    在桥启动时后台线程调用一次；失败静默（check 仍会走放行）。返回是否成功。"""
    try:
        from resemblyzer import preprocess_wav
        rng = np.random.default_rng(0)
        dummy = (rng.standard_normal(SR) * 0.05).astype(np.float32)  # 非静音，走完整预处理
        _get_encoder().embed_utterance(preprocess_wav(dummy))
        return True
    except Exception:
        return False


def check(audio_f32, sr=SR, profile=None):
    """声纹判定。返回 (pass: bool, sim: float, reason: str)。
    模型不可用/段太短/无档案 → 放行（宁可多听，不能把主人锁死）。"""
    prof = profile or load_profile()
    if prof is None:
        return True, 0.0, "未注册声纹"
    a = np.asarray(audio_f32, dtype=np.float32)
    if len(a) < int(MIN_SEC * SR):
        return True, 0.0, f"太短({len(a)/SR:.1f}s)不判"
    try:
        e = embed(a, sr)
    except Exception as ex:
        return True, 0.0, f"嵌入失败放行: {type(ex).__name__}"
    sim = float(np.dot(e, prof["emb"]))
    thr = prof["threshold"]
    if sim >= thr:
        return True, sim, "主人"
    return False, sim, f"低于阈值{thr:.2f}"


def save_profile(emb, threshold):
    os.makedirs(VP_DIR, exist_ok=True)
    np.savez(VP_FILE, emb=emb, threshold=threshold,
             enrolled_at=time.strftime("%Y-%m-%d %H:%M"))


# ---------------- 注册（需要真麦克风与人在场，交互式） ----------------

def _record_sentence(sec_max=6.0):
    """录一句话：检测到说话起录，说完 1.0s 连续静音即结束；返回 float32 一维或 None。"""
    import sounddevice as sd
    frame = int(SR * 0.03)
    thr = 0.010
    chunks = []
    st = {"spoke": False, "silent": 0, "done": False}

    def cb(indata, frames, t, status):
        chunks.append(indata.copy())
        rms = float(np.sqrt((indata ** 2).mean()))
        if rms > thr:
            st["spoke"] = True
            st["silent"] = 0
        elif st["spoke"]:
            st["silent"] += frames
            if st["silent"] > SR * 1.0:
                st["done"] = True

    with sd.InputStream(samplerate=SR, channels=1, dtype="float32",
                        blocksize=frame, callback=cb):
        t0 = time.time()
        while not st["done"] and time.time() - t0 < sec_max + 5:
            time.sleep(0.05)
    if not st["spoke"]:
        return None
    return np.concatenate(chunks, axis=0).reshape(-1)


def cmd_enroll(non_owner=0):
    prof = load_profile()
    if prof is not None:
        r = input(f"已有注册({prof.get('enrolled_at')})，重新注册将覆盖，回车继续 / Ctrl+C 取消：")
    print("== 主人注册：请用你平时对它说话的姿势/距离/音量 ==")
    print("   每句随意说（如今天天气不错/帮我打开计算器），说完停 1 秒自动进下一句")
    embs = []
    for i in range(5):
        while True:
            print(f"  第 {i+1}/5 句，请说话...", flush=True)
            a = _record_sentence()
            if a is None or len(a) < SR:
                print("  没听到声音，重来")
                continue
            try:
                embs.append(embed(a.reshape(-1)))
                print(f"  OK ({len(a)/SR:.1f}s)")
                break
            except Exception as ex:
                print(f"  处理失败: {ex}，重来")
    mean_emb = np.mean(embs, axis=0)
    mean_emb /= np.linalg.norm(mean_emb) + 1e-9
    # 主人内部离散度 → 阈值下界参考
    sims = [float(np.dot(e, mean_emb)) for e in embs]
    thr = DEFAULT_THR
    note = f"默认{DEFAULT_THR}"
    if non_owner > 0:
        print(f"== 非主人样本：请让旁人/电视/其他声源说话，录 {non_owner} 段 ==")
        no_sims = []
        for i in range(non_owner):
            print(f"  非主人段 {i+1}/{non_owner}，请说话...", flush=True)
            a = _record_sentence()
            if a is None or len(a) < SR:
                print("  没听到，跳过")
                continue
            e = embed(a.reshape(-1))
            no_sims.append(float(np.dot(e, mean_emb)))
            print(f"  相似度 {no_sims[-1]:.3f}")
        if no_sims:
            hi = max(no_sims)
            lo = min(sims)
            if hi >= lo:
                print("  ⚠ 非主人相似度过高，与主人不可分，保持默认阈值")
            else:
                thr = round((lo + hi) / 2, 3)
                note = f"校准: 主人min={lo:.3f} 非主人max={hi:.3f}"
    save_profile(mean_emb, thr)
    print(f"✅ 已保存 {VP_FILE}")
    print(f"   主人句相似度: {['%.3f' % s for s in sims]}")
    print(f"   阈值: {thr} ({note})")
    print("   voice_bridge.py 启动即生效；--voiceprint off 可临时关闭")


def cmd_test(path):
    prof = load_profile()
    if prof is None:
        print("未注册。先跑: python vp_gate.py enroll")
        return 1
    with wave.open(path, "rb") as w:
        assert w.getframerate() == SR and w.getnchannels() == 1, "需 16k 单声道 wav"
        a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32767
    ok, sim, why = check(a, profile=prof)
    print(f"{path}: sim={sim:.3f} thr={prof['threshold']} → {'放行' if ok else '拦截'} ({why})")
    return 0


def cmd_check():
    prof = load_profile()
    if prof is None:
        print(f"未注册（{VP_FILE} 不存在）。先跑: python vp_gate.py enroll")
        return 1
    print(f"已注册: {prof['enrolled_at']}  阈值={prof['threshold']:.3f}  维度={len(prof['emb'])}")
    return 0


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="本地声纹门（注册/测试/状态）")
    ap.add_argument("cmd", choices=["enroll", "test", "check"])
    ap.add_argument("wav", nargs="?", help="test 用：wav 路径(16k mono)")
    ap.add_argument("--non-owner", type=int, default=0, help="注册时追加录的非主人段数")
    args = ap.parse_args()
    if args.cmd == "enroll":
        cmd_enroll(args.non_owner)
    elif args.cmd == "test":
        if not args.wav:
            print("test 需要 wav 路径"); sys.exit(1)
        sys.exit(cmd_test(args.wav))
    else:
        sys.exit(cmd_check())
