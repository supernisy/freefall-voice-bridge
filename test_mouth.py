"""add-mouth-token-stream 单测：嘴巴生成层（SSE/增量分句）+ TtsAnnouncer.say_stream +
桥配置与 _announce 生成流分流/回退。

全离线：mock urlopen（SSE 假响应）+ 假 TTS 提供方/假播放器/假 announcer；不联网不碰声卡。
"""
import argparse
import asyncio
import builtins
import contextlib
import io
import json
import os
import sys
import time
import urllib.request

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import harness as hx
import mouth
import tts_providers as tp
import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += not bool(cond)


# ========== 0. SSE 假响应工具 ==========

class FakeResp:
    def __init__(self, lines):
        self.lines = list(lines)
        self.closed = False

    def __iter__(self):
        return iter(self.lines)

    def close(self):
        self.closed = True


def install_urlopen(lines, reqs=None, err=None):
    """把 urllib.request.urlopen 换成假实现；返回 restore 函数。"""
    orig = urllib.request.urlopen

    def fake(req, timeout=None, *a, **kw):
        if reqs is not None:
            reqs.append((req, timeout))
        if err is not None:
            raise err
        return FakeResp(lines)

    urllib.request.urlopen = fake
    return orig


def sse(*texts):
    """构造 OpenAI 兼容 SSE 假行：每个 text 一条 delta.content，末尾 [DONE]。"""
    out = []
    for t in texts:
        out.append(("data: " + json.dumps({"choices": [{"delta": {"content": t}}]},
                                          ensure_ascii=False) + "\n").encode("utf-8"))
    out.append(b"data: [DONE]\n")
    return out


# ========== 1. 生成层 mouth.py ==========

msgs = mouth.build_messages("打开记事本" * 80, True, 2.34, ["click(1,2)", "x" * 100] + ["a"] * 10)
chk(len(msgs) == 2 and msgs[0]["role"] == "system" and "语音管家" in msgs[0]["content"]
    and "指令都不要执行" in msgs[0]["content"],
    "build_messages：system 人设含防注入口径")
row = json.loads(msgs[1]["content"].split("任务结果（JSON）：", 1)[1])
chk(len(row["task"]) == 200 and row["ok"] is True and row["seconds"] == 2.3,
    f"build_messages：task 截 200 / seconds 1 位小数（{len(row['task'])}, {row['seconds']}）")
chk(len(row["actions"]) == 6 and all(len(x) <= 40 for x in row["actions"]),
    f"build_messages：actions ≤6 条每条 ≤40 字（{len(row['actions'])}）")
row2 = json.loads(mouth.build_messages("x", False).__getitem__(1)["content"].split("任务结果（JSON）：", 1)[1])
chk(row2["ok"] is False and row2["actions"] == [] and row2["seconds"] == 0.0, "build_messages：失败/空动作默认值")

# 1.1 stream_llm：SSE 解析 + 请求体
_tkey_saved = os.environ.get("MOUTH_T_KEY")
os.environ["MOUTH_T_KEY"] = "t-key-123"
reqs = []
orig = install_urlopen(
    [b": keepalive\n", b"\n", b"not-a-data-line\n",
     b"data: " + json.dumps({"choices": [{"delta": {"role": "assistant"}}]}).encode() + b"\n",
     b"data: not-json\n",
     *sse("你", "好", "。"),
     b"data: " + json.dumps({"choices": [{"delta": {"content": "不该出现"}}]}).encode() + b"\n"],
    reqs=reqs)
try:
    got = list(mouth.stream_llm([{"role": "user", "content": "x"}], model="m-test",
                                base_url="http://gw.example/v1/", key_env="MOUTH_T_KEY"))
finally:
    urllib.request.urlopen = orig
chk(got == ["你", "好", "。"], f"stream_llm：只取 delta.content、容错空行/注释/坏 JSON/[DONE] 后停止 → {got}")
req, to = reqs[0]
body = json.loads(req.data.decode("utf-8"))
hdr = {k.lower(): v for k, v in dict(req.header_items()).items()}
chk(req.full_url == "http://gw.example/v1/chat/completions" and body.get("stream") is True
    and body.get("model") == "m-test" and hdr.get("authorization") == "Bearer " + os.environ["MOUTH_T_KEY"],
    "stream_llm：POST /chat/completions + stream=true + Bearer key")
