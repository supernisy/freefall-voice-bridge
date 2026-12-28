"""
direct voice control bridge — 对着麦克风说话，直接驱动 freefall 执行。
版本 0.22.0（见 CHANGELOG.md），规格基线见 openspec/specs/。

输入层细分（split-input-layer）：耳朵 = 可插拔 ASR 通道（asr_providers.py）
  - dashscope（默认）：Token Plan 实时 WS（qwen-audio-3.0-realtime-plus + fun-asr 云端转写）
  - local：本地 SenseVoice-Small 离线（sherpa-onnx，CPU，无 key，增量复解流式滚字）
手   = 可插拔执行器（executors.py，默认 freefall + planner 模型可配置 qwen3.8-flash → 换新 AI 只改配置）

车机式双层闸门（业界标准做法：唤醒词 + 跟进窗口）：
  - 平时只听不响应：必须喊唤醒词（默认「电脑」）才执行，旁边人说话直接丢弃
  - 唤醒/执行完任务后 25 秒内是跟进窗口，连续说话不用再喊唤醒词
  - 停止词即时刹车两层判定（业界车载分层架构）：
      层1 正则快路：执行中 delta 流检出句首「停/停止/stop」→ 400ms 缓冲，静默即刹(<1s)
      层2 语义慢路：含停字的歧义句 → flash 结构化判定 {STOP|CONTINUE}，停顿停字不抢刹
  - `--no-stop-instant` 退回纯句末判定
  - 本地 KWS 唤醒门（add-local-kws-wake）：唤醒词在本地音频层检测（sherpa-onnx），
      未命中音频不出本地（--kws off 退回纯文本唤醒门；模型缺失自动降级）
  - 座舱记忆（memory-source-policy）：座舱库自包含（管家层 L1~L3 + 背景底库 L4，本机独立维护不读个人库），
      声纹身份过滤 + 意图/预算控上云；--mem auto|full|off（默认 auto）
  - 语音会话工作记忆（add-session-working-memory）：进程内保留最近 N 轮「任务+成败+动作摘要」
      （默认 5 轮 / 300s TTL / ≤600B，不落盘），执行前注入 [会话上下文] 供
      「再大一点」「换一个」「刚才那个」等指代锚定；--workmem on|off（默认 on）
  - 执行器钩子（decouple-executor-port）：手眼经 executors.py 契约插拔（默认 freefall / 可换 skydive 升级适配器）
  - 输入层细分（split-input-layer）：ASR 通道契约（asr_providers.py）——dashscope 云端实时 / local 本地
      SenseVoice 离线；planner 模型与网关可配置（--planner-model / --planner-base-url / --planner-key-env）
  - Harness 编排（add-harness-orchestration）：每句统一走「耳朵→闸门→声纹→记忆→执行→播报→落档」分段打点
      （harness.py）→ 每轮 `[编排]` 一行 + 会话 `[编排汇总]` + 可选 JSONL trace；播报出口可插拔（--announce）
  - TTS 播报（add-tts-announcer）：--announce tts 把结果真说出口（tts_providers.py：edge 在线神经语音 /
      sapi Windows 离线语音，自动降级）；播报期间与尾巴静默耳朵防回声（--tts-provider/--tts-voice/--tts-rate）
  - 播报热停（add-tts-hotstop）：播报中半开耳朵——听到「停/别说了/闭嘴…」短句立刻掐掉播报
      （分块播放 + stop 事件 ~0.1-0.25s 生效；自带播报回声排除，不误掐自己）；--tts-interrupt on|off
  - 播报抢话（add-voice-barge-in）：播报中听到非停词的新指令（且不是自己播报的回声）→ 立刻打断播报
      并把这句话送进正常链路（闸门→记忆→执行→播报），不用等念完；--barge-in on|off（默认 on）
  - 眼睛（add-eyes-ambient-vision）：--eyes on 时，句首说「看看我/看看屏幕/用眼睛看一下」→ 按需抓一帧
      摄像头(+当前屏幕截图) → 本地人脸在场检测 + 多模态视觉问答 → 播报；不常驻不落盘不污染记忆
  - 眼睛二期（add-eyes-presence-watch）：--watch on 后台每 N 秒本地人脸检测判主人在/离开（不联网不落盘），
      状态画面摘要 [当前环境]（在场状态 + 最近一次视觉观察）注入 planner；--eyes-context auto|on|off
  - 指令邮箱（add-command-mailbox）：任务执行中听到的话不再直接丢——自动排队，完成后接着执行；
      含「不对/改成/换成/应该是…」判改口 → 中止当前任务改做新话；说「停」立即清空队列；--mailbox on|off
  - 记忆写入蒸馏（add-memory-distill）：任务完成只进本地蒸馏队列，满批/会话结束由 LLM 蒸馏出稳定偏好(L1)/
      场景技能(L2) + 1 条 L3 摘要才写长期库，一次性操作不落库；--mem-distill on|off / --distill-batch N

用法：
  python voice_bridge.py                    # 真麦克风，真执行 (--live)
  python voice_bridge.py --dry-run          # 只打印会做什么，不动鼠标
  python voice_bridge.py --text "电脑，打开记事本"   # 文字输入模式：打字=说话（跳过音频层）
  python voice_bridge.py --text -           # 交互式文字座舱（逐行输入，空行退出）
  python voice_bridge.py --wav x.wav        # 用 WAV 当麦克风 (测试)
  python voice_bridge.py --wake 小助手      # 自定义唤醒词
  python voice_bridge.py --wake ""          # 关闭唤醒门（全部响应，测试用）
  python voice_bridge.py --fake-busy 8      # 假任务占位测试（离线验证刹车链路）
  python voice_bridge.py --chat realtime    # 原生实时语音对话：直接说话多轮连续聊（不用喊唤醒词）
"""
import argparse, asyncio, glob, json, os, re, subprocess, sys, traceback, urllib.request, wave, time
from collections import deque
import numpy as np
import sounddevice as sd
from vp_gate import (load_profile, warmup as vp_warmup, check as vp_check,
                     describe_profile as vp_describe, GRAY_PREFIX as VP_GRAY_PREFIX)  # 声纹门（resemblyzer 懒加载，不拖启动）
from cabin_memory import (build_memory as mem_build, record_task as mem_record_task,
                          try_remember as mem_try_remember,
                          try_profile_remember as mem_profile_remember)  # L0 主人画像（add-owner-profile-slot）
from session_memory import WorkingMemory, WORKMEM_TURNS, WORKMEM_TTL_SEC
from executors import (EXECUTORS, get_executor, available as executors_available,
                       DEFAULT_PLANNER_MODEL, DEFAULT_PLANNER_BASE_URL, DEFAULT_PLANNER_KEY_ENV,
                       resolve_engine, engine_names, engine_report)
from asr_providers import (create as create_asr_channel,
                           available as asr_available,
                           DEFAULT_REALTIME_MODEL, DEFAULT_STT_MODEL)
from harness import (Harness, get_announcer, announce_names, ECHO_TAIL_SEC,
                     hot_stop_hit, echo_like, echo_residual, BARGE_MIN_CHARS,
                     MSG_MAX as _ANN_MSG_MAX, HOT_STOP_SWALLOW_SEC)
from tts_providers import provider_names as tts_provider_names, normalize_rate, DEFAULT_TTS_PROVIDER
import eyes as eyes_mod  # 眼睛（add-eyes-ambient-vision）：摄像头 + 屏幕视觉问答（cv2/PIL 懒加载）
import eyes_watch as eyes_watch_mod  # 眼睛二期（add-eyes-presence-watch）：持续在场状态机 + 环境画面注入摘要
import face_id as face_id_mod  # 人脸身份（add-face-identity）：SFace ONNX 本地认出主人/陌生人，缺失降级仅在场
import threading  # 人脸身份主动行为：锁屏倒计时线程 / 问候去抖锁

GREET_DEBOUNCE_SEC = 10.0   # 主人到来问候去抖（10s 内不重复问候，add-face-identity）
SHELL_STOP_HOLD_SEC = 1.5   # 桌面壳「已停止」保持显示时长（add-desktop-shell）


def _raise_keyboard_interrupt():
    """壳「退出」菜单：在事件循环回调里抛 KeyboardInterrupt，等价 Ctrl+C（走正常收尾）。"""
    raise KeyboardInterrupt


def _suspend_process(proc):
    """挂起子进程（确认闸命中时暂停执行器，不杀）：Windows psutil.suspend；成功返回 True。"""
    if proc is None:
        return False
    try:
        import psutil
        p = psutil.Process(proc.pid)
        if hasattr(p, "suspend"):
            p.suspend()
            return True
    except Exception:
        pass
    if os.name != "nt":
        try:
            import signal
            os.kill(proc.pid, signal.SIGSTOP)
            return True
        except Exception:
            return False
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        h = k32.OpenProcess(0x1F0FFF, False, int(proc.pid))
        if not h:
            return False
        ntdll = ctypes.WinDLL("ntdll")
        status = ntdll.NtSuspendProcess(ctypes.c_void_p(h))
        k32.CloseHandle(ctypes.c_void_p(h))
        return status == 0
    except Exception:
        return False


def _resume_process(proc):
    """恢复被 _suspend_process 挂起的子进程。"""
    if proc is None:
        return False
    try:
        import psutil
        p = psutil.Process(proc.pid)
        if hasattr(p, "resume"):
            p.resume()
            return True
    except Exception:
        pass
    if os.name != "nt":
        try:
            import signal
            os.kill(proc.pid, signal.SIGCONT)
            return True
        except Exception:
            return False
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        h = k32.OpenProcess(0x1F0FFF, False, int(proc.pid))
        if not h:
            return False
        ntdll = ctypes.WinDLL("ntdll")
        status = ntdll.NtResumeProcess(ctypes.c_void_p(h))
        k32.CloseHandle(ctypes.c_void_p(h))
        return status == 0
    except Exception:
        return False


def _default_lock_workstation():
    """Windows 锁屏（LockWorkStation）；非 Windows 抛异常由调用方记录。"""
    if os.name != "nt":
        raise RuntimeError("仅 Windows 支持 LockWorkStation 锁屏")
    import ctypes
    ok = ctypes.windll.user32.LockWorkStation()
    if not ok:
        raise RuntimeError("LockWorkStation 返回失败")
    return True
import command_mailbox as mbx_mod  # 指令邮箱（add-command-mailbox）：执行中听到的话排队/改口/停止
import mem_distill as distill_mod  # 记忆写入蒸馏（add-memory-distill）：队列 + LLM 蒸馏才写长期库
import fast_cmd  # 短指令快路径（add-fast-command-path）：5 类确定短命令本地直办，其余回退 planner
import mouth  # 嘴巴生成层（add-mouth-token-stream）：任务结果 LLM 流式生成口语回应 + 增量分句
import echo_guard as echo_guard_mod  # 人机同说区分 / 防自循环回声防火墙（add-echo-guard）
import realtime_chat as rtc_mod  # 原生实时语音对话（add-realtime-chat）：qwen-audio 端到端语音会话，多轮连续聊
import echo_cancel as aec_mod  # 本地 AEC 回声消除 + 双讲打断（add-realtime-aec）：电脑说话时也能开口打断
import confirm_gate as confirm_mod  # 敏感操作确认闸（add-confirm-gate）：删文件/发送/支付等执行前暂停等确认

HERE = os.path.dirname(os.path.abspath(__file__))
FREEFFALL_DIR = os.path.join(HERE, "src-freefall")
FREEFFALL_PY = os.path.join(FREEFFALL_DIR, ".venv", "Scripts", "python.exe")

KEY = os.environ.get("TOKEN_PLAN_API_KEY", "")
# 规划模型（手的大脑）可切换：默认 qwen3.8-flash @ Token Plan 兼容网关；换新 AI 只改配置
PLANNER_MODEL = DEFAULT_PLANNER_MODEL
PLANNER_BASE_URL = DEFAULT_PLANNER_BASE_URL
PLANNER_KEY_ENV = DEFAULT_PLANNER_KEY_ENV
SR = 16000
CHUNK = 1280  # 80ms

# ---- 闸门参数（业界车机式：唤醒词 + 跟进窗口 + 停止词）----
FOLLOWUP_SEC = 25         # 跟进窗口：执行完任务后这段时间内说话不用再喊唤醒词（车机业界 10-30s，90s 太宽会放进闲聊）
WAKE_JOIN_SEC = 10        # 唤醒词单独成句后的拼接窗口：10 秒内的下一句直接当指令执行
# 停止词精确匹配（不子串匹配，防止"停下来看看菜单"这类长句误刹）
STOP_WORDS = {"停止", "停", "停下", "停下来", "停一下", "停止吧", "别做了", "别动了", "别动",
              "算了", "算了别做了", "取消", "不用了", "打住", "stop", "cancel", "stop it"}
# 即时刹车（业界车载分层判定）：层1 正则快路只认极短停止词（句首），词越多误触面越大；
# 「别动了/算了取消」等复杂词留句末/层2 语义判定
INSTANT_STOP_WORDS = ("停止", "stop", "停")   # 长词在前（startswith 匹配顺序）
STOP_BUFFER_SEC = 0.4    # 层1 缓冲：检出后这么久无新内容才真刹（Cerence 犹豫检测思路，
                         # 防「停下那个窗口」这种停顿刚好停在停字上的句子被抢刹）
WAKE_PREFIX_FILLERS = ("嘿", "喂", "你好", "哈喽", "hi", "hey")  # 唤醒词前的语气词
DEFAULT_WAKE = ("电脑",)   # 无 bridge.toml 且未传 --wake 时的内置唤醒词

def _short_reason(text, limit=40):
    """紧凑单行备注（去空白、截断）。"""
    return " ".join(str(text or "").split())[:limit]


def _has_stop_trigger(norm):
    """层2 触发条件：句子含「停」字或 stop（非精确停止词才值得花一次语义判定）。"""
    return bool(re.search(r"停|stop", norm))

def instant_stop_hit(norm):
    """层1 快路：句首命中极短停止词返回该词，否则 None。norm 为剥唤醒词后的规范化文本。
    只认句首——「打开停的车库」这类句中停字不走快路。"""
    comp = re.sub(r"(.)\1+", r"\1", norm)  # 「停停停」→「停」
    for w in INSTANT_STOP_WORDS:
        if norm.startswith(w) or comp.startswith(w):
            return w
    return None

# 层2 语义判定（语义判停，业界小分类器思路）：用规划模型结构化输出，只允许 STOP|CONTINUE
# 模型/网关跟随 planner 配置（apply_settings 更新）
SEM_MODEL = PLANNER_MODEL
SEM_URL = f"{PLANNER_BASE_URL}/chat/completions"

def sem_stop_judge(text):
    """同步阻塞调用，外层用 to_thread + wait_for 包超时。返回 True=STOP / False=CONTINUE。
    网络/解析失败抛异常由调用方兜底（回退精确匹配 = 不刹）。"""
    body = {"model": SEM_MODEL, "temperature": 0, "max_tokens": 4, "messages": [
        {"role": "system",
         "content": "你是语音助手的刹车判定器。用户的话里含「停」等字。判断这句话是在叫停"
                    "当前正在执行的任务(STOP)，还是虽然含停字但实际想继续说话/做别的事情"
                    "(CONTINUE)。只回答一个词：STOP 或 CONTINUE，不要任何其他内容。"},
        {"role": "user", "content": text[:120]}]}
    req = urllib.request.Request(SEM_URL, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + (os.environ.get(PLANNER_KEY_ENV) or KEY)})
    with urllib.request.urlopen(req, timeout=6) as r:
        data = json.loads(r.read().decode("utf-8"))
    ans = (data["choices"][0]["message"]["content"] or "").strip().upper()
    return "STOP" in ans

def _squash_punct(s):
    """去掉空白与标点，供续传前缀比对（「小助手，打开」vs「小助手打开」）。"""
    return re.sub(r"[\s，,。.！!？?：:、~～]", "", s or "")

def _norm_for_wake(text):
    """去首尾空白和标点，供唤醒/停止匹配。"""
    return text.strip().strip(" ，,。.！!？?：:、~～").lower()

def _wake_list(wake):
    """统一唤醒词入参 → 词表（去空、去重、按长度降序便于最长词优先匹配）。
    接受 str（单个或逗号分隔）或 list/tuple；None/空 → [] 表示关闭唤醒门。"""
    if wake is None:
        return []
    if isinstance(wake, str):
        ws = [w.strip() for w in wake.replace("，", ",").split(",") if w.strip()]
    else:
        ws = [str(w).strip() for w in wake if str(w).strip()]
    return sorted({w.lower() for w in ws}, key=lambda w: (-len(w), w))

def parse_wake_arg(s):
    """--wake 值解析：'' → 关闭；'电脑' → ['电脑']；'电脑,小助手' → 两词。"""
    return _wake_list(s) if s else []

def _parse_words(s):
    """逗号分隔词表（停止词等）：'停,停止,stop' → set（小写）。"""
    if isinstance(s, str):
        return {w.strip().lower() for w in s.replace("，", ",").split(",") if w.strip()}
    return {str(w).strip().lower() for w in (s or []) if str(w).strip()}

def gate(text, busy, last_end, wake, now=None):
    """决定一句话怎么处理。返回 (action, cleaned_text, reason)
    action: task=执行 / stop=刹车 / ignore=丢弃
    wake: 词表（list）或兼容旧的单个 str；空 = 关闭唤醒门
    """
    wakes = _wake_list(wake)
    text = text.strip()
    now = now if now is not None else time.time()
    # 停止词：精确匹配（可带唤醒词前缀），防止长句里带"停"字误触发。
    # 必须在"太短"守卫之前——即时刹车快路 fire 出来的整句就是单字「停」，不能被吞。
    norm = _norm_for_wake(text)
    bare = strip_wake(strip_wake_prefix(norm, wakes), wakes) if wakes else norm
    if bare in STOP_WORDS:
        return ("stop", bare, "停止词")
    comp = re.sub(r"(.)\1+", r"\1", bare)  # 压缩连续重复字：「停停停」→「停」
    if comp in STOP_WORDS:
        return ("stop", comp, "停止词(重复)")
    if len(text) < 2:
        return ("ignore", "", "太短")
    if busy:
        return ("ignore", "", "任务执行中")
    if wakes:
        # 唤醒门：任一词在句首即唤醒（允许前面带"嘿/喂"等语气词；"小电脑帮我"里的"电脑"不算）
        wake_norm = strip_wake_prefix(norm, wakes)
        hit = next((w for w in wakes if wake_norm.startswith(w) and len(wake_norm) > len(w)), None)
        if hit:
            return ("task", strip_wake(bare, wakes), "唤醒:" + hit)
        if now - last_end <= FOLLOWUP_SEC:
            return ("task", text, f"跟进窗口({FOLLOWUP_SEC}s内)")
        return ("ignore", "", "未唤醒(需喊「%s」或%d秒内跟进)" % ("/".join(wakes), FOLLOWUP_SEC))
    return ("task", text, "唤醒门已关闭")

def strip_wake_prefix(text, wake):
    """去掉唤醒词前的语气词：「嘿电脑」→「电脑…」。唤醒词不在开头则原样返回。"""
    for f in WAKE_PREFIX_FILLERS:
        if text.startswith(f) and len(text) > len(f):
            text = text[len(f):].strip(" ，,。.！!？?：:、~～")
            break
    return text

def strip_wake(text, wake):
    """剥掉句首唤醒词（词表最长优先）和它后面的标点/空白：「电脑，打开计算器」→「打开计算器」"""
    low = text.lower()
    for w in _wake_list(wake):
        if low.startswith(w) and len(low) > len(w):
            text = text[len(w):]
            break
    return text.strip(" ，,。.！!？?：:、~～")

def extract_text(ev):
    """DashScope 转写文字可能在 completed.transcript / delta.text / delta.delta / item.* 中。"""
    for k in ("transcript", "text", "delta"):
        v = ev.get(k)
        if isinstance(v, str) and v.strip():
            return v
    item = ev.get("item")
    if isinstance(item, dict):
        for k in ("transcript", "text"):
            v = item.get(k)
            if isinstance(v, str) and v.strip():
                return v
    return ""

def wav_pcm(path):
    with wave.open(path, "rb") as w:
        rate, nch = w.getframerate(), w.getnchannels()
        raw = w.readframes(w.getnframes())
    import numpy as np
    a = np.frombuffer(raw, dtype="<i2").reshape(-1, nch).mean(axis=1)
    if rate != SR:
        idx = (np.arange(int(len(a) * SR / rate)) * rate / SR).astype(int)
        a = a[idx]
    return a.astype("<i2").tobytes()

# ---- 省 token：本地能量 VAD 门（车机式"本地听、云端只为有效语音付费"）----
VAD_THR = 0.010          # RMS 阈值：低于视为静音，不向云端推帧（实测说话 RMS ~0.1+，静音 ~0.002）
VAD_RELEASE = 0.85       # 连续静音这么久才停推（防词间停顿截断；须 > 云端 server_vad silence 700ms，否则 completed 不来、末字被截）
VAD_PREROLL = 0.3        # 触发前预推这么久的历史音频（防吞句首字）
# ---- 本地 KWS 唤醒门（sherpa-onnx KeywordSpotter）：命中后冲刷预滚，含唤醒词本身一起上云 ----
KWS_PREROLL_SEC = 2.0    # 未命中时本地保留的预滚时长（覆盖唤醒词 + 可能的语气词前缀）

# ---- LMR 记忆接入已迁入 cabin_memory.py（座舱库自包含：管家层 L1~L3 + 背景底库 L4）----

# ---- 测试过程日志留存（openspec: run-logging）：每次会话 tee 双写落盘，事后可调试回放 ----
LOG_KEEP = 100  # 保留最近 100 个会话日志，旧的自动清理

class Tee:
    """stdout 双写：终端照常滚，同时完整落盘（闸门判定/ASR 原文/执行轮次/刹车/层2 全入档）。
    写失败静默降级，绝不影响主流程。"""
    def __init__(self, fp, orig):
        self.fp, self.orig = fp, orig

    def write(self, s):
        try:
            self.fp.write(s)
            self.fp.flush()
        except Exception:
            pass
        return self.orig.write(s)

    def flush(self):
        try:
            self.fp.flush()
        except Exception:
            pass
        self.orig.flush()

    def __getattr__(self, name):
        return getattr(self.orig, name)

def setup_logging(log_dir):
    """开会话日志并接管 stdout。返回日志路径；任何失败静默返回 None（不写就不写）。"""
    try:
        os.makedirs(log_dir, exist_ok=True)
        logs = sorted(glob.glob(os.path.join(log_dir, "run-*.log")),
                      key=os.path.getmtime, reverse=True)
        for stale in logs[LOG_KEEP:]:
            try:
                os.remove(stale)
            except OSError:
                pass
        path = os.path.join(log_dir, "run-%s.log" % time.strftime("%Y%m%d-%H%M%S"))
        sys.stdout = Tee(open(path, "a", encoding="utf-8"), sys.stdout)
        return path
    except Exception:
        return None

