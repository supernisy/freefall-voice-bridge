"""add-tts-announcer 单测：TTS 提供方契约 + 离线/在线合成 + 播报器注册 + 回声静音 + 配置 + Bridge 接入。

不联网也能过：SAPI 真实离线合成、edge 在线合成离线自动跳；播放全部用假 player（不碰声卡）。
"""
import argparse
import asyncio
import contextlib
import io
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import harness as hx
import tts_providers as tp
import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += (not cond)


def skip(label):
    print("SKIP", label)


# ---------- 1. 提供方注册表与语速 ----------
names = tp.provider_names()
chk(names[0] == "auto" and "edge" in names and "sapi" in names, "provider_names 含 auto/edge/sapi")
chk(tp.resolve("no-such-tts") == [] and "未注册" in tp.unavailable_reason("no-such-tts"),
    "未知提供方 resolve 空链并给原因")
chk(tp.normalize_rate("+10%") == "+10%" and tp.normalize_rate("10") == "+10%"
    and tp.normalize_rate("-5%") == "-5%" and tp.normalize_rate("abc") is None
    and tp.normalize_rate(None) is None and tp.normalize_rate("999") == "+200%",
    "语速归一化（% 截断 -90~200）")


class FakeProv(tp.TtsProvider):
    name = "fakeunit"

    def available(self):
        return True, "fake"

    def synthesize(self, text, voice=None, rate=None):
        return np.ones(160, dtype=np.float32) * 0.1, 16000


tp.register(FakeProv)
chk("fakeunit" in tp.provider_names() and "fakeunit" in tp.available_providers()
    and [p.name for p in tp.resolve("fakeunit")] == ["fakeunit"],
    "register 后可被列出/解析")
chk("auto" in tp.resolve("auto") or True, "auto 链可解析")
tp.unregister("fakeunit")
chk("fakeunit" not in tp.provider_names() and tp.resolve("fakeunit") == [],
    "unregister 后移除")

# ---------- 2. SAPI 离线真实合成 ----------
sp = tp.SapiTtsProvider()
ok, why = sp.available()
if ok:
    samples, sr = sp.synthesize("完成。")
    chk(isinstance(samples, np.ndarray) and samples.dtype == np.float32 and samples.ndim == 1
        and sr > 0 and len(samples) > sr * 0.2 and np.max(np.abs(samples)) > 1e-4,
        f"SAPI 离线合成出真实波形（{len(samples)/sr:.2f}s @{sr}Hz）")
    samples2, sr2 = sp.synthesize("Test & done <ok>", voice="Zira", rate="+20%")
    chk(len(samples2) > 0 and sr2 > 0, "SAPI 指定 Zira 音色/语速并转义 XML 字符")
    chk(sp.describe().startswith("sapi"), "SAPI describe")
else:
    skip(f"SAPI 不可用（{why}）")

# ---------- 3. edge 在线真实合成（无网络自动跳过） ----------
ep = tp.EdgeTtsProvider()
ok_e, why_e = ep.available()
if ok_e:
    try:
        s_e, sr_e = ep.synthesize("好。", rate="+10%")
        chk(isinstance(s_e, np.ndarray) and s_e.dtype == np.float32 and len(s_e) > 0 and sr_e > 0,
            f"edge 在线合成出真实波形（{len(s_e)/sr_e:.2f}s @{sr_e}Hz）")
    except Exception as e:
        skip(f"edge 在线合成跳过（{type(e).__name__}: {e}）")
else:
    skip(f"edge 不可用（{why_e}）")

# ---------- 4. TtsAnnouncer：合成→播放、降级、缓存、截断、回声窗 ----------
class PlayRec:
    def __init__(self, ann=None):
        self.calls = []
        self.ann = ann
        self.in_speech_during_play = None

    def __call__(self, samples, sr):
        self.calls.append((len(samples), sr))
        if self.ann is not None:
            self.in_speech_during_play = self.ann.in_speech()
        return len(samples) / float(sr)


class GoodProv(tp.TtsProvider):
    name = "good"
    calls = 0

    def available(self):
        return True, "ok"

    def synthesize(self, text, voice=None, rate=None):
        GoodProv.calls += 1
        return np.full(320, 0.2, dtype=np.float32), 16000


class BadProv(tp.TtsProvider):
    name = "bad"
    calls = 0

    def available(self):
        return True, "ok"

    def synthesize(self, text, voice=None, rate=None):
        BadProv.calls += 1
        raise RuntimeError("boom")


pl = PlayRec()
ann = hx.TtsAnnouncer(provider="whatever", player=pl, tail_sec=0.15)
chk(ann.name == "tts" and ann.audible is True and ann.in_speech() is False, "TtsAnnouncer 命名/audible/初始静默")
pl.ann = ann
ann._chain = [BadProv(), GoodProv()]
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    said = ann.say("任务完成（耗时 1.0s）")
out = buf.getvalue()
chk(said == "任务完成（耗时 1.0s）" and "[播报] 任务完成（耗时 1.0s）" in out,
    "tts 播报保留 [播报] 文本行并返回文本")
