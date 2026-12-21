# 任务：add-fast-command-path（短指令快路径 · v0.22.0）

## 1. 匹配内核 fast_cmd.py（借 HassIL）
- [x] 1.1 `normalize_text` 去标点/语气词；`guard_reason` 护栏（空/过长/多步/开放动词/指代）
- [x] 1.2 HassIL `Intents` 模板：开/关应用、音量上/下/设/静音/取消、锁屏、显示桌面、截图（中文整句、无空格）
- [x] 1.3 内置应用表 + 可关闭白名单（资源管理器不可关）；`fast_commands.toml` 自定义应用加载（坏配置静默回退）
- [x] 1.4 `match(text, toml_path)` → `FastMatch(kind/tag/text/app/level)`；空格容错重试；hassil 缺失恒 None
- [x] 1.5 CLI 自检：`python fast_cmd.py "打开记事本"` 只匹配不执行

## 2. 本地动作执行（5 类）
- [x] 2.1 `SystemBackend`：Popen 开应用（DETACHED）/ taskkill 关应用（128 当成功）/ 锁屏 / Win+D / ImageGrab 截图
- [x] 2.2 音量后端 pycaw：读标量、±10%、设 N%、静音/取消静音；不可用抛 `FastActionError`
- [x] 2.3 `run(fm, bridge, backend, out_dir)` → `(rc, tag, detail)`；失败抛 `FastActionError`；截图目录与防覆盖命名
- [x] 2.4 `describe()` 横幅文案

## 3. 桥接线（voice_bridge.py / bridge.toml）
- [x] 3.1 `--fast-cmd on|off`（默认 on）+ `bridge.toml fast_cmd` + `apply_settings` 解析/摘要 + `[配置]` 行
- [x] 3.2 横幅 `[快路径]` 行（开/关两态）
- [x] 3.3 `_run_task` hand 段：on/非 dry-run/非 fake-busy 时 `match(cleaned)`；命中执行并记 `快路径·tag`、`last_actions`
- [x] 3.4 失败/异常回退 `self.execute(task_text)`；未命中/关闭/异常都不改变旧链路
- [x] 3.5 `bridge.toml` 增 `fast_cmd = "on"` 注释；voice_bridge 版本号 0.22.0

## 4. 测试、文档与交付
- [x] 4.1 新增 `test_fast_cmd.py`（识别/护栏/动作/配置/横幅/Bridge 端到端命中与回退）
- [x] 4.2 全量回归 + `eval_harness.py` 4/4
- [x] 4.3 真实冒烟：打开记事本（快路径）/截图/音量设值并恢复（锁屏与显示桌面仅假后端）
- [x] 4.4 README / 怎么玩 / CHANGELOG / STATUS 更新
- [x] 4.5 `openspec validate add-fast-command-path --strict` → 归档 → `validate --all --strict` → commit + push
