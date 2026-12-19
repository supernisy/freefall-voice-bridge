"""add-skydive-executor-adapter 单测：skydive 升级执行器适配器（命令模板/事件解析/缺失安全/端到端）。"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import executors as ex
import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += (not cond)


# ---------- 1. 注册与能力 ----------
chk("skydive" in ex.available(), f"skydive 已注册（{ex.available()}）")
sk = ex.get_executor("skydive")
chk(isinstance(sk, ex.SkydiveExecutor), "get_executor('skydive') 返回 SkydiveExecutor")
chk(sk.capabilities >= {"stdout.events", "jsonl.events", "actions.digest", "dry_run"},
    f"能力声明: {sorted(sk.capabilities)}")
chk(ex.get_executor("SKYDIVE").name == "skydive", "名字大小写不敏感")

# ---------- 2. 命令模板组装（纯函数） ----------
cmd = sk.build_cmd("打开记事本")
chk(cmd == ["skydive", "run", "--text", "打开记事本"], f"默认契约命令 → {cmd}")
cmd = sk.build_cmd("打开记事本", dry_run=True)
chk(cmd[-1] == "--dry-run" and "--text" in cmd, "dry_run 追加 --dry-run")
cmd = sk.build_cmd("打开记事本", template=["mysky", "task", "--goal", "{text}"])
chk(cmd == ["mysky", "task", "--goal", "打开记事本"], f"模板列表 {{text}} 占位替换 → {cmd}")
cmd = sk.build_cmd("打开记事本", template=["mysky", "agent"])
chk(cmd == ["mysky", "agent", "--text", "打开记事本"], "模板无占位 → 末尾追加 --text 任务")
cmd = sk.build_cmd("打开 记事本", dry_run=True, template=["mysky", "run", "--text", "{text}"])
chk(cmd == ["mysky", "run", "--text", "打开 记事本", "--dry-run"], "模板 + dry_run 追加干跑标记")
cmd = sk.build_cmd("任务", template='"C:\\Program Files\\Sky Dive\\skydive.exe" run --text {text}')
chk(cmd == ["C:\\Program Files\\Sky Dive\\skydive.exe", "run", "--text", "任务"],
    f"字符串模板保留带空格路径 → {cmd[:1]}")
chk(ex.split_cmd_template("") is None and ex.split_cmd_template(None) is None
    and ex.split_cmd_template([]) is None, "空模板 → None")

# ---------- 3. 事件行解析（JSONL + 文本前缀） ----------
chk(ex.parse_skydive_line('{"type":"action","action":"click 10 20"}') == ("action", "click 10 20"),
    "JSON action 行")
chk(ex.parse_skydive_line('{"type":"cmd","cmd":"type hello"}') == ("action", "type hello"),
    "JSON cmd 行也算动作")
chk(ex.parse_skydive_line('{"type":"result","text":"任务完成"}') == ("result", "任务完成"),
    "JSON result 行")
p, t = ex.parse_skydive_line('{"type":"error","message":"拿不到窗口"}')
chk(p == "error" and "拿不到窗口" in t, "JSON error 行")
p, t = ex.parse_skydive_line('{"type":"log","text":"思考中"}')
chk(p == "log" and t == "思考中", "JSON 其他类型 → log")
chk(ex.parse_skydive_line("action: press enter") == ("action", "press enter"), "文本 action: 前缀")
p, t = ex.parse_skydive_line("action: done")
chk(p == "log", "action: done 不算动作（过滤收尾）")
chk(ex.parse_skydive_line("result: 已打开") == ("result", "已打开"), "文本 result: 前缀")
chk(ex.parse_skydive_line("ERROR: 没找到") == ("error", "ERROR: 没找到"), "文本 error 前缀")
p, t = ex.parse_skydive_line("\x1b[32mturn 1 planning\x1b[0m")
chk(p == "log" and t == "turn 1 planning", "剥 ANSI 后普通日志")
long_line = '{"type":"action","cmd":"' + "x" * 90 + '"}'
chk(len(ex.parse_skydive_line(long_line)[1]) == ex.ACTION_MAX_CHARS, "动作摘要截断到 60 字符")

# ---------- 4. 可执行文件探测 ----------
chk(ex.resolve_executable(sys.executable) and os.path.isfile(ex.resolve_executable(sys.executable)),
    "resolve_executable 解析 python 可执行文件")
chk(ex.resolve_executable("definitely-no-such-binary-xyz") is None, "缺失可执行文件返回 None")

# ---------- 5. run()：假 skydive 脚本端到端（动作摘要 / 结果 / 环境 / dry-run） ----------
TMP = tempfile.mkdtemp(prefix="skydive-test-")
SCRIPT = os.path.join(TMP, "fake_skydive.py")
with open(SCRIPT, "w", encoding="utf-8") as f:
    f.write("""import json, os, sys
