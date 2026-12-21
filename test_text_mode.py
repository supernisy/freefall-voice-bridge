"""add-text-input-mode 单测：--text 文字输入模式（打字=说话，跳过音频层）。
隔离座舱库到临时目录，不碰真实库、不碰麦克风/网络（--fake-busy 1 占位）。"""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
VB = os.path.join(HERE, "voice_bridge.py")
TMP = tempfile.mkdtemp(prefix="text-mode-test-")
CABIN = os.path.join(TMP, "data-cabin")
DQUEUE = os.path.join(TMP, "distill_queue.jsonl")

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += (not cond)


def run(args, stdin=None, key=True):
    env = dict(os.environ)
    env["FREEFALL_CABIN_DATA"] = CABIN
    env["FREEFALL_DISTILL_QUEUE"] = DQUEUE            # 隔离开：不写真实 ~/.freefall-bridge
    env["FREEFALL_DISTILL_BASE_URL"] = "http://127.0.0.1:9"  # 会话结束收尾蒸馏快速失败（不联网）
    env["PYTHONIOENCODING"] = "utf-8"
    if key:
        env["TOKEN_PLAN_API_KEY"] = "test-dummy-key"
    else:
        env.pop("TOKEN_PLAN_API_KEY", None)
    r = subprocess.run([sys.executable, VB, "--no-log"] + args,
                       input=stdin, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=90, env=env)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def store_files(prefix=""):
    d = os.path.join(CABIN, "store")
    if not os.path.isdir(d):
        return []
    return [f for f in os.listdir(d) if f.endswith(".md") and f.startswith(prefix)]


def queue_items():
    if not os.path.isfile(DQUEUE):
        return 0
    with open(DQUEUE, encoding="utf-8") as fp:
        return sum(1 for ln in fp if ln.strip())


def store_texts(prefix):
    d = os.path.join(CABIN, "store")
    out = []
    for f in store_files(prefix):
        with open(os.path.join(d, f), encoding="utf-8", errors="replace") as fp:
            out.append(fp.read())
    return "\n".join(out)


try:
    # 1) 无 KEY 也能走文字模式：口述记住 → 写座舱库 L1
    rc, out = run(["--text", "电脑，记住，以后下载都放D盘"], key=False)
    chk(rc == 0, f"无 KEY 时 --text 仍可运行（rc={rc}）")
    chk("[文字输入模式]" in out and "跳过麦克风" in out, "横幅标明文字输入模式跳过音频层")
    chk("[原文]" in out and "<唤醒:电脑 | 文字>" in out, "文字回车首唤醒词 → 唤醒门放行（来源=文字）")
    chk("已记住偏好：下载都放d盘" in out, "「记住…」写入座舱库 L1 并打印确认")
    chk("不读个人库" in out, "记忆横幅保持座舱库自包含口径")
    chk(len(store_files("semantic--pref-")) == 1, "座舱库落 1 条 L1 偏好")
    chk("下载都放d盘" in store_texts("semantic--pref-"), "条目内容正确")

    # 2) 唤醒门照常生效：未喊唤醒词丢弃，不执行不落档
    rc, out = run(["--text", "打开记事本", "--fake-busy", "1"])
    chk(rc == 0 and "未唤醒" in out, "文字模式保留唤醒门（未唤醒丢弃）")
    chk("已落档" not in out and len(store_files("episodic--")) == 0, "未唤醒不执行、不落档")

    # 3) 文本召回 + 执行器 + 落档闭环（--fake-busy 占位不真跑 freefall）
    rc, out = run(["--text", "电脑，下载文件放哪", "--fake-busy", "1"])
    chk(rc == 0, "文字模式召回闭环退出码 0")
    chk("命中 1 条(座舱1)" in out and "[记忆·偏好]" in out and "下载都放d盘" in out,
        "文字模式执行前召回带来源标签的座舱偏好")
    chk("假任务占位" in out and "已入蒸馏队列（待蒸馏 1 条" in out,
        "经执行器执行后进入蒸馏队列（不再直接落 L3 流水）")
    chk(len(store_files("episodic--")) == 0, "未蒸馏前座舱库不落 L3 流水")

    # 4) --text - 从 stdin 逐行读：空行退出；第一句记住后第二句免唤醒（跟进窗口）
    rc, out = run(["--text", "-", "--fake-busy", "1"],
                  stdin="电脑，记住，以后开会用腾讯会议\n打开设置面板\n\n打开记事本\n")
    chk(rc == 0, "--text - stdin 多行退出码 0")
    chk("已记住偏好：开会用腾讯会议" in out, "stdin 第一句写入 L1")
    chk("<跟进窗口(25.0s内) | 文字>" in out, "上一句后进入跟进窗口，第二句免唤醒放行")
    chk("打开设置面板" in out and "已入蒸馏队列（待蒸馏 2 条" in out, "第二句走执行+入蒸馏队列")
    chk("打开记事本" not in out, "空行即结束，后续行不再处理")
    chk(len(store_files("episodic--")) == 0 and queue_items() == 2,
        "两句任务都进蒸馏队列（2 条待蒸）、无逐任务 L3 流水")
    chk(len(store_files("semantic--pref-")) == 2, "新增 1 条 L1（共 2 条）")

    # 5) --wake "" 关闭唤醒门 + --mem off 关记忆：直接执行、零写入
    before = len(store_files())
    q_before = queue_items()
    rc, out = run(["--text", "记住，以后下载都放E盘", "--wake", "", "--mem", "off", "--fake-busy", "1"])
    chk(rc == 0 and "<唤醒门已关闭 | 文字>" in out, "--wake '' 关闭唤醒门，文字直接过闸门")
    chk("[记忆] 已关闭" in out and "已记住偏好" not in out, "--mem off 时不触发记住写入")
    chk("假任务占位" in out, "--mem off 正常执行任务")
    chk(len(store_files()) == before and queue_items() == q_before, "--mem off 零落档零写入零入队")

    # 6) --dry-run 透传给执行器（文字模式同样支持）
    rc, out = run(["--text", "电脑，测试", "--dry-run", "--fake-busy", "1"])
    chk(rc == 0 and "mode=DRY" in out, "--dry-run 在文字模式生效（横幅 mode=DRY）")
finally:
    try:
        shutil.rmtree(TMP, ignore_errors=True)
    except OSError:
        pass

print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
