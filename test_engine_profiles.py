# -*- coding: utf-8 -*-
"""add-engine-profiles 单测：发动机档位解析 / 优先级 / 自检 / CLI 冒烟。"""
import os
import subprocess
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

import executors as ex
import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += (not cond)


def mkargs(**kw):
    base = dict(wake=None, followup_sec=None, wake_join_sec=None, stop_words=None, vad_thr=None,
                engine=None, executor=None, planner_model=None, planner_base_url=None,
                planner_key_env=None, skydive_cmd=None, dry_run=True, fake_busy=0)
    base.update(kw)
    return types.SimpleNamespace(**base)


PY = sys.executable
VB = os.path.join(HERE, "voice_bridge.py")


def run_cli(args, timeout=90):
    p = subprocess.run([PY, VB] + args, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, cwd=HERE)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


# ---------- 1. 档位纯函数 ----------
names = ex.engine_names()
chk(all(n in names for n in ("freefall", "freefall-max", "skydive")), f"内置三档 {names}")

e = ex.resolve_engine("freefall-max")
chk(e["executor"] == "freefall" and e["planner_model"] == "qwen4-max"
    and e["planner_base_url"] == ex.DEFAULT_PLANNER_BASE_URL, f"freefall-max → {e['executor']}/{e['planner_model']}")
chk(e["source"] == "内置" and e["name"] == "freefall-max", "内置档 source/name")

e = ex.resolve_engine("skydive")
chk(e["executor"] == "skydive", "skydive 档 → executor=skydive")

chk(ex.resolve_engine(None) is None and ex.resolve_engine("") is None, "空档位 → None")

cfg_custom = {"engines": {"mine": {"executor": "skydive", "planner_model": "new-brain",
                                    "planner_base_url": "https://example.test/v1",
                                    "planner_key_env": "MY_KEY", "skydive_cmd": ["x.exe", "run"]}}}
chk("mine" in ex.engine_names(cfg_custom), "自定义档出现在 engine_names")
e = ex.resolve_engine("mine", cfg_custom)
chk(e["executor"] == "skydive" and e["planner_model"] == "new-brain"
    and e["planner_base_url"] == "https://example.test/v1" and e["planner_key_env"] == "MY_KEY"
    and e["skydive_cmd"] == ["x.exe", "run"], f"自定义档字段 → {e}")
chk(e["source"] == "bridge.toml[engines]", "自定义档 source")

cfg_over = {"engines": {"freefall-max": {"planner_model": "override-model"}}}
e = ex.resolve_engine("freefall-max", cfg_over)
chk(e["planner_model"] == "override-model" and e["executor"] == "freefall", "自定义可覆盖内置档字段")

try:
    ex.resolve_engine("nope", cfg_custom)
    chk(False, "未知档应抛 ValueError")
except ValueError as err:
    chk("nope" in str(err) and "freefall" in str(err), "未知档抛 ValueError 列可用档")

e = ex.resolve_engine("fallback", {"engines": {"fallback": {"note": "只写了 note"}}})
chk(e["executor"] == "freefall", "自定义档缺 executor 默认 freefall")

# ---------- 2. apply_settings 优先级 ----------
a = mkargs(engine="freefall-max")
eff = vb.apply_settings(a, {})
chk(eff["executor"] == "freefall" and eff["planner_model"] == "qwen4-max" and eff["engine"] == "freefall-max",
    f"档位切模型 → {eff['executor']}/{eff['planner_model']}/{eff['engine']}")
chk(a.engine == "freefall-max" and a.executor == "freefall" and a.planner_model == "qwen4-max", "args 回写")

cfg_eng = {"engine": "skydive"}
eff = vb.apply_settings(mkargs(), cfg_eng)
chk(eff["executor"] == "skydive" and eff["engine"] == "skydive", "bridge.toml engine=skydive 生效")

cfg_eng = {"engine": "skydive"}
eff = vb.apply_settings(mkargs(engine="freefall-max"), cfg_eng)
chk(eff["executor"] == "freefall" and eff["planner_model"] == "qwen4-max" and eff["engine"] == "freefall-max",
    "CLI --engine 覆盖 toml engine")

