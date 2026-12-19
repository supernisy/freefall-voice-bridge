"""decouple-executor-port 单测：执行器契约（注册/查找/能力声明/命令组装/委托）。"""
import os
import sys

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


# ---------- 1. 注册表 ----------
chk("freefall" in ex.available(), "freefall 执行器已注册")
e = ex.get_executor("freefall")
chk(isinstance(e, ex.FreefallExecutor), "get_executor('freefall') 返回适配器")
chk("roi" in e.capabilities and "stdout.events" in e.capabilities, "freefall 声明能力: roi/stdout.events")
try:
    ex.get_executor("nope")
    ok = False
except ValueError as err:
    ok = ("未知执行器" in str(err)) and ("freefall" in str(err))
chk(ok, "未知执行器明确报错并列出可用项")
chk(ex.get_executor("FREEFALL").name == "freefall", "名字大小写不敏感")

# ---------- 2. freefall 命令组装 ----------
cmd_d = e.build_cmd("打开记事本", dry_run=True)
chk("--dry-run" in cmd_d and "--no-tap" in cmd_d and "--live" not in cmd_d, "dry-run 命令组装")
chk("openai-compatible:qwen3.8-flash" in cmd_d and "--max-turns" in cmd_d, "provider/max-turns 在命令中")
chk("打开记事本" in cmd_d, "任务文本进命令")
cmd_l = e.build_cmd("打开记事本", dry_run=False)
chk("--live" in cmd_l and "--yes-live" in cmd_l and "--no-confirm" in cmd_l, "live 命令组装")


# ---------- 3. 插拔委托：Bridge.execute 走参数指定的执行器 ----------
@ex.register
class FakeExec(ex.Executor):
    name = "fake-test"
    capabilities = frozenset({"fake"})
    seen = []

    def run(self, text, bridge):
        FakeExec.seen.append((text, getattr(bridge, "tag", None)))
        return 0


class A:
    executor = "fake-test"


b = vb.Bridge.__new__(vb.Bridge)
b.args = A()
b.tag = "bridge-obj"
rc = b.execute("测试任务")
chk(rc == 0 and FakeExec.seen == [("测试任务", "bridge-obj")], "Bridge.execute 委托给注册的插拔执行器")
chk("fake-test" in ex.available(), "新执行器注册进注册表（换手零改语音层）")

# ---------- 4. 配置绑定执行器 ----------
import argparse


def mk(**kw):
    a = argparse.Namespace(wake=None, followup_sec=None, wake_join_sec=None, stop_words=None,
                           no_vad=False, vad_thr=None, vp=True, vp_thr=None, mem=None,
                           executor=None, stop_instant=True, stop_buffer=0.4, fake_busy=0,
                           no_log=True, log_dir="logs", wav=None, wav2=None, wav_mic=False,
                           dry_run=False, kws=None, kws_thr=None, kws_score=None,
                           kws_model=None, roi=None)
    for k, v in kw.items():
        setattr(a, k, v)
    return a


chk(vb.apply_settings(mk(executor="fake-test"), {})["executor"] == "fake-test", "CLI --executor 生效")
chk(vb.apply_settings(mk(), {"executor": "fake-test"})["executor"] == "fake-test", "toml executor 生效")
chk(vb.apply_settings(mk(), {})["executor"] == "freefall", "默认执行器 freefall")

print(f"\n--- {passed} pass / {failed} fail")
sys.exit(0 if failed == 0 else 1)
