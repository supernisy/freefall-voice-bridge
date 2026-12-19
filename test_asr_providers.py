"""split-input-layer 单测：ASR 通道契约 + dashscope 归一化 + local SenseVoice 通道 + planner 模型切换。"""
import argparse
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import asr_providers as ap
import executors as ex
import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += (not cond)


# ---------- 1. 通道注册表 ----------
chk("dashscope" in ap.available() and "local" in ap.available(),
    f"内置 ASR 通道已注册: {ap.available()}")
chk(ap.get_channel_class("DASHSCOPE") is ap.DashScopeRealtimeChannel, "通道名大小写不敏感")
try:
    ap.get_channel_class("nope")
    ok = False
except ValueError as err:
    ok = ("未知 ASR 通道" in str(err)) and ("dashscope" in str(err))
chk(ok, "未知通道明确报错并列出可用项")

# ---------- 2. DashScope 事件归一化（纯函数） ----------
ev = ap.parse_dashscope_event({"type": "input_audio_transcription.delta",
                               "text": "电脑", "stash": "打开记事本"})
chk(ev == {"type": "delta", "text": "电脑打开记事本"}, "delta: 稳定前缀 + 增量段拼接")
ev = ap.parse_dashscope_event({"type": "input_audio_transcription.delta",
                               "text": "电脑打开", "stash": "电脑打开记事本"})
chk(ev == {"type": "delta", "text": "电脑打开记事本"}, "delta: 短句时 stash 已是累积全量（text 是前缀）")
ev = ap.parse_dashscope_event({"type": "input_audio_transcription.delta", "text": "", "stash": "打开"})
chk(ev == {"type": "delta", "text": "打开"}, "delta: 只有 stash")
ev = ap.parse_dashscope_event({"type": "input_audio_transcription.delta", "text": "打开"})
chk(ev == {"type": "delta", "text": "打开"}, "delta: 只有 text")
ev = ap.parse_dashscope_event({"type": "input_audio_transcription.completed",
                               "transcript": "打开记事本。"})
chk(ev == {"type": "completed", "text": "打开记事本。"}, "completed: 取 transcript 整句")
ev = ap.parse_dashscope_event({"type": "input_audio_transcription.completed", "text": "备用"})
chk(ev == {"type": "completed", "text": "备用"}, "completed: 无 transcript 用 text")
chk(ap.parse_dashscope_event({"type": "input_audio_buffer.speech_started"}) == {"type": "speech_started"},
    "speech_started 归一化")
chk(ap.parse_dashscope_event({"type": "input_audio_buffer.speech_stopped"}) == {"type": "speech_stopped"},
    "speech_stopped 归一化")
chk(ap.parse_dashscope_event({"type": "session.created", "id": "x"})["type"] == "other",
    "其余事件 → other")

# ---------- 3. DashScope 通道配置 ----------
ds = ap.create("dashscope", key="k-1", realtime_model="my-realtime", stt_model="my-stt")
chk(ds.url.endswith("?model=my-realtime"), f"realtime_model 进入 WS URL: {ds.url[-30:]}")
su = ds.session_update()["session"]
chk(su["input_audio_transcription"]["model"] == "my-stt"
    and su["turn_detection"]["silence_duration_ms"] == 700, "session.update 带 stt_model 与 700ms VAD")
chk("my-realtime" in ds.describe() and "my-stt" in ds.describe(), "describe 展示模型口径")
ds0 = ap.create("dashscope", key="k")
chk(ap.DEFAULT_REALTIME_MODEL in ds0.url and ds0.stt_model == "fun-asr", "默认 realtime=qwen-audio-3.0-realtime-plus / stt=fun-asr")
chk(ds.capabilities >= {"streaming", "cloud", "server_vad", "streaming_partials"}, "dashscope 能力声明")