a = mkargs(engine="freefall-max", planner_model="cli-model")
eff = vb.apply_settings(a, {})
chk(eff["planner_model"] == "cli-model" and eff["engine"] == "freefall-max", "CLI --planner-model 覆盖档位")

a = mkargs(engine="skydive", executor="freefall")
eff = vb.apply_settings(a, {})
chk(eff["executor"] == "freefall" and eff["planner_model"] == "qwen3.8-flash", "CLI --executor 覆盖档位")

cfg = {"engine": "freefall-max", "planner_model": "toml-model", "executor": "skydive"}
eff = vb.apply_settings(mkargs(), cfg)
chk(eff["planner_model"] == "qwen4-max" and eff["executor"] == "freefall", "档位 > toml 顶层字段")

cfg = {"planner_model": "toml-model", "executor": "skydive"}
eff = vb.apply_settings(mkargs(), cfg)
chk(eff["planner_model"] == "toml-model" and eff["executor"] == "skydive" and eff["engine"] == "",
    "不带档位 → 旧行为（toml 生效）")

cfg = {"engine": "mine", "engines": {"mine": {"executor": "skydive", "planner_model": "custom"}}}
eff = vb.apply_settings(mkargs(), cfg)
chk(eff["executor"] == "skydive" and eff["planner_model"] == "custom" and eff["engine"] == "mine",
    "自定义档走 apply_settings")

a = mkargs(engine="nope")
saved_out = sys.stdout
import io
buf = io.StringIO()
sys.stdout = buf
code = None
try:
    vb.apply_settings(a, {})
except SystemExit as exi:
    code = exi.code
finally:
    sys.stdout = saved_out
chk(code == 1 and "未知发动机档" in buf.getvalue(), "未知档 SystemExit(1) 并提示")

# ---------- 3. 自检报告 ----------
os.environ.setdefault("TOKEN_PLAN_API_KEY", "dummy")
rep = ex.engine_report({})
chk("freefall" in rep and "freefall-max" in rep and "skydive" in rep and "qwen4-max" in rep, "自检含三档与模型")
chk("key✓" in rep, "key 已设显示 key✓")
cfg_bad = {"engines": {"ghost": {"executor": "skydive", "skydive_cmd": ["__no_such_exe__.exe", "run"],
                                 "planner_key_env": "__NO_SUCH_KEY__"}}}
rep2 = ex.engine_report(cfg_bad)
line = [l for l in rep2.splitlines() if l.startswith("ghost")][0]
chk("可执行✗未安装" in line, f"不存在的 skydive 可执行 → 未安装 ({line[:60]}…)")
_saved_key = os.environ.pop("TOKEN_PLAN_API_KEY", None)
try:
    rep2b = ex.engine_report(cfg_bad)
finally:
    if _saved_key is not None:
        os.environ["TOKEN_PLAN_API_KEY"] = _saved_key
line_b = [l for l in rep2b.splitlines() if l.startswith("ghost")][0]
chk("key✗未设" in line_b, "key 环境变量全缺失 → key✗未设")
cfg_noreg = {"engines": {"bad": {"executor": "not-an-executor"}}}
rep3 = ex.engine_report(cfg_noreg)
chk("执行器✗未注册" in [l for l in rep3.splitlines() if l.startswith("bad")][0].replace("", ""),
    "未注册执行器 → 执行器✗未注册")

# ---------- 4. CLI 冒烟 ----------
rc, out = run_cli(["--list-engines"])
chk(rc == 0 and "freefall-max" in out and "skydive" in out, f"--list-engines 退出 0 列出档位 (rc={rc})")

rc, out = run_cli(["--engine", "nope", "--text", "hi"])
chk(rc == 1 and "未知发动机档" in out, f"--engine nope 退出 1 (rc={rc})")

rc, out = run_cli(["--engine", "freefall-max", "--text", "你好", "--fake-busy", "1",
                   "--no-log", "--wake", "", "--mem", "off", "--announce", "off"])
chk("[发动机] 档位=freefall-max" in out and "大脑=qwen4-max" in out,
    f"CLI --engine freefall-max 横幅含档位/大脑 (rc={rc})")

print(f"\n--- {passed} pass / {failed} fail")
sys.exit(0 if failed == 0 else 1)