class Bridge:
    def __init__(self, args):
        self.args = args
        self.q = asyncio.Queue()
        self.current = ""
        self.busy = False
        self.loop = None
        self.proc = None          # 当前执行的 freefall 子进程（停止词刹车用）
        self.started_at = time.time()
        # 启动冷窗：还没执行过任务，不在跟进窗口内（与 _kws_open 的 last_end >= started_at 口径一致）。
        # 原为 started_at - FOLLOWUP_SEC：Windows 时钟粒度粗时 now 与 started_at 落在同一 tick，
        # now - last_end 恰好 == FOLLOWUP_SEC → 启动瞬间被误判成「跟进窗口」，首句免唤醒就被放行。
        self.last_end = 0.0
        self.t0 = None            # 当前任务开始时间
        self.pending_wake = None  # 唤醒词单独成句的挂起时刻（拼接窗口用）
        self.tainted = False      # 本句是否开始于任务执行期间（执行中听到的话进邮箱/过滤）
        # 指令邮箱（add-command-mailbox）：执行中听到的话排队，任务结束接力执行
        self.mailbox = mbx_mod.CommandMailbox(maxlen=getattr(args, "mailbox_max", mbx_mod.MAILBOX_MAX))
        self.last_task_text = ""   # 最近一轮任务原话（改口续做的基准，add-midtask-redirect）
        self._redirect_count = 0   # 当前任务链连续改口次数（>3 降级为普通排队）
        self._pending_mail_meta = None  # 邮箱接力条目附带的续做元信息（_kick_mailbox → _run_task 消费）
        self._mail_tasks = set()  # 邮箱接力任务引用（退出时取消）
        self._distilling = False  # 蒸馏是否在跑（add-memory-distill）
        self._distill_tasks = set()
        # 即时刹车统计（层1/层2）
        self.stat = {"instant_cand": 0, "instant_brake": 0, "sem_calls": 0, "sem_stop": 0}
        # 声纹门（提案 add-voiceprint-gate）：说话期间旁路累积整段，fire 前判说话人
        self.cur_utt = []          # float32 帧累积（封顶 10s）
        self.cur_utt_ready = False
        self.vp_prof = None        # 声纹档案（run 时懒加载）
        self.vp_stat = {"checked": 0, "blocked": 0, "gray": 0}  # gray：灰区放行计数（add-voiceprint-re-enroll）
        self._prep_cancel = None   # 待执行阶段（已过闸门、尚未进 hand）的取消信号：这期间说「停」也能刹
        self._vp_warm_task = None  # 声纹模型后台预热任务
        self.ambient = None        # 环境账本（add-eyes-presence-watch）：在场状态 + 最近一次视觉观察摘要
        self._watch = None         # 持续在场监测线程（PresenceWatcher；--watch on 时启动）
        # 人脸身份（add-face-identity）：主人问候 / 离开锁屏 / 陌生人 guest
        self._identifier = None    # 人脸识别器 f(jpeg)->(who, score)（模型未注册/依赖缺失时为 None）
        self._greet_lock = threading.Lock()
        self._last_greet_ts = 0.0  # 上次问候时刻（10s 去抖）
        self.last_greet_text = ""  # 最近一次问候文本（便于测试/日志）
        self._greet_count = 0
        self._lock_cancel = None   # 锁屏倒计时取消信号（threading.Event）
        self._lock_timer = None    # 锁屏倒计时线程
        self._lock_fn = None       # 可注入锁屏函数（测试用；None→_default_lock_workstation）
        self._lock_count = 0
        self._wav_done_t = None  # 分段喂入完成时刻（收尾退出判定）
        # VAD 状态
        self.speaking = False
        self.last_loud = 0.0
        self.preroll = deque()    # 触发前预推缓冲
        self.preroll_frames = 0
        self.pushed_sec = 0.0     # 统计：实际推上云的音频秒数
        self.skipped_sec = 0.0    # 统计：本地拦截未推的秒数
        # 本地 KWS 唤醒门（add-local-kws-wake）
        self.kws = None           # KwsGate 实例（run 时加载）
        self.kws_active = False
        self.kws_why = ""
        self.kws_join_until = 0.0  # 命中后本地拼接窗口截止（期间音频经 VAD 正常上云）
        self.kws_pre = deque()     # 未命中时预滚（float32 帧），命中即冲刷上云
        self.kws_pre_frames = 0
        self.kws_stat = {"detected": 0, "flushed": 0, "blocked_sec": 0.0}
        # 会话工作记忆（add-session-working-memory）：进程内最近几轮任务+动作摘要，默认 on
        self.last_actions = []    # 当前任务执行器写入的动作摘要（可选契约）
        if getattr(args, "workmem", "on") != "off":
            self.workmem = WorkingMemory(
                max_turns=getattr(args, "workmem_turns", WORKMEM_TURNS),
                ttl_sec=getattr(args, "workmem_ttl", WORKMEM_TTL_SEC))
        else:
            self.workmem = None
        # Harness 编排（add-harness-orchestration）：分段打点 + JSONL trace + 播报出口
        # 同时兼容测试用 __new__ 构造（_harness/_announcer 惰性兜底）
        self.harness = None
        self.announcer = None
        self._mute_until = 0.0   # 播报/回声静音窗截止（TTS 播报期间与尾巴，耳朵丢弃 ASR 事件）
        self._announce_text = ""     # 当前正在播报的文本（热停防回声比对）
        self._speaking_trace = None  # 当前正在播报的轮次轨迹
        self._swallow_until = 0.0    # 热停后的吞句窗截止（吞掉「停一下」残余转写，防回灌闸门）
        self._overhear_text = ""     # 播报中听到的当前句文本（抢话候选，add-voice-barge-in）
        self._overhear_t = 0.0       # 上述文本最后更新时间（静默兜底用）
        self._echo_guard = None      # 播报文本账本（add-echo-guard：拼音级回声/双讲判定，惰性建）
        self._echo_block_logged = False   # 本轮已打印过 [回声拦截]
        self._echo_replace_logged = False  # 本轮已打印过 [双讲]（播后剥离）
        # 敏感操作确认闸（add-confirm-gate，v0.38.0）：命中敏感词执行前暂停等待「确认/取消」
        self._confirm_lock = threading.Lock()
        self._confirm_pending = False   # 正在等主人确认（on_sentence 据此只收确认词）
        self._confirm_event = None      # threading.Event：确认词到达置位
        self._confirm_result = None     # 'yes' | 'no'
        self._confirm_meta = None       # {task, reason, source, deadline}
        self._confirm_task_approved = False  # 本轮任务已在执行前确认过（动作级不再重复问）
        self.confirm_stat = {"asked": 0, "yes": 0, "no": 0, "timeout": 0}
        # 常驻桌面壳（add-desktop-shell）：--shell on 时 run() 开头启动，off 时保持 None 零开销
        self.shell = None
        self._shell_stop_hold_until = 0.0  # 「已停止」展示保持截止（避免立刻被 idle 覆盖）
        self._init_harness()

    def _init_harness(self):
        """建会话级编排器与播报器（args 缺字段时按默认 on/console，兼容旧桩）。"""
        a = getattr(self, "args", None)
        enabled = getattr(a, "harness", "on") != "off"
        trace_path = getattr(a, "trace_file", None) or None
        if not trace_path and not getattr(a, "no_log", True):
            trace_path = os.path.join(getattr(a, "log_dir", "logs") or "logs", "traces.jsonl")
        try:
            self.harness = Harness(enabled=enabled, trace_path=trace_path)
        except Exception:
            self.harness = Harness(enabled=False)
        an_name = getattr(a, "announce", "console")
        try:
            if str(an_name or "").strip().lower() == "tts":
                self.announcer = get_announcer(
                    "tts",
                    provider=getattr(a, "tts_provider", None) or DEFAULT_TTS_PROVIDER,
                    voice=getattr(a, "tts_voice", None) or None,
                    rate=getattr(a, "tts_rate", None) or None,
                    stream=str(getattr(a, "tts_stream", "on") or "on").strip().lower() != "off")
            else:
                self.announcer = get_announcer(an_name)
        except Exception:
            self.announcer = get_announcer("console")

    def _h(self):
        if getattr(self, "harness", None) is None:
            self._init_harness()
        return self.harness

    def _announcer_obj(self):
        if getattr(self, "announcer", None) is None:
            self._init_harness()
        return self.announcer

    def _ears_muted(self):
        """播报回声窗：TTS 播报中或播后尾巴期间，耳朵丢弃 ASR 事件（防听到自己）。"""
        if time.time() < getattr(self, "_mute_until", 0.0):
            return True
        try:
            fn = getattr(self._announcer_obj(), "in_speech", None)
        except Exception:
            return False
        if callable(fn):
            try:
                return bool(fn())
            except Exception:
                return False
        return False

    def _echo_guard_obj(self):
        """播报文本账本（add-echo-guard）：惰性创建，兼容 __new__ 构造的测试桩。"""
        g = getattr(self, "_echo_guard", None)
        if g is None:
            g = echo_guard_mod.EchoGuard()
            self._echo_guard = g
        return g

    def _echo_verdict(self, heard):
        """人机同说区分（add-echo-guard）：把听到的文本对照电脑最近播报的文本判定。

        - 拼音级对齐（同音错字等价）→ echo / mixed（残余=人说的部分）/ human
        - 账本 = EchoGuard 最近 TTL 内播报文本 + 当前 _announce_text（兼容旧桩/直设）
        - 显式唤醒词前缀（且电脑最近没说过以该唤醒词开头的话）→ 一定是真人在叫我 → human
        """
        g = self._echo_guard_obj()
        try:
            texts = list(g.recent_texts())
        except Exception:
            texts = []
        cur = " ".join(str(getattr(self, "_announce_text", "") or "").split())
        if cur:
            ncur = echo_guard_mod.normalize_text(cur)
            if ncur and all(echo_guard_mod.normalize_text(t) != ncur for t in texts):
                texts.append(cur)
        ns = echo_guard_mod.normalize_text(heard)
        if not ns:
            return echo_guard_mod.EchoVerdict("empty", "", 0.0, 0)
        try:
            wakes = _wake_list(getattr(getattr(self, "args", None), "wake", None))
        except Exception:
            wakes = []
        for w in sorted(wakes or (), key=len, reverse=True):
            nw = echo_guard_mod.normalize_text(w)
            if nw and ns.startswith(nw):
                if not any(echo_guard_mod.normalize_text(t).startswith(nw) for t in texts):
                    return echo_guard_mod.EchoVerdict("human", ns, 0.0, 0)
                break
        return echo_guard_mod.classify_texts(heard, texts)

    def _echo_gate_text(self, text):
        """播报结束后的防自循环过滤（add-echo-guard）：返回 (action, 文本)。

        action: pass（放行）/ replace（剥掉电脑回声，只留人说的部分）/ drop（整句是回声或噪声）。
        只在账本 TTL 内有播报记录时起作用；显式唤醒词已由 _echo_verdict 判 human。
        """
        v = self._echo_verdict(text)
        if v.label == "echo":
            return "drop", ""
        if v.label == "mixed":
            if v.coverage >= echo_guard_mod.ECHO_PURE_COVER and len(v.residual) < 2:
                return "drop", ""
            return ("replace", v.residual) if v.residual else ("drop", "")
        return "pass", text

    def _swallow_event(self, t):
        """热停后的吞句窗：窗口内吞掉残余转写，遇 speech_started（新句）提前结束。返回 True=吞掉。"""
        su = getattr(self, "_swallow_until", 0.0) or 0.0
        if not su or time.time() >= su:
            return False
        if t == "speech_started":
            self._swallow_until = 0.0
        return True

    def _hot_stop_on(self):
        """播报热停开关（--tts-interrupt，默认 on；兼容测试桩缺字段）。"""
        a = getattr(self, "args", None)
        return str(getattr(a, "tts_interrupt", "on") or "on").strip().lower() != "off"

    def _barge_in_on(self):
        """播报抢话开关（--barge-in，默认 on）；须热停开关同开（半开耳朵由 tts_interrupt 管）。"""
        a = getattr(self, "args", None)
        return str(getattr(a, "barge_in", "on") or "on").strip().lower() != "off"

    def _overhear_reset(self):
        """清空播报中偷听到的句子文本（抢话候选）。"""
        self._overhear_text = ""
        self._overhear_t = 0.0

    def _hot_stop_try(self, heard):
        """播报中半开耳朵：听到短促停词（且不是自己播报的回声）→ 立刻掐掉播报。
        返回命中词（已打断）或 None。由主循环在静音分支里对 delta/completed 调用。"""
        if not self._hot_stop_on():
            return None
        try:
            ann = self._announcer_obj()
        except Exception:
            return None
        if not getattr(ann, "audible", False) or not hasattr(ann, "stop"):
            return None
        if not getattr(ann, "speaking", False):
            return None  # 播完（尾巴期）或尚未开播：没东西可掐
        if getattr(ann, "interrupted", False):
            return None  # 本句播报已被打断过：残留转写不重复触发（防同一次打断重复打印）
        verdict = self._echo_verdict(heard)
        if verdict.label == "echo":
            return None  # 自己的播报声被听到了 → 忽略（拼音级比对，同音错字也认）
        target = verdict.residual if (verdict.label == "mixed" and verdict.residual) else heard
        wakes = _wake_list(getattr(getattr(self, "args", None), "wake", None))
        hit = hot_stop_hit(target, wakes)
        if not hit:
            return None
        try:
            try:
                ann.stop_kind = "热停"
                if getattr(self, "_speaking_trace", None) is not None:
                    self._speaking_trace._stop_kind = "热停"  # 打断类型记在当轮轨迹上（防下一轮播报复位竞态）
            except Exception:
                pass
            stopped = bool(ann.stop())
        except Exception:
            stopped = False
        if not stopped:
            return None
        self._swallow_until = time.time() + HOT_STOP_SWALLOW_SEC
        self._mute_until = 0.0  # 播报已掐断：没有回声尾巴，耳朵立刻恢复（残余转写由吞句窗吞掉）
        self._overhear_reset()
        print(f"\n  [热停] 听到「{hit}」→ 已打断播报", flush=True)
        return hit

    def _barge_in_try(self, heard):
        """播报中抢话（add-voice-barge-in）：听到非停词、非回声的新指令 → 打断播报并返回待执行文本。

        条件：tts_interrupt on 且 barge_in on；可打断播音器；正在播报（speaking）或播后尾巴（in_speech）；
        未被本句打断过；剥掉播报回声后的残余 ≥ BARGE_MIN_CHARS 字。残余若是热停词 → 转热停，不执行。
        播报中命中会 ann.stop()（stop_kind="抢话"）；尾巴期命中不打断，直接接住接续指令。"""
        if not (self._hot_stop_on() and self._barge_in_on()):
            return None
        try:
            ann = self._announcer_obj()
        except Exception:
            return None
        if not getattr(ann, "audible", False) or not hasattr(ann, "stop"):
            return None
        if getattr(ann, "interrupted", False):
            return None  # 已被热停/抢话打断过：残留转写不再处理
        speaking = bool(getattr(ann, "speaking", False))
        if not speaking:
            fn = getattr(ann, "in_speech", None)
            try:
                in_tail = bool(callable(fn) and fn())
            except Exception:
                in_tail = False
            if not in_tail:
                return None  # 不在播报/尾巴窗口：走正常闸门链路
        verdict = self._echo_verdict(heard)
        if verdict.label == "echo":
            return None  # 纯回声：忽略
        if verdict.label == "mixed":
            residual = verdict.residual
        elif verdict.label == "human":
            residual = verdict.residual or echo_guard_mod.normalize_text(heard)
            if len(residual) <= 1:
                return None  # 单字（「停」等）由热停路径处理，不当抢话候选
        else:
            return None
        if not residual:
            return None
        wakes = _wake_list(getattr(getattr(self, "args", None), "wake", None))
        if hot_stop_hit(residual, wakes):
            # 回声夹着停词（「已停止任务停」）→ 热停优先，不执行
            self._hot_stop_try(residual)
            return None
        cand = residual.strip(" ，,。.！!？?：:、~～")
        if len(cand) < BARGE_MIN_CHARS:
            return None
        if verdict.label == "mixed":
            print(f"\n  [双讲] 剥掉电脑回声（覆盖 {int(round(verdict.coverage * 100))}%）→ 人说的「{cand}」",
                  flush=True)
        if speaking:
            try:
                try:
                    ann.stop_kind = "抢话"
                    if getattr(self, "_speaking_trace", None) is not None:
                        self._speaking_trace._stop_kind = "抢话"
                except Exception:
                    pass
                stopped = bool(ann.stop())
            except Exception:
                stopped = False
            if not stopped:
                return None
        self._mute_until = 0.0
        self._swallow_until = time.time() + HOT_STOP_SWALLOW_SEC
        self._overhear_reset()
        if speaking:
            print(f"\n  [抢话] 播报中听到「{cand}」→ 已打断播报，转执行", flush=True)
        else:
            print(f"\n  [抢话] 播报间隙听到「{cand}」→ 接续执行", flush=True)
        return cand

    def _mouth_on(self, fast=False):
        """嘴的生成侧流式开关（add-mouth-token-stream）：off / --announce off 否；
        auto 排除快路径、测试占位（--fake-busy）与 --dry-run；on 全用；需模型 key 存在（缺 key 安静回退固定文案）。"""
        a = getattr(self, "args", None)
        mode = str(getattr(a, "mouth", "auto") or "auto").strip().lower()
        if mode == "off":
            return False
        if str(getattr(a, "announce", "console") or "console").strip().lower() == "off":
            return False
        if mode != "on":
            if fast or getattr(a, "fake_busy", 0) or getattr(a, "dry_run", False):
                return False
        try:
            return bool(os.environ.get(PLANNER_KEY_ENV, ""))
        except Exception:
            return False

    async def _announce(self, trace, text, sentence_iter=None):
        """播报阶段（broadcast，可插拔出口）：console 打印 [播报]、tts 真说出口、off 静默；记录到 trace。
        语音播报（audible）在工作线程合成+播放；期间耳朵半开（热停词掐播报、非停词新指令抢话执行，其余防回声丢弃）。
        被打断时 broadcast 段 note 追加「·热停」或「·抢话」、不设回声尾巴。
        sentence_iter（add-mouth-token-stream）：生成侧句子流口播——TTS 出口走 say_stream 边收句边合成边播，
        on_partial 实时刷新回声比对文本；非 TTS 出口拼整段再播；生成异常/空 → 同一播报段回退固定文案 text。"""
        spoken = ""
        self._set_shell("speaking", getattr(self, "last_task_text", "") or None)
        with trace.stage("broadcast") as sp:
            ann = self._announcer_obj()
            audible = bool(getattr(ann, "audible", False))
            interrupted = False
            try:
                if audible:
                    self._mute_until = time.time() + 30.0  # 合成+播放全程屏蔽耳朵（finally 按结果重设）
                    self._announce_text = ("" if sentence_iter is not None
                                           else " ".join(str(text or "").split())[:_ANN_MSG_MAX])
                    self._echo_guard_obj().begin(self._announce_text)  # 播报账本：人机同说区分/防自循环
                    self._speaking_trace = trace
                    try:
                        ann.stop_kind = None  # 新一轮播报：清上一轮的打断类型
                        trace._stop_kind = ""
                    except Exception:
                        pass
                try:
                    streamed = False
                    if sentence_iter is not None:
                        if audible and hasattr(ann, "say_stream"):
                            def _on_partial(so_far):
                                if getattr(self, "_speaking_trace", None) is trace:
                                    self._announce_text = " ".join(str(so_far or "").split())[:_ANN_MSG_MAX]
                                    try:
                                        self._echo_guard_obj().update(self._announce_text)
                                    except Exception:
                                        pass
                            try:
                                spoken = await asyncio.to_thread(ann.say_stream, sentence_iter, _on_partial)
                            except Exception as e:
                                print(f"  [嘴巴] 生成异常（{type(e).__name__}）→ 回退固定播报", flush=True)
                                spoken = ""
                            if not spoken:
                                print("  [嘴巴] 生成结果为空 → 回退固定播报", flush=True)
                            streamed = bool(spoken)
                        else:
                            try:
                                full = await asyncio.to_thread(
                                    lambda: "".join(str(x) for x in sentence_iter))
                            except Exception as e:
                                print(f"  [嘴巴] 生成异常（{type(e).__name__}）→ 回退固定播报", flush=True)
                                full = ""
                            full = " ".join(str(full or "").split())[:_ANN_MSG_MAX]
                            if full:
                                streamed = True
                                if audible:
                                    try:
                                        self._echo_guard_obj().update(full)
                                    except Exception:
                                        pass
                                    spoken = await asyncio.to_thread(ann.say, full)
                                else:
                                    spoken = ann.say(full)
                    if sentence_iter is not None and not streamed:
                        # 生成流失败/为空 → 固定文案回退（同一播报段；回声比对文本同步刷新）
                        if audible:
                            self._announce_text = " ".join(str(text or "").split())[:_ANN_MSG_MAX]
                            try:
                                self._echo_guard_obj().update(self._announce_text)
                            except Exception:
                                pass
                        if not spoken:
                            if audible:
                                spoken = await asyncio.to_thread(ann.say, text)
                            else:
                                spoken = ann.say(text)
                    elif sentence_iter is None:
                        if audible:
                            spoken = await asyncio.to_thread(ann.say, text)
                        else:
                            spoken = ann.say(text)
                finally:
                    if audible:
                        # 打断类型记在本轮 trace 上（_hot_stop_try/_barge_in_try 在 stop() 前写入）：
                        # 抢话会立刻起下一轮播报，下一轮复位 announcer 状态不能影响本轮收尾。
                        kind = str(getattr(trace, "_stop_kind", "") or "")
                        interrupted = bool(kind) or bool(getattr(ann, "interrupted", False))
                        if interrupted and not kind:
                            kind = str(getattr(ann, "stop_kind", "") or "") or "热停"
                        if getattr(self, "_speaking_trace", None) is trace:
                            # 下一轮播报已接管（_speaking_trace 指向新轮）→ 不覆盖它的静音窗/播报文本
                            try:
                                self._echo_guard_obj().finish(spoken or None)
                            except Exception:
                                pass
                            self._announce_text = ""
                            self._speaking_trace = None
                            if interrupted:
                                self._mute_until = 0.0
                            else:
                                self._mute_until = time.time() + ECHO_TAIL_SEC
                if spoken:
                    sp.note = (spoken + "·" + kind) if interrupted else spoken
                else:
                    sp.status = "skip"
                    sp.note = "播报关闭"
            except Exception as e:
                sp.status = "error"
                sp.note = f"播报异常:{type(e).__name__}"
        return spoken

    def _kws_open(self, now):
        """KWS 放行开窗：执行中（要听停止词）/ 任务后跟进窗口 / 唤醒命中后的拼接窗口。"""
        if self.busy:
            return True
        if self.last_end >= self.started_at and now - self.last_end <= FOLLOWUP_SEC:
            return True
        return now <= self.kws_join_until

    def _kws_flush(self, mono, now, frames, hits):
        """KWS 命中：冲刷预滚（含唤醒词本身，ASR 文本才有句首唤醒词）+ 当前帧上云。
        同时进入 speaking，后续帧交 VAD 正常推到静音释放。"""
        pre = list(self.kws_pre)
        self.kws_pre.clear()
        self.kws_pre_frames = 0
        self.kws_stat["flushed"] += 1
        print(f"\n  [KWS] 本地命中「{'/'.join(hits)}」→ 开推（预滚 {sum(len(m) for m in pre)/SR:.2f}s 含唤醒词）",
              flush=True)
        self.speaking = True
        self.last_loud = now
        utt = []
        for m in pre:
            self.loop.call_soon_threadsafe(self.q.put_nowait, (m * 32767).astype("<i2").tobytes())
            self.pushed_sec += len(m) / SR
            utt.append(m)
        self.loop.call_soon_threadsafe(self.q.put_nowait, (mono * 32767).astype("<i2").tobytes())
        self.pushed_sec += frames / SR
        utt.append(mono.copy())  # 必须拷贝：mic_cb 的 mono 是 sounddevice 复用缓冲的视图，不拷会被后续帧覆盖
        self.cur_utt = utt[-max(1, int(SR * 10 / max(frames, 1))):]  # 声纹旁路封顶 10s
        self.cur_utt_ready = False

    def mic_cb(self, indata, frames, t, status):
        """本地 KWS + 能量 VAD 双门：KWS 未命中音频不出本地；命中才开推（含预滚）。
        VAD 静音不推帧（省 token），检测到说话才推（带预滚防吞字）。
        执行中也生效——停止词依然听得见。--no-vad 时退回全推。"""
        mono = indata.reshape(-1)
        now = time.time()
        if self.kws_active:
            hits = self.kws.accept(mono)
            open_ = self._kws_open(now)
            if hits:
                self.kws_stat["detected"] += 1
                self.kws_join_until = now + WAKE_JOIN_SEC
                if not open_:
                    self._kws_flush(mono, now, frames, hits)
                    return
                # 已开窗（执行中/跟进/拼接）：不重复冲刷，走下面 VAD 正常推帧
            elif not open_:
                # 本地拦截：只进预滚缓冲（命中时连同唤醒词一起上云），单独计 KWS 拦截量
                self.kws_pre.append(mono.copy())
                self.kws_pre_frames += frames
                while self.kws_pre_frames > int(SR * KWS_PREROLL_SEC):
                    dropped = self.kws_pre.popleft()
                    self.kws_pre_frames -= len(dropped)
                self.kws_stat["blocked_sec"] += frames / SR
                return
            if open_:
                self.kws_pre.clear()
                self.kws_pre_frames = 0
        if self.args.no_vad:
            pcm = (mono * 32767).astype("<i2").tobytes()
            self.pushed_sec += frames / SR
            self.loop.call_soon_threadsafe(self.q.put_nowait, pcm)
            return
        rms = float(np.sqrt((mono * mono).mean()))
        pcm = (mono * 32767).astype("<i2").tobytes()
        now = time.time()
        if self.speaking:
            self.loop.call_soon_threadsafe(self.q.put_nowait, pcm)
            self.pushed_sec += frames / SR
            # 声纹旁路：说话期间累积整段（封顶 10s），供 fire 前说话人判定
            # 必须 copy：sounddevice 回调的 indata 缓冲是复用的，存视图会让所有块都指向最后一帧
            #（真麦实测：所有块同指一帧 → 声纹判定的是静音尾帧 → 主人连续 sim=0.619 被误拦）
            if sum(len(x) for x in self.cur_utt) < SR * 10:
                self.cur_utt.append(mono.copy())
            if rms >= VAD_THR:
                self.last_loud = now
            elif now - self.last_loud > VAD_RELEASE:
                self.speaking = False
                self.preroll.clear()
                # 注意：cur_utt 是帧块列表（每块几十 ms），就绪要按「样本数」判 ≥0.5s，
                # 不能按 len(cur_utt)（块数永远到不了 8000，声纹门会被静默跳过——2026-12-20 真麦实测抓到）
                self.cur_utt_ready = sum(len(x) for x in self.cur_utt) >= int(SR * 0.5)
                extra = f" / KWS拦截 {self.kws_stat['blocked_sec']:.1f}s" if self.kws_active else ""
                print(f"  [VAD] 静音停推（本次推 {self.pushed_sec:.1f}s / 本地拦截 {self.skipped_sec:.1f}s{extra}）", flush=True)
        else:
            self.preroll.append(pcm)
            self.preroll_frames += frames
            self.skipped_sec += frames / SR
            while self.preroll_frames > SR * VAD_PREROLL:  # 预滚只留 0.3s，防吞句首又不白推
                dropped = self.preroll.popleft()
                self.preroll_frames -= len(dropped) // 2
            if rms >= VAD_THR:
                self.speaking = True
                self.last_loud = now
                self.cur_utt = [mono.copy()]  # 新句开始，声纹旁路重置（拷贝，防复用缓冲覆盖）
                self.cur_utt_ready = False
                print(f"  [VAD] 检测到说话 → 开始推送（此前本地拦截 {self.skipped_sec:.1f}s）", flush=True)
                for pre in self.preroll:
                    self.loop.call_soon_threadsafe(self.q.put_nowait, pre)
                    self.pushed_sec += len(pre) / 2 / SR
                self.preroll.clear()
                self.preroll_frames = 0
                self.loop.call_soon_threadsafe(self.q.put_nowait, pcm)
                self.pushed_sec += frames / SR

    async def _feed_wavs(self, channel, files):
        """分文件接力喂入（经 ASR 通道契约，不直接碰 WS）：第 i 段喂完 commit 后，若还有下一段
        则等 busy 置位（上一段已触发任务）再喂下一段。结束后标记 _wav_done_t 供主循环静默收尾退出。"""
        try:
            for i, f in enumerate(files):
                pcm = wav_pcm(f)
                print(f"[WAV{i+1}] {os.path.basename(f)} {len(pcm)/32000:.1f}s", flush=True)
                for j in range(0, len(pcm), CHUNK):
                    await channel.send(pcm[j:j+CHUNK])
                    await asyncio.sleep(CHUNK / SR)
                await channel.commit()
                print(f"[WAV{i+1}] commit 完成", flush=True)
                if i < len(files) - 1:
                    t0 = time.time()
                    while not self.busy and time.time() - t0 < 20:
                        await asyncio.sleep(0.05)
                    print(f"[WAV] 下一段喂入（busy={self.busy}，等待 {time.time()-t0:.1f}s）", flush=True)
                    await asyncio.sleep(0.3)  # 留出 delta 处理间隙
            self._wav_done_t = time.time()
            print("[WAV] 全部喂入完成", flush=True)
        except Exception as e:
            import traceback
            print(f"[WAV feeder 异常] {type(e).__name__}: {e}\n{traceback.format_exc()}", flush=True)

    async def _feed_wav_mic(self, files):
        """离线模拟麦克风：wav 按实时节奏逐 80ms 帧走 mic_cb（KWS+VAD 全链路），
        验证「未唤醒音频不出本地、命中才推流」。结束后标记 _wav_done_t 供收尾退出。"""
        try:
            for f in files:
                pcm = wav_pcm(f)
                a = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
                print(f"[WAV-MIC] {os.path.basename(f)} {len(a)/SR:.1f}s 经本地 KWS/VAD 门实时送入", flush=True)
                tail = np.zeros(int(SR * 0.5), dtype=np.float32)  # 尾部静音：让 VAD 释放并把静音推满云端 server_vad 判定窗
                for buf in (a, tail):
                    for j in range(0, len(buf), CHUNK):
                        chunk = buf[j:j+CHUNK]
                        if len(chunk) < CHUNK:
                            chunk = np.pad(chunk, (0, CHUNK - len(chunk)))
                        self.mic_cb(chunk.reshape(-1, 1), CHUNK, None, None)
                        await asyncio.sleep(CHUNK / SR)
                await asyncio.sleep(0.2)
            self._wav_done_t = time.time()
            print("[WAV-MIC] 全部送入完成", flush=True)
        except Exception as e:
            print(f"[WAV-MIC feeder 异常] {type(e).__name__}: {e}\n{traceback.format_exc()}", flush=True)

    async def pump(self, channel):
        """音频泵：把 mic_cb/预滚推入队列的 PCM 经 ASR 通道送走（与具体 provider 解耦）。"""
        while True:
            pcm = await self.q.get()
            await channel.send(pcm)

    def execute(self, text):
        """执行器钩子（executors.py 契约）：默认 freefall，可经 bridge.toml executor 替换。"""
        return get_executor(self.args.executor).run(text, self)

    async def stop_task(self, reason):
        """终止当前任务子进程；返回是否真的刹到了任务（供播报/编排判定）。
        待执行阶段（声纹判定/记忆召回中，尚未进 hand）说「停」→ 置取消信号，_run_task 检查后不执行。"""
        mb_n = self.mailbox.clear()
        if mb_n:
            print(f"  [邮箱] 已清空 {mb_n} 条排队指令（停止即全停）", flush=True)
        chat_cancelled = False
        handle = getattr(self, "_chat_task_handle", None)
        if handle is not None and not handle.done():
            self._chat_task_cancelled = True
            self._chat_task_handle = None
            handle.cancel()
            chat_cancelled = True
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            print(f"  [刹车] {reason} → 已终止当前任务", flush=True)
            self._shell_show_stopped()
            return True
        prep = getattr(self, "_prep_cancel", None)
        if prep is not None and not prep.is_set():
            prep.set()
            print(f"  [刹车] {reason} → 已取消待执行任务", flush=True)
            self._shell_show_stopped()
            return True
        if chat_cancelled:
            print(f"  [刹车] {reason} → 已取消实时对话任务", flush=True)
            self._shell_show_stopped()
            return True
        print(f"  [提示] {reason}（当前没有任务在执行）", flush=True)
        return False

    # ---- 常驻桌面壳（add-desktop-shell）：状态回调 / 热键与浮层 Stop 同路径 ----

    def _shell_on(self):
        return str(getattr(self.args, "shell", "off") or "off").strip().lower() == "on"

    def _start_shell(self):
        """--shell on 时启动托盘/浮层/全局热键；任何缺失/异常只打印并降级，不影响主流程。"""
        if not self._shell_on() or getattr(self, "shell", None) is not None:
            return getattr(self, "shell", None)
        try:
            import shell as shell_mod  # 仅 on 时加载：--shell off 不 import 本模块也不 import tkinter
        except Exception as e:
            print(f"[壳] 桌面壳模块加载失败（{type(e).__name__}: {e}）→ 跳过", flush=True)
            return None
        try:
            opts = dict(getattr(self, "_shell_opts", None) or {})
            ctrl = shell_mod.start_shell(
                self, hotkey=getattr(self.args, "stop_hotkey", None) or shell_mod.DEFAULT_HOTKEY,
                log_dir=getattr(self.args, "log_dir", "logs"), **opts)
        except Exception as e:
            print(f"[壳] 桌面壳启动失败（{type(e).__name__}: {e}）→ 继续无壳运行", flush=True)
            self.shell = None
            return None
        self.shell = ctrl
        return ctrl

    def _stop_shell(self):
        ctrl = getattr(self, "shell", None)
        if ctrl is not None:
            try:
                ctrl.stop()
            except Exception:
                pass
        self.shell = None

    def _set_shell(self, state, task=None):
        """把状态推给桌面壳（未开/已停 → 直接返回）。壳异常绝不影响主流程。"""
        ctrl = getattr(self, "shell", None)
        if ctrl is None:
            return
        if state in ("idle", "listening") and time.time() < getattr(self, "_shell_stop_hold_until", 0.0):
            return  # 「已停止」展示保持期内不被立刻覆盖
        try:
            ctrl.set_state(state, task)
        except Exception:
            pass

    def _shell_voice_mode(self):
        """语音/实时对话（有麦克风）→ 空闲态显示「在听」；纯文字模式显示「待命」。"""
        return getattr(self.args, "text", None) is None

    def _shell_idle(self):
        """任务收尾回空闲态（邮箱还有接力任务/仍在执行 → 不回）。"""
        if getattr(self, "busy", False):
            return
        try:
            if len(self.mailbox) > 0:
                return
        except Exception:
            pass
        self._set_shell("listening" if self._shell_voice_mode() else "idle", "")

    def _shell_show_stopped(self, reason=""):
        """刹车成功：浮层显示「已停止」并保持 SHELL_STOP_HOLD_SEC 再回空闲。"""
        self._shell_stop_hold_until = time.time() + SHELL_STOP_HOLD_SEC
        self._set_shell("stopped", reason or None)
        loop = getattr(self, "loop", None)
        if loop is not None and loop.is_running():
            try:
                loop.call_later(SHELL_STOP_HOLD_SEC + 0.05, self._shell_after_hold)
            except Exception:
                pass

    def _shell_after_hold(self):
        if time.time() < getattr(self, "_shell_stop_hold_until", 0.0):
            return
        self._shell_idle()

    def request_stop_threadsafe(self, reason="热键 Stop"):
        """全局热键/浮层 Stop 入口（任意线程可调）：与喊「停」同一路径（stop_task）。"""
        loop = getattr(self, "loop", None)
        if loop is not None and loop.is_running():
            try:
                loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self.stop_task(reason)))
                return True
            except Exception:
                pass
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.kill()
                return True
        except Exception:
            pass
        return False

    def request_quit_threadsafe(self):
        """托盘「退出座舱」：向事件循环注入 KeyboardInterrupt，等价 Ctrl+C 正常收尾。"""
        loop = getattr(self, "loop", None)
        if loop is not None and loop.is_running():
            try:
                loop.call_soon_threadsafe(_raise_keyboard_interrupt)
                return True
            except Exception:
                pass
        self.quit_requested = True
        return False

    # ---- 敏感操作确认闸（add-confirm-gate）：命中 → 暂停等「确认/取消」→ 超时自动取消 ----

    def _confirm_on(self):
        return str(getattr(self.args, "confirm", "off") or "off").strip().lower() == "on"

    def _confirm_timeout(self):
        try:
            t = float(getattr(self.args, "confirm_timeout", confirm_mod.DEFAULT_CONFIRM_TIMEOUT))
        except (TypeError, ValueError):
            t = confirm_mod.DEFAULT_CONFIRM_TIMEOUT
        return t if t > 0 else confirm_mod.DEFAULT_CONFIRM_TIMEOUT

    def _confirm_keywords(self):
        """敏感词表覆盖：None=用 confirm_gate 当前生效词表（内置 + apply_settings/configure 注入的额外词）；
        传了额外词时有交集以「内置表 + 额外词」并集为准（不替换内置表，避免 --confirm-keywords 反而丢掉「删除」）。"""
        kw = getattr(self.args, "confirm_keywords", None)
        if not kw:
            return None
        if isinstance(kw, str):
            extra = list(_parse_words(kw))
        else:
            extra = [str(x).strip() for x in kw if str(x).strip()]
        if not extra:
            return None
        base = tuple(confirm_mod.effective_keywords())
        merged = list(base) + [k for k in extra if k not in base]
        return tuple(merged) or None

    async def _confirm_ask(self, task_text, reason, trace=None, timeout=None, source="执行前"):
        """播报确认句并等待主人确认（async；供任务前直接 await，或执行器线程经 confirm_action 调度）。
        返回 True=确认继续 / False=取消或超时。结果写 trace：stage `confirm`（确认闸）+ outcome 确认通过/确认取消/确认超时。"""
        own = trace is None
        if own:
            trace = self._h().begin(task_text, "确认闸")
        to = float(timeout) if timeout is not None else self._confirm_timeout()
        if to <= 0:
            to = confirm_mod.DEFAULT_CONFIRM_TIMEOUT
        ev = threading.Event()
        with self._confirm_lock:
            self._confirm_event = ev
            self._confirm_result = None
            self._confirm_pending = True
            self._confirm_meta = {"task": str(task_text or ""), "reason": reason, "source": source,
                                  "deadline": time.time() + to}
            self.confirm_stat["asked"] += 1
        prompt = confirm_mod.confirm_prompt(task_text, reason, to)
        print(f"  [确认闸] 命中敏感（{reason}）→ 暂停等确认 {to:g}s：{_short_reason(task_text, 40)}", flush=True)
        ok = False
        try:
            await self._announce(trace, prompt)
            try:
                got = await asyncio.to_thread(ev.wait, to)
            except Exception:
                got = False
            res = "yes" if (got and self._confirm_result == "yes") else (
                "no" if (got and self._confirm_result == "no") else "timeout")
            with trace.stage("confirm") as csp:
                if res == "yes":
                    self.confirm_stat["yes"] += 1
                    ok = True
                    if source == "执行前":
                        self._confirm_task_approved = True
                    csp.note = f"确认通过·{reason}"
                    print("  [确认闸] 已确认 → 继续执行", flush=True)
                    trace.set_outcome("确认通过")
                elif res == "no":
                    self.confirm_stat["no"] += 1
                    csp.note = f"已取消·{reason}"
                    print("  [确认闸] 主人取消 → 不执行", flush=True)
                    trace.set_outcome("确认取消")
                else:
                    self.confirm_stat["timeout"] += 1
                    csp.note = f"超时{to:g}s·{reason}"
                    print(f"  [确认闸] {to:g}s 无回应 → 自动取消", flush=True)
                    trace.set_outcome("确认超时")
            if not ok:
                await self._announce(trace, "已取消，没有执行。")
        finally:
            with self._confirm_lock:
                self._confirm_pending = False
                self._confirm_event = None
                self._confirm_result = None
                self._confirm_meta = None
            if own:
                self._h().finish(trace)
        return ok

    def confirm_action(self, task_text, action, proc=None, window_title=None):
        """动作级确认闸（执行器线程调用，任意线程安全）：敏感动作前挂起子进程 → 调度到事件循环等确认。
        返回 True 放行（含未命中/确认通过/本轮任务已确认过）；False 取消或超时（调用方应杀子进程收尾）。"""
        if not self._confirm_on():
            return True
        sens, why = confirm_mod.is_sensitive(task_text, action=action, window_title=window_title,
                                             keywords=self._confirm_keywords())
        if not sens:
            return True
        with self._confirm_lock:
            if self._confirm_pending:
                print(f"  [确认闸] 已有确认在等待 → 安全侧取消并行动作：{_short_reason(action, 30)}", flush=True)
                return False
            if self._confirm_task_approved:
                return True
        loop = getattr(self, "loop", None)
        if loop is None or not loop.is_running():
            print(f"  [确认闸] 无法等待确认（事件循环未运行）→ 安全侧取消动作：{_short_reason(action, 30)}",
                  flush=True)
            return False
        suspended = False
        if proc is not None:
            suspended = _suspend_process(proc)
            if suspended:
                print(f"  [确认闸] 已挂起执行器子进程 wait 确认（动作：{_short_reason(action, 30)}）", flush=True)
            else:
                print("  [确认闸] 挂起子进程失败 → 继续等确认（可能已执行到该动作）", flush=True)
        ok = False
        to = self._confirm_timeout()
        try:
            fut = asyncio.run_coroutine_threadsafe(
                self._confirm_ask(task_text, why, trace=None, timeout=to, source="动作前"), loop)
            ok = bool(fut.result(timeout=to + 10.0))
        except Exception as e:
            print(f"  [确认闸] 等待确认异常（{type(e).__name__}: {e}）→ 安全侧取消动作", flush=True)
            ok = False
        finally:
            if ok:
                if suspended:
                    _resume_process(proc)
                    print("  [确认闸] 已恢复执行器子进程继续执行", flush=True)
            else:
                try:
                    if proc is not None and proc.poll() is None:
                        proc.kill()
                        print("  [确认闸] 已终止执行器子进程（未确认动作不执行）", flush=True)
                except Exception:
                    pass
        return ok

    # ---- 短指令快路径（add-fast-command-path）：5 类确定短命令本地直办，其余回退原执行器 ----

    def _fast_cmd_on(self):
        return getattr(self.args, "fast_cmd", "on") != "off"

    async def _fast_hand(self, fm, task_text, hsp):
        """在 hand 段执行一条已命中的短指令：成功返回 0（本地动作，不调 planner）；
        动作失败/异常 → 打印原因并回退原执行器（绝不让快路径成为新故障点）。"""
        t0 = time.time()
        try:
            frc, tag, detail = await asyncio.to_thread(fast_cmd.run, fm, self)
        except Exception as e:
            frc, tag, detail = 1, "", f"{type(e).__name__}: {e}"
        ms = (time.time() - t0) * 1000
        if frc == 0:
            self.last_actions = [tag] if tag else []
            hsp.note = f"快路径·{tag} ({ms:.0f}ms)"
            tail = f" | {detail}" if detail else ""
            print(f"  [快路径] 命中 {fm.kind}：{fm.text} → {tag}（{ms:.0f}ms）{tail}", flush=True)
            return 0
        print(f"  [快路径] 动作失败（{detail or frc}）→ 回退执行器", flush=True)
        rc = await asyncio.to_thread(self.execute, task_text)
        hsp.note = f"快路径失败→回退 · 退出码 {rc}"
        return rc

    # ---- 指令邮箱（add-command-mailbox）：执行中听到的话排队 / 改口 / 停止清空 ----

    def _mailbox_on(self):
        return getattr(self.args, "mailbox", "on") != "off"

    def _mailbox_enqueue(self, text, src="执行中", steer=False, base_task=None, redirects=None):
        """入邮箱；改口（steer）先清空旧队列再插到最前。返回排队序号（1 起）或 None（满/空）。"""
        if steer:
            self.mailbox.clear()
        n = self.mailbox.enqueue(text, src=src, front=steer, base_task=base_task, redirects=redirects)
        if n is None:
            print(f"\n  [邮箱] 队列已满（{self.mailbox.maxlen} 条）→ 丢弃「{str(text)[:40]}」", flush=True)
        elif steer:
            print(f"\n  [邮箱] 改口「{str(text)[:40]}」→ 清空旧队列并排到最前（中止当前任务后执行）", flush=True)
        else:
            print(f"\n  [邮箱] 任务执行中听到「{str(text)[:40]}」→ 已排队（第 {n} 条，完成后接着执行；说「停」清空）",
                  flush=True)
        return n

    async def _mailbox_accept(self, text, src, ear_ms, bare):
        """执行中听到的话：声纹门（真麦）→ 改口/排队进邮箱 → 改口则中止当前任务。
        邮箱轮次执行时 src=邮箱，声纹在入队时已判定（避免用错句音频重复判）。"""
        h = self._h()
        tr = h.begin(text, src or "内部", ear_ms=ear_ms, ear_note="收句·邮箱")
        try:
            if (self.args.vp and not self.args.wav
                    and sum(len(x) for x in self.cur_utt) >= int(SR * 0.5)):
                audio = np.concatenate(self.cur_utt).reshape(-1)
                self.cur_utt = []
                self.cur_utt_ready = False
                try:
                    ok, sim, why = await asyncio.wait_for(
                        asyncio.to_thread(vp_check, audio, profile=self.vp_prof), 10)
                except Exception as e:
                    ok, sim, why = True, 0.0, f"判定异常放行({type(e).__name__})"
                self.vp_stat["checked"] += 1
                un = self._vp_unit()
                if not ok:
                    self.vp_stat["blocked"] += 1
                    with tr.stage("voiceprint") as vsp:
                        vsp.status = "blocked"
                        vsp.note = f"非主人 {un}={sim:.2f}"
                    with tr.stage("gate") as gsp:
                        gsp.status = "drop"
                        gsp.note = "执行中·声纹拦截"
                    tr.set_outcome("声纹拦截")
                    print(f"  [声纹] 非主人声音({un}={sim:.3f}, {why}) → 丢弃（执行中听到）", flush=True)
                    return
                if why.startswith(VP_GRAY_PREFIX):  # 灰区放行：计数 + 标注（偏主人取舍）
                    self.vp_stat["gray"] += 1
                    with tr.stage("voiceprint") as vsp:
                        vsp.note = f"灰区放行 {un}={sim:.2f}"
                    print(f"  [声纹] 灰区放行({un}={sim:.3f}, {why})", flush=True)
            steer = mbx_mod.is_steer(bare)
            qtext = mbx_mod.steer_instruction(bare) if steer else text
            # 光杆否定（「不对」「不是」「重来」）：只中止当前任务并清空队列，不把否定词当新指令执行
            if steer and (qtext in mbx_mod.STEER_BARE_NEGATIONS or len(qtext) < 2):
                with tr.stage("gate") as gsp:
                    gsp.note = "邮箱改口（光杆·只停）"
                tr.set_outcome("邮箱改口停止")
                killed = await self.stop_task("邮箱改口（只停）")
                print(f"  [邮箱] 改口（只停，不新执行）：已中止当前任务"
                      f"{'并清空队列' if killed or len(self.mailbox) == 0 else ''}", flush=True)
                return
            # 改口先把当前任务中止（stop_task 会清空旧队列），再把新指令入队——顺序不能反，
            # 否则 stop_task 的"停止即全停"会把刚入队的新指令一起清掉（端到端实测抓到）
            # 改口续做（add-midtask-redirect）：有原任务且未超上限 → 拼「原任务+改口」上下文续做；
            # 连续改口 > REDIRECT_MAX_DEFAULT 次 → 降级为普通排队（不中断当前、不拼原任务）
            base = str(getattr(self, "last_task_text", "") or "").strip()
            redirects = int(getattr(self, "_redirect_count", 0) or 0)
            degraded = False
            amended = ""
            if steer:
                if base and redirects >= mbx_mod.REDIRECT_MAX_DEFAULT:
                    degraded = True
                    print(f"  [改口] 连续改口已 {redirects} 次（上限 {mbx_mod.REDIRECT_MAX_DEFAULT}）→ 降级为普通排队",
                          flush=True)
                else:
                    old_n = len(self.mailbox)
                    if await self.stop_task("邮箱改口"):
                        print("  [邮箱] 改口 → 已中止当前任务，马上执行新指令", flush=True)
                    elif old_n:
                        self.mailbox.clear()
                        print(f"  [邮箱] 已清空 {old_n} 条排队指令（改口）", flush=True)
                    if base:
                        # 续做里保留主人原话改口（含「不对/改成」更贴近口语，spec 场景口径）；
                        # 日志仍显示提取后的新要求 qtext
                        amended = mbx_mod.amend(base, str(bare or text or "").strip())
                        redirects += 1
                        print(f"  [改口] 承接「{base[:36]}」→ {qtext[:40]}", flush=True)
            if degraded:
                n = self._mailbox_enqueue(qtext, "邮箱", steer=False)
            else:
                n = self._mailbox_enqueue(amended or qtext, "邮箱", steer=steer,
                                          base_task=base if amended else None,
                                          redirects=redirects if amended else None)
                if amended:
                    self._redirect_count = redirects
            with tr.stage("gate") as gsp:
                if n is None:
                    gsp.status = "drop"
                    gsp.note = "邮箱已满"
                    tr.set_outcome("邮箱满丢弃")
                elif degraded:
                    gsp.note = "改口降级"
                    tr.set_outcome("改口降级")
                elif steer:
                    gsp.note = "改口续做" if amended else "邮箱改口"
                    tr.set_outcome("邮箱改口")
                else:
                    gsp.note = f"邮箱排队#{n}"
                    tr.set_outcome("邮箱排队")
            if n is not None:
                self._kick_mailbox()  # 任务若恰在此刻已收尾（stop_task 返回 False）也能接上
        finally:
            h.finish(tr)

    def _kick_mailbox(self):
        """接力执行：当前空闲且邮箱非空 → 取出一条按完整链路执行（src=邮箱）。返回是否起了新轮。"""
        if self.busy or len(self.mailbox) == 0:
            return False
        item = self.mailbox.pop()
        if not item:
            return False
        txt = item["text"]
        if item.get("base_task"):
            print(f"  [邮箱] 改口续做：{txt[:60]}", flush=True)
        else:
            print(f"  [邮箱] 接着执行刚才排队的指令：{txt[:40]}", flush=True)

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # 无运行中的事件循环（同步单测直接调 _run_task）：放回队首，下次再接力
            self.mailbox.enqueue(txt, src=item.get("src", "邮箱"), front=True,
                                 base_task=item.get("base_task"), redirects=item.get("redirects"))
            return False

        async def run_item():
            self._pending_mail_meta = item if item.get("base_task") is not None else None
            try:
                await self.on_sentence(txt, "邮箱")
            except Exception as e:
                print(f"  [邮箱异常] {type(e).__name__}: {e}", flush=True)
        t = loop.create_task(run_item())
        self._mail_tasks.add(t)
        t.add_done_callback(self._mail_tasks.discard)
        return True

    # ---- 记忆写入蒸馏（add-memory-distill）：批量/会话结束把队列蒸馏进长期库 ----

    def _spawn_distill(self, reason="批量"):
        """后台起一次蒸馏（apply=True）；已在蒸/被关就跳过。失败队列保留。"""
        if getattr(self, "_distilling", False) or not distill_mod.enabled():
            return None

        async def run_it():
            self._distilling = True
            try:
                res = await asyncio.to_thread(distill_mod.distill, True, reason=reason)
                for ln in distill_mod.format_summary(res).splitlines():
                    print("  " + ln, flush=True)
            except Exception as e:
                print(f"  [蒸馏] 失败：{type(e).__name__}: {e}（队列保留，下次再蒸）", flush=True)
            finally:
                self._distilling = False
        try:
            self._distilling = True
            t = asyncio.create_task(run_it())
            self._distill_tasks.add(t)
            t.add_done_callback(self._distill_tasks.discard)
            return t
        except RuntimeError:
            self._distilling = False
            return None

    async def _flush_distill(self, reason="会话结束", timeout=15.0):
        """会话结束时把剩余队列蒸一次（best-effort；超时/失败队列保留，不卡退出太久）。"""
        if getattr(self, "_distilling", False) or not distill_mod.enabled():
            return None
        try:
            if await asyncio.to_thread(distill_mod.pending_count) <= 0:
                return None
        except Exception:
            return None
        self._distilling = True
        timed_out = False
        try:
            res = await asyncio.wait_for(
                asyncio.to_thread(distill_mod.distill, True, reason=reason), timeout)
            for ln in distill_mod.format_summary(res).splitlines():
                print("  " + ln, flush=True)
            return res
        except asyncio.TimeoutError:
            timed_out = True
            print(f"  [蒸馏] {reason}收尾超时（{timeout:.0f}s）→ 队列保留，下次再蒸", flush=True)
            return None
        except Exception as e:
            print(f"  [蒸馏] {reason}收尾失败：{type(e).__name__}: {e}（队列保留）", flush=True)
            return None
        finally:
            if not timed_out:
                self._distilling = False

    async def _fake_busy(self, seconds):
        """测试模式：用真子进程（ping）假装任务执行中，供即时刹车离线端到端验证。
        等子进程真正退出（被 stop_task kill 会立刻醒来，退出码非 0 → 任务失败），
        与真执行器被 kill 的行为一致；此前用 sleep 会把刹车后的收尾拖满全程还报「任务成功」。"""
        print(f"  [执行中] 假任务占位 {seconds}s（--fake-busy 测试模式）", flush=True)
        p = subprocess.Popen(["ping", "-n", str(seconds + 1), "127.0.0.1"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.proc = p
        t0 = time.time()
        rc = 0
        try:
            rc = await asyncio.to_thread(p.wait)
        finally:
            if p.poll() is None:
                p.kill()
            self.proc = None
        print(f"  [执行完] 假任务结束{'（被刹车终止）' if rc != 0 else ''} | 耗时 {time.time()-t0:.1f}s", flush=True)
        return rc

    async def _warm_voiceprint(self):
        """后台预热声纹模型（torch/librosa 导入 + 模型加载首次 5~10s），
        避免第一句指令卡在声纹段、用户这期间说「停」被当成无任务可刹。"""
        t0 = time.time()
        try:
            ok = await asyncio.to_thread(vp_warmup)
            if ok:
                print(f"[声纹] 模型已预热（{time.time() - t0:.1f}s）", flush=True)
        except Exception:
            pass

    # ---- 眼睛二期（add-eyes-presence-watch）：持续在场状态机 + 环境画面注入 ----
    def _eyes_context_on(self):
        """环境注入开关：--eyes-context on|off|auto（默认 auto=eyes 或 watch 开启时才注入）。"""
        v = str(getattr(self.args, "eyes_context", "auto") or "auto").strip().lower()
        if v in ("on", "true", "1", "yes", "开"):
            return True
        if v in ("off", "false", "0", "no", "关"):
            return False
        return (getattr(self.args, "eyes", "off") == "on"
                or getattr(self.args, "watch", "off") == "on")

    def _ambient(self):
        """环境账本（环境画面注入的摘要来源）：惰性创建（AmbientContext 自身线程安全）。"""
        if getattr(self, "ambient", None) is None:
            self.ambient = eyes_watch_mod.AmbientContext()
        return self.ambient

    def _ambient_text(self):
        """生成并返回 [当前环境] 注入段（未开启/无信息时返回 ""，绝不抛异常）。"""
        if not self._eyes_context_on():
            return ""
        try:
            return self._ambient().environment_text()
        except Exception:
            return ""

    # ---- 人脸身份（add-face-identity）：问候 / 陌生人 guest / 离开锁屏 ----
    def _greet_on(self):
        return str(getattr(self.args, "greet", "off") or "off").strip().lower() == "on"

    def _lock_on_away_sec(self):
        try:
            return max(0.0, float(getattr(self.args, "lock_on_away", 0) or 0))
        except (TypeError, ValueError):
            return 0.0

    def _build_face_identifier(self):
        """构建人脸识别器；模型未注册或依赖缺失 → 返回 None（降级仅在场检测，身份 unknown）。"""
        try:
            info = face_id_mod.model_info()
            if not info.get("ready"):
                print(f"[身份] 人脸识别未启用（{info.get('reason') or '未就绪'}）→ "
                      f"仅本地在场检测（身份 unknown）", flush=True)
                return None
            thr = getattr(self.args, "face_threshold", None)
            ident = face_id_mod.FaceIdentifier(
                threshold=(float(thr) if thr is not None else None))
            print(f"[身份] 人脸识别已启用：{info.get('who') or 'owner'} {info.get('count')} 条特征 · "
                  f"阈值 {ident.threshold if ident.threshold is not None else info.get('threshold')} · "
                  f"认出主人/陌生人（全本地）", flush=True)
            return ident.identify
        except Exception as e:
            print(f"[身份] 人脸识别初始化失败（{type(e).__name__}: {e}）→ 降级仅在场检测", flush=True)
            return None

    def _ambient_stranger(self):
        try:
            amb = getattr(self, "ambient", None)
            return bool(amb is not None and amb.is_stranger())
        except Exception:
            return False

    def _greet_text(self, now=None):
        """主人回来问候语：欢迎回来 + 时段问候 + 当前时间。"""
        now = float(time.time() if now is None else now)
        hh = int(time.localtime(now).tm_hour)
        if 5 <= hh < 11:
            part = "早上好"
        elif 11 <= hh < 13:
            part = "中午好"
        elif 13 <= hh < 18:
            part = "下午好"
        elif 18 <= hh < 23:
            part = "晚上好"
        else:
            part = "夜深了"
        return f"欢迎回来，{part}！现在是 {time.strftime('%H:%M', time.localtime(now))}。"

    def _spawn_coro(self, coro):
        """把协程调度到当前事件循环（同线程 create_task / 跨线程 run_coroutine_threadsafe）；
        无可用事件循环返回 None（调用方负责关闭 coro 或降级）。"""
        try:
            loop = asyncio.get_running_loop()
            return asyncio.ensure_future(coro)
        except RuntimeError:
            loop = getattr(self, "loop", None)
            if loop is not None and loop.is_running():
                return asyncio.run_coroutine_threadsafe(coro, loop)
            try:
                coro.close()
            except Exception:
                pass
            return None

    async def _announce_greeting(self, text):
        """主人回来主动问候（走 _announce 播报出口 console/tts/off；可被热停/抢话规则覆盖）。"""
        trace = self._h().begin("欢迎回来", "问候")
        try:
            await self._announce(trace, text)
            trace.set_outcome("已问候")
        except Exception:
            trace.set_outcome("问候异常")
        finally:
            try:
                self._h().finish(trace)
            except Exception:
                pass

    def _maybe_greet(self, now=None):
        """主人到达 → 播报一次欢迎语；10s 内不重复（返回是否真的问了）。"""
        if not self._greet_on():
            return False
        now = float(time.time() if now is None else now)
        with self._greet_lock:
            if now - self._last_greet_ts < GREET_DEBOUNCE_SEC:
                return False
            self._last_greet_ts = now
        text = self._greet_text(now)
        self.last_greet_text = text
        self._greet_count += 1
        # 正在执行任务/播报时不抢音频：只打印（避免与任务播报打架）
        busy = bool(getattr(self, "busy", False)) or getattr(self, "_speaking_trace", None) is not None
        if busy:
            print(f"  [问候] {text}（当前忙，仅打印不播报）", flush=True)
            return True
        print(f"  [问候] {text}", flush=True)
        fut = self._spawn_coro(self._announce_greeting(text))
        if fut is None:
            print("  [问候] 无运行中事件循环 → 仅打印", flush=True)
        return True

    def _cancel_lock_timer(self):
        c = getattr(self, "_lock_cancel", None)
        self._lock_cancel = None
        self._lock_timer = None
        if c is not None:
            try:
                c.set()
            except Exception:
                pass

    def _schedule_lock(self):
        """离开 ≥ lock_on_away 秒后锁屏（主人回来则取消倒计时）。返回是否启动计时。"""
        sec = self._lock_on_away_sec()
        if sec <= 0:
            return False
        self._cancel_lock_timer()
        cancel = threading.Event()
        self._lock_cancel = cancel

        def _worker():
            if cancel.wait(sec):
                return
            try:
                fn = self._lock_fn or _default_lock_workstation
                fn()
                self._lock_count += 1
                print(f"  [安全] 已离开超过 {sec:g}s → 已锁屏", flush=True)
            except Exception as e:
                print(f"  [安全] 锁屏失败（{type(e).__name__}: {e}）", flush=True)

        t = threading.Thread(target=_worker, name="eyes-lock-away", daemon=True)
        self._lock_timer = t
        print(f"  [安全] 主人已离开：{sec:g}s 后自动锁屏（回来即取消）", flush=True)
        t.start()
        return True

    def _on_presence_event(self, kind, snap):
        """观察线程回调：打印事件 + 主人问候 / 陌生人按 guest / 离开锁屏（全程不抛异常）。"""
        try:
            print(eyes_watch_mod.event_line(kind, snap), flush=True)
        except Exception:
            pass
        try:
            if kind in ("owner_arrive", "owner_present"):
                self._cancel_lock_timer()
                self._maybe_greet()
            elif kind == "stranger_arrive":
                self._cancel_lock_timer()
                print("  [身份] 陌生人出现 → 按 guest 处理（不问候、不注入记忆、不写画像）", flush=True)
            elif kind == "leave":
                self._schedule_lock()
        except Exception as e:
            print(f"  [身份] 事件处理异常（{type(e).__name__}: {e}）", flush=True)

    def _start_watch(self):
        """启动持续在场监测（--watch on / bridge.toml watch="on"）；失败自动降级不阻断启动。"""
        if getattr(self.args, "watch", "off") != "on":
            return False
        if getattr(self, "_watch", None) is not None:
            return True
        try:
            ident = self._build_face_identifier()
            self._identifier = ident
            # 状态翻转实时打印（与 eyes.py watch 同一格式），便于真机验收/演示时看到「在场↔离开」
            w = eyes_watch_mod.PresenceWatcher(
                camera_index=int(getattr(self.args, "eyes_camera", 0) or 0),
                interval=getattr(self.args, "watch_interval", eyes_watch_mod.DEFAULT_INTERVAL),
                leave_sec=getattr(self.args, "watch_leave_sec", eyes_watch_mod.DEFAULT_LEAVE_SEC),
                arrive_frames=getattr(self.args, "watch_arrive_frames",
                                      eyes_watch_mod.DEFAULT_ARRIVE_FRAMES),
                on_event=self._on_presence_event,
                identifier=ident)
            self._ambient().attach_watcher(w)
            w.start()
            self._watch = w
            print("[眼睛] 持续在场监测线程已启动（本地采样，不联网不落盘不写记忆库）", flush=True)
            return True
        except Exception as e:
            print(f"[眼睛] 持续在场监测启动失败（{type(e).__name__}: {e}）→ 跳过，不影响语音", flush=True)
            return False

    def _stop_watch(self):
        w = getattr(self, "_watch", None)
        if w is not None:
            try:
                w.stop()
            except Exception:
                pass
            self._watch = None
        self._cancel_lock_timer()

    async def _run_eyes(self, text, trace):
        """眼睛观察分支（add-eyes-ambient-vision）：抓一帧摄像头（+屏幕）→ 本地在场 → 多模态问答 → 播报。
        只由 --eyes on + 句首观察指令 + 声纹通过后进入；不召回/不落档记忆库，不执行桌面操作。"""
        t0 = time.time()
        self.t0 = t0
        with trace.stage("hand") as hsp:
            hsp.note = "眼睛观察"
            try:
                res = await asyncio.to_thread(self._eyes_observe, text)
            except Exception as e:
                res = {"ok": False, "answer": "", "presence": None,
                       "errors": {"all": f"{type(e).__name__}: {e}"}, "frames": [], "ms": 0}
            if res.get("frames"):
                hsp.note = "眼睛观察(" + "+".join(res["frames"]) + ")"
        presence = res.get("presence")
        errors = res.get("errors") or {}
        if presence is not None:
            print(f"  [眼睛] {eyes_mod.presence_summary(presence)}", flush=True)
        elif errors.get("camera"):
            print(f"  [眼睛] 摄像头不可用：{errors['camera']}", flush=True)
        if errors.get("screen"):
            print(f"  [眼睛] 屏幕截图不可用：{errors['screen']}", flush=True)
        if res.get("ok"):
            answer = str(res.get("answer") or "").strip()
            print(f"  [眼睛] 回答：{answer[:400]}", flush=True)
            if answer:
                # 眼睛二期（add-eyes-presence-watch）：缓存最近一次视觉观察摘要，供后续任务注入环境（不存图像/不落记忆库）
                try:
                    self._ambient().remember_look(answer, frames=res.get("frames"), presence=presence)
                except Exception:
                    pass
            trace.set_outcome("眼睛观察")
            await self._announce(trace, f"眼睛看到：{answer}" if answer else "眼睛没看清")
        else:
            why = errors.get("vision") or errors.get("all") or "未知错误"
            print(f"  [眼睛] 没看成：{why}", flush=True)
            trace.set_outcome("眼睛不可用")
            await self._announce(trace, f"眼睛没看成：{why}")
        self.last_end = time.time()
        print("[继续听...]", flush=True)

    def _eyes_observe(self, text):
        """调 eyes.look（独立方法便于单测替换 eyes_mod.look）：复用 planner 的模型/网关/key。"""
        cam = eyes_mod.make_camera(int(getattr(self.args, "eyes_camera", 0) or 0))
        return eyes_mod.look(
            text, camera=cam, screen=True,
            model=PLANNER_MODEL, base_url=PLANNER_BASE_URL,
            api_key=os.environ.get(PLANNER_KEY_ENV) or os.environ.get(DEFAULT_PLANNER_KEY_ENV, ""))

    async def _run_task(self, cleaned, src="", trace=None):
        """执行一个已过闸门的任务（声纹门 → 口述记住 → 召回记忆 → 执行 → 播报 → 落档）。
        identity: owner（默认/声纹判主人或未注册）| guest（声纹判非主人 → 不执行且记忆零注入）
        trace: Harness 本轮编排轨迹（未传则自建并自行收口，兼容直接单测调用）"""
        own_trace = trace is None
        if own_trace:
            trace = self._h().begin(cleaned, src or "内部")
        # 改口续做元信息（add-midtask-redirect）：由 _kick_mailbox 挂上，本轮开头消费掉
        mail_meta = getattr(self, "_pending_mail_meta", None)
        self._pending_mail_meta = None
        prep = asyncio.Event()          # 本任务的待执行取消信号（进 hand 前有效）
        self._prep_cancel = prep
        self._confirm_task_approved = False  # 确认闸：本轮任务尚未确认（执行前确认通过后才置 True）
        try:
            identity = "owner"
            # 声纹门（提案 add-voiceprint-gate）：非主人语音丢弃，不执行。
            # 只在麦克风模式且已注册时生效；停止词路径不经过这里（执行中刹车不受限，安全侧取舍）。
            # 播报中抢话（add-voice-barge-in）：音频混着 TTS 回声，声纹嵌入不可靠 → 跳过判定（与热停同类取舍）
            if src in ("抢话", "邮箱") and self.args.vp:
                self.cur_utt = []
                self.cur_utt_ready = False
                with trace.stage("voiceprint") as vsp:
                    vsp.status = "skip"
                    vsp.note = "抢话跳过（混播报回声）" if src == "抢话" else "邮箱跳过（排队时已判定）"
            # 判定条件按「当前句缓冲样本数 ≥0.5s」而非只认 VAD 静音释放置的 cur_utt_ready：
            # 真麦实测 ASR completed 有时早于 VAD 静音释放（0.85s 滞后）→ 旧条件整句跳过声纹门；
            # 同时消费后清空缓冲，避免残留音频被下一句误判
            elif self.args.vp and not self.args.wav and sum(len(x) for x in self.cur_utt) >= int(SR * 0.5):
                audio = np.concatenate(self.cur_utt).reshape(-1)
                self.cur_utt = []
                self.cur_utt_ready = False
                unit = self._vp_unit()
                with trace.stage("voiceprint") as vsp:
                    try:
                        ok, sim, why = await asyncio.wait_for(
                            asyncio.to_thread(vp_check, audio, profile=self.vp_prof), 10)
                    except Exception as e:
                        ok, sim, why = True, 0.0, f"判定异常放行({type(e).__name__})"
                    self.vp_stat["checked"] += 1
                    gray = why.startswith(VP_GRAY_PREFIX)
                    if not ok:
                        vsp.status = "blocked"
                        vsp.note = f"非主人 {unit}={sim:.2f}"
                    elif gray:
                        self.vp_stat["gray"] += 1
                        vsp.note = f"灰区放行 {unit}={sim:.2f}"
                    elif sim > 0:
                        vsp.note = f"主人 {unit}={sim:.2f}"
                    else:
                        vsp.status = "skip"
                        vsp.note = _short_reason(why)
                if not ok:
                    identity = "guest"
                    self.vp_stat["blocked"] += 1
                    print(f"  [声纹] 非主人声音({unit}={sim:.3f}, {why}) → 丢弃", flush=True)
                    trace.set_outcome("声纹拦截")
                    return
                if gray:
                    print(f"  [声纹] 灰区放行({unit}={sim:.3f}, {why})", flush=True)
                elif sim > 0:
                    print(f"  [声纹] 主人({unit}={sim:.3f}, {why})", flush=True)
            if prep.is_set():  # 声纹判定期间听到「停」→ 不进执行，直接收口
                trace.set_outcome("已取消（待执行）")
                print("  [提示] 已取消待执行任务（尚未开始执行）", flush=True)
                return
            print(f"[听懂] {cleaned}", flush=True)
            self._set_shell("thinking", cleaned)
            # 眼睛（add-eyes-ambient-vision）：--eyes on + 句首观察指令 → 抓一帧摄像头(+屏幕)视觉问答
            # 声纹已通过；不召回/不落档记忆库、不执行桌面操作（不污染记忆）；--eyes off 时不进入
            if getattr(self.args, "eyes", "off") == "on" and eyes_mod.is_eyes_request(cleaned):
                await self._run_eyes(cleaned, trace)
                return
            mem_on = self.args.mem != "off"
            # 人脸身份（add-face-identity）：画面中有陌生人（未识别的人）→ 记忆按 guest 处理：
            # 不注入 [主人] 画像 / 记忆、不写画像/偏好、不落 L3；任务本身仍可执行（声纹门另判）
            guest_here = bool(self._ambient_stranger())
            if guest_here:
                identity = "guest"
                print("  [身份] 画面中有陌生人（未识别的人）→ 本次记忆按 guest：零注入、不写画像/偏好", flush=True)
            # 记忆段：口述「记住…」写 L1 / 执行前召回 L1~L3(+L4) / 会话工作记忆打包
            remember_res = None
            profile_hit = False
            mem_txt = ""
            wm_txt = ""
            env_txt = ""
            with trace.stage("memory") as msp:
                notes = []
                did_mem = False
                if guest_here:
                    notes.append("陌生人在场·guest")
                # 眼睛二期（add-eyes-presence-watch）：环境画面摘要（在场状态 + 最近一次视觉观察）注入 planner
                # 独立于 --mem（不召回/不落记忆库）；未开 --eyes-context 或没有任何环境信息时为空串、零影响
                env_txt = self._ambient_text()
                if env_txt:
                    notes.append("环境注入")
                    _lines = env_txt.splitlines()
                    _first = _lines[1][:90] if len(_lines) > 1 else env_txt[:90]
                    print(f"  [眼睛] 环境上下文注入 planner（{len(env_txt)} 字）：{_first}", flush=True)
                if mem_on and not guest_here:
                    did_mem = True
                    # 口述画像（add-owner-profile-slot）：优先于通用「记住…」→ 更新 L0 owner_profile，
                    # 不执行任务、不写 L3；「记住我叫… / 以后叫我… / 我习惯… / 我喜欢… / 我不吃… / 我对…过敏」
                    try:
                        profile_res = await asyncio.to_thread(mem_profile_remember, cleaned)
                    except Exception:
                        profile_res = None
                    if profile_res is not None:
                        profile_hit = True
                        remember_res = profile_res
                        msp.note = "口述画像"
                    else:
                        # 口述「记住…」：写座舱库 L1 偏好（author=user-direct），不执行桌面任务
                        try:
                            remember_res = await asyncio.to_thread(mem_try_remember, cleaned)
                        except Exception:
                            remember_res = None
                        if remember_res is not None:
                            msp.note = "口述记住"
                if remember_res is None:
                    # 执行前召回：座舱库 管家层 L1~L3 + 背景底库 L4（仅主人/显式意图/full），上云前控预算，失败静默
                    if mem_on:
                        try:
                            mem_txt, meta = await asyncio.to_thread(mem_build, cleaned, self.args.mem, identity)
                        except Exception:
                            mem_txt, meta = "", {"count": 0, "desc": "异常降级"}
                        if guest_here:
                            print(f"  [记忆] 陌生人在场 → 按 guest 零注入（{meta.get('desc', '')}）", flush=True)
                        elif mem_txt:
                            print(f"  [记忆] 命中 {meta['count']} 条({meta['desc']}):", flush=True)
                            for ln in mem_txt.splitlines():
                                print(f"    {ln[:110]}", flush=True)
                            notes.append(f"召回{meta['count']}条")
                        else:
                            print(f"  [记忆] 无相关({meta.get('desc', '')})", flush=True)
                            notes.append("无相关")
                    # 会话工作记忆（add-session-working-memory）：最近几轮任务+动作摘要 → 指代锚点
                    # 独立于 --mem 长期记忆；任何异常静默降级为空上下文；陌生人在场不注入
                    if self.workmem is not None and not guest_here:
                        try:
                            prev_turns = self.workmem.recent()
                            if prev_turns:
                                wm_txt = self.workmem.build_context()
                                if wm_txt:
                                    print(f"  [工作记忆] 携带 {len(prev_turns)} 轮会话上下文"
                                          f"（上一句：{prev_turns[-1].text[:30]}）", flush=True)
                                    notes.append(f"上下文{len(prev_turns)}轮")
                        except Exception:
                            wm_txt = ""
                    if notes:
                        msp.note = " / ".join(notes)
                    elif remember_res is None:
                        msp.status = "skip"
                        msp.note = "关闭" if (not did_mem and self.workmem is None) else "无命中"
            if remember_res is not None:
                ok_r, content = remember_res
                self.last_end = time.time()
                if profile_hit:
                    if ok_r:
                        print(f"  [画像] 已更新主人画像：{content}（L0 常驻槽·每轮必带）", flush=True)
                    else:
                        print(f"  [画像] 主人画像保存失败：{content}", flush=True)
                    trace.set_outcome("已更新画像" if ok_r else "画像失败")
                else:
                    if ok_r:
                        print(f"  [记忆] 已记住偏好：{content}（座舱·L1，author=user-direct）", flush=True)
                    else:
                        print(f"  [记忆] 记住失败：{content}（写入座舱库被拒）", flush=True)
                    trace.set_outcome("已记住偏好" if ok_r else "记住失败")
                await self._announce(trace, f"记住啦：{content}" if ok_r else f"没记住：{content}")
                print("[继续听...]", flush=True)
                return
            parts = []
            if mem_txt.startswith("[主人]") or mem_txt.startswith("[主人]\n"):
                # L0 主人画像（add-owner-profile-slot）：最高优先级，提到整段注入文本最前
                _pt, _, _rest = mem_txt.partition("\n")
                parts.append(_pt)
                if env_txt:
                    parts.append(env_txt)
                if wm_txt:
                    parts.append(wm_txt)
                if _rest.strip():
                    parts.append(f"[相关记忆]\n{_rest}")
            else:
                if env_txt:
                    parts.append(env_txt)
                if wm_txt:
                    parts.append(wm_txt)
                if mem_txt:
                    parts.append(f"[相关记忆]\n{mem_txt}")
            if parts:
                task_text = "\n\n".join(parts + [f"[本次任务] {cleaned}"])
            else:
                task_text = cleaned
            if prep.is_set():  # 记忆召回期间听到「停」→ 同样不进执行
                trace.set_outcome("已取消（待执行）")
                print("  [提示] 已取消待执行任务（尚未开始执行）", flush=True)
                return
            # 敏感操作确认闸（add-confirm-gate）：--confirm on 且任务文本命中敏感词 → 播报确认句等主人确认
            if self._confirm_on():
                sens, why = confirm_mod.is_sensitive(cleaned, keywords=self._confirm_keywords())
                if sens:
                    if not await self._confirm_ask(cleaned, why, trace):
                        self.last_end = time.time()
                        return
            # 短指令快路径（add-fast-command-path）：5 类确定短命令本地被模板整句命中 → 本地直办，
            # 不起 freefall 子进程、不调 planner；未命中/护栏拦下/关闭/dry-run/fake-busy 一律照旧走执行器
            fast_hit = None
            if self._fast_cmd_on() and not self.args.dry_run and not self.args.fake_busy:
                try:
                    fast_hit = fast_cmd.match(cleaned)
                except Exception as e:
                    print(f"  [快路径] 匹配异常（{type(e).__name__}）→ 回退执行器", flush=True)
            self.busy = True
            self._prep_cancel = None  # 进 hand 后改由 proc.kill 制动，不再走待执行取消
            # 改口续做：记录本轮「原任务」基准与连续改口次数（续做轮保留根任务，不叠加拼接文本）
            if mail_meta and mail_meta.get("base_task") is not None:
                self.last_task_text = str(mail_meta.get("base_task") or "")
                self._redirect_count = int(mail_meta.get("redirects") or 0)
            else:
                self.last_task_text = str(cleaned or "")
                self._redirect_count = 0
            self.t0 = time.time()
            self.last_actions = []
            self._set_shell("acting", cleaned)
            rc = 1
            cancelled = False
            try:
                with trace.stage("hand") as hsp:
                    if self.args.fake_busy:
                        rc = await self._fake_busy(self.args.fake_busy)
                        hsp.note = f"假任务{self.args.fake_busy}s"
                    elif fast_hit is not None:
                        rc = await self._fast_hand(fast_hit, task_text, hsp)
                    else:
                        rc = await asyncio.to_thread(self.execute, task_text)
                        hsp.note = f"退出码 {rc}"
            except asyncio.CancelledError:
                # 实时对话里被主人插话打断（add-chat-act-stream）：任务作废，不播报、不落档
                cancelled = True
                print("  [执行失败] 已取消（主人插话）", flush=True)
            except Exception as e:
                print(f"  [执行失败] {e}", flush=True)
                rc = 1
            finally:
                elapsed = time.time() - self.t0
                self.busy = False
                self.last_end = time.time()
                self.proc = None
                while not self.q.empty():
                    self.q.get_nowait()
                acts = list(getattr(self, "last_actions", None) or [])
                ok_task = (rc == 0) and not cancelled
                if cancelled:
                    trace.set_outcome("已取消")
                elif self._confirm_task_approved:
                    trace.set_outcome("确认通过" if ok_task else "确认通过·任务失败")
                else:
                    trace.set_outcome("任务成功" if ok_task else "任务失败")
                if cancelled:
                    return
                # 播报段：任务结果说给用户听（console 打印 / off 静默）
                msg = (f"任务完成（耗时 {elapsed:.1f}s{'，动作 ' + str(len(acts)) + ' 条' if acts else ''}）"
                       if ok_task else f"任务失败（退出码 {rc}，耗时 {elapsed:.1f}s）")
                if self._mouth_on(fast_hit is not None):
                    # 嘴：生成侧 token 流（add-mouth-token-stream）——LLM 流式口语回应，失败回退固定 msg
                    sents = mouth.reply_sentences(
                        cleaned, ok_task, elapsed, acts,
                        model=PLANNER_MODEL, base_url=PLANNER_BASE_URL, key_env=PLANNER_KEY_ENV)
                    await self._announce(trace, msg, sentence_iter=sents)
                else:
                    await self._announce(trace, msg)
                # 落档段：会话工作记忆 + 座舱 L3 经历
                with trace.stage("persist") as psp:
                    pnotes = []
                    if self.workmem is not None and not guest_here:
                        try:
                            self.workmem.add(cleaned, ok_task, elapsed, actions=acts)
                            print(f"  [工作记忆] 已记本轮（{'成功' if ok_task else '失败'}"
                                  f"{'，动作 ' + str(len(acts)) + ' 条' if acts else ''}）", flush=True)
                            pnotes.append("工作记忆")
                        except Exception:
                            pass
                    if mem_on and not guest_here:
                        try:
                            if await asyncio.to_thread(mem_record_task, cleaned, ok_task, elapsed):
                                try:
                                    n_q = await asyncio.to_thread(distill_mod.pending_count)
                                except Exception:
                                    n_q = 0
                                print(f"  [记忆] 已入蒸馏队列（待蒸馏 {n_q} 条；不直接落库，满 "
                                      f"{distill_mod.batch_size()} 条或会话结束自动蒸馏）", flush=True)
                                pnotes.append(f"蒸馏队列{n_q}")
                                if distill_mod.enabled() and n_q >= distill_mod.batch_size():
                                    self._spawn_distill("批量")
                        except Exception:
                            pass
                    if pnotes:
                        psp.note = "+".join(pnotes)
                    else:
                        psp.status = "skip"
                        psp.note = "关闭"
                if len(self.mailbox) == 0:
                    print("[继续听...]", flush=True)
        finally:
            if self._prep_cancel is prep:
                self._prep_cancel = None
            if own_trace:
                self._h().finish(trace)
            self._confirm_task_approved = False  # 确认闸：本轮任务确认状态随任务结束清掉
            self._shell_idle()  # 桌面壳：本轮收尾回空闲态（邮箱有待接力/仍在执行则保持）
            self._kick_mailbox()  # 指令邮箱：任务结束（含取消/失败）后接力排队的话

    async def _invoke_run_task(self, cleaned, src, trace):
        """调用 _run_task；兼容测试桩把 _run_task 替换成旧签名 (cleaned, src) 的情况。"""
        rt = self._run_task
        try:
            import inspect
            params = inspect.signature(rt).parameters
            accepts = "trace" in params or any(p.kind == p.VAR_KEYWORD for p in params.values())
        except (TypeError, ValueError):
            accepts = True
        if accepts:
            return await rt(cleaned, src, trace=trace)
        return await rt(cleaned, src)

    async def layer2_judge(self, text):
        """层2 语义判定：True=STOP（刹）/ False=CONTINUE（丢）。超时/失败回退精确匹配结果=不刹。"""
        self.stat["sem_calls"] += 1
        print("  [层2] 句子含停字(非精确停止词) → 语义判定…", flush=True)
        try:
            stop = await asyncio.wait_for(asyncio.to_thread(sem_stop_judge, text), 8)
        except Exception as e:
            print(f"  [层2] 判定超时/失败({type(e).__name__}) → 回退精确匹配 → 不刹", flush=True)
            return False
        if stop:
            self.stat["sem_stop"] += 1
        return stop

    async def on_sentence(self, text, src="", ear_ms=None, ear_note=""):
        """一句话的编排入口（语音 fire / 文字）：建轮次轨迹 → 闸门段 → 执行链路 → 收口打印 digest。"""
        # 确认闸等待中（add-confirm-gate）：只收确认词（确认/取消…）；其余话不执行（吞掉）
        if getattr(self, "_confirm_pending", False):
            wake_c = _wake_list(self.args.wake)
            bare_c = text
            if wake_c:
                bare_c = strip_wake(strip_wake_prefix(_norm_for_wake(text), wake_c), wake_c)
            res = confirm_mod.match_confirm(bare_c)
            if res is None:
                print(f"  [确认闸] 等待确认中，忽略「{_short_reason(text, 30)}」（请说 确认 / 取消）",
                      flush=True)
                return
            ev = getattr(self, "_confirm_event", None)
            self._confirm_result = res
            if ev is not None:
                ev.set()
            print(f"  [确认闸] 听到「{_short_reason(text, 20)}」→ {'确认' if res == 'yes' else '取消'}",
                  flush=True)
            return
        wake = _wake_list(self.args.wake)
        norm = _norm_for_wake(text)
        tag = f" | {src}" if src else ""
        trace = self._h().begin(text, src or "内部", ear_ms=ear_ms, ear_note=ear_note)
        run_args = None
        try:
            async with trace.stage("gate") as gsp:
                # 唤醒词单独成句（「电脑」后停顿）：不当无效句丢弃，挂起等下一句拼接（词表任一词算）
                if wake and not self.busy and strip_wake_prefix(norm, wake) in wake:
                    self.pending_wake = time.time()
                    gsp.status = "skip"
                    gsp.note = "唤醒词挂起"
                    trace.set_outcome("唤醒挂起")
                    print(f"\n[唤醒] 收到唤醒词，{WAKE_JOIN_SEC} 秒内说的下一句直接执行（自动拼接）…", flush=True)
                    return
                # 拼接窗口内：任何有效话直接当指令（不用再喊唤醒词）
                if (wake and not self.busy and self.pending_wake
                        and time.time() - self.pending_wake <= WAKE_JOIN_SEC):
                    self.pending_wake = None
                    cleaned = strip_wake(norm, wake)
                    if len(cleaned) < 2:
                        gsp.status = "drop"
                        gsp.note = "拼接无效"
                        trace.set_outcome("拼接无效")
                        print("  [提示] 拼接窗口内没听到有效指令", flush=True)
                        return
                    gsp.note = "唤醒拼接"
                    print(f"\n[原文] {text}  <唤醒拼接{tag}>", flush=True)
                    run_args = (cleaned, src)
                else:
                    self.pending_wake = None  # 窗口过期或已有任务，恢复正常闸门
                    action, cleaned, why = gate(text, self.busy, self.last_end, wake)
                    print(f"\n[原文] {text}  <{why}{tag}>", flush=True)
                    trig = _has_stop_trigger(norm)
                    if action == "ignore":
                        # busy 中含停字但非精确停止词 → 层2 语义判定（精确停止词已在 gate 里刹过）
                        if self.busy and trig and self.args.stop_instant:
                            gsp.note = "执行中含停→层2"
                            if await self.layer2_judge(text):
                                gsp.note = "层2 STOP"
                                killed = await self.stop_task("层2判定 STOP")
                                trace.set_outcome("层2判停")
                                if killed:
                                    await self._announce(trace, "已停止任务")
                            else:
                                gsp.note = "层2 CONTINUE"
                                print("  [层2] CONTINUE → 丢弃不执行", flush=True)
                                trace.set_outcome("丢弃·层2 CONTINUE")
                        else:
                            gsp.status = "drop"
                            gsp.note = why
                            if why == "任务执行中":
                                trace.set_outcome("丢弃·执行中")
                            elif why.startswith("未唤醒"):
                                trace.set_outcome("丢弃·未唤醒")
                            else:
                                trace.set_outcome("丢弃·" + why)
                        return  # 其余快速丢弃，不消耗任何模型调用
                    if action == "stop":
                        gsp.note = f"停止词：{cleaned or why}"
                        killed = await self.stop_task(cleaned)
                        trace.set_outcome("停止任务" if killed else "停止（无任务）")
                        if killed:
                            await self._announce(trace, "已停止任务")
                        return
                    # task：跟进窗口/无唤醒门模式下，含停字的句子先过层2，防「停下来看看菜单」被当任务执行
                    if trig and self.args.stop_instant and not why.startswith("唤醒"):
                        gsp.note = "含停字→层2"
                        if await self.layer2_judge(text):
                            gsp.note = "层2 STOP"
                            killed = await self.stop_task("层2判定 STOP")
                            trace.set_outcome("层2判停")
                            if killed:
                                await self._announce(trace, "已停止任务")
                        else:
                            gsp.note = "层2 CONTINUE"
                            print("  [层2] CONTINUE → 丢弃不执行", flush=True)
                            trace.set_outcome("丢弃·层2 CONTINUE")
                        return
                    gsp.note = why
                    run_args = (cleaned, src)
            if run_args:
                await self._invoke_run_task(run_args[0], run_args[1], trace)
                if not trace.outcome:
                    trace.set_outcome("任务结束")
        finally:
            self._h().finish(trace)

    def _print_runtime_banner(self):
        """执行器 + 记忆档位横幅（语音模式与文字模式共用，口径一致）。"""
        ex = get_executor(self.args.executor)
        print(f"[执行器] {ex.name}（可插拔；能力: {', '.join(sorted(ex.capabilities)) or '基础'}）", flush=True)
        if self._shell_on():
            try:
                import shell as shell_mod
                _hk = shell_mod.hotkey_display(getattr(self.args, "stop_hotkey", "") or shell_mod.DEFAULT_HOTKEY)
            except Exception:
                _hk = str(getattr(self.args, "stop_hotkey", "") or "ctrl+alt+space")
            print(f"[壳] 桌面壳=开：Stop 热键 {_hk} 随时刹停（同喊「停」）；置顶半透明浮层显示 状态+当前任务，"
                  f"点 Stop 即停；托盘图标=pystray（可选，缺失降级无托盘）", flush=True)
        if self._confirm_on():
            _nkw = len(confirm_mod.effective_keywords(self._confirm_keywords()))
            print(f"[确认闸] 开：删文件/清空/发送/提交/支付/转账/关机/重启/卸载/关闭未保存… 命中 → 执行前暂停并播报确认，"
                  f"说「确认」继续 / 「取消」放弃，{self._confirm_timeout():g}s 无回应自动取消"
                  f"（{_nkw} 个敏感词；--confirm off 关闭）", flush=True)
        if self._fast_cmd_on():
            print(f"[快路径] 开：{fast_cmd.describe()}（--fast-cmd off 关闭）", flush=True)
        else:
            print("[快路径] 已关闭（--fast-cmd off）：所有指令照旧交执行器/planner", flush=True)
        if self.args.mem == "off":
            print("[记忆] 已关闭（--mem off）", flush=True)
        else:
            print(f"[记忆] 档位={self.args.mem}：座舱库 管家 L1~L3 召回 / 背景底库 L4 "
                  f"{'仅显式意图查询' if self.args.mem == 'auto' else '全查'}；"
                  f"非主人/陌生人在场零注入（本机独立维护，不读个人库）；任务经历进蒸馏队列不直接落库", flush=True)
            if distill_mod.enabled():
                print(f"[记忆·蒸馏] 开：任务完成只进本地队列（{distill_mod.queue_path()}），满 "
                      f"{distill_mod.batch_size()} 条或会话结束由 LLM 蒸馏出稳定偏好/场景技能才写长期库，"
                      f"一次性操作丢弃（--mem-distill off 关闭）", flush=True)
            else:
                print("[记忆·蒸馏] 已关闭（--mem-distill off）：任务经历不落长期库", flush=True)
        if self._mailbox_on():
            print(f"[邮箱] 开：任务执行中听到的话自动排队（最多 {self.mailbox.maxlen} 条），完成后接着执行；"
                  f"含「不对/改成/换成/应该是…」判改口→中止当前任务改做新话；说「停」立即清空队列"
                  f"（--mailbox off 关闭）", flush=True)
        else:
            print("[邮箱] 已关闭（--mailbox off）：任务执行中听到的话丢弃（停止词仍放行）", flush=True)
        if getattr(self.args, "workmem", "on") == "off" or self.workmem is None:
            print("[工作记忆] 已关闭（--workmem off）", flush=True)
        else:
            print(f"[工作记忆] 开：最近 {self.workmem.max_turns} 轮 / 有效期 {self.workmem.ttl_sec:.0f}s / "
                  f"≤600B，仅本机内存不落盘（供「再大一点」「换一个」等指代）", flush=True)
        try:
            ann = self._announcer_obj()
            if getattr(ann, "audible", False):
                desc = ann.describe() if hasattr(ann, "describe") else ann.name
                if self._hot_stop_on():
                    intr = "喊「停」可热停"
                    intr += "、说新指令可抢话执行" if self._barge_in_on() else "（抢话关闭）"
                else:
                    intr = "热停关闭"
                smode = "流式逐句（首句合成完立刻开播、边播边合成下一句）" if getattr(ann, "stream", False) \
                    else "整段合成后播放（流式关闭）"
                print(f"[TTS] 播报出口=tts 提供方={desc}；{smode}；播报期间耳朵静默防回声、{intr}（--announce off 关闭）",
                      flush=True)
        except Exception:
            pass
        print(f"[嘴巴] {mouth.describe(getattr(self.args, 'mouth', 'auto'))}", flush=True)
        if getattr(self.args, "eyes", "off") == "on":
            print(f"[眼睛] 开：句首说「看看我 / 看看屏幕 / 用眼睛看一下」→ 摄像头(设备 "
                  f"{getattr(self.args, 'eyes_camera', 0)}) + 屏幕截图送视觉问答"
                  f"（按需抓一帧，不常驻不落盘；opencv 缺失会提示）", flush=True)
        if getattr(self.args, "watch", "off") == "on":
            print(f"[眼睛·监测] 开：每 {getattr(self.args, 'watch_interval', 2.0):.1f}s 本地人脸检测"
                  f"（连续 {getattr(self.args, 'watch_arrive_frames', 2)} 帧判在场 / "
                  f"{getattr(self.args, 'watch_leave_sec', 12.0):.0f}s 无人判离开；摄像头 "
                  f"{getattr(self.args, 'eyes_camera', 0)}；不联网不落盘）", flush=True)
            _ginfo = face_id_mod.model_info()
            _gstat = (f"已注册（{_ginfo.get('who') or 'owner'} {_ginfo.get('count')} 条特征）"
                      if _ginfo.get("ready") else f"降级仅在场检测（{_ginfo.get('reason')}）")
            _lsec = self._lock_on_away_sec()
            print(f"[身份] 人脸识别：{_gstat}；陌生人按 guest（不问候/不注记忆）；"
                  f"主人回来问候={'开' if self._greet_on() else '关'}（--greet on）；"
                  f"离开锁屏={'关' if _lsec <= 0 else f'{_lsec:.0f}s'}（--lock-on-away）", flush=True)
        if getattr(self, "_eyes_context_on", None) and self._eyes_context_on():
            print("[眼睛·环境注入] 开：任务前附 [当前环境]（在场状态 + 最近一次视觉观察摘要，"
                  "≤400 字，不写记忆库；--eyes-context off 关闭）", flush=True)

    async def _run_text(self):
        """文字输入模式（add-text-input-mode）：打字即「你说的话」。
        音频层（麦克风/KWS/VAD/实时转写/声纹）只是把语音变成文字——记忆、闸门、执行器本来就吃 text，
        所以文字模式完全跳过音频链路，直接走与语音相同的 on_sentence（闸门→口述记住→召回→执行→落档）。"""
        mode = "DRY" if self.args.dry_run else "LIVE"
        wakes = _wake_list(self.args.wake)
        wake_disp = "、".join(wakes) or "(关闭)"
        print(f"[文字输入模式] 打字=说话（跳过麦克风/KWS/VAD/ASR/声纹） mode={mode}", flush=True)
        print(f"[唤醒门] 句首喊「{wake_disp}」或任务后{FOLLOWUP_SEC}秒内跟进；--wake '' 关闭唤醒门", flush=True)
        self._print_runtime_banner()
        raw = self.args.text
        if raw == "-":
            # 眼睛二期（add-eyes-presence-watch）：交互式文字座舱也允许持续在场监测；单句模式不占摄像头
            self._start_watch()
            interactive = sys.stdin.isatty()
            if interactive:
                print("[文字座舱] 输入一句话（如「电脑，打开记事本」），空行或 Ctrl+C 退出。", flush=True)
            try:
                while True:
                    try:
                        line = await asyncio.to_thread(input, "你> " if interactive else "")
                    except (EOFError, KeyboardInterrupt):
                        break
                    if not line.strip():
                        break
                    await self.on_sentence(line.strip(), "文字")
            finally:
                self._stop_watch()
                await self._flush_distill("会话结束")
        else:
            for line in str(raw).splitlines():
                if line.strip():
                    await self.on_sentence(line.strip(), "文字")
            await self._flush_distill("会话结束")

    # ---------- 原生实时语音对话（add-realtime-chat）：qwen-audio-3.0-realtime-plus 端到端 ----------
    async def _chat_run_task(self, task):
        """实时对话任务内核：交现有电脑座舱任务链（记忆/规划/执行/落档），返回 {ok, result|error}。"""
        self._chat_last_reply = ""
        trace = self._h().begin(task, "对话")
        err = ""
        try:
            await self._invoke_run_task(task, "对话", trace)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
        finally:
            try:
                self._h().finish(trace)
            except Exception:
                pass
        if err:
            return {"ok": False, "error": err}
        reply = (getattr(self, "_chat_last_reply", "") or "").strip()
        outcome = str(getattr(trace, "outcome", "") or "").strip()
        ok = bool(reply) and not outcome.startswith("执行失败")
        return {"ok": ok, "result": (reply or outcome or "任务已经处理完了")[:240]}

    async def _chat_on_task(self, name, args):
        """实时对话里的 desktop_task 工具（同步旧模式）：阻塞等任务链跑完，返回结果摘要 JSON。"""
        if name != "desktop_task":
            return json.dumps({"ok": False, "error": f"未知工具 {name}"}, ensure_ascii=False)
        task = str((args or {}).get("task") or "").strip()
        if not task:
            return json.dumps({"ok": False, "error": "task 为空"}, ensure_ascii=False)
        print(f"  [对话→任务] 「{task}」", flush=True)
        data = await self._chat_run_task(task)
        return json.dumps(data, ensure_ascii=False)

    async def _chat_on_task_async(self, call_id, task):
        """实时对话异步任务（add-chat-act-stream）：host 已立刻回执；后台跑任务链，完成后返回
        {ok, result} 给 host → post_task_event(task_done) → 模型口语播报；被主人插话打断则返回 None。"""
        self._chat_task_cancelled = False
        self._chat_task_handle = asyncio.current_task()
        try:
            data = await self._chat_run_task(task)
        except asyncio.CancelledError:
            self._chat_task_cancelled = True
            return None
        finally:
            self._chat_task_handle = None
        if getattr(self, "_chat_task_cancelled", False):
            print("  [做事·取消] 任务已作废，不播报", flush=True)
            return None
        return data

    def _chat_cancel_task(self):
        """实时对话里主人插话（AEC 打断）：刹停正在执行的电脑任务（与 stop_task 同路径，任意线程可调）。"""
        self._chat_task_cancelled = True
        loop = getattr(self, "loop", None)
        if loop is not None and loop.is_running():
            try:
                loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self.stop_task("主人插话")))
                return
            except Exception:
                pass
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.kill()
        except Exception:
            pass

    async def _feed_chat_wav(self, host, path):
        """离线回放：把 wav(16k/16bit/mono 或立体声取首声道) 原速当麦克风喂进实时对话；
        播完等模型把回复说完（连续 8s 统计不变）→ host.stop()。"""
        with wave.open(path, "rb") as w:
            rate, ch, sw, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
            raw = w.readframes(n)
        if sw != 2:
            raise ValueError("wav 需 16bit PCM")
        arr = np.frombuffer(raw, dtype="<i2")
        if ch > 1:
            arr = arr.reshape(-1, ch)[:, 0]
        if rate != rtc_mod.RATE_IN:
            idx = (np.arange(int(len(arr) * rtc_mod.RATE_IN / rate)) * rate / rtc_mod.RATE_IN).astype(int)
            arr = arr[np.clip(idx, 0, len(arr) - 1)]
        pcm = arr.astype("<i2").tobytes()
        step = 640  # 20ms @16k
        for i in range(0, len(pcm), step):
            chunk = pcm[i:i + step]
            while not host._stop:
                if host.feed_mic(chunk):
                    break
                await asyncio.sleep(0.02)
            if host._stop:
                return
            await asyncio.sleep(0.02)
        # 静音尾巴：服务端 VAD 必须在持续音频流里看到静音才会收句/触发回复，
        # 所以推完 wav 后继续按 20ms 推静音，一边等模型说完（统计连续 8s 不变即停）；
        # 半双工门关着时（模型回答/播报中）feed_mic 返回 False，静音自然不推。
        silence = b"\x00" * step
        last = (host.stats["audio_bytes"], host.stats["turns"], host.stats["task_calls"],
                host.stats.get("task_done", 0), host.stats.get("task_cancelled", 0))
        t_last = time.time()
        while not host._stop:
            await asyncio.sleep(0.02)
            host.feed_mic(silence)
            cur = (host.stats["audio_bytes"], host.stats["turns"], host.stats["task_calls"],
                   host.stats.get("task_done", 0), host.stats.get("task_cancelled", 0))
            if cur != last:
                last, t_last = cur, time.time()
            elif time.time() - t_last >= 8.0 and host._active_task is None \
                    and not host.gate.responding and not host.speaker.busy():
                break
        host.stop()

    async def _run_realtime_chat(self):
        """实时语音对话模式（add-realtime-chat）：qwen-audio 端到端语音会话——语音进语音出、
        模型原生多轮上下文（≤50 轮/300s）、desktop_task 工具把电脑操作交现有任务链；
        半双工静音门（模型回答中/喇叭仍在播/尾巴内不推麦克风）防自回声；--wav 可离线回放验证。"""
        model = getattr(self.args, "chat_model", None) or rtc_mod.DEFAULT_MODEL
        voice = getattr(self.args, "chat_voice", None) or rtc_mod.DEFAULT_VOICE
        mute = bool(getattr(self.args, "chat_mute", False))
        aec_on = (not mute) and (not getattr(self.args, "wav", None)) \
            and str(getattr(self.args, "chat_aec", "on") or "on").lower() != "off"
        print(f"\n[对话] 原生实时语音：{rtc_mod.describe_chat(model, voice)}", flush=True)
        if aec_on:
            print("[对话·防回声] 本地 AEC 全双工：电脑说话(喇叭出声)时也能开口打断——NLMS 回声消除 + 双讲判定，"
                  "命中即停播/取消这轮回答/转听主人（--chat-aec off 退回半双工）", flush=True)
        else:
            print("[对话·防回声] 半双工静音门：模型回答中 / 喇叭还在播 / 播后 0.25s 尾巴内不推麦克风，"
                  "电脑自己的声音不会被当成主人（--chat realtime）", flush=True)
        print("[对话·多轮] 直接开口即可连续聊，不用喊唤醒词；操作电脑交给 desktop_task → 本机任务链；"
              "Ctrl+C 退出", flush=True)
        async_tasks = str(getattr(self.args, "chat_tasks", "async") or "async").lower() != "sync"
        if async_tasks:
            print("[对话·动手] 任务异步：desktop_task 立刻回执「收到，我开始做了」+ 后台执行，进展/完成由模型口语播报；"
                  "任务中主人插话（AEC 打断）→ 取消任务、不再播报（--chat-tasks sync 退回阻塞旧模式）", flush=True)
        else:
            print("[对话·动手] 任务同步（旧模式）：desktop_task 等任务链跑完再回话（--chat-tasks async 改异步播报）",
                  flush=True)
        if not hasattr(self, "_chat_orig_announce"):
            self._chat_orig_announce = self._announce

        async def _capture_announce(trace, text, sentence_iter=None):
            self._chat_last_reply = str(text or "").strip()
            return ""

        self._announce = _capture_announce
        key = os.environ.get(getattr(self.args, "planner_key_env", None) or rtc_mod.KEY_ENV) \
            or os.environ.get(rtc_mod.KEY_ENV, "")
        chat = rtc_mod.RealtimeChat(key=key, model=model, voice=voice,
                                    tools=[rtc_mod.DESKTOP_TOOL] if not getattr(self.args, "chat_no_tools", False) else None)
        aec = aec_mod.BargeInAec() if aec_on else None
        speaker = rtc_mod.PcmSpeaker(write=(lambda arr, rate: None) if mute else None)
        self._chat_task_handle = None
        self._chat_task_cancelled = False
        if async_tasks:
            host = rtc_mod.RealtimeChatHost(chat, speaker=speaker, on_task=self._chat_on_task,
                                            on_task_async=self._chat_on_task_async,
                                            on_cancel_task=self._chat_cancel_task, aec=aec)
        else:
            host = rtc_mod.RealtimeChatHost(chat, speaker=speaker, on_task=self._chat_on_task, aec=aec)
        self._chat_host = host
        loop = asyncio.get_running_loop()

        def _mic_cb(indata, frames, tinfo, status):
            try:
                x = np.clip(indata[:, 0], -1.0, 1.0)
                host.feed_mic((x * 32767.0).astype("<i2").tobytes())
            except Exception:
                pass

        stream = None
        feeder = None
        if getattr(self.args, "wav", None):
            print(f"[对话·回放] 用 wav 当麦克风：{self.args.wav}（不占真麦克风）", flush=True)
            feeder = asyncio.create_task(self._feed_chat_wav(host, self.args.wav))
        else:
            stream = sd.InputStream(samplerate=rtc_mod.RATE_IN, channels=1, dtype="float32",
                                    callback=_mic_cb)
            stream.start()
            print("[麦克风已开] 直接说话开始聊…", flush=True)
        try:
            await host.run()
        except rtc_mod.RealtimeChatError as e:
            print(f"[对话] 启动失败：{e}", flush=True)
            raise
        except KeyboardInterrupt:
            pass
        finally:
            host.stop()
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
            if feeder is not None:
                feeder.cancel()
                try:
                    await feeder
                except (asyncio.CancelledError, Exception):
                    pass
            try:
                self._announce = self._chat_orig_announce
            except Exception:
                pass
            st = host.stats
            print(f"\n[对话小结] 轮次 {st['turns']} · 主人话 {st['user_texts']} 句 · 回复 {st['reply_texts']} 句 · "
                  f"语音 {round(st['audio_bytes'] / (rtc_mod.RATE_OUT * 2), 2)}s · 工具调用 {st['task_calls']} 次"
                  f" · 任务完成 {st.get('task_done', 0)}/取消 {st.get('task_cancelled', 0)}"
                  f" · 打断 {st.get('barge_ins', 0)} 次(AEC 监听 {st.get('aec_frames', 0)} 帧)"
                  f" · 挡掉麦克风帧 {st['dropped_frames']} · 错误 {st['errors']}", flush=True)
            self._chat_task_handle = None
            self._chat_task_cancelled = False

    def _vp_unit(self):
        """声纹分数单位：v3 AS-Norm 档为 z，余弦档为 sim（只影响日志/trace 标注）。"""
        p = getattr(self, "vp_prof", None)
        return "z" if isinstance(p, dict) and p.get("as_mu") is not None else "sim"

    async def run(self):
        """会话入口：--shell on 先起桌面壳，会话结束（含异常/Ctrl+C/托盘退出）一定收回。"""
        self.loop = asyncio.get_running_loop()
        self._start_shell()
        if getattr(self, "shell", None) is not None:
            self._shell_idle()
        try:
            await self._run_main()
        finally:
            self._stop_shell()

    async def _run_main(self):
        self.loop = asyncio.get_running_loop()
        # 实时语音对话模式（add-realtime-chat）：独立音频通道，不走唤醒门/ASR/planner 主循环
        if str(getattr(self.args, "chat", "off") or "off").lower() == "realtime":
            await self._run_realtime_chat()
            return
        text_mode = getattr(self.args, "text", None) is not None
        # 声纹档案懒加载：--no-vp 或未注册时自动跳过（文字模式跳过声纹：没有音频）
        if self.args.vp and not text_mode:
            self.vp_prof = load_profile()
            if self.vp_prof is None:
                print("[声纹] 未注册（python vp_gate.py enroll-multi 注册后自动生效；旧 enroll 仍可用）", flush=True)
            else:
                if self.args.vp_thr and self.vp_prof.get("as_mu") is not None:
                    print("[声纹] --vp-thr 只适用于余弦旧档，AS-Norm 归一化档忽略该参数（阈值由 cohort 校准）",
                          flush=True)
                elif self.args.vp_thr:
                    self.vp_prof["threshold"] = self.args.vp_thr
                    self.vp_prof["gray_hi"] = self.args.vp_thr  # 阈值覆盖 = 无灰区（旧语义）
                print(f"[声纹] 门已开 {vp_describe(self.vp_prof)} "
                      f"(注册于 {self.vp_prof.get('enrolled_at')}; --no-vp 关闭)", flush=True)
                self._vp_warm_task = asyncio.create_task(self._warm_voiceprint())
        elif not self.args.vp and not text_mode:
            print('[声纹] 已关闭（调试期默认；--vp 开启 / bridge.toml voiceprint="on"）', flush=True)
        # 座舱记忆（memory-source-policy）：默认 auto；座舱库自包含（管家 L1~L3 + 背景底库 L4），只读本机座舱库
        # 本地 KWS 唤醒门（add-local-kws-wake）：唤醒词音频本地检测命中才推流上云
        wakes0 = _wake_list(self.args.wake)
        self.kws_active = False
        self.kws = None
        if self.args.kws != "off" and wakes0 and not text_mode and (not self.args.wav or self.args.wav_mic):
            try:
                from kws_gate import KwsGate
                g = KwsGate(wakes0, model_dir=self.args.kws_model,
                            threshold=self.args.kws_thr, score=self.args.kws_score)
                if g.ok:
                    self.kws, self.kws_active = g, True
                else:
                    self.kws_why = g.why
            except Exception as e:
                self.kws_why = f"{type(e).__name__}: {e}"
        # 文字输入模式：不连实时语音、不开麦克风，直接打字走完整闸门→记忆→执行器链路
        if text_mode:
            try:
                await self._run_text()
            finally:
                await self._flush_distill("会话结束")
                try:
                    self._h().finish_session()
                except Exception:
                    pass
            return
        # 输入层细分：耳朵 = ASR 通道（dashscope 云端实时 / local 本地 SenseVoice 离线）
        channel = build_asr_channel(self.args)
        try:
            first = await channel.open()
        except Exception as e:
            print(f"[ASR] 通道 {channel.name} 打开失败: {type(e).__name__}: {e}", flush=True)
            try:
                await channel.close()
            except Exception:
                pass
            raise
        mode = 'DRY' if self.args.dry_run else 'LIVE'
        wakes = _wake_list(self.args.wake)
        wake_disp = "、".join(wakes) or '(关闭)'
        print(f"[ASR] 通道={channel.name}（{channel.describe()}） mode={mode}", flush=True)
        print(f"[唤醒门] 喊「{wake_disp}」或任务后{FOLLOWUP_SEC}秒内跟进；执行中喊「停/停止」即时刹车(<1s)", flush=True)
        if self.kws_active:
            print(f"[KWS] 本地唤醒已开（{self.kws.why}；未命中音频不出本地，预滚 {KWS_PREROLL_SEC:.1f}s 含唤醒词）", flush=True)
        elif self.args.kws == "off":
            print("[KWS] 已关闭（--kws off），退回纯文本唤醒门（全部语音经 VAD 上云转写）", flush=True)
        elif not wakes0:
            print("[KWS] 未启用（唤醒门已关闭，无唤醒词可检）", flush=True)
        elif self.args.wav and not self.args.wav_mic:
            print("[KWS] 未启用（离线 wav 直喂模式；加 --wav-mic 可测本地门）", flush=True)
        elif getattr(self, "kws_why", ""):
            print(f"[KWS] 不可用（{self.kws_why}）→ 降级纯文本唤醒门", flush=True)
        if channel.name == "local" and self.args.no_vad:
            print("[ASR] 提示：local 通道 + --no-vad 连续流无静音边界，将每 12s 强制收句一次", flush=True)
        if not self.args.stop_instant:
            print("[刹车] 即时刹车已关闭(--no-stop-instant)，退回句末判定", flush=True)
        self._print_runtime_banner()
        # 眼睛二期（add-eyes-presence-watch）：--watch on → 启动持续在场监测线程（失败自动降级）
        self._start_watch()

        stream = None
        pump_task = None
        feeder_task = None
        if self.args.wav:
            # 分段接力喂入：--wav 先喂并等它触发任务(busy)，再喂 --wav2 —— 才能离线
            # 复现「执行中说话」的场景（一次性喂入时事件全在 busy 置位前涌到，测不了快路）
            files = [self.args.wav] + ([self.args.wav2] if self.args.wav2 else [])
            if self.args.wav_mic:
                pump_task = asyncio.create_task(self.pump(channel))
                feeder_task = asyncio.create_task(self._feed_wav_mic(files))
            else:
                feeder_task = asyncio.create_task(self._feed_wavs(channel, files))
            deadline = None
        else:
            print("[麦克风已开] 说话即可；Ctrl+C 退出。", flush=True)
            stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32", callback=self.mic_cb)
            stream.start()
            pump_task = asyncio.create_task(self.pump(channel))
            deadline = None

        # 触发状态机：delta 是累积全句文本（completed 事件不可靠，实测有时不来）
        # 规则：delta 流静默 QUIET_SEC 秒 → 视为整句完成并触发；completed 到达则立即触发（抢先）
        QUIET_SEC = 1.2
        QUIET_SEC_WAV = 2.2   # wav 离线回放：ASR 分片延迟抖动大（实测 1.6-1.8s 空档）且无 VAD 事件兜底
        current = ""          # 累积转写
        fired = False         # 本句已触发过
        stop_pending = False  # 等待静默判定
        last_delta_t = 0.0
        last_event_t = 0.0
        fire_tasks = []       # 后台 fire 任务（退出前等待收尾）
        after_completed = False  # completed 之后的新 delta 属于下一句（wav 模式无 speech_started 边界）
        buf = float(self.args.stop_buffer)
        instant_t = None      # 层1 缓冲起点（None=无即时刹车候选）
        instant_word = None
        fired_src = None      # 上次触发来源（"静默"/"completed"/"即时刹车"）：续传撤销只认静默
        last_fired_text = ""  # 上次触发的文本：delta 续传以其为前缀 → 是半句，撤销 fired 等整句
        ear_start = None      # 耳朵段起点（speech_started 或首个 delta）：实测收句耗时写 trace 的 ear 段

        def spawn_fire(text, src):
            """fire 必须后台化：任务执行 8s 期间 recv 循环若内联 await fire 会被堵死，
            delta 全部迟到，层1 快路永远看不到执行中的语音（离线测试实证）。"""
            nonlocal fired, stop_pending, current, fire_tasks, fired_src, last_fired_text, ear_start
            nonlocal instant_t, instant_word
            ear_ms = None
            if ear_start is not None:
                ear_ms = (time.perf_counter() - ear_start) * 1000.0
                ear_start = None
            fired = True
            fired_src = src
            last_fired_text = text
            stop_pending = False
            current = ""
            instant_t = None          # 本句已触发（如 completed 先到）：撤销即时刹车候选，避免 0.4s 后再空触发一轮
            instant_word = None
            t = asyncio.create_task(fire(text, src, ear_ms))
            fire_tasks.append(t)

        async def fire(text, src, ear_ms=None):
            try:
                if getattr(self, "_confirm_pending", False):
                    self.tainted = False
                    await self.on_sentence(text, src, ear_ms=ear_ms)
                    return
                # 执行中/收尾期开始的句子：转写完成事件往往拖到任务结束后才到，
                # 不过滤会被跟进窗口放行成新任务（实测「等人要赔偿」事故）。
                # 停止词例外——执行中喊停必须放行刹车。
                if self.tainted:
                    self.tainted = False  # 单句判定完即复位
                    bare = strip_wake(strip_wake_prefix(_norm_for_wake(text), self.args.wake),
                                      self.args.wake) if self.args.wake else _norm_for_wake(text)
                    comp = re.sub(r"(.)\1+", r"\1", bare)
                    if bare in STOP_WORDS or comp in STOP_WORDS:
                        await self.on_sentence(text, src, ear_ms=ear_ms)  # 停止词放行（stop_task 会清空邮箱）
                    elif self.args.stop_instant and _has_stop_trigger(bare):
                        await self.on_sentence(text, src, ear_ms=ear_ms)  # 含停字 → 层2 语义判定
                    elif self._mailbox_on():
                        await self._mailbox_accept(text, src, ear_ms, bare)  # 指令邮箱：排队/改口
                    else:
                        print(f"  [过滤] 任务期间听到的话不执行: {text[:40]}", flush=True)
                        h = self._h()
                        tr = h.begin(text, src or "内部", ear_ms=ear_ms, ear_note="收句·过滤")
                        try:
                            with tr.stage("gate") as gsp:
                                gsp.status = "drop"
                                gsp.note = "执行中过滤"
                                tr.set_outcome("过滤·任务期间")
                        finally:
                            h.finish(tr)
                    return
                await self.on_sentence(text, src, ear_ms=ear_ms)
            except Exception as e:
                print(f"  [fire异常] {type(e).__name__}: {e}", flush=True)

        try:
            while True:
                now = time.time()
                # rx：层1 缓冲期短轮询 0.05s；wav 模式 0.3s 轮询（静默判定/收尾检查）；
                # 播报静音窗里有偷听到的文本 → 0.2s 轮询（抢话静默兜底）；
                # 麦克风模式 stop_pending 时 0.3s，其余阻塞等事件
                overhear_poll = bool(getattr(self, "_overhear_text", "")) and self._ears_muted()
                rx = 0.05 if instant_t else (0.2 if overhear_poll else (0.3 if (self.args.wav or (not self.args.wav and stop_pending)) else (max(0.1, deadline - now) if deadline else None)))
                try:
                    ev = await channel.recv(timeout=rx)
                except asyncio.TimeoutError:
                    # 层1 缓冲到期：极短停止词后无新内容 → 真刹车（不等 QUIET_SEC，<1s 响应）
                    # 真刹条件 = 缓冲到期 且 (服务端 VAD 说完 或 再宽限 1.5s 无事件兜底)
                    # ——只看 delta 静默不够：长句首字是「停」时（停下来看看菜单）delta 间隙可能被误刹
                    if instant_t and now - instant_t >= buf and (stop_pending or now - instant_t >= buf + 1.5):
                        print(flush=True)
                        instant_t = None
                        self.stat["instant_brake"] += 1
                        print(f"  [即时刹车] {buf:.1f}s 无后续内容 → 触发", flush=True)
                        spawn_fire(current, "即时刹车")
                        continue
                    # 播报抢话静默兜底（add-voice-barge-in）：播报中偷听到的文本已静默超阈值
                    # 仍未等到 completed → 用累积文本判一次（热停优先，其次抢话）
                    if (getattr(self, "_overhear_text", "") and self._ears_muted()
                            and time.time() - self._overhear_t >= (QUIET_SEC_WAV if self.args.wav else QUIET_SEC)):
                        otxt = self._overhear_text
                        self._overhear_reset()
                        if not self._hot_stop_try(otxt):
                            ocand = self._barge_in_try(otxt)
                            if ocand:
                                self.tainted = False  # 抢话是任务后的新指令，不按「执行中过滤」
                                spawn_fire(ocand, "抢话")
                        continue
                    if self.args.wav:
                        # 静默判定：有累积转写且已静默 → 触发
                        if current.strip() and not fired and time.time() - last_delta_t > QUIET_SEC_WAV:
                            print(flush=True)
                            instant_t = None  # 静默路径接管，撤销即时刹车候选
                            spawn_fire(current, "静默")
                        # 喂入完成且事件静默 → 收尾退出
                        elif self._wav_done_t and time.time() - self._wav_done_t > 8 and not instant_t:
                            break
                        continue
                    # 麦克风模式：说完后 delta 静默超阈值 → 用累积文本触发（completed 不来的兜底）
                    if stop_pending and not fired and current.strip() and now - last_delta_t > QUIET_SEC:
                        instant_t = None  # 静默路径接管，撤销即时刹车候选
                        spawn_fire(current, "静默")
                    continue
                except Exception as e:
                    # ASR 事件流兜底（2026-12-21 真机验收发现：云端 180s 空闲关会话曾掀翻整桥）：
                    # 通道层（DashScopeRealtimeChannel）会空闲重建/断线重连；这里保证任何单次事件流异常
                    # 都不会终止监听循环（KWS 采集/眼睛监测线程照常工作），0.5s 后继续取事件。
                    print(f"\n  [ASR] 事件流异常（{type(e).__name__}: {str(e)[:160]}）→ 0.5s 后继续监听",
                          flush=True)
                    await asyncio.sleep(0.5)
                    continue
                last_event_t = time.time()
                # 收尾退出放主循环体：服务端可能持续发非转写事件，TimeoutError 永不来，
                # 只靠超时分支 break 会挂死（离线 runner 150s 超时实证）
                if self.args.wav and self._wav_done_t and not instant_t \
                        and time.time() - self._wav_done_t > 12:
                    break
                t = ev.get("type", "")
                if t == "other":
                    continue
                if t in ("delta", "completed", "speech_started", "speech_stopped"):
                    # 热停/抢话后吞句窗：把「停一下」残余转写吞掉，防止耳朵恢复后回灌闸门变新任务
                    if self._swallow_event(t):
                        self._overhear_reset()
                        fired = False; fired_src = None; current = ""
                        stop_pending = False; after_completed = True
                        instant_t = None; instant_word = None
                        ear_start = None; last_fired_text = ""
                        continue
                    if self._ears_muted():
                        # 播报回声窗（TTS 说自己听到）：默认丢弃 ASR 事件并复位本句状态；
                        # 半开耳朵：热停优先（add-tts-hotstop），非停词新指令抢话执行（add-voice-barge-in）
                        if t in ("delta", "completed"):
                            txt = (ev.get("text") or "").strip()
                            if txt:
                                self._overhear_text = txt
                                self._overhear_t = time.time()
                                if not self._hot_stop_try(txt) and t == "completed":
                                    cand = self._barge_in_try(txt)
                                    if cand:
                                        self.tainted = False  # 抢话是任务后的新指令，不按「执行中过滤」
                                        spawn_fire(cand, "抢话")
                                        continue
                        elif t == "speech_started":
                            self._overhear_reset()
                        fired = False; fired_src = None; current = ""
                        stop_pending = False; after_completed = True
                        instant_t = None; instant_word = None
                        ear_start = None; last_fired_text = ""
                        continue
                if t in ("delta", "completed"):
                    # 播后防自循环（add-echo-guard）：静音窗结束后仍认最近播报账本（TTL 内），
                    # 同音错字/迟到的 TTS 回声整句丢弃；「回声+人话」只留人说的部分继续走正常闸门
                    etext = (ev.get("text") or "").strip()
                    if etext:
                        eact, enew = self._echo_gate_text(etext)
                        if eact == "drop":
                            if not getattr(self, "_echo_block_logged", False):
                                self._echo_block_logged = True
                                print(f"\n  [回声拦截] 听到「{_short_reason(etext, 40)}」≈ 电脑刚说过 → 丢弃（防自循环）",
                                      flush=True)
                            fired = False; fired_src = None; current = ""
                            stop_pending = False
                            instant_t = None; instant_word = None
                            ear_start = None; last_fired_text = ""
                            if t == "completed":
                                after_completed = True
                                self._echo_block_logged = False
                                self._echo_replace_logged = False
                            continue
                        if eact == "replace":
                            if not getattr(self, "_echo_replace_logged", False):
                                self._echo_replace_logged = True
                                print(f"\n  [双讲] 剥掉电脑回声 → 人说的「{_short_reason(enew, 40)}」", flush=True)
                            ev = dict(ev, text=enew)
                if os.environ.get("BRIDGE_TRACE"):
                    print(f"  [ev {time.time():.2f}] {t} {json.dumps(ev, ensure_ascii=False)[:110]}", flush=True)
                if t == "delta":
                    d = ev.get("text") or ""
                    if d:
                        if after_completed:      # completed 后的新 delta = 新句（wav 模式边界）
                            after_completed = False
                            fired = False
                        elif (fired and fired_src == "静默" and last_fired_text
                              and _squash_punct(d).startswith(_squash_punct(last_fired_text))
                              and len(_squash_punct(d)) > len(_squash_punct(last_fired_text))):
                            # 静默判定被 delta 延迟抖动抢跑（半句先触发），续传以已触发文本为前缀
                            # → 撤销 fired 等累积整句（实测 TTS 逗号停顿触发；不撤销后半句永远丢）
                            fired = False
                            fired_src = None
                        if not fired and ear_start is None:
                            ear_start = time.perf_counter()  # 句首第一个 delta = 开始听
                        current = d
                        last_delta_t = time.time()
                        print(f"\r  [听…] {d[-60:]}", end="", flush=True)  # 实时滚字
                        # 层1 快路：busy 且句首命中极短停止词 → 进入缓冲（静默即刹）
                        if self.args.stop_instant and self.busy:
                            bare = strip_wake(strip_wake_prefix(_norm_for_wake(d), wakes), wakes) if wakes else _norm_for_wake(d)
                            hit = instant_stop_hit(bare)
                            if hit and instant_t is None:
                                instant_t = time.time()
                                instant_word = hit
                                self.stat["instant_cand"] += 1
                                print(f"\n  [即时刹车候选] 检出「{hit}」，{buf:.1f}s 内无后续内容即刹车", flush=True)
                            elif instant_t is not None:
                                comp = re.sub(r"(.)\1+", r"\1", bare)
                                if bare != instant_word and comp != instant_word:
                                    instant_t = None  # 缓冲内来了新内容 → 犹豫检测：不抢刹，交层2
                                    print(f"\n  [即时刹车取消] 检出后续内容 → 整句交句末层2", flush=True)
                elif t == "completed":
                    d = ev.get("text") or ""
                    after_completed = True  # 之后的新 delta 属于下一句
                    self._echo_block_logged = False
                    self._echo_replace_logged = False
                    if d and not fired:
                        if ear_start is None:
                            ear_start = time.perf_counter()
                        print(flush=True)
                        spawn_fire(d, "completed")
                elif t == "speech_started":
                    fired = False; current = ""; stop_pending = False  # 新句开始，重置
                    after_completed = False
                    instant_t = None
                    ear_start = time.perf_counter()  # 新句开始计时（耳朵段）
                    self.tainted = self.busy  # 句子开始于任务执行期间 → 打污染标
                    self._echo_block_logged = False
                    self._echo_replace_logged = False
                elif t == "speech_stopped":
                    stop_pending = True  # VAD 判定说完，进入静默判定（层1 真刹也等这个）
                elif t == "error":
                    print(f"\n  [ASR] 通道错误: {ev.get('msg', ev)}", flush=True)
                if self.args.wav and not fired and current.strip() and time.time() - last_delta_t > QUIET_SEC_WAV:
                    print(flush=True)
                    spawn_fire(current, "静默")
        finally:
            if feeder_task:
                feeder_task.cancel()
            if pump_task:
                pump_task.cancel()
            if fire_tasks:  # 等后台 fire 收尾（层2 判定最多 8s）
                await asyncio.wait(fire_tasks, timeout=10)
            for _t in list(getattr(self, "_mail_tasks", ())):  # 邮箱接力任务：退出即取消
                _t.cancel()
            await self._flush_distill("会话结束")  # 记忆写入蒸馏：会话结束蒸掉剩余队列
            if stream:
                stream.stop(); stream.close()
            self._stop_watch()  # 眼睛二期：停掉持续在场监测线程
            s = self.stat
            if s["instant_cand"] or s["sem_calls"]:
                print(f"[刹车统计] 快路候选 {s['instant_cand']} 次 → 真刹 {s['instant_brake']} 次 | "
                      f"层2语义 {s['sem_calls']} 次 → STOP {s['sem_stop']} 次", flush=True)
            v = self.vp_stat
            if v["checked"]:
                print(_vp_stats_line(v), flush=True)
            k = self.kws_stat
            if self.kws_active:
                print(f"[KWS统计] 本地命中 {k['detected']} 次 → 开推 {k['flushed']} 次 | "
                      f"本地拦截未上云 {k['blocked_sec']:.1f}s（VAD 拦截另计 {self.skipped_sec:.1f}s）", flush=True)
            try:
                await channel.close()
            except Exception:
                pass
            try:
                self._h().finish_session()
            except Exception:
                pass

