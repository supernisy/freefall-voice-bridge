# 给 DSH 的任务书：为 DeepSeek Harness 增加「语音输入」（对标 WorkBuddy 的语音转文字）

> 用法：把本文件全文粘贴到你的 DSH 会话里发送，让 DSH 自己调研、实现、验收。
> 背景：用户 super（Windows 本机），每天用 DSH 的 Web UI（`dsh --profile web`，360chrome `--app` 窗口打开 `http://127.0.0.1:3080`）。
> 已经在 WorkBuddy 里用得更顺手的「说话→文字进输入框」，希望 DSH 也有同样的能力。

---

## 你的任务

给 DeepSeek Harness 加上**语音输入**能力：在对话输入区按一下麦克风说话，说的话转成文字**进入输入框但不自动发送**（用户可改完再回车），中文为主、中英混说也要准；说完后 1~2 秒内出字；可停止/取消；失败有清晰提示、不卡死。

**先别急着写代码**——按下面「步骤 0 调研选型 → 步骤 1 实现 → 步骤 2 验收」推进，每一阶段在会话里简短汇报。

---

## 步骤 0：调研与选型（自己先做，给出理由）

1. 先读本机自带技能：`C:\Users\super\.dsh\skills\dsh-plugin-developer\SKILL.md`（DSH 插件开发规范：双端插件、浏览器端 slots 注入、cordis.patch.yml、构建/安装/测试），按它的规范选型（大概率是「Tool Plugin / 浏览器端注入 + Node 端服务」这一类）。
2. 调研 GitHub 上的现成能力，别重复造轮子（给出 2~3 个候选的对比：中文准确率、延迟、是否离线、Windows 兼容性、依赖体积、License、能不能嵌进 DSH Web UI）：
   - 本地离线 ASR：`sherpa-onnx`（SenseVoice / Paraformer / Whisper）、`whisper.cpp`、`faster-whisper`、`FunASR`
   - 桌面语音输入类开源项目（交互/降噪/快捷键可借鉴）：如 Handy、VoiceInk 等（自己搜「open source voice typing / dictation」）
   - 浏览器自带 Web Speech API（评估其在国内/360 浏览器是否可用，通常仅作兜底或不用）
3. 选定一条主路线 + 一条降级路线（例如：主=云端实时低延迟；降级=本地离线可断网；反之亦可），在汇报里说明理由。

### 本机已有资产（可以直接复用，先验证是否可用，别重复下载/申请）

**A. 本地离线 ASR 模型已下载好**（2026-11-04 下载，大概率还没接上）：
- `C:\Users\super\.dsh\voice\sensevoice\model.int8.onnx`（约 239MB）+ `tokens.txt`
- 这是 **sherpa-onnx 格式的 SenseVoice-Small int8** 模型（中文+英文+标点，离线 CPU 可跑）
- 配合 `sherpa-onnx`（Python 或 Node 绑定均可）的 offline recognizer 即可用；环境里已装过 sherpa-onnx（`C:\Users\super\WorkBuddy\2026-12-17-23-33-34\freefall-test\requirements.txt` 里有记录）

**B. 云端实时 ASR 通道已验证可用（低延迟，音频上云）**——百炼 TokenPlan 网关，key 已在 DSH 自己的 `.env` 里：
- `C:\Users\super\.dsh\.env` 已有 `TOKENPLAN_API_KEY`（与 `DASHSCOPE_API_KEY` 同一把套餐 key）——**只通过环境变量/`apiKeyEnv` 引用，不硬编码、不打印原文、不写进仓库**
- 协议（已在 `voice_bridge.py` 实测跑通，照这个抄，别再试错）：
  - URL：`wss://token-plan.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime?model=qwen-audio-3.0-realtime-plus`
  - Header：`Authorization: Bearer <TOKENPLAN_API_KEY>`（**必须用 token-plan 套餐域名，标准 dashscope 域名会 401**）
  - 连上后发 `session.update`：
    ```json
    {"type":"session.update","session":{
      "modalities":["text"],
      "input_audio_format":"pcm16",
      "input_audio_transcription":{"model":"fun-asr"},
      "turn_detection":{"type":"server_vad","silence_duration_ms":700},
      "instructions":"Transcribe what the user says faithfully in its original language."
    }}
    ```
  - 音频：16kHz 单声道 pcm16，每 80ms 一帧（1280 样本 = 2560 字节）base64 后发
    `{"type":"input_audio_buffer.append","audio":"<base64>"}`
  - 文本：服务端返回 delta/累积文本；**`completed` 事件偶尔不来**，要用「delta 静默 1.2s 视为整句结束」兜底；delta 是累积全量文本、要按前缀去重
  - 已知坑：本地静音释放时长要略大于云端的 `silence_duration_ms`（voice_bridge 用 0.85s），否则句末字被截
