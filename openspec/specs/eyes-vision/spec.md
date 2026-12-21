# eyes-vision Specification

## Purpose
眼睛（`eyes.py`，v0.18.0）：按需抓一帧摄像头（+当前屏幕截图）做「定点观察」——本地 OpenCV Haar 人脸在场检测
（faces / face_ratio / present，纯 CPU 无云）+ 多模态视觉问答（OpenAI 兼容 `image_url`，默认复用 planner
模型/网关/key：qwen3.8-flash）。仅显式观察指令（「看看我 / 看看屏幕 / 用眼睛看一下…」或 CLI）时打开摄像头，
抓完释放、不常驻、不落盘；语音桥 `--eyes on`（默认 off）在声纹通过后分流，不召回/不落档记忆、不执行桌面操作。
任一路失败自动降级（摄像头坏只问屏幕 / 屏幕坏只问摄像头 / 双坏返回错误），永不抛异常。

## Requirements

### Requirement: 触发词与隐私边界
- MUST：本节条目为强制约束。
- `is_eyes_request(text)` 仅在句首匹配观察类指令时返回 True：`用?眼睛(看一下|看下|看看|看一眼|瞧瞧|观察一下)`、
  `看看/瞧瞧 (我|屏幕|画面|周围|这边)…`、`你看到我了吗 / 你看得见我吗 / 你在看我吗 / 你在看什么 / 你看到了什么` 等；
  「看看我的文件」「眼睛疼」「打开记事本」不触发
- 眼睛仅在显式指令（或手动 CLI）时打开摄像头抓帧，抓完立即释放；不常驻、不录视频、不落盘
- 语音桥默认 `eyes="off"`；仅 `--eyes on`（或 `bridge.toml eyes="on"`）且声纹通过、句首触发词命中才走眼睛分支

#### Scenario: 普通任务不触发眼睛
- **WHEN** 输入「看看我的文件」「打开记事本」「眼睛疼」
- **THEN** `is_eyes_request` 返回 False，走原任务链路

### Requirement: 摄像头采集（Cv2Camera）
- MUST：本节条目为强制约束。
- `Cv2Camera(index=0).grab_jpeg(max_edge=640)` 懒加载 opencv（DSHOW 优先，失败回退默认后端），丢弃前几帧预热，
  缩放至长边 ≤ `max_edge` 并编码 JPEG；抓完 `release()`
- opencv 缺失 / 摄像头打不开 / 无画面 / 编码失败 → 抛 `EyesUnavailable`（带中文原因），不崩溃
- `make_camera(index)` 返回摄像头源对象；测试可传假摄像头（实现 `grab_jpeg(max_edge=...)`）

#### Scenario: 摄像头打不开安全降级
- **WHEN** 设备被占用或不存在
- **THEN** `grab_jpeg` 抛 `EyesUnavailable`，`look()` 捕获并写入 `errors["camera"]`，不中断流程

### Requirement: 本地在场检测（analyze_frame）
- MUST：本节条目为强制约束。
- `analyze_frame(jpeg_bytes, detector=None, min_ratio=0.01)` 解码 JPEG（PIL），调用 detector（默认 OpenCV Haar
  `haarcascade_frontalface_default.xml`，可分注入）返回人脸框列表，输出：
  `width, height, faces, face_ratio, present, face_boxes`
- `face_ratio` = 最大人脸框面积 / 画面面积（四舍五入 4 位）；`present = faces >= 1 且 face_ratio >= min_ratio`
- 解码失败抛 `EyesError`；默认 detector 缺 opencv 抛 `EyesUnavailable`

#### Scenario: 人脸过小不算在场
- **WHEN** 检出 1 张人脸但 `face_ratio < min_ratio`
- **THEN** `faces == 1` 且 `present == False`

### Requirement: 多模态视觉问答（look / ask_vision）
- MUST：本节条目为强制约束。
- `build_vision_payload(question, images, model=None)`：OpenAI 兼容 chat/completions 请求体；
  `messages[0].content` 为每个图像一个 `{"type":"image_url","image_url":{"url":"data:image/jpeg;base64,…"}}`
  （顺序：摄像头帧在前、屏幕帧在后），末尾一个 `{"type":"text","text":question}`
- `ask_vision` 默认复用 planner 配置：模型默认 `qwen3.8-flash`、网关默认 `DEFAULT_PLANNER_BASE_URL`、
  key 取 `TOKEN_PLAN_API_KEY`（或显式传 `model/base_url/api_key`）；`post` 可注入；
  解析 `choices[0].message.content`（字符串或分段列表拼接），失败抛 `EyesError`
- `look(question=None, camera=None, screen=True, detector=None, ...)`：抓摄像头帧（+屏幕帧）→ 本地在场分析 →
  组装问题（默认问「是否在电脑前/状态/屏幕显示什么」，带用户原话）→ `ask_vision`；
  返回 `{ok, answer, presence, errors, frames, ms}`；降级：摄像头失败仍用屏幕继续问，
  屏幕失败仍用摄像头，两者都失败 `ok=False` 且 `errors["all"]` 非空；任何失败不抛异常

#### Scenario: 摄像头坏但屏幕可用
- **WHEN** 摄像头抛 `EyesUnavailable`，屏幕截图成功
- **THEN** `frames == ["screen"]`、`errors["camera"]` 非空，仍发起视觉问答并可能 `ok=True`

### Requirement: 语音桥集成（_run_task 眼睛分支）
- MUST：本节条目为强制约束。
- `--eyes on` 且声纹通过后、记忆阶段之前：`is_eyes_request(cleaned)` 为真 → 调用 `_run_eyes(cleaned, trace)`：
  抓帧+在场+视觉问答（工作线程）→ 打印 `[眼睛]` 结果 → `_announce` 播报回答 →
  trace `hand` 段 note 含 `眼睛观察`，outcome `眼睛观察`（失败 `眼睛不可用`）
- 眼睛分支**不调用记忆召回/口述记住/落档**（不污染记忆库），不执行桌面操作
- `--eyes off`（默认）时不进入眼睛分支，原文照常走后续链路
- 配置优先级：CLI `--eyes` > `bridge.toml` `eyes` > 默认 `off`；`eyes_camera` 同理（默认 0）；启动横幅提示

#### Scenario: 眼睛指令不污染记忆
- **WHEN** `--eyes on` 下收到「电脑，看看我」
- **THEN** 只抓帧/问答/播报，`mem_build` / `mem_record_task` 不被调用，session 工作记忆不新增

### Requirement: 独立 CLI（check / look）
- MUST：本节条目为强制约束。
- `python eyes.py check`：检查 opencv/级联可用性，抓一帧并做本地在场检测，不调网络；成功退出码 0，失败 1
- `python eyes.py look [--question Q] [--no-screen] [--camera N] [--max-edge N] [--json]`：
  执行 `look()`，打印 `[眼睛]` 本地在场摘要与回答；`--json` 输出完整结果 dict（含 base64 不含图像）；退出码 0/1
- 参数错误退出码 2

#### Scenario: check 不联网也给出在场结果
- **WHEN** 摄像头可用、网络断开时运行 `python eyes.py check`
- **THEN** 输出人脸检测摘要并以 0 退出
