# 任务：add-face-identity（人脸身份识别 + 主动行为（P1-2））

## 1. 本地人脸识别
- [ ] 1.1 `face_id.py`：注册（enroll-face）/识别/保存加载；缺失依赖安全降级
- [ ] 1.2 CLI：`eyes.py enroll-face` 交互录入 + 冒烟

## 2. 在场身份与主动行为
- [ ] 2.1 `PresenceMachine` 事件带身份；`AmbientContext` 身份字段
- [ ] 2.2 主人回来问候（可关）；stranger 在场时记忆 guest 策略
- [ ] 2.3 `--lock-on-away` 可选锁屏

## 3. 测试文档
- [ ] 3.1 `test_face_identity.py`（假识别器）
- [ ] 3.2 真机冒烟 + 文档 + 归档推送
