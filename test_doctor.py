# -*- coding: utf-8 -*-
"""环境体检 doctor 单测：假检查项 + 临时配置 + 真机 CLI 子进程（只读、不碰桌面）。"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

import doctor

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += (not cond)


def run_fake(checks, only=None, online=False):
    return doctor.run_checks(only=only, online=online, ctx={"root": HERE}, checks=checks)


# ---------- 1. 假检查项：正常/异常/格式错/非法状态 ----------
fake_ok = [
    ("a", lambda ctx: [("a.one", "ok", "fine"), ("a.two", "warn", "careful")]),
    ("b", lambda ctx: [("b.one", "fail", "broken"), ("b.two", "skip", "nope")]),
]
res = run_fake(fake_ok)
chk(len(res) == 4 and all(isinstance(r, dict) for r in res), "run_checks：返回 4 条 dict")
chk([r["id"] for r in res] == ["a.one", "a.two", "b.one", "b.two"], "run_checks：保持顺序")
chk(res[0]["group"] == "a" and res[2]["group"] == "b", "run_checks：group 归属正确")


def boom(ctx):
    raise RuntimeError("kaboom")


res_b = run_fake([("boom", boom)])
chk(len(res_b) == 1 and res_b[0]["status"] == "fail" and "kaboom" in res_b[0]["detail"],
    "检查函数抛异常 → 记 fail 条目，不炸")

res_bad = run_fake([("x", lambda ctx: [("only-two", "ok")]), ("y", lambda ctx: [("y.b", "weird", "d")])])
chk(res_bad[0]["status"] == "fail" and "格式" in res_bad[0]["detail"], "行格式错 → fail 条目")
chk(res_bad[1]["status"] == "warn", "非法状态归一为 warn")

# ---------- 2. only 过滤 ----------
res_a = run_fake(fake_ok, only=["a"])
chk([r["id"] for r in res_a] == ["a.one", "a.two"], "only=['a'] 只跑 a 组")
res_ab = run_fake(fake_ok, only=["A", " b "])
chk(len(res_ab) == 4, "only 大小写/空格容错")

# ---------- 3. summarize ----------
s = doctor.summarize(res)
chk(s == {"ok": 1, "warn": 1, "fail": 1, "skip": 1, "total": 4, "healthy": False}, f"summarize 计数：{s}")
s2 = doctor.summarize([{"status": "ok"}, {"status": "warn"}, {"status": "skip"}])
chk(s2["healthy"] is True and s2["total"] == 3, "无 fail → healthy=True")
chk(doctor.summarize([])["healthy"] is True and doctor.summarize([])["total"] == 0, "空结果 healthy")

# ---------- 4. format_text ----------
txt = doctor.format_text(res, elapsed=0.5)
chk("[OK  ]" in txt or "[OK]" in txt, "format_text：含 OK 标签")
chk("[FAIL]" in txt and "[WARN]" in txt and "[SKIP]" in txt, "format_text：含 WARN/FAIL/SKIP 标签")
chk("通过 1" in txt and "警告 1" in txt and "失败 1" in txt and "跳过 1" in txt, "format_text：汇总行含四类计数")
chk("共 4 项" in txt and "0.50s" in txt and "FAIL" in txt.splitlines()[-1], "format_text：耗时与失败提示")
ok_txt = doctor.format_text([{"id": "x", "status": "ok", "detail": "fine"}])
chk("← 有 FAIL" not in ok_txt, "format_text：无 fail 不显示失败提示")

# ---------- 5. 配置校验（临时目录） ----------
tmp = tempfile.mkdtemp(prefix="doctor_test_")
p_bad = os.path.join(tmp, "bridge.toml")
with open(p_bad, "w", encoding="utf-8") as f:
    f.write('smart_wait = "banana"\nmax_edge = 99999\njpeg_quality = 5\nprivacy = "off"\nengine = "不存在档"\n')
rows = doctor.check_config({"root": tmp})
by_id = {r[0]: (r[1], r[2]) for r in rows}
chk(by_id["config.load"][0] == "ok", "check_config：可解析")
chk(by_id["config.smart_wait"][0] == "warn", "check_config：smart_wait 非法值 → warn")
chk(by_id["config.max_edge"][0] == "warn", "check_config：max_edge 越界 → warn")
chk(by_id["config.jpeg_quality"][0] == "warn", "check_config：jpeg_quality 越界 → warn")
chk(by_id["config.privacy"][0] == "ok", "check_config：privacy=off 合法")
chk(by_id["config.engine"][0] == "warn" and "未知档位" in by_id["config.engine"][1],
    "check_config：未知 engine 档 → warn")
ctx_cfg = {"root": tmp}
doctor.check_config(ctx_cfg)
chk(isinstance(ctx_cfg.get("cfg"), dict) and ctx_cfg["cfg"].get("privacy") == "off",
    "check_config：把解析后的 cfg 写回 ctx")

rows_missing = doctor.check_config({"root": os.path.join(tmp, "nope")})
chk(rows_missing[0][0] == "config.load" and rows_missing[0][1] == "warn", "缺 bridge.toml → warn（用默认）")

p_syntax = os.path.join(tmp, "bad.toml")
with open(p_syntax, "w", encoding="utf-8") as f:
    f.write("this is = = not toml")
with open(os.path.join(tmp, "bridge.toml"), "w", encoding="utf-8") as f:
    f.write("this is = = not toml")
rows_bad = doctor.check_config({"root": tmp})
chk(rows_bad[0][0] == "config.load" and rows_bad[0][1] == "fail", "bridge.toml 语法坏 → fail")

# ---------- 6. keys ----------
old_env = os.environ.get("MY_TEST_KEY")
try:
    os.environ["MY_TEST_KEY"] = "x" * 20
    r = doctor.check_keys({"cfg": {"planner_key_env": "MY_TEST_KEY"}})
    chk(r[0][1] == "ok" and "20" in r[0][2] and "xxxx" not in r[0][2], "check_keys：有值 → ok 且不打印值")
    r2 = doctor.check_keys({"cfg": {"engine": "eco", "engines": {"eco": {"planner_key_env": "MY_TEST_KEY"}}}})
    chk(r2[0][1] == "ok", "check_keys：引擎档里的 planner_key_env 生效")
    del os.environ["MY_TEST_KEY"]
    r3 = doctor.check_keys({"cfg": {"planner_key_env": "MY_TEST_KEY"}})
    chk(r3[0][1] == "fail" and "MY_TEST_KEY" in r3[0][2], "check_keys：缺值 → fail")
finally:
    if old_env is None:
        os.environ.pop("MY_TEST_KEY", None)
    else:
        os.environ["MY_TEST_KEY"] = old_env

# ---------- 7. online 未启用不联网 ----------
r_off = doctor.check_online({"online": False})
chk(r_off[0][1] == "skip" and "online" in r_off[0][2], "check_online：未启用 → skip")

# ---------- 8. 真实检查（本机只读） ----------
res_real = doctor.run_checks(online=False)
ids = [r["id"] for r in res_real]
chk(len(ids) == len(set(ids)), "真实检查：id 不重复")
chk(len(res_real) >= 30, f"真实检查：条目充足（{len(res_real)}）")
s_real = doctor.summarize(res_real)
chk(s_real["fail"] == 0, f"真实检查：本机无 FAIL（{s_real}）")
chk(all(r["status"] in doctor.VALID_STATUS for r in res_real), "真实检查：状态均合法")
chk(any(r["status"] == "skip" and r["id"] == "online.model" for r in res_real),
    "真实检查：online 默认 skip")
chk(any(r["id"] == "config.load" and r["status"] == "ok" for r in res_real), "真实检查：bridge.toml 可解析")
chk(any(r["id"] == "keys.model" for r in res_real), "真实检查：含 key 检查项")

# ---------- 9. CLI ----------
def run_cli(*args):
    p = subprocess.run([sys.executable, "doctor.py", *args], cwd=HERE, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=120)
    return p.returncode, p.stdout or "", p.stderr or ""


rc, out, err = run_cli("--json")
try:
    d = json.loads(out)
    parsed = True
except Exception:
    d, parsed = {}, False
chk(rc == 0 and parsed, f"--json：rc=0 且输出是合法 JSON（rc={rc}）")
chk(parsed and d.get("tool") == "doctor" and isinstance(d.get("results"), list)
    and d["summary"]["total"] == len(d["results"]), "--json：字段结构完整")
chk(parsed and d["summary"]["healthy"] is True, "--json：summary.healthy=True")
chk(parsed and any(r["id"] == "env.python" for r in d["results"]), "--json：含 env.python")

rc, out, err = run_cli("--list")
chk(rc == 0 and "env" in out and "deps" in out and "online" in out, "--list：列出检查组")

rc, out, err = run_cli("--only", "env")
chk(rc == 0 and "env.python" in out and "deps." not in out, "--only env：只输出 env 组")
rc, out, err = run_cli("--only", "zzz")
chk(rc == 2 and "未知检查组" in err, "--only 未知组 → rc=2")

rc, out, err = run_cli("--help")
chk(rc == 0 and "--json" in out and "--only" in out and "--online" in out, "--help：列出主要参数")

rc, out, err = run_cli("--only", "env")
chk("汇总：" in out and "[OK" in out and "通过 " in out, "文本模式：有清单行与汇总行")

print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
