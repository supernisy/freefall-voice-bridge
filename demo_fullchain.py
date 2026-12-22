#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""全链路演示：口（耳+嘴）· 眼 · 手 · 记忆 一条龙，可复现、自动校验。

用法（在 freefall-test 目录下）：
    python demo_fullchain.py            # 默认：TTS 真出声（云希），手部只做快路径「截图」这种安全动作
    python demo_fullchain.py --no-tts   # 不真出声，播报只打印文字
    python demo_fullchain.py --no-eyes  # 跳过摄像头那道幕（没摄像头时）
    python demo_fullchain.py --keep     # 沿用上次的演示库，不重新从真实库复制

五幕：
  幕 1  耳 + 手 + 嘴：说「记住，演示暗号是蓝鲸三号」→ 写 L1 偏好；
                     说「打开画图」「关闭画图」→ 快路径 100ms 级本地真开关 → 嘴巴 LLM 流式生成口语 → 云希 TTS 真声
  幕 2  记忆：新会话（跨会话）召回偏好 → 显式意图查背景底库 L4 → 工作记忆指代（打开计算器 → 把它关掉）
               → 会话结束自动蒸馏写入一条经历摘要
  幕 3  眼睛：摄像头 check + 「电脑，看看我」→ 摄像头+屏幕帧 → 视觉模型描述 → 播报 + 编排账单
  幕 4  回声防火墙：拼音级三态判定（纯回声丢 / 双讲只留人话 / 独立短命令不误剥）+ 播后 6s 保护期
  幕 5  汇总：编排账单 + 检查结果 + 演示日志路径

隔离：座舱记忆库复制到 runs/demo-cabin（真实库 ~/.letme-remember/data-cabin 零改动），
      蒸馏队列 runs/demo-distill.jsonl。演完可删 runs/ 即可复原。
