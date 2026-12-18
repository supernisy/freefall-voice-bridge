"""
direct voice control bridge — 对着麦克风说话，直接驱动 freefall 执行。
版本 0.1.0（见 CHANGELOG.md），规格基线见 openspec/specs/。

耳朵 = Token Plan 实时模型 qwen-audio-3.0-realtime-plus 的云端 ASR (fun-asr)
手   = freefall + qwen3.8-flash (视觉 + tool call)

车机式双层闸门（业界标准做法：唤醒词 + 跟进窗口）：
  - 平时只听不响应：必须喊唤醒词（默认「电脑」）才执行，旁边人说话直接丢弃
  - 唤醒/执行完任务后 90 秒内是跟进窗口，连续说话不用再喊唤醒词
  - 任务执行中喊「停止/算了/取消」立即刹车；其他话在执行中直接忽略

用法：
  python voice_bridge.py                    # 真麦克风，真执行 (--live)
  python voice_bridge.py --dry-run          # 只打印会做什么，不动鼠标
  python voice_bridge.py --wav x.wav        # 用 WAV 当麦克风 (测试)
  python voice_bridge.py --wake 小助手      # 自定义唤醒词
  python voice_bridge.py --wake ""          # 关闭唤醒门（全部响应，测试用）
"""
import argparse, asyncio, base64, json, os, re, subprocess, sys, wave, time
from collections import deque
import numpy as np
import websockets
import sounddevice as sd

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
WAKE_PREFIX_FILLERS = ("嘿", "喂", "你好", "哈喽", "hi", "hey")  # 唤醒词前的语气词

def _norm_for_wake(text):
    """去首尾空白和标点，供唤醒/停止匹配。"""
    return text.strip().strip(" ，,。.！!？?：:、~～").lower()

def gate(text, busy, last_end, wake, now=None):
    """决定一句话怎么处理。返回 (action, cleaned_text, reason)
    action: task=执行 / stop=刹车 / ignore=丢弃
    """
    text = text.strip()
    now = now if now is not None else time.time()
    if len(text) < 2:
        return ("ignore", "", "太短")
    # 停止词：精确匹配（可带唤醒词前缀），防止长句里带"停"字误触发
    norm = _norm_for_wake(text)
    bare = strip_wake(strip_wake_prefix(norm, wake), wake) if wake else norm
    if bare in STOP_WORDS:
        return ("stop", bare, "停止词")
    comp = re.sub(r"(.)\1+", r"\1", bare)  # 压缩连续重复字：「停停停」→「停」
    if comp in STOP_WORDS:
        return ("stop", comp, "停止词(重复)")
    if busy:
        return ("ignore", "", "任务执行中")
    if wake:
        # 唤醒门：唤醒词必须在句首（允许前面带"嘿/喂"等语气词；"小电脑帮我"里的"电脑"不算）
        wake_norm = strip_wake_prefix(norm, wake)
        if wake_norm.startswith(wake) and len(wake_norm) > len(wake):
            return ("task", strip_wake(bare, wake), "唤醒")
        if now - last_end <= FOLLOWUP_SEC:
            return ("task", text, f"跟进窗口({FOLLOWUP_SEC}s内)")
        return ("ignore", "", "未唤醒(需喊「%s」或%d秒内跟进)" % (wake, FOLLOWUP_SEC))
    return ("task", text, "唤醒门已关闭")

def strip_wake_prefix(text, wake):
    """去掉唤醒词前的语气词：「嘿电脑」→「电脑…」。唤醒词不在开头则原样返回。"""
    for f in WAKE_PREFIX_FILLERS:
        if text.startswith(f) and len(text) > len(f):
            text = text[len(f):].strip(" ，,。.！!？?：:、~～")
            break
    return text

def strip_wake(text, wake):
    """剥掉句首唤醒词和它后面的标点/空白：「电脑，打开计算器」→「打开计算器」"""
    low = text.lower()
    if low.startswith(wake) and len(low) > len(wake):
        text = text[len(wake):]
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
VAD_RELEASE = 0.6        # 连续静音这么久才停推（防词间停顿截断）
VAD_PREROLL = 0.3        # 触发前预推这么久的历史音频（防吞句首字）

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

