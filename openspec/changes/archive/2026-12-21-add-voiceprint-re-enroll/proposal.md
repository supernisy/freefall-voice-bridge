# 提案：声纹多条件重注册 + 灰区放行 + 配置开关（add-voiceprint-re-enroll · v0.23.0）

## Why
体验五项剩余排序第一项「② 声纹重注册」（用户 2026-12-21 拍板：先做 ② 再做 ④；真机录音由用户本人配合；调试期间允许先不开声纹，做成正式开关）。

现有声纹门（v0.3.0 `add-voiceprint-gate`）是「5 句均值模板 + 经验阈值 0.62（`DEFAULT_THR`）」，没有个体校准：
- 真麦实测主人相似度 0.676 / 0.718 / 0.718 通过，但曾出现连续 0.619 贴线（主因缓冲复用 bug 已修），单模板对音量/距离变化的余量很薄；
- 播报/电视 TTS 旁白实测相似度 0.49~0.64，与主人低分带重叠 → 固定 0.62 一条线无法同时做到「不误拦轻声主人」与「挡住高声旁白」；
- `enroll --non-owner N` 只用单模板 + 中点阈值，没有主人自身多条件离散度，也没有灰区缓冲；阈值不可个体化校准。

用户要求：
1. 重注册分条件录制（轻声 / 正常 / 大声，覆盖 Lombard 效应：人处于噪声或距离远时抬高音量）→ 多模板，运行时取最大相似度；
2. 可选录非主人样本（他人/电视/TTS）自动校准阈值；阈值附近留灰区，**偏主人放行并标注**，不误杀主人；
3. 调试期允许先不开声纹，并把声纹做成正式开关（`bridge.toml` + CLI），不只靠临时 `--no-vp`。

## 业界对照与审后修正（2026-12-21 复审）
对照说话人确认（ASV）通行做法后，对首版方案做了 6 处修正（不改本期范围）：
1. **LOO 打分口径与运行期一致**：`calibrate` 算 `self_min` 时，每折「去掉该句后重建全部条件模板 + global 模板，再取 max 余弦」，而非只和同条件其余句均值比（原来两套打分函数，阈值会偏）。
2. **非主人校准加小样本保护**：业界阈值靠大 cohort 的分数归一化（Z/T/S-norm、AS-Norm）或 EER 选点；本地只有几段非主人样本，样本 `max` 会低估旁人分数尾部。因此 `other_max` 上抬 `IMPOSTOR_MARGIN=0.03` 作为安全余量，可分门槛从 gap≥0.05 提到 **gap≥0.10**，阈值夹紧 **`[0.55, 0.92]`**，灰区上界夹紧 `≤0.95` 且至少比阈值宽 0.02；若夹紧后阈值越过主人分数（`thr ≥ self_min-0.02`）则判校准越界、回退默认。阈值只允许在安全余量内浮动，不因 1~3 段旁白样本把门开得比默认低太多。
3. **明确「真正判定线是 gray_hi」**：三态是 `拦截 <threshold | 灰区放行 [threshold,gray_hi) | 主人 ≥gray_hi`。无校准默认阈值/灰区（0.62/0.68）来自单模板经验，对多模板 `max`（K=4 会略抬分）并不等价；此为已知偏差，列入真机验收硬项：实测 TTS/电视旁白对 4-模板 max 的分数必须落在硬拦区（`< threshold`），否则收紧默认值或要求录 `--non-owner` 样本校准。
4. **模板质量与档案稳健性**：打印各条件 LOO 相似度供判断该条件录音是否稳定；`save_profile` 原子写（`voiceprint.npz.tmp.npz` → `os.replace`），坏档不会留下半截文件；备份旧档失败只告警不阻塞保存。
5. **录制底噪自适应的噪声保护**：起说阈值 `max(0.003, floor*3+0.0008)`，峰值条件改为 `> max(0.012, floor*4+0.002)`（避免嘈杂房间 floor 本身超过固定 0.012 导致「一直算起说」）；前 0.4s 底噪段不进音频。
6. **灰区语义保留用户取舍，但不装作「二次验证」**：本期灰区命中仍放行 + 标注 + `vp_stat["gray"]` 计数、trace 记「灰区放行」；连续灰区多时只做统计提示（偏主人，宁多听不锁死）。灰区二次验证（追加语音/挑战句）与分数归一化（需大 cohort）、换更强嵌入器（ECAPA-TDNN/CAM++ ONNX）、防重放/合成语音检测、增量自适应均列为后续，不在本期范围。

