"""add-confirm-gate 单测：敏感判定/确认词纯函数 / 可配词表 / 任务前确认（通过·拒绝·超时·忽略无关话）/
动作级确认（挂起恢复/拒绝/超时/已确认跳过/无循环安全侧）/ 执行器接入（freefall 假子进程·pulse 代理）/
真实语音路径（确认期间只收确认词，其他话吞掉）/ 配置与 CLI。"""
import argparse
import asyncio
import contextlib
import io
import os
import subprocess
import sys
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import confirm_gate as cg
import executors as ex_mod
import pulse_sense
import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += not bool(cond)


cg.reset()

# ============================================================
# 1. is_sensitive 纯函数
# ============================================================
chk(len(cg.DANGER_KEYWORDS) >= 20, f"内置敏感词 {len(cg.DANGER_KEYWORDS)} 个（≥20）")
for kw in ("删除", "清空", "格式化", "发送", "提交", "支付", "转账", "关机", "重启", "卸载", "退出登录"):
    chk(kw in cg.DANGER_KEYWORDS, f"内置表含「{kw}」")
for text, kw in (("帮我删除桌面的临时文件", "删除"), ("把回收站清空", "清空"), ("格式化 D 盘", "格式化"),
                 ("给张三发送邮件", "发送"), ("提交这个表单", "提交"), ("扫码支付订单", "支付"),
                 ("给妈妈转账 100 元", "转账"), ("帮我关机", "关机"), ("重启一下电脑", "重启"),
                 ("卸载这个软件", "卸载"), ("退出登录当前账号", "退出登录")):
    hit, why = cg.is_sensitive(text)
    chk(hit and kw in why, f"is_sensitive：{text[:10]}… → 命中（{why}）")
for text in ("打开记事本", "把音量调到 20%", "帮我画一个红色圆形", "看看屏幕上写了什么", "截图保存到桌面"):
    hit, why = cg.is_sensitive(text)
    chk(hit is False and why == "", f"is_sensitive：普通任务「{text[:10]}」不打扰")

hit, why = cg.is_sensitive("打开记事本", action='type "delete"')
chk(hit and "delete" in why, f"动作级：type delete → 命中（{why}）")
hit, why = cg.is_sensitive("打开记事本", action="click 500 300")
chk(hit is False, "动作级：普通 click 不命中")
hit, why = cg.is_sensitive("打开记事本", action="press alt+f4", window_title="文档1* - 记事本")
chk(hit and "未保存" in why, f"窗口线索：未保存标题 + 关闭动作 → 命中（{why}）")
hit, why = cg.is_sensitive("打开记事本", action="press alt+f4", window_title="计算器")
chk(hit is False, "窗口线索：非未保存标题 + 关闭动作 → 不命中")
hit, why = cg.is_sensitive("打开记事本", action="type 删除", keywords=())
chk(hit is False, "自定义空词表 → 删除也不命中（可配覆盖）")
hit, why = cg.is_sensitive("去爆破大楼", keywords=("爆破",))
chk(hit and "爆破" in why, "自定义敏感词 → 命中")

# configure：额外敏感词 / 自定义确认词
cfg = cg.configure(extra_keywords=("爆破", "抹掉"))
chk("爆破" in cfg["keywords"] and "删除" in cfg["keywords"], "configure(extra_keywords)：追加在内置表后")
chk(cg.is_sensitive("去爆破大楼")[0] and cg.is_sensitive("把日志抹掉")[0], "configure：额外敏感词生效")
cg.reset()
chk(cg.is_sensitive("去爆破大楼")[0] is False, "reset()：额外敏感词清掉")

# ============================================================
# 2. match_confirm 纯函数
# ============================================================
for w in ("确认", "确定", "继续", "好的", "好", "可以", "执行", "同意", "允许", "没问题", "是的",
          "确认吧", "好的，继续", "确认执行", "可以执行", "没问题继续", "ok", "OK", "yes", "确认！"):
    chk(cg.match_confirm(w) == "yes", f"match_confirm：{w!r} → yes")
for w in ("取消", "算了", "不要", "不行", "停", "停止", "拒绝", "不", "别", "不用了", "取消吧",
          "不要执行", "不确认", "先不要", "取消操作", "no", "cancel", "stop", "算了！"):
    chk(cg.match_confirm(w) == "no", f"match_confirm：{w!r} → no")
