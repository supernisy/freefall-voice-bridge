# voice-gate Specification（车机式语音闸门）

## Purpose
在音频进模型之前，用纯文本规则决定「哪句话值得执行」——唤醒判定、跟进窗口、停止词与执行中过滤全部零 token，是整个桥的省钱与防误执行核心。

## Requirements

### Requirement: 唤醒门
- MUST：本节条目为强制约束。
- 唤醒词（默认「电脑」，`--wake` 可换）必须出现在句首，允许前置语气词（嘿/喂/你好）
- 唤醒词单独成句时进入挂起状态：`WAKE_JOIN_SEC`（10s）内的下一句自动拼接为指令
- 未唤醒的句子直接丢弃，不消耗任何模型调用
- `--wake ""` 关闭唤醒门（全部响应，测试用）

#### Scenario: 唤醒词单独成句
- **WHEN** 用户说「电脑」后停顿，再说「帮我打开计算器」
- **THEN** 挂起窗口内第二句被拼接执行，任务文本为「帮我打开计算器」

#### Scenario: 句中唤醒词不算
- **WHEN** 用户说「打开电脑」且未唤醒
- **THEN** 句中「电脑」不触发唤醒，句子丢弃

### Requirement: 跟进窗口
- MUST：本节条目为强制约束。
- 任务完成后 `FOLLOWUP_SEC`（25s）内的说话无需唤醒词
- 窗口时长取车机业界 10-30s 档

#### Scenario: 连续指令
- **WHEN** 任务完成后 25 秒内用户直接说「打开任务栏浏览器」
- **THEN** 无需唤醒词直接执行；超窗后同样的话被丢弃

### Requirement: 停止词刹车
- MUST：本节条目为强制约束。
- 停止词集合精确匹配（不子串匹配），允许连续重复字压缩（「停停停」→「停」）
- 命中即终止当前 freefall 子进程；任务执行中同样生效

#### Scenario: 重复停止词
- **WHEN** 任务执行中用户喊「停停停」
- **THEN** 压缩匹配命中「停」，立即刹车

#### Scenario: 长句不误刹
- **WHEN** 用户说「停下来看看菜单」
- **THEN** 不触发停止（非精确匹配）

### Requirement: 执行中过滤
- MUST：本节条目为强制约束。
- speech_started 发生于任务执行期间的句子打污染标（`tainted`）
- `--mailbox on`（默认）：污染句不是停止词/含停字时不再一律丢弃，而是进指令邮箱（见 `command-mailbox` 规格：普通补充排队、改口中止当前任务改做新话）
- `--mailbox off`：恢复旧行为——一律丢弃并显示 `[过滤] 任务期间听到的话不执行`
- 停止词例外：污染句命中停止词仍放行刹车，且刹车会清空邮箱（停止=全停）

#### Scenario: 执行中随口话
- **WHEN** 任务执行中用户自言自语「等人要赔偿」，转写完成事件在任务结束后到达（`mailbox=on`）
- **THEN** 该句进入邮箱排队（不立即执行，也不丢话）；任务结束后从邮箱接力时按完整闸门判定（无唤醒词且在跟进窗内才会执行）

#### Scenario: 执行中随口话（邮箱关闭）
- **WHEN** `--mailbox off` 且任务执行中用户自言自语
- **THEN** 该句被过滤显示 `[过滤]`，不执行、不入队

### Requirement: 声纹门
- MUST：本节条目为强制约束。
- 任务执行前（`_run_task` 唯一入口）经本地声纹相似度判定（resemblyzer d-vector，CPU 纯本地），
  多条件多模板档案：`sim = max(cos(e, t) for t in templates)`；
- 判定音频取说话期间旁路累积的整段（mic_cb 封顶 10s），与转写并行完成，不增加句子触发延迟；
- 判定分三态：`sim < threshold`（硬拦下界）整句丢弃不执行并计数；`threshold <= sim < gray_hi` 灰区**放行并标注** + 计数；
  `sim >= gray_hi` 判主人；**设计取舍（推翻原"入队前判定省 ASR"方案）**：声纹只挡执行不挡转写，ASR token 是小头（已由 VAD 层大幅压缩），执行才是大头；