- 参考实现（约 1000 行的完整工程，看 ASR 相关部分即可）：`C:\Users\super\WorkBuddy\2026-12-17-23-33-34\freefall-test\voice_bridge.py`
  （关键点：`URL`/`MODEL`、`session.update`、`pump()` 里 `input_audio_buffer.append`、触发状态机 `delta 静默兜底`）

**C. DSH 侧注意事项**（此前踩过的坑）：
- `cordis.patch.yml` 里非 `insert` 行必须带 `id`；新增插件配置必须用 `- insert:` 包裹；补丁会替换整行 config 而不是合并
- 改任何 `~/.dsh` 配置文件前先备份；别动与语音无关的既有条目
- 装插件用 `dsh plugin --profile web add file:<插件绝对路径>` 一类官方方式（以 dsh-plugin-developer 技能为准）
- npm 下载超时切华为云镜像；GitHub Releases 被墙用 `ghfast.top` 前缀；HuggingFace 用 `hf-mirror.com`

---

## 步骤 1：实现（建议形态）

- **DSH 双端插件**：Node 端负责 ASR 调用/代理（key 只留在 Node 端，**不暴露给浏览器**）；浏览器端 client 插件在输入框旁注入麦克风按钮与状态提示
- 浏览器端采集：`getUserMedia` + `AudioContext`/`AudioWorklet`（或 MediaRecorder，若走云端实时则最好是 PCM 16k，简单降采样即可）→ 通过本机 WebSocket/HTTP 送到 DSH 插件后端 → 后端调 ASR → 文本回推浏览器 → 写入输入框
- 交互（对标 WorkBuddy 的语音转文字输入）：
  - 输入框旁一个麦克风按钮：点一下开始（录音中状态），再点一下停止（识别中 → 出字）
  - 文字**追加/替换到输入框当前光标处，不自动回车发送**；用户可编辑后自己发送
  - 支持取消（Esc / 再点按钮）；识别中也可继续说话/分句
  - 权限被拒 / 没麦克风 / 没网络 / 模型缺失：给出明确提示，输入框不受影响、可重试
  - 最好带一个开关（设置项或环境变量），不想用时能关掉
- 隐私与稳健：**不落盘音频、不在日志里打印 key 原文**；可只记录事件（开始/结束/耗时/错误类型）
- 若你判断本地离线（SenseVoice）体验够好，就优先本地；若觉得云端实时更顺，就做主路线云端 + 本地降级。**用实测说话，两组都测一次更好**

---

## 步骤 2：验收（逐条实测并在回复里贴结果）

打开 `dsh --profile web` → `http://127.0.0.1:3080`（用 360chrome 的 app 窗口或普通浏览器），逐条验证：

1. 点麦克风说：「帮我查一下明天北京的天气」→ 输入框出现这句文字（未被自动发送），可编辑
2. 中英混说：「打开 GitHub 上的 dsh 仓库」→ 中英文都正确
3. 连续说两句：「先记一下 明天上午十点开会。然后打开记事本」→ 能分句/完整转写
4. 说完到出字的延迟：云端路线应 ≤2 秒，本地路线应基本跟手
5. 点停止/按 Esc 能取消；静音时不乱出字
6. 断网（或把 key 拔掉模拟）时：提示清晰、不白屏不卡死（若做了本地降级则自动切本地）
7. 重启 DSH 后插件仍生效；关掉开关后麦克风按钮消失/不可用；DSH 原有输入与快捷键不受影响

---

## 交付与汇报要求

- 在会话里汇报：①选型对比与最终选择理由 ②改/新增了哪些文件（绝对路径）③安装/启用/回滚方式 ④验收 7 条逐条实际结果（含耗时）⑤遗留问题与后续建议
- 代码/配置修改遵守 DSH 既有约定；不要破坏 `~/.dsh` 里其他插件与配置
- 完成后给出一个 3~5 行的「日常怎么用」摘要（怎么开麦克风、怎么取消、怎么关掉）
