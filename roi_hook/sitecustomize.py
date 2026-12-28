"""sitecustomize 入口：仅当环境变量开启时加载补丁（不改 freefall 源码）。

FREEFALL_ROI=on|off：ROI 裁剪送视觉（inspect 区域 → 下一轮 ROI 截图 + 320 缩略图；连续 2 轮未命中回退全屏）
  on  = 启用 ROI；off = 仅挂钩用量日志（对比实验基线），不改截图/请求
FREEFALL_SMART_WAIT=on：智能等待（wait MS → 画面变化并稳定即继续，最多等满 MS；S1 加速）
"""
import os

_roi = os.environ.get("FREEFALL_ROI", "").strip().lower()
if _roi in ("on", "off"):
    try:
        import roi_patch

        roi_patch.install()
    except Exception as exc:  # 补丁失败不影响 freefall 正常运行
        print(f"  [ROI] 补丁加载失败（按原始行为继续）: {type(exc).__name__}: {exc}", flush=True)

_sw = os.environ.get("FREEFALL_SMART_WAIT", "").strip().lower()
if _sw in ("on", "true", "1", "yes"):
    try:
        import wait_patch

        wait_patch.install()
    except Exception as exc:  # 补丁失败不影响 freefall 正常运行
        print(f"  [等待] 智能等待补丁加载失败（按原始行为继续）: {type(exc).__name__}: {exc}", flush=True)

_pr = os.environ.get("FREEFALL_PRIVACY", "").strip().lower()
if _pr in ("on", "true", "1", "yes"):
    try:
        import privacy_patch

        privacy_patch.install()
    except Exception as exc:  # 补丁失败不影响 freefall 正常运行（只记录，不阻断）
        print(f"  [隐私] 脱敏补丁加载失败（按原始截图继续）: {type(exc).__name__}: {exc}", flush=True)