- 阈值存注册档案 `~/.freefall-bridge/voiceprint.npz`（不进仓库），`--vp-thr` 临时覆盖（同时覆盖 threshold 与 gray_hi）；
  阈值来自 `enroll-multi` 的个体校准（`calibrate`，含小样本安全余量 0.03 与可分门槛 0.10）或默认 0.62 + 灰区 0.06；
- 注册流程：`vp_gate.py enroll-multi` 按条件（soft/normal/loud）各录 `per-condition` 句（默认 3）生成多模板 + 可选的 `--non-owner N` 非本人样本校准；
  旧 `vp_gate.py enroll`（5 句单模板）与 v1 旧档继续兼容可用；
- 开关：`bridge.toml voiceprint = "off"`（仓库默认调试期关闭）或 `--vp`/`--no-vp` 显式开关；
  未注册/音频太短(<0.8s)/模型异常时放行（宁可多听不锁死主人）；
- 停止词/刹车路径不经过声纹（执行中任何声音可叫停，安全侧取舍）。

#### Scenario: 旁人指令被丢弃
- **WHEN** 跟进窗口内旁人说出完整指令句，且 `sim` 低于硬拦下界
- **THEN** 声纹判定拦截，窗口显示 `[声纹] 非主人声音(sim=…)`，任务不执行（转写 token 已花属预期）

#### Scenario: 主人轻声/大声经多模板放行
- **WHEN** 已用 `enroll-multi` 注册三条件模板，主人以轻声或高声说出指令
- **THEN** 对应条件模板给出最大相似度 ≥ `threshold`，判定通过；落在灰区时放行并标注

### Requirement: 即时刹车两层判定
- MUST：本节条目为强制约束。
- 层 1 正则即时：任务执行中（busy），delta 流式累积文本命中极短停止词（停/停止/stop，≤3 字）即进入 400ms 缓冲窗口
- 缓冲期内无新转写内容 → 立即刹车（kill 子进程、清音频队列与句缓冲）；有新内容 → 取消即时刹车，整句升级层 2
- 层 2 语义判定：句子含停字但非精确停止词时，调规划模型一次结构化判定，输出限死 {STOP|CONTINUE} 两个标签；STOP 刹车，CONTINUE 丢弃；超时或解析失败回退精确匹配结果
- 明确指令（不含停字）与精确停止词不进层 2，零额外模型开销
- `--stop-instant off` 一键退回纯句末判定；误刹次数与层 2 调用统计进窗口日志

#### Scenario: 真喊停快路刹住
- **WHEN** 任务执行中用户只说「停」，400ms 内无后续内容
- **THEN** 刹车延迟 <1s，子进程被杀，窗口显示 `[即时刹车]`

#### Scenario: 停顿停在停字上
- **WHEN** 用户说「电脑停下那个窗口，再打开X」，恰好在「停」后有停顿
- **THEN** 缓冲期内新内容到达，不抢跑；句末层 2 判 CONTINUE，不误刹

#### Scenario: 歧义长句
- **WHEN** 任务执行中用户说「先别动了，改打开记事本」
- **THEN** 不走快路；句末层 2 结构化判定，输出只允许 STOP 或 CONTINUE

### Requirement: 唤醒词配置化
- MUST：本节条目为强制约束。
- 唤醒词支持词表（多个），`--wake` 逗号分隔或 `bridge.toml` 持久化
- 词表任一词句首命中即唤醒；挂起拼接对全词表生效
- 无配置文件时行为与单词默认值完全一致（向后兼容）

#### Scenario: 任一词唤醒
- **WHEN** 词表为「电脑，小助手」，用户说「小助手打开记事本」
- **THEN** 唤醒成功并执行「打开记事本」