for w in ("", "  ", "打开记事本", "今天天气怎么样", "确认一下天气", "把好的文件移动一下", "hello world"):
    chk(cg.match_confirm(w) is None, f"match_confirm：{w!r} → None（与确认无关）")
chk(cg.match_confirm("收到", yes_words=("收到",)) == "yes", "match_confirm：自定义确认词 → yes")
chk(cg.match_confirm("确认", yes_words=("收到",)) is None, "match_confirm：自定义确认词覆盖默认词表")
cg.reset()
chk(cg.match_confirm("确认") == "yes", "reset 后默认词表恢复")
chk(cg.short_task("  帮我\n删除   文件 ") == "帮我 删除 文件", "short_task：空白折叠")
chk(len(cg.short_task("很长的任务" * 20)) == cg.TASK_MAX_CHARS and cg.short_task("很长的任务" * 20).endswith("…"),
    "short_task：超长截断带 …")
p = cg.confirm_prompt("删除临时文件", "任务含敏感词「删除」", 8.0)
chk("删除临时文件" in p and "说确认继续" in p and "8秒" in p, f"confirm_prompt：含任务/选择/超时（{p}）")


# ============================================================
# Bridge 测试基座（复用 test_owner_profile 的 BArgs 形态 + confirm 字段）
# ============================================================
class BArgs:
    wake = ["电脑"]
    followup_sec = 25
    wake_join_sec = 10
    stop_words = {"停止", "停"}
    no_vad = True
    vad_thr = 0.01
    vp = False
    vp_thr = None
    mem = "off"
    executor = "freefall"
    workmem = "off"
    workmem_turns = 5
    workmem_ttl = 300.0
    stop_instant = True
    stop_buffer = 0.4
    fake_busy = 0
    no_log = True
    log_dir = "logs"
    wav = None
    wav2 = None
    wav_mic = False
    dry_run = True
    kws = "off"
    kws_thr = 0.25
    kws_score = 1.0
    kws_model = None
    roi = "off"
    text = None
    asr = "local"
    harness = "on"
    announce = "console"
    tts_provider = "sapi"
    tts_voice = None
    tts_rate = None
    tts_interrupt = "off"
    barge_in = "off"
    trace_file = None
    mailbox = "on"
    mailbox_max = 5
    mem_distill = "off"
    distill_batch = 8
    distill_queue = None
    eyes = "off"
    eyes_camera = 0
    watch = "off"
    watch_interval = 2.0
    watch_leave_sec = 12.0
    watch_arrive_frames = 2
    eyes_context = "off"
    shell = "off"
    stop_hotkey = "ctrl+alt+space"
    confirm = "on"
    confirm_timeout = 0.4
    confirm_keywords = None
    confirm_yes_words = None
    confirm_no_words = None


def make_args(confirm="on", timeout=0.4, **kw):
    a = BArgs()
    a.confirm = confirm
    a.confirm_timeout = timeout
    for k, v in kw.items():
        setattr(a, k, v)
    return a


async def run_task_scenario(task_text, actions, confirm="on", timeout=0.3, wake=None):
    """跑 _run_task；等确认挂起后依次喂入 actions（"__wait_timeout__"=等超时）。返回 (bridge, 输出, 执行调用)。"""
    args = make_args(confirm=confirm, timeout=timeout, text="测试")
    if wake is not None:
        args.wake = wake
    b = vb.Bridge(args)
    exec_calls = []

    def fake_exec(text):
        exec_calls.append(text)
        return 0

    b.execute = fake_exec
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        task = asyncio.create_task(b._run_task(task_text, "测试"))
        for act in actions:
            t0 = time.time()
            while (not getattr(b, "_confirm_pending", False)) and not task.done() and time.time() - t0 < 3:
                await asyncio.sleep(0.01)
            if task.done():
                break
            await asyncio.sleep(0.04)
            if act == "__wait_timeout__":
                await task
                break
            await b.on_sentence(act, "文字")
            await asyncio.sleep(0.04)
        if not task.done():
            await asyncio.wait_for(task, timeout=8)
    return b, buf.getvalue(), exec_calls


def last_turn(b):
    return b.harness.turns[-1].to_dict()


def stage_names(turn):
    return [s["name"] for s in turn.get("stages", [])]


def stage_note(turn, name):
    return " | ".join(str(s.get("note") or "") for s in turn.get("stages", []) if s.get("name") == name)


