# 任务清单：add-local-kws-wake

## 1. 选型
- [x] 1.1 openWakeWord 中文「电脑」唤醒词实测：仅英文预训练模型，中文需自训，不达即用标准 → 转查开源无 key 方案，实测 sherpa-onnx KWS（见提案「选型结论」）
- [x] 1.2 不达标则申请 Porcupine key 走同套实测；选型结论记入本提案 —— 最终选 sherpa-onnx（Apache-2.0、无 key、拼音自定义中文词），结论已记入 proposal.md

## 2. 实现
- [x] 2.1 麦克风线程加 KWS 层：命中才把音频推入 WS 发送队列
  - `kws_gate.py`：`KwsGate`（sherpa-onnx KeywordSpotter，int8 模型，互斥安全，`accept()` 返回命中词）；`word_to_keyword()` 中文→带调拼音→声母/韵母单元；`get_kws_model.py` 下载模型（GitHub + 镜像回退）
  - `mic_cb` 前置 KWS 门：未开窗且未命中 → 只进 2.0s 预滚缓冲本地拦截；命中 → 冲刷预滚（含唤醒词本身）+ 当前帧上云并置 speaking，后续交 VAD
  - 模型/依赖缺失 → `ok=False` 自动降级纯文本唤醒门不阻断启动
- [x] 2.2 跟进窗口内 KWS 放行逻辑与文本闸门对齐；`--kws off` 降级开关
  - `_kws_open()`：执行中（听停止词）/ 任务后跟进窗口（`last_end>=started_at` 才认，启动冷窗不误开）/ 命中后本地拼接窗口（`kws_join_until=now+wake_join_sec`）三处开窗
  - `--kws on|off`、`--kws-thr`、`--kws-score`、`--kws-model`；`bridge.toml` 新增 `kws/kws_thr/kws_score`（优先级 命令行>文件>默认）
- [x] 2.3 窗口显示 KWS 拦截统计（与 VAD 拦截分开计）
  - `kws_stat={detected,flushed,blocked_sec}`；VAD 停推行追加 `KWS拦截 Xs`；收尾单独 `[KWS统计]` 行（与 VAD 拦截另计）
  - 离线模拟麦克风 `--wav-mic`：wav 按实时节奏逐帧走 `mic_cb`（KWS+VAD 全链路，尾部补 0.5s 静音让云端 VAD 收句）

## 3. 验证
- [x] 3.1 实测 30 分钟日常环境：上云音频量对比现状降幅 ≥70%
  - 离线 30 分钟负样本循环压测：误唤醒 0 次，本地拦截 100%（36× 实时）；混合场景（闲聊→唤醒）实测只推唤醒段，闲聊 5.5s 全拦
  - 端到端 6 场景全过（`--wav-mic --dry-run`）：唤醒+指令执行 / 未唤醒全拦无原文 / 单独唤醒挂起 / 唤醒拼接执行 / `--kws off` 降级回文本门 / 多唤醒词「小助手」命中
  - 单测 `test_kws_gate.py` 30/30 过；`test_config_wake.py` 32/32 过；`regress_wav.py` 回归 PASS
  - 待真麦克风日常复核（STATUS 标注）
- [x] 3.2 唤醒体验不劣化（喊「电脑」首字响应无感知延迟）
  - KWS 本地解码延迟 <80ms/帧，命中时刻 0.80s（「电脑」说完即刻，远早于云端静默判定）；附带修 VAD 释放 0.6→0.85s 补齐句末字截断