print(json.dumps({"type": "action", "cmd": "click 10 20"}), flush=True)
print("skydive-ok turn 1 planning", flush=True)
print(json.dumps({"type": "action", "action": "type hello"}, ensure_ascii=False), flush=True)
print(json.dumps({"type": "action", "action": "press enter"}, ensure_ascii=False), flush=True)
print(json.dumps({"type": "action", "action": "final click"}, ensure_ascii=False), flush=True)
print(json.dumps({"type": "result", "text": "任务完成"}, ensure_ascii=False), flush=True)
print(json.dumps({"type": "error", "message": "小警告"}, ensure_ascii=False), flush=True)
print(json.dumps({"type": "action", "action": "extra beyond keep"}, ensure_ascii=False), flush=True)
print("ARGS=" + "|".join(sys.argv[1:]), flush=True)
print("ENVKEY=" + os.environ.get("SKYDIVE_API_KEY", ""), flush=True)
print("ENVBASE=" + os.environ.get("SKYDIVE_BASE_URL", ""), flush=True)
""")

TPL = [sys.executable, SCRIPT, "run", "--text", "{text}"]

old_k = os.environ.get("TEST_SKY_KEY")
os.environ["TEST_SKY_KEY"] = "secret-sky"
try:
    args = SimpleNamespace(executor="skydive", skydive_cmd=TPL, dry_run=False,
                           planner_model="qwen3.8-flash", planner_base_url="https://gw.example/v1/",
                           planner_key_env="TEST_SKY_KEY", roi="on")
    b = vb.Bridge.__new__(vb.Bridge)
    b.args, b.proc, b.last_actions = args, None, []
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = b.execute("打开记事本")
    out = buf.getvalue()
    chk(rc == 0, f"假 skydive 执行成功 rc={rc}")
    chk(b.proc is None, "执行完 bridge.proc 清 None（刹车句柄不残留）")
    chk(b.last_actions == ["press enter", "final click", "extra beyond keep"],
        f"动作摘要保留最后 3 条写入 bridge.last_actions: {b.last_actions}")
    chk("[执行中] 执行器=skydive（升级适配器）LIVE" in out, "打印执行器=skydive 启动行")
    chk("[skydive·动作] click 10 20" in out and "[skydive·结果] 任务完成" in out,
        "动作/结果事件流式打印")
    chk("[skydive·错误] 小警告" in out and "[skydive] skydive-ok turn 1 planning" in out,
        "错误与普通日志行滚动展示")
    chk("ARGS=run|--text|打开记事本" in out, "任务文本经模板进入 argv")
    chk("ENVKEY=secret-sky" in out and "ENVBASE=https://gw.example/v1" in out,
        "SKYDIVE_API_KEY / SKYDIVE_BASE_URL 按规划配置透传")

    # dry-run
    args.dry_run = True
    b2 = vb.Bridge.__new__(vb.Bridge)
    b2.args, b2.proc, b2.last_actions = args, None, []
    buf2 = io.StringIO()
    with contextlib.redirect_stdout(buf2):
        rc2 = b2.execute("打开记事本")
    out2 = buf2.getvalue()
    chk(rc2 == 0 and "ARGS=run|--text|打开记事本|--dry-run" in out2, "dry_run 追加 --dry-run 进入 argv")
    chk("执行器=skydive（升级适配器）DRY" in out2, "dry_run 启动行标记 DRY")
finally:
    if old_k is None:
        os.environ.pop("TEST_SKY_KEY", None)
    else:
        os.environ["TEST_SKY_KEY"] = old_k

# ---------- 6. 未安装 Skydive：安全报错 127 + 指引 ----------
args_missing = SimpleNamespace(executor="skydive", skydive_cmd=["Z:/no/such/skydive-xyz", "run"],
                               dry_run=False, planner_model="qwen3.8-flash",
                               planner_base_url="https://gw.example/v1",
                               planner_key_env="TOKEN_PLAN_API_KEY", roi="on")
bm = vb.Bridge.__new__(vb.Bridge)
bm.args, bm.proc, bm.last_actions = args_missing, None, []
bufm = io.StringIO()
with contextlib.redirect_stdout(bufm):
    rcm = bm.execute("打开记事本")
outm = bufm.getvalue()
chk(rcm == 127, f"未安装 skydive 返回 127（rc={rcm}）")
chk("未找到可执行文件" in outm and "skydive_cmd" in outm, "缺失时打印安装/配置指引")
chk(bm.last_actions == [] and bm.proc is None, "缺失时不污染动作摘要/proc 状态")

# ---------- 7. 配置：executor=skydive + skydive_cmd（CLI > toml） ----------
class CfgArgs:
    wake = None
    followup_sec = None
    wake_join_sec = None
    stop_words = None
    vad_thr = None

    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


a = CfgArgs()
eff = vb.apply_settings(a, {"executor": "skydive", "skydive_cmd": ["s", "run", "--text", "{text}"]})
chk(eff["executor"] == "skydive" and a.skydive_cmd == ["s", "run", "--text", "{text}"]
    and eff["skydive_cmd"] == a.skydive_cmd, "toml executor=skydive + skydive_cmd 列表生效")
a2 = CfgArgs(executor="skydive", skydive_cmd="cli --text {text}")
eff2 = vb.apply_settings(a2, {"executor": "freefall"})
chk(eff2["executor"] == "skydive" and a2.skydive_cmd == "cli --text {text}",
    "CLI --executor / --skydive-cmd 覆盖 toml")

# ---------- 8. 文字座舱端到端：--executor skydive 换手零改语音层 ----------
VB = os.path.join(HERE, "voice_bridge.py")
tpl_str = f'"{sys.executable}" "{SCRIPT}" run --text {{text}}'
env = dict(os.environ)
env["PYTHONIOENCODING"] = "utf-8"
env.pop("TOKEN_PLAN_API_KEY", None)
try:
    r = subprocess.run([sys.executable, VB, "--no-log", "--text", "电脑，帮我看下",
                        "--mem", "off", "--no-vp", "--executor", "skydive",
                        "--skydive-cmd", tpl_str],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=60, env=env)
    out = (r.stdout or "") + (r.stderr or "")
    chk(r.returncode == 0, f"文字座舱 + skydive 适配器退出码 0（rc={r.returncode}）")
    chk("[执行器] skydive（可插拔；能力: actions.digest, dry_run, jsonl.events, stdout.events）" in out,
        "启动横幅显示 skydive 适配器及能力")
    chk("[skydive·动作] click 10 20" in out and "[skydive·结果] 任务完成" in out,
        "换手后事件流经适配器进入座舱输出")
    chk("ARGS=run|--text|帮我看下" in out, "闸门剥唤醒词后的任务文本传入 skydive（字符串模板解析）")
    chk("已记本轮（成功，动作 3 条）" in out, "会话工作记忆收到 skydive 动作摘要（契约打通）")
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print(f"\n--- {passed} pass / {failed} fail")
sys.exit(0 if failed == 0 else 1)