# ---------- 4. 本地 SenseVoice 模型定位 ----------
tmp = tempfile.mkdtemp(prefix="asr-test-")
try:
    mdir = os.path.join(tmp, "sensevoice")
    os.makedirs(mdir)
    open(os.path.join(mdir, "model.int8.onnx"), "wb").write(b"fake")
    open(os.path.join(mdir, "tokens.txt"), "w", encoding="utf-8").write("a 1\n")
    r = ap.find_sensevoice_model(mdir)
    chk(r and r[0].endswith("model.int8.onnx") and r[1].endswith("tokens.txt"), "显式目录定位 onnx+tokens")
    r2 = ap.find_sensevoice_model(os.path.join(tmp, "no-such-dir"))
    chk(r2[0] is None and "显式模型路径不可用" in r2[1], "显式错路径明确报不可用（不偷偷换模型）")
    old_env = os.environ.get("FREEFALL_SENSEVOICE_MODEL")
    os.environ["FREEFALL_SENSEVOICE_MODEL"] = mdir
    r3 = ap.find_sensevoice_model()
    if old_env is None:
        os.environ.pop("FREEFALL_SENSEVOICE_MODEL", None)
    else:
        os.environ["FREEFALL_SENSEVOICE_MODEL"] = old_env
    chk(r3 and r3[0].endswith("model.int8.onnx"), "环境变量 FREEFALL_SENSEVOICE_MODEL 可指定模型")
    # 无 tokens 的目录不可用
    bad_dir = os.path.join(tmp, "bad")
    os.makedirs(bad_dir)
    open(os.path.join(bad_dir, "model.int8.onnx"), "wb").write(b"x")
    chk(ap.find_sensevoice_model(bad_dir)[0] is None, "缺 tokens.txt 判不可用")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

# ---------- 5. LocalSenseVoiceChannel：真实模型事件流（有模型则跑） ----------
loc_probe = ap.LocalSenseVoiceChannel()
loc_ok, loc_why = loc_probe.available()
chk(("cpu" in loc_probe.capabilities and "auto_vad" in loc_probe.capabilities), "local 能力声明")
chk(loc_probe.available()[0] or "未找到" in loc_why or "未安装" in loc_why,
    f"local 可用性检查给出结论（ok={loc_ok}）")
if loc_ok:
    wav = os.path.join(HERE, "kws_wake_open.wav")
    pcm = vb.wav_pcm(wav)

    async def scenario():
        ch = ap.LocalSenseVoiceChannel()
        await ch.open()
        got = []
        # 5.1 模仿 mic_cb 推帧（整段瞬推，静默 timeout 触发收句）
        for j in range(0, len(pcm), 1280):
            await ch.send(pcm[j:j + 1280])
        deadline = time.time() + 15
        while time.time() < deadline:
            ev = await ch.recv(timeout=8)
            got.append(ev)
            if ev["type"] == "completed":
                break
        # 5.2 commit() 强制收句
        for j in range(0, len(pcm), 1280):
            await ch.send(pcm[j:j + 1280])
        await ch.commit()
        got2 = []
        deadline = time.time() + 10
        while time.time() < deadline:
            ev = await ch.recv(timeout=8)
            got2.append(ev)
            if ev["type"] == "completed":
                break
        await ch.close()
        return got, got2

    t0 = time.time()
    got, got2 = asyncio.run(scenario())
    kinds = [e["type"] for e in got]
    final = next((e["text"] for e in got if e["type"] == "completed"), "")
    chk(kinds and kinds[0] == "speech_started", f"local: 首个事件 speech_started ({kinds[:4]})")
    chk("delta" in kinds, "local: 有流式 delta（增量复解滚字）")
    chk(kinds.index("delta") < kinds.index("completed") if "completed" in kinds else False,
        "local: delta 先于 completed")
    chk("记事本" in final, f"local: 整句转写正确 → {final!r}")
    chk(got2 and got2[-1]["type"] == "completed" and "记事本" in got2[-1]["text"],
        f"local: commit() 立即收句 → {got2[-1].get('text') if got2 else None!r}")
    print(f"  [timing] local 通道两次识别共 {time.time()-t0:.2f}s（含 5 次增量复解）")
else:
    print(f"  [skip] 本机无 SenseVoice 模型/依赖（{loc_why}），跳过真实识别事件流用例")

# ---------- 6. build_asr_channel：选择/回退 ----------
from types import SimpleNamespace

c1 = vb.build_asr_channel(SimpleNamespace(asr="dashscope", asr_model=None,
                                           realtime_model="r", stt_model="s"))