### Requirement: 声纹旁路音频完整性
- MUST：本节条目为强制约束。
- `mic_cb` 收到的 `indata` 是 sounddevice 复用缓冲的视图；声纹旁路 `cur_utt` 写入的每一帧必须 `.copy()`
  （`_kws_flush` 冲刷的当前帧、VAD 新句重置的首帧、说话期逐帧追加），不得存视图或引用
- 累积封顶 10s；VAD 静音释放时 `cur_utt_ready = 样本数 >= 0.5s`
- 短于 0.5s 的音频不调声纹判定（放行走后续闸门）

#### Scenario: 复用缓冲不串帧
- **WHEN** 同一个数组缓冲逐帧写不同值并连续喂给 `mic_cb` 8 次
- **THEN** `cur_utt` 各块保留各自当时的值，不共享内存、不被后续帧覆盖

### Requirement: 声纹判定时机与缓冲清空
- MUST：本节条目为强制约束。
- `_run_task` 声纹门条件：`vp on` 且非 wav 模式且当前句缓冲样本数 ≥ 0.5s（不再只认 VAD 静音释放置的 `cur_utt_ready`；
  ASR `completed` 早于 VAD 释放时仍必须判定）
- 判定消费音频后清空 `cur_utt = []` 且 `cur_utt_ready = False`；抢话（`src == "抢话"`）跳过声纹判定时同样清空
- 声纹判定传参必须 `profile=` 关键字；判定异常按原放行策略处理不阻塞主流程

#### Scenario: completed 早于 VAD 释放
- **WHEN** 当前句 `cur_utt` 已有 ≥0.5s 音频但 `cur_utt_ready` 仍为 False，`_run_task` 被触发
- **THEN** 仍调用声纹判定（拿到整段音频），判定后缓冲清空

#### Scenario: 短缓冲不判
- **WHEN** 当前句 `cur_utt` 缓冲不足 0.5s 且 `cur_utt_ready` 为 False
- **THEN** 不调用声纹判定，任务继续走后续闸门

### Requirement: 多条件多模板注册（vp_gate enroll-multi）
- MUST：本节条目为强制约束。
- 新增 `vp_gate.py enroll-multi` 子命令（旧 `enroll` 保留）：`--conditions`（默认 `soft,normal,loud`，必须恰好是这三者的全集，顺序可换；缺/未知/重复 → 报错退出码 2 且不录音）、
  `--per-condition`（默认 3，≥2，否则退出码 2）、`--non-owner`（默认 0）、`--save-wavs DIR`（可选，每句存 `{cond}-{i}.wav`）；
- 条件语义：`soft` 轻声/贴近麦克风、`normal` 平时距离与音量、`loud` 稍远/抬高音量（Lombard 效应）；
  每条件录 `per-condition` 句，每句语音 1.5~4s 为宜；太短（<0.8s）/没声/嵌入失败 → 提示重来；
- 录制 `_record_sentence()` 自适应底噪：先测 `NOISE_SEC=0.4s` 底噪（各帧 RMS 中位数 `floor`，底噪段不进音频）；
  `speak_thr = max(0.003, floor*3 + 0.0008)`、`peak_thr = max(0.012, floor*4 + 0.002)`；
  满足 `rms >= speak_thr or rms > peak_thr` 即起说；起说后连续静音 `TAIL_SEC=0.9s` 结束；语音累计上限 `SPEAK_MAX_SEC=8s`；
  始终未起说 → None；返回 float32 16k 单声道；
- 覆盖旧档案前自动备份为 `voiceprint.bak.npz`（备份失败只提示仍继续保存）；新档由 `save_profile` 原子写入（临时文件 + `os.replace`）；
- 保存后打印各条件 LOO 相似度区间、`self_min`、`other_max`/`gap`（有非主人样本时）、阈值三区间
  `拦截<thr | 灰区放行 thr~hi | 主人≥hi`、灰区宽度、校准状态与说明、旧档备份路径；末行 `ENROLL_OK`；
  未校准时额外提示「默认阈值来自单模板经验，多模板 max 会略抬分；建议 --non-owner 3 或先保持关闭调试」；