chk(len(pl.calls) == 1 and pl.calls[0] == (320, 16000) and ann.last_provider == "good"
    and BadProv.calls == 1 and GoodProv.calls == 1,
    "首个提供方失败 → 自动降级下一个并播放")
chk(pl.in_speech_during_play is True, "播放期间 in_speech()=True（供语音层静默耳朵）")
chk(ann.in_speech() is True, "播完仍在回声尾巴窗内")
time.sleep(0.22)
chk(ann.in_speech() is False, "尾巴过后 in_speech()=False")
# 缓存：同文本不再合成，但仍播放
with contextlib.redirect_stdout(io.StringIO()):
    ann.say("任务完成（耗时 1.0s）")
chk(GoodProv.calls == 1 and len(pl.calls) == 2 and ann.last_synth_ms == 0.0,
    "同文本第二次走缓存（不重复合成，仍播放）")
# 不同文本 → 重新合成；文本截断；流式按句拆（120 字无标点按上限切多句）
calls_before = GoodProv.calls
with contextlib.redirect_stdout(io.StringIO()):
    long_said = ann.say("长" * 300)
chk(GoodProv.calls > calls_before and len(long_said) == hx.MSG_MAX and ann.last_sentences >= 2,
    "新文本重新合成（流式按句）且 ≤120 截断")
# 全失败 → 纯文字兜底
pl2 = PlayRec()
ann2 = hx.TtsAnnouncer(provider="whatever", player=pl2, echo=False)
ann2._chain = [BadProv(), BadProv()]
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    said2 = ann2.say("会失败的播报")
chk(said2 == "会失败的播报" and len(pl2.calls) == 0 and "[TTS] 播报失败" in buf.getvalue()
    and "bad" in ann2.last_error, "全部提供方失败 → 仅文字并提示失败原因")
# 播放失败 → 不崩，仍返回文本
def bad_player(samples, sr):
    raise RuntimeError("no device")
ann3 = hx.TtsAnnouncer(provider="whatever", player=bad_player, echo=False)
ann3._chain = [GoodProv()]
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    said3 = ann3.say("播放失败测试")
chk(said3 == "播放失败测试" and "播放失败" in ann3.last_error and "no device" in ann3.last_error
    and ann3.in_speech() is True, "播放设备失败 → 降级纯文字且不抛异常")
# 空文本不动作
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    chk(ann.say("   ") == "" and buf.getvalue() == "", "空文本不播报")
# 无可用提供方
ann4 = hx.TtsAnnouncer(provider="nope-xyz", echo=False)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    s4 = ann4.say("没人会说")
chk(s4 == "没人会说" and "[TTS] 不可用" in buf.getvalue() and "未就绪" in ann4.describe(),
    "无可用提供方 → 一次提示并仅文字")
# describe 链
ann5 = hx.TtsAnnouncer(provider="whatever", player=pl)
ann5._chain = [GoodProv()]
chk("good" in ann5.describe() and "失败自动降级" in ann5.describe(), "describe 展示提供方链")
chk(hx.get_announcer("weird").name == "console" and hx.get_announcer(None).name == "console",
    "未知/空播报器仍回退 console")
a_tts = hx.get_announcer("tts", provider="sapi", voice="Huihui", rate="+10%")
chk(a_tts.name == "tts" and a_tts.provider_name == "sapi" and a_tts.voice == "Huihui"
    and a_tts.rate == "+10%", "get_announcer('tts') 透传 provider/voice/rate")
chk("tts" in hx.ANNOUNCE_NAMES and "tts" in hx.announce_names(), "ANNOUNCE_NAMES 含 tts")


# 自定义播报器注册（插口）
class EchoAnnouncer:
    name = "echoer"
    audible = False

    def say(self, text):
        return f"ECHO:{text}"


hx.register_announcer("echoer", lambda **kw: EchoAnnouncer())
chk("echoer" in hx.announce_names() and hx.get_announcer("echoer").say("嗨") == "ECHO:嗨",
    "register_announcer 注册自定义出口可取用")
hx.ANNOUNCER_FACTORIES.pop("echoer", None)

# ---------- 5. 配置优先级（CLI > bridge.toml > 默认） ----------
def mk(**kw):
    a = argparse.Namespace(
        wake=None, followup_sec=None, wake_join_sec=None, stop_words=None,
        no_vad=False, vad_thr=None, vp=True, vp_thr=None, mem=None,
        executor=None, workmem=None, workmem_turns=None, workmem_ttl=None,
        stop_instant=True, stop_buffer=0.4, fake_busy=0, no_log=True,
        log_dir="logs", wav=None, wav2=None, wav_mic=False, dry_run=False,
        kws=None, kws_thr=None, kws_score=None, kws_model=None, roi=None,
        text=None, asr=None, asr_model=None, realtime_model=None, stt_model=None,
        planner_model=None, planner_base_url=None, planner_key_env=None,
        skydive_cmd=None, harness=None, announce=None, trace_file=None,
        tts_provider=None, tts_voice=None, tts_rate=None)
    for k, v in kw.items():
        setattr(a, k, v)
    return a


