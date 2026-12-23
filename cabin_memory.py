"""座舱记忆模块（memory-source-policy，v0.7.0；2026-12-20 座舱库自包含）——电脑专属管家的记忆口径。

定位：语音桥是「电脑的座舱管家」，不是单句指令外设。记忆按归属分两库，按用途分层：

  座舱库 Cabin（~/.letme-remember/data-cabin，本模块唯一读写库）—— 管家的记忆，本机独立维护
    L0 主人画像   owner_profile.md（add-owner-profile-slot，v0.34.0）独立文件 ≤600B，渲染 `[主人] …`
                  每轮固定注入最前（独立 200B 预算，不靠召回）；口述「记住我叫/以后叫我/我习惯/我喜欢…」可写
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

# ---- L0 主人画像常驻槽（add-owner-profile-slot，v0.34.0）----
PROFILE_MAX_BYTES = 600        # owner_profile.md 文件总量硬上限（字节）
PROFILE_BUDGET = 200           # `[主人]` 段注入预算（独立于 MEM_BUDGET，字节）
PROFILE_TEXT_MAX = 200         # profile_text() 单段字符上限
PROFILE_FIELDS = ("称呼", "身份", "偏好", "习惯", "禁忌", "过敏")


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


# ---------- L0 主人画像常驻槽（add-owner-profile-slot）：读写 / 渲染 / 口述识别 ----------

_PROFILE_PREFIX_RE = re.compile(
    r"^(?:(?:请|麻烦)?(?:你)?(?:帮我)?(?:记住|记一下|记下来|记下)"
    r"[，,：:。.！!？?\s]*)?(?:以后|今后)?[，,：:。.！!？?\s]*")
_PROFILE_QUESTION_MARKS = ("什么", "啥", "谁", "哪", "吗", "？", "?")
_PROFILE_TRAILING = ("就可以了", "就行", "就好了", "就好", "吧", "啊", "呀", "哦", "啦", "了")
_PROFILE_PATTERNS = (
    # (槽位, 正则, 是否追加而非覆盖)
    ("称呼", re.compile(r"^(?:叫我|称呼我(?:为|做)?|我叫)(.+)$"), False),
    ("习惯", re.compile(r"^我(?:习惯|平时习惯|通常)(.+)$"), True),
    ("偏好", re.compile(r"^我喜欢(.+)$"), True),
    ("禁忌", re.compile(r"^我不喜欢(.+)$"), True),
    ("禁忌", re.compile(r"^我(?:不吃|不能吃|忌口)(.+)$"), True),
    ("过敏", re.compile(r"^我对(.+?)过敏$"), True),
    ("身份", re.compile(r"^我是(.+)$"), False),
)


def profile_path():
    """主人画像文件路径（独立于 LMR 库的纯 Markdown 文件）。"""
    return os.path.join(CABIN_DATA, "owner_profile.md")


def _profile_header():
    return f"---\ntitle: 主人画像\nupdated: {time.strftime('%Y-%m-%d %H:%M')}\n---\n\n"


def _render_profile_file(data):
    body = "\n".join(f"{k}：{v}" for k, v in data.items() if v)
    return _profile_header() + (body + "\n" if body else "")


def load_profile():
    """读 owner_profile.md → dict（保持槽位顺序）；文件缺失/损坏返回 {}。"""
    try:
        with open(profile_path(), "r", encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return {}
    body = text
    m = re.match(r"^\ufeff?---\s*\r?\n.*?\r?\n---\s*\r?\n", text, re.S)
    if m:
        body = text[m.end():]
    out = {}
    for line in body.splitlines():
        ln = line.strip().lstrip("-* ").strip()
        if not ln or ln.startswith("#"):
            continue
        mm = re.match(r"^([^：:]{1,12})[：:]\s*(.+)$", ln)
        if mm:
            k, v = mm.group(1).strip(), mm.group(2).strip()
            if k and v:
                out[k] = v
    return out


def save_profile(data):
    """写 owner_profile.md（原子写：同目录 tmp + os.replace；总量 ≤600 字节，超限优先削最长槽位尾部）。"""
    src = data if isinstance(data, dict) else {}
    clean = {}
    for k, v in src.items():
        kk = str(k or "").strip()
        vv = re.sub(r"[\r\n]+", " ", str(v or "")).strip()
        if kk and vv:
            clean[kk] = vv
    ordered = {k: clean[k] for k in PROFILE_FIELDS if k in clean}
    ordered.update({k: v for k, v in clean.items() if k not in ordered})
    txt = _render_profile_file(ordered)
    guard = 0
    while len(txt.encode("utf-8")) > PROFILE_MAX_BYTES and guard < 2000:
        guard += 1
        cand = [(len(v), k) for k, v in ordered.items() if len(v) > 1]
        if not cand:
            break
        _, k = max(cand)
        ordered[k] = ordered[k][:-1]
        txt = _render_profile_file(ordered)
    if len(txt.encode("utf-8")) > PROFILE_MAX_BYTES:
        return False
    try:
        os.makedirs(CABIN_DATA, exist_ok=True)
        tmp = profile_path() + f".tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(txt)
        os.replace(tmp, profile_path())
        return True
    except OSError:
        return False


def profile_text(data=None):
    """渲染 `[主人] 称呼：…；偏好：…` 单段（≤200 字符）；画像为空返回 ""。"""
    d = load_profile() if data is None else dict(data or {})
    parts = []
    for k in PROFILE_FIELDS:
        if d.get(k):
            parts.append(f"{k}：{d[k]}")
    for k, v in d.items():
        if k not in PROFILE_FIELDS and v:
            parts.append(f"{k}：{v}")
    if not parts:
        return ""
    s = "[主人] " + "；".join(parts)
    if len(s) > PROFILE_TEXT_MAX:
        s = s[:PROFILE_TEXT_MAX - 1] + "…"
    return s


def _clean_profile_value(val):
    v = str(val or "").strip(" ，,。.！!？?：:、\t\r\n")
    changed = True
    while changed and v:
        changed = False
        for suf in sorted(_PROFILE_TRAILING, key=len, reverse=True):
            if v.endswith(suf) and len(v) > len(suf) + 1:
                v = v[:-len(suf)].strip(" ，,。.！!？?：:、")
                changed = True
                break
    return v


def parse_profile_utterance(utter):
    """口述画像识别 → (槽位, 值, 是否追加) 或 None。不命中普通指令/问句（「我叫什么名字」不算）。"""
    raw = str(utter or "").strip()
    if not raw:
        return None
    if any(x in raw for x in _PROFILE_QUESTION_MARKS):
        return None
    s = _PROFILE_PREFIX_RE.sub("", raw, count=1).strip(" ，,。.！!？?：:、")
    if not s:
        return None
    for field, rx, append in _PROFILE_PATTERNS:
        m = rx.match(s)
        if not m:
            continue
        val = _clean_profile_value(m.group(1))
        if len(val) < 1 or len(val) > 60:
            return None
        return field, val, append
    return None


def update_profile_from_utterance(text):
    """「记住我叫 super / 以后叫我… / 我习惯… / 我喜欢… / 我不吃… / 我对…过敏」→ 更新画像。
    返回 None（非画像口述）| (ok, content)。不执行任务、不写 L1/L3。"""
    parsed = parse_profile_utterance(text)
    if parsed is None:
        return None
    field, val, append = parsed
    data = load_profile()
    old = data.get(field, "")
    if append and old and val not in old:
        merged = old + "；" + val
        data[field] = merged if len(merged) <= 80 else val
    else:
        data[field] = val
    ok = save_profile(data)
    return (ok, f"{field}：{data.get(field, val)}")


def try_profile_remember(text):
    """口述画像写入别名（voice_bridge 在通用「记住…」分支之前调用）；非画像返回 None。"""
    return update_profile_from_utterance(text)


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
            "profile": 0, "count": 0, "desc": ""}
    try:
        if mem_mode in (None, "", "off", False) or mem_mode not in MEM_MODES:
            meta["desc"] = "已关闭"
            return "", meta
        if identity != "owner":
            meta["desc"] = "非主人·零注入"
            return "", meta
        # L0 主人画像槽（add-owner-profile-slot）：每轮必带、位于最前，独立 200B 预算，不依赖召回
        try:
            ptxt = _truncate_utf8(profile_text(), PROFILE_BUDGET).strip()
        except Exception:
            ptxt = ""
        if ptxt:
            meta["profile"] = 1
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
        meta["count"] = len(lines) + (1 if ptxt else 0)
        meta["desc"] = (("画像+" if ptxt else "") + f"座舱{meta['cabin']}"
                        + (f"+背景{meta['bg']}" if want_bg else ""))
        body_mem = _truncate_utf8("\n".join(lines), MEM_BUDGET - 2)
        if ptxt and body_mem:
            body = ptxt + "\n" + body_mem
        else:
            body = ptxt or body_mem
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
    """识别「记住…」口述：先判画像口述（add-owner-profile-slot：写 L0 owner_profile，不写 L1），
    否则写座舱库 L1（semantic, author=user-direct）。返回 None（不是记住指令）| (ok, content)。"""
    prof = try_profile_remember(utter)
    if prof is not None:
        return prof
    content = parse_remember(utter)
    if content is None:
        return None
    if not ensure_cabin():
        return (False, content)
    ts = int(time.time() * 1000)   # 毫秒：同一秒内连续两句「记住」不能重名（重名会覆盖前一条偏好）
    safe = _clean_lmr(content)
    try:
        for attempt in range(10):
            nm = f"pref-{ts}" if attempt == 0 else f"pref-{ts}-{attempt}"
            if os.path.exists(os.path.join(CABIN_DATA, "store", f"semantic--{nm}.md")):
                continue
            r = _run_lmr([
                "record", "--data-dir", CABIN_DATA,
                "--type", "semantic",
                "--name", nm,
                "--abstract", _clean_lmr("偏好：" + safe[:60]),
                "--conclusion", _clean_lmr("主人语音口述偏好：" + safe),
                "--reason", "语音口述「记住」写入座舱记忆库（L1 偏好画像）",
                "--author", "user-direct",
            ], timeout=15)
            if r.returncode != 0:
                print(f"  [记忆] 落档被拒: {(r.stderr or '').strip()[:120]}", flush=True)
                return (False, content)
            return (True, content)
        return (False, content)
    except Exception:
        return (False, content)


def record_task(task, ok, seconds):
    """任务完成后的经历不再直接落长期库：只追加进蒸馏队列（add-memory-distill，v0.20.0）。
    长期库只由 mem_distill.distill() 蒸馏产物写入（稳定偏好 L1 / 场景技能 L2 + 1 条 L3 批量摘要），
    一次性操作（开窗/移窗/问时间等）不落库。返回是否已入队（bool）。"""
    try:
        import mem_distill as md
        md.append_experience(task, ok, seconds)
        return True
    except Exception:
        return False


# ---------- CLI：主人画像 show / edit / set（add-owner-profile-slot） ----------

_PROFILE_USAGE = "用法: python cabin_memory.py profile show | edit | set 称呼=… 偏好=…"


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        print(_PROFILE_USAGE)
        return 0
    if args[0] != "profile":
        print(_PROFILE_USAGE)
        return 2
    sub = args[1] if len(args) > 1 else "show"
    if sub == "show":
        d = load_profile()
        if not d:
            print(f"（主人画像为空）+ {profile_path()}")
            return 0
        print(profile_text(d))
        for k, v in d.items():
            print(f"  {k} = {v}")
        print(f"  # 文件：{profile_path()}")
        return 0
    if sub == "set":
        kv = args[2:]
        if not kv:
            print("用法: python cabin_memory.py profile set 称呼=super 偏好=简短回答")
            return 2
        data = load_profile()
        for item in kv:
            sep = next((s for s in ("=", "＝", ":", "：") if s in item), None)
            if not sep:
                print(f"参数格式应为 键=值：{item}")
                return 2
            k, v = item.split(sep, 1)
            k, v = k.strip(), v.strip()
            if not k or not v:
                print(f"参数为空：{item}")
                return 2
            data[k] = v
        ok = save_profile(data)
        print(("已保存主人画像：" if ok else "保存失败：") + (profile_text(data) or ""))
        return 0 if ok else 1
    if sub == "edit":
        if not os.path.isfile(profile_path()):
            save_profile(load_profile())
        p = profile_path()
        try:
            if os.name == "nt":
                os.startfile(p)  # noqa: S606 - 打开系统默认编辑器
            else:
                subprocess.Popen([os.environ.get("EDITOR") or "vi", p])
            print(f"已打开主人画像文件（保存后下一轮生效）：{p}")
        except Exception:
            print(f"请手工编辑主人画像文件（保存后下一轮生效）：{p}")
        return 0
    print(_PROFILE_USAGE)
    return 2


if __name__ == "__main__":
    sys.exit(main())