- 条件缺失或某条件样本不足 2 句时拒绝保存并报错（`ValueError`），不破坏旧档案；
- 注册流程函数 `cmd_enroll_multi` 接受可注入的 `record_fn`/`input_fn`/`beep_fn`/`embed_fn` 供单测，不强制依赖真麦克风与真模型；返回结果 dict（含 `templates/conditions/threshold/gray_hi/calibrated/meta/calibration/backup/embs_by_condition/other_embs`）。

#### Scenario: 三条件各录 3 句生成 4 个模板
- **WHEN** 以 `soft`/`normal`/`loud` 各 3 句（注入的 9 个嵌入）运行 `enroll-multi`，未录非主人
- **THEN** 保存的档案含 `templates` 形状 `(4,256)`（soft/normal/loud/global）、`conditions` 对应 4 个名字、`meta.calibrated=False`、`threshold=0.62`、`gray_hi=0.68`，输出末行 `ENROLL_OK`

#### Scenario: 条件样本不足拒绝保存
- **WHEN** `calibrate` 收到的某条件只 1 句（或 `enroll-multi` 的 `--per-condition 1`）
- **THEN** 前者抛 `ValueError`（消息含「样本不足」），后者启动即退出码 2；`voiceprint.npz` 保持原内容不变

#### Scenario: 重录前备份旧档案
- **WHEN** 已有 `voiceprint.npz` 时运行 `enroll-multi` 并完成保存
- **THEN** 旧档被复制为 `voiceprint.bak.npz`，新档原子写入成功，输出含旧档备份路径

#### Scenario: 重录容错
- **WHEN** 某句录制返回 None、短于 0.8s 或嵌入抛错
- **THEN** 提示重来并继续录下一句，不计入样本；凑满 `per-condition` 句有效样本后才进入下一条件

### Requirement: 阈值校准与灰区放行（vp_gate.calibrate / _thresholds / check）
- MUST：本节条目为强制约束。
- `build_templates(embs_by_condition) -> (templates, names)`：每条件嵌入均值归一化 + 全部样本均值归一化（`global`）；空输入或同条件维度不一致抛 `ValueError`；
- `_thresholds(self_min, other_max) -> (threshold, gray_hi, calibrated, note)` 为阈值策略唯一实现：
  - 无非主人样本：`threshold=DEFAULT_THR (0.62)`、`gray_hi=0.68`、`calibrated=False`；
  - 可分（`gap = self_min - other_max >= MIN_GAP (0.10)`）：`base = other_max + IMPOSTOR_MARGIN (0.03)`、`span = self_min - base`、
    `threshold = clamp(round(base + 0.25*span, 3), THR_MIN 0.55, THR_MAX 0.92)`、
    `gray_hi = min(HI_MAX 0.95, max(round(base + 0.65*span, 3), threshold + HI_MIN_BAND 0.02))`、`calibrated=True`；
  - 不可分（`gap < 0.10`）：回退默认 `0.62/0.68` + 告警文案（含「不可分」），`calibrated=False`，不抛错；
  - 校准越界（夹紧后 `threshold >= self_min - 0.02`）：回退默认 + 告警文案，`calibrated=False`；
- `calibrate(embs_by_condition, other_embs=())`：
  - `CONDITIONS=("soft","normal","loud")` 三条件必须齐备且各 ≥2 句，否则 `ValueError`（含「样本不足」）；
  - 主人 `self_min`：**与运行期同口径的留一**——每折去掉该句后重建全部条件模板 + global 模板，对移除句取 `max` 余弦；
    `self_min = round(min(self_scores), 4)`，返回 `self_scores` 与 `self_by_condition`；
  - 非主人 `other_max`：每段对完整模板集取 `max` 余弦，`other_max = round(max(other_scores), 4)`（无样本 `None`）；
  - 阈值由 `_thresholds(self_min, other_max)` 给出；返回 dict 含 `threshold/gray_hi/calibrated/self_min/other_max/gap/self_scores/self_by_condition/other_scores/note`；