## What Changes

（v0.23.0 · 声纹多条件重注册 + 灰区 + 开关）

### 1. `vp_gate.py` 档案 v2（向下兼容 v1）与多模板判定
- 档案 `~/.freefall-bridge/voiceprint.npz` 新增字段（旧档仍可读）：
  - `templates`: `(K, 256)` float32，条件均值归一化模板 + 全局均值模板（`K = 条件数 + 1`）；
  - `conditions`: 与 `templates` 对应的条件名（`"soft"`, `"normal"`, `"loud"`, `"global"`）；
  - `threshold`: **硬拦下界**（`sim < threshold` → 拦）；
  - `gray_hi`: **灰区上界**（`threshold <= sim < gray_hi` → 灰区放行并标注；`sim >= gray_hi` → 主人）；旧档无此字段时视为等于 `threshold`（无灰区，行为与旧版一致）；
  - `meta`: JSON 字符串（`version`, `calibrated`, `self_min`, `other_max`, `gap`, `per_condition`, `conditions`, `n_non_owner`, `enrolled_at`）；
  - `emb` 仍写全局均值（旧代码仍可读）。
- `load_profile()`：读 v2 或 v1，读入时模板防御性逐行归一化、坏 `meta` 容错为 `{}`；返回 dict 始终含 `emb/threshold/gray_hi/templates/conditions/meta/enrolled_at`；v1 → `templates = emb[None, :]`、`gray_hi = threshold`、`conditions = ["global"]`；缺档/损坏仍返回 None。
- `save_profile(emb, threshold, *, templates=None, gray_hi=None, conditions=None, meta=None)`：旧两参调用仍写 v1 字段（`emb/threshold/enrolled_at`）且不写 `gray_hi`；带 `templates` 写 v2；**原子写**（临时文件 + `os.replace`）。
- `describe_profile(prof, thr_override=None)`：横幅文本纯函数（供启动横幅与单测共用）——
  - 有灰区：`阈值=0.62~0.68（拦截<0.62 | 灰区放行 | 主人≥0.68；灰区 0.06；4 模板/soft/normal/loud）`；
  - 无灰区/旧档：`阈值=0.62（1 模板/global）`；`thr_override` 存在时按单阈值显示并附 `；--vp-thr 覆盖`。
- `check(audio_f32, sr=SR, profile=None) -> (ok, sim, reason)` 签名与三元组不变：
  - `sim = max(cos(e, t) for t in templates)`（模板读入/使用时防御性归一化；单模板 = 旧值）；
  - `sim < threshold` → `(False, sim, f"低于阈值{threshold:.2f}")`；
  - `threshold <= sim < gray_hi` → `(True, sim, f"灰区放行({threshold:.2f}~{gray_hi:.2f})")`；
  - `sim >= gray_hi`（或无灰区）→ `(True, sim, "主人")`；
  - 裸 dict（缺 `templates`/`gray_hi` 键，如旧测试的假档案）按 `emb[None,:]` 与 `.get` 兼容；
  - 无档案 / 太短（<0.8s）/ 嵌入异常 / 缺模板 → 放行，与旧一致；
  - `--vp-thr X`：把 `threshold` 与 `gray_hi` 同时设为 X（即无灰区，维持旧「阈值覆盖」语义）。
