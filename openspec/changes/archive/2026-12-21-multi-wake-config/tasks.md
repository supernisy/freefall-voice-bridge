# 任务清单：multi-wake-config

## 1. 配置化
- [x] 1.1 新增 `bridge.toml`（wake 词表/followup_sec/wake_join_sec/stop_words/vad_thr），启动加载，命令行参数覆盖配置
  - 加载：`load_bridge_config()`（缺失/解析失败静默回退默认，不阻断启动）
  - 合并：`apply_settings(args, cfg)`（优先级：命令行显式 > bridge.toml > 内置默认；启动日志打印 `[配置]` 生效摘要）
- [x] 1.2 `--wake` 支持逗号分隔多词（中英文逗号都认）；`--wake ""` 关闭唤醒门；唤醒门匹配逻辑改词表（最长词优先、确定性排序 `(-len, w)`）；旧单字符串入参向后兼容

## 2. 验证
- [x] 2.1 多唤醒词实测：`test_config_wake.py` 32/32 过（词表 gate/挂起拼接全词表/优先级/坏 toml 容错）+ 端到端 TTS「小助手，打开记事本」`--wake "电脑,小助手"` → `唤醒:小助手` → 听懂「打开记事本」执行
- [x] 2.2 无配置文件回归：无 bridge.toml 时默认值与旧版一致（`gate` 单串兼容用例 + wav 回归 PASS + 即时刹车 E2E 回归 PASS）

## 3. 附带修复（实测暴露的流式判定 bug）
- [x] 3.1 delta 延迟抖动抢跑：ASR 分片空档 >静默阈值时半句被提前触发，续传 delta 以已触发文本为前缀却因 fired 卡死被吞
  - 修法：`fired_src=="静默"` 且续传（去标点前缀匹配）→ 撤销 fired 等整句
- [x] 3.2 wav 离线模式静默阈值 1.2s→2.2s（`QUIET_SEC_WAV`）：TTS 回放 ASR 分片延迟实测 1.6-1.8s 空档且无 VAD 事件兜底；mic 模式仍 1.2s（有 stop_pending 门控）
- [x] 3.3 加 `BRIDGE_TRACE=1` 环境变量事件 trace（默认关，含时间戳），调试事件流用