- `check(audio_f32, sr=SR, profile=None) -> (ok, sim, reason)` 签名与三元组不变：
  - `sim = max(cos(e, t) for t in templates)`（模板防御性归一化；单模板时等于旧值）；
  - `sim < threshold` → `(False, sim, f"低于阈值{threshold:.2f}")`；
  - `threshold <= sim < gray_hi` → `(True, sim, f"灰区放行({threshold:.2f}~{gray_hi:.2f})")`（前缀 `GRAY_PREFIX="灰区"`）；
  - `sim >= gray_hi`（或无灰区 `gray_hi==threshold`）→ `(True, sim, "主人")`；
  - **灰区取舍**：灰区一律放行并标注，不拦截——宁可多听主人一次，不把主人锁死；真正判定线是 `gray_hi`，`threshold` 是硬拦下界；
  - 无档案 / 音频短于 `MIN_SEC (0.8s)` / 嵌入异常 / 缺少模板 → 放行，与旧一致；
- `vp_prof` 为裸 dict（缺 `templates`/`gray_hi` 键）时按 `emb[None,:]` 与 `.get` 兼容；
- `--vp-thr X` 覆盖：`threshold` 与 `gray_hi` 同时设为 X（无灰区，维持旧语义）。

#### Scenario: 默认阈值（无校准样本）
- **WHEN** `calibrate` 仅传三条件主人样本、`other_embs` 为空
- **THEN** `threshold=0.62`、`gray_hi=0.68`、`calibrated=False`、`other_max=None`、`gap=None`

#### Scenario: 非主人样本校准
- **WHEN** `_thresholds(self_min=0.90, other_max=0.53)`（gap=0.37 ≥ 0.10）
- **THEN** `threshold=0.645`、`gray_hi=0.781`、`calibrated=True`（base=0.56，span=0.34，0.56+0.25×0.34=0.645，0.56+0.65×0.34=0.781）

#### Scenario: 不可分时回退不崩
- **WHEN** `_thresholds(self_min=0.63, other_max=0.61)`（gap=0.02 < 0.10）
- **THEN** 返回 `0.62`、`0.68`、`calibrated=False`，note 含「不可分」，不抛异常

#### Scenario: 阈值夹紧与越界回退
- **WHEN** `_thresholds(0.99, 0.20)`（原始阈值 0.42 低于下界）→ 夹紧到 `threshold=0.55`、`gray_hi≈0.724`、`calibrated=True`；
  又当 `_thresholds(1.0, 0.88)` → 夹紧到 `threshold=0.92`、`gray_hi=0.95`、`calibrated=True`；
  又当夹紧后 `threshold >= self_min - 0.02`（如 `_thresholds(0.30, 0.20)`）
- **THEN** 前两者按上界/下界夹紧；后者回退 `0.62/0.68`、`calibrated=False` 且 note 含「越界」

#### Scenario: 灰区放行并标注
- **WHEN** 档案 `threshold=0.61`、`gray_hi=0.71`，一句音频对模板最大相似度 `0.66`
- **THEN** `check` 返回 `ok=True`、`sim≈0.66`、reason 为 `灰区放行(0.61~0.71)`，不拦截

#### Scenario: 低于硬拦下界仍拦截
- **WHEN** 同上档案，旁人音频最大相似度 `0.44`
- **THEN** `check` 返回 `ok=False`、`sim≈0.44`、reason 为 `低于阈值0.61`

#### Scenario: 阈值端点归属
- **WHEN** 档案 `threshold=0.61`、`gray_hi=0.71`，`sim` 恰为 0.61 或 0.71
- **THEN** 0.61 → 灰区放行（`ok=True`），0.71 → 主人（`ok=True`、reason `主人`）

### Requirement: 声纹档案 v2 兼容（vp_gate load/save）
- MUST：本节条目为强制约束。
- 新档案字段：`templates` `(K,256)`、`conditions`（`"soft"/"normal"/"loud"/"global"`）、`threshold`（硬拦下界）、
  `gray_hi`（灰区上界）、`meta`（JSON 字符串：`version/calibrated/self_min/other_max/gap/per_condition/conditions/n_non_owner/enrolled_at`）、`emb`（全局均值，兼容旧读）；