chk(isinstance(c1, ap.DashScopeRealtimeChannel), "asr=dashscope → DashScopeRealtimeChannel")
c2 = vb.build_asr_channel(SimpleNamespace(asr="local", asr_model="Z:/definitely/not/exist",
                                           realtime_model="r", stt_model="s"))
chk(isinstance(c2, ap.DashScopeRealtimeChannel), "local 模型缺失 → 回退 dashscope 不崩")
if loc_ok:
    c3 = vb.build_asr_channel(SimpleNamespace(asr="local", asr_model=None,
                                               realtime_model="r", stt_model="s"))
    chk(isinstance(c3, ap.LocalSenseVoiceChannel), "asr=local 可用 → LocalSenseVoiceChannel")

# ---------- 7. apply_settings：ASR / planner 配置优先级 ----------
saved = (vb.PLANNER_MODEL, vb.PLANNER_BASE_URL, vb.PLANNER_KEY_ENV, vb.SEM_MODEL, vb.SEM_URL)


class A:
    wake = None
    followup_sec = None
    wake_join_sec = None
    stop_words = None
    vad_thr = None

    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


eff = vb.apply_settings(A(), {})
chk(eff["asr"] == "dashscope", "默认 ASR=dashscope")
chk(eff["realtime_model"] == "qwen-audio-3.0-realtime-plus" and eff["stt_model"] == "fun-asr",
    "默认 realtime/stt 模型")
