# 提案：TTS 音色目录（中文名选音色 + 试听页 · add-tts-voice-catalog · v0.26.0）

## Why
现在选音色要背长串 voice id（如 `zh-CN-YunxiNeural`），不知道有哪些可选，也没法先听再选。
本机已有 edge-tts 在线神经语音与 Windows SAPI 离线语音，但调用方只透传字符串。
这一版内置一份中文音色目录：命令行/配置里写「云希」就能选，配 `--list-voices` 查表和
`voice_audition.py` 生成可点播的 `voice_samples/index.html` 试听页，选音色不再靠猜。

## What Changes（v0.26.0）
- 新增 `tts_voices.py`（仅标准库）：16 条音色目录（edge 14 个中文音色：普通话 6 + 东北/陕西 2 +
  粤语 3 + 台湾国语 3；sapi 2：慧慧 / Zira），`resolve_voice`（id/中文名/别名/口语后缀，不区分大小写，
  未知原样透传）、`entry_of`、`voice_label`、`list_voices`、`format_catalog`。
- `tts_providers.py`：edge/sapi `synthesize` 先解析音色名；新增 `_cli`：`--list-voices [--provider ...]`、
  `--preview 音色 [--text ...] [--rate ...]`。
- `harness.py`：`TtsAnnouncer.__init__` 解析 `voice`；`describe()` 带「音色 云希（zh-CN-YunxiNeural）」。
- 新增 `voice_audition.py`：逐个音色合成默认试听句（Zira 英文句），失败不中断，生成
  `voice_samples/index.html` 音色卡（audio 播放器 + 一键复制 `--tts-voice` / `tts_voice =`）。
- `bridge.toml` 注释改为中文名示例并提示查看/试听命令；`.gitignore` 加 `voice_samples/`。
- 新增 `test_tts_voices.py`（34 项）：目录完整性、解析别名、标签、列表副本、文本目录、CLI、
  播报器/桥接解析与试听页生成、接线断言。
- 文档：README / 怎么玩 / CHANGELOG / STATUS / 知识地图；OpenSpec 归档。

## Out of Scope
- 桥里用语音口令「换个声音」「用男声」在线切音色（当前仍以命令行/配置选音色）；
- 非中文音色目录与其他 TTS 提供方。