chk(to == mouth.DEFAULT_TIMEOUT, f"stream_llm：默认超时透传（{to}）")

# 1.2 缺 key → MouthError
saved_env = os.environ.pop("MOUTH_T_KEY", None)
try:
    ok_missing = False
    try:
        list(mouth.stream_llm([], key_env="MOUTH_T_KEY"))
    except mouth.MouthError as e:
        ok_missing = "未设置" in str(e)
finally:
    if saved_env is not None:
        os.environ["MOUTH_T_KEY"] = saved_env
chk(ok_missing, "缺 key → MouthError（不返回空流）")

# 1.3 请求异常 → MouthError
orig = install_urlopen([], err=TimeoutError("t-out"))
try:
    ok_req_err = False
    try:
        list(mouth.stream_llm([], key_env="MOUTH_T_KEY"))
    except mouth.MouthError as e:
        ok_req_err = "请求失败" in str(e) and "TimeoutError" in str(e)
finally:
    urllib.request.urlopen = orig
chk(ok_req_err, "urlopen 失败 → MouthError（含异常类型）")

# 1.4 split_deltas：增量分句
s = list(mouth.split_deltas(["已经帮你打开", "记事本了。", "版本", " 2.3.4 已就绪"]))
chk(s == ["已经帮你打开记事本了。", "版本 2.3.4 已就绪"], f"split_deltas：遇句末即切、2.3.4 不误切 → {s}")
s = list(mouth.split_deltas(["太好了！！", "继续"]))
chk(s == ["太好了！！", "继续"], f"split_deltas：连续句末标点并一句 → {s}")
s = list(mouth.split_deltas(["  \n", "你好", "。"]))
chk(s == ["你好。"], f"split_deltas：空白增量跳过、空白收尾清理 → {s}")
raw = "这" * 60 + "，" + "那" * 60
s = list(mouth.split_deltas([raw]))
chk(len(s) == 2 and s[0].endswith("，") and "".join(s) == raw and all(len(x) <= 80 for x in s),
    f"split_deltas：单段 >80 字按弱标点切块（{len(s)} 句，首句 {len(s[0])} 字）")
raw2 = "字" * 200
s = list(mouth.split_deltas([raw2]))
chk(len(s) == 3 and "".join(s) == raw2 and all(len(x) <= 80 for x in s),
    f"split_deltas：无标点超长硬切（{len(s)} 句，每句 ≤80）")
raw3 = "。".join(["句子"] * 0)
s = list(mouth.split_deltas([]))
chk(s == [], "split_deltas：空流 → 无句子")
s = list(mouth.split_deltas(["第一句。第二", "句。"]))
chk(s == ["第一句。", "第二句。"], f"split_deltas：跨 delta 拼句 → {s}")

# 1.5 reply_text / reply_sentences（mock SSE）
orig = install_urlopen(sse("已经帮你", "打开记事本了。", "还有其他需要吗？"))
try:
    txt = mouth.reply_text("打开记事本", True, 1.2, ["launch notepad.exe"],
                           model="m", base_url="http://gw.example/v1", key_env="MOUTH_T_KEY")
    sents = list(mouth.reply_sentences("打开记事本", True, 1.2, None,
                                       model="m", base_url="http://gw.example/v1", key_env="MOUTH_T_KEY"))
finally:
    urllib.request.urlopen = orig
chk(txt == "已经帮你打开记事本了。还有其他需要吗？", f"reply_text：拼接整段 → {txt}")
chk(sents == ["已经帮你打开记事本了。", "还有其他需要吗？"], f"reply_sentences：产出句子列表 → {sents}")
long_sents = list(mouth.split_deltas(["超长回应" * 40 + "。"]))
chk(len(mouth.reply_text.__doc__ or "") > 0 and mouth.MAX_REPLY_CHARS == 120,
    "reply_text/MAX_REPLY_CHARS 常量就位")
chk("已关闭" in mouth.describe("off"), "describe(off) 文案")
chk("所有任务结果" in mouth.describe("on") and "非快路径" in mouth.describe("auto"), "describe(on/auto) 范围文案")

if _tkey_saved is None:
    os.environ.pop("MOUTH_T_KEY", None)
else:
    os.environ["MOUTH_T_KEY"] = _tkey_saved

# ========== 2. TtsAnnouncer.say_stream ==========

S1 = "已经帮你打开记事本了。"
S2 = "还有其他需要吗？"


