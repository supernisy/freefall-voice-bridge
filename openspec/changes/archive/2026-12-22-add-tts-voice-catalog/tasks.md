# 任务：add-tts-voice-catalog（TTS 音色目录 · v0.26.0）

## 1. 目录层 tts_voices.py
- [x] 1.1 `CATALOG` 16 条（edge 14 中文：普通话 6/方言 2/粤语 3/台湾国语 3；sapi 2：慧慧/Zira）
- [x] 1.2 `resolve_voice(spec, provider=None)`：id/中文名/别名/「…的声音|语音|声线」不区分大小写；未知原样返回
- [x] 1.3 `entry_of` / `voice_label`（「云希（zh-CN-YunxiNeural）」）/ `list_voices`（副本）/ `format_catalog`

## 2. 接入
- [x] 2.1 `tts_providers.py`：edge/sapi `synthesize` 先 `resolve_voice`；`describe` 更新
- [x] 2.2 `tts_providers.py` `_cli`：`--list-voices [--provider]`、`--preview 音色 [--text/--rate]`
- [x] 2.3 `harness.py` `TtsAnnouncer.__init__` 解析音色、`describe()` 带音色标签
- [x] 2.4 `bridge.toml` 中文名示例注释；`--tts-voice` 帮助文案；`.gitignore` 加 `voice_samples/`

## 3. 试听页 voice_audition.py
- [x] 3.1 edge/sapi 合成试听句 → `voice_samples/<id>.mp3/.wav`（已有 >512B 跳过，`--force` 重做，Zira 英文句）
- [x] 3.2 `build_html`：每音色卡（audio + 复制命令/配置行，HTML 转义），暗/亮自适应
- [x] 3.3 单卡失败记原因不中断；打印 `AUDITION_OK <path> n/m`

## 4. 测试与验收
- [x] 4.1 `test_tts_voices.py` 34 项全过
- [x] 4.2 回归 `test_tts_announcer.py` 41/41
- [x] 4.3 真机：`--list-voices`（edge/sapi 分组）、`--preview 云希`（4.61s）、`--preview 慧慧`（4.41s）、
      `voice_audition.py` 生成 16/16 可播试听页、桥启动横幅 `音色 云希（zh-CN-YunxiNeural）`

## 5. 文档与归档
- [x] 5.1 README / 怎么玩 / CHANGELOG / STATUS（#28）/ 知识地图
- [x] 5.2 `openspec validate --all --strict` → `openspec archive add-tts-voice-catalog`
- [x] 5.3 commit + push + 工作日志