"""
import io
import os
import re
import shutil
import stat
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable
RUNS = os.path.join(HERE, "runs")
REAL_CABIN = os.path.join(os.path.expanduser("~"), ".letme-remember", "data-cabin")
DEMO_CABIN = os.path.join(RUNS, "demo-cabin")
DEMO_QUEUE = os.path.join(RUNS, "demo-distill.jsonl")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

NO_TTS = "--no-tts" in sys.argv
NO_EYES = "--no-eyes" in sys.argv
KEEP = "--keep" in sys.argv

LOGLINES = []
RESULTS = []          # [(ok, label)]
ORCH = []             # [编排] 行
_T0 = time.time()


def log(s=""):
    print(s, flush=True)
    LOGLINES.append(s)


def scene(n, title):
    log("")
    log("=" * 68)
    log(f"  幕 {n}｜{title}")
    log("=" * 68)


def say(lines):
    for s in lines:
        log("  " + s)


def check(ok, label):
    RESULTS.append((bool(ok), label))
    log(f"  {'✓' if ok else '✗'} {label}")
    return bool(ok)


def env_for_demo():
    e = dict(os.environ)
    e["PYTHONIOENCODING"] = "utf-8"
    e["FREEFALL_CABIN_DATA"] = DEMO_CABIN
    e["FREEFALL_DISTILL_QUEUE"] = DEMO_QUEUE
    return e


def run(cmd, stdin=None, timeout=240):
    """跑子进程（合并 stdout/stderr，保持时序），返回 (rc, out)。"""
    r = subprocess.run(cmd, cwd=HERE, input=stdin, capture_output=True,
                       text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, env=env_for_demo())
    out = (r.stdout or "")
    if r.stderr:
        out += "\n" + r.stderr
    return r.returncode, out


KEY_PREFIX = ("[原文]", "[听懂]", "[记忆]", "[记忆·", "[快路径]", "[播报]", "[工作记忆]",
              "[眼睛]", "[编排]", "[编排汇总]", "[蒸馏]", "[TTS]", "[嘴巴]", "[回声拦截]",
              "[双讲]", "[退出]", "- [记忆", "+ [", "[配置]", "[继续听", "[执行完]", "[执行中]")


def keylines(out):
    """从桥的完整输出里挑出给人看的「关键行」。"""
    keep = []
    for raw in out.splitlines():
        s = raw.strip()
        if not s or s.startswith("[ROI"):
            continue
        if s.startswith(KEY_PREFIX) or s.startswith("    + ["):
            if len(s) > 150:
                s = s[:150] + " …"
            keep.append(s)
    return keep


def show(out):
    for s in keylines(out):
        log("    " + s)
    for ln in out.splitlines():
        if ln.startswith("[编排]"):
            ORCH.append(ln.strip())


def bridge_args(extra):
    a = [PY, "voice_bridge.py", "--no-vp", "--no-log", "--kws", "off"]
    return a + extra


# ---------------------------------------------------------------- 幕 0 开场
def _force_rmtree(path):
    """连只读文件（.git pack 等）一起删干净；删不掉的再试一次。"""
    def _onerr(func, p, exc):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError:
            pass
    try:
        shutil.rmtree(path, onerror=_onerr)
    except OSError:
        pass
    if os.path.exists(path):
        try:
            shutil.rmtree(path, ignore_errors=True)
        except OSError:
            pass


def scene0():
    scene(0, "开场自检：钥匙 / 耳朵 / 眼睛 / 音色 / 记忆库")
    key_ok = bool(os.environ.get("TOKEN_PLAN_API_KEY", "").strip())
    check(key_ok, "模型网关钥匙 TOKEN_PLAN_API_KEY 已加载（不打印内容）")
    try:
        import tts_voices
        n_voice = len(tts_voices.list_voices("all"))
        check(n_voice >= 16, f"TTS 音色目录：{n_voice} 个中文音色可选（默认用 云希）")
    except Exception as ex:
        check(False, f"TTS 音色目录可读（{type(ex).__name__}: {ex}）")
    # 记忆库：复制真实库 → 演示副本
    if not KEEP or not os.path.isdir(os.path.join(DEMO_CABIN, "store")):
        if os.path.exists(DEMO_CABIN):
            _force_rmtree(DEMO_CABIN)
        os.makedirs(RUNS, exist_ok=True)
        if os.path.isdir(REAL_CABIN):
            # 真实座舱库自带 .git（占内存且 Windows 只读 pack 删不掉），演示副本不拷
            shutil.copytree(REAL_CABIN, DEMO_CABIN, ignore=shutil.ignore_patterns(".git"))
            src = "真实座舱库副本"
        else:
            os.makedirs(os.path.join(DEMO_CABIN, "store"), exist_ok=True)
            src = "空库（没找到真实座舱库）"
    else:
        src = "沿用上次的演示库（--keep）"
    try:
        n_store = len([f for f in os.listdir(os.path.join(DEMO_CABIN, "store")) if f.endswith(".md")])
    except OSError:
        n_store = 0
    if os.path.isfile(DEMO_QUEUE):
        try:
            os.remove(DEMO_QUEUE)
        except OSError:
            pass
    check(n_store > 0, f"演示记忆库就绪：{n_store} 条（{src}；真实库零改动）")
    log(f"  演示库：{DEMO_CABIN}")
    log(f"  播报出口：{'console（不出声）' if NO_TTS else 'tts 真实出声，音色 云希'}")


# ------------------------------------------- 幕 1 耳朵 + 手 + 嘴（同一会话）
def scene1():
    scene(1, "耳 + 手 + 嘴：说一句话 → 快路径做事 → 嘴巴说人话")
    say([
        "台词①  「电脑，记住，演示暗号是蓝鲸三号」  → 口述「记住」直接写座舱 L1 偏好",
        "台词②  「电脑，打开画图」                  → 快路径 100ms 级真启动（不调 planner）→ 嘴巴口语 → 云希读出来",
        "台词③  「电脑，关闭画图」                  → 快路径本地真关闭（taskkill /IM mspaint.exe）",
    ])
    stdin = "电脑，记住，演示暗号是蓝鲸三号\n电脑，打开画图\n电脑，关闭画图\n\n"
    extra = ["--text", "-", "--mouth", "on"]
    if NO_TTS:
        extra += ["--announce", "console"]
    else:
        extra += ["--announce", "tts", "--tts-voice", "云希"]
    rc, out = run(bridge_args(extra), stdin=stdin)
    show(out)
    check(rc == 0, "文字座舱（说话入口）正常退出")
    check("<唤醒:电脑 | 文字>" in out, "耳朵：唤醒门放行（喊了「电脑」）")
    check("已记住偏好：演示暗号是蓝鲸三号" in out, "记忆写入：口述「记住…」→ 座舱 L1 偏好")
    check("命中 open_app：打开画图 → launch mspaint.exe" in out, "手：快路径命中「打开画图」，本地直办不调 planner")
    check("命中 close_app：关闭画图 → close mspaint.exe" in out, "手：快路径命中「关闭画图」，taskkill 本地收尾")
    check(bool(re.search(r"执行=[\d.]+ms\(快路径·launch mspaint\.exe", out))
          and bool(re.search(r"执行=[\d.]+ms\(快路径·close mspaint\.exe", out)),
          "编排账单：两轮执行段都记为「快路径·…」")
    check(re.search(r"\[播报\] (?!任务完成)", out) is not None, "嘴：播报是口语化句子（不是机器占位文案）")
    check(out.count("已记本轮（成功，动作 1 条）") >= 2, "工作记忆：两轮快路径均记「成功 + 1 条动作」")
    check("已入蒸馏队列" in out, "落档：任务经历只进蒸馏队列（不直接写长期库）")
    check("[蒸馏] 已写入" in out, "会话结束：蒸馏器把队列压成经历摘要写回座舱库")
    if not NO_TTS:
        check("[TTS] 播报出口=tts" in out and "云希（zh-CN-YunxiNeural）" in out,
              "TTS：音色中文名「云希」已解析并生效")


# ------------------------------------------------------- 幕 2 记忆四连
def scene2():
    scene(2, "记忆：跨会话召回 → 背景底库 → 工作记忆指代 → 自动蒸馏")
    say([
        "台词①  「电脑，演示暗号是什么」            → 上个会话刚记的偏好，跨会话召回",
        "台词②  「你记不记得面试复盘有什么要求」    → 显式意图「记不记得」→ 查背景底库 L4",
        "台词③  「电脑，打开计算器」                →（测试占位，不真开程序）",
        "台词④  「把它关掉」                        → 工作记忆接住指代：「它」= 上一句的打开计算器",
        "（本幕用 --fake-busy 1 占位执行器：不调 planner/不动桌面，记忆链路与真执行完全一致）",
    ])
    stdin = "电脑，演示暗号是什么\n你记不记得面试复盘有什么要求\n电脑，打开计算器\n把它关掉\n\n"
    rc, out = run(bridge_args(["--text", "-", "--fake-busy", "1", "--announce", "console"]), stdin=stdin)
    show(out)
    check(rc == 0, "四轮会话正常退出")
    check(bool(re.search(r"\[记忆·偏好\].*演示暗号是蓝鲸三号", out)),
          "跨会话召回：上个会话写的 L1 偏好（演示暗号是蓝鲸三号）命中")
    check(bool(re.search(r"\[记忆·个人背景\].*面试复盘", out)),
          "背景底库 L4：显式意图「记不记得」→ 命中「面试复盘必须四段齐全…」")
    check(bool(re.search(r"工作记忆\] 携带 \d+ 轮会话上下文（上一句：打开计算器）", out)),
          "工作记忆：「把它关掉」带着「上一句：打开计算器」注入")
    check(bool(re.search(r"\[编排\].*上下文\d+轮", out)), "编排账单：记忆段注明「上下文 N 轮」")
    # 蒸馏队列回读
    rc2, out2 = run([PY, "mem_distill.py", "status"])
    log("    " + (out2.strip().splitlines() or [""])[0])
    check("待蒸" in out2, "蒸馏队列状态可查（会话结束那批已蒸馏清空）")


# ----------------------------------------------------------- 幕 3 眼睛
def scene3():
    scene(3, "眼睛：摄像头看人 + 屏幕帧 → 视觉模型 → 播报")
    if NO_EYES:
        log("  （--no-eyes，跳过）")
        return
    rc, out = run([PY, "eyes.py", "check"])
    log("    " + out.strip())
    check("check OK" in out, "眼睛自检：摄像头可抓帧 + 本地人脸检测")
    say(['台词  「电脑，看看我」→ 按需抓一帧摄像头(+屏幕) → 视觉问答 → 播报 + 编排账单'])
    rc, out = run(bridge_args(["--text", "电脑，看看我", "--eyes", "on", "--announce", "console"]))
    show(out)
    check("[眼睛] 本地人脸检测" in out, "本地 Haar 人脸在场检测跑了")
    check("[眼睛] 回答：" in out, "视觉模型给出描述")
    check(bool(re.search(r"\[编排\].*眼睛观察", out)), "编排账单：记为「眼睛观察」轮次（不进记忆库）")


# ------------------------------------------------------- 幕 4 回声防火墙
def scene4():
    scene(4, "回声防火墙：人说的 vs 电脑说的（拼音级，不靠声学降噪）")
    say(["场景：电脑刚播完「已经帮你打开了记事本」，麦克风又听到了下面几句——"])
    say(["注意：幕 4 纯离线判定演示；真机开麦后同样的判定会在桥里打印 [回声拦截] / [双讲]。"])
    import echo_guard as eg
    spoken = "已经帮你打开了记事本"
    cases = [
        ("整句回声（电脑自己的话被麦收回来）", "已经帮你打开了记事本", "echo", "丢弃"),
        ("同音错字（记事本 → 记是本）", "已经帮你打开了记是本", "echo", "丢弃"),
        ("人机同说（电脑说半句 + 人插话）", "已经帮你打开了记事本，打开计算器", "mixed", "只留人话"),
        ("独立短命令（人只说自己的，没重叠）", "打开音量", "human", "放行"),
        ("电脑回声里夹了个「停」", "已经帮你打开了记事本停", "mixed", "只留人话"),
    ]
    for name, heard, want, act in cases:
        v = eg.classify_texts(heard, [spoken])
        residual = v.residual or "-"
        log(f"    听到「{heard}」→ {v.label:<5}（{act}）残余={residual}")
        check(v.label == want and (want != "mixed" or v.residual),
              f"{name}→ {want}（{act}{'：' + residual if want == 'mixed' else ''}）")
    # 播后 6s 保护期
    g = eg.EchoGuard(ttl=6.0, clock=lambda: 100.0)
    g.begin(spoken, now=100.0)
    g.finish(spoken, now=101.0)           # 播完时刻 = 101
    v_in = g.classify("已经帮你打开了记事本", now=105.0)
    v_out = g.classify("已经帮你打开了记事本", now=110.0)
    check(v_in.label == "echo" and v_out.label == "human",
          "播后保护期 6 秒（从播完算起）：5s 时当回声丢，10s 过期后当人话放行")
    log("  真机日志里看到的样子：")
    log("    [回声拦截] 听到「已经帮你打开了记事本」≈ 电脑刚说过 → 丢弃（防自循环）")
    log("    [双讲] 剥掉电脑回声 → 人说的「打开计算器」")


# ------------------------------------------------------------- 幕 5 汇总
def scene5():
    scene(5, "汇总：编排账单 + 检查结果")
    if ORCH:
        log("  编排账单（每句一段耗时）：")
        for ln in ORCH:
            log("    " + ln)
    n_pass = sum(1 for ok, _ in RESULTS if ok)
    n_all = len(RESULTS)
    log("")
    log(f"  检查项：{n_pass}/{n_all} 通过")
    if n_pass < n_all:
        for ok, label in RESULTS:
            if not ok:
                log(f"    ✗ {label}")
    log(f"  总耗时：{time.time() - _T0:.1f}s")
    log("  演示库副本：runs/demo-cabin（真实记忆库 ~/.letme-remember/data-cabin 未动）")
    return n_pass == n_all


CARD = """
================== 全链路演示 · 台词卡（真人版）==================
每句以「电脑」开头（唤醒词）；上一句说完 25 秒内可以直接说下一句，不用再喊。

  ① 电脑，看看我
       → 眼睛：抓一帧摄像头(+屏幕) → 视觉描述 → 播报（约 5~8 秒）
  ② 电脑，记住，我的演示暗号是蓝鲸三号
       → 记忆写入：终端 [记忆] 已记住偏好：…（座舱 L1）
  ③ 电脑，打开画图
       → 手：快路径几十毫秒真开出画图（不调 planner）→ 嘴：云希念一句口语
  ④ 电脑，关闭画图
       → 手：快路径关掉画图 → 嘴：云希念一句口语
  ⑤ 电脑，演示暗号是什么
       → 记忆召回：终端 [记忆] 命中 → [记忆·偏好] 演示暗号是蓝鲸三号
  ⑥ 电脑，你记不记得面试复盘有什么要求
       → 背景底库 L4（「记不记得」= 显式意图）→ [记忆·个人背景] 面试复盘必须四段齐全…
  ⑦ 电脑，打开计算器         （快路径开计算器）
     把它关掉                 （工作记忆指代 → 终端 [工作记忆] 携带 1 轮会话上下文（上一句：打开计算器））
  ⑧ 人机同说 / 热停 / 抢话（挑一句播报较长的时候，比如 ① 播报时）：
        · 跟着电脑一起念几个词 → 终端看 [回声拦截] 或 [双讲]（它不会把自己的话当成命令）
        · 对麦喊「停」          → 播报立刻掐断（[热停]）
        · 播报中直接说新指令    → 掐掉播报直接执行（[抢话]）