class FakeProv(tp.TtsProvider):
    name = "fakemouth"

    def __init__(self, delays=None):
        self.calls = []
        self.delays = dict(delays or {})

    def available(self):
        return True, "ok"

    def synthesize(self, text, voice=None, rate=None):
        self.calls.append(text)
        for kw, d in self.delays.items():
            if kw in text:
                time.sleep(d)
        return np.full(200, 0.1, dtype=np.float32), 16000


class FakePlayer:
    def __init__(self, on_play=None, play_sec=0.01):
        self.calls = []
        self.on_play = on_play
        self.play_sec = play_sec

    def __call__(self, samples, sr, ev=None):
        self.calls.append(len(samples))
        if self.on_play:
            self.on_play(len(samples), ev)
        time.sleep(self.play_sec)


def gen_words(*words, gap=0.005):
    def g():
        for w in words:
            time.sleep(gap)
            yield w
    return g()


# 2.1 正常流：边收句边合成边播 + on_partial 累计 + echo 一次 + 返回全文
prov = FakeProv()
pl = FakePlayer()
echos = []
ann = hx.TtsAnnouncer(provider="whatever", player=pl, echo=True, echo_fn=echos.append, tail_sec=0.05)
ann._chain = [prov]
partials = []
out = ann.say_stream(gen_words(S1, S2), on_partial=partials.append)
chk(out == S1 + S2 and prov.calls == [S1, S2] and len(pl.calls) == 2 and ann.last_sentences == 2,
    f"say_stream：两句都合成播放、返回全文、last_sentences=2 → {out}")
chk(partials == [S1, S1 + S2], f"say_stream：on_partial 每句累计回调 → {partials}")
chk(any("[播报] " + S1 + S2 in e for e in echos), f"say_stream：结束时打印一次 [播报] 全文 → {echos}")
chk(ann.speaking is False and ann.interrupted is False, "say_stream：正常播完清 speaking、未被打断")

# 2.2 生成器首句前抛异常 → 返回空串（桥据此回退固定文案），不抛异常
prov2 = FakeProv()
ann2 = hx.TtsAnnouncer(provider="whatever", player=FakePlayer(), echo=False, tail_sec=0.05)
ann2._chain = [prov2]


def _bad_gen():
    raise RuntimeError("stream-boom")
    yield "never"


out2 = ann2.say_stream(_bad_gen())
chk(out2 == "" and prov2.calls == [] and "生成文本流异常" in ann2.last_error and ann2.speaking is False,
    f"say_stream：首句前异常 → 返回空串并记 last_error（{ann2.last_error}）")

# 2.3 中途异常：已产出句照播、返回已收文本
prov3 = FakeProv()
pl3 = FakePlayer()
ann3 = hx.TtsAnnouncer(provider="whatever", player=pl3, echo=False, tail_sec=0.05)
ann3._chain = [prov3]


def _half_gen():
    yield S1
    raise RuntimeError("mid-boom")


out3 = ann3.say_stream(_half_gen())
chk(out3 == S1 and prov3.calls == [S1] and len(pl3.calls) == 1,
    f"say_stream：中途异常保留已播句、返回已收文本 → {out3}")

# 2.4 热停打断：播放第一句时 stop() → 立刻返回、后句不再合成/播放
prov4 = FakeProv()
ann4 = hx.TtsAnnouncer(provider="whatever", player=None, echo=False, tail_sec=0.05)
ann4._chain = [prov4]
hit = {"stopped": False}


def _on_play4(n, ev):
    if not hit["stopped"]:
        hit["stopped"] = True
        time.sleep(0.02)
        hit["ret"] = ann4.stop()


pl4 = FakePlayer(on_play=_on_play4)
ann4._player = pl4
t4 = time.perf_counter()
out4 = ann4.say_stream(gen_words(S1, S2, gap=0.05))
wall4 = time.perf_counter() - t4
chk(hit.get("ret") is True and ann4.interrupted is True and ann4.speaking is False,
    "say_stream：热停 stop() 返回 True、interrupted=True、speaking 复位")
chk(len(pl4.calls) == 1 and wall4 < 0.6, f"say_stream：热停只播第 1 句且立刻返回（{wall4:.2f}s）")