# ============================================================
# 3. 任务前确认：通过 / 拒绝 / 超时
# ============================================================
b, out, execs = asyncio.run(run_task_scenario("帮我删除桌面的临时文件", ["确认"]))
t = last_turn(b)
chk(len(execs) == 1 and "删除桌面的临时文件" in execs[0], "任务前确认：说「确认」→ 执行器被调用")
chk(t["outcome"] == "确认通过", f"任务前确认：trace outcome=确认通过（{t['outcome']}）")
chk("confirm" in stage_names(t) and "确认通过" in stage_note(t, "confirm"),
    f"任务前确认：trace 写 confirm 段（确认闸）（{stage_note(t, 'confirm')}）")
chk("[播报]" in out and "说确认继续" in out and "要执行" in out, "任务前确认：播报确认句（含任务/确认/取消）")
chk("确认闸=" in out, f"编排 digest 含 确认闸 段（{[ln for ln in out.splitlines() if '编排' in ln][-1][:80]}）")
chk("已确认 → 继续执行" in out, "任务前确认：打印 已确认 → 继续执行")
chk(b.confirm_stat == {"asked": 1, "yes": 1, "no": 0, "timeout": 0}, f"确认统计 yes（{b.confirm_stat}）")

b, out, execs = asyncio.run(run_task_scenario("把回收站清空", ["取消"]))
t = last_turn(b)
chk(execs == [], "任务前确认：说「取消」→ 执行器不被调用")
chk(t["outcome"] == "确认取消" and "confirm" in stage_names(t), f"取消：outcome=确认取消（{t['outcome']}）")
chk("已取消" in stage_note(t, "confirm") and "主人取消" in out, "取消：打印主人取消")
chk("已取消，没有执行" in out, "取消：播报已取消提示")
chk(b.confirm_stat == {"asked": 1, "yes": 0, "no": 1, "timeout": 0}, f"确认统计 no（{b.confirm_stat}）")

b, out, execs = asyncio.run(run_task_scenario("帮我格式化 D 盘", ["__wait_timeout__"], timeout=0.25))
t = last_turn(b)
chk(execs == [], "任务前确认：超时 → 执行器不被调用")
chk(t["outcome"] == "确认超时" and "超时" in stage_note(t, "confirm"), f"超时：outcome=确认超时（{t['outcome']}）")
chk("无回应 → 自动取消" in out and "已取消，没有执行" in out, "超时：打印并播报自动取消")
chk(b.confirm_stat == {"asked": 1, "yes": 0, "no": 0, "timeout": 1}, f"确认统计 timeout（{b.confirm_stat}）")

# 确认期间非确认词吞掉不执行，之后确认仍可放行
b, out, execs = asyncio.run(run_task_scenario("帮我关机", ["打开记事本", "好的"]))
t = last_turn(b)
chk("等待确认中，忽略" in out and "打开记事本" in out, "确认期间：非确认词被吞掉并打印忽略")
chk(len(execs) == 1 and "打开记事本" not in execs[0] and "关机" in execs[0],
    f"确认期间：非确认词未被执行（{execs}）")
chk(t["outcome"] == "确认通过" and "已确认" in out, "确认期间：之后说「好的」仍放行")

# 带唤醒词的确认（「电脑，确认」→ 剥掉唤醒词匹配）
b, out, execs = asyncio.run(run_task_scenario("帮我卸载这个软件", ["电脑，确认"], wake=["电脑"]))
chk(len(execs) == 1 and last_turn(b)["outcome"] == "确认通过", "确认词可带唤醒词（电脑，确认）")

# 普通任务不打扰
b, out, execs = asyncio.run(run_task_scenario("打开记事本", [], confirm="on"))
t = last_turn(b)
chk(len(execs) == 1 and t["outcome"] == "任务成功", "普通任务：confirm on 也不暂停，直接执行成功")
chk("确认闸" not in out and b.confirm_stat["asked"] == 0, "普通任务：不播报确认句、不计确认次数")
chk("confirm" not in stage_names(t), "普通任务：trace 无 confirm 段")

# 默认关闭：敏感任务也直冲
b, out, execs = asyncio.run(run_task_scenario("帮我删除桌面的临时文件", [], confirm="off"))
t = last_turn(b)
chk(len(execs) == 1 and t["outcome"] == "任务成功", "默认关闭(off)：敏感任务直接执行不暂停")
chk("确认闸" not in out and "confirm" not in stage_names(t), "默认关闭(off)：无确认输出/无 trace 段")

