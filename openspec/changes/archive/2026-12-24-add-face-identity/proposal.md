# 提案：人脸身份识别 + 主动行为（P1-2）（add-face-identity）

## Why
眼睛现在只有 Haar「有脸/没脸」，不知道是谁；管家应该认得主人、把陌生人当 guest（不泄记忆）、主人回来主动问候、离开久了可选锁屏。

## What Changes
- `eyes.py` / 新 `face_id.py`：本地人脸特征（优先 `insightface` 的 SFace/ArcFace ONNX（若可装），否则 OpenCV `LBPHFaceRecognizer` 兜底）；`enroll-face` 录 3~5 张主人脸 → `<数据目录>/face_model.npz`；`identify(frame) -> (who, score)`（owner / stranger / unknown）；全本地不联网；
- `eyes_watch.py`：`PresenceMachine` 事件带身份（owner_arrive / stranger_arrive / leave）；主人 arrive 触发「欢迎回来 + 当前时间/待办一句话」（可开关 `--greet`）；stranger 在场时记忆注入降为 guest（结合声纹门）；`--lock-on-away SEC`（默认关）离开超时调 `LockWorkStation`；
- 测试：假检测器/假识别器注入的单元测试（状态机身份/防抖/不重复问候/ stranger 不注入）；模型缺失降级为现行为（只报在场）。
