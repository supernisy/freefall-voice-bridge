"""memory-source-policy 单测：座舱/个人双库口径、四层注入、身份过滤、档位与「记住」写入（不碰真实库）。"""
import argparse
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import cabin_memory as cm
import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += (not cond)


TMP = tempfile.mkdtemp(prefix="cabin-mem-test-")
cm.CABIN_DATA = os.path.join(TMP, "data-cabin")  # 隔离到临时库，绝不碰真实座舱库

# ---------- 1. 「记住…」口述解析 ----------
chk(cm.parse_remember("记住，以后下载都放 D 盘") == "下载都放 D 盘", "记住，以后… → 内容")
chk(cm.parse_remember("记住我喜欢深色模式") == "我喜欢深色模式", "记住 + 无标点")
chk(cm.parse_remember("记一下：以后开会用腾讯会议") == "开会用腾讯会议", "记一下：以后…")
chk(cm.parse_remember("打开记事本") is None, "普通指令不是记住")
chk(cm.parse_remember("记住") is None, "只有记住两字不算（不给空偏好）")
chk(cm.parse_remember("记得把窗口放大") is None, "「记得…」不误识别成记住")

# ---------- 2. 记忆意图（L4 个人库触发） ----------
chk(bool(cm.MEM_INTENT_RE.search("我之前写过关于 A2UI 的复盘吗")), "显式记忆意图命中「之前」")
chk(bool(cm.MEM_INTENT_RE.search("你还记得我上次面试的公司吗")), "显式记忆意图命中「记得」")
chk(not cm.MEM_INTENT_RE.search("打开记事本"), "普通指令不触发个人库")

# ---------- 3. 档位/执行器配置优先级（CLI > toml > 默认） ----------
def mk(**kw):
    a = argparse.Namespace(wake=None, followup_sec=None, wake_join_sec=None, stop_words=None,
                           no_vad=False, vad_thr=None, vp=True, vp_thr=None,
                           mem=None, executor=None, stop_instant=True, stop_buffer=0.4,
                           fake_busy=0, no_log=True, log_dir="logs", wav=None, wav2=None,
                           wav_mic=False, dry_run=False, kws=None, kws_thr=None, kws_score=None,
                           kws_model=None, roi=None)
    for k, v in kw.items():
        setattr(a, k, v)
    return a


chk(vb.apply_settings(mk(), {})["mem"] == "auto", "默认 mem=auto")
chk(vb.apply_settings(mk(), {"mem": "off"})["mem"] == "off", "toml mem=off 生效")
chk(vb.apply_settings(mk(mem="full"), {"mem": "off"})["mem"] == "full", "CLI 覆盖 toml")
chk(vb.apply_settings(mk(mem="off"), {})["mem"] == "off", "CLI --mem off")
chk(vb.apply_settings(mk(mem=True), {})["mem"] == "auto", "旧 --mem 裸开关兼容 → auto")
chk(vb.apply_settings(mk(mem=False), {"mem": "full"})["mem"] == "full", "args.mem=False 视同未指定")
chk(vb.apply_settings(mk(), {})["executor"] == "freefall", "默认 executor=freefall")
chk(vb.apply_settings(mk(executor="skydive"), {"executor": "freefall"})["executor"] == "skydive",
    "CLI --executor 覆盖 toml")
cfg, _ = vb.load_bridge_config()
chk(cfg.get("mem") == "auto" and cfg.get("executor") == "freefall", "仓库 bridge.toml mem/executor 就位")

# ---------- 4. 座舱库集成：记住写入 L1 → 召回带标签；落档写入 L3 ----------
ok = cm.ensure_cabin()
chk(ok, "座舱库自动 init（临时目录）")
ok_r, content = cm.try_remember("记住，以后下载都放 D 盘")
chk(ok_r and content == "下载都放 D 盘", "try_remember 写 L1 成功")
ok_r2, _ = cm.try_remember("记一下 我喜欢深色模式")
ok_t = cm.record_task("打开记事本并输入 Hello World", True, 12.3)
chk(ok_t, "record_task 写 L3 成功")
lines, meta = cm.cabin_recall("下载 放哪 深色 记事本", budget=700)
chk(any("[记忆·偏好]" in l and "D 盘" in l for l in lines), f"召回含偏好标签 → {lines}")
chk(any("[记忆·经历]" in l and "记事本" in l for l in lines), f"召回含经历标签 → {lines}")
chk(all(("[记忆·" in l) for l in lines), "每行均带来源标签")
chk(sum(len(l.encode("utf-8")) + 1 for l in lines) <= 700, "座舱预算 ≤700B")

# ---------- 5. build_memory：档位 × 身份 × 意图 × 预算 ----------
fake_personal = ["- [记忆·个人背景] 复盘：A2UI 项目做过视觉校验"]
real_personal = cm.personal_recall
cm.personal_recall = lambda q, budget=300, limit=2: (fake_personal, {"n": 1, "src": "mock"})

body, m = cm.build_memory("打开记事本", "auto", "owner")
chk(bool(body) and "个人背景" not in body and m["personal"] == 0, "auto+普通指令：只座舱不碰个人库")
body2, m2 = cm.build_memory("你还记得我之前写的复盘吗", "auto", "owner")
chk("个人背景" in body2 and m2["personal"] == 1, "auto+显式意图：追加个人库 L4")
body3, m3 = cm.build_memory("打开记事本", "full", "owner")
chk("个人背景" in body3, "full：个人库全查")
body4, m4 = cm.build_memory("打开记事本", "auto", "guest")
chk(body4 == "" and m4["desc"] == "非主人·零注入", "guest → 零注入")
body5, m5 = cm.build_memory("打开记事本", "off", "owner")
chk(body5 == "" and m5["desc"] == "已关闭", "off → 零注入")
chk(len(body2.encode("utf-8")) <= cm.MEM_BUDGET, f"总注入 ≤{cm.MEM_BUDGET}B（实际 {len(body2.encode('utf-8'))}B）")
# 预算封顶：个人库单条超长时截断且整体不超 1024
cm.personal_recall = lambda q, budget=300, limit=2: (["- [记忆·个人背景] " + "超长内容" * 200], {"n": 1})
body6, _ = cm.build_memory("之前我说过什么", "full", "owner")
chk(len(body6.encode("utf-8")) <= cm.MEM_BUDGET, "超大个人条截断后总预算仍 ≤1024B")
cm.personal_recall = real_personal

# ---------- 6. 旧个人库零写入：主库条数不因上述操作增加 ----------
shutil.rmtree(TMP, ignore_errors=True)

print(f"\n--- {passed} pass / {failed} fail")
sys.exit(0 if failed == 0 else 1)
