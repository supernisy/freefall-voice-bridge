# 提案：眼睛——摄像头感知（add-eyes-ambient-vision，v0.18.0）

## Why
目标是「电脑 = 智能座舱 + 个人管家」：已有耳朵（语音输入 + 声纹）、手（执行器 + 屏幕截图视觉）、
嘴巴（TTS 播报 + 热停 + 抢话）。缺的是**眼睛**：屏幕截图链路只看得见页面，看不见屏幕前的**人**
（在场、状态、表情）和真实环境。用户 2026-12-20 记为待办，2026-12-21 点名开工。

先做最小可用且隐私可控的「摄像头定点观察」：
- 只在**显式语音指令**（或手动跑 CLI）时打开摄像头抓一帧，**不常驻、不录视频、不落盘**
- 本地人脸检测（OpenCV Haar，CPU 无云）给出「在场/人脸数/人脸占比」
- 摄像头帧 + 当前屏幕截图一起送多模态视觉模型（复用 planner 配置 qwen3.8-flash 网关）做问答
- 独立 CLI `eyes.py` + 语音桥 `--eyes on` 入口，不打断现有链路

## What Changes
- 新增 `eyes.py`：
  - 触发词 `is_eyes_request(text)`：句首匹配「看看我 / 看看屏幕 / 看看画面 / 看看周围 /
    用眼睛看一下 / 你看到我了吗 / 你在看什么…」；「看看我的文件」「眼睛疼」等不触发
  - 摄像头采集 `Cv2Camera`：opencv-python-headless，按需打开/释放（DSHOW 优先），默认 640 长边
    JPEG q80；缺 opencv/打不开/无画面 → `EyesUnavailable`（清晰报错不崩）
  - 本地在场检测 `analyze_frame(jpeg, detector=None, min_ratio=0.01)` → `width/height/faces/
    face_ratio/present/face_boxes`；默认 Haar 人脸级联（`haarcascade_frontalface_default.xml`），
    `detector` 可注入（测试/换检测器）；`present = faces>=1 且最大人脸面积/画面面积>=min_ratio`
  - 屏幕截图 `grab_screen_jpeg`（PIL.ImageGrab，长边 1280 JPEG）
  - 多模态问答 `build_vision_payload` / `ask_vision`：OpenAI 兼容 `/chat/completions`，
    `content` 为 image_url data URL（摄像头在前、屏幕在后）+ text 问题；模型/网关/key 默认复用
    planner 配置（`qwen3.8-flash` / Token Plan 兼容网关 / `TOKEN_PLAN_API_KEY`），可显式覆盖
  - 组合 `look(question=None, camera=None, screen=True, ...)` → dict：
    `{ok, answer, presence, errors, frames, ms}`；降级策略：摄像头坏→只看屏幕继续问；
    屏幕坏→只看摄像头；两者都坏→`ok=False`；不抛异常
  - CLI：`python eyes.py check`（摄像头 + 人脸检测，不调云）；`python eyes.py look [--question Q]
    [--no-screen] [--camera N] [--max-edge N] [--json]`（抓帧+在场+问答+打印 `[眼睛]`）
- `voice_bridge.py` 集成：
  - 配置 `--eyes on|off`（默认 **off**，CLI > `bridge.toml` `eyes`）、`--eyes-camera N`
    （默认 `bridge.toml` `eyes_camera` 或 0）；启动横幅/配置摘要显示
  - 路由：`--eyes on` 且声纹通过（voiceprint 段已在前面）且 `is_eyes_request(cleaned)` 为真 →
    `_run_eyes()`：抓帧 + 本地在场 + 视觉问答 → 打印 `[眼睛]` 行 → `_announce` 播报回答；
    走 trace 的 hand 段（note=`眼睛观察(...)`）+ broadcast；outcome=`眼睛观察`/`眼睛不可用`；
    **不进记忆召回、不写记忆库、不执行桌面操作**（不污染记忆）
  - `--eyes off`（默认）：原链路不变（「看看我」当普通任务交给 planner）
- `bridge.toml`：新增 `eyes = "off"`、`eyes_camera = 0` 注释
- 新增 `test_eyes.py`（全隔离：注入假摄像头/假 detector/假屏幕/假 post/假视觉函数，不碰真摄像头不联网）
- README / 怎么玩 / CHANGELOG / STATUS 同步

## 验证口径
- `test_eyes.py`：触发词正负例 / `analyze_frame` 阈值与注入 detector / `build_vision_payload`
  图像顺序与 data URL / `ask_vision` 请求与响应解析（假 post）/ `look` 组合与降级（摄像头坏、
  屏幕坏、双坏、视觉坏）/ CLI `--json`（注入假摄像头与假视觉）/ Bridge `_run_task` 眼睛分支
  （eyes on 走眼睛且不调记忆、打印与 trace；eyes off 走原链路）
- 真实端到端：`python eyes.py check`（本机集成摄像头抓帧 + 人脸检测）；`voice_bridge.py --eyes on
  --text "电脑，看看我"` 真调多模态得到回答并播报
- 回归：全量测试 + `eval_harness.py` + `openspec validate --all --strict`

## Impact
- 代码：新增 `eyes.py`、`test_eyes.py`；`voice_bridge.py` 增量（导入、apply_settings、argparse、
  `_run_task` 分支、`_run_eyes`、横幅）；`bridge.toml`
- 依赖：`opencv-python-headless`（当前 venv312 复用系统 cv2 4.13.0 `cp37-abi3` wheel；缺则眼睛报
  `EyesUnavailable`，不影响其它功能）
- 规格：新增能力 `eyes-vision`
- 隐私边界：默认 `eyes=off`；仅显式指令时抓一帧（摄像头 + 屏幕各一帧），不常驻、不录视频、不落盘；
  需要问答时图像按 planner 同一网关发送

## 不在本期
- 持续视频流/常驻监控、实时在场状态机（如人离开自动锁屏）
- 身份识别（声纹门已做）、表情/情绪模型
- 把摄像头画面每轮注入 freefall planner 的决策链（本期是独立观察问答；后续另开提案）
- 活体检测与防照片欺骗