说明：文字座舱只是把「说」换成打字，其余链路一字不差（⑧ 需要真麦）。
终端里每句会打印 [编排] 一行：闸门 → 记忆 → 执行 → 播报 → 落档 各段耗时。
==========================================================================
"""


def _launch_bridge(extra):
    """由 .bat 启动器调用：起交互式座舱（真实 stdout 直连控制台，不捕获）。"""
    e = env_for_demo()
    return subprocess.call([PY, "voice_bridge.py"] + extra, cwd=HERE, env=e)


def main():
    if "--card" in sys.argv:
        log(CARD.strip("\n"))
        return 0
    if "--run-text" in sys.argv:
        log(CARD.strip("\n"))
        log("\n  [文字座舱] 打字=说话；每行一句，直接回车（空行）退出。\n")
        return _launch_bridge(["--text", "-", "--announce", "tts", "--tts-voice", "云希",
                               "--mouth", "on", "--eyes", "on", "--no-vp", "--no-log"])
    if "--run-live" in sys.argv:
        log(CARD.strip("\n"))
        log("\n  [真麦座舱] 对着麦说，喊「电脑」唤醒；Ctrl+C 退出。\n")
        log("  （演示默认关声纹 --no-vp：自己的声音不会被误判成“不是主人”；正式使用加回 --vp）\n")
        return _launch_bridge(["--announce", "tts", "--tts-voice", "云希", "--mouth", "on",
                               "--eyes", "on", "--watch", "on", "--no-vp", "--no-log"])
    log("Freefall 语音座舱 · 全链路演示（耳/嘴/眼/手/记忆）")
    log(f"时间：{time.strftime('%Y-%m-%d %H:%M:%S')}  Python：{PY}")
    scene0()
    scene1()
    scene2()
    scene3()
    scene4()
    ok = scene5()
    logfile = os.path.join(RUNS, "demo-fullchain.log")
    try:
        os.makedirs(RUNS, exist_ok=True)
        with io.open(logfile, "w", encoding="utf-8") as fp:
            fp.write("\n".join(LOGLINES) + "\n")
        print(f"  （完整记录已写入 {logfile}）")
    except OSError:
        pass
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
