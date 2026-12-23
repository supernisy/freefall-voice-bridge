"""座舱 ↔ 个人记忆定期自动同步调度层（memory-auto-sync，v0.36.0）。

在 mem_carry.py 的搬运内核之上加一层「默认安全、可审计、只自动纯新增」的调度：
  - 配置：sync.toml（或 bridge.toml 的 [sync] 表），优先级 CLI > 配置文件 > 默认
    interval_min（正整数，默认 30） / directions（p2c|c2p|both，默认 both）
    auto_apply（off 默认 | add-only） / since / type / keyword / quiet_start / quiet_end
  - once：两方向 mem_carry.build_plan → 审计 → off 只报告 / add-only 仅执行 add
    （update / outdated / conflict 永不自动执行，永远留给人工）
  - run：按 interval_min 循环调用 once；install-task / uninstall-task 交给 Windows 计划任务
  - 锁：<sync_dir>/.lock（O_EXCL + pid；过期/死进程可回收），与 mem_carry.py --apply 共用
  - 审计：<sync_dir>/audit.jsonl，每方向一条 JSON，超量自动裁剪保留最近 AUDIT_KEEP 条
  - status：机器可读 JSON（生效配置 + 最近审计摘要 + 当前差异计数）

sync_dir 默认 ~/.freefall-bridge/sync（FREEFALL_SYNC_DIR 可改，测试隔离用）。

退出码：0 成功（含无变更 / 锁占用跳过）｜1 执行或写盘失败｜2 配置或参数错误。

用法：
  python mem_sync.py once                  # 默认 off：只出计划 + 写审计，不写库
  python mem_sync.py once --json           # 机器可读
  python mem_sync.py once --auto-apply add-only   # 只自动新增
  python mem_sync.py run                   # 常驻循环（每 interval_min 分钟一轮）
  python mem_sync.py status                # JSON：配置 / 最近审计 / 当前差异
  python mem_sync.py install-task --interval-min 30   # schtasks 计划任务
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import mem_carry as carry

DEFAULT_DATA_DIR = os.path.join(os.path.expanduser("~"), ".freefall-bridge")
DEFAULT_SYNC_DIR = os.path.join(DEFAULT_DATA_DIR, "sync")
AUDIT_NAME = "audit.jsonl"
LOCK_NAME = ".lock"
AUDIT_KEEP = 500
LOCK_STALE_SEC = 1800.0
DEFAULT_INTERVAL_MIN = 30
DEFAULT_DIRECTIONS = "both"
DEFAULT_AUTO_APPLY = "off"
DIRECTIONS = ("p2c", "c2p", "both")
AUTO_APPLY_MODES = ("off", "add-only")
ETYPES = ("episodic", "semantic", "procedural")
SCHTASKS_NAME = "FreefallMemorySync"

CONFIG_DEFAULTS = {
    "interval_min": DEFAULT_INTERVAL_MIN,
    "directions": DEFAULT_DIRECTIONS,
    "auto_apply": DEFAULT_AUTO_APPLY,
    "since": "",
    "etype": "",
    "keyword": "",
    "quiet_start": "",
    "quiet_end": "",
}


def default_sync_dir():
    return os.environ.get("FREEFALL_SYNC_DIR") or DEFAULT_SYNC_DIR


class ConfigError(ValueError):
    """配置或参数非法（CLI 退出码 2，不做任何写入）。"""


# ---------- 配置 ----------

def _parse_hhmm(s):
    """'HH:MM' → 当天分钟数；空/非法返回 None。"""
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(s or "").strip())
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if h > 23 or mi > 59:
        return None
    return h * 60 + mi


def validate_config(cfg):
    """校验并规整配置；非法抛 ConfigError。返回新的规整 dict。"""
    c = dict(CONFIG_DEFAULTS)
    c.update({k: cfg[k] for k in CONFIG_DEFAULTS if k in (cfg or {}) and cfg[k] is not None})
    iv = c.get("interval_min", DEFAULT_INTERVAL_MIN)
    if isinstance(iv, bool) or not isinstance(iv, int) or iv <= 0:
        raise ConfigError("interval_min 必须为正整数（当前 %r）" % (iv,))
    d = str(c.get("directions", DEFAULT_DIRECTIONS)).strip().lower()
    if d not in DIRECTIONS:
        raise ConfigError("directions 只能是 p2c / c2p / both（当前 %r）" % (c.get("directions"),))
    c["directions"] = d
    a = str(c.get("auto_apply", DEFAULT_AUTO_APPLY)).strip().lower()
    if a not in AUTO_APPLY_MODES:
        raise ConfigError("auto_apply 只能是 off / add-only（当前 %r）" % (c.get("auto_apply"),))
    c["auto_apply"] = a
    et = str(c.get("etype") or "").strip()
    if et and et not in ETYPES:
        raise ConfigError("type 只能是 episodic / semantic / procedural（当前 %r）" % (et,))
    c["etype"] = et
    since = str(c.get("since") or "").strip()
    if since and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", since):
        raise ConfigError("since 须为 YYYY-MM-DD（当前 %r）" % (since,))
    c["since"] = since
    c["keyword"] = str(c.get("keyword") or "").strip()
    for k in ("quiet_start", "quiet_end"):
        c[k] = str(c.get(k) or "").strip()
    if bool(c["quiet_start"]) != bool(c["quiet_end"]):
        raise ConfigError("静默时段 quiet_start / quiet_end 必须同时提供或同时留空")
    if c["quiet_start"]:
        if _parse_hhmm(c["quiet_start"]) is None or _parse_hhmm(c["quiet_end"]) is None:
            raise ConfigError("静默时段须为 HH:MM（如 23:00 / 07:00）")
    return c


def _read_toml(path):
    import tomllib
    with open(path, "rb") as f:
        return tomllib.load(f)


def _extract_sync(raw):
    """兼容两种写法：顶层字段（sync.toml）或 [sync] 表（bridge.toml）。"""
    sec = raw.get("sync")
    if isinstance(sec, dict):
        out = dict(sec)
    else:
        out = dict(raw)
    if "type" in out and "etype" not in out:
        out["etype"] = out.pop("type")
    return out


def config_file(project_dir=None, sync_dir=None):
    """找配置文件：项目目录 sync.toml → 项目目录 bridge.toml → sync_dir/sync.toml。"""
    cands = []
    if project_dir is not None:
        cands.append(os.path.join(project_dir, "sync.toml"))
        cands.append(os.path.join(project_dir, "bridge.toml"))
    if sync_dir:
        cands.append(os.path.join(sync_dir, "sync.toml"))
    for p in cands:
        if os.path.isfile(p):
            return p
    return None


def load_config(path=None, project_dir=None, sync_dir=None):
    """读配置并校验。path 显式给出时只读该文件；否则按 config_file() 顺序找。"""
    raw = {}
    if path:
        if not os.path.isfile(path):
            raise ConfigError("配置文件不存在：%s" % path)
        try:
            raw = _extract_sync(_read_toml(path))
        except ConfigError:
            raise
        except Exception as e:
            raise ConfigError("配置文件解析失败（%s）：%s" % (path, e))
    else:
        p = config_file(
            project_dir=HERE if project_dir is None else project_dir,
            sync_dir=sync_dir or default_sync_dir())
        if p:
            try:
                raw = _extract_sync(_read_toml(p))
            except Exception as e:
                raise ConfigError("配置文件解析失败（%s）：%s" % (p, e))
    return validate_config(raw)


def merge_cli(cfg, ns):
    """CLI 显式参数（非 None）覆盖配置；返回校验后的新 dict。"""
    c = dict(cfg)
    if getattr(ns, "interval_min", None) is not None:
        c["interval_min"] = ns.interval_min
    if getattr(ns, "directions", None) is not None:
        c["directions"] = ns.directions
    if getattr(ns, "apply_mode", None) is not None:
        c["auto_apply"] = ns.apply_mode
    if getattr(ns, "since", None) is not None:
        c["since"] = ns.since
    if getattr(ns, "etype", None) is not None:
        c["etype"] = ns.etype
    if getattr(ns, "keyword", None) is not None:
        c["keyword"] = ns.keyword
    if getattr(ns, "quiet_start", None) is not None:
        c["quiet_start"] = ns.quiet_start
    if getattr(ns, "quiet_end", None) is not None:
        c["quiet_end"] = ns.quiet_end
    return validate_config(c)


def directions_of(cfg):
    d = cfg.get("directions", DEFAULT_DIRECTIONS)
    return ["p2c", "c2p"] if d == "both" else [d]


def in_quiet_hours(now, quiet_start, quiet_end):
    """当前时刻是否落在静默时段（支持跨午夜，如 23:00~07:00）。"""
    a, b = _parse_hhmm(quiet_start), _parse_hhmm(quiet_end)
    if a is None or b is None or a == b:
        return False
    lt = time.localtime(float(now))
    cur = lt.tm_hour * 60 + lt.tm_min
    if a < b:
        return a <= cur < b
    return cur >= a or cur < b


# ---------- 文件锁（与 mem_carry.py --apply 共用） ----------

def _pid_alive(pid):
    pid = int(pid or 0)
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            code = ctypes.c_ulong()
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            k32.CloseHandle(h)
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        except Exception:
            return True  # 判断不了就当活着，宁可不抢锁
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True


class SyncLock:
    """同步写盘互斥锁：<sync_dir>/.lock（O_EXCL 原子创建，写 pid+ts）。

    过期（超过 stale_sec）或持有进程已不在 → 回收残留锁再抢；
    抢不到不报错，调用方跳过本周期写盘即可。
    """

    def __init__(self, sync_dir=None, stale_sec=LOCK_STALE_SEC):
        self.sync_dir = sync_dir or default_sync_dir()
        self.path = os.path.join(self.sync_dir, LOCK_NAME)
        self.stale_sec = float(stale_sec)
        self.held = False
        self.note = ""

    def _is_stale(self):
        try:
            st = os.stat(self.path)
        except OSError:
            return True
        if time.time() - st.st_mtime > self.stale_sec:
            return True
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.loads(f.read().strip() or "{}")
            pid = int(data.get("pid") or 0)
        except Exception:
            return False
        if pid > 0 and pid != os.getpid() and not _pid_alive(pid):
            return True
        return False

    def acquire(self):
        if self.held:
            return True
        try:
            os.makedirs(self.sync_dir, exist_ok=True)
        except OSError as e:
            self.note = "建同步目录失败：%s" % e
            return False
        payload = json.dumps({"pid": os.getpid(), "ts": time.time()}) + "\n"
        for attempt in (0, 1):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if attempt == 0 and self._is_stale():
                    try:
                        os.remove(self.path)
                    except OSError:
                        pass
                    continue
                self.note = "锁已被占用：%s" % self.path
                return False
            except OSError as e:
                self.note = "创建锁失败：%s" % e
                return False
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(payload)
            except OSError:
                try:
                    os.remove(self.path)
                except OSError:
                    pass
                self.note = "写锁文件失败"
                return False
            self.held = True
            self.note = ""
            return True
        return False

    def release(self):
        if not self.held:
            return
        try:
            os.remove(self.path)
        except OSError:
            pass
        self.held = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.release()
        return False


# ---------- 审计 ----------

def audit_path(sync_dir=None):
    return os.path.join(sync_dir or default_sync_dir(), AUDIT_NAME)


def append_audit(record, sync_dir=None, keep=AUDIT_KEEP):
    """追加一条审计 JSON；超过 keep 条裁剪保留最近 keep 条。返回审计文件路径。"""
    d = sync_dir or default_sync_dir()
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, AUDIT_NAME)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    if keep and keep > 0:
        try:
            with open(p, "r", encoding="utf-8") as f:
                lines = f.readlines()
            if len(lines) > keep:
                tmp = p + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    f.writelines(lines[-keep:])
                os.replace(tmp, p)
        except OSError:
            pass
    return p


def read_audit(sync_dir=None, limit=50):
    """读审计（最近 limit 条；limit=None/0 返回全部）。坏行跳过。"""
    p = audit_path(sync_dir)
    if not os.path.isfile(p):
        return []
    try:
        with open(p, "r", encoding="utf-8") as f:
            lines = [ln for ln in f.read().splitlines() if ln.strip()]
    except OSError:
        return []
    if limit:
        lines = lines[-limit:]
    out = []
    for ln in lines:
        try:
            obj = json.loads(ln)
        except Exception:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


# ---------- 同步内核 ----------

def _ts_str(now):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(float(now)))


def collect_alerts(records):
    """从审计记录收集需要人注意的项（冲突/待刷新/写失败/锁跳过）。"""
    alerts = []
    for r in records or []:
        d = r.get("direction")
        c = r.get("counts") or {}
        if c.get("conflict"):
            alerts.append("%s 冲突 %d 条（永不自动覆盖，需人工处理）" % (d, c["conflict"]))
        if c.get("outdated"):
            alerts.append("%s 待刷新背景副本 %d 条（需人工 mem_carry.py --update）" % (d, c["outdated"]))
        if r.get("error"):
            alerts.append("%s 写入失败：%s" % (d, r["error"]))
        if r.get("skipped") == "locked":
            alerts.append("%s 锁被占用，已跳过写盘" % d)
    return alerts


def run_once(cfg, *, now=None, personal=None, cabin=None, sync_dir=None,
             rebuild=True, apply_fn=None, notify_fn=None,
             lock_stale_sec=LOCK_STALE_SEC, audit_keep=AUDIT_KEEP, mem_py=None):
    """执行一轮同步：两方向出计划 → 审计 → 按 auto_apply 决定是否只写 add。

    返回 {"ts","ok","config","sync_dir","quiet","alerts","results":[审计记录...]}。
    apply_fn 可注入（默认 mem_carry.apply_plan），签名 (plan, target_dir, rebuild=bool)；
    notify_fn(title, message, kind) 为桌面通知出口预留（默认不调用）。
    """
    now = time.time() if now is None else float(now)
    ts = _ts_str(now)
    cfg = validate_config(cfg)
    pdir = personal or carry.default_personal()
    cdir = cabin or carry.default_cabin()
    sdir = sync_dir or default_sync_dir()
    quiet = in_quiet_hours(now, cfg.get("quiet_start"), cfg.get("quiet_end"))
    lock = SyncLock(sdir, stale_sec=lock_stale_sec)
    records = []
    try:
        for d in directions_of(cfg):
            if d == "p2c":
                src_dir, dst_dir, target = pdir, cdir, cdir
            else:
                src_dir, dst_dir, target = cdir, pdir, pdir
            plan = carry.build_plan(
                d,
                carry.load_store(os.path.join(src_dir, "store")),
                carry.load_store(os.path.join(dst_dir, "store")),
                since=cfg.get("since") or None,
                etype=cfg.get("etype") or None,
                keyword=cfg.get("keyword") or None)
            counts = {a: int(plan["counts"].get(a, 0)) for a in carry.ACTIONS}
            attention = [{"name": it["name"], "action": it["action"]}
                         for it in plan["items"] if it["action"] in ("outdated", "conflict")]
            rec = {"ts": ts, "direction": d, "counts": counts,
                   "applied": False, "written": [], "error": "", "skipped": ""}
            if attention:
                rec["attention"] = attention
            if quiet:
                rec["skipped"] = "quiet"
            elif cfg.get("auto_apply") == "add-only":
                adds = [it for it in plan["items"] if it["action"] == "add"]
                if not adds:
                    rec["skipped"] = "no-change"
                elif lock.held or lock.acquire():
                    try:
                        if d == "p2c" and not os.path.isdir(os.path.join(target, "store")):
                            carry.ensure_store(target, mem_py=mem_py or carry.MEM_PY)
                        sub = {"direction": d, "items": adds, "counts": dict(counts)}
                        if apply_fn is not None:
                            res = apply_fn(sub, target, rebuild=rebuild)
                        else:
                            kw = {"rebuild": rebuild}
                            if mem_py:
                                kw["mem_py"] = mem_py
                            res = carry.apply_plan(sub, target, **kw)
                        rec["written"] = list(res.get("written") or [])
                        rec["applied"] = bool(rec["written"])
                        if res.get("backup"):
                            rec["backup"] = res["backup"]
                        if res.get("error"):
                            rec["error"] = str(res["error"])
                        elif res.get("rebuild") and res["rebuild"].get("rc") not in (0, None):
                            rb = res["rebuild"]
                            rec["error"] = "rebuild rc=%s %s" % (
                                rb.get("rc"), (rb.get("out") or rb.get("err") or "")[:200].strip())
                    except Exception as e:
                        rec["error"] = "%s: %s" % (type(e).__name__, e)
                        rec["applied"] = False
                    finally:
                        lock.release()
                else:
                    rec["skipped"] = "locked"
            else:
                rec["skipped"] = "dry-run"  # off：只出计划，一个字节不写
            records.append(rec)
    finally:
        lock.release()
    for rec in records:
        append_audit(rec, sync_dir=sdir, keep=audit_keep)
    alerts = collect_alerts(records)
    if alerts and callable(notify_fn):
        try:
            notify_fn("Freefall 记忆同步提醒", "；".join(alerts), "warn")
        except Exception:
            pass
    ok = not any(r.get("error") for r in records)
    return {"ts": ts, "ok": ok, "config": dict(cfg), "sync_dir": sdir,
            "quiet": quiet, "alerts": alerts, "results": records}


def status_data(cfg=None, personal=None, cabin=None, sync_dir=None):
    """状态查询（纯读取）：配置 + 最近一次审计摘要 + 当前差异计数。"""
    sdir = sync_dir or default_sync_dir()
    cfg = cfg or load_config(sync_dir=sdir)
    pdir = personal or carry.default_personal()
    cdir = cabin or carry.default_cabin()
    audits = read_audit(sdir, limit=None)
    last = audits[-1] if audits else None
    cur = carry.status_data(pdir, cdir)
    return {
        "sync_dir": sdir,
        "config": cfg,
        "audit_count": len(audits),
        "last_audit": last,
        "last_ts": (last or {}).get("ts"),
        "lock_present": os.path.exists(os.path.join(sdir, LOCK_NAME)),
        "libraries": {"personal": pdir, "cabin": cdir},
        "current": {
            "p2c": cur["p2c"],
            "c2p": cur["c2p"],
            "only_personal": cur["only_personal"]["count"],
            "only_cabin": cur["only_cabin"]["count"],
            "same": cur["same"],
            "different": cur["different"],
        },
    }


def print_result(out):
    """人读输出：计划计数 + dry-run/跳过/落盘说明 + 显眼提醒。"""
    cfg = out.get("config") or {}
    print("[同步] %s 模式=auto_apply:%s 方向=%s 状态目录=%s"
          % (out.get("ts"), cfg.get("auto_apply"), cfg.get("directions"), out.get("sync_dir")))
    for r in out.get("results") or []:
        label = "个人库 → 座舱库" if r.get("direction") == "p2c" else "座舱库 → 个人库"
        counts = r.get("counts") or {}
        parts = ["%s %d" % (carry.ACTION_LABELS[a], counts[a]) for a in carry.ACTIONS if counts.get(a)]
        print("[计划] %s：%s" % (label, " · ".join(parts) if parts else "无变化"))
        sk = r.get("skipped")
        if sk == "dry-run":
            print("  [dry-run] auto_apply=off：只读库并出计划，未写入任何文件"
                  "（改 sync.toml auto_apply=\"add-only\" 才自动新增）")
        elif sk == "no-change":
            print("  [跳过] 无新增（add=0），不写盘不建备份")
        elif sk == "quiet":
            print("  [跳过] 静默时段，只出计划不写盘")
        elif sk == "locked":
            print("  [!] 锁被另一写入者占用，本次跳过写盘")
        elif r.get("written"):
            print("  [落盘] 写入 %d 条%s" % (
                len(r["written"]), ("（备份 %s）" % r["backup"]) if r.get("backup") else ""))
        att = r.get("attention") or []
        for act, tag in (("outdated", "待刷新"), ("conflict", "冲突")):
            names = [x["name"] for x in att if x.get("action") == act]
            if names:
                print("  [!] %s %d 条：%s" % (tag, len(names), ", ".join(names[:8])
                                              + (" …" if len(names) > 8 else "")))
        if r.get("error"):
            print("  [!] 写入失败：%s" % r["error"])
    for a in out.get("alerts") or []:
        print("[!] %s" % a)
    if out.get("ok") and out.get("results") and not any(r.get("skipped") == "dry-run" for r in out["results"]):
        print("[完成] 本轮结束（审计已追加：%s）" % audit_path(out.get("sync_dir")))


def run_loop(cfg, *, cycles=0, once_fn=None, sleep_fn=None, stop_event=None, **once_kw):
    """常驻循环：每 interval_min 分钟跑一轮 run_once；cycles>0 时跑完就退出（测试用）。"""
    once_fn = once_fn or run_once
    sleep_fn = sleep_fn or time.sleep
    interval = max(1, int(cfg.get("interval_min") or DEFAULT_INTERVAL_MIN)) * 60.0
    outs = []
    n = 0
    while cycles <= 0 or n < cycles:
        if stop_event is not None and stop_event.is_set():
            break
        out = once_fn(cfg, **once_kw)
        outs.append(out)
        n += 1
        if cycles > 0 and n >= cycles:
            break
        if stop_event is not None and stop_event.is_set():
            break
        print("[同步] 下一轮 %.0f 分钟后（Ctrl+C 退出）" % (interval / 60.0), flush=True)
        sleep_fn(interval)
    return outs


# ---------- Windows 计划任务 ----------

def schtasks_create_cmd(python_exe=None, script=None, interval_min=DEFAULT_INTERVAL_MIN,
                        task_name=SCHTASKS_NAME, config=None):
    """构造 schtasks 创建命令（每分钟间隔调用一次 mem_sync.py once）。"""
    py = python_exe or sys.executable
    sc = script or os.path.abspath(__file__)
    tr = '"%s" "%s" once' % (py, sc)
    if config:
        tr += ' --config "%s"' % config
    return ["schtasks", "/Create", "/F", "/SC", "MINUTE", "/MO", str(int(interval_min)),
            "/TN", task_name, "/TR", tr]


def schtasks_delete_cmd(task_name=SCHTASKS_NAME):
    return ["schtasks", "/Delete", "/F", "/TN", task_name]


# ---------- CLI ----------

def _add_common(sp):
    sp.add_argument("--config", default=None,
                    help="配置文件路径（默认：项目目录 sync.toml，其次 bridge.toml 的 [sync] 表）")
    sp.add_argument("--personal", default=None,
                    help="个人库目录（默认 ~/.letme-remember/data 或 FREEFALL_PERSONAL_DATA）")
    sp.add_argument("--cabin", default=None,
                    help="座舱库目录（默认 ~/.letme-remember/data-cabin 或 FREEFALL_CABIN_DATA）")
    sp.add_argument("--sync-dir", default=None,
                    help="同步状态目录（锁/审计；默认 ~/.freefall-bridge/sync 或 FREEFALL_SYNC_DIR）")


def _add_overrides(sp):
    sp.add_argument("--interval-min", type=int, default=None, help="循环间隔分钟（正整数，默认 30）")
    sp.add_argument("--directions", choices=DIRECTIONS, default=None, help="搬运方向（默认 both）")
    sp.add_argument("--auto-apply", dest="apply_mode", choices=AUTO_APPLY_MODES, default=None,
                    help="off=只出计划不写盘（默认）｜add-only=只自动新增 add")
    sp.add_argument("--since", default=None, help="只处理该日期及之后的条目（YYYY-MM-DD）")
    sp.add_argument("--type", dest="etype", choices=ETYPES, default=None, help="只处理该类型的条目")
    sp.add_argument("--keyword", default=None, help="只处理全文含该关键词的条目（不分大小写）")
    sp.add_argument("--quiet-start", dest="quiet_start", default=None, help="静默时段起（HH:MM）")
    sp.add_argument("--quiet-end", dest="quiet_end", default=None, help="静默时段止（HH:MM）")


def build_parser():
    ap = argparse.ArgumentParser(
        prog="mem_sync.py",
        description="座舱 ↔ 个人记忆定期自动同步（默认只出计划；add-only 只自动新增；写前备份+重建索引）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("once", help="跑一轮：出计划 + 写审计 + 按 auto_apply 决定是否落盘")
    _add_common(sp)
    _add_overrides(sp)
    sp.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    sp.add_argument("--no-rebuild", action="store_true", help="落盘后不调 mem.py rebuild")

    sp = sub.add_parser("run", help="常驻循环：每 interval_min 分钟执行一轮 once")
    _add_common(sp)
    _add_overrides(sp)
    sp.add_argument("--cycles", type=int, default=0, help="跑几轮后退出（默认 0=一直循环）")

    sp = sub.add_parser("status", help="状态（JSON）：配置 + 最近审计摘要 + 当前差异计数")
    _add_common(sp)

    sp = sub.add_parser("install-task", help="用 schtasks 安装 Windows 定时任务（每分钟调一次 once）")
    sp.add_argument("--interval-min", type=int, default=None, help="触发间隔分钟（默认取配置或 30）")
    sp.add_argument("--config", default=None, help="传给计划任务的 --config 路径")
    sp.add_argument("--task-name", default=SCHTASKS_NAME, help="计划任务名（默认 %s）" % SCHTASKS_NAME)
    sp.add_argument("--print-only", action="store_true", help="只打印命令，不真的调用 schtasks")

    sp = sub.add_parser("uninstall-task", help="删除 Windows 定时任务")
    sp.add_argument("--task-name", default=SCHTASKS_NAME)
    sp.add_argument("--print-only", action="store_true", help="只打印命令，不真的调用 schtasks")
    return ap


def run_cli(argv=None):
    """执行 CLI，返回退出码（0 成功 / 1 执行或写盘失败 / 2 配置或参数错误）。"""
    ap = build_parser()
    a = ap.parse_args(argv)
    try:
        if a.cmd == "once":
            cfg = load_config(path=a.config, sync_dir=a.sync_dir)
            cfg = merge_cli(cfg, a)
            out = run_once(cfg, personal=a.personal, cabin=a.cabin, sync_dir=a.sync_dir,
                           rebuild=not a.no_rebuild)
            if a.json:
                print(json.dumps(out, ensure_ascii=False, indent=2))
            else:
                print_result(out)
            return 0 if out["ok"] else 1

        if a.cmd == "run":
            cfg = load_config(path=a.config, sync_dir=a.sync_dir)
            cfg = merge_cli(cfg, a)
            print("[同步] 常驻循环启动：每 %d 分钟一轮，auto_apply=%s，方向=%s（Ctrl+C 退出）"
                  % (cfg["interval_min"], cfg["auto_apply"], cfg["directions"]), flush=True)

            def _once_print(c, **kw):
                out = run_once(c, **kw)
                print_result(out)
                return out

            try:
                run_loop(cfg, cycles=a.cycles, once_fn=_once_print,
                         personal=a.personal, cabin=a.cabin, sync_dir=a.sync_dir)
            except KeyboardInterrupt:
                print("[同步] 收到 Ctrl+C，退出循环", flush=True)
            return 0

        if a.cmd == "status":
            cfg = load_config(path=a.config, sync_dir=a.sync_dir)
            print(json.dumps(status_data(cfg=cfg, personal=a.personal, cabin=a.cabin,
                                         sync_dir=a.sync_dir), ensure_ascii=False, indent=2))
            return 0

        if a.cmd == "install-task":
            cfg = load_config(path=a.config) if a.config else load_config()
            iv = a.interval_min if a.interval_min is not None else cfg["interval_min"]
            if isinstance(iv, bool) or not isinstance(iv, int) or iv <= 0:
                raise ConfigError("--interval-min 必须为正整数（当前 %r）" % (iv,))
            cmd = schtasks_create_cmd(interval_min=iv, task_name=a.task_name, config=a.config)
            print("[计划任务] " + " ".join(cmd if os.name == "nt" else ['"%s"' % c for c in cmd]))
            if a.print_only:
                return 0
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=60)
            if r.returncode != 0:
                print("[计划任务] 失败 rc=%s %s" % (r.returncode, (r.stderr or r.stdout or "").strip()[:300]))
                return 1
            print("[计划任务] 已安装（每 %d 分钟执行一次 mem_sync.py once）" % iv)
            return 0

        if a.cmd == "uninstall-task":
            cmd = schtasks_delete_cmd(task_name=a.task_name)
            print("[计划任务] " + " ".join(cmd))
            if a.print_only:
                return 0
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=60)
            if r.returncode != 0:
                print("[计划任务] 失败 rc=%s %s" % (r.returncode, (r.stderr or r.stdout or "").strip()[:300]))
                return 1
            print("[计划任务] 已删除")
            return 0
    except ConfigError as e:
        print("[配置错误] %s" % e, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0
    return 2


def main(argv=None):
    sys.exit(run_cli(argv))


if __name__ == "__main__":
    main()
