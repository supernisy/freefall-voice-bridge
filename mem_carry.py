"""座舱 ↔ 个人记忆显式搬运（memory-carry，v0.17.0）。

两库分开维护、不互通：
  - 个人库 ~/.letme-remember/data       人生主库（LMR 日常维护）
  - 座舱库 ~/.letme-remember/data-cabin  语音桥只读：管家层 L1~L3（author 非 import:）
                                         + 背景底库 L4（author 以 import: 开头，来自个人库副本）

本工具只做**显式、人工触发**的搬运；不做自动同步、不带后台常驻（2026-12-21 用户拍板：
调试期先隔离，手动维系防污染；将来可在此计划层之上接定期/实时调度）。
默认只出计划（dry-run 不写任何文件），加 --apply 才落盘：落盘前全量备份目标 store 到
<data-dir>/carry-backup/<时间戳>/，落盘后调 mem.py rebuild 重建目标库索引。
计划与执行分离、幂等、--json 机器可读 —— 定期自动同步由 mem_sync.py 在 build_plan/apply_plan 之上调度；
--apply 默认取 <sync_dir>/.lock 文件锁（与 mem_sync 共用，--no-lock 可关）。

方向：
  personal-to-cabin  个人库 → 座舱库：补新进背景底库；--update 才刷新已存在的背景副本；
                     座舱管家层同名永不覆盖
  cabin-to-personal  座舱库 → 个人库：只搬管家层（author 非 import:）；背景副本不反向搬；
                     同名冲突个人库优先（--force 才覆盖）
  status             两库概览与差异计数

author 规整：
  p2c：源 author 已是 import: → 原样；否则改写 import:personal-copy（同 seed_cabin.py）
  c2p：改写 import:cabin，provenance 追加 cabin-carry:<原 author>（便于个人库追溯来源）

内容比对：忽略 author / provenance 两行后比全文 sha256 —— 原样复制时 author 被改写仍算「相同」。

筛选（两方向通用，只作用于 add/update/outdated/conflict 候选）：
  --since YYYY-MM-DD（updated 优先、created 兜底，日期前缀 >=）
  --type episodic|semantic|procedural
  --keyword 词（全文包含，不分大小写）

用法：
  python mem_carry.py status
  python mem_carry.py personal-to-cabin            # 只看计划
  python mem_carry.py personal-to-cabin --apply    # 落盘
  python mem_carry.py cabin-to-personal --apply
  python mem_carry.py status --json                # 机器可读
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import Counter

MEM_PY = "C:/letme-remember/mem.py"
DEFAULT_PERSONAL = os.path.join(os.path.expanduser("~"), ".letme-remember", "data")
DEFAULT_CABIN = os.path.join(os.path.expanduser("~"), ".letme-remember", "data-cabin")
COPY_AUTHOR = "import:personal-copy"
CABIN_IMPORT_AUTHOR = "import:cabin"
BG_PREFIX = "import:"
REBUILD_TIMEOUT = 600

AUTHOR_RE = re.compile(r"(?m)^author:([ \t]*)(.*?)(\r?)$")
PROV_RE = re.compile(r"(?m)^provenance:([ \t]*)(.*?)(\r?)$")

ACTIONS = ("add", "update", "same", "outdated", "conflict", "filtered",
           "only-cabin", "only-personal", "bg-skip")
ACTION_LABELS = {"add": "新增", "update": "更新", "same": "相同", "outdated": "过期",
                 "conflict": "冲突", "filtered": "被筛掉", "only-cabin": "仅座舱",
                 "only-personal": "仅个人", "bg-skip": "背景副本跳过"}
WRITE_ACTIONS = ("add", "update")


def default_personal():
    return os.environ.get("FREEFALL_PERSONAL_DATA") or DEFAULT_PERSONAL


def default_cabin():
    return os.environ.get("FREEFALL_CABIN_DATA") or DEFAULT_CABIN


# ---------- 条目解析与比对 ----------

def _field(text, key):
    m = re.search(r"(?m)^" + re.escape(key) + r":[ \t]*(.*?)[ \t]*$", text or "")
    return (m.group(1) or "").strip() if m else ""


def entry_author(text):
    return _field(text, "author")


def entry_type(text):
    return _field(text, "type")


def entry_date(text):
    """updated 优先、created 兜底，取日期前缀 YYYY-MM-DD；都没有返回空串。"""
    for k in ("updated", "created"):
        v = _field(text, k)
        if len(v) >= 10 and re.match(r"^\d{4}-\d{2}-\d{2}", v):
            return v[:10]
    return ""


def is_bg(text):
    """背景底库条目（author 以 import: 开头）= 从个人库复制来的副本；否则是座舱管家层。"""
    return entry_author(text).startswith(BG_PREFIX)


def norm_text(text):
    """忽略 author / provenance 两行（搬运元数据）并统一换行，用于内容比对。"""
    t = (text or "").replace("\r\n", "\n")
    t = re.sub(r"(?m)^author:[ \t]*.*$", "author:", t)
    t = re.sub(r"(?m)^provenance:[ \t]*.*$", "provenance:", t)
    return t


def content_key(text):
    return hashlib.sha256(norm_text(text).encode("utf-8")).hexdigest()[:16]


def matches(text, since=None, etype=None, keyword=None):
    """筛选：since 日期前缀 >=；etype 精确；keyword 全文包含不分大小写。"""
    if since:
        d = entry_date(text)
        if not d or d < since:
            return False
    if etype and entry_type(text) != etype:
        return False
    if keyword and keyword.lower() not in (text or "").lower():
        return False
    return True


# ---------- author 规整 ----------

def rewrite_author(text, author):
    """把 frontmatter 的 author 行整行值改写为 author；没有该行则原样返回。"""
    new, n = AUTHOR_RE.subn(
        lambda m: "author:%s%s%s" % (m.group(1), author, m.group(3)), text or "", count=1)
    return new if n else (text or "")


def to_copy_p2c(text):
    """个人 → 座舱：已是 import:* 原样（保住来源），否则 author 改写 import:personal-copy。"""
    return text if entry_author(text).startswith(BG_PREFIX) else rewrite_author(text, COPY_AUTHOR)


def to_copy_c2p(text):
    """座舱 → 个人：author 改写 import:cabin，provenance 追加 cabin-carry:<原 author>。"""
    orig = entry_author(text)
    out = rewrite_author(text, CABIN_IMPORT_AUTHOR)
    m = PROV_RE.search(out)
    if m:
        cur = (m.group(2) or "").strip()
        val = (cur + "|" if cur else "") + "cabin-carry:" + (orig or "unknown")
        out = out[:m.start()] + "provenance:%s%s%s" % (m.group(1), val, m.group(3)) + out[m.end():]
    return out


def _p2c_why(text):
    a = entry_author(text)
    return ("%s 原样" % a) if a.startswith(BG_PREFIX) else ("%s → %s" % (a or "(空)", COPY_AUTHOR))


def _c2p_why(text):
    return "%s → %s" % (entry_author(text) or "(空)", CABIN_IMPORT_AUTHOR)


# ---------- 库读取与计划 ----------

def load_store(store_dir):
    """读 store/*.md → {文件名: 文本}；不可解码/读失败跳过。"""
    out = {}
    if not os.path.isdir(store_dir):
        return out
    for fn in sorted(os.listdir(store_dir)):
        if not fn.endswith(".md"):
            continue
        try:
            with open(os.path.join(store_dir, fn), "rb") as f:
                out[fn] = f.read().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    return out


def build_plan(direction, src, dst, *, update=False, force=False,
               since=None, etype=None, keyword=None):
    """生成搬运计划（纯函数，不碰磁盘）。

    src / dst：{文件名: 文本}。p2c: src=个人库 dst=座舱库；c2p: src=座舱库 dst=个人库。
    返回 {"direction", "items":[{name, action, why?, new_text?}], "counts":{action: n}}。
    """
    if direction not in ("p2c", "c2p"):
        raise ValueError("direction 只能是 p2c / c2p")
    items = []

    def filt(text):
        return matches(text, since, etype, keyword)

    for name in sorted(set(src) | set(dst)):
        s, d = src.get(name), dst.get(name)
        if direction == "p2c":
            if s is not None and d is None:
                if not filt(s):
                    items.append({"name": name, "action": "filtered"})
                else:
                    items.append({"name": name, "action": "add",
                                  "new_text": to_copy_p2c(s), "why": _p2c_why(s)})
            elif s is not None and d is not None:
                if content_key(s) == content_key(d):
                    items.append({"name": name, "action": "same"})
                elif not is_bg(d):
                    # 座舱同名是管家层：永不覆盖（背景底库不能反向污染管家层数据）
                    items.append({"name": name, "action": "conflict",
                                  "why": "座舱同名是管家层，永不覆盖"})
                elif not filt(s):
                    items.append({"name": name, "action": "filtered"})
                elif update:
                    items.append({"name": name, "action": "update",
                                  "new_text": to_copy_p2c(s), "why": _p2c_why(s)})
                else:
                    items.append({"name": name, "action": "outdated",
                                  "why": "座舱背景副本旧了；--update 才覆盖"})
            else:
                items.append({"name": name, "action": "only-cabin"})
        else:  # c2p
            if s is None:
                items.append({"name": name, "action": "only-personal"})
                continue
            if is_bg(s):
                items.append({"name": name, "action": "bg-skip"})
                continue
            if d is None:
                if not filt(s):
                    items.append({"name": name, "action": "filtered"})
                else:
                    items.append({"name": name, "action": "add",
                                  "new_text": to_copy_c2p(s), "why": _c2p_why(s)})
            elif content_key(s) == content_key(d):
                items.append({"name": name, "action": "same"})
            elif not filt(s):
                items.append({"name": name, "action": "filtered"})
            elif force:
                items.append({"name": name, "action": "update",
                              "new_text": to_copy_c2p(s), "why": "个人库同名被 --force 覆盖"})
            else:
                items.append({"name": name, "action": "conflict",
                              "why": "个人库同名优先；--force 才覆盖"})

    counts = {a: 0 for a in ACTIONS}
    for it in items:
        counts[it["action"]] = counts.get(it["action"], 0) + 1
    return {"direction": direction, "items": items, "counts": counts}


def public_plan(plan):
    """JSON 输出用：去掉 new_text 全文，只留动作与理由。"""
    return {
        "direction": plan["direction"],
        "counts": dict(plan["counts"]),
        "items": [{k: v for k, v in it.items() if k != "new_text"} for it in plan["items"]],
    }


def author_counts(store):
    c = Counter(entry_author(t) or "(空)" for t in store.values())
    return dict(c.most_common())


def status_data(personal_dir=None, cabin_dir=None):
    """两库概览 + 差异（纯读取）。"""
    p = load_store(os.path.join(personal_dir or default_personal(), "store"))
    c = load_store(os.path.join(cabin_dir or default_cabin(), "store"))

    def layer(store):
        bg = sum(1 for t in store.values() if is_bg(t))
        return {"total": len(store), "background": bg, "butler": len(store) - bg,
                "authors": author_counts(store)}

    only_p = sorted(set(p) - set(c))
    only_c = sorted(set(c) - set(p))
    both = sorted(set(p) & set(c))
    same = sum(1 for n in both if content_key(p[n]) == content_key(c[n]))
    diff = [n for n in both if content_key(p[n]) != content_key(c[n])]
    outdated = [n for n in diff if is_bg(c[n])]
    conflict_p2c = [n for n in diff if not is_bg(c[n])]
    addable_c2p = [n for n in only_c if not is_bg(c[n])]
    return {
        "personal": layer(p),
        "cabin": layer(c),
        "only_personal": {"count": len(only_p), "authors": author_counts({n: p[n] for n in only_p})},
        "only_cabin": {"count": len(only_c), "authors": author_counts({n: c[n] for n in only_c})},
        "both": len(both), "same": same,
        "different": len(diff),
        "p2c": {"addable": len(only_p), "outdated": len(outdated),
                "conflict": len(conflict_p2c)},
        "c2p": {"addable": len(addable_c2p), "bg_skipped": len(only_c) - len(addable_c2p)},
    }


# ---------- 落盘 ----------

def apply_plan(plan, target_dir, *, rebuild=True, mem_py=MEM_PY, now=None):
    """执行计划里的 add/update：备份目标 store → 写文件 → mem.py rebuild。

    备份失败一条不写（返回 error）；幂等由计划层保证。
    返回 {"written": [...], "backup": 路径|None, "rebuild": {rc,out,err}|None, "error": str|None}。
    """
    todo = [it for it in plan["items"] if it["action"] in WRITE_ACTIONS]
    res = {"written": [], "backup": None, "rebuild": None, "error": None}
    if not todo:
        return res
    store = os.path.join(target_dir, "store")
    os.makedirs(store, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() if now is None else now))
    bdir = os.path.join(target_dir, "carry-backup", ts)
    try:
        shutil.copytree(store, bdir, dirs_exist_ok=True)
        res["backup"] = bdir
    except Exception as e:  # 备份不了就不写，宁可失败也不冒丢数据风险
        res["error"] = "备份失败，未写任何文件：%s" % e
        return res
    for it in todo:
        path = os.path.join(store, it["name"])
        try:
            with open(path, "wb") as f:
                f.write(it["new_text"].encode("utf-8"))
            res["written"].append(it["name"])
        except OSError as e:
            res["error"] = "写 %s 失败：%s" % (it["name"], e)
            break
    if rebuild and not res["error"]:
        try:
            r = subprocess.run([sys.executable, mem_py, "rebuild", "--data-dir", target_dir],
                               capture_output=True, text=True, encoding="utf-8",
                               timeout=REBUILD_TIMEOUT)
            res["rebuild"] = {"rc": r.returncode,
                              "out": (r.stdout or "").strip()[-400:],
                              "err": (r.stderr or "").strip()[-400:]}
        except Exception as e:
            res["rebuild"] = {"rc": -1, "out": "", "err": str(e)}
    return res


def ensure_store(target_dir, mem_py=MEM_PY):
    """目标库 store 不存在就 mem.py init --no-sample（首次建座舱库用）。"""
    if os.path.isdir(os.path.join(target_dir, "store")):
        return True
    try:
        os.makedirs(target_dir, exist_ok=True)
        subprocess.run([sys.executable, mem_py, "init", "--data-dir", target_dir, "--no-sample"],
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    except Exception:
        pass
    return os.path.isdir(os.path.join(target_dir, "store"))


# ---------- 人读输出 ----------

def _authors_brief(d, limit=4):
    items = sorted(d.items(), key=lambda kv: -kv[1])[:limit]
    s = " · ".join("%s %d" % (k, v) for k, v in items)
    rest = len(d) - len(items)
    return s + (" · 另 %d 种" % rest if rest > 0 else "")


def print_status(st):
    p, c = st["personal"], st["cabin"]
    print("[库] 个人库 %s：%d 条（背景 import:* %d · 直写 %d）"
          % (default_personal(), p["total"], p["background"], p["butler"]))
    print("     作者：%s" % _authors_brief(p["authors"]))
    print("[库] 座舱库 %s：%d 条（管家层 %d · 背景底库 %d）"
          % (default_cabin(), c["total"], c["butler"], c["background"]))
    print("     作者：%s" % _authors_brief(c["authors"]))
    print("[差异] 仅个人 %d（%s）｜ 仅座舱 %d（%s）｜ 同名相同 %d · 同名不同 %d"
          % (st["only_personal"]["count"], _authors_brief(st["only_personal"]["authors"]),
             st["only_cabin"]["count"], _authors_brief(st["only_cabin"]["authors"]),
             st["same"], st["different"]))
    print("[可搬] 个人→座舱：补新 %d 条 · 待刷新背景副本 %d 条 · 管家层冲突 %d 条（永不覆盖）"
          % (st["p2c"]["addable"], st["p2c"]["outdated"], st["p2c"]["conflict"]))
    print("[可搬] 座舱→个人：管家层 %d 条（背景副本 %d 条不反向搬）"
          % (st["c2p"]["addable"], st["c2p"]["bg_skipped"]))


def print_plan(plan, limit=25):
    label = "个人库 → 座舱库" if plan["direction"] == "p2c" else "座舱库 → 个人库"
    counts = plan["counts"]
    parts = ["%s %d" % (ACTION_LABELS[a], counts[a]) for a in ACTIONS if counts.get(a)]
    print("[计划] %s：%s" % (label, " · ".join(parts) if parts else "无变化"))
    mark = {"add": "+", "update": "~", "outdated": "!", "conflict": "x"}
    shown = 0
    for it in plan["items"]:
        if it["action"] not in mark:
            continue
        if shown >= limit:
            print("  …（其余省略）")
            break
        why = ("（%s）" % it["why"]) if it.get("why") else ""
        print("  %s %s %s%s" % (mark[it["action"]], ACTION_LABELS[it["action"]], it["name"], why))
        shown += 1


def print_apply(res):
    if res.get("error"):
        print("[落盘] 失败：%s" % res["error"])
        return
    if not res.get("written"):
        print("[落盘] 没有新增/更新动作，未写文件")
        return
    if res.get("backup"):
        print("[备份] %s" % res["backup"])
    print("[落盘] 写入 %d 条" % len(res["written"]))
    rb = res.get("rebuild")
    if rb:
        tail = (rb.get("out") or rb.get("err") or "").strip()[:200]
        print("[索引] mem.py rebuild rc=%s %s" % (rb.get("rc"), tail))


# ---------- CLI ----------

def _add_dirs(sp):
    sp.add_argument("--personal", default=None,
                    help="个人库目录（默认 ~/.letme-remember/data 或 FREEFALL_PERSONAL_DATA）")
    sp.add_argument("--cabin", default=None,
                    help="座舱库目录（默认 ~/.letme-remember/data-cabin 或 FREEFALL_CABIN_DATA）")
    sp.add_argument("--json", action="store_true", help="输出机器可读 JSON（面向调度复用）")


def _add_filters(sp):
    sp.add_argument("--since", default=None, help="只搬该日期及之后更新的条目（YYYY-MM-DD）")
    sp.add_argument("--type", dest="etype", default=None,
                    choices=("episodic", "semantic", "procedural"), help="只搬该类型的条目")
    sp.add_argument("--keyword", default=None, help="只搬全文含该关键词的条目（不分大小写）")


def _add_write(sp):
    sp.add_argument("--apply", action="store_true", help="真正落盘（默认只出计划，不写文件）")
    sp.add_argument("--no-rebuild", action="store_true", help="落盘后不调 mem.py rebuild")
    sp.add_argument("--no-lock", action="store_true",
                    help="落盘时不取文件锁（默认与 mem_sync 共用 <sync_dir>/.lock，保证同时只有一个写入者）")
    sp.add_argument("--sync-dir", default=None,
                    help="同步状态目录（锁文件所在；默认 ~/.freefall-bridge/sync 或 FREEFALL_SYNC_DIR）")


def build_parser():
    ap = argparse.ArgumentParser(
        prog="mem_carry.py",
        description="座舱 ↔ 个人记忆显式搬运（默认只出计划；--apply 才落盘，写前自动备份）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("status", help="两库概览与差异（只读）")
    _add_dirs(sp)

    sp = sub.add_parser("personal-to-cabin", help="个人库 → 座舱库（补新进背景底库；--update 刷新已有副本）")
    _add_dirs(sp); _add_filters(sp); _add_write(sp)
    sp.add_argument("--update", action="store_true",
                    help="允许刷新座舱里已存在的背景副本（import:*）；管家层同名永不覆盖")

    sp = sub.add_parser("cabin-to-personal", help="座舱库 → 个人库（只搬管家层；同名个人库优先）")
    _add_dirs(sp); _add_filters(sp); _add_write(sp)
    sp.add_argument("--force", action="store_true",
                    help="同名冲突时用座舱版覆盖个人库（默认不覆盖，只报冲突）")
    return ap


def run(argv=None):
    """执行 CLI，返回退出码（0 成功 / 1 写盘或索引失败 / 2 参数错）。"""
    ap = build_parser()
    a = ap.parse_args(argv)
    if getattr(a, "since", None) and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", a.since):
        ap.error("--since 须为 YYYY-MM-DD，例如 2026-12-01")
    pdir = a.personal or default_personal()
    cdir = a.cabin or default_cabin()

    if a.cmd == "status":
        st = status_data(pdir, cdir)
        if a.json:
            print(json.dumps(st, ensure_ascii=False, indent=2))
        else:
            print_status(st)
        return 0

    if a.cmd == "personal-to-cabin":
        direction, src_dir, dst_dir, target = "p2c", pdir, cdir, cdir
        plan = build_plan(direction, load_store(os.path.join(src_dir, "store")),
                          load_store(os.path.join(dst_dir, "store")),
                          update=a.update, since=a.since, etype=a.etype, keyword=a.keyword)
    else:
        direction, src_dir, dst_dir, target = "c2p", cdir, pdir, pdir
        plan = build_plan(direction, load_store(os.path.join(src_dir, "store")),
                          load_store(os.path.join(dst_dir, "store")),
                          force=a.force, since=a.since, etype=a.etype, keyword=a.keyword)

    applied = None
    rc = 0
    lock_obj = None
    if a.apply and not getattr(a, "no_lock", False):
        # 与 mem_sync.py 共用同一把锁（add-memory-auto-sync）：同一时刻只允许一个写入者
        try:
            import mem_sync
            lock_obj = mem_sync.SyncLock(sync_dir=getattr(a, "sync_dir", None))
            if not lock_obj.acquire():
                msg = "[锁] 另一个写入者正在运行（mem_sync 或手工 --apply）→ 本次跳过，不写任何文件"
                if a.json:
                    print(json.dumps({"direction": direction, "locked": True,
                                      "applied": None, "message": msg},
                                     ensure_ascii=False, indent=2))
                else:
                    print(msg)
                return 0
        except ImportError:
            lock_obj = None
    try:
        if a.apply:
            if direction == "p2c" and not os.path.isdir(os.path.join(target, "store")):
                ensure_store(target)
            applied = apply_plan(plan, target, rebuild=not a.no_rebuild)
            if applied.get("error"):
                rc = 1
            elif applied.get("rebuild") and applied["rebuild"].get("rc") not in (0, None):
                rc = 1
    finally:
        if lock_obj is not None:
            lock_obj.release()

    if a.json:
        out = public_plan(plan)
        out["applied"] = None if applied is None else {
            "written": len(applied["written"]), "backup": applied["backup"],
            "rebuild": applied["rebuild"], "error": applied["error"]}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return rc

    print_plan(plan)
    if not a.apply:
        todo = plan["counts"].get("add", 0) + plan["counts"].get("update", 0)
        print("[dry-run] 只读了库并出计划，未写入任何文件；加 --apply 才落盘（写前自动备份目标 store）"
              if todo else "[dry-run] 无需写入；没有任何新增/更新动作")
    else:
        print_apply(applied)
    return rc


def main(argv=None):
    sys.exit(run(argv))


if __name__ == "__main__":
    main()
