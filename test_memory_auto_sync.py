"""add-memory-auto-sync 单测：记忆定期自动同步（配置/锁/审计/add-only/失败/并发/CLI）。

全部用临时目录造两库 + 临时同步状态目录，不读不写真实 ~/.letme-remember 与 ~/.freefall-bridge。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import mem_carry as mc
import mem_sync as ms

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += (not cond)


def entry(name, *, etype="episodic", author="dsh", abstract="摘要", body="正文",
          updated="2026-12-15T10:00:00+08:00", created=None, provenance=""):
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


def snapshot(root):
    out = {}
    sd = os.path.join(root, "store")
    if not os.path.isdir(sd):
        return out
    for fn in sorted(os.listdir(sd)):
        p = os.path.join(sd, fn)
        if os.path.isfile(p):
            with open(p, "rb") as f:
                out[fn] = f.read()
    return out


def backup_dirs(root):
    d = os.path.join(root, "carry-backup")
    if not os.path.isdir(d):
        return []
    return sorted(x for x in os.listdir(d) if os.path.isdir(os.path.join(d, x)))


def make_banks(root):
    """两库夹具：p2c add1/same1/outdated1/conflict1；c2p add1/bg-skip3/conflict2。"""
    pdir = os.path.join(root, "personal")
    cdir = os.path.join(root, "cabin")
    write_store(pdir, {
        "new-from-personal.md": entry("new-from-personal", author="dsh", body="个人新条"),
        "same.md": entry("same", author="dsh", body="一样内容"),
        "outdated.md": entry("outdated", author="dsh", body="新个人版"),
        "butler-conflict.md": entry("butler-conflict", author="dsh", body="个人版"),
        "c2p-conflict.md": entry("c2p-conflict", author="dsh", body="个人版"),
    })
    write_store(cdir, {
        "same.md": entry("same", author="import:personal-copy", body="一样内容"),
        "outdated.md": entry("outdated", author="import:personal-copy", body="旧座舱副本"),
        "butler-conflict.md": entry("butler-conflict", author="voice-bridge", body="座舱管家版"),
        "c-butler-new.md": entry("c-butler-new", author="voice-bridge", body="座舱新管家条"),
        "c-bg-only.md": entry("c-bg-only", author="import:legacy", body="座舱背景条"),
        "c2p-conflict.md": entry("c2p-conflict", author="voice-bridge", body="座舱版"),
    })
    return pdir, cdir


TMP = tempfile.mkdtemp(prefix="mem-sync-test-")
try:
    # ============ 1. 配置 ============
    d0 = ms.validate_config({})
    chk(d0["interval_min"] == 30 and d0["directions"] == "both" and d0["auto_apply"] == "off",
        "配置：默认 interval 30 / directions both / auto_apply off")
    chk(d0["since"] == "" and d0["etype"] == "" and d0["keyword"] == ""
        and d0["quiet_start"] == "" and d0["quiet_end"] == "", "配置：默认筛选与静默时段为空")

    empty_proj = os.path.join(TMP, "empty_proj")
    os.makedirs(empty_proj)
    c0 = ms.load_config(project_dir=empty_proj, sync_dir=os.path.join(TMP, "no_sync_dir"))
    chk(c0 == ms.validate_config({}), "配置：找不到文件 → 全默认")

    sync_toml = os.path.join(TMP, "sync.sample.toml")
    with open(sync_toml, "w", encoding="utf-8") as f:
        f.write('interval_min = 15\ndirections = "p2c"\nauto_apply = "add-only"\n'
                'type = "semantic"\nkeyword = "外键"\nsince = "2026-12-01"\n'
                'quiet_start = "23:00"\nquiet_end = "07:00"\n')
    c1 = ms.load_config(path=sync_toml)
    chk(c1["interval_min"] == 15 and c1["directions"] == "p2c" and c1["auto_apply"] == "add-only"
        and c1["etype"] == "semantic" and c1["keyword"] == "外键" and c1["since"] == "2026-12-01"
        and c1["quiet_start"] == "23:00" and c1["quiet_end"] == "07:00",
        "配置：sync.toml 顶层字段读取（含 type→etype）")

    proj_sync = os.path.join(TMP, "proj_sync")
    os.makedirs(proj_sync)
    with open(os.path.join(proj_sync, "sync.toml"), "w", encoding="utf-8") as f:
        f.write('interval_min = 20\nauto_apply = "off"\n')
    cp1 = ms.load_config(project_dir=proj_sync)
    chk(cp1["interval_min"] == 20 and cp1["auto_apply"] == "off", "配置：项目目录 sync.toml 优先")

    # bridge.toml [sync] 表（无 sync.toml 时）
    proj_bridge = os.path.join(TMP, "proj_bridge")
    os.makedirs(proj_bridge)
    with open(os.path.join(proj_bridge, "bridge.toml"), "w", encoding="utf-8") as f:
        f.write('wake = ["电脑"]\n[sync]\ninterval_min = 45\ndirections = "c2p"\n'
                'auto_apply = "add-only"\n')
    cb = ms.load_config(project_dir=proj_bridge)
    chk(cb["interval_min"] == 45 and cb["directions"] == "c2p" and cb["auto_apply"] == "add-only",
        "配置：bridge.toml [sync] 表读取")

    # sync_dir/sync.toml 兜底
    sdir_cfg = os.path.join(TMP, "sync_dir_cfg")
    os.makedirs(sdir_cfg)
    with open(os.path.join(sdir_cfg, "sync.toml"), "w", encoding="utf-8") as f:
        f.write('interval_min = 25\ndirections = "c2p"\n')
    cs = ms.load_config(project_dir=empty_proj, sync_dir=sdir_cfg)
    chk(cs["interval_min"] == 25 and cs["directions"] == "c2p", "配置：sync_dir/sync.toml 兜底")

    for bad_label, bad in [
        ("interval_min=0", {"interval_min": 0}),
        ("interval_min=-5", {"interval_min": -5}),
        ('interval_min="30"', {"interval_min": "30"}),
        ("interval_min=True", {"interval_min": True}),
        ('directions="up"', {"directions": "up"}),
        ('auto_apply="all"', {"auto_apply": "all"}),
        ('type="foo"', {"etype": "foo"}),
        ('since="2026/12/01"', {"since": "2026/12/01"}),
        ('quiet_start 缺 quiet_end', {"quiet_start": "23:00"}),
        ('quiet_end 缺 quiet_start', {"quiet_end": "07:00"}),
        ('quiet 非法 HH:MM', {"quiet_start": "25:00", "quiet_end": "07:00"}),
    ]:
        caught = False
        try:
            ms.validate_config(bad)
        except ms.ConfigError:
            caught = True
        chk(caught, f"配置校验：{bad_label} → ConfigError")

    caught = False
    try:
        ms.load_config(path=os.path.join(TMP, "not_exist.toml"))
    except ms.ConfigError:
        caught = True
    chk(caught, "配置：显式 --config 文件不存在 → ConfigError")

    class NS:
        pass
    ns = NS()
    ns.interval_min = 10
    ns.directions = "c2p"
    ns.apply_mode = "add-only"
    ns.since = None
    ns.etype = None
    ns.keyword = None
    ns.quiet_start = None
    ns.quiet_end = None
    cm = ms.merge_cli(c1, ns)
    chk(cm["interval_min"] == 10 and cm["directions"] == "c2p" and cm["auto_apply"] == "add-only"
        and cm["since"] == "2026-12-01" and cm["etype"] == "semantic",
        "配置：CLI 显式覆盖文件、未给的保留文件值")
    caught = False
    try:
        ns.interval_min = 0
        ms.merge_cli(c1, ns)
    except ms.ConfigError:
        caught = True
    chk(caught, "配置：CLI --interval-min 0 → ConfigError")
    chk(ms.directions_of({"directions": "both"}) == ["p2c", "c2p"]
        and ms.directions_of({"directions": "p2c"}) == ["p2c"]
        and ms.directions_of({"directions": "c2p"}) == ["c2p"], "配置：direction 展开")

    # ============ 2. 静默时段 ============
    t_noon = time.mktime((2026, 12, 20, 12, 0, 0, 0, 0, -1))
    t_2330 = time.mktime((2026, 12, 20, 23, 30, 0, 0, 0, -1))
    t_0659 = time.mktime((2026, 12, 21, 6, 59, 0, 0, 0, -1))
    t_0700 = time.mktime((2026, 12, 21, 7, 0, 0, 0, 0, -1))
    t_0900 = time.mktime((2026, 12, 20, 9, 0, 0, 0, 0, -1))
    t_1700 = time.mktime((2026, 12, 20, 17, 0, 0, 0, 0, -1))
    chk(ms.in_quiet_hours(t_2330, "23:00", "07:00") and ms.in_quiet_hours(t_0659, "23:00", "07:00"),
        "静默时段：跨午夜 23:30/06:59 在内")
    chk(not ms.in_quiet_hours(t_0700, "23:00", "07:00")
        and not ms.in_quiet_hours(t_noon, "23:00", "07:00"), "静默时段：跨午夜 07:00/12:00 在外")
    t_0859 = time.mktime((2026, 12, 20, 8, 59, 0, 0, 0, -1))
    chk(ms.in_quiet_hours(t_noon, "09:00", "17:00") and ms.in_quiet_hours(t_0900, "09:00", "17:00")
        and not ms.in_quiet_hours(t_0859, "09:00", "17:00")
        and not ms.in_quiet_hours(t_1700, "09:00", "17:00"), "静默时段：同日窗口左闭右开")
    chk(not ms.in_quiet_hours(t_noon, "", ""), "静默时段：留空不启用")

    # ============ 3. 文件锁 ============
    sdir_lock = os.path.join(TMP, "lock_dir")
    lk = ms.SyncLock(sdir_lock)
    chk(lk.acquire() and os.path.isfile(os.path.join(sdir_lock, ".lock")), "锁：首次获取成功并建 .lock")
    lk2 = ms.SyncLock(sdir_lock)
    chk(not lk2.acquire() and "占用" in lk2.note, "锁：同进程第二实例抢锁失败")
    lk.release()
    chk(not os.path.exists(os.path.join(sdir_lock, ".lock")), "锁：释放后删掉 .lock")
    lk3 = ms.SyncLock(sdir_lock)
    chk(lk3.acquire(), "锁：释放后可再获取")
    lk3.release()

    # 死进程残留锁可回收
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    dead_pid = p.pid
    os.makedirs(sdir_lock, exist_ok=True)
    with open(os.path.join(sdir_lock, ".lock"), "w", encoding="utf-8") as f:
        f.write(json.dumps({"pid": dead_pid, "ts": time.time()}))
    lk_dead = ms.SyncLock(sdir_lock)
    chk(not ms._pid_alive(dead_pid), f"锁：已退出进程 pid={dead_pid} 判死")
    chk(lk_dead.acquire(), "锁：死进程残留锁被回收（不永久阻塞）")
    lk_dead.release()

    # 过期锁可回收
    with open(os.path.join(sdir_lock, ".lock"), "w", encoding="utf-8") as f:
        f.write(json.dumps({"pid": os.getpid(), "ts": time.time()}))
    old = time.time() - 3600
    os.utime(os.path.join(sdir_lock, ".lock"), (old, old))
    lk_old = ms.SyncLock(sdir_lock, stale_sec=60)
    chk(lk_old.acquire(), "锁：超过 stale_sec 的残留锁被回收")
    lk_old.release()

    # 活进程（自己）当前锁不可抢
    with open(os.path.join(sdir_lock, ".lock"), "w", encoding="utf-8") as f:
        f.write(json.dumps({"pid": os.getpid(), "ts": time.time()}))
    lk_live = ms.SyncLock(sdir_lock, stale_sec=9999)
    chk(not lk_live.acquire(), "锁：活进程持有的锁不被回收")
    os.remove(os.path.join(sdir_lock, ".lock"))

    # ============ 4. run_once：默认 off 不写盘 ============
    bank1 = os.path.join(TMP, "bank1")
    p1, c1d = make_banks(bank1)
    s1 = os.path.join(TMP, "sync1")
    before_p, before_c = snapshot(p1), snapshot(c1d)
    notified = []

    def fake_notify(title, msg, kind="warn"):
        notified.append((title, msg, kind))

    now1 = time.mktime((2026, 12, 20, 12, 0, 0, 0, 0, -1))
    out1 = ms.run_once(ms.validate_config({}), now=now1, personal=p1, cabin=c1d,
                       sync_dir=s1, notify_fn=fake_notify)
    chk(out1["ok"] and out1["ts"].startswith("2026-12-20T") and out1["quiet"] is False,
        "off：run_once ok、时间戳为本地 ISO")
    chk(len(out1["results"]) == 2 and [r["direction"] for r in out1["results"]] == ["p2c", "c2p"],
        "off：默认 both 处理两方向")
    rp = out1["results"][0]["counts"]
    chk(rp["add"] == 1 and rp["same"] == 1 and rp["outdated"] == 1 and rp["conflict"] == 2
        and rp["only-cabin"] == 2,
        f"off：p2c 计数 add1/same1/outdated1/conflict2/only-cabin2（{rp}）")
    rc2 = out1["results"][1]["counts"]
    chk(rc2["add"] == 1 and rc2["bg-skip"] == 3 and rc2["conflict"] == 2 and rc2["only-personal"] == 1,
        f"off：c2p 计数 add1/bg-skip3/conflict2/only-personal1（{rc2}）")
    chk(all(r["applied"] is False and r["written"] == [] and r["error"] == ""
            and r["skipped"] == "dry-run" for r in out1["results"]),
        "off：两方向 applied=False / written=[] / error 空 / skipped=dry-run")
    chk(snapshot(p1) == before_p and snapshot(c1d) == before_c, "off：两库 store 一个字节未变")
    chk(backup_dirs(p1) == [] and backup_dirs(c1d) == [], "off：未建 carry-backup")
    aud1 = ms.read_audit(s1)
    chk(len(aud1) == 2 and aud1[0]["direction"] == "p2c" and aud1[1]["direction"] == "c2p",
        "off：审计追加两条（每方向一条）")
    chk(all(k in aud1[0] for k in ("ts", "direction", "counts", "applied", "written", "error")),
        "off：审计字段 ts/direction/counts/applied/written/error 齐全")
    chk(any("冲突" in a for a in out1["alerts"]) and any("待刷新" in a for a in out1["alerts"]),
        "off：alerts 显式列出冲突与待刷新")
    chk(len(notified) == 1 and notified[0][2] == "warn" and "冲突" in notified[0][1],
        "off：notify_fn 提醒出口被调用一次且带冲突")
    att = {r["direction"]: r.get("attention") or [] for r in out1["results"]}
    chk(any(x["action"] == "conflict" and x["name"] == "butler-conflict.md" for x in att["p2c"])
        and any(x["action"] == "outdated" and x["name"] == "outdated.md" for x in att["p2c"]),
        "off：审计 attention 列出冲突/待刷新条目名")

    # 静默时段：只出计划不写盘
    bank_q = os.path.join(TMP, "bank_q")
    pq, cq = make_banks(bank_q)
    sq = os.path.join(TMP, "sync_q")
    bpq, bcq = snapshot(pq), snapshot(cq)
    cfg_q = ms.validate_config({"auto_apply": "add-only", "quiet_start": "00:00", "quiet_end": "23:59"})
    out_q = ms.run_once(cfg_q, now=now1, personal=pq, cabin=cq, sync_dir=sq, rebuild=False)
    chk(out_q["quiet"] is True and all(r["skipped"] == "quiet" and r["written"] == []
                                       and r["applied"] is False for r in out_q["results"]),
        "静默时段：add-only 也不写盘，skipped=quiet")
    chk(snapshot(pq) == bpq and snapshot(cq) == bcq and backup_dirs(pq) == [] and backup_dirs(cq) == [],
        "静默时段：两库与备份目录都没动")

    # 干净两库：无变更 → 不提醒
    bank_clean = os.path.join(TMP, "bank_clean")
    pcl, ccl = os.path.join(bank_clean, "p"), os.path.join(bank_clean, "c")
    write_store(pcl, {"a.md": entry("a", author="dsh", body="一致")})
    write_store(ccl, {"a.md": entry("a", author="import:personal-copy", body="一致")})
    notified2 = []
    out_cl = ms.run_once(ms.validate_config({}), now=now1, personal=pcl, cabin=ccl,
                         sync_dir=os.path.join(TMP, "sync_clean"),
                         notify_fn=lambda *a: notified2.append(a))
    chk(out_cl["alerts"] == [] and notified2 == [], "干净库：无冲突/待刷新/失败 → 不触发提醒")
    chk(any(r["skipped"] == "dry-run" for r in out_cl["results"]), "干净库 off：仍为 dry-run")

    # ============ 5. add-only：只写 add，不碰 update/conflict ============
    bank2 = os.path.join(TMP, "bank2")
    p2, c2 = make_banks(bank2)
    s2 = os.path.join(TMP, "sync2")
    cfg_ao = ms.validate_config({"auto_apply": "add-only"})
    out2 = ms.run_once(cfg_ao, now=now1, personal=p2, cabin=c2, sync_dir=s2, rebuild=False)
    chk(out2["ok"] and not any("失败" in a for a in out2["alerts"]), "add-only：run_once ok")
    r2p = out2["results"][0]
    r2c = out2["results"][1]
    chk(r2p["applied"] is True and r2p["written"] == ["new-from-personal.md"] and r2p["error"] == "",
        "add-only：p2c 只写 add（new-from-personal.md）")
    chk(r2c["applied"] is True and r2c["written"] == ["c-butler-new.md"] and r2c["error"] == "",
        "add-only：c2p 只写 add（c-butler-new.md）")
    sp2, sc2 = snapshot(p2), snapshot(c2)
    chk("new-from-personal.md" in sc2
        and mc.entry_author(sc2["new-from-personal.md"].decode("utf-8")) == "import:personal-copy",
        "add-only：p2c 新条进座舱并规整 author=import:personal-copy")
    chk("c-butler-new.md" in sp2
        and mc.entry_author(sp2["c-butler-new.md"].decode("utf-8")) == "import:cabin",
        "add-only：c2p 新条进个人库并规整 author=import:cabin")
    chk("旧座舱副本" in sc2["outdated.md"].decode("utf-8")
        and "旧座舱副本" in snapshot(c1d)["outdated.md"].decode("utf-8"),
        "add-only：outdated 不自动刷新（仍为旧座舱副本）")
    chk("座舱管家版" in sc2["butler-conflict.md"].decode("utf-8")
        and "个人版" in sp2["butler-conflict.md"].decode("utf-8"),
        "add-only：p2c 管家层冲突原样保留")
    chk("个人版" in sp2["c2p-conflict.md"].decode("utf-8")
        and "座舱版" in sc2["c2p-conflict.md"].decode("utf-8"),
        "add-only：c2p 同名冲突原样保留（个人库优先）")
    chk("c-bg-only.md" not in sp2, "add-only：c2p 背景副本不反向搬")
    chk(len(backup_dirs(c2)) == 1 and len(backup_dirs(p2)) == 1, "add-only：两目标库各建 1 个备份目录")
    aud2 = ms.read_audit(s2)
    chk(len(aud2) == 2 and aud2[0]["applied"] is True and aud2[0]["written"] == ["new-from-personal.md"]
        and aud2[1]["applied"] is True and aud2[1]["written"] == ["c-butler-new.md"],
        "add-only：审计记录 applied/written")
    chk(any("冲突" in a for a in out2["alerts"]) and any("待刷新" in a for a in out2["alerts"]),
        "add-only：冲突与待刷新仍进 alerts（未自动处理）")

    # 幂等：第二轮零写入、不建新备份
    before_p2, before_c2 = snapshot(p2), snapshot(c2)
    out2b = ms.run_once(cfg_ao, now=now1 + 60, personal=p2, cabin=c2, sync_dir=s2, rebuild=False)
    chk(all(r["skipped"] == "no-change" and r["written"] == [] and r["applied"] is False
            and r["counts"]["add"] == 0 for r in out2b["results"]),
        "幂等：第二轮 add=0 → skipped=no-change、written=[]、applied=False")
    chk(snapshot(p2) == before_p2 and snapshot(c2) == before_c2
        and len(backup_dirs(p2)) == 1 and len(backup_dirs(c2)) == 1,
        "幂等：库不变、未建新备份目录")
    aud2b = ms.read_audit(s2)
    chk(len(aud2b) == 4 and aud2b[2]["counts"]["add"] == 0 and aud2b[3]["counts"]["add"] == 0,
        "幂等：审计继续追加（共 4 条，后两条 add=0）")

    # 方向单选
    bank3 = os.path.join(TMP, "bank3")
    p3, c3 = make_banks(bank3)
    out3 = ms.run_once(ms.validate_config({"auto_apply": "add-only", "directions": "p2c"}),
                       now=now1, personal=p3, cabin=c3, sync_dir=os.path.join(TMP, "sync3"),
                       rebuild=False)
    chk(len(out3["results"]) == 1 and out3["results"][0]["direction"] == "p2c"
        and "new-from-personal.md" in snapshot(c3) and "c-butler-new.md" not in snapshot(p3),
        "方向单选：directions=p2c 只处理个人→座舱")

    # 筛选：since 过滤掉旧条目
    bank4 = os.path.join(TMP, "bank4")
    p4, c4 = make_banks(bank4)
    out4 = ms.run_once(ms.validate_config({"directions": "p2c", "since": "2026-12-20"}),
                       now=now1, personal=p4, cabin=c4, sync_dir=os.path.join(TMP, "sync4"))
    r4 = out4["results"][0]["counts"]
    chk(r4["add"] == 0 and r4["outdated"] == 0 and r4["filtered"] >= 2,
        f"筛选：since=2026-12-20 把 12-15 的 add/outdated 筛掉（{r4}）")
    bank4b = os.path.join(TMP, "bank4b")
    p4b, c4b = make_banks(bank4b)
    out4b = ms.run_once(ms.validate_config({"directions": "p2c", "etype": "semantic"}),
                        now=now1, personal=p4b, cabin=c4b, sync_dir=os.path.join(TMP, "sync4b"))
    chk(out4b["results"][0]["counts"]["add"] == 0
        and out4b["results"][0]["counts"]["filtered"] == 2,
        "筛选：type=semantic 筛掉 episodic 候选（add/outdated 均 filtered）")

    # ============ 6. 写入失败可追溯 ============
    bank5 = os.path.join(TMP, "bank5")
    p5, c5 = make_banks(bank5)
    s5 = os.path.join(TMP, "sync5")
    bp5, bc5 = snapshot(p5), snapshot(c5)

    def fail_apply(plan, target, rebuild=True):
        return {"written": [], "backup": None, "rebuild": None,
                "error": "备份失败，未写任何文件：mock 故障"}

    out5 = ms.run_once(cfg_ao, now=now1, personal=p5, cabin=c5, sync_dir=s5,
                       apply_fn=fail_apply)
    chk(out5["ok"] is False and all(r["error"].startswith("备份失败") and r["applied"] is False
                                    and r["written"] == [] for r in out5["results"]),
        "写失败：ok=False、error 非空、applied=False、written=[]")
    chk(snapshot(p5) == bp5 and snapshot(c5) == bc5 and backup_dirs(p5) == [] and backup_dirs(c5) == [],
        "写失败：两库与备份目录都没动")
    aud5 = ms.read_audit(s5)
    chk(len(aud5) == 2 and all(r["error"].startswith("备份失败") and r["written"] == [] for r in aud5),
        "写失败：审计 error 非空且 written=[]")
    chk(any("写入失败" in a for a in out5["alerts"]), "写失败：alerts 带写入失败")
    chk(not os.path.exists(os.path.join(s5, ".lock")), "写失败：锁已释放（无残留 .lock）")

    def boom_apply(plan, target, rebuild=True):
        raise RuntimeError("模拟异常")

    bank6 = os.path.join(TMP, "bank6")
    p6, c6 = make_banks(bank6)
    s6 = os.path.join(TMP, "sync6")
    bp6, bc6 = snapshot(p6), snapshot(c6)
    out6 = ms.run_once(cfg_ao, now=now1, personal=p6, cabin=c6, sync_dir=s6, apply_fn=boom_apply)
    chk(out6["ok"] is False and all("RuntimeError" in r["error"] and r["written"] == []
                                    for r in out6["results"]),
        "异常：apply_fn 抛错被捕获、记入 error、written=[]")
    chk(snapshot(p6) == bp6 and snapshot(c6) == bc6 and not os.path.exists(os.path.join(s6, ".lock")),
        "异常：未写库且锁已释放")

    def rb_fail(plan, target, rebuild=True):
        return {"written": ["new-from-personal.md"], "backup": "/tmp/fake",
                "rebuild": {"rc": 1, "out": "", "err": "rebuild 炸了"}, "error": None}

    bank7 = os.path.join(TMP, "bank7")
    p7, c7 = make_banks(bank7)
    s7 = os.path.join(TMP, "sync7")
    out7 = ms.run_once(cfg_ao, now=now1, personal=p7, cabin=c7, sync_dir=s7, apply_fn=rb_fail)
    chk(out7["ok"] is False and "rebuild rc=1" in out7["results"][0]["error"]
        and "rebuild 炸了" in out7["results"][0]["error"], "rebuild 失败：error 带 rc 与输出")

    # ============ 7. 锁互斥（run_once） ============
    bank8 = os.path.join(TMP, "bank8")
    p8, c8 = make_banks(bank8)
    s8 = os.path.join(TMP, "sync8")
    bp8, bc8 = snapshot(p8), snapshot(c8)
    held = ms.SyncLock(s8)
    chk(held.acquire(), "互斥：先占住锁")
    out8 = ms.run_once(cfg_ao, now=now1, personal=p8, cabin=c8, sync_dir=s8, rebuild=False)
    chk(out8["ok"] is True and all(r["skipped"] == "locked" and r["written"] == []
                                   and r["applied"] is False for r in out8["results"]),
        "互斥：锁被占 → 两方向都 skipped=locked、不写盘")
    chk(snapshot(p8) == bp8 and snapshot(c8) == bc8 and backup_dirs(p8) == [] and backup_dirs(c8) == [],
        "互斥：库未变、未建备份")
    aud8 = ms.read_audit(s8)
    chk(len(aud8) == 2 and all(r["skipped"] == "locked" for r in aud8), "互斥：审计记录 skipped=locked")
    chk(os.path.isfile(os.path.join(s8, ".lock")), "互斥：抢锁失败不得删别人的锁")
    chk(any("锁被占用" in a for a in out8["alerts"]), "互斥：alerts 带锁被占用")
    held.release()

    # 过期残留锁在 run_once 里被回收并正常写
    bank9 = os.path.join(TMP, "bank9")
    p9, c9 = make_banks(bank9)
    s9 = os.path.join(TMP, "sync9")
    os.makedirs(s9, exist_ok=True)
    with open(os.path.join(s9, ".lock"), "w", encoding="utf-8") as f:
        f.write(json.dumps({"pid": os.getpid(), "ts": time.time()}))
    old = time.time() - 3600
    os.utime(os.path.join(s9, ".lock"), (old, old))
    out9 = ms.run_once(cfg_ao, now=now1, personal=p9, cabin=c9, sync_dir=s9, rebuild=False,
                       lock_stale_sec=60)
    chk(out9["results"][0]["written"] == ["new-from-personal.md"]
        and out9["results"][1]["written"] == ["c-butler-new.md"]
        and not os.path.exists(os.path.join(s9, ".lock")),
        "互斥：过期残留锁被回收后正常写并释放")

    # ============ 8. 审计轮转 ============
    s10 = os.path.join(TMP, "sync10")
    for i in range(5):
        ms.append_audit({"i": i, "ts": "t%d" % i}, sync_dir=s10, keep=3)
    with open(os.path.join(s10, "audit.jsonl"), "r", encoding="utf-8") as f:
        lines = [ln for ln in f.read().splitlines() if ln.strip()]
    chk(len(lines) == 3 and [json.loads(x)["i"] for x in lines] == [2, 3, 4],
        "审计轮转：keep=3 只保留最近 3 条")
    chk([r["i"] for r in ms.read_audit(s10)] == [2, 3, 4], "审计读取：全部返回按追加顺序")
    chk([r["i"] for r in ms.read_audit(s10, limit=2)] == [3, 4], "审计读取：limit=2 取最近两条")
    with open(os.path.join(s10, "audit.jsonl"), "a", encoding="utf-8") as f:
        f.write("这不是 JSON\n")
    chk([r["i"] for r in ms.read_audit(s10)] == [2, 3, 4], "审计读取：坏行跳过")
    chk(ms.read_audit(os.path.join(TMP, "sync_none")) == [], "审计读取：无文件返回空")

    # ============ 9. run_loop ============
    calls = []
    slept = []

    def fake_once(cfg, **kw):
        calls.append(dict(kw))
        return {"ok": True, "results": []}

    outs = ms.run_loop({"interval_min": 5, "auto_apply": "off"}, cycles=3,
                       once_fn=fake_once, sleep_fn=slept.append)
    chk(len(outs) == 3 and len(calls) == 3 and slept == [300.0, 300.0],
        f"run_loop：cycles=3 跑 3 轮、间隔 sleep 5*60 两次（slept={slept}）")

    ev = threading.Event()
    calls2 = []
    slept2 = []

    def once_stop(cfg, **kw):
        calls2.append(1)
        if len(calls2) == 2:
            ev.set()
        return {"ok": True, "results": []}

    outs2 = ms.run_loop({"interval_min": 1}, cycles=0, once_fn=once_stop,
                        sleep_fn=slept2.append, stop_event=ev)
    chk(len(calls2) == 2 and len(outs2) == 2, "run_loop：stop_event 在第二轮触发即退出")

    # ============ 10. status_data / schtasks ============
    st2 = ms.status_data(cfg=cfg_ao, personal=p2, cabin=c2, sync_dir=s2)
    chk(st2["config"]["auto_apply"] == "add-only" and st2["audit_count"] == 4
        and st2["last_audit"]["direction"] == "c2p" and st2["last_ts"] == st2["last_audit"]["ts"],
        "status：含配置 / 审计条数 / 最近一条审计摘要")
    chk(st2["current"]["p2c"]["addable"] == 0 and st2["current"]["p2c"]["outdated"] == 1
        and st2["current"]["p2c"]["conflict"] == 2 and st2["current"]["c2p"]["addable"] == 0,
        "status：当前差异计数与两库一致")
    chk(st2["lock_present"] is False and st2["libraries"]["personal"] == p2
        and st2["libraries"]["cabin"] == c2, "status：锁状态与库路径")
    st_none = ms.status_data(cfg=ms.validate_config({}), personal=p2, cabin=c2,
                             sync_dir=os.path.join(TMP, "sync_empty_state"))
    chk(st_none["audit_count"] == 0 and st_none["last_audit"] is None and st_none["last_ts"] is None,
        "status：无审计时 last_audit=None")

    cmd_c = ms.schtasks_create_cmd(python_exe="C:/py/python.exe", script="C:/x/mem_sync.py",
                                   interval_min=45, task_name="MyTask", config="C:/x/sync.toml")
    chk(cmd_c[:2] == ["schtasks", "/Create"] and "/F" in cmd_c and "/SC" in cmd_c
        and cmd_c[cmd_c.index("/SC") + 1] == "MINUTE" and cmd_c[cmd_c.index("/MO") + 1] == "45"
        and cmd_c[cmd_c.index("/TN") + 1] == "MyTask",
        "schtasks：创建命令含 MINUTE/间隔/任务名")
    tr = cmd_c[cmd_c.index("/TR") + 1]
    cp = ms.schtasks_create_cmd(python_exe="C:/py/python.exe", script="C:/x/mem_sync.py",
                                interval_min=30)
    tr_plain = cp[cp.index("/TR") + 1]
    chk("C:/py/python.exe" in tr and "C:/x/mem_sync.py" in tr and " once" in tr
        and "--config" in tr and "C:/x/sync.toml" in tr and tr_plain.endswith("once"),
        "schtasks：/TR 引用 python 脚本 once 与 --config")
    cmd_d = ms.schtasks_delete_cmd("MyTask")
    chk(cmd_d[:2] == ["schtasks", "/Delete"] and cmd_d[cmd_d.index("/TN") + 1] == "MyTask",
        "schtasks：删除命令含任务名")

    # ============ 11. CLI（隔离 env） ============
    py = sys.executable
    sync_script = os.path.join(HERE, "mem_sync.py")
    carry_script = os.path.join(HERE, "mem_carry.py")
    cli_root = os.path.join(TMP, "cli")
    pcl, ccl = make_banks(cli_root)
    sdir_cli = os.path.join(cli_root, "sync_state")
    off_toml = os.path.join(cli_root, "off.toml")
    with open(off_toml, "w", encoding="utf-8") as f:
        f.write('interval_min = 30\ndirections = "both"\nauto_apply = "off"\n')
    env = dict(os.environ, FREEFALL_PERSONAL_DATA=pcl, FREEFALL_CABIN_DATA=ccl,
               FREEFALL_SYNC_DIR=sdir_cli, PYTHONIOENCODING="utf-8")

    def run_sync(*args):
        r = subprocess.run([py, sync_script, *args], capture_output=True, text=True,
                           encoding="utf-8", cwd=HERE, env=env, timeout=90)
        return r.returncode, r.stdout, r.stderr

    bp_cli, bc_cli = snapshot(pcl), snapshot(ccl)

    rc, out, err = run_sync("once", "--config", off_toml, "--json")
    j = json.loads(out)
    chk(rc == 0 and j["ok"] is True and len(j["results"]) == 2
        and all(r["skipped"] == "dry-run" and r["applied"] is False for r in j["results"]),
        "CLI once --json：默认 off 两方向 dry-run、rc=0")
    chk(snapshot(pcl) == bp_cli and snapshot(ccl) == bc_cli and backup_dirs(pcl) == []
        and backup_dirs(ccl) == [], "CLI once --config(off)：两库未变")
    chk(os.path.isfile(os.path.join(sdir_cli, "audit.jsonl")), "CLI once：审计文件已落 sync_dir")

    rc, out, err = run_sync("once", "--config", off_toml)
    chk(rc == 0 and "[dry-run]" in out and "[计划]" in out and "[!]" in out,
        "CLI once 人读：含 [计划]/[dry-run]/[!] 提示")

    rc, out, err = run_sync("once", "--interval-min", "0", "--config", off_toml)
    chk(rc == 2 and "配置错误" in err, f"CLI once --interval-min 0：退出码 2（实际 {rc}）")
    rc, out, err = run_sync("once", "--config", os.path.join(cli_root, "no_such.toml"))
    chk(rc == 2 and "配置错误" in err, f"CLI once 配置文件不存在：退出码 2（实际 {rc}）")
    bad_toml = os.path.join(cli_root, "bad.toml")
    with open(bad_toml, "w", encoding="utf-8") as f:
        f.write('interval_min = 0\nauto_apply = "add-only"\n')
    rc, out, err = run_sync("once", "--config", bad_toml)
    chk(rc == 2 and "配置错误" in err and snapshot(pcl) == bp_cli,
        f"CLI once 配置 interval=0：退出码 2 且未写入（实际 {rc}）")

    # 并发：父进程占锁 → 子进程 CLI add-only 跳过写盘
    lock_parent = ms.SyncLock(sdir_cli)
    chk(lock_parent.acquire(), "CLI 并发：父进程占住同一把锁")
    rc, out, err = run_sync("once", "--config", off_toml, "--auto-apply", "add-only",
                            "--no-rebuild", "--json")
    jl = json.loads(out)
    chk(rc == 0 and all(r["skipped"] == "locked" and r["written"] == [] for r in jl["results"])
        and snapshot(pcl) == bp_cli and snapshot(ccl) == bc_cli,
        "CLI 并发：锁被占 → 第二实例跳过写盘（rc=0、prefix 未变）")
    lock_parent.release()

    rc, out, err = run_sync("once", "--config", off_toml, "--auto-apply", "add-only",
                            "--no-rebuild", "--json")
    ja = json.loads(out)
    chk(rc == 0 and ja["results"][0]["written"] == ["new-from-personal.md"]
        and ja["results"][1]["written"] == ["c-butler-new.md"],
        "CLI once --auto-apply add-only：只写两条 add")
    chk("new-from-personal.md" in snapshot(ccl) and "c-butler-new.md" in snapshot(pcl)
        and "旧座舱副本" in snapshot(ccl)["outdated.md"].decode("utf-8"),
        "CLI add-only：add 写入、outdated 未刷新")
    chk(not os.path.exists(os.path.join(sdir_cli, ".lock")), "CLI add-only：落盘后锁已释放")

    rc, out, err = run_sync("status")
    stj = json.loads(out)
    chk(rc == 0 and stj["config"]["auto_apply"] == "off" and stj["audit_count"] >= 4
        and stj["last_audit"]["written"] == ["c-butler-new.md"]
        and stj["current"]["p2c"]["addable"] == 0,
        "CLI status：JSON 含配置 / 最近审计 / 当前差异")

    rc, out, err = run_sync("run", "--config", off_toml, "--cycles", "1")
    chk(rc == 0 and "常驻循环启动" in out and "[计划]" in out, "CLI run --cycles 1：跑一轮后退出")

    rc, out, err = run_sync("install-task", "--interval-min", "45", "--print-only")
    chk(rc == 0 and "schtasks" in out and "/Create" in out and "45" in out,
        "CLI install-task --print-only：打印 schtasks 命令")
    rc, out, err = run_sync("uninstall-task", "--print-only")
    chk(rc == 0 and "schtasks" in out and "/Delete" in out, "CLI uninstall-task --print-only：打印删除命令")
    rc, out, err = run_sync("install-task", "--interval-min", "0", "--print-only")
    chk(rc == 2, f"CLI install-task --interval-min 0：退出码 2（实际 {rc}）")

    # ============ 12. 手工 mem_carry --apply 与 mem_sync 共用同一把锁 ============
    carry_root = os.path.join(TMP, "carry_lock")
    pcl2, ccl2 = make_banks(carry_root)
    env2 = dict(env, FREEFALL_PERSONAL_DATA=pcl2, FREEFALL_CABIN_DATA=ccl2,
                FREEFALL_SYNC_DIR=os.path.join(carry_root, "sync_state"))

    def run_carry(*args):
        r = subprocess.run([py, carry_script, *args], capture_output=True, text=True,
                           encoding="utf-8", cwd=HERE, env=env2, timeout=90)
        return r.returncode, r.stdout, r.stderr

    hold2 = ms.SyncLock(os.path.join(carry_root, "sync_state"))
    chk(hold2.acquire(), "carry 锁：占住锁")
    bp2c, bc2 = snapshot(pcl2), snapshot(ccl2)
    rc, out, err = run_carry("personal-to-cabin", "--apply", "--no-rebuild")
    chk(rc == 0 and "[锁]" in out and "跳过" in out and snapshot(ccl2) == bc2,
        "carry 锁：锁被占时手工 --apply 跳过、不写文件")
    hold2.release()
    rc, out, err = run_carry("personal-to-cabin", "--apply", "--no-rebuild")
    chk(rc == 0 and "[落盘]" in out and "new-from-personal.md" in snapshot(ccl2),
        "carry 锁：释放后手工 --apply 正常落盘")
    chk(not os.path.exists(os.path.join(carry_root, "sync_state", ".lock")),
        "carry 锁：手工落盘结束后锁已释放")
    hold2.acquire()
    rc, out, err = run_carry("personal-to-cabin", "--apply", "--no-rebuild", "--no-lock")
    chk(rc == 0 and "[锁]" not in out, "carry 锁：--no-lock 可绕过锁")
    hold2.release()

finally:
    shutil.rmtree(TMP, ignore_errors=True)

print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