- `load_profile()` 读 v1 旧档（仅 `emb/threshold/enrolled_at`）时返回 `templates=emb[None,:]`、`gray_hi=threshold`、`conditions=["global"]`、`meta={}`；
  读 v2 时模板逐行防御性归一化、坏 `meta` 容错为 `{}`；返回 dict 始终含 `emb/threshold/gray_hi/templates/conditions/meta/enrolled_at`；缺档/损坏仍返回 None；
- `save_profile(emb, threshold, *, templates=None, gray_hi=None, conditions=None, meta=None)`：
  旧两参调用仍写 v1（仅 `emb/threshold/enrolled_at`，不写 `gray_hi`/`templates`）；带 `templates` 写 v2；
  写入采用临时文件 `voiceprint.npz.tmp.npz` + `os.replace` 原子替换，失败清理临时文件、旧档不受损；
- `describe_profile(prof, thr_override=None)`：有灰区返回 `阈值=thr~hi（拦截<thr | 灰区放行 | 主人≥hi；灰区 W；K 模板/条件）`，
  无灰区/旧档返回 `阈值=thr（K 模板/条件）`，`thr_override` 存在时按单阈值显示并附 `；--vp-thr 覆盖`；
  `conditions` 去掉 `global` 后以 `/` 连接（无则 `global`）。

#### Scenario: 旧档读出单模板无灰区
- **WHEN** 读取只含 `emb`、`threshold=0.62`、`enrolled_at` 的旧档
- **THEN** 返回 `templates` 形状 `(1,256)`、`gray_hi=0.62`、`conditions=["global"]`；`sim=0.62` 判主人、`sim=0.61` 判拦截（与旧一致）

#### Scenario: 存档字段齐全
- **WHEN** 以 v2 参数保存再 `load_profile()`
- **THEN** 取回 `templates` 形状 `(4,256)`、`conditions` 4 项、`gray_hi` 与 `meta` 完整；`voiceprint.npz.tmp.npz` 不残留

#### Scenario: 坏档不崩
- **WHEN** `voiceprint.npz` 内容为随机字节
- **THEN** `load_profile()` 返回 None；`check` 走未注册放行

### Requirement: 声纹开关配置（--vp / bridge.toml voiceprint）
- MUST：本节条目为强制约束。
- `bridge.toml` 新增 `voiceprint = "off"`（仓库自带配置默认调试期关闭）；`"on"` 即启用；
- `voice_bridge.py` `--vp` 为 `BooleanOptionalAction, default=None`；`apply_settings` 优先级：
  CLI 显式（`--vp` / `--no-vp`，即 `args.vp` 非 None）> `bridge.toml voiceprint`（`off/false/0/no/关` 视为关，其余为开）> 内置默认 `on`；
  写回 `args.vp`（bool），生效摘要含 `"vp": "on"|"off"`，`[配置]` 行显示 `vp=`；
- 启动横幅：开且注册显示 `[声纹] 门已开 {describe_profile(...)} (注册于 …; --no-vp 关闭)`（`--vp-thr` 时先把 `threshold` 与 `gray_hi` 同时设为该值）；
  开且未注册提示 `python vp_gate.py enroll-multi 注册后自动生效；旧 enroll 仍可用`；
  关闭显示 `[声纹] 已关闭（调试期默认；--vp 开启 / bridge.toml voiceprint="on"）`；
- `args.vp` 为关闭时不加载档案、不预热声纹模型、不做任何声纹判定（原有 `args.vp` 条件复用）；
- 灰区统计：`vp_stat = {"checked": 0, "blocked": 0, "gray": 0}`；`_run_task` 与 `_mailbox_accept` 判定 reason 以 `GRAY_PREFIX` 开头时
  `gray += 1`、trace 声纹段 status=ok + note `灰区放行 sim={sim:.2f}`、打印 `[声纹] 灰区放行(sim={sim:.3f}, {why})`；
  `_run_task` 不再打印「主人(...)」对该灰区结果（改打灰区行）；正常主人/拦截输出与计数不变；
