"""add-local-kws-wake 单测：拼音关键词映射 + KwsGate 命中/拦截 + 开窗判定 + 配置优先级。"""
import argparse
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

import voice_bridge as vb
from kws_gate import KwsGate, load_tokens, find_model_dir, word_to_keyword

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += (not cond)


# ---------- 1. 唤醒词 → sherpa 拼音关键词 ----------
d = find_model_dir()
chk(d is not None and os.path.basename(d).startswith("sherpa-onnx-kws-"), f"模型目录定位 → {d}")
toks = load_tokens(os.path.join(d, "tokens.txt")) if d else set()
if toks:
    chk(word_to_keyword("电脑", toks) == "d iàn n ǎo @电脑", f"电脑 → {word_to_keyword('电脑', toks)}")
    chk(word_to_keyword("小助手", toks) == "x iǎo zh ù sh ǒu @小助手", "小助手 → 拼音单元拆分")
    chk(word_to_keyword("小爱同学", toks) == "x iǎo ài t óng x ué @小爱同学", "小爱同学 → 拼音单元拆分")
    chk(word_to_keyword("", toks) is None, "空词 → None")
    chk(word_to_keyword("hello", toks) is None, "非中文/拆不出 → None（走文本门）")
    chk(word_to_keyword("电脑", {"d", "iàn"}) is None, "缺韵母单元 → None")

# ---------- 2. 降级路径 ----------
g0 = KwsGate(["电脑"], model_dir=os.path.join(HERE, "__no_model__"))
chk(not g0.ok and "模型缺失" in g0.why, f"模型缺失 → ok=False({g0.why})")
chk(g0.accept([0.0] * 1280) == [], "未就绪 accept → 空")
g1 = KwsGate([], model_dir=d)
chk(not g1.ok and "无唤醒词" in g1.why, f"无唤醒词 → ok=False({g1.why})")

# ---------- 3. KwsGate 离线命中/拦截（TTS 语料，make_kws_wavs.py 生成） ----------
if d and os.path.isfile(os.path.join(HERE, "kws_wake_open.wav")):
    import soundfile as sf

    def run_hits(gate, path):
        a, _ = sf.read(path, dtype="float32")
        hits = []
        for j in range(0, len(a), 1280):
            h = gate.accept(a[j:j + 1280])
            if h:
                hits.append(h)
        return hits

    g = KwsGate(["电脑"])
    chk(g.ok, f"KwsGate 初始化 ok({g.why})")
    chk(run_hits(g, "kws_wake_open.wav") == [["电脑"]], "「电脑，打开记事本」→ 命中电脑")
    chk(run_hits(g, "kws_wake_only.wav") == [["电脑"]], "「电脑」单独 → 命中电脑")
    chk(run_hits(g, "kws_wake_join.wav") == [["电脑"]], "「电脑…打开记事本」→ 命中一次")
    chk(run_hits(g, "kws_neg_open.wav") == [], "「打开记事本」→ 不命中（本地拦截）")
    chk(run_hits(g, "kws_neg_asst.wav") == [], "「小助手，打开记事本」→ 单词表不命中")
    chk(run_hits(g, "kws_neg_chat.wav") == [], "闲聊 → 不命中")
    gm = KwsGate(["电脑", "小助手"])
    chk(run_hits(gm, "kws_neg_asst.wav") == [["小助手"]], "多词表「小助手，打开记事本」→ 命中小助手")
    chk(run_hits(gm, "kws_neg_open.wav") == [], "多词表下「打开记事本」仍不命中")
else:
    chk(True, "跳过语料命中用例（模型或语料未就绪）")

# ---------- 4. 放行开窗判定（执行中 / 跟进窗口 / 拼接窗口 / 启动冷窗） ----------
args = argparse.Namespace()
b = vb.Bridge(args)
now = time.time()
chk(b._kws_open(now) is False, "启动初始未开窗（非跟进状态）")
b.busy = True
chk(b._kws_open(now) is True, "执行中开窗（听停止词）")
b.busy = False
b.last_end = now
chk(b._kws_open(now + 5) is True, "任务后跟进窗口内开窗")
chk(b._kws_open(now + vb.FOLLOWUP_SEC + 1) is False, "跟进窗口过期关闭")
b.last_end = now - vb.FOLLOWUP_SEC - 5  # 排除跟进窗口干扰
b.kws_join_until = now + 10
chk(b._kws_open(now + 3) is True, "KWS 命中后拼接窗口开窗")
chk(b._kws_open(now + 11) is False, "拼接窗口过期关闭")

# ---------- 5. 配置优先级（命令行 > bridge.toml > 默认） ----------
def mk_args(**kw):
    a = argparse.Namespace(dry_run=False, wav=None, wav2=None, wav_mic=False, wake=None,
                           followup_sec=None, wake_join_sec=None, stop_words=None,
                           no_vad=False, vad_thr=None, vp=True, vp_thr=None, mem=False,
                           stop_instant=True, stop_buffer=0.4, fake_busy=0,
                           no_log=True, log_dir="logs", kws=None, kws_thr=None,
                           kws_score=None, kws_model=None)
    for k, v in kw.items():
        setattr(a, k, v)
    return a


eff = vb.apply_settings(mk_args(), {})
chk(eff["kws"] == "on" and eff["kws_thr"] == 0.25, f"默认 → kws=on thr=0.25 ({eff['kws']},{eff['kws_thr']})")
eff = vb.apply_settings(mk_args(), {"kws": "off", "kws_thr": 0.4, "kws_score": 2.0})
chk(eff["kws"] == "off" and eff["kws_thr"] == 0.4, "toml 覆盖 → off/0.4")
eff = vb.apply_settings(mk_args(kws="on", kws_thr=0.3), {"kws": "off", "kws_thr": 0.4})
chk(eff["kws"] == "on" and eff["kws_thr"] == 0.3, "命令行覆盖 toml → on/0.3")
eff = vb.apply_settings(mk_args(), {"kws": "false"})
chk(eff["kws"] == "off", "false 也认作 off")
cfg, _ = vb.load_bridge_config()
chk(cfg.get("kws") == "on" and cfg.get("kws_thr") == 0.25, "仓库 bridge.toml 含 kws 配置")

print(f"\n--- {passed} pass / {failed} fail")
sys.exit(0 if failed == 0 else 1)
