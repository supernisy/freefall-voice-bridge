# capture-config Specification（截图档位）

## Purpose
控制送入视觉模型的截图档位（分辨率/JPEG 质量/帧率），在 vision token 与小字识别精度之间取平衡，档位变更只改配置文件。

## Requirements
### Requirement: 档位配置
- MUST：本节条目为强制约束。
- `src-freefall/freefall.toml`（cwd 配置）钉住 `max_edge=1280`：2560x1600 屏 → 1280x800 档
- `jpeg_quality=70`、`fps=4.0`；降档 1024（省 ~35% token）、升档 1600，改一个数字即生效
- 环境变量 `FREEFALL_MAX_EDGE` 可临时覆盖，不改文件

#### Scenario: 一帧体积
- **WHEN** 桌面静止状态抓一帧
- **THEN** 1280x800 JPEG 约 16KB（q70），配合变化门控屏幕没变不截