- `[声纹统计]` 行由 `_vp_stats_line(v)` 生成：`判定 N 次 → 拦截 M 次`，`gray>0` 时追加 ` | 灰区放行 G 次`；
- 不改停止词/刹车路径、`--wav`/文字模式跳过、抢话/邮箱轮次跳过与 `cur_utt` 清空规则。

#### Scenario: 默认配置下声纹关闭
- **WHEN** 使用仓库 `bridge.toml`（`voiceprint = "off"`）启动且未传 `--vp`/`--no-vp`
- **THEN** `apply_settings` 后 `args.vp` 为 False、摘要 `vp=off`，横幅显示「已关闭」，不加载档案、不预热

#### Scenario: 命令行显式开启覆盖 toml
- **WHEN** `voiceprint = "off"` 时启动加 `--vp`（`args.vp=True`）
- **THEN** `apply_settings` 后 `args.vp` 为 True、摘要 `vp=on`，继续按注册档案加载并打印「门已开」横幅

#### Scenario: 缺省配置沿用默认开
- **WHEN** 配置无 `voiceprint` 键且 `args.vp` 未指定（None）
- **THEN** `apply_settings` 后 `args.vp` 为 True、摘要 `vp=on`

#### Scenario: 灰区计数与标注
- **WHEN** `_run_task` 的声纹判定返回 `(True, 0.66, "灰区放行(0.61~0.71)")`
- **THEN** `vp_stat["gray"]` 加 1、trace 声纹段 note 含「灰区放行」、打印 `[声纹] 灰区放行(sim=0.660, 灰区放行(0.61~0.71))`，任务照常执行

### Requirement: AS-Norm 归一化评分与 v3 档案（vp_gate.calibrate / check / save/load）
系统 SHALL 在非主人 cohort 数量 `>= AS_MIN_COHORT(10)` 时，将声纹判定分数切换为模板侧 AS-Norm：
`z = max_k (cos_k - mu_k)/sd_k`（mu_k/sd_k 为 cohort 对第 k 个模板的余弦均值/标准差，sd 下限 1e-6），
三态判定语义不变但阈值/灰区均在 z 域；客群不足或旧档案（无 as_mu/as_sd）SHALL 保持余弦判定完全不变。

#### Scenario: cohort 足够时自动启用 AS-Norm
- **WHEN** `calibrate(embs_by, other_embs)` 收到 ≥10 段非主人嵌入
- **THEN** 返回 `score_mode="asnorm"`、`as_mu/as_sd`（长度=模板数）、`templates/conditions/n_cohort`，且 `threshold/gray_hi/calibrated` 与 `_thresholds_z(self_min, other_max)` 一致

#### Scenario: 主人留一与运行期同口径
- **WHEN** 计算主人 LOO z 分数
- **THEN** 每折先重建全部模板（条件模板 + global）并对该折模板重新计算 cohort 的 μ/σ，再对留出句打分取 max

#### Scenario: 非主人留一防自抬偏乐观
- **WHEN** 计算 cohort 第 j 段的旁白 z 分数
- **THEN** 统计 μ/σ 时排除第 j 段自身，`other_max` 取全部旁白 z 最大

#### Scenario: z 域阈值策略
- **WHEN** gap=self_min-other_max ≥ Z_MIN_GAP(0.35)
- **THEN** `base=other_max+0.15`、`span=self_min-base`，`threshold=clamp(base+0.25*span, 2, 8)`、`gray_hi=min(10, max(base+0.65*span, threshold+0.08))`
- **AND WHEN** gap<0.35 或阈值越界（`threshold >= self_min-0.08`）
- **THEN** 回退默认 `3.2~3.6` 且 `calibrated=false`（不崩溃）

