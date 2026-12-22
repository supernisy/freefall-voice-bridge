# tts-voices Specification

## Purpose
内置 TTS 音色目录与中文名选音色（tts-voices）：`tts_voices.py` 收录 edge 14 个中文神经音色（普通话/东北/陕西/粤语/台湾国语）与 Windows SAPI 2 个离线音色（慧慧/Zira），支持中文名/别名/口语后缀不区分大小写解析（未知原样透传）；`tts_providers.py` 的 `--list-voices` / `--preview` 与 `voice_audition.py` 生成的 `voice_samples/index.html` 试听页让用户先听再选，命令行 `--tts-voice 云希` 或 `bridge.toml tts_voice` 即可切换，优先级仍为命令行 > 配置 > 提供方默认。

## Requirements

### Requirement: 音色目录 tts_voices.py
- MUST：本节条目为强制约束。
- 新增 `tts_voices.py`（仅标准库，不依赖网络与语音库）：
  - 常量 `DEFAULT_EDGE_VOICE="zh-CN-XiaoxiaoNeural"`、`DEFAULT_SAPI_VOICE="Huihui"`；
  - `CATALOG` 为 16 条音色目录，每条字段 `id / name / gender / style / provider / aliases`：
    - edge 14 条中文音色——普通话 6（晓晓 Xiaoxiao、晓伊 Xiaoyi、云健 Yunjian、云希 Yunxi、
      云夏 Yunxia、云扬 Yunyang）；方言 2（小蓓 zh-CN-liaoning-XiaobeiNeural 东北话、小妮
      zh-CN-shaanxi-XiaoniNeural 陕西话）；粤语 3（晓佳 zh-HK-HiuGaaiNeural、晓曼 zh-HK-HiuMaanNeural、
      云龙 zh-HK-WanLungNeural）；台湾国语 3（晓臻 zh-TW-HsiaoChenNeural、晓雨 zh-TW-HsiaoYuNeural、
      云哲 zh-TW-YunJheNeural）；
    - sapi 2 条本机离线音色：慧慧（Huihui，简体中文）、Zira（英文）。
- `resolve_voice(spec, provider=None)`：`None`/空串/纯空白 → `None`；按 `id`/中文名/别名（不区分大小写）
  解析为规范 `id`；同时接受口语后缀「<中文名>的声音 / 语音 / 声线」；去空格后再试一次；
  `provider` 为 `edge`/`sapi` 时优先匹配该提供方条目；未知值原样（strip 后）返回，不拦截自定义音色；
  语义明确时可解析例如 `云希`/`yunxi`/`YUNXI`/`小蓓`/`东北话`/`晓佳`/`云哲`/`慧慧桌面`/`英文女声`。
- `entry_of(spec)` 返回目录条目 dict 或 `None`；`voice_label(spec)` 返回
  「云希（zh-CN-YunxiNeural）」这类人或程序可读标签（`id` 与 `name` 相同返回单名；`None`/空 →「默认」；
  未知原样返回）。
- `list_voices(provider=None)` 返回条目副本（修改副本不影响目录）；`provider` 为 `edge`/`sapi`
  才过滤，其余值（含 `None`、`all`、未知）返回全部。
- `format_catalog(provider=None)` 生成命令行/试听页用文本：按 `edge`/`sapi` 分组列出中文名、`id`、
  性别、风格与 `--tts-voice <中文名>` 示例；附 `tts_voice = "云希"` 配置提示与
  `python tts_providers.py --list-voices` / `python voice_audition.py` 入口；无匹配项返回「（没有匹配的音色）」。

#### Scenario: 中文名/别名大小写解析
- **WHEN** `resolve_voice("云希")`、`resolve_voice("yunxi")`、`resolve_voice(" YUNXI ")`、`resolve_voice("云希的声音")`
- **THEN** 全部返回 `"zh-CN-YunxiNeural"`

#### Scenario: 未知音色原样透传
- **WHEN** `resolve_voice("my-custom-voice")`
- **THEN** 返回 `"my-custom-voice"`；`voice_label("my-custom-voice")` 返回 `"my-custom-voice"`