- 纯函数（可测，不碰麦克风）：
  - `_l2(v)` / `_l2_rows(m)`：防御性 L2 归一化；
  - `build_templates(embs_by_condition) -> (templates, names)`：各条件嵌入均值归一化 + 所有样本均值归一化（`global`）；空/维度不一致 → `ValueError`；
  - `_thresholds(self_min, other_max) -> (threshold, gray_hi, calibrated, note)`：阈值策略唯一实现；
  - `calibrate(embs_by_condition, other_embs=()) -> dict`：
    - `CONDITIONS` 三个条件必须齐备且各 ≥2 句，否则 `ValueError`（提示重录）；
    - 主人 LOO：每折移除该句后重建**全部**模板（含 global），对移除句取 `max` 余弦；`self_min = round(min(self_scores), 4)`，并按条件返回 `self_by_condition`；
    - 非主人：对完整模板集取 `max` 余弦；`other_max = round(max(other_scores), 4)`（无样本为 `None`）；
    - 阈值：见 `_thresholds`——
      - 无其它样本：`threshold = DEFAULT_THR (0.62)`、`gray_hi = 0.68`、`calibrated = False`；
      - 可分（`gap = self_min - other_max >= MIN_GAP (0.10)`）：`base = other_max + IMPOSTOR_MARGIN (0.03)`，`span = self_min - base`，
        `threshold = clamp(round(base + 0.25*span, 3), 0.55, 0.92)`、`gray_hi = min(0.95, max(round(base + 0.65*span, 3), threshold + 0.02))`；
      - 不可分（`gap < 0.10`）：回退默认 0.62/0.68 + 告警文案（`calibrated = False`，不抛错）；
      - 校准越界（夹紧后 `threshold >= self_min - 0.02`）：回退默认 + 告警文案；
    - 返回 `threshold/gray_hi/calibrated/self_min/other_max/gap/self_scores/self_by_condition/other_scores/note`。
- 常量：`DEFAULT_THR=0.62`/`GRAY_BAND=0.06`/`MIN_SEC=0.8`/`SR=16000` 不变；新增 `CONDITIONS=("soft","normal","loud")`、`PER_CONDITION=3`、`IMPOSTOR_MARGIN=0.03`、`MIN_GAP=0.10`、`THR_MIN=0.55`、`THR_MAX=0.92`、`HI_MIN_BAND=0.02`、`HI_MAX=0.95`、`GRAY_PREFIX="灰区"`、`NOISE_SEC=0.4`、`TAIL_SEC=0.9`、`SPEAK_MAX_SEC=8.0`、`PEAK_THR=0.012`。

### 2. 重注册 `vp_gate.py enroll-multi`（真麦由用户本人录）
- 新子命令：`python vp_gate.py enroll-multi [--per-condition 3] [--conditions soft,normal,loud] [--non-owner 0] [--save-wavs DIR]`；旧 `enroll`（5 句单模板）保留不动（末尾关闭提示改为 `--no-vp 或 bridge.toml voiceprint="off"`）。
- 参数校验前置（不录音即报错退出码 2）：`--per-condition >= 2`；`--conditions` 必须恰好是 `soft,normal,loud` 全集（顺序可换；缺/未知/重复 → 报错）——多条件 Lombard 覆盖是本期核心，不允许少条件保存。
- 交互：先打印现有档案与覆盖确认 → 逐条件蜂鸣提示后录 `per-condition` 句：
  - `soft`：轻声/贴近麦克风小声说；
  - `normal`：平时距离/正常音量；
  - `loud`：稍远（约 1 米）/抬高音量（模拟环境嘈杂的 Lombard 效应）；
  - 每句说 1.5~4s 任意话（如「今天天气不错」「打开记事本」），太短（<0.8s）/没声/嵌入失败 → 提示重来；`--save-wavs DIR` 可把每句存为 `{cond}-{i}.wav` 供复核（默认不落盘）。
- `_record_sentence()` 升级（借 2026-12-20 真麦 `enroll_live.py` 经验）：先测 `NOISE_SEC=0.4s` 底噪（各帧 RMS 中位数 `floor`，底噪段不进音频）→ `speak_thr = max(0.003, floor*3 + 0.0008)`、`peak_thr = max(PEAK_THR 0.012, floor*4 + 0.002)`；满足 `rms >= speak_thr or rms > peak_thr` 即起说；起说后连续静音 `TAIL_SEC=0.9s` 结束；语音累计上限 `SPEAK_MAX_SEC=8s`；始终未起说 → None。
- 可选非主人：`--non-owner N` 录 N 段（他人/电视/播报，失败可重来），计入 `other_embs` 校准；默认 0。
- 保存前：若旧档存在 → `shutil.copy2` 备份为 `voiceprint.bak.npz`（备份失败只提示仍继续）；`save_profile` 原子写入 v2 档案。
- 打印：各条件 LOO 相似度区间、`self_min`、`other_max`/`gap`、`阈值: thr~hi（拦截<… | 灰区放行 …~… | 主人≥…；灰区宽度；K 模板/条件）`、校准状态与说明、旧档备份路径；未校准时提示「默认阈值来自单模板经验，多模板 max 会略抬分；建议 --non-owner 3 或先保持关闭调试」；末行 `ENROLL_OK`。
- 返回结果 dict（`templates/conditions/threshold/gray_hi/calibrated/meta/calibration/backup/embs_by_condition/other_embs`）；流程函数可注入 `record_fn`/`input_fn`/`beep_fn`/`embed_fn`（单测不碰真麦与真模型）。
- `check` 子命令展示：模板数、条件列表、维度、三区间阈值（旧档无灰区显示单阈值与「单模板/旧档」）、校准信息（calibrated/self_min/other_max/gap/非主人样本数）。
- 录制 `_beep()`：Windows `winsound.Beep(880, 120)`，失败/非 Windows 静默；`_save_wav(path, audio)` 写 16k 单声道 int16 wav。

