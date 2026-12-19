"""座舱记忆模块（memory-source-policy，v0.7.0）——电脑专属管家的记忆口径。

定位：语音桥是「电脑的座舱管家」，不是单句指令外设。记忆按用途分四层、按归属分两库：

  座舱库 Cabin（~/.letme-remember/data-cabin，本模块读写）——管家的记忆
    L1 偏好画像   semantic   「记住，以后下载都放 D 盘」「叫我 super」等主人画像
    L2 场景技能   procedural 「工作模式 = 开 IDE + 文档」「这台机器计算器叫 calc.exe」
    L3 经历       episodic   voice-bridge 自动落档的任务记录（成功/失败）
  个人库 Personal（~/.letme-remember/data）——人的记忆（工作/项目/复盘，原 LMR 主库）
    L4 背景知识              默认不注入；仅主人显式有记忆意图（「我之前…」「记得…」）或 --mem full 查

  L1~L3 是「管家对这台电脑和你的了解」，随座舱走；L4 是「你对世界的记录」，属于你本人。
  两库不自动同步；意图转换（座舱稳定偏好晋升为个人 semantic）留作后续显式通道。

上云前控制（进 planner prompt 的只是召回的几行片段，不是全库）：
  - 身份：guest（声纹判非主人）→ 零注入
  - 档位：--mem auto（默认）| full | off
  - 意图：auto 档个人库只认 MEM_INTENT_RE 显式提及（防止 741 条背景库被随机关联上云）
  - 预算：总 ≤ MEM_BUDGET(1024B)；座舱 ≤ CABIN_BUDGET(700B)，个人 ≤ PERSONAL_BUDGET(300B)
  - 来源标签：每行带 [记忆·偏好]/[记忆·场景]/[记忆·经历]/[记忆·个人背景]，模型知道权威度
  - 失败静默降级：任何 LMR 调用异常都不卡主流程
"""
import json
import os
import re
import socket
import subprocess
import sys
import time

MEM_PY = "C:/letme-remember/mem.py"
CABIN_DATA = os.environ.get("FREEFALL_CABIN_DATA") or os.path.join(
    os.path.expanduser("~"), ".letme-remember", "data-cabin")
PERSONAL_DATA = os.environ.get("FREEFALL_PERSONAL_DATA") or os.path.join(
    os.path.expanduser("~"), ".letme-remember", "data")
MEM_SERVE_PY = "C:\\Users\\super\\.workbuddy\\binaries\\python\\envs\\default\\Scripts\\python.exe"
MEM_SERVE_LOG = os.path.expanduser("~/.workbuddy/hooks/lmr_serve.log")
MEM_PORT = 7867

MEM_BUDGET = 1024       # 注入记忆总字节硬上限（上云预算）
CABIN_BUDGET = 700      # 座舱库（L1~L3）预算
PERSONAL_BUDGET = 300   # 个人库（L4）预算，仅显式意图/full 档
CABIN_TIMEOUT = 8.0

MEM_MODES = ("auto", "full", "off")
TYPE_TAGS = {"semantic": "偏好", "procedural": "场景", "episodic": "经历"}
PERSONAL_TAG = "个人背景"
# 个人库（L4）触发意图：主人明确在问「你记不记得 / 我以前写过」才查
MEM_INTENT_RE = re.compile(
    r"(之前|上次|以前|记得|还记得|我跟你说过|我说过|我写过|关于我|"
    r"我的(?:偏好|习惯|资料|复盘|记忆|记录))")
# 口述「记住…」→ L1 偏好（句首，允许请/帮我 前缀与逗号停顿）
REMEMBER_RE = re.compile(
    r"^(?:请|麻烦)?(?:你)?(?:帮我)?(?:记住|记一下|记下来|记下)"
    r"[，,：:。.！!？?\s]*(?:以后|今后)?[，,：:。.！!？?\s]*(.+)$")


def _clean_lmr(text):
    """LMR 拒收 []{} 富格式字符（frontmatter 硬约束），一律替换成空格。"""
    return re.sub(r"[\[\]{}]", " ", str(text or "")).strip()


def _run_lmr(args, timeout=CABIN_TIMEOUT):
    return subprocess.run([sys.executable, MEM_PY] + args, capture_output=True,
                          text=True, encoding="utf-8", timeout=timeout)


def _truncate_utf8(text, nbytes):
    b = text.encode("utf-8")
    if len(b) <= nbytes:
        return text
    return b[:max(0, nbytes)].decode("utf-8", "ignore")


