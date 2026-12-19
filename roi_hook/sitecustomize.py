"""sitecustomize 入口：仅当 FREEFALL_ROI 设为 on/off 时加载 ROI 补丁（不改 freefall 源码）。

voice_bridge 启动 freefall 子进程时设置 PYTHONPATH=<repo>/roi_hook 与 FREEFALL_ROI=on|off。
on  = ROI 裁剪送视觉（inspect 区域 → 下一轮 ROI 截图 + 320 缩略图；连续 2 轮未命中回退全屏）
off = 仅挂钩用量日志（对比实验基线），不改截图/请求
"""
import os

if os.environ.get("FREEFALL_ROI", "").strip().lower() in ("on", "off"):
    try:
        import roi_patch

        roi_patch.install()
    except Exception as exc:  # 补丁失败不影响 freefall 正常运行
        print(f"  [ROI] 补丁加载失败（按原始行为继续）: {type(exc).__name__}: {exc}", flush=True)
