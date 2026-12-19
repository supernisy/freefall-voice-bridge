"""座舱记忆模块（memory-source-policy，v0.7.0；2026-12-20 座舱库自包含）——电脑专属管家的记忆口径。

定位：语音桥是「电脑的座舱管家」，不是单句指令外设。记忆按归属分两库，按用途分层：

  座舱库 Cabin（~/.letme-remember/data-cabin，本模块唯一读写库）—— 管家的记忆，本机独立维护
    管家层（author 不以 import: 开头）
      L1 偏好画像   semantic   「记住，以后下载都放 D 盘」「叫我 super」等主人画像（author=user-direct）
      L2 场景技能   procedural 「工作模式 = 开 IDE + 文档」「这台机器计算器叫 calc.exe」
      L3 经历       episodic   voice-bridge 自动落档的任务记录（成功/失败）
    背景底库（author 以 import: 开头）
      L4 背景知识   2026-12-20 从个人库原样复制的一份（741 条种子，不蒸馏）；默认不注入，
                    仅主人显式记忆意图（「我之前…」「记得…」）或 --mem full 才召回
  个人库 Personal（~/.letme-remember/data）—— 人的记忆（工作/项目/复盘）
    语音桥不再读取（两库分开维护、不互通）；要更新座舱背景底库就再跑一次 seed_cabin.py 或手工导入

两层同库存储（同一 LMR 索引），召回时按 author 前缀分拣：
  「打开记事本」这类日常指令只过滤出管家层，不被 700+ 条背景知识里的关键词噪声挤占预算。

上云前控制（进 planner prompt 的只是召回的几行片段，不是全库）：
  - 身份：guest（声纹判非主人）→ 零注入
  - 档位：--mem auto（默认）| full | off
  - 意图：auto 档背景底库只认 MEM_INTENT_RE 显式提及（防止 741 条背景库被随机关联上云）
  - 预算：总 ≤ MEM_BUDGET(1024B)；管家层 ≤ CABIN_BUDGET(700B)，背景底库 ≤ BG_BUDGET(300B)
  - 来源标签：每行带 [记忆·偏好]/[记忆·场景]/[记忆·经历]/[记忆·个人背景]，模型知道权威度
  - 失败静默降级：任何 LMR 调用异常都不卡主流程
"""
import functools
import json
import os
import re
import subprocess
import sys
import time

MEM_PY = "C:/letme-remember/mem.py"
CABIN_DATA = os.environ.get("FREEFALL_CABIN_DATA") or os.path.join(
    os.path.expanduser("~"), ".letme-remember", "data-cabin")

MEM_BUDGET = 1024       # 注入记忆总字节硬上限（上云预算）
CABIN_BUDGET = 700      # 管家层（L1~L3）预算
BG_BUDGET = 300         # 背景底库（L4）预算，仅显式意图 / full 档
CABIN_TIMEOUT = 8.0
CABIN_PULL = 120        # LMR 召回拉取条数（库里 700+ 条，多取再按层分拣）
CABIN_LIMIT = 12        # 管家层每轮最多取几条
BG_LIMIT = 3            # 背景底库每轮最多取几条

MEM_MODES = ("auto", "full", "off")
TYPE_TAGS = {"semantic": "偏好", "procedural": "场景", "episodic": "经历"}
BG_TAG = "个人背景"             # 背景底库（L4）标签
BG_AUTHOR_PREFIX = "import:"    # 背景底库条目 author 前缀（从个人库复制来的底库）
# 背景底库（L4）触发意图：主人明确在问「你记不记得 / 我以前写过」才查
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


# ---------- 分层依据：读条目文件头 author ----------

@functools.lru_cache(maxsize=2048)
def _entry_author(path):
    """读条目 frontmatter 的 author 值（只读文件头 4KB）；失败返回空串。"""
    try:
        with open(path, "rb") as f:
            head = f.read(4096).decode("utf-8", "ignore")
    except OSError:
        return ""
    m = re.search(r"(?m)^author:[ \t]*(.*?)[ \t]*$", head)
    return (m.group(1) or "").strip() if m else ""


