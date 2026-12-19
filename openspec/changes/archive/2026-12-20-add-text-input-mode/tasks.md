# 任务清单：add-text-input-mode

## 1. 实现
- [x] 1.1 `voice_bridge.py` 新增 `--text TEXT`：单句/多行文本直接当「说话」，跑完退出；`--text -` 从 stdin 逐行读（终端下交互式文字座舱 REPL，空行/Ctrl+C 退出）
- [x] 1.2 文字模式跳过音频层：不加载声纹、不初始化 KWS、不连实时 WS、不开麦克风；直接走 `on_sentence(text, "文字")` 完整闸门→座舱记忆→执行器→落档
- [x] 1.3 复用语音模式横幅（执行器/记忆档位）；文字模式不强制 `TOKEN_PLAN_API_KEY`；`--wake/--mem/--dry-run/--fake-busy/--executor` 等参数一致生效

## 2. 验证
- [x] 2.1 `test_text_mode.py` 25/25：无 KEY 记住写 L1、唤醒门拦截未唤醒、召回带 `[记忆·偏好]` 标签 + 落档 L3、stdin 多行跟进窗口免唤醒、`--wake ""` + `--mem off` 零写入、`--dry-run` 生效
- [x] 2.2 回归：`test_memory_policy.py` 39/39、`test_executor.py` 14/14、`test_config_wake.py` 32/32、`test_kws_gate.py` 30/30、`test_roi.py` 21/21
- [x] 2.3 文档同步：README / 怎么玩 / CHANGELOG / STATUS / openspec 校验通过