### 3. 声纹开关（CLI + bridge.toml）
- `bridge.toml` 新增 `voiceprint = "off"`（**仓库自带配置调试期默认关**；正式使用改 `"on"` 或启动加 `--vp`），带注释说明开法与注册命令。
- `voice_bridge.py`：
  - `--vp` 改为 `BooleanOptionalAction, default=None`（显式 `--vp`/`--no-vp`）；`apply_settings` 解析优先级：CLI 显式（`None`=未指定）> `cfg["voiceprint"]` > 内置默认 `on`；`off/false/0/no/关`（大小写不敏感）视为关；写回 `args.vp`（bool），摘要加 `"vp": "on"|"off"`，`[配置]` 行加 `vp=`。
  - 启动横幅（`run()` 加载档案处）：开 + 已注册 → `[声纹] 门已开 {describe_profile(...)} (注册于 …; --no-vp 关闭)`（`--vp-thr` 时同时把 `threshold` 与 `gray_hi` 设为该值，横幅由 `describe_profile` 显示单阈值 + 覆盖标注）；开 + 未注册 → `python vp_gate.py enroll-multi 注册后自动生效；旧 enroll 仍可用`；关（`args.vp=False`）→ 不加载档案、不预热模型、不做任何声纹判定（现有 `args.vp` 条件复用）。
  - 灰区统计：`vp_stat = {"checked": 0, "blocked": 0, "gray": 0}`；`_run_task` 与 `_mailbox_accept` 判定后当 `why.startswith(GRAY_PREFIX)` → `gray += 1`、trace 声纹段 note `灰区放行 sim={sim:.2f}`（status ok）、`_run_task` 打印 `[声纹] 灰区放行(sim=0.660, 灰区放行(0.61~0.71))`；`_mailbox_accept` 同样计数 + trace 声纹段 + 打印；正常主人行为/文案不变；`[声纹统计]` 行由模块函数 `_vp_stats_line(v)` 生成：`判定 N 次 → 拦截 M 次 | 灰区放行 G 次`（G=0 时省略后缀，兼容旧输出）。
- 不改：停止词/刹车路径不经过声纹；`--wav`/文字模式跳过；抢话/邮箱轮次跳过规则；`vp_check` 判定位置与 `cur_utt` 清空规则（`fix-live-mic-reliability` 的约束继续生效）。

### 4. 文档
- README / 怎么玩：多条件注册操作（3 条件 × 3 句、可选 `--non-owner`）、开关用法（`bridge.toml voiceprint` / `--vp` / `--no-vp`）、灰区三态语义与「判定线=gray_hi」说明、阈值校准公式与安全余量、默认值对多模板 max 的偏差与真机验收口径。
- CHANGELOG v0.23.0、STATUS（#2 行 / 体验五项 / 活跃提案）、`bridge.toml` 注释、`openspec/specs/voice-gate/spec.md`（归档更新 + Purpose）。