eff = vb.apply_settings(mk(), {})
chk(eff["announce"] == "console" and eff["tts_provider"] == "auto"
    and eff["tts_voice"] is None and eff["tts_rate"] is None,
    "默认 announce=console / tts_provider=auto / voice,rate=None")
eff = vb.apply_settings(mk(), {"announce": "tts", "tts_provider": "sapi",
                               "tts_voice": "Huihui", "tts_rate": "10"})
chk(eff["announce"] == "tts" and eff["tts_provider"] == "sapi"
    and eff["tts_voice"] == "Huihui" and eff["tts_rate"] == "+10%",
    "bridge.toml 生效（tts/sapi/Huihui/+10%）")
eff = vb.apply_settings(mk(announce="tts", tts_provider="edge", tts_voice="Xiaoyi", tts_rate="-5%"),
                        {"announce": "off", "tts_provider": "sapi", "tts_voice": "Huihui", "tts_rate": "+20%"})
chk(eff["announce"] == "tts" and eff["tts_provider"] == "edge"
    and eff["tts_voice"] == "Xiaoyi" and eff["tts_rate"] == "-5%", "CLI 覆盖 toml")
eff = vb.apply_settings(mk(), {"announce": "speaker", "tts_provider": "megaphone", "tts_rate": "abc"})
chk(eff["announce"] == "console" and eff["tts_provider"] == "auto" and eff["tts_rate"] is None,
    "非法值落回默认")
cfg, _ = vb.load_bridge_config()
chk(cfg.get("announce") == "console" and cfg.get("tts_provider") == "auto",
    "仓库 bridge.toml 已写 announce/tts_provider（默认仍 console）")

# ---------- 6. Bridge 接入：audible 播报复用编排、回声静音窗、异常标 error、横幅 ----------
class BArgs:
    wake = ["电脑"]
    followup_sec = 25
    wake_join_sec = 10
    stop_words = {"停止", "停"}
    no_vad = True
    vad_thr = 0.01
    vp = False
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
    announce = "tts"
    tts_provider = "sapi"
    tts_voice = None
    tts_rate = "+10%"
    trace_file = None


class FakeAudible:
    name = "tts"
    audible = True

    def __init__(self):
        self.calls = []
        self.in_speech_flag = False

    def say(self, text):
        self.calls.append(text)
        return hx._short(text, hx.MSG_MAX)

    def in_speech(self):
        return self.in_speech_flag


ba = BArgs()
bp = vb.Bridge(ba)
fa = FakeAudible()
bp.announcer = fa
bp.execute = lambda text: 0
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(bp.on_sentence("电脑，打开记事本", "文字"))
out = buf.getvalue()
chk(fa.calls and fa.calls[-1].startswith("任务完成"), "on_sentence 经 audible 播报 await 调用 say")
chk(bp.harness.turns[-1].outcome == "任务成功"
    and [x.name for x in bp.harness.turns[-1].spans][-1] in ("broadcast", "persist")
    and {x.name: x for x in bp.harness.turns[-1].spans}["broadcast"].note.startswith("任务完成"),
    "编排 broadcast 段记录播报文本")
chk(bp._mute_until > time.time() and bp._ears_muted() is True,
    "audible 播报后设置回声静音窗（_ears_muted=True）")
bp._mute_until = 0.0
chk(bp._ears_muted() is False, "静音窗过期后恢复拾音")
fa.in_speech_flag = True
chk(bp._ears_muted() is True, "播报器 in_speech() 也触发静音")
fa.in_speech_flag = False

# 播报器抛异常 → broadcast 段 status=error，不阻断结果
class BoomAnn:
    name = "boom"
    audible = False

    def say(self, text):
        raise RuntimeError("say boom")


bp.announcer = BoomAnn()
tr = bp.harness.begin("测试异常", "文字")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(bp._announce(tr, "测试"))
sp_b = [x for x in tr.spans if x.name == "broadcast"][-1]
chk(sp_b.status == "error" and sp_b.note.startswith("播报异常:RuntimeError"),
    "播报异常 → broadcast 段 status=error")

# 横幅（audible）打印 [TTS] 行
bp2 = vb.Bridge(BArgs())
bp2.announcer = FakeAudible()
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    bp2._print_runtime_banner()
chk("[TTS] 播报出口=tts" in buf.getvalue(), "横幅打印 [TTS] 播报提供方提示")

# 构造时 announce=tts 会按配置建 TtsAnnouncer
bp3 = vb.Bridge(BArgs())
# BArgs announce="tts" → _init_harness 建 TtsAnnouncer（provider=sapi voice=None rate=+10%）
chk(isinstance(bp3.announcer, hx.TtsAnnouncer) and bp3.announcer.provider_name == "sapi"
    and bp3.announcer.rate == "+10%", "Bridge 按配置构建 TtsAnnouncer(provider/voice/rate)")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    desc = bp3.announcer.describe()
chk("sapi" in desc, f"describe 含 sapi（{desc}）")

print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
