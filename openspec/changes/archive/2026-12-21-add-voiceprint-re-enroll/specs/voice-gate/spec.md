# voice-gate 规格增量：声纹多条件重注册 + 灰区放行 + 配置开关（add-voiceprint-re-enroll）

## ADDED Requirements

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

## MODIFIED Requirements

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
