# 任务：add-eyes-ambient-vision（眼睛：摄像头看人/看页面，v0.18.0）

## 1. eyes.py 核心
- [x] 1.1 触发词 `is_eyes_request`：句首匹配「看看我/看看屏幕/看看画面/用眼睛看一下/你看到我了吗/你在看什么…」，排除「看看我的文件」「眼睛疼」
- [x] 1.2 `Cv2Camera`：opencv 懒加载、按需打开/释放（DSHOW 优先）、640 长边 JPEG q80、失败抛 `EyesUnavailable`
- [x] 1.3 `analyze_frame`：JPEG 解码 + 本地人脸检测（Haar 默认，detector 可注入）→ faces/face_ratio/present
- [x] 1.4 `grab_screen_jpeg`：PIL.ImageGrab 当前屏幕长边 1280 JPEG（可注入 grabber）
- [x] 1.5 `build_vision_payload` / `ask_vision`：OpenAI 兼容 chat/completions，image_url data URL（摄像头+屏幕）+ 问题；默认复用 planner 模型/网关/key
- [x] 1.6 `look()` 组合与降级（摄像头坏仅屏幕 / 屏幕坏仅摄像头 / 双坏 ok=False）；CLI `check` / `look`（--question/--no-screen/--camera/--max-edge/--json/--model/--base-url）

## 2. voice_bridge 集成
- [x] 2.1 `--eyes on|off`（默认 off）、`--eyes-camera`、`bridge.toml` eyes/eyes_camera、apply_settings 摘要
- [x] 2.2 `_run_task` 眼睛路由（声纹通过后、记忆召回前）：`is_eyes_request` → `_run_eyes` → 抓帧+在场+问答 → 播报 + trace（hand/broadcast，outcome 眼睛观察/眼睛不可用）；不召回记忆、不落记忆库
- [x] 2.3 `_print_runtime_banner` 眼睛开启提示

## 3. 测试与文档
- [x] 3.1 `test_eyes.py`：触发词 / analyze_frame / payload / ask_vision(假 post) / look 降级 / CLI --json / Bridge 集成（eyes on 走眼睛且不调记忆；eyes off 原链路）
- [x] 3.2 真机实测：`eyes.py check`（摄像头抓帧+人脸检测）；`voice_bridge.py --eyes on --text "电脑，看看我"` 真多模态问答
- [x] 3.3 README / 怎么玩 / CHANGELOG / STATUS / bridge.toml 同步
- [x] 3.4 `openspec archive add-eyes-ambient-vision` + 提交推送
