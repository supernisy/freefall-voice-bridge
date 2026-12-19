"""add-roi-crop-vision 单测：ROI 几何/面积比/未命中判定 + 配置开关（无需真实截图或网络）。"""
import argparse, os, sys
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "roi_hook"))

import roi_patch as rp
import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += (not cond)


FULL = SimpleNamespace(x=0.0, y=0.0, width_pt=2560.0, height_pt=1440.0)  # 2560x1440 原生，基线 1280x720

# ---------- 1. fit_long / clip_rect ----------
chk(rp.fit_long(2560, 1440, 1280) == (1280, 720), "fit_long 2560x1440→1280x720")
chk(rp.fit_long(600, 400, 1280) == (600, 400), "fit_long 不放大")
chk(rp.clip_rect(FULL, (-100, -100, 500, 500)) == (0.0, 0.0, 400.0, 400.0), "clip 负坐标钳到屏幕内")
chk(rp.clip_rect(FULL, (2400, 1300, 500, 500)) == (2400.0, 1300.0, 160.0, 140.0), "clip 越界右下裁剪")

# ---------- 2. roi_plan：同像素密度 + 面积比阈值 ----------
p1 = rp.roi_plan(FULL, (0, 0, 1200, 800), 1280)
chk(p1 is not None and p1["out"] == (600, 400) and p1["edge"] == 600, f"inspect 600x400 → ROI 600x400 ({p1})")
chk(p1 is not None and abs(p1["ratio"] - 240000 / 921600) < 1e-3, f"面积比≈26.0% ({p1['ratio']:.3f})")
p2 = rp.roi_plan(FULL, (0, 0, 2000, 1200), 1280)
chk(p2 is None, "inspect 1000x600（占 65% > 60%）→ 不启用 ROI")
p3 = rp.roi_plan(FULL, (0, 0, 600, 400), 1280)
chk(p3 is not None and p3["out"] == (300, 200), "ROI 内嵌套 inspect → 300x200")
p4 = rp.roi_plan(FULL, (0, 0, 20, 20), 1280)
chk(p4 is None, "过小区域（<48pt）→ 不启用")
p5 = rp.roi_plan(FULL, (200, 200, 2000, 1100), 1280)
chk(p5 is not None and p5["rect"] == (200.0, 200.0, 2000.0, 1100.0), "ROI 原点偏移正确裁剪")
p6 = rp.roi_plan(FULL, (1800, 800, 1200, 800), 1280)
chk(p6 is not None and abs(p6["rect"][2] - 760) < 1, f"ROI 越界部分先裁剪再算比例 ({p6['rect'] if p6 else None})")

# ---------- 3. 未命中判定 ----------
chk(rp.is_miss(0, False, False, "随便说点什么")[0] is True, "本轮无动作 → 未命中")
chk(rp.is_miss(0, True, False, "")[0] is False, "被停止（stopped）不算未命中")
chk(rp.is_miss(2, False, True, "")[0] is True, "重复动作被跳过 → 未命中")
chk(rp.is_miss(1, False, False, "I can't see the target in this view")[0] is True, "英文找不到 → 未命中")
chk(rp.is_miss(1, False, False, "这张图里找不到目标")[0] is True, "中文找不到 → 未命中")
chk(rp.is_miss(1, False, False, "done \"已回退全屏\"")[0] is False, "正常命令 → 命中")

# ---------- 4. 配置优先级（命令行 > bridge.toml > 默认 on） ----------
def mk(**kw):
    a = argparse.Namespace(wake=None, followup_sec=None, wake_join_sec=None, stop_words=None,
                           no_vad=False, vad_thr=None, vp=True, vp_thr=None, mem=False,
                           stop_instant=True, stop_buffer=0.4, fake_busy=0, no_log=True,
                           log_dir="logs", wav=None, wav2=None, wav_mic=False, dry_run=False)
    for k, v in kw.items():
        setattr(a, k, v)
    return a

chk(vb.apply_settings(mk(), {})["roi"] == "on", "默认 roi=on")
chk(vb.apply_settings(mk(), {"roi": "off"})["roi"] == "off", "toml roi=off 生效")
chk(vb.apply_settings(mk(roi="on"), {"roi": "off"})["roi"] == "on", "命令行 --roi on 覆盖 toml")
cfg, _ = vb.load_bridge_config()
chk(cfg.get("roi") == "on", "仓库 bridge.toml roi=on")

print(f"\n--- {passed} pass / {failed} fail")
sys.exit(0 if failed == 0 else 1)
