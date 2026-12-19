"""
direct voice control bridge — 对着麦克风说话，直接驱动 freefall 执行。
版本 0.5.0（见 CHANGELOG.md），规格基线见 openspec/specs/。

耳朵 = Token Plan 实时模型 qwen-audio-3.0-realtime-plus 的云端 ASR (fun-asr)
手   = freefall + qwen3.8-flash (视觉 + tool call)

车机式双层闸门（业界标准做法：唤醒词 + 跟进窗口）：
  - 平时只听不响应：必须喊唤醒词（默认「电脑」）才执行，旁边人说话直接丢弃
  - 唤醒/执行完任务后 25 秒内是跟进窗口，连续说话不用再喊唤醒词
  - 停止词即时刹车两层判定（业界车载分层架构）：
      层1 正则快路：执行中 delta 流检出句首「停/停止/stop」→ 400ms 缓冲，静默即刹(<1s)
      层2 语义慢路：含停字的歧义句 → flash 结构化判定 {STOP|CONTINUE}，停顿停字不抢刹
  - `--no-stop-instant` 退回纯句末判定
  - 本地 KWS 唤醒门（add-local-kws-wake）：唤醒词在本地音频层检测（sherpa-onnx），
      未命中音频不出本地（--kws off 退回纯文本唤醒门；模型缺失自动降级）

用法：
  python voice_bridge.py                    # 真麦克风，真执行 (--live)
  python voice_bridge.py --dry-run          # 只打印会做什么，不动鼠标
  python voice_bridge.py --wav x.wav        # 用 WAV 当麦克风 (测试)
  python voice_bridge.py --wake 小助手      # 自定义唤醒词
  python voice_bridge.py --wake ""          # 关闭唤醒门（全部响应，测试用）
  python voice_bridge.py --fake-busy 8      # 假任务占位测试（离线验证刹车链路）
"""
import argparse, asyncio, base64, glob, json, os, re, subprocess, sys, traceback, urllib.request, wave, time
from collections import deque
import numpy as np
import websockets
import sounddevice as sd
from vp_gate import load_profile, check as vp_check  # 声纹门（resemblyzer 懒加载，不拖启动）

HERE = os.path.dirname(os.path.abspath(__file__))
FREEFFALL_DIR = os.path.join(HERE, "src-freefall")
FREEFFALL_PY = os.path.join(FREEFFALL_DIR, ".venv", "Scripts", "python.exe")

KEY = os.environ.get("TOKEN_PLAN_API_KEY", "")
MODEL = "qwen-audio-3.0-realtime-plus"
URL = f"wss://token-plan.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime?model={MODEL}"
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
SEM_URL = "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/chat/completions"
SEM_MODEL = "qwen3.8-flash"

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
                                          "Authorization": "Bearer " + KEY})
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

# ---- LMR 记忆接入（letme-remember，本地语义记忆库：执行前召回、执行后落档）----
MEM_PY = "C:/letme-remember/mem.py"
MEM_DATA = "C:\\Users\\super\\.letme-remember\\data"
MEM_SERVE_PY = "C:\\Users\\super\\.workbuddy\\binaries\\python\\envs\\default\\Scripts\\python.exe"
MEM_SERVE_LOG = os.path.expanduser("~/.workbuddy/hooks/lmr_serve.log")
MEM_PORT = 7867
MEM_LIMIT = 3      # 每次任务召回条数（进 planner prompt，条数克制省 token）
MEM_BUDGET = 1024  # 注入记忆字节预算硬上限

def _mem_port_up():
    import socket
    s = socket.socket()
    s.settimeout(0.5)
    try:
        s.connect(("127.0.0.1", MEM_PORT))
        return True
    except OSError:
        return False
    finally:
        s.close()