def is_background(path):
    """背景底库条目（L4，从个人库复制的底库）= author 以 import: 开头；否则是管家层（L1~L3）。"""
    return _entry_author(path).startswith(BG_AUTHOR_PREFIX)


# ---------- 召回：一次 LMR 关键词召回 → 按层分拣 → 按预算打包 ----------

def _recall_buckets(query, pull=CABIN_PULL):
    """一次关键词召回，按层分拣成 {'cabin': [...], 'background': [...]}。
    元素 (abstract, type)，保持 LMR 相关度排序；任何异常返回空桶。"""
    buckets = {"cabin": [], "background": []}
    if not query or not ensure_cabin():
        return buckets
    try:
        r = _run_lmr(["recall", query, "--data-dir", CABIN_DATA, "--limit", str(pull)])
        data = json.loads((r.stdout or "[]").strip() or "[]")
    except Exception:
        return buckets
    if isinstance(data, dict):
        data = data.get("results") or []
    for it in data:
        ab = (it.get("abstract") or "").strip()
        if not ab:
            continue
        t = it.get("type", "")
        if is_background(it.get("path") or ""):
            buckets["background"].append((ab, t))
        elif t in TYPE_TAGS:
            buckets["cabin"].append((ab, t))
    return buckets


def _pack(items, tag_of, budget, limit=None):
    """候选按序打包成带标签行，字节预算封顶。"""
    lines, used = [], 0
    for ab, t in (items[:limit] if limit else items):
        ln = f"- [记忆·{tag_of(t)}] {ab}"
        b = len(ln.encode("utf-8")) + 1
        if used + b > budget:
            break
        lines.append(ln)
        used += b
    return lines


def cabin_recall(query, budget=None, limit=None, scope="cabin"):
    """座舱库召回 → (lines, meta)。
    scope='cabin'（默认）：管家层 L1~L3（author 非 import:），预算 CABIN_BUDGET、默认最多 12 条；
    scope='background'：背景底库 L4（author 以 import: 开头，个人库复制件），
    预算 BG_BUDGET、默认最多 3 条，行标签 [记忆·个人背景]。"""
    cabin = scope == "cabin"
    if budget is None:
        budget = CABIN_BUDGET if cabin else BG_BUDGET
    if limit is None:
        limit = CABIN_LIMIT if cabin else BG_LIMIT
    buckets = _recall_buckets(query)
    if cabin:
        lines = _pack(buckets["cabin"], lambda t: TYPE_TAGS[t], budget, limit)
    else:
        lines = _pack(buckets["background"], lambda t: BG_TAG, budget, limit)
    return lines, {"n": len(lines)}


# ---------- 上云前总入口：档位 × 身份 × 意图 × 预算 ----------

def build_memory(task, mem_mode="auto", identity="owner"):
    """构建本次任务的记忆注入文本（不含 [相关记忆] 标题，调用方拼 [本次任务]）。
    返回 (body_lines_text, meta)；任何异常返回空串（绝不卡主流程）。"""
    meta = {"mode": mem_mode, "identity": identity, "cabin": 0, "bg": 0,
            "count": 0, "desc": ""}
    try:
        if mem_mode in (None, "", "off", False) or mem_mode not in MEM_MODES:
            meta["desc"] = "已关闭"
            return "", meta
        if identity != "owner":
            meta["desc"] = "非主人·零注入"
            return "", meta
        buckets = _recall_buckets(task)
        lines = _pack(buckets["cabin"], lambda t: TYPE_TAGS[t], CABIN_BUDGET, CABIN_LIMIT)
        meta["cabin"] = len(lines)
        want_bg = mem_mode == "full" or (
            mem_mode == "auto" and bool(MEM_INTENT_RE.search(task or "")))
        if want_bg:
            used = sum(len(l.encode("utf-8")) + 1 for l in lines)
            remain = MEM_BUDGET - used
            if remain > 80:
                blines = _pack(buckets["background"], lambda t: BG_TAG,
                               min(BG_BUDGET, remain - 20), BG_LIMIT)
                lines.extend(blines)
                meta["bg"] = len(blines)
        meta["count"] = len(lines)
        meta["desc"] = f"座舱{meta['cabin']}" + (f"+背景{meta['bg']}" if want_bg else "")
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