class Bridge:
    def __init__(self, args):
        self.args = args
        self.q = asyncio.Queue()
        self.current = ""
        self.busy = False
        self.loop = None
        self.proc = None          # 当前执行的 freefall 子进程（停止词刹车用）
        self.last_end = time.time() - FOLLOWUP_SEC  # 启动后立即算跟进窗口，方便连续试
        self.t0 = None            # 当前任务开始时间
        self.pending_wake = None  # 唤醒词单独成句的挂起时刻（拼接窗口用）
        self.tainted = False      # 本句是否开始于任务执行期间（执行中听到的话不执行）
        # VAD 状态
        self.speaking = False
        self.last_loud = 0.0
        self.preroll = deque()    # 触发前预推缓冲
        self.preroll_frames = 0
        self.pushed_sec = 0.0     # 统计：实际推上云的音频秒数
        self.skipped_sec = 0.0    # 统计：本地拦截未推的秒数

    def mic_cb(self, indata, frames, t, status):
        """本地能量 VAD：静音不推帧（省 token），检测到说话才推（带预滚防吞字）。
        执行中也生效——停止词依然听得见。--no-vad 时退回全推。"""
        mono = indata.reshape(-1)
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
            if rms >= VAD_THR:
                self.last_loud = now
            elif now - self.last_loud > VAD_RELEASE:
                self.speaking = False
                self.preroll.clear()
                print(f"  [VAD] 静音停推（本次推 {self.pushed_sec:.1f}s / 本地拦截 {self.skipped_sec:.1f}s）", flush=True)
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
                print(f"  [VAD] 检测到说话 → 开始推送（此前本地拦截 {self.skipped_sec:.1f}s）", flush=True)
                for pre in self.preroll:
                    self.loop.call_soon_threadsafe(self.q.put_nowait, pre)
                    self.pushed_sec += len(pre) / 2 / SR
                self.preroll.clear()
                self.preroll_frames = 0
                self.loop.call_soon_threadsafe(self.q.put_nowait, pcm)
                self.pushed_sec += frames / SR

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
            if any(k in clean for k in ("task:", "cmd ", "result:", "turn ", "error", "Error")):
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

    async def _run_task(self, cleaned, src=""):
        """执行一个已过闸门的任务（召回记忆 → 执行 → 落档）。"""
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

    async def on_sentence(self, text, src=""):
        wake = self.args.wake
        norm = _norm_for_wake(text)
        tag = f" | {src}" if src else ""
        # 唤醒词单独成句（「电脑」后停顿）：不当无效句丢弃，挂起等下一句拼接
        if wake and not self.busy and strip_wake_prefix(norm, wake) == wake:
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
        if action == "ignore":
            return  # 快速丢弃，不消耗任何模型调用
        if action == "stop":
            await self.stop_task(cleaned)
            return
        await self._run_task(cleaned, src)

    async def run(self):
        self.loop = asyncio.get_running_loop()
        # LMR 记忆服务：默认关闭；--mem 显式开启时才拉起
        mem_online = mem_serve_ensure() if self.args.mem else False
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
            wake = self.args.wake or '(关闭)'
            print(f"[实时语音已连接] model={MODEL} asr=fun-asr(cloud) mode={mode}", flush=True)
            print(f"[唤醒门] 喊「{wake}」或任务后{FOLLOWUP_SEC}秒内跟进；执行中喊「停止」刹车", flush=True)
            if not self.args.mem:
                print("[记忆] 已关闭（默认；--mem 开启 LMR 本地记忆）", flush=True)
            elif mem_online:
                print(f"[记忆] LMR 语义召回在线(端口{MEM_PORT})，命中自动注入，任务完自动落档", flush=True)
            else:
                print(f"[记忆] LMR 服务拉起中，约8秒后语义召回就绪；期间用关键词兜底", flush=True)

            stream = None
            pump_task = None
            if self.args.wav:
                pcm = wav_pcm(self.args.wav)
                print(f"[WAV] {len(pcm)/32000:.1f}s", flush=True)
                for i in range(0, len(pcm), CHUNK):
                    await ws.send(json.dumps({
                        "type": "input_audio_buffer.append",
                        "audio": base64.b64encode(pcm[i:i+CHUNK]).decode(),
                    }))
                    await asyncio.sleep(CHUNK / SR)
                await ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
                deadline = time.time() + 30
            else:
                print("[麦克风已开] 说话即可；Ctrl+C 退出。", flush=True)
                stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32", callback=self.mic_cb)
                stream.start()
                pump_task = asyncio.create_task(self.pump(ws))
                deadline = None

            # 触发状态机：delta 的 stash 是累积全量文本（completed 事件不可靠，实测有时不来）
            # 规则：delta 流静默 QUIET_SEC 秒 → 视为整句完成并触发；completed 到达则立即触发（抢先）
            QUIET_SEC = 1.2
            current = ""          # 累积转写
            fired = False         # 本句已触发过
            stop_pending = False  # 等待静默判定
            last_delta_t = 0.0

            async def fire(text, src):
                nonlocal current, fired, stop_pending
                fired = True
                stop_pending = False
                current = ""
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
                    else:
                        print(f"  [过滤] 任务期间听到的话不执行: {text[:40]}", flush=True)
                    return
                await self.on_sentence(text, src)

            try:
                while True:
                    now = time.time()
                    rx = 0.3 if (not self.args.wav and stop_pending) else (max(0.1, deadline - now) if deadline else None)
                    try:
                        ev = json.loads(await asyncio.wait_for(ws.recv(), timeout=rx))
                    except asyncio.TimeoutError:
                        if self.args.wav:
                            # 退出前先做静默判定：有累积转写且已静默 → 触发
                            if current.strip() and not fired and time.time() - last_delta_t > QUIET_SEC:
                                print(flush=True)
                                await fire(current, "静默")
                            break
                        # 麦克风模式：说完后 delta 静默超阈值 → 用累积文本触发（completed 不来的兜底）
                        if stop_pending and not fired and current.strip() and now - last_delta_t > QUIET_SEC:
                            await fire(current, "静默")
                        continue
                    t = ev.get("type", "")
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
                            current = d
                            last_delta_t = time.time()
                            print(f"\r  [听…] {d[-60:]}", end="", flush=True)  # 实时滚字
                    elif "input_audio_transcription.completed" in t:
                        d = ev.get("transcript") or ev.get("text") or ""
                        if d and not fired:
                            print(flush=True)
                            await fire(d, "completed")
                    elif t == "input_audio_buffer.speech_started" and not self.args.wav:
                        fired = False; current = ""; stop_pending = False  # 新句开始，重置
                        self.tainted = self.busy  # 句子开始于任务执行期间 → 打污染标
                    elif t == "input_audio_buffer.speech_stopped" and not self.args.wav:
                        stop_pending = True  # VAD 判定说完，进入静默判定
                    if self.args.wav and not fired and current.strip() and time.time() - last_delta_t > QUIET_SEC:
                        print(flush=True)
                        await fire(current, "静默")
            finally:
                if pump_task:
                    pump_task.cancel()
                if stream:
                    stream.stop(); stream.close()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只演示不真点")
    ap.add_argument("--wav", help="用 WAV 文件代替麦克风(测试)")
    ap.add_argument("--wake", default="电脑", help="唤醒词(默认:电脑；传空字符串关闭唤醒门)")
    ap.add_argument("--no-vad", action="store_true", help="关闭本地静音拦截(全部帧上云，调试用)")
    ap.add_argument("--vad-thr", type=float, default=0.010, help="静音阈值RMS(默认0.010)")
    ap.add_argument("--mem", action="store_true", help="开启 LMR 记忆(召回+落档)；默认关闭，稳定后再开放")
    args = ap.parse_args()
    global VAD_THR
    VAD_THR = args.vad_thr
    if not KEY:
        print("错误: TOKEN_PLAN_API_KEY 未设置"); sys.exit(1)
    try:
        asyncio.run(Bridge(args).run())
    except KeyboardInterrupt:
        print("\n已停止。")

if __name__ == "__main__":
    main()