def mem_serve_ensure():
    """LMR 常驻召回服务不在线就后台拉起（向量模型加载约 8s，加载完自动可用）。"""
    if _mem_port_up() or not os.path.isfile(MEM_PY):
        return _mem_port_up()
    try:
        logf = open(MEM_SERVE_LOG, "a", encoding="utf-8")
        subprocess.Popen([MEM_SERVE_PY, MEM_PY, "serve", "--data-dir", MEM_DATA],
                         stdout=logf, stderr=logf,
                         creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    except Exception:
        pass
    return False  # 刚拉起还没就绪，本轮召回自动走关键词兜底

def mem_recall(query, limit=MEM_LIMIT, budget=MEM_BUDGET):
    """执行前召回相关记忆。优先 7867 常驻服务（语义，毫秒级），失败降级
    mem.py inject 纯关键词（零依赖毫秒级）。返回 (注入文本, 来源)。"""
    if os.path.isfile(MEM_PY) and _mem_port_up():
        import socket, time as _t
        s = socket.socket()
        s.settimeout(1.5)  # 冷启动首查询可能 >0.5s，放宽防误降级
        try:
            s.connect(("127.0.0.1", MEM_PORT))
            s.sendall((json.dumps({"op": "recall", "query": query, "limit": limit}) + "\n").encode("utf-8"))
            raw = b""
            deadline = _t.monotonic() + 3.0
            while b"\n" not in raw and _t.monotonic() < deadline:
                chunk = s.recv(4096)
                if not chunk:
                    break
                raw += chunk
            resp = json.loads(raw.decode("utf-8", "ignore"))
            if resp.get("ok"):
                lines, total = [], 0
                for it in sorted(resp.get("results", []),
                                 key=lambda x: float(x.get("boost") or x.get("score") or 1.0),
                                 reverse=True):
                    ab = (it.get("abstract") or "").strip()
                    if not ab:
                        continue
                    b = len(ab.encode("utf-8")) + 2
                    if total + b > budget:
                        break
                    lines.append("- " + ab)
                    total += b
                if lines:
                    return ("\n".join(lines), "语义")
                return ("", "语义")
        except Exception:
            pass  # 服务异常 → 关键词兜底
    # 兜底：本地纯关键词召回（零模型零网络）
    if os.path.isfile(MEM_PY):
        try:
            env = dict(os.environ)
            env["LMR_DISABLE_EMBEDDING"] = "1"
            r = subprocess.run([sys.executable, MEM_PY, "inject", "--data-dir", MEM_DATA,
                                "--query", query, "--limit", str(limit)],
                               capture_output=True, text=True, encoding="utf-8",
                               env=env, timeout=2.0)
            txt = (r.stdout or "").strip()
            if txt:
                if len(txt.encode("utf-8")) > budget:
                    txt = txt.encode("utf-8")[:budget].decode("utf-8", "ignore")
                return (txt, "关键词")
        except Exception:
            pass
    return ("", "无")

def mem_record(task, ok, seconds):
    """任务完成后落一条 episodic 候选记忆（author=voice-bridge，后续可在 LMR 蒸馏/清理）。
    注意：LMR 拒收 []{} 富格式字符，文本一律用中文标点。"""
    if not os.path.isfile(MEM_PY):
        return False
    stamp = time.strftime("%m月%d日 %H:%M")
    res = "成功" if ok else "失败"
    try:
        r = subprocess.run([sys.executable, MEM_PY, "record", "--data-dir", MEM_DATA,
                            "--type", "episodic", "--name", "voicebridge-%d" % int(time.time()),
                            "--abstract", "%s 语音任务「%s」%s" % (stamp, task[:40], res),
                            "--conclusion", "语音指令「%s」执行%s，耗时 %.0f 秒" % (task, res, seconds),
                            "--reason", "voice-bridge 自动落档：任务执行结果，供后续召回与蒸馏",
                            "--author", "voice-bridge"],
                           capture_output=True, text=True, encoding="utf-8", timeout=15)
        if r.returncode != 0:
            print(f"  [记忆] 落档被拒: {(r.stderr or '').strip()[:120]}", flush=True)
            return False
        return True
    except Exception:
        return False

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
        self.last_end = self.started_at - FOLLOWUP_SEC  # 启动后立即算跟进窗口，方便连续试
        self.t0 = None            # 当前任务开始时间
        self.pending_wake = None  # 唤醒词单独成句的挂起时刻（拼接窗口用）
        self.tainted = False      # 本句是否开始于任务执行期间（执行中听到的话不执行）
        # 即时刹车统计（层1/层2）
        self.stat = {"instant_cand": 0, "instant_brake": 0, "sem_calls": 0, "sem_stop": 0}
        # 声纹门（提案 add-voiceprint-gate）：说话期间旁路累积整段，fire 前判说话人
        self.cur_utt = []          # float32 帧累积（封顶 10s）
        self.cur_utt_ready = False
        self.vp_prof = None        # 声纹档案（run 时懒加载）
        self.vp_stat = {"checked": 0, "blocked": 0}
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
        utt.append(mono)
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
            if sum(len(x) for x in self.cur_utt) < SR * 10:
                self.cur_utt.append(mono)
            if rms >= VAD_THR:
                self.last_loud = now
            elif now - self.last_loud > VAD_RELEASE:
                self.speaking = False
                self.preroll.clear()
                self.cur_utt_ready = len(self.cur_utt) >= int(SR * 0.5)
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
                self.cur_utt = [mono]      # 新句开始，声纹旁路重置
                self.cur_utt_ready = False
                print(f"  [VAD] 检测到说话 → 开始推送（此前本地拦截 {self.skipped_sec:.1f}s）", flush=True)
                for pre in self.preroll:
                    self.loop.call_soon_threadsafe(self.q.put_nowait, pre)
                    self.pushed_sec += len(pre) / 2 / SR
                self.preroll.clear()
                self.preroll_frames = 0
                self.loop.call_soon_threadsafe(self.q.put_nowait, pcm)
                self.pushed_sec += frames / SR

    async def _feed_wavs(self, ws, files):
        """分文件接力喂入：第 i 段喂完 commit 后，若还有下一段则等 busy 置位（上一段
        已触发任务）再喂下一段。结束后标记 _wav_done_t 供主循环静默收尾退出。"""
        try:
            for i, f in enumerate(files):
                pcm = wav_pcm(f)
                print(f"[WAV{i+1}] {os.path.basename(f)} {len(pcm)/32000:.1f}s", flush=True)
                for j in range(0, len(pcm), CHUNK):
                    await ws.send(json.dumps({
                        "type": "input_audio_buffer.append",
                        "audio": base64.b64encode(pcm[j:j+CHUNK]).decode(),
                    }))
                    await asyncio.sleep(CHUNK / SR)
                await ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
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

    async def pump(self, ws):
        while True:
            pcm = await self.q.get()
            for i in range(0, len(pcm), CHUNK):
                await ws.send(json.dumps({
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(pcm[i:i+CHUNK]).decode(),
                }))

    def execute(self, text):
        """流式执行：逐行打印，用户能实时看到每一轮进度。"""
        env = os.environ.copy()
        env["OPENAI_COMPATIBLE_API_KEY"] = KEY
        env["FREEFALL_OPENAI_COMPATIBLE_BASE_URL"] = "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
        env["PYTHONUNBUFFERED"] = "1"
        # ROI 裁剪补丁：PYTHONPATH 注入 roi_hook/sitecustomize.py（不改上游源码），FREEFALL_ROI=on|off
        hook = os.path.join(HERE, "roi_hook")
        prev_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = hook + (os.pathsep + prev_pp if prev_pp else "")
        env["FREEFALL_ROI"] = self.args.roi
        cmd = [FREEFFALL_PY, "-m", "freefall", "run",
               "--provider", "openai-compatible:qwen3.8-flash",
               "--decider", "local", "--text", text, "--max-turns", "8"]
        # --max-turns 8：多步长任务（Steam 级）3 轮会被腰斩；planner 判 done 会提前退出，简单任务不受影响
        # --no-confirm: 关掉确认闸门，否则 press return / 输入类操作会被拦导致卡住(实测 "press denied")
        cmd += ["--dry-run", "--no-tap"] if self.args.dry_run else ["--live", "--yes-live", "--no-confirm"]
        print(f"  [执行中] 大脑=qwen3.8-flash 上限=8轮", flush=True)
        p = subprocess.Popen(cmd, cwd=FREEFFALL_DIR, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, bufsize=1)
        self.proc = p
        t0 = time.time()
        for line in p.stdout:
            clean = re.sub(r"\x1b\[[0-9;]*m", "", line.rstrip())
            # gate 行只在被拒时展示（allow 太刷屏），其余关键行实时滚动
            if "gate:" in clean and not any(k in clean for k in ("deny", "refus", "blocked")):
                continue
            if any(k in clean for k in ("task:", "cmd ", "result:", "turn ", "error", "Error", "ROI")):
                print("  " + clean[:175], flush=True)
        rc = p.wait(timeout=180)
        self.proc = None
        print(f"  [执行完] 退出码 {rc} | 耗时 {time.time()-t0:.1f}s", flush=True)
        return rc

    async def stop_task(self, reason):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            print(f"  [刹车] {reason} → 已终止当前任务", flush=True)
        else:
            print(f"  [提示] {reason}（当前没有任务在执行）", flush=True)

    async def _fake_busy(self, seconds):
        """测试模式：用真子进程（ping）假装任务执行中，供即时刹车离线端到端验证。"""
        print(f"  [执行中] 假任务占位 {seconds}s（--fake-busy 测试模式）", flush=True)
        p = subprocess.Popen(["ping", "-n", str(seconds + 1), "127.0.0.1"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.proc = p
        t0 = time.time()
        try:
            await asyncio.sleep(seconds)
            rc = 0
        finally:
            if p.poll() is None:
                p.kill()
            self.proc = None
        print(f"  [执行完] 假任务结束 | 耗时 {time.time()-t0:.1f}s", flush=True)
        return rc

    async def _run_task(self, cleaned, src=""):
        """执行一个已过闸门的任务（声纹门 → 召回记忆 → 执行 → 落档）。"""
        # 声纹门（提案 add-voiceprint-gate）：非主人语音丢弃，不执行。
        # 只在麦克风模式且已注册时生效；停止词路径不经过这里（执行中刹车不受限，安全侧取舍）。
        if self.args.vp and not self.args.wav and self.cur_utt_ready:
            audio = np.concatenate(self.cur_utt).reshape(-1)
            self.cur_utt_ready = False
            try:
                ok, sim, why = await asyncio.wait_for(
                    asyncio.to_thread(vp_check, audio, self.vp_prof), 10)
            except Exception as e:
                ok, sim, why = True, 0.0, f"判定异常放行({type(e).__name__})"
            self.vp_stat["checked"] += 1
            if not ok:
                self.vp_stat["blocked"] += 1
                print(f"  [声纹] 非主人声音(sim={sim:.3f}, {why}) → 丢弃", flush=True)
                return
            if sim > 0:
                print(f"  [声纹] 主人(sim={sim:.3f}, {why})", flush=True)
        print(f"[听懂] {cleaned}", flush=True)
        # 执行前召回相关记忆（LMR 本地语义库，失败静默降级，绝不卡主流程）
        task_text = cleaned
        if self.args.mem:
            mem_txt, mem_src = mem_recall(cleaned)
            if mem_txt:
                print(f"  [记忆] 命中 {len(mem_txt.splitlines())} 条({mem_src}):", flush=True)
                for ln in mem_txt.splitlines():
                    print(f"    {ln[:110]}", flush=True)
                task_text = f"[相关记忆]\n{mem_txt}\n\n[本次任务] {cleaned}"
            else:
                print(f"  [记忆] 无相关({mem_src})", flush=True)
        self.busy = True
        self.t0 = time.time()
        try:
            if self.args.fake_busy:
                rc = await self._fake_busy(self.args.fake_busy)
            else:
                rc = await asyncio.to_thread(self.execute, task_text)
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
            # 执行后自动落档一条 episodic 记忆（成功/失败都记，可后续蒸馏）
            if self.args.mem:
                if mem_record(cleaned, rc == 0, elapsed):
                    print("  [记忆] 已落档(episodic, author=voice-bridge)", flush=True)
            print("[继续听...]", flush=True)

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

    async def on_sentence(self, text, src=""):
        wake = _wake_list(self.args.wake)
        norm = _norm_for_wake(text)
        tag = f" | {src}" if src else ""
        # 唤醒词单独成句（「电脑」后停顿）：不当无效句丢弃，挂起等下一句拼接（词表任一词算）
        if wake and not self.busy and strip_wake_prefix(norm, wake) in wake:
            self.pending_wake = time.time()
            print(f"\n[唤醒] 收到唤醒词，{WAKE_JOIN_SEC} 秒内说的下一句直接执行（自动拼接）…", flush=True)
            return
        # 拼接窗口内：任何有效话直接当指令（不用再喊唤醒词）
        if (wake and not self.busy and self.pending_wake
                and time.time() - self.pending_wake <= WAKE_JOIN_SEC):
            self.pending_wake = None
            cleaned = strip_wake(norm, wake)
            if len(cleaned) < 2:
                print("  [提示] 拼接窗口内没听到有效指令", flush=True)
                return
            print(f"\n[原文] {text}  <唤醒拼接{tag}>", flush=True)
            await self._run_task(cleaned, src)
            return
        self.pending_wake = None  # 窗口过期或已有任务，恢复正常闸门
        action, cleaned, why = gate(text, self.busy, self.last_end, wake)
        print(f"\n[原文] {text}  <{why}{tag}>", flush=True)
        trig = _has_stop_trigger(norm)
        if action == "ignore":
            # busy 中含停字但非精确停止词 → 层2 语义判定（精确停止词已在 gate 里刹过）
            if self.busy and trig and self.args.stop_instant:
                if await self.layer2_judge(text):
                    await self.stop_task("层2判定 STOP")
                else:
                    print("  [层2] CONTINUE → 丢弃不执行", flush=True)
            return  # 其余快速丢弃，不消耗任何模型调用
        if action == "stop":
            await self.stop_task(cleaned)
            return
        # task：跟进窗口/无唤醒门模式下，含停字的句子先过层2，防「停下来看看菜单」被当任务执行
        if trig and self.args.stop_instant and not why.startswith("唤醒"):
            if await self.layer2_judge(text):
                await self.stop_task("层2判定 STOP")
                return
            print("  [层2] CONTINUE → 丢弃不执行", flush=True)
            return
        await self._run_task(cleaned, src)

    async def run(self):
        self.loop = asyncio.get_running_loop()
        # 声纹档案懒加载：--no-vp 或未注册时自动跳过
        if self.args.vp:
            self.vp_prof = load_profile()
            if self.vp_prof is None:
                print("[声纹] 未注册（python vp_gate.py enroll 注册后自动生效）", flush=True)
            else:
                if self.args.vp_thr:
                    self.vp_prof["threshold"] = self.args.vp_thr
                print(f"[声纹] 门已开 阈值={self.vp_prof['threshold']:.2f} "
                      f"(注册于 {self.vp_prof.get('enrolled_at')}; --no-vp 关闭)", flush=True)
        # LMR 记忆服务：默认关闭；--mem 显式开启时才拉起
        mem_online = mem_serve_ensure() if self.args.mem else False
        # 本地 KWS 唤醒门（add-local-kws-wake）：唤醒词音频本地检测命中才推流上云
        wakes0 = _wake_list(self.args.wake)
        self.kws_active = False
        self.kws = None
        if self.args.kws != "off" and wakes0 and (not self.args.wav or self.args.wav_mic):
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
        async with websockets.connect(
            URL, additional_headers={"Authorization": f"Bearer {KEY}"},
            open_timeout=15, ping_interval=None, max_size=2**22,
        ) as ws:
            await ws.send(json.dumps({
                "type": "session.update",
                "session": {
                    "modalities": ["text"],
                    "input_audio_format": "pcm16",
                    "input_audio_transcription": {"model": "fun-asr"},
                    "turn_detection": {"type": "server_vad", "silence_duration_ms": 700},
                    "instructions": "Transcribe what the user says faithfully in its original language.",
                },
            }))
            first = json.loads(await asyncio.wait_for(ws.recv(), 10))
            mode = 'DRY' if self.args.dry_run else 'LIVE'
            wakes = _wake_list(self.args.wake)
            wake_disp = "、".join(wakes) or '(关闭)'
            print(f"[实时语音已连接] model={MODEL} asr=fun-asr(cloud) mode={mode}", flush=True)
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
            if not self.args.stop_instant:
                print("[刹车] 即时刹车已关闭(--no-stop-instant)，退回句末判定", flush=True)
            if not self.args.mem:
                print("[记忆] 已关闭（默认；--mem 开启 LMR 本地记忆）", flush=True)
            elif mem_online:
                print(f"[记忆] LMR 语义召回在线(端口{MEM_PORT})，命中自动注入，任务完自动落档", flush=True)
            else:
                print(f"[记忆] LMR 服务拉起中，约8秒后语义召回就绪；期间用关键词兜底", flush=True)

            stream = None
            pump_task = None
            feeder_task = None
            if self.args.wav:
                # 分段接力喂入：--wav 先喂并等它触发任务(busy)，再喂 --wav2 —— 才能离线
                # 复现「执行中说话」的场景（一次性喂入时事件全在 busy 置位前涌到，测不了快路）
                files = [self.args.wav] + ([self.args.wav2] if self.args.wav2 else [])
                if self.args.wav_mic:
                    pump_task = asyncio.create_task(self.pump(ws))
                    feeder_task = asyncio.create_task(self._feed_wav_mic(files))
                else:
                    feeder_task = asyncio.create_task(self._feed_wavs(ws, files))
                deadline = None
            else:
                print("[麦克风已开] 说话即可；Ctrl+C 退出。", flush=True)
                stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32", callback=self.mic_cb)
                stream.start()
                pump_task = asyncio.create_task(self.pump(ws))
                deadline = None

            # 触发状态机：delta 的 stash 是累积全量文本（completed 事件不可靠，实测有时不来）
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

            def spawn_fire(text, src):
                """fire 必须后台化：任务执行 8s 期间 recv 循环若内联 await fire 会被堵死，
                delta 全部迟到，层1 快路永远看不到执行中的语音（离线测试实证）。"""
                nonlocal fired, stop_pending, current, fire_tasks, fired_src, last_fired_text
                fired = True
                fired_src = src
                last_fired_text = text
                stop_pending = False
                current = ""
                t = asyncio.create_task(fire(text, src))
                fire_tasks.append(t)

            async def fire(text, src):
                try:
                    # 执行中/收尾期开始的句子：转写完成事件往往拖到任务结束后才到，
                    # 不过滤会被跟进窗口放行成新任务（实测「等人要赔偿」事故）。
                    # 停止词例外——执行中喊停必须放行刹车。
                    if self.tainted:
                        self.tainted = False  # 单句判定完即复位
                        bare = strip_wake(strip_wake_prefix(_norm_for_wake(text), self.args.wake),
                                          self.args.wake) if self.args.wake else _norm_for_wake(text)
                        comp = re.sub(r"(.)\1+", r"\1", bare)
                        if bare in STOP_WORDS or comp in STOP_WORDS:
                            await self.on_sentence(text, src)  # 停止词放行
                        elif self.args.stop_instant and _has_stop_trigger(bare):
                            await self.on_sentence(text, src)  # 含停字 → 层2 语义判定
                        else:
                            print(f"  [过滤] 任务期间听到的话不执行: {text[:40]}", flush=True)
                        return
                    await self.on_sentence(text, src)
                except Exception as e:
                    print(f"  [fire异常] {type(e).__name__}: {e}", flush=True)

            try:
                while True:
                    now = time.time()
                    # rx：层1 缓冲期短轮询 0.05s；wav 模式 0.3s 轮询（静默判定/收尾检查）；
                    # 麦克风模式 stop_pending 时 0.3s，其余阻塞等事件
                    rx = 0.05 if instant_t else (0.3 if (self.args.wav or (not self.args.wav and stop_pending)) else (max(0.1, deadline - now) if deadline else None))
                    try:
                        ev = json.loads(await asyncio.wait_for(ws.recv(), timeout=rx))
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
                    last_event_t = time.time()
                    # 收尾退出放主循环体：服务端可能持续发非转写事件，TimeoutError 永不来，
                    # 只靠超时分支 break 会挂死（离线 runner 150s 超时实证）
                    if self.args.wav and self._wav_done_t and not instant_t \
                            and time.time() - self._wav_done_t > 12:
                        break
                    t = ev.get("type", "")
                    if os.environ.get("BRIDGE_TRACE"):
                        print(f"  [ev {time.time():.2f}] {t.split('.')[-1]} {json.dumps(ev, ensure_ascii=False)[:110]}", flush=True)
                    if "input_audio_transcription.delta" in t:
                        # DashScope 实测：text=已稳定前缀，stash=最新增量段，两者拼接才是全句
                        # （短句时 stash 自己就是累积全量；completed 事件到达时以它的整句为准）
                        d_text = ev.get("text") or ""
                        d_stash = ev.get("stash") or ""
                        if d_text and d_stash and d_text not in d_stash:
                            d = d_text + d_stash
                        else:
                            d = d_stash or d_text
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
                    elif "input_audio_transcription.completed" in t:
                        d = ev.get("transcript") or ev.get("text") or ""
                        after_completed = True  # 之后的新 delta 属于下一句
                        if d and not fired:
                            print(flush=True)
                            spawn_fire(d, "completed")
                    elif t == "input_audio_buffer.speech_started":
                        fired = False; current = ""; stop_pending = False  # 新句开始，重置
                        after_completed = False
                        instant_t = None
                        self.tainted = self.busy  # 句子开始于任务执行期间 → 打污染标
                    elif t == "input_audio_buffer.speech_stopped":
                        stop_pending = True  # 服务端 VAD 判定说完，进入静默判定（层1 真刹也等这个）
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
                if stream:
                    stream.stop(); stream.close()
                s = self.stat
                if s["instant_cand"] or s["sem_calls"]:
                    print(f"[刹车统计] 快路候选 {s['instant_cand']} 次 → 真刹 {s['instant_brake']} 次 | "
                          f"层2语义 {s['sem_calls']} 次 → STOP {s['sem_stop']} 次", flush=True)
                v = self.vp_stat
                if v["checked"]:
                    print(f"[声纹统计] 判定 {v['checked']} 次 → 拦截 {v['blocked']} 次", flush=True)
                k = self.kws_stat
                if self.kws_active:
                    print(f"[KWS统计] 本地命中 {k['detected']} 次 → 开推 {k['flushed']} 次 | "
                          f"本地拦截未上云 {k['blocked_sec']:.1f}s（VAD 拦截另计 {self.skipped_sec:.1f}s）", flush=True)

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

def apply_settings(args, cfg):
    """合并优先级：命令行显式参数 > bridge.toml > 内置默认；写回 args 并设置模块级闸门参数。
    返回生效摘要（log/banner 用）。"""
    global FOLLOWUP_SEC, WAKE_JOIN_SEC, STOP_WORDS, VAD_THR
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
    return {"wake": wakes, "wake_src": wake_src, "followup_sec": FOLLOWUP_SEC,
            "wake_join_sec": WAKE_JOIN_SEC, "vad_thr": VAD_THR, "stop_words": len(STOP_WORDS),
            "kws": args.kws, "kws_thr": args.kws_thr, "roi": args.roi}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只演示不真点")
    ap.add_argument("--wav", help="用 WAV 文件代替麦克风(测试)")
    ap.add_argument("--wake", default=None,
                    help="唤醒词：默认用 bridge.toml 或「电脑」；逗号分隔多词「电脑,小助手」；传空字符串关闭唤醒门")
    ap.add_argument("--followup-sec", type=float, default=None, help="跟进窗口秒数(默认 bridge.toml 或 25)")
    ap.add_argument("--wake-join-sec", type=float, default=None, help="唤醒词挂起拼接窗口秒数(默认 bridge.toml 或 10)")
    ap.add_argument("--stop-words", default=None, help="停止词表(逗号分隔，默认 bridge.toml 或内置)")
    ap.add_argument("--no-vad", action="store_true", help="关闭本地静音拦截(全部帧上云，调试用)")
    ap.add_argument("--vad-thr", type=float, default=None, help="静音阈值RMS(默认 bridge.toml 或 0.010)")
    ap.add_argument("--vp", action=argparse.BooleanOptionalAction, default=True,
                    help="声纹门(默认开；未注册自动跳过；--no-vp 关闭)")
    ap.add_argument("--vp-thr", type=float, default=None, help="声纹阈值覆盖(默认用注册时校准值)")
    ap.add_argument("--mem", action="store_true", help="开启 LMR 记忆(召回+落档)；默认关闭，稳定后再开放")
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
    ap.add_argument("--no-log", action="store_true", help="关闭会话日志落盘")
    ap.add_argument("--log-dir", default=os.path.join(HERE, "logs"), help="会话日志目录(默认 ./logs)")
    args = ap.parse_args()
    cfg, cfg_path = load_bridge_config()
    eff = apply_settings(args, cfg)
    if not KEY:
        print("错误: TOKEN_PLAN_API_KEY 未设置"); sys.exit(1)
    log_path = None if args.no_log else setup_logging(args.log_dir)
    if log_path:
        print(f"[日志] 本次会话全量落盘: {log_path}", flush=True)
        print(f"[配置] 来源={'bridge.toml' if cfg_path else '默认(无 bridge.toml)'} | "
              f"唤醒词={'/'.join(eff['wake']) or '关'}({eff['wake_src']}) "
              f"跟进={eff['followup_sec']:.0f}s 拼接={eff['wake_join_sec']:.0f}s "
              f"vad_thr={eff['vad_thr']} kws={eff['kws']} roi={eff['roi']} 停止词={eff['stop_words']}个", flush=True)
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