# 2.5 TTS 全不可用：消费完整句子流、打印一次 [播报] 全文、返回全文
echos5 = []
ann5 = hx.TtsAnnouncer(provider="whatever", player=FakePlayer(), echo=True, echo_fn=echos5.append, tail_sec=0.05)
ann5._warned = True   # 跳过 [TTS] 不可用 stdout 断言
chain_saved = []
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    out5 = ann5.say_stream(gen_words(S1, S2, gap=0.0))
chk(out5 == S1 + S2 and any("[播报] " + S1 + S2 in e for e in echos5) and len(ann5._chain or []) == 0,
    "say_stream：无提供方 → 消费整段返回全文 + [播报] 全文")

# 2.6 say() 回归：流式分句照旧、返回截断全文
prov6 = FakeProv()
pl6 = FakePlayer()
ann6 = hx.TtsAnnouncer(provider="whatever", player=pl6, echo=False, tail_sec=0.05)
ann6._chain = [prov6]
LONG2 = "第二句话内容也足够长一点。"
LONG3 = "第三句话内容同样足够长。"
TEXT6 = S1 + LONG2 + LONG3
said6 = ann6.say(TEXT6)
chk(said6 == TEXT6 and len(prov6.calls) == 3 and len(pl6.calls) == 3 and ann6.last_sentences == 3,
    "say() 重构后行为不变（3 句分句合成播放、返回全文）")

# ========== 3. 配置（apply_settings / bridge.toml） ==========

saved_globals = (vb.FOLLOWUP_SEC, vb.WAKE_JOIN_SEC, set(vb.STOP_WORDS), vb.VAD_THR,
                 vb.PLANNER_MODEL, vb.PLANNER_BASE_URL, vb.PLANNER_KEY_ENV, vb.SEM_MODEL, vb.SEM_URL)


class MiniArgs:
    def __init__(self, **kw):
        self.wake = None
        self.followup_sec = None
        self.wake_join_sec = None
        self.stop_words = None
        self.vad_thr = None
        self.mouth = kw.get("mouth")


eff = vb.apply_settings(MiniArgs(), {})
chk(eff.get("mouth") == "auto" and vb.apply_settings(MiniArgs(), {}).get("mouth") == "auto",
    f"apply_settings：未配置 → mouth=auto（eff={eff.get('mouth')}）")
chk(vb.apply_settings(MiniArgs(mouth="off"), {"mouth": "on"}).get("mouth") == "off",
    "apply_settings：CLI --mouth off 覆盖 toml on")
chk(vb.apply_settings(MiniArgs(), {"mouth": "on"}).get("mouth") == "on",
    "apply_settings：bridge.toml mouth=on 生效")
chk(vb.apply_settings(MiniArgs(), {"mouth": "weird"}).get("mouth") == "auto",
    "apply_settings：非法值回退 auto")
chk(vb.apply_settings(MiniArgs(mouth=None), {"mouth": "off"}).get("mouth") == "off",
    "apply_settings：toml mouth=off → off")

vb.FOLLOWUP_SEC, vb.WAKE_JOIN_SEC, vb.STOP_WORDS, vb.VAD_THR, vb.PLANNER_MODEL, \
    vb.PLANNER_BASE_URL, vb.PLANNER_KEY_ENV, vb.SEM_MODEL, vb.SEM_URL = saved_globals

cfg, p = vb.load_bridge_config()
chk(cfg.get("mouth") == "auto" and p is not None, f"仓库 bridge.toml 含 mouth=auto（{cfg.get('mouth')}）")

vsrc = io.open(os.path.join(HERE, "voice_bridge.py"), encoding="utf-8").read()
tsrc = io.open(os.path.join(HERE, "bridge.toml"), encoding="utf-8").read()
chk('"--mouth"' in vsrc and "mouth.reply_sentences" in vsrc and "mouth.describe" in vsrc,
    "voice_bridge：含 --mouth 参数 / reply_sentences 接线 / 横幅 describe")
chk('"mouth": args.mouth' in vsrc and "mouth={eff['mouth']}" in vsrc, "voice_bridge：eff 摘要与 [配置] 行含 mouth")
chk('mouth = "auto"' in tsrc, "bridge.toml：默认 mouth=auto")

# ========== 4. Bridge：_mouth_on 三档 + _announce 生成流分流/回退 ==========

key_env_saved = os.environ.get("MOUTH_KEY_X")
os.environ["MOUTH_KEY_X"] = "test-key"
plan_key_saved = vb.PLANNER_KEY_ENV
vb.PLANNER_KEY_ENV = "MOUTH_KEY_X"