# ============================================================
# 4. 动作级 confirm_action（执行器线程调用 → 调度到事件循环等确认）
# ============================================================
async def action_scenario(answer, confirm="on", timeout=0.3, approved=False, action='type "删除"',
                          task="打开记事本"):
    args = make_args(confirm=confirm, timeout=timeout, text="测试")
    b = vb.Bridge(args)
    b.loop = asyncio.get_running_loop()
    b._confirm_task_approved = approved
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fut = asyncio.get_running_loop().run_in_executor(None, lambda: b.confirm_action(task, action, None))
        if answer is not None:
            t0 = time.time()
            while not getattr(b, "_confirm_pending", False) and time.time() - t0 < 3:
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.04)
            await b.on_sentence(answer, "文字")
        ok = await fut
    return b, buf.getvalue(), ok


b, out, ok = asyncio.run(action_scenario("确认"))
chk(ok is True and b.confirm_stat["yes"] == 1, "动作级：确认 → confirm_action 返回 True")
chk("确认闸" in out and "已确认" in out, "动作级：打印确认闸日志")
t = last_turn(b)
chk(t["outcome"] == "确认通过" and "confirm" in stage_names(t), "动作级：独立 trace outcome=确认通过")

b, out, ok = asyncio.run(action_scenario("取消"))
chk(ok is False and b.confirm_stat["no"] == 1 and "主人取消" in out, "动作级：取消 → 返回 False")

b, out, ok = asyncio.run(action_scenario(None, timeout=0.22))
chk(ok is False and b.confirm_stat["timeout"] == 1 and "自动取消" in out, "动作级：超时 → 返回 False")

b, out, ok = asyncio.run(action_scenario(None, approved=True))
chk(ok is True and b.confirm_stat["asked"] == 0 and "确认闸" not in out,
    "动作级：本轮任务执行前已确认 → 动作级不重复问")

b, out, ok = asyncio.run(action_scenario(None, confirm="off"))
chk(ok is True and b.confirm_stat["asked"] == 0 and "确认闸" not in out, "动作级：confirm off → 直接放行")

# 无事件循环 / 已有确认挂起 → 安全侧取消（不执行动作）
b_nl = vb.Bridge(make_args(confirm="on"))
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    ok_nl = b_nl.confirm_action("打开记事本", 'type "删除"', None)
chk(ok_nl is False and "安全侧取消动作" in buf.getvalue(), "动作级：事件循环未运行 → 安全侧取消")

b_p = vb.Bridge(make_args(confirm="on"))
b_p._confirm_pending = True
with contextlib.redirect_stdout(io.StringIO()) as bp:
    ok_p = b_p.confirm_action("打开记事本", 'type "删除"', None)
b_p._confirm_pending = False
chk(ok_p is False and "已有确认在等待" in bp.getvalue(), "动作级：已有确认挂起 → 并行动作安全侧取消")

# 动作级 + 进程挂起/恢复：真实子进程验证 _suspend/_resume
p_sleep = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(12)"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    ok_sus = vb._suspend_process(p_sleep)
    time.sleep(0.12)
    import psutil
    st = ""
    if ok_sus:
        try:
            st = psutil.Process(p_sleep.pid).status()
        except Exception:
            st = ""
    chk(ok_sus and st == psutil.STATUS_STOPPED, f"进程挂起：_suspend_process → psutil 状态 stopped（{st}）")
    ok_res = vb._resume_process(p_sleep)
    time.sleep(0.1)
    chk(ok_res and p_sleep.poll() is None, "进程恢复：_resume_process 后进程仍活着（未杀）")
finally:
    try:
        p_sleep.kill()
    except Exception:
        pass
    try:
        p_sleep.wait(timeout=5)
    except Exception:
        pass

# 动作级拒绝时挂起的子进程会被杀

class FakeProc:
    def __init__(self):
        self.pid = 0
        self.killed = False

    def poll(self):
        return -9 if self.killed else None

    def kill(self):
        self.killed = True


async def deny_kill_scenario():
    args = make_args(confirm="on", timeout=0.2)
    b = vb.Bridge(args)
    b.loop = asyncio.get_running_loop()
    proc = FakeProc()

    def fake_suspend(p):
        return True

    orig_s, orig_r = vb._suspend_process, vb._resume_process
    vb._suspend_process, vb._resume_process = fake_suspend, lambda p: True
    try:
        fut = asyncio.get_running_loop().run_in_executor(None, lambda: b.confirm_action("打开记事本", 'type "删除"', proc))
        ok = await fut
    finally:
        vb._suspend_process, vb._resume_process = orig_s, orig_r
    return b, proc, ok


buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    b_dk, proc_dk, ok_dk = asyncio.run(deny_kill_scenario())
chk(ok_dk is False and proc_dk.killed, "动作级超时 + 挂起子进程 → 杀进程收尾（未确认不继续）")
chk("已挂起执行器子进程" in buf.getvalue() and "已终止执行器子进程" in buf.getvalue(),
    "动作级：打印挂起与终止日志")


async def allow_resume_scenario():
    args = make_args(confirm="on", timeout=0.3)
    b = vb.Bridge(args)
    b.loop = asyncio.get_running_loop()
    proc = FakeProc()
    resumed = {"n": 0}
    orig_s, orig_r = vb._suspend_process, vb._resume_process
    vb._suspend_process, vb._resume_process = (lambda p: True), (lambda p: resumed.__setitem__("n", resumed["n"] + 1) or True)
    try:
        fut = asyncio.get_running_loop().run_in_executor(None, lambda: b.confirm_action("打开记事本", 'type "删除"', proc))
        t0 = time.time()
        while not b._confirm_pending and time.time() - t0 < 3:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.04)
        await b.on_sentence("确认", "文字")
        ok = await fut
    finally:
        vb._suspend_process, vb._resume_process = orig_s, orig_r
    return ok, proc, resumed


with contextlib.redirect_stdout(io.StringIO()):
    ok_ar, proc_ar, resumed_ar = asyncio.run(allow_resume_scenario())
chk(ok_ar is True and not proc_ar.killed and resumed_ar["n"] == 1, "动作级通过 → 恢复子进程（不杀）")

# ============================================================
# 5. 执行器接入：FreefallExecutor.run（假子进程）
# ============================================================
class FakeStdoutProc:
    def __init__(self, lines, pid=424242):
        self.stdout = iter(lines)
        self.pid = pid
        self._rc = 0
        self.killed = False

    def wait(self, timeout=None):
        return self._rc

    def poll(self):
        return self._rc if self.killed else None

    def kill(self):
        self.killed = True
        self._rc = -9


class ExecBridge:
    def __init__(self, allow):
        self.args = types.SimpleNamespace(dry_run=True)
        self.proc = None
        self.last_actions = []
        self.allow = allow
        self.gate_calls = []

    def confirm_action(self, text, action, proc=None, window_title=None):
        self.gate_calls.append((text, action, proc))
        return self.allow


orig_popen = ex_mod.subprocess.Popen
try:
    fake_p = FakeStdoutProc(["task: 删除文件\n", "cmd 1.1  type 删除\n", "cmd 1.2  done\n"])
    ex_mod.subprocess.Popen = lambda *a, **k: fake_p
    b_deny = ExecBridge(allow=False)
    with contextlib.redirect_stdout(io.StringIO()) as fe_out:
        rc_deny = ex_mod.FreefallExecutor().run("帮我删除文件", b_deny)
    chk(rc_deny == ex_mod.CONFIRM_CANCEL_RC == 130, f"FreefallExecutor：动作被确认闸拒绝 → 退出码 130（{rc_deny}）")
    chk(len(b_deny.gate_calls) == 1 and b_deny.gate_calls[0][1] == "type 删除"
        and b_deny.gate_calls[0][2] is fake_p, "FreefallExecutor：命中动作行带着子进程句柄交给 confirm_action")
    chk(fake_p.killed and b_deny.last_actions == [] and b_deny.proc is None,
        "FreefallExecutor：拒绝 → 杀子进程、动作不记入 last_actions、proc 清空")
    chk("确认闸" in fe_out.getvalue(), "FreefallExecutor：打印确认闸取消")

    fake_p2 = FakeStdoutProc(["task: 删除文件\n", "cmd 1.1  click 100 200\n", "cmd 1.2  done\n"])
    ex_mod.subprocess.Popen = lambda *a, **k: fake_p2
    b_allow = ExecBridge(allow=True)
    with contextlib.redirect_stdout(io.StringIO()):
        rc_allow = ex_mod.FreefallExecutor().run("帮我删除文件", b_allow)
    chk(rc_allow == 0 and b_allow.gate_calls and b_allow.gate_calls[0][1] == "click 100 200"
        and b_allow.last_actions == ["click 100 200"], "FreefallExecutor：确认通过 → 继续执行、动作摘要保留")
finally:
    ex_mod.subprocess.Popen = orig_popen

