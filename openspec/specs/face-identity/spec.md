# face-identity Specification

## Purpose
本地人脸身份与主动行为：用 SFace ONNX（onnxruntime CPU）在本地认出主人 / 陌生人 / 未知，供持续在场监测区分 owner_arrive / stranger_arrive / owner_present；主人回来按开关主动问候，陌生人当前在场时记忆按 guest 零注入，离开超时可选锁屏；模型或依赖缺失时自动降级为仅 Haar 在场检测。

## Requirements

### Requirement: 本地人脸身份识别与主动行为（face_id.py + eyes_watch.py + voice_bridge.py）
- MUST：本节条目为强制约束。
  - 新增 `face_id.py`：`enroll(who, frames)` 存特征到 `<数据目录>/face_model.npz`；`identify(frame)` 返回 `(who: 'owner'|'stranger'|'unknown', score)`；检测/识别依赖缺失时抛可捕获异常，由 `eyes_watch` 降级。
  - `eyes_watch.PresenceMachine` 事件类型扩展为 `owner_arrive / stranger_arrive / leave / owner_present`；`PresenceWatcher` 接 `identifier` 可注入。
  - `voice_bridge`：`--greet on|off`（默认 off）；`--lock-on-away SEC`（默认 0=关）；主人到来且 greet on → 播报「欢迎回来」+ 当前问候语；stranger 在场时 `_ambient_text` 标注并让记忆注入走 guest 策略（不读画像/背景）。
  - 测试全用假 detection/identifier，不依赖模型文件。

#### Scenario: 认出主人并问候
- **WHEN** 已注册主人脸，状态 away → 主人出现在镜头前（greet on）
- **THEN** 事件 owner_arrive；播报一次欢迎语；10s 内不重复问候

#### Scenario: 陌生人按 guest 处理
- **WHEN** 未注册人脸连续 2 帧
- **THEN** 事件 stranger_arrive；记忆注入不含 `[主人]`/`[记忆·…]`；不播报欢迎语

#### Scenario: 无模型降级
- **WHEN** 人脸模型/依赖缺失
- **THEN** watch 仍按原 Haar 在场运行，身份为 unknown，不调用识别，不崩