def build_asr_channel(args):
    """输入层 ASR 通道选择（split-input-layer）：--asr / bridge.toml asr。
    local 不可用（模型/依赖缺失）→ 打印原因并回退 dashscope（不阻断启动）。"""
    name = str(getattr(args, "asr", "dashscope") or "dashscope").strip().lower()
    if name == "local":
        ch = create_asr_channel("local", model_path=getattr(args, "asr_model", None))
        ok, why = ch.available()
        if ok:
            return ch
        print(f"[ASR] local 不可用（{why}）→ 回退 dashscope", flush=True)
    return create_asr_channel(
        "dashscope", key=KEY,
        realtime_model=getattr(args, "realtime_model", None),
        stt_model=getattr(args, "stt_model", None),
        idle_reconnect_sec=getattr(args, "asr_idle_reconnect", None))


def load_bridge_config(path=None):
    """读 bridge.toml（项目目录，可选）。返回 (cfg_dict, path_or_None)。
    无文件/解析失败 → ({}, None)，绝不阻断启动（解析失败打印一行提示）。"""
    path = path or os.path.join(HERE, "bridge.toml")
    if not os.path.isfile(path):
        return {}, None
    try:
        import tomllib
        with open(path, "rb") as f:
            cfg = tomllib.load(f)
        return (cfg if isinstance(cfg, dict) else {}), path
    except Exception as e:
        print(f"[配置] {path} 解析失败({type(e).__name__}: {e})，忽略并用默认值", flush=True)
        return {}, None