# ============================================================
# 6. pulse 执行器：_ConfirmActor 代理 + PulseExecutor 接线
# ============================================================
class InnerActor:
    def __init__(self):
        self.calls = []

    def execute(self, act, scale=(1.0, 1.0)):
        self.calls.append(dict(act))
        return "type 删除"


class GateBridge:
    def __init__(self, allow):
        self.allow = allow
        self.calls = []

    def confirm_action(self, task_text, action, proc=None, window_title=None):
        self.calls.append((task_text, action))
        return self.allow


pa = ex_mod._ConfirmActor(InnerActor(), GateBridge(allow=False), "打开记事本")
raised = False
try:
    pa.execute({"kind": "type", "text": "删除"})
except RuntimeError:
    raised = True
chk(raised and pa.blocked and pa.inner.calls == [], "_ConfirmActor：拒绝 → 抛错且内层动作不执行")
pa2 = ex_mod._ConfirmActor(InnerActor(), GateBridge(allow=True), "打开记事本")
tag = pa2.execute({"kind": "type", "text": "删除"})
chk(tag == "type 删除" and not pa2.blocked and len(pa2.inner.calls) == 1, "_ConfirmActor：放行 → 调用内层并返回标签")
chk(pa2.bridge.calls and pa2.bridge.calls[0] == ("打开记事本", 'type "删除"'), "_ConfirmActor：把动作标签交给 confirm_action")


class FakeFrames:
    def start(self):
        pass

    def stop(self):
        pass


class FakeLoop:
    made = []

    def __init__(self, task, planner, actor, frames, max_turns=12, cancel=None, log=None):
        self.task = task
        self.actor = actor
        FakeLoop.made.append(self)

    def run(self):
        try:
            self.actor.execute({"kind": "type", "text": "删除"}, scale=(1.0, 1.0))
        except Exception as e:
            print("  [pulse·动作失败] confirm:", e, flush=True)
        return {"ok": True, "turns": 1, "actions": [], "say": "", "elapsed_ms": 10, "reason": "完成"}


orig_loop = pulse_sense.PulseLoop
try:
    pulse_sense.PulseLoop = FakeLoop
    pb_args = types.SimpleNamespace(dry_run=True, confirm="on", pulse_fps=3.0, pulse_change_thr=1.0,
                                    pulse_max_turns=12, planner_model="m", planner_base_url="u",
                                    planner_key_env="K")
    inner1 = InnerActor()
    gate1 = GateBridge(allow=False)
    bridge1 = types.SimpleNamespace(args=pb_args, pulse_frames=FakeFrames(), pulse_planner=object(),
                                    pulse_actor=inner1, confirm_action=gate1.confirm_action,
                                    last_actions=[], proc=None)
    with contextlib.redirect_stdout(io.StringIO()) as pe_out:
        rc1 = ex_mod.PulseExecutor().run("打开记事本", bridge1)
    chk(rc1 == 1 and inner1.calls == [], "PulseExecutor：确认闸拒绝动作 → rc=1 且内层动作未执行")
    chk("确认闸已取消" in pe_out.getvalue(), "PulseExecutor：原因标 确认闸已取消")

    inner2 = InnerActor()
    gate2 = GateBridge(allow=True)
    bridge2 = types.SimpleNamespace(args=pb_args, pulse_frames=FakeFrames(), pulse_planner=object(),
                                    pulse_actor=inner2, confirm_action=gate2.confirm_action,
                                    last_actions=[], proc=None)
    with contextlib.redirect_stdout(io.StringIO()):
        rc2 = ex_mod.PulseExecutor().run("打开记事本", bridge2)
    chk(rc2 == 0 and len(inner2.calls) == 1, "PulseExecutor：确认闸放行 → 动作执行 rc=0")

    # confirm off 时不包代理（不调 confirm_action）
    pb_args_off = types.SimpleNamespace(dry_run=True, confirm="off", pulse_fps=3.0, pulse_change_thr=1.0,
                                        pulse_max_turns=12, planner_model="m", planner_base_url="u",
                                        planner_key_env="K")
    inner3 = InnerActor()
    gate3 = GateBridge(allow=False)
    bridge3 = types.SimpleNamespace(args=pb_args_off, pulse_frames=FakeFrames(), pulse_planner=object(),
                                    pulse_actor=inner3, confirm_action=gate3.confirm_action,
                                    last_actions=[], proc=None)
    with contextlib.redirect_stdout(io.StringIO()):
        rc3 = ex_mod.PulseExecutor().run("打开记事本", bridge3)
    chk(rc3 == 0 and len(inner3.calls) == 1 and gate3.calls == [], "PulseExecutor：confirm off 不包代理不打扰")