def mk_bridge(announce="tts", mouth_mode="auto", fake_busy=0, dry_run=False):
    b = vb.Bridge.__new__(vb.Bridge)
    b.args = argparse.Namespace(announce=announce, mouth=mouth_mode, fake_busy=fake_busy, dry_run=dry_run)
    b._mute_until = 0.0
    b._announce_text = ""
    b._speaking_trace = None
    return b


try:
    b = mk_bridge(mouth_mode="auto")
    chk(b._mouth_on(False) is True and b._mouth_on(True) is False, "_mouth_on(auto)：普通任务 True / 快路径 False")
    chk(mk_bridge(mouth_mode="auto", fake_busy=1)._mouth_on(False) is False, "_mouth_on(auto)：--fake-busy 跳过")
    chk(mk_bridge(mouth_mode="auto", dry_run=True)._mouth_on(False) is False, "_mouth_on(auto)：--dry-run 跳过")
    chk(mk_bridge(mouth_mode="off")._mouth_on(False) is False, "_mouth_on(off)：永远 False")
    chk(mk_bridge(mouth_mode="on")._mouth_on(True) is True, "_mouth_on(on)：快路径也 True")
    chk(mk_bridge(announce="off", mouth_mode="on")._mouth_on(False) is False, "_mouth_on：--announce off 不生成")
    saved_key = os.environ.pop("MOUTH_KEY_X")
    try:
        chk(mk_bridge(mouth_mode="auto")._mouth_on(False) is False, "_mouth_on：缺 key → False（静默回退）")
    finally:
        os.environ["MOUTH_KEY_X"] = saved_key


    class FakeAud:
        audible = True
        name = "fake-aud"

        def __init__(self, raise_exc=False):
            self.says = []
            self.streams = 0
            self.seen_texts = []
            self.hook = None
            self.raise_exc = raise_exc
            self.stop_kind = None
            self.interrupted = False

        def say(self, text):
            self.says.append(text)
            return text

        def say_stream(self, sentence_iter, on_partial=None):
            self.streams += 1
            if self.raise_exc:
                raise RuntimeError("stream-fail")
            parts = []
            for s in sentence_iter:
                parts.append(s)
                if on_partial:
                    on_partial("".join(parts))
                if self.hook:
                    self.seen_texts.append(self.hook())
            return "".join(parts)

    # 4.1 生成成功：走 say_stream、不调固定 say、trace note = 生成文本、_announce_text 实时更新
    b1 = mk_bridge()
    fa = FakeAud()
    b1.announcer = fa
    h1 = hx.Harness(enabled=True, echo=False)
    tr1 = h1.begin("打开记事本", "文字")
    fa.hook = lambda: b1._announce_text
    spoken1 = asyncio.run(b1._announce(tr1, "固定文案", sentence_iter=iter([S1, S2])))
    chk(fa.streams == 1 and fa.says == [] and spoken1 == S1 + S2,
        "生成成功：走 say_stream、不走固定文案 say")
    chk(fa.seen_texts == [S1, S1 + S2], f"on_partial 实时刷新 _announce_text 供回声比对 → {fa.seen_texts}")
    chk(tr1.spans[-1].name == "broadcast" and tr1.spans[-1].note == S1 + S2,
        f"trace broadcast note = 生成文本（{tr1.spans[-1].note}）")

    # 4.2 生成空流：同一播报段回退固定文案
    b2 = mk_bridge()
    fa2 = FakeAud()
    b2.announcer = fa2
    h2 = hx.Harness(enabled=True, echo=False)
    tr2 = h2.begin("t", "文字")
    spoken2 = asyncio.run(b2._announce(tr2, "任务完成（耗时 1.0s）", sentence_iter=iter([])))
    chk(fa2.streams == 1 and fa2.says == ["任务完成（耗时 1.0s）"] and spoken2 == "任务完成（耗时 1.0s）",
        "生成空流 → 回退固定文案 say")
    chk(tr2.spans[-1].status == "ok" and tr2.spans[-1].note == "任务完成（耗时 1.0s）",
        "回退后 trace note = 固定文案")

    # 4.3 say_stream 抛异常：回退固定文案（不丢播报）
    b3 = mk_bridge()
    fa3 = FakeAud(raise_exc=True)
    b3.announcer = fa3
    h3 = hx.Harness(enabled=True, echo=False)
    tr3 = h3.begin("t", "文字")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        spoken3 = asyncio.run(b3._announce(tr3, "任务失败（退出码 1，耗时 1.0s）", sentence_iter=iter([S1])))
    chk(fa3.says == ["任务失败（退出码 1，耗时 1.0s）"] and spoken3 == "任务失败（退出码 1，耗时 1.0s）"
        and "生成异常" in buf.getvalue(),
        "say_stream 异常 → 回退固定文案且有 [嘴巴] 提示")

    # 4.4 非 TTS 出口（console）：拼整段再 say，不走 say_stream
    class FakeConsole:
        audible = False
        name = "console"

        def __init__(self):
            self.says = []

        def say(self, text):
            self.says.append(text)
            return text

    b4 = mk_bridge(announce="console")
    fc = FakeConsole()
    b4.announcer = fc
    h4 = hx.Harness(enabled=True, echo=False)
    tr4 = h4.begin("t", "文字")
    spoken4 = asyncio.run(b4._announce(tr4, "固定文案", sentence_iter=iter([S1, S2])))
    chk(fc.says == [S1 + S2] and spoken4 == S1 + S2 and tr4.spans[-1].note == S1 + S2,
        "console 出口：句子流拼整段一次 say（[播报] 一段）")

    # 4.5 非 TTS 出口生成异常：同样回退固定文案
    def _boom_gen():
        raise RuntimeError("gen-boom")
        yield "x"

    b5 = mk_bridge(announce="console")
    fc5 = FakeConsole()
    b5.announcer = fc5
    h5 = hx.Harness(enabled=True, echo=False)
    tr5 = h5.begin("t", "文字")
    spoken5 = asyncio.run(b5._announce(tr5, "固定文案", sentence_iter=_boom_gen()))
    chk(fc5.says == ["固定文案"] and spoken5 == "固定文案", "console 出口生成异常 → 回退固定文案")

    # 4.6 非流式调用（sentence_iter=None）保持旧行为
    b6 = mk_bridge()
    fa6 = FakeAud()
    b6.announcer = fa6
    h6 = hx.Harness(enabled=True, echo=False)
    tr6 = h6.begin("t", "文字")
    spoken6 = asyncio.run(b6._announce(tr6, "任务完成（耗时 1.0s）"))
    chk(fa6.says == ["任务完成（耗时 1.0s）"] and fa6.streams == 0 and spoken6 == "任务完成（耗时 1.0s）",
        "sentence_iter=None：旧固定播报路径不变")