chk(eff["planner_model"] == "qwen3.8-flash"
    and eff["planner_base_url"] == "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    and eff["planner_key_env"] == "TOKEN_PLAN_API_KEY", "默认 planner 模型/网关/key 环境变量")
chk(vb.SEM_MODEL == "qwen3.8-flash" and vb.SEM_URL.endswith("/compatible-mode/v1/chat/completions"),
    "层2 语义判定跟随 planner 配置")

cfg = {"asr": "local", "asr_model": "D:/models/sv", "realtime_model": "rt-2", "stt_model": "stt-2",
       "planner_model": "new-ai-v2", "planner_base_url": "https://new.ai/v1/",
       "planner_key_env": "NEW_AI_KEY"}
a = A()
eff2 = vb.apply_settings(a, cfg)
chk(eff2["asr"] == "local" and a.asr_model == "D:/models/sv", "toml asr/asr_model 生效")
chk(eff2["realtime_model"] == "rt-2" and eff2["stt_model"] == "stt-2", "toml realtime/stt 模型生效")
chk(eff2["planner_model"] == "new-ai-v2" and eff2["planner_base_url"] == "https://new.ai/v1"
    and eff2["planner_key_env"] == "NEW_AI_KEY", "toml planner 新 AI 配置生效（末尾斜杠规范化）")
chk(vb.SEM_MODEL == "new-ai-v2" and vb.SEM_URL == "https://new.ai/v1/chat/completions",
    "层2 语义判定同步切到新 AI 网关")

a2 = A(asr="dashscope", planner_model="cli-model", planner_base_url="https://cli.ai/v1",
       planner_key_env="CLI_KEY", realtime_model="cli-rt", stt_model="cli-stt")
eff3 = vb.apply_settings(a2, cfg)
chk(eff3["asr"] == "dashscope" and eff3["planner_model"] == "cli-model"
    and eff3["planner_base_url"] == "https://cli.ai/v1" and eff3["planner_key_env"] == "CLI_KEY",
    "CLI 覆盖 toml（asr/planner 三项）")
chk(eff3["realtime_model"] == "cli-rt" and eff3["stt_model"] == "cli-stt", "CLI 覆盖 realtime/stt")

a3 = A(asr="weird")
chk(vb.apply_settings(a3, {})["asr"] == "dashscope", "非法 asr 值落回 dashscope")

vb.PLANNER_MODEL, vb.PLANNER_BASE_URL, vb.PLANNER_KEY_ENV, vb.SEM_MODEL, vb.SEM_URL = saved

# ---------- 8. 执行器侧：planner 配置进入 freefall 命令与环境 ----------
e = ex.get_executor("freefall")
cmd = e.build_cmd("打开记事本", planner_model="other-ai-vision")
chk("openai-compatible:other-ai-vision" in cmd, "FreefallExecutor.build_cmd 用指定 planner 模型")
plan = ex.planner_env(SimpleNamespace(planner_model="m2", planner_base_url="https://gw.example/v1/",
                                      planner_key_env="MY_AI_KEY"),
                      base_env={"MY_AI_KEY": "secret-1"})
chk(plan["model"] == "m2" and plan["base_url"] == "https://gw.example/v1"
    and plan["key"] == "secret-1", "planner_env 读取 key_env 指定变量并规范化 base_url")
plan2 = ex.planner_env(SimpleNamespace(), base_env={"TOKEN_PLAN_API_KEY": "fallback-key"})
chk(plan2["key"] == "fallback-key" and plan2["model"] == "qwen3.8-flash", "planner_env 回退默认模型与 TOKEN_PLAN_API_KEY")
old_k = os.environ.get("K")
os.environ["K"] = "key-x"
try:
    env, plan3 = e.build_env(SimpleNamespace(planner_model="x", planner_base_url="https://g/v1",
                                             planner_key_env="K", roi="off"))
    chk(env["OPENAI_COMPATIBLE_API_KEY"] == "key-x"
        and env["FREEFALL_OPENAI_COMPATIBLE_BASE_URL"] == "https://g/v1"
        and env["FREEFALL_ROI"] == "off"
        and env["PYTHONPATH"].split(os.pathsep)[0].endswith("roi_hook"),
        "FreefallExecutor.build_env 注入新网关/key/ROI 开关")
finally:
    if old_k is None:
        os.environ.pop("K", None)
    else:
        os.environ["K"] = old_k

# ---------- 9. 端到端：本地 ASR 无 key 跑通 + 配置口径 ----------
VB = os.path.join(HERE, "voice_bridge.py")
tmp2 = tempfile.mkdtemp(prefix="asr-e2e-")
try:
    env = dict(os.environ)
    env.pop("TOKEN_PLAN_API_KEY", None)
    env["FREEFALL_CABIN_DATA"] = os.path.join(tmp2, "cabin")
    env["PYTHONIOENCODING"] = "utf-8"
    # 9.1 配置口径（--text "" 空打字直接退出，验证 asr/planner 生效值进 [配置] 行）
    r = subprocess.run([sys.executable, VB, "--text", "", "--asr", "local",
                        "--planner-model", "custom-ai", "--log-dir", os.path.join(tmp2, "logs")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=60, env=env)
    out = (r.stdout or "") + (r.stderr or "")
    chk(r.returncode == 0 and "asr=local" in out and "planner=custom-ai" in out,
        "配置行显示 asr=local planner=custom-ai（无 key 也可启动）")
    if loc_ok:
        # 9.2 本地 ASR 全链路：wav 模拟麦克风 → KWS+VAD → 本地 SenseVoice → 闸门 → 假执行
        r2 = subprocess.run([sys.executable, VB, "--no-log", "--wav", "kws_wake_open.wav",
                             "--wav-mic", "--asr", "local", "--wake", "电脑",
                             "--fake-busy", "1", "--mem", "off", "--no-vp"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=90, env=env)
        out2 = (r2.stdout or "") + (r2.stderr or "")
        chk(r2.returncode == 0, f"local ASR 无 key 端到端退出码 0（rc={r2.returncode}）")
        chk("[ASR] 通道=local" in out2 and "本地 SenseVoice" in out2, "启动横幅标明本地 ASR 通道")
        chk("[原文] 电脑打开记事本。" in out2, "本地转写经归一化事件流到达闸门")
        chk("[听懂] 打开记事本" in out2 and "<唤醒:电脑 | completed>" in out2,
            "唤醒词剥离 + 闸门放行（completed 触发）")
        chk("假任务占位" in out2 and "已记本轮（成功）" in out2, "执行器与会话工作记忆照常工作")
        chk("TOKEN_PLAN_API_KEY 未设置" not in out2, "local ASR 不强制 TOKEN_PLAN_API_KEY")
    else:
        print("  [skip] 无本地模型，跳过 local ASR 端到端子进程用例")
finally:
    shutil.rmtree(tmp2, ignore_errors=True)

print(f"\n--- {passed} pass / {failed} fail")
sys.exit(0 if failed == 0 else 1)