finally:
    pulse_sense.PulseLoop = orig_loop

# ============================================================
# 7. 语音整链路：确认期间只收确认词（其他话吞掉），确认后继续执行
# ============================================================
class FakeStream:
    def __init__(self, *a, **kw):
        pass

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        pass


class FakeAsrChannel:
    name = "fake"

    def __init__(self, script):
        self.script = list(script)
        self.t0 = None
        self._idx = 0

    def available(self):
        return True, "ok"

    def describe(self):
        return "fake-script"

    async def open(self):
        self.t0 = time.time()

    async def send(self, pcm):
        pass

    async def commit(self):
        pass

    async def recv(self, timeout=None):
        deadline = None if timeout is None else time.time() + timeout
        while True:
            if self._idx >= len(self.script):
                if timeout is None:
                    await asyncio.sleep(3600)
                await asyncio.sleep(timeout)
                raise asyncio.TimeoutError()
            due, ev = self.script[self._idx]
            wait = due - (time.time() - self.t0)
            if wait <= 0:
                self._idx += 1
                return dict(ev)
            if deadline is not None and time.time() + wait > deadline:
                await asyncio.sleep(max(0.0, deadline - time.time()))
                raise asyncio.TimeoutError()
            await asyncio.sleep(wait)

    async def close(self):
        pass


async def voice_confirm_e2e():
    script = [
        (0.05, {"type": "speech_started"}),
        (0.10, {"type": "completed", "text": "电脑，帮我删除桌面上的临时文件"}),
        (1.20, {"type": "speech_started"}),
        (1.25, {"type": "completed", "text": "电脑，打开记事本"}),
        (2.10, {"type": "speech_started"}),
        (2.15, {"type": "completed", "text": "电脑，确认"}),
    ]
    chan = FakeAsrChannel(script)
    args = make_args(confirm="on", timeout=4.0)
    args.text = None
    b = vb.Bridge(args)
    exec_calls = []

    def fake_exec(text):
        exec_calls.append(text)
        return 0

    b.execute = fake_exec
    orig_chan, orig_stream = vb.build_asr_channel, vb.sd.InputStream
    vb.build_asr_channel = lambda a: chan
    vb.sd.InputStream = FakeStream
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            task = asyncio.create_task(b.run())
            t0 = time.time()
            while time.time() - t0 < 9:
                if b.last_end and not b.busy and len(exec_calls) >= 1:
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.2)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
    finally:
        vb.build_asr_channel, vb.sd.InputStream = orig_chan, orig_stream
    return b, buf.getvalue(), exec_calls


b_v, out_v, execs_v = asyncio.run(voice_confirm_e2e())
turns_v = [x.to_dict() for x in b_v.harness.turns]
chk(len(execs_v) == 1 and "删除桌面上的临时文件" in execs_v[0],
    f"语音整链路：确认后执行原敏感任务（执行次数 {len(execs_v)}）")
chk(all("打开记事本" not in x for x in execs_v), "语音整链路：确认期间说的其它指令未被执行")
chk("等待确认中，忽略" in out_v and "打开记事本" in out_v, "语音整链路：确认期间其它话被吞掉并打印忽略")
chk("确认闸" in out_v and "已确认 → 继续执行" in out_v, "语音整链路：确认生效日志")
chk(any(x["outcome"] == "确认通过" for x in turns_v),
    f"语音整链路：trace 确认通过（{[x['outcome'] for x in turns_v]}）")
chk("删除桌面上的临时文件" in "".join(t.get("text", "") for t in turns_v if t["outcome"] == "确认通过"),
    "语音整链路：确认轮对应用原始指令")