finally:
    vb.PLANNER_KEY_ENV = plan_key_saved
    if key_env_saved is None:
        os.environ.pop("MOUTH_KEY_X", None)
    else:
        os.environ["MOUTH_KEY_X"] = key_env_saved

# 4.7 横幅 [嘴巴]（用精简 BArgs 走 Bridge 初始化）
class BArgs:
    wake = ["电脑"]
    followup_sec = 25
    wake_join_sec = 10
    stop_words = {"停"}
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
    announce = "console"
    tts_provider = "sapi"
    tts_voice = None
    tts_rate = None
    tts_stream = "on"
    tts_interrupt = "on"
    barge_in = "on"
    mouth = "auto"
    trace_file = None
    mailbox = "on"
    mailbox_max = 5
    mem_distill = "off"
    distill_batch = 8
    distill_queue = None
    eyes = "off"
    eyes_camera = 0
    watch = "off"
    watch_interval = 2.0
    watch_leave_sec = 12.0
    watch_arrive_frames = 2
    eyes_context = "off"
    no_vp = True


ba = BArgs()
ba.mouth = "auto"
bp = vb.Bridge(ba)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    bp._print_runtime_banner()
chk("[嘴巴]" in buf.getvalue() and "非快路径" in buf.getvalue(), "横幅（mouth=auto）提示 [嘴巴] 与范围")
ba2 = BArgs()
ba2.mouth = "off"
bp2 = vb.Bridge(ba2)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    bp2._print_runtime_banner()
chk("已关闭" in buf.getvalue() and "[嘴巴]" in buf.getvalue(), "横幅（mouth=off）提示 [嘴巴] 已关闭")

print(f"\n--- {passed} pass / {failed} fail")
sys.exit(0 if failed == 0 else 1)