#### Scenario: 提供方过滤与未知提供方
- **WHEN** `list_voices("sapi")`、`list_voices("unknown")`
- **THEN** 前者只含 2 条 sapi 条目；后者返回全部 16 条

### Requirement: 提供方/播报器/命令行接入音色名
- MUST：本节条目为强制约束。
- `tts_providers.py`：
  - `EdgeTtsProvider.synthesize` 与 `SapiTtsProvider.synthesize` 合成前先 `tts_voices.resolve_voice(voice)`
    再交给底层（`None` 保持提供方默认音色）；`describe()` 说明支持中文名。
  - 新增命令行 `_cli(argv=None)`（`if __name__ == "__main__"` 入口）：
    - `--list-voices [--provider all|edge|sapi]`：打印 `tts_voices.format_catalog(...)`；
    - `--preview 音色`（可配 `--text`、`--rate`）：按条目提供方（否则 auto）合成并在本机播放，打印
      `[试听] 提供方=... 音色=标签 时长=...s`；不可用/合成失败给出原因并非零退出。
- `harness.py` `TtsAnnouncer.__init__` 解析 `voice` 为规范 `id`（`None` 保留 `None` 以便提供方默认）；
  `describe()` 返回文本包含提供方名与 `tts_voices.voice_label(voice)`（如「音色 云希（zh-CN-YunxiNeural）」）。
- 优先级不变：命令行 `--tts-voice` > `bridge.toml tts_voice` > 提供方默认；`bridge.toml` 注释中文名示例
  `# tts_voice = "云希"` 及查看/试听命令。
- 帮助文本 `--tts-voice` 说明可写中文名或 id。

#### Scenario: 桥以中文名选音色
- **WHEN** `Bridge --announce tts --tts-provider edge --tts-voice 云希` 启动
- **THEN** 启动横幅 `[TTS]` 行显示「音色 云希（zh-CN-YunxiNeural）」

#### Scenario: 目录与试听 CLI
- **WHEN** 执行 `python tts_providers.py --list-voices [--provider edge|sapi]`
- **THEN** 退出码 0，输出按提供方分组的音色表（含中文名、id 与用法说明）

### Requirement: 音色试听页 voice_audition.py
- MUST：本节条目为强制约束。
- 新增 `voice_audition.py`（命令行 `python voice_audition.py [--text ...] [--out DIR] [--provider all|edge|sapi]
  [--rate ...] [--force]`）：逐个目录音色合成默认试听句
  「电脑，记事本已经给你打开了。还要不要再帮你做点别的？」（SAPI 英文音色 Zira 在默认句下改用英文试听句），
  输出 `voice_samples/<id>.mp3`（edge，经 edge_tts，25s 超时）或 `<id>.wav`（sapi，16-bit 单声道 PCM）。
- 单个音色合成失败不中断其余音色：记录失败原因、该卡展示「未生成（原因）」，其余照常产出；
  已有且 >512 字节的音频默认跳过（`--force` 重做）。
- `build_html(entries, out_dir, text)` 生成 `voice_samples/index.html`（暗/亮自适应、自包含无外链）：
  每音色一张卡（中文名、提供方徽标、性别、id、风格、`<audio controls>` 或失败提示、
  可复制的 `--tts-voice <中文名>` 命令与 `tts_voice = "<中文名>"` 配置行，HTML 转义）；页脚给启动/试听命令。
- 运行结束打印 `AUDITION_OK <index.html 绝对路径> <可播数>/<总数>`；至少一个可播时退出码 0，否则 1。
- `voice_samples/` 加入 `.gitignore`（音频与 HTML 为本地生成物，不入仓库）。

#### Scenario: 生成与跳过
- **WHEN** 首次运行 `python voice_audition.py`
- **THEN** 联网合成全部 edge 音色与本机 sapi 音色，打印每个 `[合成]`/`[失败]`，生成含 16 张卡的 `voice_samples/index.html`，
  末尾 `AUDITION_OK ... 16/16`；再次运行打印 `[已有]` 不重复合成

#### Scenario: 单卡失败不影响整页
- **WHEN** 某音色合成抛异常（假模块/无网络）
- **THEN** 该卡显示未生成原因，其余卡正常带 `<audio>`，不复抛异常
