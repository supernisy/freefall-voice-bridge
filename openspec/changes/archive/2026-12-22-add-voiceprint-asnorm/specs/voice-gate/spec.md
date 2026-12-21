## ADDED Requirements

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
