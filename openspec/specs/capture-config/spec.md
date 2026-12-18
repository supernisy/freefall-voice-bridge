# capture-config Specification（截图档位）

## Purpose
钉住送进 planner 的截图分辨率档位，平衡 vision token 与识别精度。

## Requirements
### Requirement: 档位配置
- `src-freefall/freefall.toml`（cwd 配置）钉住 `max_edge=1280`：2560x1600 屏 → 1280x800 档
- `jpeg_quality=70`、`fps=4.0`；降档 1024（省 ~35% token）、升档 1600，改一个数字即生效
- 环境变量 `FREEFALL_MAX_EDGE` 可临时覆盖，不改文件

#### Scenario: 一帧体积
- **WHEN** 桌面静止状态抓一帧
- **THEN** 1280x800 JPEG 约 16KB（q70），配合变化门控屏幕没变不截