# ============================================================
# 8. 配置合并（apply_settings）与 CLI help
# ============================================================
def base_ns(**kw):
    fields = ("wake", "followup_sec", "wake_join_sec", "stop_words", "vad_thr", "kws", "kws_thr",
              "kws_score", "roi", "mem", "engine", "executor", "pulse_fps", "pulse_change_thr",
              "pulse_max_turns", "workmem", "workmem_turns", "workmem_ttl", "chat", "chat_model",
              "chat_voice", "chat_aec", "chat_tasks", "asr", "asr_model", "realtime_model",
              "stt_model", "asr_idle_reconnect", "planner_model", "planner_base_url",
              "planner_key_env", "skydive_cmd", "harness", "announce", "trace_file",
              "tts_provider", "tts_voice", "tts_rate", "tts_stream", "tts_interrupt", "barge_in",
              "eyes", "eyes_camera", "watch", "watch_interval", "watch_leave_sec",
              "watch_arrive_frames", "eyes_context", "greet", "lock_on_away", "face_threshold",
              "mailbox", "mailbox_max", "fast_cmd", "mouth", "vp", "mem_distill", "distill_batch",
              "distill_queue", "shell", "stop_hotkey", "confirm", "confirm_timeout",
              "confirm_keywords", "confirm_words", "confirm_no_words")
    ns = argparse.Namespace(**{k: None for k in fields})
    for k, v in kw.items():
        setattr(ns, k, v)
    return ns


cg.reset()
ns = base_ns()
with contextlib.redirect_stdout(io.StringIO()):
    eff = vb.apply_settings(ns, {})
chk(ns.confirm == "off" and ns.confirm_timeout == 8.0 and eff["confirm"] == "off",
    f"apply_settings：默认 off / 8.0s（{ns.confirm} / {ns.confirm_timeout}）")
chk(ns.confirm_keywords == [] and ns.confirm_yes_words is None, "apply_settings：默认无额外敏感词/不覆盖确认词")

ns = base_ns(confirm="on", confirm_timeout=2.5, confirm_keywords="爆破,抹掉", confirm_words="收到,执行")
with contextlib.redirect_stdout(io.StringIO()):
    eff = vb.apply_settings(ns, {})
chk(ns.confirm == "on" and ns.confirm_timeout == 2.5 and eff["confirm"] == "on"
    and eff["confirm_timeout"] == 2.5, "apply_settings：CLI --confirm on --confirm-timeout 2.5")
chk("爆破" in ns.confirm_keywords and "抹掉" in ns.confirm_keywords, f"apply_settings：额外敏感词（{ns.confirm_keywords}）")
chk(cg.is_sensitive("去爆破大楼")[0] and cg.match_confirm("收到") == "yes"
    and cg.match_confirm("好的") is None, "apply_settings：额外敏感词/自定义确认词写入 confirm_gate")

cg.reset()
ns = base_ns()
cfg = {"confirm": "on", "confirm_timeout": 3.0, "confirm_keywords": ["爆破"],
       "confirm_yes_words": ["收到"], "confirm_no_words": ["算了"]}
with contextlib.redirect_stdout(io.StringIO()):
    eff = vb.apply_settings(ns, cfg)
chk(ns.confirm == "on" and ns.confirm_timeout == 3.0 and ns.confirm_keywords == ["爆破"],
    "apply_settings：bridge.toml 可开启确认闸/超时/词表")
chk(cg.is_sensitive("爆破大楼")[0] and cg.match_confirm("收到") == "yes" and cg.match_confirm("算了") == "no"
    and cg.match_confirm("确认") is None, "apply_settings：toml 词表生效（确认词被覆盖）")
cg.reset()

ns_bad = base_ns()
with contextlib.redirect_stdout(io.StringIO()):
    vb.apply_settings(ns_bad, {"confirm_timeout": "abc"})
chk(ns_bad.confirm_timeout == 8.0, "apply_settings：非法超时回退 8.0")

# CLI help 列出参数
env = dict(os.environ)
env["PYTHONIOENCODING"] = "utf-8"
pr = subprocess.run([sys.executable, "voice_bridge.py", "--help"], cwd=HERE, env=env,
                    capture_output=True, text=True, timeout=40)
hout = (pr.stdout or "") + (pr.stderr or "")
chk(pr.returncode == 0 and "--confirm " in hout and "--confirm-timeout" in hout
    and "--confirm-keywords" in hout and "--confirm-words" in hout, "CLI --help 列出 --confirm/--confirm-timeout/--confirm-keywords/--confirm-words")

# banner 提及确认闸
with contextlib.redirect_stdout(io.StringIO()) as bb:
    vb.Bridge(make_args(confirm="on"))._print_runtime_banner()
chk("[确认闸] 开" in bb.getvalue() and "自动取消" in bb.getvalue(), "banner：--confirm on 打印确认闸摘要")
with contextlib.redirect_stdout(io.StringIO()) as bb2:
    vb.Bridge(make_args(confirm="off"))._print_runtime_banner()
chk("[确认闸]" not in bb2.getvalue(), "banner：--confirm off 不打印（零改动）")

cg.reset()
print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
