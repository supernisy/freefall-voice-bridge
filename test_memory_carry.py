"""add-memory-carry 单测：座舱↔个人记忆显式搬运（计划/筛选/冲突/落盘/幂等/CLI）。

全部用临时目录造两库，不读不写真实 ~/.letme-remember。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import mem_carry as mc

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += (not cond)


def entry(name, *, etype="episodic", author="dsh", abstract="摘要", body="正文",
          updated="2026-12-01T10:00:00+08:00", created=None, provenance=""):
    created = created or updated
    return (
        "---\n"
        f"name: {name}\n"
        f"abstract: {abstract}\n"
        f"type: {etype}\n"
        f"created: {created}\n"
        f"updated: {updated}\n"
        "valid_from: \n"
        "invalid_at: \n"
        "superseded_by: \n"
        "boost: 1.0\n"
        f"author: {author}\n"
        "host: \n"
        "links: \n"
        f"provenance: {provenance}\n"
        "---\n\n"
        "## 结论\n\n"
        f"{body}\n"
    )


def write_store(root, files):
    sd = os.path.join(root, "store")
    os.makedirs(sd, exist_ok=True)
    for fn, text in files.items():
        with open(os.path.join(sd, fn), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    return sd


# ============ 1. 纯函数 ============

a1 = entry("a.md", author="dsh", body="同样正文")
a2 = entry("a.md", author="import:personal-copy", body="同样正文")
a3 = entry("a.md", author="dsh", body="改了一个字")
chk(mc.content_key(a1) == mc.content_key(a2), "作者不同、正文相同 → 内容 key 相同（忽略 author）")
chk(mc.content_key(a1) != mc.content_key(a3), "正文改一字 → 内容 key 不同")
a4 = entry("a.md", author="dsh", body="同样正文", provenance="cabin-carry:voice-bridge")
chk(mc.content_key(a1) == mc.content_key(a4), "provenance 不同也不影响内容 key")
chk(mc.entry_date(entry("x.md", updated="2026-12-05T01:00:00+08:00")) == "2026-12-05", "entry_date 取 updated 前 10 位")
chk(mc.entry_date(entry("x.md", updated="", created="2026-11-02T00:00:00+08:00")) == "2026-11-02", "updated 为空时用 created 兜底")
chk(mc.entry_date(entry("x.md", updated="", created="")) == "", "都没有日期 → 空串")
chk(mc.entry_type(a1) == "episodic" and mc.entry_author(a1) == "dsh", "type/author 解析")
chk(mc.is_bg(a2) and not mc.is_bg(a1), "is_bg 按 author import: 前缀判定")

chk(mc.matches(entry("x.md", updated="2026-12-10T00:00:00+08:00"), since="2026-12-10"), "since 当天包含（>=）")
chk(not mc.matches(entry("x.md", updated="2026-12-09T23:59:59+08:00"), since="2026-12-10"), "since 前一天不含")
chk(not mc.matches(entry("x.md", updated="", created=""), since="2026-12-10"), "无日期 → since 不匹配")
chk(mc.matches(a1, etype="episodic") and not mc.matches(a1, etype="semantic"), "type 精确筛选")
chk(mc.matches(entry("x.md", body="AlphaBETA 项目"), keyword="alphabeta"), "keyword 不分大小写")
chk(not mc.matches(a1, keyword="不存在的词"), "keyword 不命中")
chk(mc.matches(a1), "空筛选恒真")

c = mc.to_copy_p2c(entry("x.md", author="dsh"))
chk(mc.entry_author(c) == "import:personal-copy", "p2c：非 import 作者 → import:personal-copy")
c = mc.to_copy_p2c(entry("x.md", author="import:legacy-batch"))
chk(mc.entry_author(c) == "import:legacy-batch" and c == entry("x.md", author="import:legacy-batch"), "p2c：已是 import:* 原样不动")
c = mc.to_copy_c2p(entry("x.md", author="voice-bridge", provenance=""))
chk(mc.entry_author(c) == "import:cabin", "c2p：author → import:cabin")
chk("provenance: cabin-carry:voice-bridge" in c, "c2p：provenance 追加 cabin-carry:<原 author>")
c = mc.to_copy_c2p(entry("x.md", author="user-direct", provenance="orig-x"))
chk("provenance: orig-x|cabin-carry:user-direct" in c, "c2p：已有 provenance 用 | 追加")
c = mc.to_copy_c2p("---\nname: y\ntype: episodic\n---\n正文\n")
chk("author" not in c and "provenance" not in c, "c2p：无 author/provenance 行时原样不动（不崩）")
chk(mc.content_key(mc.to_copy_c2p(entry("x.md", author="voice-bridge"))) == mc.content_key(entry("x.md", author="voice-bridge")),
    "c2p 改写后内容 key 仍与源一致（幂等比对成立）")

# ============ 2. p2c 计划 ============

src_p2c = {
    "new-dsh.md": entry("new-dsh", author="dsh", updated="2026-12-15T00:00:00+08:00"),
    "new-imp.md": entry("new-imp", author="import:legacy", updated="2026-12-15T00:00:00+08:00"),
    "same.md": entry("same", author="dsh", updated="2026-12-01T00:00:00+08:00"),
    "outdated.md": entry("outdated", author="dsh", body="新版正文", updated="2026-12-01T00:00:00+08:00"),
    "conflict.md": entry("conflict", author="dsh", body="个人版", updated="2026-12-15T00:00:00+08:00"),
}
dst_p2c = {
    "same.md": entry("same", author="import:personal-copy", updated="2026-12-01T00:00:00+08:00"),
    "outdated.md": entry("outdated", author="import:workbuddy-project-memory", body="旧版正文", updated="2026-12-01T00:00:00+08:00"),
    "conflict.md": entry("conflict", author="voice-bridge", body="座舱管家版", updated="2026-12-15T00:00:00+08:00"),
    "only-cabin.md": entry("only-cabin", author="voice-bridge"),
}

pl = mc.build_plan("p2c", src_p2c, dst_p2c)
by = {it["name"]: it for it in pl["items"]}
chk(by["new-dsh.md"]["action"] == "add" and mc.entry_author(by["new-dsh.md"]["new_text"]) == "import:personal-copy",
    "p2c：仅个人新条目 → add 且作者规整 import:personal-copy")
chk(by["new-imp.md"]["action"] == "add" and mc.entry_author(by["new-imp.md"]["new_text"]) == "import:legacy",
    "p2c：已 import:* 的新条目 → add 原样保留作者")
chk(by["same.md"]["action"] == "same", "p2c：同名内容相同（作者不同）→ same")
chk(by["outdated.md"]["action"] == "outdated", "p2c：同名不同 + 座舱背景副本 → 无 --update 记 outdated")
chk(by["conflict.md"]["action"] == "conflict", "p2c：同名不同 + 座舱管家层 → conflict")
chk(by["only-cabin.md"]["action"] == "only-cabin", "p2c：仅座舱条目 → only-cabin")
chk(pl["counts"]["add"] == 2 and pl["counts"]["same"] == 1 and pl["counts"]["outdated"] == 1
    and pl["counts"]["conflict"] == 1 and pl["counts"]["only-cabin"] == 1, "p2c 计划计数正确")

plu = mc.build_plan("p2c", src_p2c, dst_p2c, update=True)
byu = {it["name"]: it for it in plu["items"]}
chk(byu["outdated.md"]["action"] == "update"
    and "新版正文" in byu["outdated.md"]["new_text"]
    and "旧版正文" not in byu["outdated.md"]["new_text"], "p2c --update：背景副本被刷新为个人库当前版")
chk(mc.entry_author(byu["outdated.md"]["new_text"]) == "import:personal-copy", "p2c --update：新文本作者规整")
chk(byu["conflict.md"]["action"] == "conflict", "p2c --update：管家层同名仍 conflict（永不覆盖）")

pls = mc.build_plan("p2c", src_p2c, dst_p2c, since="2026-12-10")
bys = {it["name"]: it for it in pls["items"]}
chk(bys["new-dsh.md"]["action"] == "add" and bys["new-imp.md"]["action"] == "add", "p2c --since：新条目日期命中 → add")
chk(bys["outdated.md"]["action"] == "filtered", "p2c --since：旧日期的 outdated 候选被筛掉")
chk(bys["same.md"]["action"] == "same", "p2c --since：same 结论不受筛选影响")
chk(bys["conflict.md"]["action"] == "conflict", "p2c --since：conflict 结论不受筛选影响")

plt = mc.build_plan("p2c", src_p2c, dst_p2c, etype="semantic")
chk(all(it["action"] == "filtered" for it in plt["items"] if it["name"].startswith("new-")),
    "p2c --type semantic：episodic 新条目全被筛掉")
plk = mc.build_plan("p2c", src_p2c, dst_p2c, keyword="新版正文")
chk(any(it["name"] == "new-dsh.md" and it["action"] == "filtered" for it in plk["items"]),
    "p2c --keyword：不含关键词的新条目被筛掉")
chk(not any(it["name"] == "new-dsh.md" and it["action"] == "add" for it in plk["items"]), "p2c --keyword：无 add")

# ============ 3. c2p 计划 ============

src_c2p = {
    "voice-new.md": entry("voice-new", author="voice-bridge", updated="2026-12-15T00:00:00+08:00"),
    "user-new.md": entry("user-new", etype="semantic", author="user-direct", updated="2026-12-15T00:00:00+08:00"),
    "bg.md": entry("bg", author="import:workbuddy-project-memory"),
    "same.md": entry("same", author="voice-bridge"),
    "conflict.md": entry("conflict", author="voice-bridge", body="座舱版", updated="2026-12-15T00:00:00+08:00"),
}
dst_c2p = {
    "same.md": entry("same", author="import:cabin", provenance="cabin-carry:voice-bridge"),
    "conflict.md": entry("conflict", author="dsh", body="个人版", updated="2026-12-15T00:00:00+08:00"),
    "only-personal.md": entry("only-personal", author="dsh"),
}

pc = mc.build_plan("c2p", src_c2p, dst_c2p)
bc = {it["name"]: it for it in pc["items"]}
chk(bc["bg.md"]["action"] == "bg-skip", "c2p：背景副本 import:* → bg-skip 不反向搬")
chk(bc["voice-new.md"]["action"] == "add" and mc.entry_author(bc["voice-new.md"]["new_text"]) == "import:cabin"
    and "cabin-carry:voice-bridge" in bc["voice-new.md"]["new_text"], "c2p：管家层新条目 → add，作者 import:cabin + provenance 标源")
chk(bc["user-new.md"]["action"] == "add" and "cabin-carry:user-direct" in bc["user-new.md"]["new_text"],
    "c2p：user-direct 口述偏好同样搬 → import:cabin")
chk(bc["same.md"]["action"] == "same", "c2p：同名内容相同（忽略 author/provenance）→ same")
chk(bc["conflict.md"]["action"] == "conflict", "c2p：同名不同 → conflict（个人库优先）")
chk(bc["only-personal.md"]["action"] == "only-personal", "c2p：仅个人条目 → only-personal")
chk(pc["counts"] == {"add": 2, "update": 0, "same": 1, "outdated": 0, "conflict": 1,
                     "filtered": 0, "only-cabin": 0, "only-personal": 1, "bg-skip": 1},
    f"c2p 计划计数正确（{pc['counts']}）")

pcf = mc.build_plan("c2p", src_c2p, dst_c2p, force=True)
bcf = {it["name"]: it for it in pcf["items"]}
chk(bcf["conflict.md"]["action"] == "update" and "座舱版" in bcf["conflict.md"]["new_text"],
    "c2p --force：冲突条目用座舱版覆盖个人库")
chk(mc.entry_author(bcf["conflict.md"]["new_text"]) == "import:cabin", "c2p --force 覆盖后的作者规整")

pcs = mc.build_plan("c2p", src_c2p, dst_c2p, since="2026-12-20")
bcs = {it["name"]: it for it in pcs["items"]}
chk(bcs["voice-new.md"]["action"] == "filtered" and bcs["conflict.md"]["action"] == "filtered",
    "c2p --since：日期不命中的 add/conflict 候选被筛掉")
chk(bcs["same.md"]["action"] == "same" and bcs["bg.md"]["action"] == "bg-skip", "c2p --since：same/bg-skip 不受筛选影响")

# ============ 4. 落盘 apply（临时目录） ============

tmp = tempfile.mkdtemp(prefix="memcarry_")
try:
    pdir = os.path.join(tmp, "personal")
    cdir = os.path.join(tmp, "cabin")
    write_store(pdir, dst_c2p)      # 个人库有 same/conflict/only-personal
    write_store(cdir, src_c2p)      # 座舱库有 voice-new/user-new/bg/same/conflict
    n_before_p = len(os.listdir(os.path.join(pdir, "store")))
    n_before_c = len(os.listdir(os.path.join(cdir, "store")))

    # p2c：座舱源 = 个人库（dst_c2p 作个人源→ 这里用 p2c 把个人库的 dsh/import:cabin 条目搬进座舱）
    p2c_plan = mc.build_plan("p2c", mc.load_store(os.path.join(pdir, "store")),
                             mc.load_store(os.path.join(cdir, "store")))
    res = mc.apply_plan(p2c_plan, cdir, rebuild=False, now=1734740000)
    chk(res["error"] is None and len(res["written"]) == p2c_plan["counts"]["add"] + p2c_plan["counts"]["update"],
        f"apply p2c：写入条数 = add+update（{len(res['written'])}）")
    chk(bool(res["backup"]) and os.path.isdir(res["backup"]), "apply p2c：备份目录已建")
    chk(len(os.listdir(res["backup"])) == n_before_c, "apply p2c：备份含目标 store 全部原文件")
    after = mc.load_store(os.path.join(cdir, "store"))
    added = [it["name"] for it in p2c_plan["items"] if it["action"] == "add"]
    chk(all(n in after for n in added), "apply p2c：计划里 add 的文件全部已写入")
    # 具体检查 p2c 写入内容：only-personal.md（dsh）→ 座舱背景副本作者 import:personal-copy
    chk("only-personal.md" in after and mc.entry_author(after["only-personal.md"]) == "import:personal-copy",
        "apply p2c：新条目写进座舱且作者规整 import:personal-copy")
    chk("conflict.md" in after and "座舱版" in after["conflict.md"],
        "apply p2c：座舱原有 conflict.md（座舱版）未被改动")
    chk("bg.md" in after and "bg" in after["bg.md"], "apply p2c：座舱原有 bg.md 未被改动")
    chk(len(os.listdir(os.path.join(pdir, "store"))) == n_before_p, "apply p2c：源库（个人库）一个文件没动")

    # 幂等：同输入再 plan → 无 add/update
    again = mc.build_plan("p2c", mc.load_store(os.path.join(pdir, "store")),
                          mc.load_store(os.path.join(cdir, "store")))
    chk(again["counts"]["add"] == 0 and again["counts"]["update"] == 0,
        "p2c 幂等：再跑无新增/更新动作")
    res2 = mc.apply_plan(again, cdir, rebuild=False, now=1734740001)
    chk(res2["written"] == [] and res2["backup"] is None, "幂等空计划：不建备份不写文件")

    # c2p：座舱 → 个人
    c2p_plan = mc.build_plan("c2p", mc.load_store(os.path.join(cdir, "store")),
                             mc.load_store(os.path.join(pdir, "store")))
    res3 = mc.apply_plan(c2p_plan, pdir, rebuild=False, now=1734740002)
    chk(res3["error"] is None and len(res3["written"]) == c2p_plan["counts"]["add"], "apply c2p：写入 = add")
    after_p = mc.load_store(os.path.join(pdir, "store"))
    chk("voice-new.md" in after_p and mc.entry_author(after_p["voice-new.md"]) == "import:cabin"
        and "cabin-carry:voice-bridge" in after_p["voice-new.md"],
        "apply c2p：管家层条目写进个人库并标 import:cabin/provenance")
    chk("conflict.md" in after_p and "个人版" in after_p["conflict.md"], "apply c2p：个人库同名冲突文件未被覆盖")
    chk("bg.md" not in after_p, "apply c2p：背景副本没有反向写进个人库")

    # 再跑幂等
    c2p_again = mc.build_plan("c2p", mc.load_store(os.path.join(cdir, "store")),
                              mc.load_store(os.path.join(pdir, "store")))
    chk(c2p_again["counts"]["add"] == 0, "c2p 幂等：再跑无新增")

    # rebuild 调用（假 mem.py）
    argfile = os.path.join(tmp, "rebuild_args.json")
    fake_mem = os.path.join(tmp, "fake_mem.py")
    with open(fake_mem, "w", encoding="utf-8") as f:
        f.write("import sys, json\n")
        f.write("open(%r, 'w', encoding='utf-8').write(json.dumps(sys.argv[1:]))\n" % argfile)
        f.write("print('fake rebuild ok')\n")
    plan_rb = mc.build_plan("p2c", {"r1.md": entry("r1", author="dsh")}, {})
    res_rb = mc.apply_plan(plan_rb, cdir, rebuild=True, mem_py=fake_mem)
    args = json.load(open(argfile, encoding="utf-8")) if os.path.exists(argfile) else []
    chk(res_rb["rebuild"] and res_rb["rebuild"]["rc"] == 0, "apply rebuild：假 mem.py 返回 rc=0")
    chk(args[:1] == ["rebuild"] and "--data-dir" in args and args[args.index("--data-dir") + 1] == cdir,
        f"apply rebuild：调用 mem.py rebuild --data-dir <目标>（{args}）")

    # 备份失败 → 一条不写
    tmp2 = os.path.join(tmp, "t2")
    os.makedirs(os.path.join(tmp2, "store"))
    with open(os.path.join(tmp2, "store", "keep.md"), "w", encoding="utf-8") as f:
        f.write(entry("keep"))
    with open(os.path.join(tmp2, "carry-backup"), "w", encoding="utf-8") as f:  # 占位成文件让 copytree 失败
        f.write("x")
    plan_b = mc.build_plan("p2c", {"n1.md": entry("n1", author="dsh")}, {})
    res_b = mc.apply_plan(plan_b, tmp2, rebuild=False)
    chk(bool(res_b["error"]) and res_b["written"] == [], "备份失败：报错且一条不写")
    chk(not os.path.exists(os.path.join(tmp2, "store", "n1.md")), "备份失败：目标目录里确实没多出文件")

    # ============ 5. CLI ============
    py = sys.executable
    script = os.path.join(HERE, "mem_carry.py")
    cli_p = os.path.join(tmp, "cli_p")
    cli_c = os.path.join(tmp, "cli_c")
    write_store(cli_p, {
        "p-only.md": entry("p-only", author="dsh", updated="2026-12-15T00:00:00+08:00"),
        "p-same.md": entry("p-same", author="dsh"),
        "p-sem.md": entry("p-sem", etype="semantic", author="dsh", updated="2026-12-15T00:00:00+08:00"),
    })
    write_store(cli_c, {
        "p-same.md": entry("p-same", author="import:personal-copy"),
        "c-voice.md": entry("c-voice", author="voice-bridge", updated="2026-12-15T00:00:00+08:00"),
        "c-bg.md": entry("c-bg", author="import:legacy"),
    })
    env = dict(os.environ, FREEFALL_PERSONAL_DATA=cli_p, FREEFALL_CABIN_DATA=cli_c, PYTHONIOENCODING="utf-8")

    def run_cli(*args):
        r = subprocess.run([py, script, *args], capture_output=True, text=True,
                           encoding="utf-8", cwd=HERE, env=env, timeout=60)
        return r.returncode, r.stdout, r.stderr

    rc, out, err = run_cli("status", "--json")
    st = json.loads(out)
    chk(rc == 0 and st["personal"]["total"] == 3 and st["cabin"]["total"] == 3, "CLI status --json：两库条数")
    chk(st["only_personal"]["count"] == 2 and st["only_cabin"]["count"] == 2 and st["same"] == 1,
        "CLI status --json：差异计数（仅个人 2 / 仅座舱 2 / 相同 1）")
    chk(st["c2p"]["addable"] == 1 and st["c2p"]["bg_skipped"] == 1, "CLI status --json：可搬估算（管家层 1 / 背景跳过 1）")

    rc, out, err = run_cli("personal-to-cabin", "--json")
    plj = json.loads(out)
    chk(rc == 0 and plj["counts"]["add"] == 2 and plj["applied"] is None, "CLI p2c --json：计划 add=2 且未落盘")
    chk(sum(1 for it in plj["items"] if it["action"] == "add") == plj["counts"]["add"]
        and all("new_text" not in it for it in plj["items"]), "CLI --json：items 与 counts 一致且不含 new_text 全文")
    chk(len(os.listdir(os.path.join(cli_c, "store"))) == 3, "CLI 默认 dry-run：座舱库文件数没变")

    rc, out, err = run_cli("personal-to-cabin", "--apply", "--no-rebuild")
    chk(rc == 0 and "[dry-run]" not in out and "[落盘]" in out, "CLI p2c --apply：落盘输出")
    chk(os.path.exists(os.path.join(cli_c, "store", "p-only.md"))
        and mc.entry_author(open(os.path.join(cli_c, "store", "p-only.md"), encoding="utf-8").read()) == "import:personal-copy",
        "CLI p2c --apply：新文件写入并规整作者")
    chk(os.path.isdir(os.path.join(cli_c, "carry-backup")), "CLI p2c --apply：已建 carry-backup")
    rc, out, err = run_cli("personal-to-cabin", "--json")
    chk(json.loads(out)["counts"]["add"] == 0, "CLI 再跑：add=0（幂等）")

    rc, out, err = run_cli("cabin-to-personal", "--apply", "--since", "2026-12-10", "--no-rebuild")
    chk(rc == 0 and os.path.exists(os.path.join(cli_p, "store", "c-voice.md"))
        and not os.path.exists(os.path.join(cli_p, "store", "c-bg.md")),
        "CLI c2p --apply --since：只搬管家层、背景副本不反向搬")
    chk(mc.entry_author(open(os.path.join(cli_p, "store", "c-voice.md"), encoding="utf-8").read()) == "import:cabin",
        "CLI c2p --apply：个人库侧作者 import:cabin")

    rc, out, err = run_cli("personal-to-cabin", "--since", "2026/12/01")
    chk(rc == 2, f"CLI --since 非法格式 → 退出码 2（实际 {rc}）")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