def ensure_cabin():
    """座舱库不存在就初始化（mem.py init --no-sample，空库自动建目录）。"""
    if not os.path.isfile(MEM_PY):
        return False
    if os.path.isdir(os.path.join(CABIN_DATA, "store")):
        return True
    try:
        os.makedirs(CABIN_DATA, exist_ok=True)
        _run_lmr(["init", "--data-dir", CABIN_DATA, "--no-sample"], timeout=20)
        return os.path.isdir(os.path.join(CABIN_DATA, "store"))
    except Exception:
        return False


# ---------- 座舱库（L1~L3）：本地关键词召回，毫秒级，不占常驻内存 ----------

def cabin_recall(query, budget=CABIN_BUDGET, limit=12):
    """座舱库按 query 召回 top-N → (lines, meta)。lines 已带 [记忆·类型] 标签并按预算截断。"""
    lines, meta = [], {"n": 0}
    if not query or not ensure_cabin():
        return lines, meta
    try:
        r = _run_lmr(["recall", query, "--data-dir", CABIN_DATA, "--limit", str(limit)])
        data = json.loads((r.stdout or "[]").strip() or "[]")
    except Exception:
        return [], {"n": 0}
    if isinstance(data, dict):
        data = data.get("results") or []
    items = []
    for it in data:
        t = it.get("type", "")
        if t not in TYPE_TAGS:
            continue
        ab = (it.get("abstract") or "").strip()
        if not ab:
            continue
        score = float(it.get("fused") or it.get("score") or 0.0)
        items.append((score, t, ab))
    items.sort(key=lambda x: -x[0])
    used = 0
    for _s, t, ab in items:
        ln = f"- [记忆·{TYPE_TAGS[t]}] {ab}"
        b = len(ln.encode("utf-8")) + 1
        if used + b > budget:
            break
        lines.append(ln)
        used += b
    meta["n"] = len(lines)
    return lines, meta


# ---------- 个人库（L4）：常驻语义服务 7867 + 关键词兜底，仅显式意图 / full ----------

