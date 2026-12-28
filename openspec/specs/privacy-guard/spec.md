# privacy-guard Specification

## Purpose
S2 隐私边界——截图隐私脱敏：在 freefall 截图送模型前，把标题命中敏感词（密码/支付/银行/验证码等）的可见窗口区域打码（马赛克/纯黑）；默认 on，`--privacy off` 可关，探测失败原图放行不阻断。

## Requirements

### Requirement: 截图隐私脱敏（privacy-guard）
系统 SHALL 在 freefall 截图进入模型之前，把标题命中敏感词表的可见窗口区域在图像上打码。

- MUST：默认开启（`--privacy on` / `bridge.toml privacy="on"` / 环境变量未给定时 `FREEFALL_PRIVACY=on` 由桥写入）；`--privacy off` 或 `FREEFALL_PRIVACY=off` 时不加载补丁、原图直传。
- MUST：词表含密码/凭据、支付/金融、身份证件/验证码三类；`configure(extra_keywords=…)` 可追加，`reset()` 恢复。
- MUST：坐标按 display 的 x/y/width_pt/height_pt 与帧尺寸映射（ROI 子区域同样成立）；越界裁剪、屏外跳过、去重。
- MUST：脱敏失败（窗口枚举异常/补丁加载失败）时原图放行且不阻断执行；不改上游源码文件。
- MUST：无命中时不动图、不打印日志；命中时同一窗口标题组只打印一次摘要行。

#### Scenario: 敏感窗口被马赛克
- **WHEN** 屏幕上有标题含「密码/Bitwarden/支付/验证码」等词的可见窗口，`privacy=on`
- **THEN** 截图该区域像素被马赛克（或 black 模式纯黑），其他区域不变，打印 `[隐私] 已对 N 个敏感窗口区域打码：…`

#### Scenario: 关闭开关行为不变
- **WHEN** `--privacy off` 或 `FREEFALL_PRIVACY=off`
- **THEN** `MSSBackend.grab` 未被包装，截图与原来逐像素一致

#### Scenario: 探测失败不阻断
- **WHEN** 窗口枚举抛异常或 win32gui 不可用
- **THEN** 返回原图，任务照常执行
