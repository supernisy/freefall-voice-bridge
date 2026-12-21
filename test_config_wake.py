"""multi-wake-config 单测：词表唤醒 + bridge.toml 优先级 + 回归。"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += (not cond)


# ---------- 1. 工具函数 ----------
chk(vb._wake_list("电脑") == ["电脑"], "_wake_list('电脑') → ['电脑']")
chk(vb._wake_list("电脑,小助手") == ["小助手", "电脑"], "逗号分隔多词(按长度降序)")
chk(vb._wake_list(["电脑", "小助手", "电脑"]) == ["小助手", "电脑"], "去重+长度排序(确定性)")
chk(vb._wake_list("") == [] and vb._wake_list(None) == [], "空 → 关闭")
chk(vb.parse_wake_arg("") == [], "parse_wake_arg('') → []")
chk(vb.parse_wake_arg("电脑，小助手") == ["小助手", "电脑"], "中文逗号也认")

# ---------- 2. gate 词表唤醒 ----------
now = time.time()
far = now - 999
W = ["电脑", "小助手"]
# 任一词句首命中
a, c, w = vb.gate("小助手打开记事本", False, far, W)
chk(a == "task" and c == "打开记事本", f"小助手打开记事本 → task/{c} ({w})")
a, c, w = vb.gate("电脑，打开计算器", False, far, W)
chk(a == "task" and c == "打开计算器", f"电脑，打开计算器 → task/{c}")
a, c, w = vb.gate("嘿小助手打开浏览器", False, far, W)
chk(a == "task" and c == "打开浏览器", f"语气词前缀 → task/{c}")
a, c, w = vb.gate("小电脑帮我打开X", False, far, W)
chk(a == "ignore", f"句中电脑不算唤醒 → {w}")
a, c, w = vb.gate("打开计算器", False, far, W)
chk(a == "ignore", f"未喊唤醒词 → {w}")
# 跟进窗口仍放行
a, c, w = vb.gate("打开计算器", False, now, W)
chk(a == "task" and "跟进窗口" in w, f"跟进窗口放行 → {w}")
# 停止词在词表下仍刹（带唤醒前缀也行）
a, c, w = vb.gate("小助手停", True, far, W)
chk(a == "stop", f"「小助手停」busy → stop ({w})")
a, c, w = vb.gate("停停停", True, far, W)
chk(a == "stop", f"「停停停」→ stop ({w})")
# 单字符串入参向后兼容
a, c, w = vb.gate("电脑打开计算器", False, far, "电脑")
chk(a == "task" and c == "打开计算器", "旧单串 wake 兼容")
# 启动冷窗：新桥启动时不在跟进窗口（防 Windows 粗时钟同 tick 时 now - last_end == FOLLOWUP_SEC 误放行）
class _ColdArgs:
    workmem = "off"
_bc = vb.Bridge(_ColdArgs())
chk(_bc.last_end == 0.0 and vb.gate("打开记事本", False, _bc.last_end, W)[0] == "ignore"
    and _bc._kws_open(time.time()) is False, "启动冷窗：新桥不算跟进窗口（首句需喊唤醒词）")
# 空词表 = 关闭唤醒门
a, c, w = vb.gate("打开计算器", False, far, [])
chk(a == "task" and w == "唤醒门已关闭", "空词表关闭唤醒门")
# 最长词优先：词表含 电脑 与 电脑管家
a, c, w = vb.gate("电脑管家打开X", False, far, ["电脑", "电脑管家"])
chk(a == "task" and c == "打开x", f"最长词优先匹配 → {c}")

# ---------- 3. 挂起拼接对全词表生效（模拟 on_sentence） ----------
import asyncio


class FakeArgs:
    wake = None
    wav = None
    stop_instant = True
    mem = False
    vp = False


async def test_pending():
    b = vb.Bridge.__new__(vb.Bridge)
    b.args = FakeArgs()
    b.args.wake = ["电脑", "小助手"]
    b.busy = False
    b.last_end = time.time() - 999
    b.pending_wake = None
    ran = []

    async def fake_run(cleaned, src=""):
        ran.append(cleaned)

    b._run_task = fake_run
    await b.on_sentence("小助手", "completed")       # 任一唤醒词单独成句 → 挂起
    ok1 = b.pending_wake is not None
    await b.on_sentence("打开记事本", "completed")   # 下一句直接执行
    ok2 = ran == ["打开记事本"]
    # 非唤醒词不挂起
    await b.on_sentence("随便说句话", "completed")
    ok3 = b.pending_wake is None
    return ok1, ok2, ok3


o1, o2, o3 = asyncio.run(test_pending())
chk(o1, "「小助手」单独句 → 挂起")
chk(o2, "挂起后下一句直接执行")
chk(o3, "非唤醒词不挂起")

# ---------- 4. apply_settings 优先级：CLI > bridge.toml > 默认 ----------


class A:
    def __init__(self, **kw):
        self.wake = kw.get("wake")
        self.followup_sec = kw.get("followup_sec")
        self.wake_join_sec = kw.get("wake_join_sec")
        self.stop_words = kw.get("stop_words")
        self.vad_thr = kw.get("vad_thr")


# 4.1 无配置无 CLI → 内置默认
saved = (vb.FOLLOWUP_SEC, vb.WAKE_JOIN_SEC, set(vb.STOP_WORDS), vb.VAD_THR)
a = A()
eff = vb.apply_settings(a, {})
chk(eff["wake"] == ["电脑"] and eff["wake_src"] == "默认", f"默认唤醒词 → {eff['wake']}({eff['wake_src']})")
chk(vb.FOLLOWUP_SEC == 25 and vb.VAD_THR == 0.010 and vb.WAKE_JOIN_SEC == 10, "默认跟进/拼接/vad_thr")
chk(a.wake == ["电脑"], "args.wake 回写为词表")

# 4.2 配置文件生效
a = A()
cfg = {"wake": ["电脑", "小助手"], "followup_sec": 15, "wake_join_sec": 8,
       "vad_thr": 0.02, "stop_words": ["停", "别吵"]}
eff = vb.apply_settings(a, cfg)
chk(eff["wake"] == ["小助手", "电脑"] and eff["wake_src"] == "bridge.toml", f"配置唤醒词 → {eff['wake']}")
chk(vb.FOLLOWUP_SEC == 15 and vb.WAKE_JOIN_SEC == 8 and vb.VAD_THR == 0.02, "配置 followup/join/vad_thr")
chk(vb.STOP_WORDS == {"停", "别吵"}, f"配置 stop_words 覆盖 → {vb.STOP_WORDS}")

# 4.3 CLI 覆盖配置
a = A(wake="小度,小爱", followup_sec=12, vad_thr=0.012, stop_words="停,暂停")
eff = vb.apply_settings(a, cfg)
chk(eff["wake"] == ["小度", "小爱"] and eff["wake_src"] == "命令行", f"CLI 覆盖唤醒词 → {eff['wake']}")
chk(vb.FOLLOWUP_SEC == 12 and vb.VAD_THR == 0.012 and vb.STOP_WORDS == {"停", "暂停"}, "CLI 覆盖其余参数")

# 4.4 CLI --wake '' 关闭唤醒门（覆盖配置）
a = A(wake="")
eff = vb.apply_settings(a, cfg)
chk(eff["wake"] == [], "--wake '' 显式关闭唤醒门")

# 恢复全局默认，避免污染后续（本进程内无妨）
vb.FOLLOWUP_SEC, vb.WAKE_JOIN_SEC, vb.STOP_WORDS, vb.VAD_THR = saved

# ---------- 5. bridge.toml 加载与容错 ----------
cfg2, p = vb.load_bridge_config()
chk(p is not None and cfg2.get("wake") == ["电脑"], f"加载仓库 bridge.toml → wake={cfg2.get('wake')} followup={cfg2.get('followup_sec')}")
chk(vb.load_bridge_config(os.path.join(HERE, "__no_such__.toml")) == ({}, None), "无文件 → ({}, None)")

import tempfile
with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False, encoding="utf-8") as f:
    f.write("wake = [broken\n")
    badpath = f.name
cfg3, p3 = vb.load_bridge_config(badpath)
os.unlink(badpath)
chk(cfg3 == {} and p3 is None, "坏 toml → 容错忽略不崩")

print(f"\n--- {passed} pass / {failed} fail")
sys.exit(0 if failed == 0 else 1)