def _vp_stats_line(v):
    """会话结束 [声纹统计] 行（add-voiceprint-re-enroll）：gray=0 保持旧输出，灰区>0 追加次数。"""
    extra = f" | 灰区放行 {v.get('gray', 0)} 次" if v.get("gray") else ""
    return f"[声纹统计] 判定 {v['checked']} 次 → 拦截 {v['blocked']} 次{extra}"


def apply_settings(args, cfg):
    """合并优先级：命令行显式参数 > bridge.toml > 内置默认；写回 args 并设置模块级闸门参数。
    返回生效摘要（log/banner 用）。"""
    global FOLLOWUP_SEC, WAKE_JOIN_SEC, STOP_WORDS, VAD_THR
    global SEM_MODEL, SEM_URL, PLANNER_MODEL, PLANNER_BASE_URL, PLANNER_KEY_ENV
    # 唤醒词：None=未指定 → 配置 → 默认「电脑」；''=显式关闭；'a,b'=词表
    if args.wake is not None:
        wakes, wake_src = parse_wake_arg(args.wake), "命令行"
    elif "wake" in cfg:
        wakes, wake_src = _wake_list(cfg["wake"]), "bridge.toml"
    else:
        wakes, wake_src = list(DEFAULT_WAKE), "默认"
    args.wake = wakes
    # 跟进窗口 / 拼接窗口
    if args.followup_sec is not None:
        FOLLOWUP_SEC = float(args.followup_sec)
    elif "followup_sec" in cfg:
        FOLLOWUP_SEC = float(cfg["followup_sec"])
    args.followup_sec = FOLLOWUP_SEC
    if "wake_join_sec" in cfg and args.wake_join_sec is None:
        WAKE_JOIN_SEC = float(cfg["wake_join_sec"])
    if args.wake_join_sec is not None:
        WAKE_JOIN_SEC = float(args.wake_join_sec)
    # 停止词表
    if args.stop_words is not None:
        STOP_WORDS = _parse_words(args.stop_words)
    elif "stop_words" in cfg:
        STOP_WORDS = _parse_words(cfg["stop_words"])
    # VAD 阈值
    if args.vad_thr is not None:
        VAD_THR = args.vad_thr
    elif "vad_thr" in cfg:
        VAD_THR = float(cfg["vad_thr"])
    args.vad_thr = VAD_THR
    # 本地 KWS 唤醒门（getattr 兼容旧测试桩/旧调用方缺字段）
    if getattr(args, "kws", None) is None:
        kv = str(cfg.get("kws", "on")).strip().lower()
        args.kws = "off" if kv in ("off", "false", "0", "no", "关") else "on"
    if getattr(args, "kws_thr", None) is None:
        args.kws_thr = float(cfg.get("kws_thr", 0.25))
    if getattr(args, "kws_score", None) is None:
        args.kws_score = float(cfg.get("kws_score", 1.0))
    if not hasattr(args, "kws_model"):
        args.kws_model = None
    # ROI 裁剪送视觉（add-roi-crop-vision）：inspect 区域 → 下一轮 ROI 截图 + 320 缩略图
    if getattr(args, "roi", None) is None:
        rv = str(cfg.get("roi", "on")).strip().lower()
        args.roi = "off" if rv in ("off", "false", "0", "no", "关") else "on"
    # 座舱记忆档位（memory-source-policy）：auto|full|off，默认 auto；兼容旧 --mem 裸开关(True→auto)、False 视同未指定
    m = getattr(args, "mem", None)
    if m is True:
        args.mem = "auto"
    elif m in (None, False):
        mv = str(cfg.get("mem", "auto")).strip().lower()
        args.mem = "off" if mv in ("off", "false", "0", "no", "关") else (
            "full" if mv in ("full", "all", "全") else "auto")
    else:
        args.mem = str(m).strip().lower()
        if args.mem not in ("auto", "full", "off"):
            args.mem = "auto"
    # 发动机档位（add-engine-profiles）：CLI --engine > bridge.toml engine > 空（旧逐项配置）
    eng = getattr(args, "engine", None)
    if eng is None:
        eng = cfg.get("engine")
    eng = str(eng or "").strip().lower() or None
    try:
        engd = resolve_engine(eng, cfg) if eng else None
    except ValueError as e:
        print(f"错误: {e}", flush=True)
        raise SystemExit(1)
    args.engine = engd["name"] if engd else ""
    # 执行器（decouple-executor-port）：手眼可插拔，默认 freefall；档位可一键换执行器
    ex = getattr(args, "executor", None)
    if ex is None:
        ex = (engd or {}).get("executor") or cfg.get("executor", "freefall")
    args.executor = str(ex).strip().lower() or "freefall"
    # 流式看屏执行器 pulse（add-pulse-sense）：抓屏帧率 / 变化阈值 / 步数上限；CLI > toml > 默认
    pf = getattr(args, "pulse_fps", None)
    if pf is None:
        pf = cfg.get("pulse_fps", 3.0)
    try:
        args.pulse_fps = max(0.5, min(10.0, float(pf)))
    except (TypeError, ValueError):
        args.pulse_fps = 3.0
    pt = getattr(args, "pulse_change_thr", None)
    if pt is None:
        pt = cfg.get("pulse_change_thr", 1.0)
    try:
        args.pulse_change_thr = max(0.5, min(60.0, float(pt)))
    except (TypeError, ValueError):
        args.pulse_change_thr = 1.0
    pmt = getattr(args, "pulse_max_turns", None)
    if pmt is None:
        pmt = cfg.get("pulse_max_turns", 12)
    try:
        args.pulse_max_turns = max(1, min(30, int(pmt)))
    except (TypeError, ValueError):
        args.pulse_max_turns = 12
    # S1 加速：智能等待（wait 看到画面变化并稳定即继续）+ 截图减负（长边/JPEG 质量）
    # 优先级：CLI > 发动机档位 > bridge.toml > 默认（1280 / 70 / 开）
    swv = getattr(args, "smart_wait", None)
    if swv is None:
        swv = (engd or {}).get("smart_wait")
    if swv is None:
        swv = cfg.get("smart_wait", "on")
    args.smart_wait = "on" if str(swv).strip().lower() in ("on", "true", "1", "yes", "开") else "off"
    mev = getattr(args, "max_edge", None)
    if mev is None:
        mev = (engd or {}).get("max_edge")
    if mev is None:
        mev = cfg.get("max_edge", 1280)
    try:
        args.max_edge = max(320, min(2560, int(mev)))
    except (TypeError, ValueError):
        args.max_edge = 1280
    jqv = getattr(args, "jpeg_quality", None)
    if jqv is None:
        jqv = (engd or {}).get("jpeg_quality")
    if jqv is None:
        jqv = cfg.get("jpeg_quality", 70)
    try:
        args.jpeg_quality = max(30, min(95, int(jqv)))
    except (TypeError, ValueError):
        args.jpeg_quality = 70
    # S2 隐私边界：截图脱敏（敏感窗口打码；CLI > toml > 默认 on；非法值回退 on）
    pv = getattr(args, "privacy", None)
    if pv is None:
        pv = cfg.get("privacy", "on")
    args.privacy = "off" if str(pv).strip().lower() in ("off", "false", "0", "no", "关") else "on"
    # 会话工作记忆（add-session-working-memory）：on|off 默认 on；轮数/有效期 CLI > toml > 默认
    wv = getattr(args, "workmem", None)
    if wv is None:
        wv = cfg.get("workmem", "on")
    args.workmem = "off" if str(wv).strip().lower() in ("off", "false", "0", "no", "关") else "on"
    if getattr(args, "workmem_turns", None) is None:
        args.workmem_turns = int(cfg.get("workmem_turns", WORKMEM_TURNS))
    else:
        args.workmem_turns = int(args.workmem_turns)
    if getattr(args, "workmem_ttl", None) is None:
        args.workmem_ttl = float(cfg.get("workmem_ttl_sec", WORKMEM_TTL_SEC))
    else:
        args.workmem_ttl = float(args.workmem_ttl)
    args.workmem_turns = max(1, min(12, args.workmem_turns))
    args.workmem_ttl = max(5.0, args.workmem_ttl)
    # 实时语音对话（add-realtime-chat）：off|realtime；模型/音色（命令行 > bridge.toml > 默认）
    chv = getattr(args, "chat", None)
    if chv is None:
        chv = cfg.get("chat", "off")
    chv = str(chv or "off").strip().lower()
    args.chat = chv if chv in ("off", "realtime") else "off"
    args.chat_model = str(getattr(args, "chat_model", None) or cfg.get("chat_model") or rtc_mod.DEFAULT_MODEL).strip()
    args.chat_voice = str(getattr(args, "chat_voice", None) or cfg.get("chat_voice") or rtc_mod.DEFAULT_VOICE).strip()
    aecv = getattr(args, "chat_aec", None)
    if aecv is None:
        aecv = cfg.get("chat_aec", "on")
    aecv = str(aecv or "on").strip().lower()
    args.chat_aec = aecv if aecv in ("on", "off") else "on"
    # 实时对话任务模式（add-chat-act-stream）：async|sync；async=立刻回执+后台执行+进展/完成口播
    ctv = getattr(args, "chat_tasks", None)
    if ctv is None:
        ctv = cfg.get("chat_tasks", "async")
    ctv = str(ctv or "async").strip().lower()
    args.chat_tasks = ctv if ctv in ("async", "sync") else "async"
    # 输入层 ASR 通道（split-input-layer）：dashscope 云端实时（默认）| local 本地 SenseVoice 离线
    av = getattr(args, "asr", None)
    if av is None:
        av = cfg.get("asr", "dashscope")
    av = str(av).strip().lower()
    args.asr = av if av in ("dashscope", "local") else "dashscope"
    if getattr(args, "asr_model", None) is None:
        args.asr_model = cfg.get("asr_model") or None
    rm = getattr(args, "realtime_model", None)
    args.realtime_model = str(rm or cfg.get("realtime_model") or DEFAULT_REALTIME_MODEL).strip()
    st = getattr(args, "stt_model", None)
    args.stt_model = str(st or cfg.get("stt_model") or DEFAULT_STT_MODEL).strip()
    # 实时 WS 空闲保活重建阈值秒（None=通道默认 120；0=关闭空闲重建，仅断线时自动重连）
    ar = getattr(args, "asr_idle_reconnect", None)
    if ar is None and "asr_idle_reconnect_sec" in cfg:
        ar = cfg.get("asr_idle_reconnect_sec")
    try:
        args.asr_idle_reconnect = None if ar is None else max(0.0, float(ar))
    except (TypeError, ValueError):
        args.asr_idle_reconnect = None
    # 规划模型（新 AI 接入）：model / 兼容网关 base_url / key 环境变量名；层2 语义判定跟随
    # 优先级：CLI 显式 > 发动机档位 > bridge.toml 顶层 > 内置默认（add-engine-profiles）
    pm = getattr(args, "planner_model", None)
    PLANNER_MODEL = str(pm or (engd or {}).get("planner_model") or cfg.get("planner_model")
                        or DEFAULT_PLANNER_MODEL).strip()
    pb = getattr(args, "planner_base_url", None)
    PLANNER_BASE_URL = str(pb or (engd or {}).get("planner_base_url") or cfg.get("planner_base_url")
                           or DEFAULT_PLANNER_BASE_URL).strip().rstrip("/")
    pk = getattr(args, "planner_key_env", None)
    PLANNER_KEY_ENV = str(pk or (engd or {}).get("planner_key_env") or cfg.get("planner_key_env")
                          or DEFAULT_PLANNER_KEY_ENV).strip()
    args.planner_model, args.planner_base_url, args.planner_key_env = (
        PLANNER_MODEL, PLANNER_BASE_URL, PLANNER_KEY_ENV)
    SEM_MODEL = PLANNER_MODEL
    SEM_URL = PLANNER_BASE_URL + "/chat/completions"
    # skydive 升级适配器命令模板（可选；缺省用默认 CLI 契约）；发动机档位可给
    if getattr(args, "skydive_cmd", None) is None:
        args.skydive_cmd = (engd or {}).get("skydive_cmd") or cfg.get("skydive_cmd")
    # Harness 编排（add-harness-orchestration）：on|off（默认 on）+ 播报出口 + trace 文件
    hv = getattr(args, "harness", None)
    if hv is None:
        hv = cfg.get("harness", "on")
    args.harness = "off" if str(hv).strip().lower() in ("off", "false", "0", "no", "关") else "on"
    an = getattr(args, "announce", None)
    if an is None:
        an = cfg.get("announce", "console")
    an = str(an).strip().lower()
    args.announce = an if an in announce_names() else "console"
    if getattr(args, "trace_file", None) is None:
        args.trace_file = cfg.get("trace_file") or None
    # TTS 播报（add-tts-announcer）：提供方 / 音色 / 语速；命令行 > bridge.toml > 默认
    tp = getattr(args, "tts_provider", None)
    if tp is None:
        tp = cfg.get("tts_provider", DEFAULT_TTS_PROVIDER)
    tp = str(tp).strip().lower()
    args.tts_provider = tp if tp in tts_provider_names() else DEFAULT_TTS_PROVIDER
    if getattr(args, "tts_voice", None) is None:
        args.tts_voice = cfg.get("tts_voice") or None
    if getattr(args, "tts_rate", None) is None:
        args.tts_rate = cfg.get("tts_rate") or None
    args.tts_rate = normalize_rate(args.tts_rate)
    # 流式播报（add-streaming-tts）：on|off（默认 on）；分句逐句合成、边播边合成下一句
    ts = getattr(args, "tts_stream", None)
    if ts is None:
        ts = cfg.get("tts_stream", "on")
    args.tts_stream = "off" if str(ts).strip().lower() in ("off", "false", "0", "no", "关") else "on"
    # 播报热停（add-tts-hotstop）：on|off（默认 on）；播报中喊「停/别说了」立刻掐播报
    ti = getattr(args, "tts_interrupt", None)
    if ti is None:
        ti = cfg.get("tts_interrupt", "on")
    args.tts_interrupt = "off" if str(ti).strip().lower() in ("off", "false", "0", "no", "关") else "on"
    # 播报抢话（add-voice-barge-in）：on|off（默认 on）；播报中听到非停词新指令 → 打断播报并执行
    bi = getattr(args, "barge_in", None)
    if bi is None:
        bi = cfg.get("barge_in", "on")
    args.barge_in = "off" if str(bi).strip().lower() in ("off", "false", "0", "no", "关") else "on"
    # 眼睛（add-eyes-ambient-vision）：on|off（默认 off）；句首「看看我/看看屏幕」→ 摄像头+屏幕视觉问答
    ev = getattr(args, "eyes", None)
    if ev is None:
        ev = cfg.get("eyes", "off")
    args.eyes = "on" if str(ev).strip().lower() in ("on", "true", "1", "yes", "开") else "off"
    ec = getattr(args, "eyes_camera", None)
    if ec is None:
        ec = cfg.get("eyes_camera", 0)
    try:
        args.eyes_camera = int(ec)
    except (TypeError, ValueError):
        args.eyes_camera = 0
    # 眼睛二期（add-eyes-presence-watch）：持续在场状态机 + 环境画面注入
    wv2 = getattr(args, "watch", None)
    if wv2 is None:
        wv2 = cfg.get("watch", "off")
    args.watch = "on" if str(wv2).strip().lower() in ("on", "true", "1", "yes", "开") else "off"
    if getattr(args, "watch_interval", None) is None:
        args.watch_interval = cfg.get("watch_interval_sec", eyes_watch_mod.DEFAULT_INTERVAL)
    try:
        args.watch_interval = max(0.5, float(args.watch_interval))
    except (TypeError, ValueError):
        args.watch_interval = eyes_watch_mod.DEFAULT_INTERVAL
    if getattr(args, "watch_leave_sec", None) is None:
        args.watch_leave_sec = cfg.get("watch_leave_sec", eyes_watch_mod.DEFAULT_LEAVE_SEC)
    try:
        args.watch_leave_sec = max(args.watch_interval, float(args.watch_leave_sec))
    except (TypeError, ValueError):
        args.watch_leave_sec = max(args.watch_interval, eyes_watch_mod.DEFAULT_LEAVE_SEC)
    if getattr(args, "watch_arrive_frames", None) is None:
        args.watch_arrive_frames = cfg.get("watch_arrive_frames", eyes_watch_mod.DEFAULT_ARRIVE_FRAMES)
    try:
        args.watch_arrive_frames = max(1, int(args.watch_arrive_frames))
    except (TypeError, ValueError):
        args.watch_arrive_frames = eyes_watch_mod.DEFAULT_ARRIVE_FRAMES
    evc = getattr(args, "eyes_context", None)
    if evc is None:
        evc = cfg.get("eyes_context", "auto")
    evc = str(evc).strip().lower()
    args.eyes_context = evc if evc in ("auto", "on", "off") else "auto"
    # 人脸身份（add-face-identity）：主人回来问候 / 离开锁屏 / 阈值
    gv = getattr(args, "greet", None)
    if gv is None:
        gv = cfg.get("greet", "off")
    args.greet = "on" if str(gv).strip().lower() in ("on", "true", "1", "yes", "开") else "off"
    la = getattr(args, "lock_on_away", None)
    if la is None:
        la = cfg.get("lock_on_away", 0)
    try:
        args.lock_on_away = max(0.0, float(la))
    except (TypeError, ValueError):
        args.lock_on_away = 0.0
    ft = getattr(args, "face_threshold", None)
    if ft is None:
        ft = cfg.get("face_threshold", face_id_mod.DEFAULT_THRESHOLD)
    try:
        args.face_threshold = max(0.0, min(1.0, float(ft)))
    except (TypeError, ValueError):
        args.face_threshold = face_id_mod.DEFAULT_THRESHOLD
    # 指令邮箱（add-command-mailbox）：on|off 默认 on（任务执行中听到的话排队/改口，不丢话）
    mbv = getattr(args, "mailbox", None)
    if mbv is None:
        mbv = cfg.get("mailbox", "on")
    args.mailbox = "off" if str(mbv).strip().lower() in ("off", "false", "0", "no", "关") else "on"
    mbm = getattr(args, "mailbox_max", None)
    if mbm is None:
        mbm = cfg.get("mailbox_max", mbx_mod.MAILBOX_MAX)
    try:
        args.mailbox_max = max(1, min(20, int(mbm)))
    except (TypeError, ValueError):
        args.mailbox_max = mbx_mod.MAILBOX_MAX
    # 短指令快路径（add-fast-command-path）：on|off 默认 on；5 类本地动作命中即执行，其余回退 planner
    fcv = getattr(args, "fast_cmd", None)
    if fcv is None:
        fcv = cfg.get("fast_cmd", "on")
    args.fast_cmd = "off" if str(fcv).strip().lower() in ("off", "false", "0", "no", "关") else "on"
    # 嘴巴（add-mouth-token-stream）：生成侧 token 流式口语回应 auto|on|off（默认 auto）
    mv = getattr(args, "mouth", None)
    if mv is None:
        mv = cfg.get("mouth", "auto")
    mv = str(mv).strip().lower()
    if mv not in ("auto", "on", "off"):
        mv = "auto"
    args.mouth = mv
    # 声纹门（add-voiceprint-re-enroll）：CLI --vp/--no-vp（None=未指定）> bridge.toml voiceprint > 内置默认 on
    vpv = getattr(args, "vp", None)
    if vpv is None:
        vpv = cfg.get("voiceprint", "on")
    args.vp = False if str(vpv).strip().lower() in ("off", "false", "0", "no", "关") else True
    # 记忆写入蒸馏（add-memory-distill）：on|off 默认 on；批量阈值/队列路径可调
    mdv = getattr(args, "mem_distill", None)
    if mdv is None:
        mdv = cfg.get("mem_distill", "on")
    args.mem_distill = "off" if str(mdv).strip().lower() in ("off", "false", "0", "no", "关") else "on"
    mdb = getattr(args, "distill_batch", None)
    if mdb is None:
        mdb = cfg.get("distill_batch", distill_mod.DISTILL_BATCH)
    try:
        args.distill_batch = max(1, min(50, int(mdb)))
    except (TypeError, ValueError):
        args.distill_batch = distill_mod.DISTILL_BATCH
    mdq = getattr(args, "distill_queue", None)
    if mdq is None:
        mdq = cfg.get("distill_queue") or None
    args.distill_queue = str(mdq) if mdq else None
    distill_mod.configure(enabled=(args.mem_distill == "on"), batch=args.distill_batch,
                          queue=args.distill_queue, model=PLANNER_MODEL,
                          base_url=PLANNER_BASE_URL, key_env=PLANNER_KEY_ENV)
    # 常驻桌面壳（add-desktop-shell）：on|off 默认 off（不改变旧流程）；Stop 热键默认 ctrl+alt+space
    shv = getattr(args, "shell", None)
    if shv is None:
        shv = cfg.get("shell", "off")
    args.shell = "on" if str(shv).strip().lower() in ("on", "true", "1", "yes", "开") else "off"
    hk = getattr(args, "stop_hotkey", None)
    if hk is None:
        hk = cfg.get("stop_hotkey", "ctrl+alt+space")
    args.stop_hotkey = str(hk or "ctrl+alt+space").strip() or "ctrl+alt+space"
    # 敏感操作确认闸（add-confirm-gate）：on|off 默认 off；超时/词表 CLI > toml > 默认
    cfv = getattr(args, "confirm", None)
    if cfv is None:
        cfv = cfg.get("confirm", "off")
    args.confirm = "on" if str(cfv).strip().lower() in ("on", "true", "1", "yes", "开") else "off"
    cft = getattr(args, "confirm_timeout", None)
    if cft is None:
        cft = cfg.get("confirm_timeout", confirm_mod.DEFAULT_CONFIRM_TIMEOUT)
    try:
        args.confirm_timeout = max(0.2, float(cft))
    except (TypeError, ValueError):
        args.confirm_timeout = confirm_mod.DEFAULT_CONFIRM_TIMEOUT
    ck = getattr(args, "confirm_keywords", None)
    if ck is None:
        ck = cfg.get("confirm_keywords")
    extra_kw = sorted(_parse_words(ck))
    cy = getattr(args, "confirm_words", None)
    if cy is None:
        cy = cfg.get("confirm_yes_words")
    yes_w = sorted(_parse_words(cy)) if cy is not None else None
    cn = getattr(args, "confirm_no_words", None)
    if cn is None:
        cn = cfg.get("confirm_no_words")
    no_w = sorted(_parse_words(cn)) if cn is not None else None
    confirm_mod.configure(extra_keywords=extra_kw, yes_words=yes_w, no_words=no_w)
    args.confirm_keywords = extra_kw
    args.confirm_yes_words = yes_w
    args.confirm_no_words = no_w
    return {"wake": wakes, "wake_src": wake_src, "followup_sec": FOLLOWUP_SEC,
            "wake_join_sec": WAKE_JOIN_SEC, "vad_thr": VAD_THR, "stop_words": len(STOP_WORDS),
            "kws": args.kws, "kws_thr": args.kws_thr, "roi": args.roi, "mem": args.mem,
            "executor": args.executor, "engine": getattr(args, "engine", ""),
            "pulse_fps": getattr(args, "pulse_fps", 3.0),
            "pulse_change_thr": getattr(args, "pulse_change_thr", 1.0),
            "pulse_max_turns": getattr(args, "pulse_max_turns", 12),
            "smart_wait": getattr(args, "smart_wait", "on"),
            "max_edge": getattr(args, "max_edge", 1280),
            "jpeg_quality": getattr(args, "jpeg_quality", 70),
            "privacy": getattr(args, "privacy", "on"),
            "workmem": args.workmem,
            "workmem_turns": args.workmem_turns, "workmem_ttl": args.workmem_ttl,
            "asr": args.asr, "asr_model": args.asr_model,
            "realtime_model": args.realtime_model, "stt_model": args.stt_model,
            "planner_model": PLANNER_MODEL, "planner_base_url": PLANNER_BASE_URL,
            "planner_key_env": PLANNER_KEY_ENV, "skydive_cmd": args.skydive_cmd,
            "harness": args.harness, "announce": args.announce, "trace_file": args.trace_file,
            "tts_provider": args.tts_provider, "tts_voice": args.tts_voice, "tts_rate": args.tts_rate,
            "tts_stream": args.tts_stream,
            "tts_interrupt": args.tts_interrupt, "barge_in": args.barge_in,
            "eyes": args.eyes, "eyes_camera": args.eyes_camera,
            "watch": args.watch, "watch_interval": args.watch_interval,
            "watch_leave_sec": args.watch_leave_sec,
            "watch_arrive_frames": args.watch_arrive_frames,
            "eyes_context": args.eyes_context,
            "greet": args.greet, "lock_on_away": args.lock_on_away,
            "face_threshold": args.face_threshold,
            "mailbox": args.mailbox, "mailbox_max": args.mailbox_max,
            "fast_cmd": args.fast_cmd,
            "mouth": args.mouth,
            "vp": "on" if args.vp else "off",
            "chat": getattr(args, "chat", "off"),
            "chat_model": getattr(args, "chat_model", rtc_mod.DEFAULT_MODEL),
            "chat_voice": getattr(args, "chat_voice", rtc_mod.DEFAULT_VOICE),
            "chat_aec": getattr(args, "chat_aec", "on"),
            "chat_tasks": getattr(args, "chat_tasks", "async"),
            "mem_distill": args.mem_distill, "distill_batch": args.distill_batch,
            "distill_queue": args.distill_queue,
            "shell": args.shell, "stop_hotkey": args.stop_hotkey,
            "confirm": args.confirm, "confirm_timeout": args.confirm_timeout,
            "confirm_keywords": args.confirm_keywords}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只演示不真点")
    ap.add_argument("--text", default=None, metavar="TEXT",
                    help="文字输入模式：把文字当「你说的话」，跳过麦克风/KWS/VAD/ASR/声纹，"
                         "直接走闸门→记忆→执行器→落档；传 - 从 stdin 逐行读（交互式文字座舱，空行退出）")
    ap.add_argument("--wav", help="用 WAV 文件代替麦克风(测试)")
    ap.add_argument("--chat", choices=("off", "realtime"), default=None,
                    help="实时语音对话模式(默认 bridge.toml chat 或 off)：realtime=qwen-audio 端到端语音会话，"
                         "语音进语音出、模型原生多轮/打断、直接说话连续聊不用喊唤醒词；"
                         "operation 交给 desktop_task 工具走现有任务链；--wav 可离线回放测试")
    ap.add_argument("--chat-model", default=None,
                    help="实时对话模型(默认 bridge.toml chat_model 或 qwen-audio-3.0-realtime-plus)")
    ap.add_argument("--chat-voice", default=None,
                    help="实时对话音色(默认 bridge.toml chat_voice 或 longanqian；3.0 另有 longanlingxin/longanlingxi/longanxiaoxin/longanlufeng)")
    ap.add_argument("--chat-aec", choices=("on", "off"), default=None,
                    help="实时对话本地 AEC 全双工打断(默认 bridge.toml chat_aec 或 on)：电脑说话(喇叭出声)时也能"
                         "开口插话——NLMS 回声消除 + 双讲判定命中即停播/取消这轮回答/转听主人；"
                         "off=退回原半双工静音门；--wav 离线回放与 --chat-mute 自动关闭")
    ap.add_argument("--chat-tasks", choices=("async", "sync"), default=None,
                    help="实时对话任务模式(默认 bridge.toml chat_tasks 或 async)：async=desktop_task 立刻回执"
                         "「收到，我开始做了」+ 后台执行，任务进展/完成由模型口语播报，主人插话打断即取消任务；"
                         "sync=旧阻塞模式（等任务链跑完再回话）")
    ap.add_argument("--chat-mute", action="store_true",
                    help="实时对话不播放模型语音（只看转写/统计，集成测试用）")
    ap.add_argument("--chat-no-tools", action="store_true",
                    help="实时对话不接 desktop_task 工具（纯聊天）")
    ap.add_argument("--wake", default=None,
                    help="唤醒词：默认用 bridge.toml 或「电脑」；逗号分隔多词「电脑,小助手」；传空字符串关闭唤醒门")
    ap.add_argument("--followup-sec", type=float, default=None, help="跟进窗口秒数(默认 bridge.toml 或 25)")
    ap.add_argument("--wake-join-sec", type=float, default=None, help="唤醒词挂起拼接窗口秒数(默认 bridge.toml 或 10)")
    ap.add_argument("--stop-words", default=None, help="停止词表(逗号分隔，默认 bridge.toml 或内置)")
    ap.add_argument("--no-vad", action="store_true", help="关闭本地静音拦截(全部帧上云，调试用)")
    ap.add_argument("--vad-thr", type=float, default=None, help="静音阈值RMS(默认 bridge.toml 或 0.010)")
    ap.add_argument("--vp", action=argparse.BooleanOptionalAction, default=None,
                    help="声纹门(默认读 bridge.toml voiceprint，缺省 on；未注册自动跳过；--vp 开 / --no-vp 关)")
    ap.add_argument("--vp-thr", type=float, default=None, help="声纹阈值覆盖(默认用注册时校准值)")
    ap.add_argument("--mem", nargs="?", const="auto", choices=("auto", "full", "off"), default=None,
                    help="座舱记忆档位(默认 bridge.toml 或 auto)：auto=座舱库管家层L1~L3+背景底库L4仅显式意图；"
                         "full=背景底库也全查；off=关闭（旧 --mem 裸开关等价 auto）")
    ap.add_argument("--engine", default=None, metavar="NAME",
                    help="发动机档位(默认 bridge.toml engine 或空)：一个名字同时切执行器+规划模型+网关+key"
                         "（内置 freefall / freefall-max / skydive；可在 bridge.toml [engines.名称] 自定义）；"
                         "显式 CLI 参数仍覆盖档位；--list-engines 查看全部档位与就绪状态")
    ap.add_argument("--list-engines", action="store_true",
                    help="列出全部发动机档位与就绪自检（执行器/大脑/网关/key），打印后退出")
    ap.add_argument("--executor", default=None,
                    help="执行器/手眼适配(默认 bridge.toml 或 freefall)；可换 skydive 升级适配器 / pulse 流式看屏")
    ap.add_argument("--pulse-fps", type=float, default=None,
                    help="pulse 执行器后台抓屏帧率(默认 bridge.toml pulse_fps 或 3.0，范围 0.5~10)")
    ap.add_argument("--pulse-change-thr", type=float, default=None,
                    help="pulse 变化门控阈值(默认 bridge.toml pulse_change_thr 或 1.0)：灰度缩略图(64×40，去底边任务栏带)里"
                         "灰度差≥10 的格子数≥该值才算画面变化；越大越迟钝越省 token，越小越灵敏")
    ap.add_argument("--pulse-max-turns", type=int, default=None,
                    help="pulse 执行器步数上限(默认 bridge.toml pulse_max_turns 或 12，范围 1~30)")
    ap.add_argument("--skydive-cmd", default=None,
                    help="skydive 执行器命令模板(默认 bridge.toml skydive_cmd 或 `skydive run --text {text}`；{text} 占位)")
    ap.add_argument("--workmem", choices=("on", "off"), default=None,
                    help="语音会话工作记忆(默认 bridge.toml 或 on)：注入最近几轮任务+动作摘要，供指代句锚定")
    ap.add_argument("--workmem-turns", type=int, default=None, help="工作记忆保留轮数(默认 bridge.toml 或 5，范围 1~12)")
    ap.add_argument("--workmem-ttl", type=float, default=None, help="工作记忆每轮有效期秒(默认 bridge.toml 或 300)")
    ap.add_argument("--stop-instant", action=argparse.BooleanOptionalAction, default=True,
                    help="即时刹车两层判定(默认开)；--no-stop-instant 退回纯句末判定")
    ap.add_argument("--stop-buffer", type=float, default=STOP_BUFFER_SEC,
                    help=f"层1 缓冲秒数(默认{STOP_BUFFER_SEC})：检出停止词后静默这么久才真刹")
    ap.add_argument("--fake-busy", type=int, default=0, metavar="N",
                    help="测试模式：用假任务占位 N 秒（不跑 freefall，供即时刹车离线验证）")
    ap.add_argument("--wav2", help="第二段 WAV：第一段触发任务进入 busy 后才喂入（模拟执行中说话）")
    ap.add_argument("--wav-mic", action="store_true",
                    help="离线模拟麦克风：--wav 按实时节奏逐帧走 mic_cb（KWS+VAD 本地门全链路）")
    ap.add_argument("--kws", choices=("on", "off"), default=None,
                    help="本地 KWS 唤醒门(默认 bridge.toml 或 on)：唤醒词本地命中才推流；off 退回纯文本唤醒门")
    ap.add_argument("--kws-thr", type=float, default=None, help="KWS 命中阈值(默认 bridge.toml 或 0.25，越大越严)")
    ap.add_argument("--kws-score", type=float, default=None, help="KWS 关键词加权(默认 bridge.toml 或 1.0)")
    ap.add_argument("--kws-model", default=None, help="KWS 模型目录(默认自动找 models/ 下的 kws 模型)")
    ap.add_argument("--roi", choices=("on", "off"), default=None,
                    help="ROI 裁剪送视觉(默认 bridge.toml 或 on)：inspect 区域 → 下一轮裁 ROI + 320 缩略图省 vision token")
    ap.add_argument("--smart-wait", choices=("on", "off"), default=None,
                    help="智能等待(默认 bridge.toml 或 on)：wait MS 看到画面变化并稳定即继续，最多等满 MS；off=原样干等")
    ap.add_argument("--max-edge", type=int, default=None,
                    help="截图长边上限像素 320~2560(默认 bridge.toml 或 1280；越小越省 token/流量)")
    ap.add_argument("--jpeg-quality", type=int, default=None,
                    help="截图 JPEG 质量 30~95(默认 bridge.toml 或 70)")
    ap.add_argument("--privacy", choices=("on", "off"), default=None,
                    help="截图隐私脱敏(默认 bridge.toml 或 on)：发送给模型前把密码/支付/验证码等敏感窗口区域打码")
    ap.add_argument("--asr", choices=("dashscope", "local"), default=None,
                    help="输入层 ASR 通道(默认 bridge.toml 或 dashscope)：dashscope=云端实时 WS；local=本地 SenseVoice 离线(CPU 无 key)")
    ap.add_argument("--asr-model", default=None,
                    help="本地 SenseVoice 模型路径(默认自动找 models/sensevoice 或 ~/.dsh/voice/sensevoice)")
    ap.add_argument("--realtime-model", default=None,
                    help="云端实时模型名(默认 bridge.toml 或 qwen-audio-3.0-realtime-plus)")
    ap.add_argument("--stt-model", default=None, help="云端转写模型名(默认 bridge.toml 或 fun-asr)")
    ap.add_argument("--asr-idle-reconnect", type=float, default=None,
                    help="实时 WS 空闲保活重建阈值秒(默认 bridge.toml 或 120)：服务端 180s 无响应会关会话，"
                         "空闲到此阈值主动重建；0=仅断线时自动重连")
    ap.add_argument("--planner-model", default=None,
                    help="规划模型名(默认 bridge.toml 或 qwen3.8-flash；接入新 AI 只改配置)")
    ap.add_argument("--planner-base-url", default=None,
                    help="规划模型 OpenAI 兼容网关(默认 bridge.toml 或 Token Plan 兼容模式)")
    ap.add_argument("--planner-key-env", default=None,
                    help="规划模型 API key 的环境变量名(默认 TOKEN_PLAN_API_KEY)")
    ap.add_argument("--harness", choices=("on", "off"), default=None,
                    help="Harness 编排打点(默认 bridge.toml 或 on)：每轮 [编排] + 会话 [编排汇总] + JSONL trace；off 关闭")
    ap.add_argument("--announce", choices=announce_names(), default=None,
                    help="播报出口(默认 bridge.toml 或 console)：console=打印 [播报]；tts=真说出口+打印；off=静默")
    ap.add_argument("--tts-provider", choices=tts_provider_names(), default=None,
                    help="TTS 提供方(默认 bridge.toml 或 auto)：auto=edge 在线→sapi 离线降级；edge=在线神经语音；sapi=Windows 离线语音")
    ap.add_argument("--tts-voice", default=None,
                    help="TTS 音色(默认按提供方：edge=晓晓 zh-CN-XiaoxiaoNeural；sapi=慧慧 Huihui)。"
                         "可写中文名 云希/晓晓/云扬/小蓓 等或完整 id；"
                         "全部音色：python tts_providers.py --list-voices；试听：python voice_audition.py")
    ap.add_argument("--tts-rate", default=None,
                    help="TTS 语速(如 +10%% / -5%%，默认 0%%)")
    ap.add_argument("--tts-stream", choices=("on", "off"), default=None,
                    help="流式播报(默认 bridge.toml 或 on)：长文本按句切分，首句合成完立刻开播、边播边合成下一句；"
                         "off=整段合成后一次播放")
    ap.add_argument("--tts-interrupt", choices=("on", "off"), default=None,
                    help="播报热停(默认 bridge.toml 或 on)：播报时喊「停/别说了/闭嘴」立刻掐掉播报；off 关闭")
    ap.add_argument("--barge-in", choices=("on", "off"), default=None,
                    help="播报中抢话(默认 bridge.toml 或 on)：TTS 播报时说出新指令→打断播报并执行；off 只保留热停")
    ap.add_argument("--mouth", choices=("auto", "on", "off"), default=None,
                    help="嘴巴生成侧流式(默认 bridge.toml 或 auto)：auto=非快路径任务结果由 LLM 流式生成"
                         "口语回应再播报(token 一到即分句合成)；on=所有任务结果；off=固定文案")
    ap.add_argument("--eyes", choices=("on", "off"), default=None,
                    help="眼睛(默认 bridge.toml 或 off)：on 时句首说「看看我/看看屏幕/用眼睛看一下」→ 抓一帧摄像头(+屏幕)视觉问答并播报")
    ap.add_argument("--eyes-camera", type=int, default=None, help="摄像头设备号(默认 bridge.toml 或 0)")
    ap.add_argument("--watch", choices=("on", "off"), default=None,
                    help="眼睛二期·持续在场监测(默认 bridge.toml 或 off)：on 时后台每 N 秒本地人脸检测判主人在/离开"
                         "（不联网不落盘），状态变化 + 最近一次观察摘要注入 planner")
    ap.add_argument("--watch-interval", type=float, default=None, help="在场监测采样间隔秒(默认 bridge.toml 或 2.0)")
    ap.add_argument("--watch-leave-sec", type=float, default=None,
                    help="连续多久没检出人脸判「离开」(默认 bridge.toml 或 12s)")
    ap.add_argument("--watch-arrive-frames", type=int, default=None,
                    help="连续几帧检出人脸判「在场」(默认 bridge.toml 或 2，防单帧误检)")
    ap.add_argument("--eyes-context", choices=("auto", "on", "off"), default=None,
                    help="环境画面注入(默认 bridge.toml 或 auto)：把 [当前环境]（在场状态+最近一次视觉观察摘要）"
                         "附在任务前给 planner；auto=eyes 或 watch 开时注入")
    ap.add_argument("--greet", choices=("on", "off"), default=None,
                    help="主人回来主动问候(默认 bridge.toml 或 off)：watch on + 已注册人脸时，"
                         "认出主人回到电脑前 → 播报「欢迎回来」+时段+当前时间（10s 去抖；陌生人/陌生人在场不问候）")
    ap.add_argument("--lock-on-away", type=float, default=None, metavar="SEC",
                    help="离开自动锁屏(默认 bridge.toml 或 0=关)：watch on 且连续离开超过 SEC 秒 → "
                         "调 Windows LockWorkStation 锁屏；期间主人回来即取消")
    ap.add_argument("--face-threshold", type=float, default=None,
                    help="人脸识别余弦阈值(默认 bridge.toml 或 0.32；≥阈值=主人，否则陌生人)")
    ap.add_argument("--mailbox", choices=("on", "off"), default=None,
                    help="指令邮箱(默认 bridge.toml 或 on)：任务执行中听到的话排队、完成后接着执行；"
                         "含改口词→中止当前任务改做新话；说「停」清空队列；off=旧行为（执行中听到的话丢弃）")
    ap.add_argument("--mailbox-max", type=int, default=None,
                    help="邮箱容量上限条数(默认 bridge.toml 或 5，范围 1~20)")
    ap.add_argument("--fast-cmd", choices=("on", "off"), default=None,
                    help="短指令快路径(默认 bridge.toml 或 on)：开/关应用、音量/静音、锁屏、显示桌面、截图"
                         "5 类短命令本地模板命中就直接执行(不调 planner/不起 freefall 子进程)；"
                         "其余/失败/复杂句照旧回退 planner；off=全部走原执行器")
    ap.add_argument("--mem-distill", choices=("on", "off"), default=None,
                    help="记忆写入蒸馏(默认 bridge.toml 或 on)：任务完成只进本地队列，满批/会话结束由 LLM "
                         "蒸馏出稳定偏好(L1)/场景技能(L2)+1条L3摘要才写长期库；off=不落长期库")
    ap.add_argument("--distill-batch", type=int, default=None,
                    help="蒸馏队列多少条触发一次批量蒸馏(默认 bridge.toml 或 8)")
    ap.add_argument("--distill-queue", default=None,
                    help="蒸馏队列 JSONL 路径(默认 ~/.freefall-bridge/distill_queue.jsonl)")
    ap.add_argument("--shell", choices=("on", "off"), default=None,
                    help="常驻桌面壳(默认 bridge.toml 或 off)：on=托盘图标(pystray 可选)+全局 Stop 热键"
                         "+置顶半透明状态浮层（显示 状态+当前任务，点 Stop 即停）；off=纯控制台（零改动）")
    ap.add_argument("--stop-hotkey", default=None,
                    help="桌面壳全局 Stop 热键(默认 bridge.toml 或 ctrl+alt+space)：如 ctrl+alt+space / ctrl+shift+s")
    ap.add_argument("--confirm", choices=("on", "off"), default=None,
                    help="敏感操作确认闸(默认 bridge.toml 或 off)：on=删文件/发送/支付/关机等敏感操作执行前暂停，"
                         "播报确认句等主人说「确认/取消」，超时自动取消；off=旧行为不打扰")
    ap.add_argument("--confirm-timeout", type=float, default=None,
                    help="确认闸等待秒数(默认 bridge.toml 或 8.0)：超时无回应自动取消")
    ap.add_argument("--confirm-keywords", default=None,
                    help="额外敏感词(逗号分隔，追加到内置表；如 爆破,抹掉)")
    ap.add_argument("--confirm-words", default=None,
                    help="确认词表覆盖(逗号分隔，默认 确认/确定/继续/好的/可以/执行/同意…；拒绝词另见 toml)")
    ap.add_argument("--trace-file", default=None,
                    help="编排 trace JSONL 路径(默认：开日志时写 <log-dir>/traces.jsonl；--no-log 则不写)")
    ap.add_argument("--no-log", action="store_true", help="关闭会话日志落盘")
    ap.add_argument("--log-dir", default=os.path.join(HERE, "logs"), help="会话日志目录(默认 ./logs)")
    args = ap.parse_args()
    cfg, cfg_path = load_bridge_config()
    if getattr(args, "list_engines", False):
        print("[发动机] 可用档位（自检）：", flush=True)
        print(engine_report(cfg, args), flush=True)
        sys.exit(0)
    eff = apply_settings(args, cfg)
    if args.executor not in EXECUTORS:
        print(f"错误: 未知执行器 '{args.executor}'（可用: {', '.join(executors_available())}）"); sys.exit(1)
    if getattr(args, "engine", ""):
        print(f"[发动机] 档位={args.engine} 执行器={args.executor} 大脑={eff['planner_model']} "
              f"网关={eff['planner_base_url']}（可换: {', '.join(engine_names(cfg))}；--list-engines 自检）",
              flush=True)
    if not KEY and args.text is None and args.asr != "local":
        print("错误: TOKEN_PLAN_API_KEY 未设置（云端 ASR/规划需要；可用 --asr local 走本地识别）"); sys.exit(1)
    if not KEY and args.text is None and args.asr == "local" and args.executor == "freefall" \
            and not args.fake_busy:
        print("[提示] 未设 TOKEN_PLAN_API_KEY：本地 ASR 可用，但 freefall 规划执行需要 key", flush=True)
    log_path = None if args.no_log else setup_logging(args.log_dir)
    if log_path:
        ann_disp = args.announce + (
            f"(tts={eff['tts_provider']},stream={eff.get('tts_stream', 'on')})"
            if args.announce == "tts" else "")
        print(f"[日志] 本次会话全量落盘: {log_path}", flush=True)
        print(f"[配置] 来源={'bridge.toml' if cfg_path else '默认(无 bridge.toml)'} | "
              f"唤醒词={'/'.join(eff['wake']) or '关'}({eff['wake_src']}) "
              f"跟进={eff['followup_sec']:.0f}s 拼接={eff['wake_join_sec']:.0f}s "
              f"vad_thr={eff['vad_thr']} kws={eff['kws']} roi={eff['roi']} mem={eff['mem']} "
              f"smart_wait={eff.get('smart_wait', 'on')} shot={eff.get('max_edge', 1280)}x{eff.get('jpeg_quality', 70)} "
              f"privacy={eff.get('privacy', 'on')} "
              f"asr={eff['asr']} planner={eff['planner_model']} "
              f"workmem={eff['workmem']}({eff['workmem_turns']}轮/{eff['workmem_ttl']:.0f}s) "
              f"engine={eff.get('engine') or '-'} executor={eff['executor']} "
              f"pulse={eff['pulse_fps']:g}fps/阈值{eff['pulse_change_thr']:g}/{eff['pulse_max_turns']}轮 "
              f"fast_cmd={eff['fast_cmd']} mouth={eff['mouth']} vp={eff['vp']} harness={eff['harness']} announce={ann_disp} "
              f"eyes={eff['eyes']} watch={eff['watch']} ctx={eff['eyes_context']} "
              f"mailbox={eff['mailbox']}(max{eff['mailbox_max']}) "
              f"shell={eff.get('shell', 'off')}({eff.get('stop_hotkey', '-')}) "
              f"confirm={eff.get('confirm', 'off')}({eff.get('confirm_timeout', 8.0):g}s) "
              f"distill={eff['mem_distill']}({eff['distill_batch']}条/批) 停止词={eff['stop_words']}个", flush=True)
    try:
        asyncio.run(Bridge(args).run())
        print("[退出] 会话正常结束")
    except KeyboardInterrupt:
        print("\n已停止。")
    except Exception:
        traceback.print_exc()
        sys.exit(1)

if __name__ == "__main__":
    main()
