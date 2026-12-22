# 任务：add-echo-guard（人机同说区分 / 防自循环回声防火墙 · v0.27.0）

## 1. 判定层 echo_guard.py
- [x] 1.1 `normalize_text` / `tokens`（pypinyin 无声调、英文数字逐字符、保原字）/ `_numeric_like`
- [x] 1.2 `classify_texts(heard, spoken_texts)` 三态 echo/mixed/human + empty：连续 ≥2 音节匹配块、
      听到侧 ≥0.4 且电脑侧 ≥0.55 才剥、数字刻度残余判 echo
- [x] 1.3 `EchoGuard` 账本：`begin/update/finish/remember/recent_texts/classify/clear`，TTL 从播完算、上限裁剪

## 2. 桥接线（voice_bridge.py）
- [x] 2.1 `_echo_guard_obj` 惰性建账本；`_echo_verdict` 合并账本 + `_announce_text`，唤醒词豁免
- [x] 2.2 `_echo_gate_text` → pass/replace/drop（混合高覆盖短残余判噪声 drop）
- [x] 2.3 主循环 delta/completed 过滤：drop 打印 `[回声拦截]` 并复位本轮状态；replace 打印 `[双讲]` 以残余续走闸门
- [x] 2.4 `_barge_in_try` / `_hot_stop_try` 改用 `_echo_verdict`：双讲只取人话、纯回声不抢话/不误停
- [x] 2.5 `_announce` 在 begin/on_partial/固定回退/finish 记账

## 3. 测试与验收
- [x] 3.1 `test_echo_guard.py` 53 项全过
- [x] 3.2 回归：`test_tts_interrupt.py` 56/56、`test_voice_barge_in.py` 54/54、`test_mouth.py` 58/58、
      `test_tts_stream.py` 42/42、`test_tts_announcer.py` 41/41、`test_harness.py` 89/89
- [x] 3.3 真机冒烟：`--announce tts --tts-voice 云希` 横幅正常；回声拦截在单测桩下覆盖

## 4. 文档与归档
- [x] 4.1 README / 怎么玩 / CHANGELOG / STATUS（#29）/ 知识地图
- [x] 4.2 `openspec validate --all --strict` → `openspec archive add-echo-guard`
- [x] 4.3 commit + push + 工作日志