#### Scenario: v3 档案存读与兼容
- **WHEN** `save_profile(..., as_mu, as_sd)` 保存且长度等于模板数
- **THEN** 档案写入可选的 `as_mu/as_sd`，`load_profile` 读回；当 as_mu/as_sd 缺省时 `check` 走余弦且输出/行为与 v2 一致
- **AND WHEN** as_mu/as_sd 长度与模板数不符
- **THEN** 抛 `ValueError`；as_sd 为 0 时判定用 1e-6 下限不产生 inf/nan

#### Scenario: check z 三态与端点
- **WHEN** 档案带 as_mu/as_sd 且 `z < threshold` / `threshold <= z < gray_hi` / `z >= gray_hi`
- **THEN** 分别返回拦截（`低于阈值{x}`）/ 灰区放行（`灰区放行({x}~{y})`）/ 主人（`主人`），端点归属与余弦档一致

#### Scenario: 展示 z 模式
- **WHEN** 对 v3 档调用 `describe_profile` 或 `cmd_check`
- **THEN** 文本含 `阈值(z)=…` / `AS-Norm 归一化` / `[z 归一化分数]` / `评分: AS-Norm 归一化` 与 cohort 段数

### Requirement: AS-Norm 重校准命令（vp_gate recalibrate / 多来源 TTS cohort）
系统 SHALL 提供 `vp_gate.py recalibrate --wavs DIR`：读取已落盘主人 wav（`{cond}-{i}.wav`，16k 单声道、≥MIN_SEC）
重建嵌入与模板，合成多来源 TTS 旁白作为 cohort（13 种 edge 中文声线×2 句 + SAPI 慧慧×3 句，失败静默跳过），
执行 AS-Norm 校准并保存 v3 档；保留原注册时间，覆盖前备份 `voiceprint.bak.npz`，成功末行打印 `RECALIBRATE_OK`。

#### Scenario: 已存 wav 免重录重校准
- **WHEN** 运行 `vp_gate.py recalibrate --wavs voiceprint_enroll/multi` 且 9 段 wav 存在、cohort≥10
- **THEN** 输出 `AS-Norm 重校准结果` 与 `RECALIBRATE_OK`，保存的档案带 `as_mu/as_sd`、z 域阈值、`meta.version=3`、`meta.score_mode="asnorm"`、`meta.n_cohort=len(cohort)`

#### Scenario: 保留注册时间与备份旧档
- **WHEN** 重校准前已有档案
- **THEN** 新档案 `enrolled_at` 保持旧值并额外记 `recalibrated_at`，旧档复制为 `voiceprint.bak.npz`

#### Scenario: 坏输入拒绝且不写坏档
- **WHEN** 缺 wav、wav 非 16k 单声道/太短，或 cohort 不足 `AS_MIN_COHORT`
- **THEN** 抛 `ValueError`（含「找不到 / 太短 / cohort 不足」等可读原因），不保存新档案

#### Scenario: enroll-multi 大 cohort 同样落 v3
- **WHEN** `enroll-multi --non-owner N` 且 N≥10
- **THEN** 校准走 `_calibrate_asnorm`，保存 v3 字段与 `meta.version=3/score_mode/n_cohort`，输出 LOO z 分数与阈值(z)；N<10 时保持余弦 v2 输出不变

### Requirement: Bridge z 档日志与 --vp-thr 约束（voice_bridge）
声纹档案为 v3（带 as_mu）时，桥接日志与 trace 中的分数标注 SHALL 使用 `z=` 而非 `sim=`
（余弦旧档保持 `sim=` 不变）；`--vp-thr` 余弦阈值覆盖 SHALL 仅在余弦档生效，z 档忽略并打印提示。

#### Scenario: v3 档主人判定标注
- **WHEN** 桥加载 v3 档且 `vp_check` 返回 `(True, 3.90, "主人")`
- **THEN** 打印 `[声纹] 主人(z=3.900, 主人)`，trace 声纹段 note 为 `主人 z=3.90`

#### Scenario: v3 档忽略 --vp-thr
- **WHEN** 启动时 `--vp-thr` 非空且档案带 as_mu
- **THEN** 不修改档案 threshold/gray_hi，并打印忽略提示；余弦档仍按旧语义覆盖
