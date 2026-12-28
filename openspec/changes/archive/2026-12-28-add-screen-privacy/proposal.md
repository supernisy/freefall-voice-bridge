# 提案：截图隐私脱敏——敏感窗口打码（S2 隐私边界）（add-screen-privacy）

## Why
freefall 每轮把屏幕截图发给云端视觉模型。上游只对 macOS 做了按 app 排除（`exclude_bundle_ids`），Windows 没有；主人开着密码管理器 / 网银 / 支付 / 验证码窗口时，这些画面会被原样上传。S2 隐私边界的第一件：在截图进入模型前，把标题命中敏感词的可见窗口区域打码（纯本地规则，不联网不调模型）。

## What Changes
- 新增 `roi_hook/privacy_guard.py`（纯逻辑内核）：
  - 敏感词表 `SENSITIVE_TITLE_KEYWORDS`（≥40：密码/密码管理器/bitwarden/1password/keepass/lastpass/vault/私钥/助记词/恢复码/双重验证/2fa/otp/支付/付款/收款码/转账/支付宝/微信支付/云闪付/银行卡/网银/银行/信用卡/验证码/身份证/社保/征信…）；`is_sensitive_title(title) -> (bool, 命中词)`；`configure(extra_keywords, mode, block)` / `reset()` / `current_config()` / `effective_keywords()` / `stats()`
  - `list_top_windows()`：win32gui 枚举可见、非最小化、带标题的顶层窗口（跳过任务栏/桌面/UWP 框架）；不可用返回 `[]` 绝不抛
  - `sensitive_rects_for_display(windows, display_rect, frame_size)`：屏幕物理像素 → display 相对 → 帧像素缩放映射、裁剪到帧内、去重；屏外/部分越界/副屏偏移都正确
  - `redact_image(img, rects, mode, block)`：马赛克（默认 block=24，缩-放最近邻）或纯黑；不动原图；空 rects 原样返回
  - `redact_screen(img, display, windows=None, ...)`：组合；无命中不动图零副作用；命中累计 stats 并在窗口标题组变化时打印一行 `[隐私] 已对 N 个敏感窗口区域打码：…`（不刷屏）
- 新增 `roi_hook/privacy_patch.py`：`install(backend_cls=None)` 包装 `freefall.capture.backends.MSSBackend.grab`（幂等，带 `_ff_privacy` 标记），返回前 `redact_screen`；异常一律原图放行；ROI 子区域 display 同样按 x/y/宽高映射
- `roi_hook/sitecustomize.py`：`FREEFALL_PRIVACY=on` 时加载 `privacy_patch.install()`（失败打印降级）
- `executors.py`：`FreefallExecutor.build_env` 透传 `FREEFALL_PRIVACY`（默认 on，off 词表才关，非法值回退 on）；日志过滤放行 `[隐私]`
- `voice_bridge.py`：`--privacy on|off`（默认 on；CLI > bridge.toml `privacy` > 默认；摘要与横幅 `privacy=…`）
- `bench_engine.py`：`make_bench_args` 带 `privacy`（默认 on）
- `bridge.toml`：`privacy = "on"` + 注释
- 测试 `test_privacy_guard.py`（55 项）：词表/配置、坐标映射（缩放/越界/副屏/去重/坏数据）、图像脱敏（mosaic/black/越界/RGBA/原图不动）、redact_screen（命中/去重日志/stats/无命中原样）、假后端 patch（幂等/生效/异常吞掉）、sitecustomize 开关子进程、build_env、apply_settings、CLI、bench 参数
