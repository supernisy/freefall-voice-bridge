# 任务：add-eyes-presence-watch（眼睛二期 · 持续在场状态机 + 环境画面注入）

## 1. 状态机与采样（eyes_watch.py）
- [x] 1.1 `PresenceMachine`：away <-> present；连续 arrive_frames 帧有脸→present(arrive)；leave_sec 无脸→away(leave)；单帧漏检滞回；seen 区分从未见/离开
- [x] 1.2 `PresenceWatcher`：后台线程每 interval 抓帧→analyze_frame→状态机；异常标 available=False+error 不崩；snapshot/start/stop（幂等）；camera/detector/clock 可注入
- [x] 1.3 `AmbientContext`：attach_watcher 记状态翻转事件；remember_look 缓存观察（文字/来源/在场摘要/时间，不存图）；environment_text() 生成 [当前环境]（在场/不在/未见/不可用 + 120s 内事件 + 15min 内观察 + 尾注；≤400 字截断；无信息返回 ""）
- [x] 1.4 `watch_cli`：状态翻转打印 / --json JSON lines / 结束汇总 / duration 自动停

## 2. CLI 与语音桥集成
- [x] 2.1 `eyes.py watch` 子命令（--camera/--interval/--leave-sec/--arrive-frames/--duration/--json/--max-edge）
- [x] 2.2 `voice_bridge.py`：--watch/--watch-interval/--watch-leave-sec/--watch-arrive-frames/--eyes-context + bridge.toml + apply_settings 合并/非法回退 + 配置行/横幅
- [x] 2.3 run() 语音模式与交互式文字座舱启动/停止监测线程（异常降级不阻断）；单句 --text 不占摄像头
- [x] 2.4 `_run_eyes` 成功后 remember_look；`_run_task` 注入 [当前环境]（在 [本次任务] 前、按开关），打印注入日志、trace note 环境注入；不改记忆检索/落库入参；关闭/无信息逐字节兼容
- [x] 2.5 默认关闭：watch=off、eyes_context=auto；开启 eyed/watch 才注入

## 3. 测试与文档
- [x] 3.1 `test_eyes_watch.py` 全隔离单测 91/91（状态机/采样/降级/线程/环境摘要/过期/截断/CLI/配置/横幅/桥注入/观察缓存/启动异常降级）
- [x] 3.2 既有回归：test_eyes 84/84、test_config_wake 33/33、test_text_mode 25/25、harness/voiceprint 等
- [x] 3.3 真机：eyes.py watch（本地采样 2 次无脸→away）；voice_bridge --watch on --text - --fake-busy 1 端到端注入 80 字 + trace 环境注入
- [x] 3.4 README / 怎么玩 / CHANGELOG / STATUS / bridge.toml 注释同步
- [x] 3.5 `openspec validate --all --strict` + 归档 + 提交推送

## 4. 不在本期（另立提案）
- [ ] 4.1 arrive 事件自动触发一次 VLM 观察刷新（默认 off 的可选开关）
- [ ] 4.2 回来主动问候 / 离开自动锁屏等主动动作
- [ ] 4.3 持久摄像头流（当前每轮按需抓帧释放）
- [ ] 4.4 表情 / 活体 / 身份（声纹已有）