## 验证口径
- 新增 `test_voiceprint_multi.py`（离线可重复，不碰真麦/真模型/真实 `~/.freefall-bridge`）：
  - `build_templates`/`_l2`（均值 + 归一化 + global + 空/坏维度 ValueError）；
  - `_thresholds`：默认、可分具体数值（如 self_min=0.90/other_max=0.53 → `0.645~0.781, calibrated=True`）、gap 边界（0.10 可分 / <0.10 回退）、上下夹紧、越界回退、灰区最小带宽；
  - `calibrate`：正常路径（正交条件 → self_min≈1.0、other_max≈0.5、与 `_thresholds` 一致）、LOO 与运行期同口径（手工重算对照）、无其它样本默认、缺条件/样本不足 ValueError、不可分回退不抛错；
  - 档案 v1/v2 `save_profile`/`load_profile`：旧两参调用仍 v1、v2 字段齐全、模板防御性归一化、坏档 None、原子写无残留 tmp、`meta` 坏 JSON 容错；
  - `check`：多模板取最大、三态（主人/灰区/硬拦）、阈值边界含端点、裸 dict 兼容、v1 单模板无灰区、太短/未注册/嵌入异常放行、`--vp-thr` 覆盖语义（thr=gray_hi）；
  - `describe_profile`：v2 三区间文案、v1 单模板文案、`thr_override`；
  - `cmd_check`：v2 输出、v1 输出、未注册退出码；CLI `--help`；`enroll-multi` 非法参数退出码 2 且不写档；
  - `cmd_enroll_multi`（注入假 `record_fn`/`embed_fn`/`input_fn`/`beep_fn` + 临时 VP 目录）：3 条件×2 句 + 2 段非主人 → v2 档、校准值正确、旧档备份、ENROLL_OK、`--save-wavs` 文件、重录重试（None/太短/嵌入失败）、非主人重试、旧档覆盖确认文案；
  - Bridge 集成：假 `vp_check` 返回灰区 → `_run_task` 灰区放行执行 + 打印 + trace note + `vp_stat`；`_mailbox_accept` 灰区计数/打印/trace；`_vp_stats_line` 两态；`apply_settings` 优先级（CLI > toml > 默认 on；`voiceprint="off"` / 非法值 / bool 值）；`args.vp=False` 不加载档案。
- 既有回归：`test_voiceprint_gate.py` 31/31、`test_voiceprint_offline.py`、`test_config_wake.py` 33、`test_text_mode.py` 25、`test_harness.py` 89、`test_fast_cmd.py` 102 等全过。
- 真机（需用户配合录音，代码就绪后单独执行）：
  1. `bridge.toml` 默认（off）启动横幅不加载声纹；加 `--vp` 显示门已开；
  2. `python vp_gate.py enroll-multi` 录 3 条件 × 3 句（可加 `--non-owner 3` 用 TTS 旁白）→ 看 self_min / other_max / 阈值区间；目标 `self_min ≥ 0.70`、若有非主人样本 `other_max ≤ 0.55` 且 `gap ≥ 0.10`；
  3. **多模板默认值验收**：未校准（default 0.62/0.68）时实测 TTS/电视旁白对 4 模板 max 分数必须 `< threshold`（落在硬拦区）；主人 soft/normal/loud 实测 `sim ≥ gray_hi`（或至少 ≥ threshold 并记录灰区）；不达标则调默认值 / 加录非主人样本校准后重测。
- `openspec validate add-voiceprint-re-enroll --strict` → 归档 → 补 voice-gate Purpose → `openspec validate --all --strict` → commit + push。

## Impact
- 修改：`vp_gate.py`、`voice_bridge.py`、`bridge.toml`、`README.md`、`怎么玩.md`、`CHANGELOG.md`、`STATUS.md`、`openspec/specs/voice-gate/spec.md`（归档时更新）。
- 新增：`test_voiceprint_multi.py`、`openspec/changes/add-voiceprint-re-enroll/**`（归档后 `archive/2026-12-21-add-voiceprint-re-enroll/`）。
- 数据：`~/.freefall-bridge/voiceprint.npz` 升级 v2（v1 旧档自动兼容，不强制重录；重录前备份 `voiceprint.bak.npz`）；不写记忆库、不进仓库。
- 依赖：无新增（仍 `resemblyzer` + numpy，录制用 `sounddevice`，wav 用标准库 `wave`）；不联网。

## 不在本期
- 分数归一化（Z-norm / T-norm / S-norm / AS-Norm，需要较大说话人 cohort）；
- 更换更强嵌入器（ECAPA-TDNN / CAM++ / WeSpeaker ONNX，降低 EER）与防重放/合成语音（ASVspoof）检测；
- 灰区二次验证（追加语音/挑战句/多句投票）与 `--vp-gray strict|pass` 开关；
- 运行时在线增量更新模板（灰区/高置信样本自动进模板的长期漂移适应）；
- `normalize.py` 同音纠错列、④ 主人画像 L1 常驻、⑤ 人脸识别（SFace）。