def _mem_port_up():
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
        subprocess.Popen([MEM_SERVE_PY, MEM_PY, "serve", "--data-dir", PERSONAL_DATA],
                         stdout=logf, stderr=logf,
                         creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    except Exception:
        pass
    return False


def personal_recall(query, budget=PERSONAL_BUDGET, limit=2):
    """个人库 L4 召回 → (lines, meta)。优先 7867 语义服务，失败降级 mem.py inject 关键词。"""
    lines, used = [], 0
    def _take(ab):
        nonlocal used
        ab = (ab or "").strip()
        if not ab:
            return False
        ln = f"- [记忆·{PERSONAL_TAG}] {ab}"
        b = len(ln.encode("utf-8")) + 1
        if used + b > budget:
            return False
        lines.append(_truncate_utf8(ln, budget - used))
        used += b
        return True
    # 1) 常驻语义服务（只读个人库）
    if os.path.isfile(MEM_PY) and _mem_port_up():
        s = socket.socket()
        s.settimeout(1.5)
        try:
            s.connect(("127.0.0.1", MEM_PORT))
            s.sendall((json.dumps({"op": "recall", "query": query, "limit": limit}) + "\n").encode("utf-8"))
            raw = b""
            deadline = time.monotonic() + 3.0
            while b"\n" not in raw and time.monotonic() < deadline:
                chunk = s.recv(4096)
                if not chunk:
                    break
                raw += chunk
            resp = json.loads(raw.decode("utf-8", "ignore"))
            if resp.get("ok"):
                for it in sorted(resp.get("results", []),
                                 key=lambda x: float(x.get("boost") or x.get("score") or 1.0),
                                 reverse=True):
                    _take(it.get("abstract"))
                return lines, {"n": len(lines), "src": "语义"}
        except Exception:
            pass
        finally:
            s.close()
    # 2) 关键词兜底（零模型）
    if os.path.isfile(MEM_PY):
        try:
            env = dict(os.environ)
            env["LMR_DISABLE_EMBEDDING"] = "1"
            r = subprocess.run(
                [sys.executable, MEM_PY, "inject", "--data-dir", PERSONAL_DATA,
                 "--query", query, "--limit", str(limit)],
                capture_output=True, text=True, encoding="utf-8", env=env, timeout=2.0)
            for ln in (r.stdout or "").splitlines():
                _take(ln.lstrip("- ").strip())
        except Exception:
            pass
    return lines, {"n": len(lines), "src": "关键词"}


# ---------- 上云前总入口：档位 × 身份 × 意图 × 预算 ----------

def build_memory(task, mem_mode="auto", identity="owner"):
    """构建本次任务的记忆注入文本（不含 [相关记忆] 标题，调用方拼 [本次任务]）。
    返回 (body_lines_text, meta)；任何异常返回空串（绝不卡主流程）。"""
    meta = {"mode": mem_mode, "identity": identity, "cabin": 0, "personal": 0,
            "count": 0, "desc": ""}
    try:
        if mem_mode in (None, "", "off", False) or mem_mode not in MEM_MODES:
            meta["desc"] = "已关闭"
            return "", meta
        if identity != "owner":
            meta["desc"] = "非主人·零注入"
            return "", meta
        lines, _cm = cabin_recall(task)
        meta["cabin"] = len(lines)
        want_personal = mem_mode == "full" or (
            mem_mode == "auto" and bool(MEM_INTENT_RE.search(task or "")))
        if want_personal:
            used = sum(len(l.encode("utf-8")) + 1 for l in lines)
            remain = MEM_BUDGET - used
            if remain > 80:
                plines, _pm = personal_recall(task, budget=min(PERSONAL_BUDGET, remain - 20))
                lines.extend(plines)
                meta["personal"] = len(plines)
        meta["count"] = len(lines)
        meta["desc"] = f"座舱{meta['cabin']}" + (f"+个人{meta['personal']}" if want_personal else "")
        body = "\n".join(lines)
        body = _truncate_utf8(body, MEM_BUDGET - 2)
        if not body:
            return "", meta
        return body, meta
    except Exception:
        return "", {**meta, "desc": "异常降级"}


# ---------- 写入：口述「记住…」→ L1 偏好；任务完成 → L3 经历 ----------

def parse_remember(utter):
    """「记住，以后下载都放 D 盘」→ '下载都放 D 盘'；非记住指令返回 None。"""
    if not utter:
        return None
    m = REMEMBER_RE.match(str(utter).strip())
    if not m:
        return None
    content = m.group(1).strip(" ，,。.！!？?：:、")
    return content if len(content) >= 2 else None


def try_remember(utter):
    """识别「记住…」口述并写座舱库 L1（semantic, author=user-direct）。
    返回 None（不是记住指令）| (ok, content)。"""
    content = parse_remember(utter)
    if content is None:
        return None
    if not ensure_cabin():
        return (False, content)
    ts = int(time.time())
    safe = _clean_lmr(content)
    try:
        r = _run_lmr([
            "record", "--data-dir", CABIN_DATA,
            "--type", "semantic",
            "--name", f"pref-{ts}",
            "--abstract", _clean_lmr("偏好：" + safe[:60]),
            "--conclusion", _clean_lmr("主人语音口述偏好：" + safe),
            "--reason", "语音口述「记住」写入座舱记忆库（L1 偏好画像）",
            "--author", "user-direct",
        ], timeout=15)
        if r.returncode != 0:
            print(f"  [记忆] 落档被拒: {(r.stderr or '').strip()[:120]}", flush=True)
            return (False, content)
        return (True, content)
    except Exception:
        return (False, content)


def record_task(task, ok, seconds):
    """任务完成后把经历（L3 episodic）落座舱库（不再写个人库）。返回 bool。"""
    if not ensure_cabin():
        return False
    ts = int(time.time())
    stamp = time.strftime("%m月%d日 %H:%M")
    res = "成功" if ok else "失败"
    safe_task = _clean_lmr(task)
    try:
        r = _run_lmr([
            "record", "--data-dir", CABIN_DATA,
            "--type", "episodic",
            "--name", f"voicebridge-{ts}",
            "--abstract", f"{stamp} 语音任务「{safe_task[:40]}」{res}",
            "--conclusion", f"语音指令「{safe_task}」执行{res}，耗时 {seconds:.0f} 秒",
            "--reason", "voice-bridge 自动落档：任务执行结果（座舱库 L3 经历）",
            "--author", "voice-bridge",
        ], timeout=15)
        if r.returncode != 0:
            print(f"  [记忆] 落档被拒: {(r.stderr or '').strip()[:120]}", flush=True)
            return False
        return True
    except Exception:
        return False
