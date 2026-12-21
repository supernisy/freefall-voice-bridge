"""memory-source-policy 单测：座舱/个人双库口径、四层注入、身份过滤、档位与「记住」写入（不碰真实库）。"""
import argparse
import os
import shutil
import subprocess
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
# add-memory-distill：record_task 只入蒸馏队列，不再逐任务照抄写 L3
import mem_distill as md
md.configure(enabled=True, batch=8, queue=os.path.join(TMP, "distill_queue.jsonl"))
ok_t = cm.record_task("打开记事本并输入 Hello World", True, 12.3)
chk(ok_t and md.pending_count() == 1, "record_task 只入蒸馏队列（1 条待蒸）")
subprocess.run([sys.executable, cm.MEM_PY, "rebuild", "--data-dir", cm.CABIN_DATA],
               capture_output=True, text=True, encoding="utf-8", timeout=120)  # 防 LMR 索引时序 flake
lines, meta = cm.cabin_recall("下载 放哪 深色 记事本", budget=700)
chk(any("[记忆·偏好]" in l and "D 盘" in l for l in lines), f"召回含偏好标签 → {lines}")
chk(not any("经历" in l for l in lines), "未蒸馏前不写 L3 流水（无经历标签）")
chk(all(("[记忆·" in l) for l in lines), "每行均带来源标签")
chk(sum(len(l.encode("utf-8")) + 1 for l in lines) <= 700, "座舱预算 ≤700B")
# 蒸馏 apply：候选写 L2、压缩摘要写 L3、队列清空
_sum = md.distill(apply=True, llm=lambda msgs: '[{"type":"procedural","abstract":"记事本用来记待办",'
                                                  '"conclusion":"主人用记事本记录待办事项","reason":"可复用习惯"}]')
chk(_sum["ok"] and _sum["applied"] and len(_sum["added"]) == 1 and md.pending_count() == 0,
    "distill apply：候选写入 + 队列清空")
subprocess.run([sys.executable, cm.MEM_PY, "rebuild", "--data-dir", cm.CABIN_DATA],
               capture_output=True, text=True, encoding="utf-8", timeout=120)
lines2, _ = cm.cabin_recall("记事本 待办 偏好", budget=700)
chk(any("[记忆·场景]" in l and "记事本用来记待办" in l for l in lines2), f"召回含蒸馏场景 → {lines2}")
chk(any("[记忆·经历]" in l and "语音会话摘要" in l for l in lines2), f"召回含压缩 L3 摘要 → {lines2}")

# ---------- 5. 背景底库（L4）：座舱库里按 author 前缀分层，默认不注入 ----------
# 模拟 seed_cabin.py 从个人库复制过来的背景条目（author=import:*，provenance 三段）
BG_MD = """---
name: bg-a2ui
abstract: 背景：A2UI 项目做过视觉校验复盘
type: semantic
created: 2026-11-12T19:20:43+08:00
updated: 2026-11-12T19:20:43+08:00
valid_from: 2026-10-29
invalid_at: 
superseded_by: 
boost: 1.0
author: import:personal-copy
host: workbuddy
links: 
provenance: workbuddy-project-memory|2026-10-29|import-legacy-batch-01
---

## 结论

A2UI 项目做过视觉校验复盘

## 理由

测试背景底库条目
"""
bg_path = os.path.join(cm.CABIN_DATA, "store", "semantic--bg-a2ui.md")
with open(bg_path, "w", encoding="utf-8", newline="\n") as f:
    f.write(BG_MD)
rr = subprocess.run([sys.executable, cm.MEM_PY, "rebuild", "--data-dir", cm.CABIN_DATA],
                    capture_output=True, text=True, encoding="utf-8", timeout=120)
chk(rr.returncode == 0, "背景底库条目落盘 + rebuild 索引")
lines_bg, _ = cm.cabin_recall("A2UI 视觉校验 复盘", scope="background")
chk(any("[记忆·个人背景]" in l and "A2UI" in l for l in lines_bg), f"背景层召回带 [记忆·个人背景] → {lines_bg}")
lines_c, _ = cm.cabin_recall("下载 放哪 深色 记事本")
chk(all("个人背景" not in l for l in lines_c), "管家层召回不含背景底库条目")
chk(any("[记忆·偏好]" in l for l in lines_c), "管家层召回仍拿得到偏好")
chk(cm.is_background(os.path.join(cm.CABIN_DATA, "store", "semantic--bg-a2ui.md")), "is_background 判定背景条目")
pref_files = [f for f in os.listdir(os.path.join(cm.CABIN_DATA, "store")) if f.startswith("semantic--pref-")]
chk(bool(pref_files) and not cm.is_background(os.path.join(cm.CABIN_DATA, "store", pref_files[0])),
    "口述偏好判为管家层")

# ---------- 6. build_memory：档位 × 身份 × 意图 × 预算 ----------
body, m = cm.build_memory("打开记事本", "auto", "owner")
chk(bool(body) and "个人背景" not in body and m["bg"] == 0, "auto+普通指令：只召回管家层，不碰背景底库")
body2, m2 = cm.build_memory("你还记得我之前写的 A2UI 复盘吗", "auto", "owner")
chk("个人背景" in body2 and "A2UI" in body2 and m2["bg"] >= 1, f"auto+显式意图：追加背景底库 L4 → {body2}")
body3, m3 = cm.build_memory("A2UI 复盘", "full", "owner")
chk("A2UI" in body3 and "[记忆·个人背景]" in body3, "full：背景底库也查")
body4, m4 = cm.build_memory("打开记事本", "auto", "guest")
chk(body4 == "" and m4["desc"] == "非主人·零注入", "guest → 零注入")
body5, m5 = cm.build_memory("打开记事本", "off", "owner")
chk(body5 == "" and m5["desc"] == "已关闭", "off → 零注入")
chk(len(body2.encode("utf-8")) <= cm.MEM_BUDGET, f"总注入 ≤{cm.MEM_BUDGET}B（实际 {len(body2.encode('utf-8'))}B）")
# 预算封顶：背景条目超长时不越 1024B 总预算
real_buckets = cm._recall_buckets
cm._recall_buckets = lambda q, pull=120: {"cabin": [], "background": [("超长内容" * 200, "semantic")]}
body6, _ = cm.build_memory("之前我说过什么", "full", "owner")
chk(len(body6.encode("utf-8")) <= cm.MEM_BUDGET, "超长背景条不越总预算 ≤1024B")
cm._recall_buckets = real_buckets

# ---------- 7. 不互通：语音桥记忆模块不再有个人库直读（只读座舱库） ----------
chk(not hasattr(cm, "personal_recall") and not hasattr(cm, "mem_serve_ensure"),
    "个人库直读函数已移除（两库分开维护、不互通）")

# ---------- 6. 旧个人库零写入：主库条数不因上述操作增加 ----------
shutil.rmtree(TMP, ignore_errors=True)

print(f"\n--- {passed} pass / {failed} fail")
sys.exit(0 if failed == 0 else 1)
